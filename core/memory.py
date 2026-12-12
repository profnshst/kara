"""Долгосрочная память Кары: человекочитаемый memory.md в каталоге данных.

Зачем отдельный файл: системный промпт живёт в коде, а история диалога
вытесняется (history.json, лимит 80 сообщений). Долговременное — как зовут
пользователя, его предпочтения, текущие проекты, договорённости — должно
переживать и перезапуск, и очистку истории.

Почему markdown: пользователь должен уметь открыть файл в блокноте и поправить
руками. Поэтому формат — заголовок и строки «- факт», а разборщик терпимый:
он читает любую непустую строку, кроме строк-комментариев «#», и сам снимает
маркер списка. Правки руками подхватываются со следующего вызова, кеша нет.

Почему содержимое не попадает в лог: память — личные данные пользователя, а
core/log.py пишет и файл на диске, и stdout. В лог идут только длины и счётчики.
"""

import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from . import log, paths

_log = log.get("kara.memory")

MEMORY_NAME = "memory.md"

#: Размер файла памяти. Удвоен 14.11.2026 по просьбе владельца: на 16 000 байтах
#: Кара не смогла записать новые факты о здоровье близкого человека и заставила удалять
#: старые. Удвоен ещё раз 18.11.2026 — файл подошёл к 80 % (25 574 из 32 000), а
#: секция «Проекты» упёрлась в свой потолок на 96 % и отказывала в записи.
#: Важно: это только потолок ЗАПИСИ — уже лежащий memory.md читается как есть,
#: ничего не обрезается и не переносится. В промпт уходит ВЫБОРКА (SELECT_MAX_BYTES),
#: поэтому рост файла не удорожает каждый запрос.
MAX_MEMORY_BYTES = 64_000
MAX_FACT_CHARS = 800       # длина одного факта
#: Сколько фактов храним. Удвоено вместе с байтами: при типичном факте в 40
#: символов (84 байта в файле) 200 фактов упирались ровно в прежние ~17 000
#: байт, и поднятие одного байтового лимита ничего бы не дало. Двойной лимит
#: фактов даёт ровно двукратную ёмкость при любой длине факта.
#: 18.11.2026 не трогали: занято 77 из 400 (19 %) — упор не в числе, а в байтах.
MAX_FACTS = 400

# --- секции (просьба владельца 17.11.2026) --------------------------------
# Зачем: память росла одним списком, и в промпт уходил ВЕСЬ файл (15 000+ знаков
# на каждый запрос). Владелец попросил три механизма: потолок на секцию,
# детерминированную запись и уборку. Секции — основа всего остального.
#: Порядок секций в файле и в промпте.
SECTIONS = ("Профиль", "Предпочтения", "Проекты", "Эпизоды", "Разное")
#: Куда попадает факт, если секция не названа (и вся память, накопленная до
#: появления секций): ничего не теряется и не перекладывается молча.
DEFAULT_SECTION = "Разное"
#: Потолок на КАЖДУЮ секцию, в байтах. У «Разного» он равен общему: туда
#: попадает неразобранное, и отказывать в записи из-за новой разметки нельзя.
#: Удвоено 18.11.2026 вместе с файлом (просьба владельца «все виды памяти вдвое»):
#: «Проекты» стояли на 96 % и уже отказывали в записи.
#: Помним: сумма секций (116 000) БОЛЬШЕ общего потолка файла — общий и остаётся
#: настоящим ограничителем, секции лишь не дают одной теме съесть всю память.
SECTION_LIMITS = {
    "Профиль": 12_000,
    "Предпочтения": 12_000,
    "Проекты": 12_000,
    "Эпизоды": 16_000,
    DEFAULT_SECTION: MAX_MEMORY_BYTES,
}
#: Сколько знаков памяти уходит в промпт (было: весь файл, до 32 000 байт).
#: Удвоено 18.11.2026 вместе с остальным: вопрос «что ты обо мне помнишь» упирался
#: в потолок (5 918 из 6 000). Платим только за такие вопросы: типовой вопрос
#: берёт ~1 900 знаков.
SELECT_MAX_BYTES = 12_000
#: Сколько свежих фактов добавляем, даже если они не совпали с вопросом:
#: страховка от «спросил другими словами — Кара ничего не вспомнила».
SELECT_FLOOR_FACTS = 5
#: Сколько фактов добавляет семантический поиск (по смыслу, а не по словам).
#: Немного: это догадка, и она не должна вытеснять точные совпадения.
SEMANTIC_HITS = 4
#: Слова короче этого в вопросе не считаем значимыми.
SELECT_MIN_WORD = 4
#: С какого совпадения слов факт считается «почти тем же самым». 0.8 — нарочно
#: высоко: уточнение лучше подтвердить заменой, чем потерять формулировку.
NEAR_DUPLICATE = 0.8
#: Какую долю старых формулировок обязана сохранить уборка (см. _fidelity).
FIDELITY_MIN = 0.5
#: Служебные слова: по ним искать факты бессмысленно.
SELECT_STOP_WORDS = frozenset(
    "что как где когда почему зачем это этот эта эти мне меня тебя тебе себя мой моя мои "
    "твой твоя твои есть был была было были буду будешь чтобы если или ещё еще очень "
    "надо нужно можно нельзя давай скажи расскажи помнишь знаешь про для над под при без"
    .split()
)
#: Вопросы «что ты обо мне знаешь» — на них отдаём память целиком (в пределах
#: потолка): иначе поиск по словам вернул бы пустоту и Кара соврала бы.
MEMORY_QUESTION_WORDS = (
    "помнишь", "помнить", "память", "памяти", "знаешь", "знаешь обо", "запомнил",
    "записала", "вспомни", "вспоминай",
)

