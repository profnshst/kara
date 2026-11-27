"""Журнал действий Кары и копии файлов для отката.

Зачем: владелец даёт Каре настоящие инструменты (команды, файлы, фоновые задачи)
и должен видеть каждое её действие и уметь его откатить. Журнал — человекочитаемый
файл в каталоге данных, а `backup()` кладёт рядом с файлом копию «(бэкап …)» перед
любой записью.

Договорённости (важные, чтобы файл читался глазами):
* формат — обычный текст, НЕ JSONL: заголовок строки со временем, инструментом,
  режимом и тем, кто подтвердил, ниже — аргументы и результат;
* содержимое ключей API, паролей и токенов в журнал не попадает НИКОГДА: значения
  маскируются и по именам полей, и внутри текста (sk-…, «token=…», Bearer, --password);
* ротация: держим не больше MAX_ENTRIES записей и MAX_BYTES байт, старые записи
  обрезаются при записи, а файл перезаписывается только когда порог превышен;
* запись потокобезопасна (RLock) и никогда не ломает вызов инструмента: любая
  ошибка записи — только warning в лог приложения;
* ошибка копирования тоже не мешает записи файла, но попадает в журнал как ok=False.

Потолок размера копируемого файла берём из core/tools/limits.py на момент вызова
(WRITE_MAX_BYTES), чтобы его можно было менять в одном месте.
"""

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from .. import log, paths
from . import limits

_log = log.get("kara.tools.journal")

JOURNAL_NAME = "journal.log"

#: Сколько записей и байт держим в журнале.
MAX_ENTRIES = 2000
MAX_BYTES = 512 * 1024
#: Сколько символов аргументов и результата печатаем в одной записи.
TRUNCATE = 500

#: Ключи API (sk-…): значение в журнал не попадает никогда.
_KEY_RE = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")
#: «Authorization: Bearer <токен>».
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._\-+/=]{6,}")
#: Имена полей, значение которых маскируем всегда.
_LABEL = (
    r"(?:api[\s_\-]?key|apikey|access[\s_\-]?token|refresh[\s_\-]?token|token|"
    r"secret|password|passwd|pwd|пароль|токен|секрет|пин|pin)"
)
#: «token=…», «пароль: …», «api_key = …» — метка, разделитель и значение.
_LABELED_RE = re.compile(r"(?i)(?<![A-Za-z])(%s)(\s*[:=]\s*)(\S+)" % _LABEL)
#: «--password value» — значение длинной опции командной строки.
_OPTION_RE = re.compile(r"(?i)((?:--|-)(?:%s))\s+(\S+)" % _LABEL)
#: Имя поля в аргументах — «жёсткое» (маскируем значение всегда) …
_SECRET_KEY_RE = re.compile(r"(?i)%s" % _LABEL)
#: … и «мягкое»: «key»/«ключ» маскируем только если значение похоже на секрет.
_WEAK_KEY_RE = re.compile(r"(?i)(key|ключ)")

_LOCK = threading.RLock()
#: Счётчик записей для ротации: считается один раз, дальше инкрементируется.
_state = {"count": None}


# --- путь и служебные помощники -----------------------------------------

def journal_path() -> Path:
    """Путь журнала в каталоге данных (каталог создаётся)."""
    return paths.resolve(JOURNAL_NAME)


