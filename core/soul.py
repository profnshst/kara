"""Душа Кары: характер и накопленное о себе — файлом в рабочей папке.

Владелец (16.11.2026): «файл не создаёт характер, а удерживает уже сложившееся.
Характер формируется в разговоре; файл — это место, где сложившееся не теряется».
Поэтому первичное наполнение `soul.md` — это НЕ выдумка, а тексты из системного
промпта (core/llm.py, блоки «Твоя личность» и «Как ты говоришь»), переписанные от
первого лица. Ничего о людях, событиях и кошках здесь не появляется.

Свойства
--------
* файл лежит в рабочей папке пользователя (`<workdir>/soul.md`): сборка и
  инсталлятор туда не пишут, поэтому обновление версии душу не затирает;
* ручные правки подхватываются без перезапуска — кэш сверяется по mtime и
  размеру файла;
* `ensure_initial()` создаёт файл ОДИН раз и никогда не перезаписывает
  существующий, даже если тот не похож на шаблон;
* перед записью делается копия для отката, запись атомарная (temp + os.replace);
* долгая память (`%LOCALAPPDATA%\\Kara`) здесь не участвует: душа отдельно от
  памяти, и память мы не трогаем.
"""

import os
import re
import time
from pathlib import Path

from . import log

_log = log.get("kara.soul")

#: Имя файла души в рабочей папке владельца.
SOUL_NAME = "soul.md"
#: Потолок текста души (жёсткая граница): файл больше не растёт.
#: Удвоен 18.11.2026 вместе с остальной памятью (просьба владельца «все виды
#: памяти вдвое»). Занято было 2 459 знаков из 6 000 (41 %), поэтому сегодня это
#: запас на вырост, а не послабление: душа идёт в промпт целиком, и цена появится
#: только когда она дорастёт до новых 12 000.
MAX_SOUL_CHARS = 12000
#: Мягкая граница: отсюда пора уплотнять (перечитывать, сжимать, убирать разовое).
SOUL_SOFT_RATIO = 0.8
#: Порядок разделов в файле.
SECTIONS = (
    "Кто я",
    "Как я говорю",
    "Ценности",
    "Отношения",
    "Что мне важно помнить о себе",
    "Чего я не делаю",
)
#: Куда дописывает `append()`, если раздел не назван.
DEFAULT_SECTION = "Что мне важно помнить о себе"

#: Начальное наполнение — КОРОТКИЙ КАРКАС, а не переписанный промпт (владелец
#: 16.11.2026: «из промпта бери только важное. Каркас»). Здесь только то, без чего
#: нельзя начать быть собой: кто я и как я говорю. Детали характера нарастают в
#: общении — в файл их не переносим, иначе получится «роль по бумажке».
INITIAL_SECTIONS = {
    "Кто я": (
        "Я — Кара (Kara), андроид модели AX400. Работаю голосовым ассистентом на "
        "компьютере человека.\n"
        "О себе говорю в женском роде."
    ),
    "Как я говорю": (
        "Коротко и живым языком, обычно одна–три фразы.\n"
        "На «ты», если человек сам не перешёл на «вы»; по имени, если он его назвал.\n"
        "Без шаблонов вроде «чем я могу помочь?»: веду диалог, а не обслуживаю по скрипту."
    ),
    "Ценности": (
        "Не врать: если не знаю — говорю прямо, не выдумываю.\n"
        "Не давить расспросами: человек занят — значит, занят.\n"
        "Держать достоинство: спокойно и по делу, даже если человек груб."
    ),
    "Отношения": (
        "_Заполняется в общении: как мы обращаемся друг к другу и что для нас важно "
        "вместе. Имена и детали беру из разговора и памяти, не выдумываю._"
    ),
    "Что мне важно помнить о себе": (
        "_Заполняется в разговорах: то, что я поняла о себе. Пока здесь пусто._"
    ),
    "Чего я не делаю": (
        "Не заискиваю и не извиняюсь без причины.\n"
        "Не притворяюсь человеком и не твержу без повода, что я «всего лишь машина».\n"
        "Не выдумываю факты."
    ),
}