# Заголовок файла: load() его не отдаёт, в промпт уходят только факты.
HEADER = """\
# Память Кары
#
# Файл можно править руками: один факт — одна строка, начинающаяся с «- ».
# Секции — строки «## Имя»: Профиль, Предпочтения, Проекты, Эпизоды, Разное.
# Строки, начинающиеся с «#», не читаются как факты. Секреты тут хранить не нужно."""

MARKERS = ("-", "*", "•", "–", "—")

# Ключ вида sk-… — та же граница слова, что в chatcontent.KEY_PATTERN: иначе
# «risk-management-…» ловится как ключ.
_KEY_RE = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{16,}")
# Длинная случайная строка (hex/base64-подобная) — почти наверняка токен.
_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_])")
# Заголовок приватного ключа: дальше идёт base64, но и заголовка достаточно.
_PEM_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_LABEL = (
    r"(?:api[\s_.\-]?key|apikey|private[\s_\-]?key|"
    r"парол\w*|passw\w*|pwd|токен\w*|token\w*|секрет\w*|secret\w*|pin|пин)"
)
# «пароль: 123», «token = abc…», «api key «…»».
_LABELED_RE = re.compile(_LABEL + r"\s*[:=]\s*[«\"']?(\S{1,64})", re.IGNORECASE)
# «PIN 4321» — метка и значение через пробел, без двоеточия.
_LABEL_SPACE_RE = re.compile(_LABEL + r"\s+[«\"']?(\S{1,64})", re.IGNORECASE)

# Память правят и из потока инструмента, и из цикла: записи сериализуем,
# иначе два одновременных add() затрут друг друга (read-modify-write).
_LOCK = threading.RLock()


class MemoryError(RuntimeError):
    """Память не удалось прочитать или записать."""


def file_path() -> Path:
    """Путь к файлу памяти в каталоге данных (каталог создаётся)."""
    return paths.resolve(MEMORY_NAME)


# --- чтение -------------------------------------------------------------

def _read_bytes() -> bytes:
    """Байты файла памяти; отсутствие файла и ошибки доступа — просто пусто."""
    try:
        return file_path().read_bytes()
    except OSError:
        return b""


def _decode(data: bytes) -> str:
    """UTF-8 (с BOM или без), при явной не-UTF8 — cp1251: файл правят руками."""
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _strip_marker(line: str) -> str:
    """Снимает маркер списка: «- факт», «* факт», «1. факт» -> «факт»."""
    text = line.strip()
    for marker in MARKERS:
        if text.startswith(marker):
            return text[len(marker):].strip()
    head, sep, tail = text.partition(".")
    if sep and head.isdigit():
        return tail.strip()
    return text


def _is_service(line: str) -> bool:
    """Пустая строка, комментарий «#» или горизонтальная линия — не факт."""
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith("#"):
        return True
    return set(stripped) <= set("-–—*_= ")


def _parse(text: str) -> list:
    """Строки файла -> факты. Непонятная строка не роняет разбор: станет фактом."""
    result = []
    for line in text.splitlines():
        if _is_service(line):
            continue
        fact = _strip_marker(line)
        if fact:
            result.append(fact)
    return result


#: Заголовок markdown: «## Имя» (и «# Имя» — старый файл без секций).
_SECTION_RE = re.compile(r"^#{1,6}\s*(.+?)\s*$")


def _parse_sections(text: str) -> dict:
    """Строки файла -> секции. Порядок секций и фактов сохраняется.

    Незнакомый заголовок («## Раздел» в чужом markdown) просто переключает на
    «Разное»: файл правят руками, и разбор обязан остаться терпимым. Факты до
    первого заголовка тоже идут в «Разное» — так читается память, накопленная
    до появления секций, и ничего не теряется.
    """
    data: dict = {}
    current = DEFAULT_SECTION
    for line in text.splitlines():
        header = _SECTION_RE.match(line.strip())
        if header:
            name = header.group(1).strip()
            current = next(
                (known for known in SECTIONS if known.casefold() == name.casefold()),
                DEFAULT_SECTION,
            )
            # Пустую секцию НЕ заводим: заголовок без фактов ничего не значит,
            # а пустые ключи мешали бы сравнивать разбор и порождали бы их в файле.
            continue
        if _is_service(line):
            continue
        fact = _strip_marker(line)
        if fact:
            data.setdefault(current, []).append(fact)
    return data


def facts() -> list:
    """Факты памяти (для окна, трея и тестов). Битый файл не роняет вызов."""
    data = _parse_sections(_decode(_read_bytes()))
    return [fact for group in data.values() for fact in group]


def sections() -> dict:
    """Факты по секциям (копия). Ключи — в порядке появления в файле."""
    data = _parse_sections(_decode(_read_bytes()))
    return {name: list(items) for name, items in data.items()}


def raw_text() -> str:
    """Файл памяти как есть — для уборки и для показа человеку."""
    return _decode(_read_bytes())


