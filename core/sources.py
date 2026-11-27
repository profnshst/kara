"""След источников: откуда Кара взяла сказанное.

Зачем
-----
Владелец попросил: Кара должна помнить, откуда взято утверждение, и по просьбе
показать источник человеку — не мешая обычному разговору. Поэтому каждый ход,
где были поиск, открытая страница или страница из сообщения, оставляет
компактную запись: что искали, какие адреса встретились, короткая выдержка и
дата.

Чего здесь НЕТ (и не должно быть)
---------------------------------
Модуль только ПОМНИТ то, что уже было в руках. Он ничего не открывает в сети,
ничего не проверяет и ничего не показывает сам. Проверка «фраза ↔ источник» —
отдельная задача, и в этот модуль она не входит: иначе каждое утверждение
тянуло бы за собой открытие страниц, время и деньги.

Кто включает и выключает
------------------------
Запись уважает настройку ``sources_enabled``: при выключенной ``commit`` ничего
не пишет. Показ по просьбе («где это написано?») включает ядро — оно берёт
источники последнего хода через :func:`last_turn`.

Потолки
-------
След — это история запросов владельца, поэтому он не растёт бесконечно:
``MAX_RECORDS`` последних ходов и не старше ``sources_keep_days`` дней
(настройка, по умолчанию 30). И то и другое применяется при каждой записи.

Приватность
-----------
Файл лежит только в каталоге данных Кары (``sources.jsonl``) и никуда не
отправляется; содержимое следа в лог не пишется — адреса и запросы такие же
личные данные, как записи журнала действий.
"""

from __future__ import annotations

import datetime
import json
import os
import threading
from pathlib import Path

from . import log, paths

_log = log.get("kara.sources")

#: Имя файла следа в каталоге данных.
FILE_NAME = "sources.jsonl"
#: Потолок по числу ходов: старые уходят при записи.
MAX_RECORDS = 200
#: Сколько символов выдержки и заголовка храним на источник.
EXCERPT_LIMIT = 300
TITLE_LIMIT = 200
#: Сколько адресов храним в одной записи (поиск может вернуть много).
URLS_LIMIT = 10
#: Виды источников: поиск, открытая браузером страница, страница из сообщения,
#: прочитанный файл-вложение.
KINDS = ("search", "browser", "page", "file")

_DEFAULT_KEEP_DAYS = 30
#: Как часто делаем уборку следа. Раньше ``prune()`` звался на КАЖДОМ ходу, а он
#: читает и разбирает весь файл — лишняя работа на каждом ходу (аудит 27.11.2026).
#: Потолки (200 записей / 30 дней) при этом соблюдаются: за 10 ходов файл
#: подрастает максимум на десять строк.
PRUNE_EVERY = 10
_COMMITS_SINCE_PRUNE = 0
_LOCK = threading.Lock()
#: Источники текущего хода: пишутся на диск одним commit().
_BUFFER: list = []


def _now_iso() -> str:
    """Момент записи в местном времени со смещением (как в профилях голоса)."""
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def _clean(value, limit: int) -> str:
    """Строка без управляющих символов и лишних пробелов, обрезанная по лимиту."""
    text = "".join(" " if ch.isspace() else ch for ch in str(value or ""))
    text = "".join(ch for ch in text if ch.isprintable())
    text = " ".join(text.split())
    return text[:limit]


def _clean_urls(raw) -> list:
    """Адреса записи: строки, без повторов, в порядке появления, не больше лимита."""
    result = []
    seen = set()
    for item in raw or ():
        url = _clean(item, 500)
        if not url or url in seen:
            continue
        seen.add(url)
        result.append(url)
        if len(result) >= URLS_LIMIT:
            break
    return result


def store_path() -> Path:
    """Путь файла следа (в каталоге данных; в проверках — временный)."""
    return paths.resolve(FILE_NAME)


def add(kind: str, *, query: str = "", urls=(), title: str = "", excerpt: str = "") -> dict:
    """Кладёт источник в буфер текущего хода и возвращает запись.

    Ничего не пишет на диск: за ход источников бывает несколько, а запись
    должна быть одна — её делает :func:`commit`. Настройку ``sources_enabled``
    здесь не смотрим (это делает commit): буфер — просто память на время хода.
    """
    entry = {
        "kind": str(kind or "").strip().lower()[:20] or "page",
        "query": _clean(query, 500),
        "urls": _clean_urls(urls),
        "title": _clean(title, TITLE_LIMIT),
        "excerpt": _clean(excerpt, EXCERPT_LIMIT),
    }
    with _LOCK:
        _BUFFER.append(entry)
    return entry


def reset_buffer() -> None:
    """Забывает несохранённые источники (уборка на выходе и в проверках)."""
    with _LOCK:
        _BUFFER.clear()


def _settings() -> dict:
    """Настройки для потолков. Без модуля настроек живут умолчания."""
    try:
        from . import config

        values = config.load_settings()
        return values if isinstance(values, dict) else {}
    except Exception as e:  # noqa: BLE001 — след не важнее работы ядра
        _log.debug("Настройки для следа недоступны: %s", e.__class__.__name__)
        return {}


