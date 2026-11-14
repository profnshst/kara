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

import os
import re
import threading
import time
from pathlib import Path

from . import log, paths

_log = log.get("kara.memory")

MEMORY_NAME = "memory.md"

#: Размер файла памяти (и текста, что идёт в промпт). Удвоен 14.11.2026 по просьбе
#: владельца: на 16 000 байтах Кара не смогла записать новые факты о здоровье
#: Анны и заставила удалять старые. Важно: это только потолок ЗАПИСИ — уже
#: лежащий memory.md читается как есть, ничего не обрезается и не переносится.
MAX_MEMORY_BYTES = 32_000
MAX_FACT_CHARS = 400       # длина одного факта
#: Сколько фактов храним. Удвоено вместе с байтами: при типичном факте в 40
#: символов (84 байта в файле) 200 фактов упирались ровно в прежние ~17 000
#: байт, и поднятие одного байтового лимита ничего бы не дало. Двойной лимит
#: фактов даёт ровно двукратную ёмкость при любой длине факта.
MAX_FACTS = 400

# Заголовок файла: load() его не отдаёт, в промпт уходят только факты.
HEADER = """\
# Память Кары
#
# Файл можно править руками: один факт — одна строка, начинающаяся с «- ».
# Строки, начинающиеся с «#», не читаются. Секреты тут хранить не нужно."""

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


def facts() -> list:
    """Факты памяти (для окна, трея и тестов). Битый файл не роняет вызов."""
    return _parse(_decode(_read_bytes()))


def _fit_bytes(text: str, limit: int) -> str:
    """Обрезает строку по границе символа, чтобы уложиться в лимит в байтах."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", "ignore")


def load() -> str:
    """Текст памяти для системного промпта: без заголовка, <= MAX_MEMORY_BYTES.

    Лимит здесь ТОТ ЖЕ, что у записи (MAX_MEMORY_BYTES), поэтому в промпт уходит
    вся память, которую разрешено хранить, — раньше лимита она не обрезается.
    Ничего не «уплотняем» и не переформатируем: файл читается как есть.

    Строки, похожие на секрет, пропускаем: их могли вписать в файл руками, а
    промпт уходит на сторону. Слишком длинный факт из правленого файла обрезаем:
    промпт должен оставаться коротким. Из самого файла ничего не удаляем —
    правки пользователя не должны пропадать (см. facts()).
    """
    lines: list = []
    used = 0
    for fact in facts():
        if looks_like_secret(fact):
            _log.warning(
                "Память: строка похожа на секрет — в промпт не пойдёт (%d символов)",
                len(fact),
            )
            continue
        line = "- " + _truncate(fact)
        size = len(line.encode("utf-8")) + 1
        if used + size > MAX_MEMORY_BYTES:
            if not lines:
                # Один гигантский факт из правленого руками файла: режем по байтам.
                lines.append(_fit_bytes(line, MAX_MEMORY_BYTES))
            break
        lines.append(line)
        used += size
    return "\n".join(lines)


# --- запись -------------------------------------------------------------

def _render(items) -> str:
    """Файл целиком: заголовок и по строке на факт."""
    if not items:
        return HEADER + "\n"
    return HEADER + "\n\n" + "\n".join("- " + fact for fact in items) + "\n"


def _write(items) -> None:
    """Атомарная запись: обрыв не портит существующий файл."""
    target = file_path()
    temp = target.with_name(target.name + ".tmp")
    try:
        # newline="\n" — файл правят руками, и переводы строк не должны
        # зависеть от платформы (в блокноте CRLF тоже читается).
        with temp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(_render(items))
        os.replace(temp, target)
    except OSError as e:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        _log.warning("Память: запись не удалась (%s)", e.__class__.__name__)
        raise MemoryError("Не удалось сохранить память: %s" % e.__class__.__name__) from e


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

def add(fact: str) -> str:
    """Добавляет факт. Возвращает короткий человеческий результат."""
    text = _normalize(fact)
    if not text:
        return "Пустой факт — записывать нечего"
    if looks_like_secret(text):
        _log.info("Память: факт отклонён как секрет (%d символов)", len(text))
        return "Не буду хранить ключи и пароли"
    text = _truncate(text)
    with _LOCK:
        items = facts()
        if any(_same(text, old) for old in items):
            return "Это уже записано"
        if len(items) >= MAX_FACTS:
            # Молча вытеснять старое нельзя: пользователь должен знать, что память полна.
            _log.info("Память: отказ — лимит фактов (%d)", MAX_FACTS)
            return _full_facts_reply(MAX_FACTS)
        used = _file_size(items)
        if _file_size(items + [text]) > MAX_MEMORY_BYTES:
            _log.info("Память: отказ — лимит размера (занято %d из %d байт)",
                      used, MAX_MEMORY_BYTES)
            return _full_bytes_reply(used, MAX_MEMORY_BYTES)
        _write(items + [text])
    _log.info("Память: факт добавлен (%d символов), всего %d", len(text), len(items) + 1)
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
        items = facts()
        index = _find(items, needle)
        if index is None:
            return "Не нашла факт с «%s»" % _short(needle)
        if any(_same(text, old) for i, old in enumerate(items) if i != index):
            return "Это уже записано"
        items[index] = text
        _write(items)
    _log.info("Память: факт заменён (%d символов), всего %d", len(text), len(items))
    return "Заменила: " + text


def forget(fragment: str) -> str:
    """Удаляет все факты с фрагментом. Возвращает результат словами."""
    needle = _normalize(fragment)
    if not needle:
        # Пустой фрагмент стёр бы всю память разом — это явно не то, чего хотели.
        return "Не поняла, что забыть"
    with _LOCK:
        items = facts()
        low = needle.casefold()
        rest = [fact for fact in items if low not in fact.casefold()]
        if len(rest) == len(items):
            return "Не нашла факт с «%s»" % _short(needle)
        _write(rest)
    _log.info("Память: забыто фактов %d, осталось %d", len(items) - len(rest), len(rest))
    return "Забыла фактов: %d" % (len(items) - len(rest))


def clear() -> None:
    """Очищает память: файл остаётся, фактов нет."""
    with _LOCK:
        _write([])
    _log.info("Память: очищена")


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