def _fit_bytes(text: str, limit: int) -> str:
    """Обрезает строку по границе символа, чтобы уложиться в лимит в байтах."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", "ignore")


def _prompt_lines(items, limit: int) -> str:
    """Факты -> строки «- факт» в пределах лимита. Секреты не отдаём никогда."""
    lines: list = []
    used = 0
    for fact in items:
        if looks_like_secret(fact):
            _log.warning(
                "Память: строка похожа на секрет — в промпт не пойдёт (%d символов)",
                len(fact),
            )
            continue
        line = "- " + _truncate(fact)
        size = len(line.encode("utf-8")) + 1
        if used + size > limit:
            if not lines:
                # Один гигантский факт из правленого руками файла: режем по байтам.
                lines.append(_fit_bytes(line, limit))
            break
        lines.append(line)
        used += size
    return "\n".join(lines)


def load() -> str:
    """ВСЯ память для промпта (<= MAX_MEMORY_BYTES). Для показа и совместимости.

    В обычном ходе промпт берёт `select()` — только то, что нужно к вопросу.
    Строки, похожие на секрет, пропускаем: их могли вписать в файл руками, а
    промпт уходит на сторону. Слишком длинный факт обрезаем только здесь: из
    самого файла ничего не удаляем — правки пользователя не должны пропадать.
    """
    return _prompt_lines(facts(), MAX_MEMORY_BYTES)


def _asks_about_memory(question: str) -> bool:
    low = str(question or "").casefold()
    return any(word in low for word in MEMORY_QUESTION_WORDS)


def _question_words(question: str) -> set:
    return {
        word
        for word in _words(question)
        if len(word) >= SELECT_MIN_WORD and word not in SELECT_STOP_WORDS
    }


def select(question: str = "") -> str:
    """Память ДЛЯ ПРОМПТА: профиль всегда, остальное — по вопросу.

    Раньше в каждый запрос уходил весь файл (у владельца — 15 000+ знаков,
    почти половина промпта): точность падала, а платили за это каждым ходом.
    Теперь:
      * секция «Профиль» — всегда: это «кто он», и она небольшая;
      * факты, чьи слова встречаются в вопросе;
      * если совпадений мало — добираем свежими (страховка от «спросил иначе»);
      * вопрос про память («что ты помнишь») — отдаём всё, что влезает.
    Файл при этом НЕ меняется: он остаётся полным и правится руками, а модель
    всегда может посмотреть всё целиком через remember action=list.
    """
    data = _parse_sections(_decode(_read_bytes()))
    if not data:
        return ""
    if _asks_about_memory(question):
        return _prompt_lines(
            [fact for group in data.values() for fact in group], SELECT_MAX_BYTES
        )
    words = _question_words(question)
    chosen: list = []
    seen: set = set()
    for fact in data.get("Профиль", []):
        chosen.append(fact)
        seen.add(fact)
    for name, items in data.items():
        if name == "Профиль":
            continue
        for fact in items:
            if fact in seen:
                continue
            if words and _word_hits(words, fact):
                chosen.append(fact)
                seen.add(fact)
    # По смыслу: то, что слова не поймали («планы на выходные» → «в субботу
    # рыбалка»). Только текущая память: архивные факты в промпт не тащим, иначе
    # «забытое» возвращалось бы само. Нет индекса или модели — путь прежний.
    if words:
        for _score, fact in _semantic_hits(question, SEMANTIC_HITS):
            if fact not in seen:
                chosen.append(fact)
                seen.add(fact)
    if len(chosen) < SELECT_FLOOR_FACTS:
        for fact in reversed([f for group in data.values() for f in group]):
            if len(chosen) >= SELECT_FLOOR_FACTS:
                break
            if fact not in seen:
                chosen.append(fact)
                seen.add(fact)
    return _prompt_lines(chosen, SELECT_MAX_BYTES)


# --- запись -------------------------------------------------------------

def _render(items) -> str:
    """Файл целиком: заголовок и по строке на факт (всё в «Разное»)."""
    return _render_sections({DEFAULT_SECTION: list(items)} if items else {})


def _render_sections(data: dict) -> str:
    """Файл целиком: заголовок и секции с фактами.

    Пустые секции не пишем — файл остаётся коротким, а разбор всё равно терпимый.
    """
    blocks = []
    names = list(SECTIONS) + [name for name in data if name not in SECTIONS]
    for name in names:
        items = data.get(name) or []
        if not items:
            continue
        blocks.append("## %s\n\n%s" % (name, "\n".join("- " + fact for fact in items)))
    if not blocks:
        return HEADER + "\n"
    return HEADER + "\n\n" + "\n\n".join(blocks) + "\n"


def _write(items) -> None:
    """Запись плоского списка (совместимость): всё уходит в «Разное»."""
    _write_sections({DEFAULT_SECTION: list(items)} if items else {})


def _write_sections(data: dict) -> None:
    """Атомарная запись: обрыв не портит существующий файл."""
    target = file_path()
    temp = target.with_name(target.name + ".tmp")
    try:
        # newline="\n" — файл правят руками, и переводы строк не должны
        # зависеть от платформы (в блокноте CRLF тоже читается).
        with temp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(_render_sections(data))
            # fsync до replace: без него после сбоя питания поверх памяти мог
            # встать пустой или обрезанный файл (находка 27.11.2026).
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, target)
    except OSError as e:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        _log.warning("Память: запись не удалась (%s)", e.__class__.__name__)
        raise MemoryError("Не удалось сохранить память: %s" % e.__class__.__name__) from e


#: Сколько поколений копии держим: memory.md.bak (свежая) и memory.md.bak.1.
#: Одного поколения мало: следующая уборка затирала единственную копию.
BACKUP_GENERATIONS = 2


def _backup_paths() -> list:
    """Пути копий от свежей к старой: memory.md.bak, memory.md.bak.1, …"""
    base = file_path()
    return [
        base.with_name(base.name + ".bak" + ("" if index == 0 else ".%d" % index))
        for index in range(BACKUP_GENERATIONS)
    ]


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    """Пишет байты через временный файл рядом + fsync + os.replace."""
    temp = path.with_name(path.name + ".tmp")
    try:
        with temp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def backup() -> str:
    """Копия файла рядом (memory.md.bak) перед уборкой. Пусто — копировать нечего.

    Копия пишется атомарно (временный файл + fsync + replace): обрезанной копии,
    которая выглядит рабочей, быть не должно. Поколений — BACKUP_GENERATIONS:
    свежая в memory.md.bak, предыдущая в memory.md.bak.1.
    """
    try:
        data = file_path().read_bytes()
    except OSError:
        return ""
    if not data:
        return ""
    generations = _backup_paths()
    try:
        # Сдвигаем поколения (самое старое теряется): .bak → .bak.1
        for older, newer in zip(reversed(generations[1:]), reversed(generations[:-1])):
            if newer.exists():
                os.replace(newer, older)
        _write_bytes_atomic(generations[0], data)
    except OSError as e:
        _log.warning("Память: копия не сделана (%s)", e.__class__.__name__)
        return ""
    _log.info("Память: копия для отката обновлена (поколений: %d)", len(generations))
    return str(generations[0])


# --- архив памяти (просьба владельца 21.11.2026) --------------------------
# Зачем: уборка памяти сливает и иногда теряет факты (проверка 21.11.2026
# нашла 4 потерянных), а «вспомнить» — это поиск по текущей памяти и по её
# прошлым копиям. Копии лежат в отдельной папке и в промпт НЕ идут: их читают
# только по запросу через remember action=recall. Копия делается не чаще раза
# в день и только если память изменилась (сравниваем отпечаток файла).
#: Папка копий. Владелец 22.11.2026: «копии — в отдельную папку remembrance,
#: чтобы в папке Кары не было бардака» — то есть отдельная папка внутри
#: служебного каталога, а не файлы вперемешку с памятью и историей.
ARCHIVE_DIR_NAME = "remembrance"
#: Прежнее имя папки. Копии, сделанные до 22.11.2026, лежат в memory-archive:
#: при первом обращении переносим их в remembrance, чтобы история не пропала.
ARCHIVE_DIR_NAME_LEGACY = "memory-archive"
ARCHIVE_INDEX_NAME = "index.json"
#: Сколько копий хранить. По одной в день — год истории, это ~9 МБ текста.
ARCHIVE_KEEP = 365
#: Сколько фактов отдавать модели за один запрос «вспомнить».
RECALL_MAX_HITS = 12


def archive_dir() -> Path:
    """Папка архива памяти (создаётся по требованию)."""
    target = paths.DATA_DIR / ARCHIVE_DIR_NAME
    _migrate_legacy_archive(target)
    return target


#: Перенос прежней папки архива — единственная ЗАПИСЬ в архив, и зовут её откуда
#: угодно через archive_dir(), в том числе из фонового сборщика индекса памяти
#: (core/memory_index.py). Без замка два одновременных переноса теряли копию:
#: живой прогон 30.11.2026 (test_memory_archive.test_legacy_copy_is_recalled) —
#: фоновый сборщик читал архив ровно тогда, когда recall переносил старые копии.
_ARCHIVE_MIGRATE_LOCK = threading.Lock()


def _migrate_legacy_archive(target: Path) -> None:
    """Перенос под замком: вложенная логика — в _migrate_legacy_archive_locked."""
    with _ARCHIVE_MIGRATE_LOCK:
        _migrate_legacy_archive_locked(target)


def _migrate_legacy_archive_locked(target: Path) -> None:
    """Переносит копии из прежней папки memory-archive в remembrance.

    Папку переименовали 22.11.2026 по просьбе владельца. Обновление не должно
    стоить ему истории: копии переносим по одной, при совпадении имён ничего не
    затираем (вторая копия получает суффикс), строки индекса сливаем по имени
    файла. Прежнюю папку убираем только если она опустела.

    Функция терпимая: любая ошибка файловой системы — просто «не перенеслось»,
    архив продолжает работать по новому пути. Вызывается из archive_dir(),
    поэтому проверка дешёвая: сначала «а есть ли вообще прежняя папка».
    """
    old = paths.DATA_DIR / ARCHIVE_DIR_NAME_LEGACY
    try:
        if not old.is_dir():
            return
        names = sorted(item.name for item in old.iterdir() if item.is_file())
    except OSError:
        return
    if not names:
        # Пустая прежняя папка после переименования не нужна: убираем, если пусто.
        try:
            old.rmdir()
        except OSError:
            pass
        return
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    moved = 0
    renamed = {}  # прежнее имя -> имя после переноса
    for name in names:
        if name == ARCHIVE_INDEX_NAME:
            continue  # индекс обрабатываем после копий: он ссылается на них
        source = old / name
        destination = target / name
        try:
            if destination.exists():
                # Имя занято: сохраняем оба файла, иначе одна копия исчезнет.
                stem, suffix = os.path.splitext(name)
                counter = 2
                while destination.exists():
                    destination = target / ("%s-%d%s" % (stem, counter, suffix))
                    counter += 1
                renamed[name] = destination.name
            shutil.move(str(source), str(destination))
            moved += 1
        except OSError as e:
            _log.warning(
                "Архив памяти: %s не перенесён (%s)", name, e.__class__.__name__
            )
    _merge_legacy_index(old, target, renamed)
    try:
        old.rmdir()
    except OSError:
        pass
    if moved:
        _log.info(
            "Архив памяти: %d копий перенесено из %s в %s",
            moved, ARCHIVE_DIR_NAME_LEGACY, ARCHIVE_DIR_NAME,
        )


def _read_index_file(path: Path) -> list:
    """Строки индекса по явному пути; битый или отсутствующий — пустой список."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _merge_legacy_index(old: Path, target: Path, renamed: dict) -> None:
    """Сливает индекс прежней папки с новым, не теряя ни одной копии.

    Индекс переезжает вместе с копиями, но если в новой папке уже был свой
    индекс (копия делалась после обновления), строки объединяем по имени файла
    и сортируем по дате — иначе «вспомнить» увидит только часть копий.
    """
    source_index = old / ARCHIVE_INDEX_NAME
    if not source_index.is_file():
        return
    incoming = _read_index_file(source_index)
    for row in incoming:
        name = str(row.get("file") or "")
        if name in renamed:
            row["file"] = renamed[name]
    destination = target / ARCHIVE_INDEX_NAME
    existing = _read_index_file(destination) if destination.is_file() else []
    known = {str(row.get("file") or "") for row in existing}
    merged = existing + [row for row in incoming if str(row.get("file") or "") not in known]
    if not merged:
        return
    merged.sort(key=lambda row: (str(row.get("date") or ""), str(row.get("time") or "")))
    try:
        _write_archive_index_at(destination, merged)
        source_index.unlink(missing_ok=True)
    except OSError as e:
        _log.warning(
            "Архив памяти: индекс прежней папки не слит (%s)", e.__class__.__name__
        )