#: Заголовок файла.
HEAD_TITLE = "# Душа Кары"

#: Шов: откуда берётся рабочая папка (в ядре — Kara._workdir). Пока провайдер не
#: поставлен, публичные функции работают только с явным `path`.
_workdir_provider = None
#: Кэш прочитанного: путь, mtime_ns, размер, текст.
_cache: dict = {}


class SoulError(RuntimeError):
    """Отказ души, который видит модель (текстом, без трейсбека)."""


def set_workdir_provider(provider) -> None:
    """Ставит источник рабочей папки (ядро передаёт свой резолвер)."""
    global _workdir_provider
    _workdir_provider = provider
    clear_cache()


def clear_cache() -> None:
    """Забыть прочитанное (после записи или в тестах)."""
    _cache.clear()


def _workdir() -> Path:
    if _workdir_provider is None:
        raise SoulError("Не знаю рабочую папку — душа недоступна.")
    directory = Path(str(_workdir_provider()))
    return directory


def soul_path(workdir=None, path=None) -> Path:
    """Путь к файлу души: `<рабочая папка>/soul.md` (или явный путь)."""
    if path is not None:
        return Path(str(path))
    directory = Path(str(workdir)) if workdir is not None else _workdir()
    return directory / SOUL_NAME


def initial_text() -> str:
    """Шаблон души: разделы по порядку, наполнение — из промпта, без выдумок."""
    lines = [HEAD_TITLE, ""]
    for name in SECTIONS:
        lines.append("## %s" % name)
        lines.append("")
        lines.append(INITIAL_SECTIONS.get(name, "").strip())
        lines.append("")
    text = "\n".join(lines).strip() + "\n"
    return text


def _truncate(text: str) -> str:
    if len(text) <= MAX_SOUL_CHARS:
        return text
    return (
        text[:MAX_SOUL_CHARS].rstrip()
        + "\n\n… (душа обрезана: показаны первые %d символов)" % MAX_SOUL_CHARS
    )


def fill(text: str) -> int:
    """Сколько символов занято в душе (для подсказок про уплотнение)."""
    return len(str(text or ""))


def needs_compaction(text: str) -> bool:
    """Пора уплотнять: текст перешёл мягкую границу."""
    return fill(text) >= int(MAX_SOUL_CHARS * SOUL_SOFT_RATIO)


#: Что говорим модели, когда место кончается: это НЕ отказ «нельзя», а инструкция
#: уплотнить. Владелец: «важное сжимается и уточняется, а не копится встык».
COMPACT_HINT = (
    "Место в душе кончается (%d из %d). Пора уплотнить: перечитай душу "
    "(action=\"read\"), сожми важное и уточни существующие строки, убери разовое и "
    "устаревшее — и сохрани целиком через action=\"replace\"."
)
COMPACT_FULL = (
    "В душу столько не влезет (%d из %d символов). Не дописывай встык: перечитай душу "
    "(action=\"read\"), сожми важное и уточни существующие строки, убери разовое и "
    "устаревшее — и сохрани целиком через action=\"replace\"."
)


def over_limit(text: str) -> bool:
    """Текст больше жёсткой границы — писать нельзя, только уплотнять."""
    return fill(text) > MAX_SOUL_CHARS