def _write_limit() -> int:
    """Потолок размера копируемого файла (из limits, на момент вызова)."""
    try:
        return int(getattr(limits, "WRITE_MAX_BYTES", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _flatten(text, limit: int = TRUNCATE) -> str:
    """Одна строка без переводов строк, обрезанная до limit символов."""
    flat = " ".join(str(text or "").split())
    return flat[:limit] + ("…" if len(flat) > limit else "")


def _blocks(text: str) -> list:
    """Записи файла: блоки, разделённые пустой строкой."""
    return [block for block in text.split("\n\n") if block.strip()]


def _read_all() -> str:
    try:
        return journal_path().read_text(encoding="utf-8")
    except OSError:
        return ""


def _reset_cache() -> None:
    """Забывает счётчик записей: нужен тестам и после внешней правки файла."""
    with _LOCK:
        _state["count"] = None


# --- маскирование секретов ----------------------------------------------

def _value_is_secretish(value) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(_KEY_RE.search(text)) or (len(text) >= 16 and " " not in text)


#: «Голый» длинный токен без метки (например токен моста): 40+ символов
#: [A-Za-z0-9_-] без пробелов. Маскируем только такую строку целиком; пути,
#: имена файлов и хеши отсекают проверки ниже — их портить нельзя.
_BARE_TOKEN_RE = re.compile(r"(?<![\w.\-\\/:])([A-Za-z0-9_\-]{40,})(?![\w.\-\\/:])")
#: Длины хешей (md5/sha1/sha256/sha512) — это не секреты, их не прячем.
_HASH_LENGTHS = (32, 40, 64, 128)


def _is_hash_like(token: str) -> bool:
    """Похоже на хеш: только hex-цифры и «круглая» длина."""
    return len(token) in _HASH_LENGTHS and all(
        char in "0123456789abcdefABCDEF" for char in token
    )


def _mask_bare_tokens(text: str) -> str:
    """Прячет длинные случайные токены, у которых нет метки вроде «token=»."""

    def replace(match) -> str:
        token = match.group(1)
        return token if _is_hash_like(token) else "***"

    return _BARE_TOKEN_RE.sub(replace, text)


def _mask_text(text) -> str:
    """Прячет значения секретов внутри произвольной строки."""
    value = str(text or "")
    # Bearer/Basic проверяем раньше ключей: иначе от токена останется «sk-***».
    value = _BEARER_RE.sub(lambda m: m.group(1) + " ***", value)
    value = _KEY_RE.sub("sk-***", value)
    value = _LABELED_RE.sub(lambda m: m.group(1) + m.group(2) + "***", value)
    value = _OPTION_RE.sub(lambda m: m.group(1) + " ***", value)
    # Последним — «голые» токены: подписи у них нет, а длина выдаёт.
    return _mask_bare_tokens(value)


def _mask_value(value):
    if isinstance(value, dict):
        return {str(k): _mask_entry(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask_value(item) for item in value]
    if isinstance(value, str):
        return _mask_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return _mask_text(value)


def _mask_entry(key: str, value):
    if _SECRET_KEY_RE.search(key):
        return "***"
    if _WEAK_KEY_RE.search(key) and _value_is_secretish(value):
        return "***"
    return _mask_value(value)


def _render_args(args) -> str:
    """Аргументы одной строкой: компактный JSON с отсортированными ключами."""
    data = _mask_value(args if isinstance(args, dict) else {"args": args})
    try:
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        raw = str(data)
    return _flatten(raw)


# --- запись -------------------------------------------------------------

def _header(tool, mode, confirmed, ok, seconds) -> str:
    parts = [time.strftime("%d.%m.%Y %H:%M:%S"), _flatten(tool, 80) or "—"]
    parts.append("режим: " + (_flatten(mode, 40) or "—"))
    if confirmed:
        label = _flatten(_mask_text(confirmed), 60)
        # «Отказ» — это не подтверждение: пишем так, чтобы запись читалась сразу.
        if label == "отказ":
            parts.append("подтверждение: отказ человека")
        else:
            parts.append("подтвердил: " + label)
    try:
        if float(seconds or 0) > 0:
            parts.append("%.1f с" % float(seconds))
    except (TypeError, ValueError):
        pass
    if not ok:
        parts.append("ошибка")
    return " · ".join(parts)


def _render_record(tool, args, result, mode, confirmed, ok, seconds) -> str:
    return "\n".join(
        [
            _header(tool, mode, confirmed, ok, seconds),
            "  аргументы: " + _render_args(args),
            "  результат: " + (_flatten(_mask_text(result)) or "—"),
        ]
    ) + "\n\n"


def _needs_rotation(target: Path) -> bool:
    try:
        if target.stat().st_size > MAX_BYTES:
            return True
    except OSError:
        return False
    count = _state["count"]
    return count is not None and count > MAX_ENTRIES


def _rotate(target: Path) -> None:
    """Оставляет свежие записи: и по числу, и по размеру; пишет атомарно."""
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return
    blocks = _blocks(text)[-MAX_ENTRIES:]
    while blocks and len(("\n\n".join(blocks) + "\n").encode("utf-8")) > MAX_BYTES:
        blocks.pop(0)
    payload = "\n\n".join(blocks)
    if payload:
        payload += "\n"
    temp = target.with_name(target.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        os.replace(temp, target)
    except OSError as e:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        _log.warning("Журнал: ротация не удалась (%s)", e.__class__.__name__)
        return
    _state["count"] = len(blocks)
    _log.info("Журнал: ротация, осталось записей %d", len(blocks))


def _append(text: str) -> None:
    """Дописывает запись и, если порог превышен, обрезает старые."""
    target = journal_path()
    if _state["count"] is None:
        _state["count"] = len(_blocks(_read_all()))
    with target.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    _state["count"] += 1
    if _needs_rotation(target):
        _rotate(target)


def record(
    tool: str,
    args: dict,
    result: str,
    *,
    mode: str,
    confirmed: str = "",
    ok: bool = True,
    seconds: float = 0.0,
) -> None:
    """Записывает вызов инструмента в журнал.

    Подтверждено владельцем: журнал не должен ломать само действие, поэтому
    ошибки записи (нет прав, диск, занятая папка) только логируются.
    """
    text = _render_record(tool, args, result, mode, confirmed, ok, seconds)
    try:
        with _LOCK:
            _append(text)
    except Exception as e:  # noqa: BLE001 — журнал не важнее вызова инструмента
        _log.warning("Журнал: запись не удалась (%s)", e.__class__.__name__)


# --- чтение и очистка ---------------------------------------------------

def describe(limit: int = 40) -> str:
    """Последние записи журнала текстом (для окна трея)."""
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = 40
    blocks = _blocks(_read_all())
    if not blocks:
        return "Пока ничего не делала."
    last = blocks[-limit:]
    return "Журнал действий Кары: последние %d из %d.\n\n%s" % (
        len(last),
        len(blocks),
        "\n\n".join(last),
    )


def clear() -> None:
    """Очищает журнал; файл остаётся на месте, чтобы его можно было открыть."""
    try:
        with _LOCK:
            with journal_path().open("w", encoding="utf-8", newline="\n"):
                pass
            _state["count"] = 0
    except Exception as e:  # noqa: BLE001 — очистка не важнее работы ядра
        _log.warning("Журнал: очистка не удалась (%s)", e.__class__.__name__)


# --- копии для отката ---------------------------------------------------

def _unique_backup_path(source: Path) -> Path:
    """«имя (бэкап 05.11 18-40).ext» — уникально, прежние копии не трогаем."""
    stamp = time.strftime("%d.%m %H-%M")
    for attempt in range(1, 51):
        suffix = stamp if attempt == 1 else "%s-%d" % (stamp, attempt)
        candidate = source.with_name(
            "%s (бэкап %s)%s" % (source.stem, suffix, source.suffix)
        )
        if not candidate.exists():
            return candidate
    return source.with_name(
        "%s (бэкап %s-%d)%s" % (source.stem, stamp, int(time.time() * 1000) % 100000, source.suffix)
    )


def backup(path) -> "Path | None":
    """Копия файла для отката — вызывается ПЕРЕД записью/перезаписью.

    Возвращает путь копии или None: файла нет, это каталог, файл больше
    WRITE_MAX_BYTES или копирование не удалось. Никогда не бросает исключений —
    запись важнее копии, но о неудаче узнаёт журнал.
    """
    try:
        source = Path(path)
        if not source.is_file():
            return None
        size = source.stat().st_size
    except (TypeError, ValueError, OSError) as e:
        _log.warning("Копия: файл недоступен (%s)", e.__class__.__name__)
        return None

    limit = _write_limit()
    if limit > 0 and size > limit:
        record(
            "backup",
            {"path": str(source), "size": size},
            "копия не сделана: файл большой",
            mode="",
        )
        return None

    target = _unique_backup_path(source)
    try:
        shutil.copy2(source, target)
    except OSError as e:
        record(
            "backup",
            {"path": str(source)},
            "копия не удалась: %s" % e.__class__.__name__,
            mode="",
            ok=False,
        )
        return None
    _log.info("Копия для отката: %s", target.name)
    return target