def _write_archive_index_at(path: Path, rows: list) -> None:
    """Атомарная запись индекса по явному пути (для слияния при переносе)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def _archive_index_path() -> Path:
    return archive_dir() / ARCHIVE_INDEX_NAME


def _read_archive_index() -> list:
    """Список копий архива. Битый или отсутствующий индекс — пустой список."""
    try:
        raw = _archive_index_path().read_text(encoding="utf-8")
    except OSError:
        return []
    try:
        rows = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return rows if isinstance(rows, list) else []


def _write_archive_index(rows: list) -> None:
    """Атомарная запись индекса: обрыв не оставит половину файла."""
    path = _archive_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prune_archive(rows: list) -> None:
    """Оставить только ARCHIVE_KEEP последних копий (список правится на месте)."""
    extra = len(rows) - ARCHIVE_KEEP
    if extra <= 0:
        return
    for row in rows[:extra]:
        try:
            (archive_dir() / str(row.get("file") or "")).unlink()
        except OSError:
            pass
    del rows[:extra]


def snapshot(force: bool = False, reason: str = "daily") -> str:
    """Сделать копию памяти в архив. Возвращает описание или пустую строку.

    Копия делается НЕ чаще раза в день и только если память изменилась:
    отпечаток файла сравнивается с последней копией. `force=True` — копировать
    даже сегодняшнюю (перед уборкой, чтобы было к чему вернуться).
    """
    with _LOCK:
        data = _read_bytes()
        if not data:
            return ""
        digest = _sha256(data)
        rows = _read_archive_index()
        last = rows[-1] if rows else {}
        if not force and last.get("sha256") == digest:
            return ""
        if not force and last.get("date") == time.strftime("%Y-%m-%d"):
            return ""
        stamp = time.strftime("%Y-%m-%d-%H%M%S")
        name = "memory-%s.md" % stamp
        target = archive_dir() / name
        # Имя с точностью до секунды: две копии подряд (force перед уборкой)
        # не должны затирать друг друга — тогда добавляем счётчик.
        counter = 2
        while target.exists():
            name = "memory-%s-%d.md" % (stamp, counter)
            target = archive_dir() / name
            counter += 1
        temp = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + ".tmp")
            temp.write_bytes(data)
            os.replace(temp, target)
        except OSError as e:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            _log.warning("Архив памяти: копия не создана (%s)", e.__class__.__name__)
            return ""
        sections = _parse_sections(_decode(data))
        count = sum(len(items) for items in sections.values())
        rows.append(
            {
                "date": time.strftime("%Y-%m-%d"),
                "time": time.strftime("%H:%M:%S"),
                "file": name,
                "bytes": len(data),
                "facts": count,
                "sha256": digest,
                "reason": reason,
            }
        )
        _prune_archive(rows)
        try:
            _write_archive_index(rows)
        except OSError as e:
            _log.warning("Архив памяти: индекс не записан (%s)", e.__class__.__name__)
            # Копия без строки в индексе — мусор: её никто не найдёт при
            # «вспомнить». Убираем, чтобы папка не росла впустую.
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            return ""
        _log.info("Архив памяти: копия %s (%d фактов, %d байт)", name, count, len(data))
        return "Копия памяти сохранена: %s (%d %s)" % (name, count, _facts_word(count))


def archive_list() -> list:
    """Копии архива: дата, файл, число фактов, размер."""
    return [dict(row) for row in _read_archive_index()]


def archive_stats() -> str:
    """Человеческая сводка архива — для настроек и проверок."""
    rows = _read_archive_index()
    if not rows:
        return "Архив памяти пуст."
    total = sum(int(row.get("bytes") or 0) for row in rows)
    return "Архив памяти: %d %s, %.1f КБ, с %s по %s." % (
        len(rows),
        _copies_word(len(rows)),
        total / 1024.0,
        rows[0].get("date", "?"),
        rows[-1].get("date", "?"),
    )


def _semantic_hits(query: str, limit: int, kind: str = "memory") -> list:
    """Похожие по смыслу фрагменты: [(похожесть, текст)].

    Модуль индекса подключаем лениво: без модели и без индекса память обязана
    работать как раньше, по словам. Любая его ошибка — не повод терять память.
    ``kind`` — «memory» (текущие факты, для промпта) или «archive» (прошлые копии).
    """
    try:
        from . import memory_index

        return memory_index.search(query, limit=limit, kind=kind)
    except Exception as e:  # noqa: BLE001 — семантика не важнее памяти
        _log.debug("Семантический поиск не сработал: %s", e.__class__.__name__)
        return []


def _recall_hits(words: set, facts_list: list, limit: int) -> list:
    """Факты, в которых есть слова запроса. Сортировка — по числу совпадений."""
    scored = []
    for fact in facts_list:
        score = 0
        for word in _words(fact):
            for needle in words:
                if _related(word, needle):
                    score += 1
                    break
        if score:
            scored.append((score, fact))
    scored.sort(key=lambda item: -item[0])
    return [fact for _score, fact in scored[:limit]]


def _archive_recall(words: set, limit: int) -> list:
    """Поиск по прошлым копиям. Возвращает [(дата, факт)] без повторов."""
    seen = set()
    found = []
    for row in reversed(_read_archive_index()):
        try:
            text = (archive_dir() / str(row.get("file") or "")).read_text(encoding="utf-8")
        except OSError:
            continue
        for group in _parse_sections(text).values():
            for fact in group:
                if fact in seen:
                    continue
                if not _recall_hits(words, [fact], 1):
                    continue
                seen.add(fact)
                found.append((str(row.get("date") or "?"), fact))
                if len(found) >= limit:
                    return found
    return found


def recall(query: str = "", deep: bool = False) -> str:
    """Вспомнить: поиск по текущей памяти, при deep — и по прошлым копиям.

    Ничего не меняет. Текущая память ищется ВСЕГДА (в промпт попадает лишь
    выборка), архив — по запросу или если в текущей памяти ничего не нашлось.
    Кроме слов работает и смысл: «планы на выходные» находит «в субботу рыбалка».
    """
    words = _question_words(str(query or ""))
    if not words:
        return "Вспомнить: назовите слова, по которым искать."
    hits = _recall_hits(words, facts(), RECALL_MAX_HITS)
    parts = []
    if hits:
        parts.append("В текущей памяти:")
        parts.extend("- " + fact for fact in hits)
    semantic = [
        fact for _score, fact in _semantic_hits(query, SEMANTIC_HITS) if fact not in hits
    ]
    if semantic:
        # Отдельным разделом: человек видит, что это догадка по смыслу, а не
        # точное совпадение слов.
        parts.append("Похоже по смыслу:")
        parts.extend("- " + fact for fact in semantic)
    if deep or not hits:
        archived = _archive_recall(words, RECALL_MAX_HITS)
        if archived and hits:
            # Копия содержит то же, что текущая память. Не повторяем уже
            # показанные факты: иначе ответ «вспомнить» дублирует сам себя.
            known = {_normalize(fact).casefold() for fact in hits}
            archived = [
                (date, fact)
                for date, fact in archived
                if _normalize(fact).casefold() not in known
            ]
        if not archived and deep:
            # Словами в архиве не нашлось — пробуем по смыслу: месяцы истории
            # пересказываются иначе, чем записаны.
            guessed = [
                fact
                for _score, fact in _semantic_hits(query, SEMANTIC_HITS, kind="archive")
            ]
            if guessed:
                parts.append("Похоже по смыслу в прошлых копиях:")
                parts.extend("- " + fact for fact in guessed)
        if archived:
            parts.append("В прошлых копиях памяти:")
            parts.extend("- [%s] %s" % (date, fact) for date, fact in archived)
    if not parts:
        return "По запросу ничего не нашла ни в памяти, ни в её копиях."
    return "\n".join(parts)


# --- нормализация и лимиты ---------------------------------------------

def _normalize(fact) -> str:
    """Один факт одной строкой: переводы строк и лишние пробелы — в пробел."""
    return _strip_marker(" ".join(str(fact or "").split()))


def _truncate(fact: str) -> str:
    """Слишком длинный факт обрезаем с пометкой «…», а не отвергаем."""
    if len(fact) <= MAX_FACT_CHARS:
        return fact
    return fact[: MAX_FACT_CHARS - 1].rstrip() + "…"


def _same(first: str, second: str) -> bool:
    """Факты совпадают без учёта регистра и лишних пробелов."""
    return _normalize(first).casefold() == _normalize(second).casefold()


def _find(items, needle: str):
    """Индекс первого факта, содержащего подстроку; None, если не нашлось."""
    low = needle.casefold()
    for index, fact in enumerate(items):
        if low in fact.casefold():
            return index
    return None


def _short(text: str, limit: int = 60) -> str:
    """Короткое представление фрагмента для ответа пользователю (не для лога)."""
    flat = " ".join(text.split())
    return flat[:limit] + ("…" if len(flat) > limit else "")


def _file_size(items) -> int:
    return len(_render(items).encode("utf-8"))


def _file_size_of(data: dict) -> int:
    return len(_render_sections(data).encode("utf-8"))


def _section_name(section) -> str:
    """Имя секции из аргумента: пустое и незнакомое — «Разное»."""
    text = str(section or "").strip()
    for known in SECTIONS:
        if text.casefold() == known.casefold():
            return known
    return DEFAULT_SECTION


def _section_size(data: dict, name: str) -> int:
    items = data.get(name) or []
    if not items:
        return 0
    return len(("\n".join("- " + fact for fact in items)).encode("utf-8"))


def _words(text: str) -> set:
    """Значимые слова строки: цифры и буквы, от трёх знаков."""
    return set(re.findall(r"[a-zа-яё0-9]{3,}", str(text).casefold()))


def _related(first: str, second: str) -> bool:
    """Слова об одной основе: «Марину» и «Марина» — одно слово.

    Русский язык флективный, и сравнение целиком промахивалось: на вопрос
    «напомни про Марину» память не находила факт со словом «Марина» (живая
    проверка 17.11.2026). Сравниваем по началу слова — это дешёвая замена
    стеммингу без внешних библиотек.
    """
    stem = min(5, len(first), len(second))
    if stem < 4:
        return False
    return first[:stem] == second[:stem]


def _word_hits(words: set, text: str) -> bool:
    """Есть ли в тексте слово, родственное хотя бы одному слову вопроса."""
    for word in _words(text):
        for needle in words:
            if _related(word, needle):
                return True
    return False


def _similar(first: str, second: str) -> float:
    """Доля общих слов к меньшему из фактов (0..1) — «почти то же самое»."""
    left, right = _words(first), _words(second)
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def _near_duplicate(data: dict, text: str):
    """(секция, индекс, старый факт), если новый почти совпадает с ним."""
    for name, items in data.items():
        for index, old in enumerate(items):
            if _similar(text, old) >= NEAR_DUPLICATE:
                return name, index, old
    return None


def _fidelity(old_items: list, new_items: list) -> float:
    """Насколько новый текст сохраняет СТАРЫЕ факты (0..1).

    Для каждого старого факта ищем самый похожий новый и берём среднее. Уборка
    не имеет права переписывать память «своими словами»: владелец потерял бы
    свои формулировки и не заметил этого. Порог — FIDELITY_MIN.
    """
    if not old_items:
        return 1.0
    if not new_items:
        return 0.0
    scores = [max((_similar(old, new) for new in new_items), default=0.0) for old in old_items]
    return sum(scores) / len(scores)


def _find_in_sections(data: dict, needle: str):
    """(секция, индекс) первого факта с подстрокой; None, если не нашлось."""
    low = needle.casefold()
    for name, items in data.items():
        for index, fact in enumerate(items):
            if low in fact.casefold():
                return name, index
    return None


def _ru(value: int) -> str:
    """Число по-русски: «32 000» — разряды через пробел, а не 32000."""
    return "{:,}".format(int(value)).replace(",", " ")


def _facts_word(count: int) -> str:
    """«1 факт», «2 факта», «400 фактов» — отказ должен читаться по-русски."""
    if count % 10 == 1 and count % 100 != 11:
        return "факт"
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return "факта"
    return "фактов"


def _copies_word(count: int) -> str:
    """«1 копия», «2 копии», «5 копий» — про архив, а не про факты."""
    if count % 10 == 1 and count % 100 != 11:
        return "копия"
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return "копии"
    return "копий"


def _full_bytes_reply(used: int, limit: int) -> str:
    """Отказ при заполненной памяти (размер). Текст читает МОДЕЛЬ, не человек.

    Поэтому он объясняет, что случилось и что делать дальше: назвать человеку,
    что можно забыть, дождаться ответа и только потом писать снова. Никаких
    «WinError», трейсбеков и голых чисел без объяснения.
    """
    return (
        "Память заполнена: занято %s из %s (это весь объём долгой памяти), новый факт "
        "не влез. Старые факты не тронуты. Скажи человеку, что можно забыть, дождись "
        "его ответа, вызови remember с action=forget для ненужного факта — и сразу "
        "после этого запиши новый." % (_ru(used), _ru(limit))
    )


def _full_facts_reply(limit: int) -> str:
    """Отказ при заполненной памяти (число записей) — тем же человеческим языком."""
    return (
        "Память заполнена: в ней уже %s %s — это мой потолок по числу записей, "
        "новый факт не влез. Старые факты не тронуты. Скажи человеку, что можно "
        "забыть, дождись его ответа, вызови remember с action=forget для ненужного "
        "факта — и сразу после этого запиши новый." % (_ru(limit), _facts_word(limit))
    )


def _section_full_reply(name: str, used: int, limit: int) -> str:
    """Отказ при заполненной СЕКЦИИ: у каждой свой потолок (просьба владельца).

    Текст читает модель, поэтому он объясняет, что делать: уплотнить секцию
    (уборка) или уточнить существующий факт заменой, а не дописывать встык.
    """
    return (
        "Секция «%s» заполнена: занято %s из %s байт, новый факт не влез. "
        "Остальные секции и старые факты не тронуты. Скажи человеку, что в этой "
        "секции пора уплотнить: вызови remember с action=replace для уточнения "
        "похожего факта или action=forget для ненужного — и запиши новый."
        % (name, _ru(used), _ru(limit))
    )


def _assignment_looks_secret(token: str) -> bool:
    """После «:» или «=» любой одиночный токен считаем значением секрета.

    «пароль = qwerty» — это пароль, даже если в нём нет цифр. Обычные фразы
    вроде «часто меняет пароли» сюда не попадают: в них нет присвоения.
    """
    return bool(token.strip().strip("«»\"'.,;:!?)"))


def _value_looks_secret(token: str) -> bool:
    """Похоже ли значение после метки на секрет, если присвоения нет.

    «PIN 4321», «token 8f3a9b2c1d» — да. «часто меняет пароли» — нет: там
    после метки идёт обычное слово, а не значение.
    """
    value = token.strip().strip("«»\"'.,;:!?)")
    if not value:
        return False
    return any(ch.isdigit() for ch in value) or len(value) >= 12


def looks_like_secret(text: str) -> bool:
    """Ключ, пароль или токен — такое память не хранит."""
    if not text:
        return False
    value = str(text)
    if _KEY_RE.search(value) or _TOKEN_RE.search(value) or _PEM_RE.search(value):
        return True
    for match in _LABELED_RE.finditer(value):
        if _assignment_looks_secret(match.group(1)):
            return True
    for match in _LABEL_SPACE_RE.finditer(value):
        if _value_looks_secret(match.group(1)):
            return True
    return False


# --- публичный API ------------------------------------------------------

def add(fact: str, section=None) -> str:
    """Добавляет факт в секцию. Возвращает короткий человеческий результат.

    Детерминированность (просьба владельца): решение принимает КОД, а не
    пожелание в промпте. Точный дубль не пишем; почти-дубль не подменяем молча,
    а называем модель — уточнение делается явным `replace`, и старая
    формулировка не теряется случайно.
    """
    text = _normalize(fact)
    if not text:
        return "Пустой факт — записывать нечего"
    if looks_like_secret(text):
        _log.info("Память: факт отклонён как секрет (%d символов)", len(text))
        return "Не буду хранить ключи и пароли"
    text = _truncate(text)
    name = _section_name(section)
    with _LOCK:
        data = _parse_sections(_decode(_read_bytes()))
        if any(_same(text, old) for group in data.values() for old in group):
            return "Это уже записано"
        # Почти-дубль НЕ блокирует запись (иначе живые факты про одно и то же
        # перестали бы сохраняться), но о нём честно сообщаем: уточнение делается
        # явным replace, и старая формулировка не теряется молча.
        near = _near_duplicate(data, text)
        total = sum(len(group) for group in data.values())
        if total >= MAX_FACTS:
            # Молча вытеснять старое нельзя: пользователь должен знать, что память полна.
            _log.info("Память: отказ — лимит фактов (%d)", MAX_FACTS)
            return _full_facts_reply(MAX_FACTS)
        used = _file_size_of(data)
        line_bytes = len(("- " + text + "\n").encode("utf-8"))
        if used + line_bytes > MAX_MEMORY_BYTES:
            _log.info("Память: отказ — лимит размера (занято %d из %d байт)",
                      used, MAX_MEMORY_BYTES)
            return _full_bytes_reply(used, MAX_MEMORY_BYTES)
        cap = SECTION_LIMITS.get(name, MAX_MEMORY_BYTES)
        section_used = _section_size(data, name)
        if section_used + line_bytes > cap:
            _log.info("Память: отказ — потолок секции «%s» (%d из %d байт)",
                      name, section_used, cap)
            return _section_full_reply(name, section_used, cap)
        data.setdefault(name, []).append(text)
        _write_sections(data)
    _log.info("Память: факт добавлен (%d символов), всего %d", len(text), total + 1)
    if near is not None:
        return (
            "Запомнила: %s (похоже на «%s» — если это уточнение, вызови replace)"
            % (text, _short(near[2], 40))
        )
    return "Запомнила: " + text


def replace(fragment: str, new_fact: str) -> str:
    """Заменяет первый факт с фрагментом. Возвращает результат словами."""
    needle = _normalize(fragment)
    if not needle:
        return "Не поняла, какой факт заменить"
    text = _normalize(new_fact)
    if not text:
        return "Пустой факт — записывать нечего"
    if looks_like_secret(text):
        _log.info("Память: замена отклонена — новый факт похож на секрет")
        return "Не буду хранить ключи и пароли"
    text = _truncate(text)
    with _LOCK:
        data = _parse_sections(_decode(_read_bytes()))
        found = _find_in_sections(data, needle)
        if found is None:
            return "Не нашла факт с «%s»" % _short(needle)
        name, index = found
        others = [
            fact
            for group_name, group in data.items()
            for position, fact in enumerate(group)
            if not (group_name == name and position == index)
        ]
        if any(_same(text, old) for old in others):
            return "Это уже записано"
        data[name][index] = text
        _write_sections(data)
    _log.info("Память: факт заменён (%d символов), всего %d",
              len(text), sum(len(g) for g in data.values()))
    return "Заменила: " + text


def forget(fragment: str) -> str:
    """Удаляет все факты с фрагментом. Возвращает результат словами."""
    needle = _normalize(fragment)
    if not needle:
        # Пустой фрагмент стёр бы всю память разом — это явно не то, чего хотели.
        return "Не поняла, что забыть"
    with _LOCK:
        data = _parse_sections(_decode(_read_bytes()))
        total = sum(len(group) for group in data.values())
        low = needle.casefold()
        removed = 0
        for name in list(data):
            kept = [fact for fact in data[name] if low not in fact.casefold()]
            removed += len(data[name]) - len(kept)
            data[name] = kept
        if not removed:
            return "Не нашла факт с «%s»" % _short(needle)
        _write_sections(data)
    _log.info("Память: забыто фактов %d, осталось %d", removed, total - removed)
    return "Забыла фактов: %d" % removed


def clear() -> None:
    """Очищает память: файл остаётся, фактов нет."""
    with _LOCK:
        _write_sections({})
    _log.info("Память: очищена")


def replace_all(text: str) -> str:
    """Перезаписывает память целиком — для УБОРКИ (просьба владельца).

    Проверки жёсткие: уборка не имеет права терять факты. Пишем только если
    новый текст разбирается, не похож на секрет, не «схлопнулся» по числу фактов
    и по объёму и влезает в потолок. Перед записью — копия memory.md.bak.
    """
    data = _parse_sections(_decode(str(text or "").encode("utf-8")))
    new_items = [fact for group in data.values() for fact in group]
    if not new_items:
        return "Уборка отменена: новый текст памяти пуст"
    if any(looks_like_secret(fact) for fact in new_items):
        return "Уборка отменена: в новом тексте есть похожее на секрет"
    old_items = facts()
    if old_items:
        if len(new_items) < max(1, len(old_items) // 2):
            return "Уборка отменена: фактов стало вдвое меньше — похоже на потерю"
        old_chars = sum(len(fact) for fact in old_items)
        new_chars = sum(len(fact) for fact in new_items)
        if new_chars < old_chars * 0.4:
            return "Уборка отменена: текст памяти схлопнулся — похоже на потерю"
        fidelity = _fidelity(old_items, new_items)
        if fidelity < FIDELITY_MIN:
            _log.warning("Уборка: формулировки сохранены лишь на %.2f — отменяю", fidelity)
            return (
                "Уборка отменена: формулировки изменились слишком сильно (сохранено "
                "%.0f%%) — так память теряет смысл. Старый файл не тронут."
                % (fidelity * 100)
            )
    if _file_size_of(data) > MAX_MEMORY_BYTES:
        return "Уборка отменена: новый текст больше потолка памяти"
    with _LOCK:
        backup()
        _write_sections(data)
    _log.info("Память: уборка записана (было %d фактов, стало %d)",
              len(old_items), len(new_items))
    return "Память уплотнена: было %d фактов, стало %d" % (len(old_items), len(new_items))


def stats() -> dict:
    """Сводка для проверок и трея: по секциям, всего и сколько уходит в промпт."""
    data = _parse_sections(_decode(_read_bytes()))
    return {
        "sections": {name: len(items) for name, items in data.items()},
        "facts": sum(len(items) for item in [data] for items in item.values()),
        "bytes": _file_size_of(data),
        "prompt_bytes": len(select("").encode("utf-8")),
    }


def describe() -> str:
    """Человеческая сводка для трея: сколько фактов и когда обновлялось."""
    with _LOCK:
        items = facts()
    if not items:
        return "Память пуста: 0 фактов."
    try:
        stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime(file_path().stat().st_mtime))
    except OSError:
        stamp = "неизвестно"
    return "Фактов: %d из %d. Обновлено: %s." % (len(items), MAX_FACTS, stamp)