def _dedupe(entries) -> list:
    """Убирает повторы внутри хода: одинаковые записи и адреса в них."""
    result = []
    seen = set()
    for entry in entries:
        item = dict(entry)
        item["urls"] = _clean_urls(item.get("urls"))
        key = (item.get("kind"), item.get("query"), tuple(item["urls"]), item.get("title"))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def commit(keep_empty: bool = False) -> dict | None:
    """Записывает источники хода одной строкой JSONL. None — писать нечего.

    Выключенный след (``sources_enabled`` = нет) не пишет ничего и очищает
    буфер: иначе выключенная настройка копила бы данные в памяти до перезапуска.

    ``keep_empty`` — записать ход, в котором источников не было, пустой записью.
    Это нужно ядру: иначе «где это написано?» после честного ответа без поиска
    показывало бы источники ПРЕДЫДУЩЕГО хода и выглядело бы как свежий источник
    (нашла независимая проверка 23.11.2026).
    """
    with _LOCK:
        entries = _dedupe(_BUFFER)
        if not entries and not keep_empty:
            return None
        values = _settings()
        if not bool(values.get("sources_enabled", True)):
            _BUFFER.clear()
            return None
        _BUFFER.clear()
    record = {"ts": _now_iso(), "entries": entries}
    try:
        target = store_path()
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as e:
        _log.warning("След источников не записан: %s", e.__class__.__name__)
        return None
    # Уборку делаем не на каждом ходу, а раз в PRUNE_EVERY записей: prune читает
    # весь файл, и платить за это каждый раз незачем (аудит 27.11.2026).
    global _COMMITS_SINCE_PRUNE
    with _LOCK:
        _COMMITS_SINCE_PRUNE += 1
        need_prune = _COMMITS_SINCE_PRUNE >= PRUNE_EVERY
    if need_prune:
        prune()
    return record


def _read_records() -> list:
    """Все записи следа. Битые строки пропускаем: след не важнее работы."""
    target = store_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError:
        return []
    records = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            _log.debug("Строка следа источников не читается — пропускаю")
            continue
        if isinstance(item, dict) and isinstance(item.get("entries"), list):
            records.append(item)
    return records


def _write_records(records) -> bool:
    """Перезаписывает файл следа целиком (атомарно: временный + os.replace)."""
    target = store_path()
    temp = target.with_name(target.name + ".kara-tmp")
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            for item in records:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except OSError as e:
        _log.warning("След источников не переписан: %s", e.__class__.__name__)
        try:
            temp.unlink()
        except OSError:
            pass
        return False
    return True


def _age_days(stamp: str) -> float:
    """Сколько дней назад сделана запись. Непонятная дата — считаем свежей."""
    try:
        moment = datetime.datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return 0.0
    if moment.tzinfo is None:
        moment = moment.astimezone()
    now = datetime.datetime.now().astimezone()
    return max(0.0, (now - moment).total_seconds() / 86400.0)


def prune(keep_days: int | None = None) -> int:
    """Чистит след по потолкам: срок хранения и число записей.

    Возвращает число удалённых ходов. Файл переписывается только когда есть что
    убирать: обычный ход ничего лишнего не делает.
    """
    # Счётчик до следующей уборки: сюда же попадает и ручной вызов prune().
    global _COMMITS_SINCE_PRUNE
    with _LOCK:
        _COMMITS_SINCE_PRUNE = 0
    records = _read_records()
    if not records:
        return 0
    if keep_days is None:
        values = _settings()
        try:
            keep_days = int(values.get("sources_keep_days", _DEFAULT_KEEP_DAYS))
        except (TypeError, ValueError):
            keep_days = _DEFAULT_KEEP_DAYS
    keep_days = max(1, int(keep_days))
    fresh = [item for item in records if _age_days(item.get("ts")) <= keep_days]
    if len(fresh) > MAX_RECORDS:
        fresh = fresh[-MAX_RECORDS:]
    removed = len(records) - len(fresh)
    if removed <= 0:
        return 0
    if _write_records(fresh):
        _log.info("След источников: убрано старых записей — %d", removed)
        return removed
    return 0


def recent(limit: int = 10) -> list:
    """Последние ходы следа: [{"ts": ..., "entries": [...]}, ...]."""
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = 10
    records = _read_records()
    return records[-limit:]


def last_turn() -> list:
    """Источники последнего записанного хода ([] — следа нет).

    В каждую запись добавляется ``ts`` хода: вызывающему нужна дата, чтобы
    показать человеку «откуда и когда».
    """
    records = recent(1)
    if not records:
        return []
    record = records[-1]
    stamp = record.get("ts") or ""
    result = []
    for entry in record.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        item = dict(entry)
        item["ts"] = stamp
        result.append(item)
    return result


def clear() -> None:
    """Стирает след целиком (настройки, проверки, просьба владельца)."""
    reset_buffer()
    try:
        store_path().unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        _log.warning("След источников не удалён: %s", e.__class__.__name__)


__all__ = [
    "FILE_NAME",
    "MAX_RECORDS",
    "KINDS",
    "store_path",
    "add",
    "commit",
    "reset_buffer",
    "recent",
    "last_turn",
    "prune",
    "clear",
]