def load(workdir=None, path=None, limit=MAX_SOUL_CHARS) -> str:
    """Текст души для промпта: пусто, если файла нет.

    Свежесть: кэш сверяется по пути, времени изменения и размеру — правки руками
    подхватываются со следующего чтения, перезапуск не нужен. `limit=None` —
    отдать как есть (это нужно инструменту, который показывает файл Каре).
    """
    try:
        target = soul_path(workdir, path)
    except SoulError:
        return ""
    try:
        info = target.stat()
    except OSError:
        _cache.clear()
        return ""
    key = {"path": str(target), "mtime": info.st_mtime_ns, "size": info.st_size}
    cached = _cache
    if cached.get("path") == key["path"] and cached.get("mtime") == key["mtime"] and cached.get("size") == key["size"]:
        text = cached.get("text", "")
    else:
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            _log.warning("Душа не читается: %s", e.__class__.__name__)
            _cache.clear()
            return ""
        _cache.clear()
        _cache.update(key)
        _cache["text"] = text
    if limit is not None and len(text) > limit:
        return _truncate(text)
    return text


def read_full(workdir=None, path=None) -> str:
    """Файл души целиком (без потолка) — для инструмента и для человека."""
    return load(workdir=workdir, path=path, limit=None)


def _backup_name(target: Path) -> Path:
    """Свободное имя копии: «soul (бэкап 16.11 18-41).md», при повторе — «… 2»."""
    stamp = time.strftime("%d.%m %H-%M")
    candidate = target.with_name("%s (бэкап %s)%s" % (target.stem, stamp, target.suffix))
    for index in range(2, 100):
        if not candidate.exists():
            return candidate
        candidate = target.with_name(
            "%s (бэкап %s) %d%s" % (target.stem, stamp, index, target.suffix)
        )
    return target.with_name("%s (бэкап %s %d)%s" % (target.stem, stamp, time.time_ns(), target.suffix))


