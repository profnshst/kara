# -*- coding: utf-8 -*-
"""Инструменты Кары для работы в ОТКРЫТОМ документе Word и Excel.

Владелец 03.12.2026: «надо сделать работу и в Word и в Excel» — чтобы Кара
работала вместе с ним в том документе, который у него открыт, а не только с
закрытыми файлами.

Два инструмента:

* ``live_document`` — посмотреть, что открыто, и прочитать документ (безопасно,
  без подтверждения);
* ``edit_live_document`` — записать текст в названное место (с подтверждением
  через то самое всплывающее окно и БЕЗ сохранения: сохраняет владелец).

Движок — ``core/live_office.py`` (COM через GetActiveObject). Инструменты только
переводят его ответы в человеческий текст.
"""

from .. import live_office
from .limits import READ_OUTPUT_LIMIT as TOOL_OUTPUT_LIMIT
from .registry import MODE_SANDBOX, REGISTRY, ToolSpec, register

#: Сколько знаков документа отдавать модели: больше ей не нужно, а контекст дорог.
READ_LIMIT = 6000


def live_document(args: dict, ctx) -> str:
    """Что открыто в Word/Excel; при желании — прочитать абзац или диапазон."""
    app = str(args.get("app") or "").strip()
    target = str(args.get("target") or "").strip()
    if not live_office.app_key(app):
        raise live_office.LiveError("Назови приложение: word или excel.")
    # Никаких выводов по проверке процессов: она в окружении Кары ненадёжна (живой
    # случай 03.12.2026 — Word открыт, а редактор отвечал «процесса нет»). Спрашиваем
    # само приложение, а причину отказа показываем как есть.
    try:
        state = live_office.info(app)
    except live_office.LiveError as error:
        return str(error)
    if not state.get("running"):
        return "%s не отдал документ." % live_office.title(app)
    head = live_office.describe(app)
    if not target and not args.get("read"):
        return head
    try:
        text = live_office.read(app, target)
    except live_office.LiveError as error:
        return "%s\n\n%s" % (head, error)
    if not text.strip():
        return head + "\n\nТекст пуст."
    if len(text) > READ_LIMIT:
        text = text[:READ_LIMIT] + "\n… (показано %d знаков)" % READ_LIMIT
    return "%s\n\n%s" % (head, text)


def edit_live_document(args: dict, ctx) -> str:
    """Записать текст в названное место открытого документа. Без сохранения."""
    app = str(args.get("app") or "").strip()
    target = str(args.get("target") or "").strip()
    text = str(args.get("text") or "")
    as_formula = bool(args.get("formula"))
    if not live_office.app_key(app):
        raise live_office.LiveError("Назови приложение: word или excel.")
    result = live_office.write(app, target, text, as_formula=as_formula)
    if result["app"] == "excel":
        where = "в ячейку %s" % result["target"]
        if result.get("target_kind") == "formula" or result.get("target_kind") == "formula-local":
            where = "формулой в ячейку %s" % result["target"]
        tail = ("В ячейке теперь: %s." % result["shown"]) if result.get("shown") else ""
        return (
            "Записала %s открытой книги. %s Документ НЕ сохранён — сохрани сам, "
            "если всё верно; Ctrl+Z отменяет мою правку." % (where, tail)
        )
    where = {
        "end": "в конец документа",
        "start": "в начало документа",
        "paragraph": "в абзац №%s" % result["target"],
        "bookmark": "в закладку «%s»" % result["target"],
    }.get(result["target_kind"], "в документ")
    return (
        "Вставила текст %s (добавилось %d знаков). Документ НЕ сохранён — сохрани "
        "сам, если всё верно; Ctrl+Z отменяет мою правку." % (where, result["added_chars"])
    )


def register_live_office() -> None:
    """Регистрирует инструменты работы в открытом документе (повтор безопасен)."""
    if REGISTRY.get("live_document") is not None:
        return
    register(
        ToolSpec(
            name="live_document",
            description=(
                "Что открыто у владельца прямо сейчас: документ Word или книга Excel, "
                "какой файл активен, что выделено. С target читает документ целиком "
                "(Word) или названный диапазон (Excel, например B2 или A1:C10). "
                "Ничего не меняет — только смотрит."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "app": {"type": "string", "enum": ["word", "excel"],
                            "description": "Где смотреть: word или excel"},
                    "target": {
                        "type": "string",
                        "description": (
                            "Что читать: для Word — номер абзаца (3) или пусто (весь текст); "
                            "для Excel — диапазон (B2, A1:C10)"
                        ),
                    },
                    "read": {"type": "boolean", "description": "Читать текст, а не только состояние"},
                },
                "required": ["app"],
            },
            handler=live_document,
            mode=MODE_SANDBOX,
            max_output=TOOL_OUTPUT_LIMIT,
            category="office",
            examples=("word", 'excel, target "A1:C10"'),
        )
    )
    register(
        ToolSpec(
            name="edit_live_document",
            description=(
                "Записать текст или формулу в ОТКРЫТЫЙ документ владельца — в тот самый, "
                "что он видит. Пишет ПО АДРЕСУ, а не по курсору: для Word это конец "
                "документа, номер абзаца или имя закладки; для Excel — адрес ячейки или "
                "диапазона. Документ НЕ сохраняется: решает владелец (его Ctrl+Z "
                "отменяет правку). Требует подтверждения владельца."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "app": {"type": "string", "enum": ["word", "excel"],
                            "description": "Куда писать: word или excel"},
                    "target": {
                        "type": "string",
                        "description": (
                            "Адрес: для Word — end, start, номер абзаца (3) или имя закладки; "
                            "для Excel — ячейка или диапазон (B2, A1:C3)"
                        ),
                    },
                    "text": {"type": "string", "description": "Что записать"},
                    "formula": {
                        "type": "boolean",
                        "description": "Для Excel: текст — формула (можно по-русски: =СУММ(A1:A3))",
                    },
                },
                "required": ["app", "text"],
            },
            handler=edit_live_document,
            mode=MODE_SANDBOX,
            requires_confirm=True,
            #: Галочка «не спрашивать» в настройках снимает вопрос (просьба
            #: владельца 03.12.2026: «делай (не спрашивать) в настройках»).
            confirm_setting="confirm_live_edit",
            max_output=TOOL_OUTPUT_LIMIT,
            category="office",
            examples=('word, target "end", text "Итог: всё проверила"',
                      'excel, target "B2", text "=СУММ(A1:A5)", formula true'),
        )
    )
