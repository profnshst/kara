"""Инструмент show_sources: «где это написано?» — источники последнего ответа.

Зачем отдельный инструмент: владелец попросил, чтобы Кара помнила, откуда взято
сказанное, и по просьбе показывала источник в окне — не мешая разговору. След
ведёт `core/sources.py` (его пишет ядро: поиск, открытые страницы, вложения), а
этот инструмент только просит ядро показать последний ход.

Чтение своего же следа — не действие над чужими данными: режим MODE_READ и
подтверждение не спрашивается. Ничего не открывается в сети: показываем ровно
то, что уже было в руках.

Модуль обязан работать и без ядра (проверки, отладка): тогда он честно отвечает
текстом, а окна не трогает.
"""

from .. import log, sources
from .registry import MODE_READ, REGISTRY, ToolSpec, register

_log = log.get("kara.tools.sources")

#: Ядро Кары: у него просим показать след (окно живёт там).
_CORE = None


def set_core(core) -> None:
    """Регистрирует ядро (у него инструмент просит показать источники)."""
    global _CORE
    _CORE = core


def _settings() -> dict:
    settings = getattr(_CORE, "settings", None)
    return settings if isinstance(settings, dict) else {}


def _summary_text() -> str:
    """Ответ без окна: что нашлось в следе (для проверок и отладки)."""
    entries = sources.last_turn()
    if not entries:
        return (
            "Не нашла, откуда это взято: в прошлом ответе не было ни поиска, "
            "ни открытых страниц."
        )
    kinds = []
    for entry in entries:
        kind = str(entry.get("kind") or "")
        if kind and kind not in kinds:
            kinds.append(kind)
    return "Источников в прошлом ходе: %d (%s)." % (len(entries), ", ".join(kinds))


def sources_tool(args, ctx=None) -> str:
    """Обработчик инструмента show_sources (аргументов не требует)."""
    core = _CORE
    show = getattr(core, "show_sources", None)
    if callable(show):
        try:
            return str(show(args if isinstance(args, dict) else {}))
        except Exception as e:  # noqa: BLE001 — след не важнее ответа
            _log.warning("Показ источников не удался: %s", e.__class__.__name__)
            return "Не смогла показать источники (%s)." % e.__class__.__name__
    # Ядра нет (проверки, отладка): окна тоже нет — отвечаем текстом.
    if not bool(_settings().get("sources_enabled", True)):
        return "След источников выключен в настройках."
    return _summary_text()


def register_sources() -> None:
    """Регистрирует инструмент источников (повторный вызов безопасен)."""
    if REGISTRY.get("show_sources") is not None:
        return
    register(
        ToolSpec(
            name="show_sources",
            description=(
                "Откуда взято сказанное: показать в окне источники последнего ответа — "
                "поисковый запрос, открытые страницы, ссылки и прочитанные файлы. "
                "Вызывай, когда человек спрашивает «где это написано?», «откуда ты знаешь?», "
                "«покажи источник». Ссылки голосом не читай."
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=sources_tool,
            mode=MODE_READ,
            category="sources",
        )
    )