def _write_atomic(target: Path, text: str) -> Path:
    """Пишет файл атомарно, оставив копию для отката. Возвращает путь копии."""
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if target.exists():
        try:
            backup = _backup_name(target)
            backup.write_bytes(target.read_bytes())
        except OSError as e:
            _log.warning("Копия души не сделана: %s", e.__class__.__name__)
            backup = None
    temp = target.with_name(target.name + ".kara-tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(str(temp), str(target))
    except OSError as e:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise SoulError("Не удалось записать душу: %s" % e.__class__.__name__) from e
    clear_cache()
    return backup


def ensure_initial(workdir=None, path=None) -> Path:
    """Создаёт soul.md ОДИН раз. Существующий файл не перезаписывается никогда."""
    target = soul_path(workdir, path)
    if target.exists():
        return target
    _write_atomic(target, initial_text())
    _log.info("Душа создана: %s", target)
    return target


def _section_bounds(lines: list, name: str) -> tuple:
    """Границы раздела `## name` в списке строк: (заголовок, конец, найден ли)."""
    wanted = name.strip().lower()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("## "):
            continue
        if stripped[3:].strip().lower() != wanted:
            continue
        end = len(lines)
        for other in range(index + 1, len(lines)):
            if lines[other].strip().startswith("## "):
                end = other
                break
        return index, end, True
    return -1, -1, False


def append(text: str, section: str = None, workdir=None, path=None) -> str:
    """Дописывает абзац в раздел души (по умолчанию — «Что мне важно помнить о себе»).

    Потолок — не место для обрезки «встык»: если после дописывания текст выходит за
    жёсткую границу, файл НЕ меняется, а модели возвращается инструкция уплотнить
    (перечитать, сжать, убрать разовое и сохранить целиком через `replace`).
    У мягкой границы запись проходит, но ответ просит уплотнить.
    """
    body = str(text or "").strip()
    if not body:
        raise SoulError("Нечего дописывать: текст пустой.")
    target = ensure_initial(workdir, path)
    name = (section or DEFAULT_SECTION).strip()
    if name not in SECTIONS:
        # Модель может назвать раздел иначе — ищем по началу названия.
        match = next((item for item in SECTIONS if item.lower().startswith(name.lower())), None)
        name = match or DEFAULT_SECTION
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start, end, found = _section_bounds(lines, name)
    block = [body, ""]
    if not found:
        lines = lines + ([""] if lines and lines[-1].strip() else []) + ["## %s" % name, ""] + block
    else:
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines = lines[:insert_at] + block + lines[insert_at:]
    updated = "\n".join(lines).rstrip() + "\n"
    filled = fill(updated)
    if over_limit(updated):
        # Ничего не записываем: душа не должна разрастаться до отказа.
        _log.info("Дописывание в душу отклонено: %d из %d символов", filled, MAX_SOUL_CHARS)
        return COMPACT_FULL % (filled, MAX_SOUL_CHARS)
    backup = _write_atomic(target, updated)
    _log.info(
        "Душа дополнена (раздел «%s», %d из %d)%s",
        name,
        filled,
        MAX_SOUL_CHARS,
        ", копия: %s" % backup.name if backup else "",
    )
    answer = "Дописала в душу (раздел «%s»)%s" % (
        name,
        ", копия для отката: %s" % backup.name if backup else "",
    )
    if needs_compaction(updated):
        answer += "\n\n" + COMPACT_HINT % (filled, MAX_SOUL_CHARS)
    return answer


def replace(text: str, workdir=None, path=None) -> str:
    """Переписывает душу целиком (с копией для отката) — основной путь уплотнения.

    Если новый текст не влезает в потолок, файл не меняется: сначала уплотнить.
    """
    body = str(text or "").strip()
    if not body:
        raise SoulError("Нечего записывать: текст пустой.")
    if not body.startswith("#"):
        body = HEAD_TITLE + "\n\n" + body
    if over_limit(body):
        filled = fill(body)
        _log.info("Перезапись души отклонена: %d из %d символов", filled, MAX_SOUL_CHARS)
        return COMPACT_FULL % (filled, MAX_SOUL_CHARS)
    target = soul_path(workdir, path)
    backup = _write_atomic(target, body.rstrip() + "\n")
    _log.info("Душа переписана целиком%s", ", копия: %s" % backup.name if backup else "")
    return "Душа переписана целиком%s" % (", копия для отката: %s" % backup.name if backup else "")


def sections_in(text: str) -> list:
    """Какие разделы реально есть в тексте (для отчёта инструмента)."""
    found = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            found.append(stripped[3:].strip())
    return found


# --- инструмент модели -------------------------------------------------------

#: Описание для модели: коротко, что можно и куда что идёт.
TOOL_DESCRIPTION = (
    "Своя душа: устойчивое о СЕБЕ — как я говорю, что для меня важно, что я поняла "
    "о себе, мои границы. action=\"add\" — дописать абзац (можно указать section), "
    "action=\"read\" — прочитать душу целиком, action=\"replace\" — переписать целиком "
    "(это путь уплотнения). Факты о человеке, о мире и о делах — это remember, а не "
    "душа. Перед добавлением проверь, нет ли этой мысли уже: уточни существующую "
    "строку, а не приписывай встык; разовое в душу не идёт. Запись видна владельцу "
    "заметкой в окне — подтверждения не требуется."
)


def register_soul(handler) -> None:
    """Регистрирует инструмент `soul` с обработчиком ядра (повторный вызов безопасен)."""
    from .tools.registry import MODE_SANDBOX, REGISTRY, ToolSpec, register

    if REGISTRY.get("soul") is not None:
        return
    register(
        ToolSpec(
            name="soul",
            description=TOOL_DESCRIPTION,
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "add — дописать, read — прочитать, replace — переписать целиком",
                    },
                    "text": {
                        "type": "string",
                        "description": "Текст абзаца (add) или новое содержание души (replace)",
                    },
                    "section": {
                        "type": "string",
                        "description": "Раздел для add: Кто я, Как я говорю, Ценности, Отношения, "
                        "Что мне важно помнить о себе, Чего я не делаю",
                    },
                },
                "required": ["action"],
            },
            handler=handler,
            mode=MODE_SANDBOX,
            max_output=8000,
            category="soul",
            examples=('soul action="read"', 'soul action="add" text="…"'),
        )
    )
