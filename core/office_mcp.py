# -*- coding: utf-8 -*-
"""MCP-сервер офисных операций Кары: открытые Word и Excel для движка Harness.

Зачем (шаг 2 плана владельца 04.12.2026): Harness умеет править ФАЙЛЫ, но не умеет
работать с ОТКРЫТЫМ документом — для этого нужен COM, а в его Python нет pywin32.
У Кары же есть проверенный COM-слой (`core/live_office.py`): им мы писали в живой
Word и Excel, с формулами, закладками и адресами ячеек. Здесь этот слой выставляется
наружу по протоколу MCP — и Harness получает те же самые, уже проверенные операции.

Транспорт — stdio: Harness запускает этот файл как подпроцесс и говорит с ним
строками JSON-RPC. Ничего лишнего не нужно: только стандартная библиотека Python,
поэтому работает на любом Python, который есть на машине.

Запуск (так его зовёт Harness):
    python -m core.office_mcp
"""

import json
import sys

from . import live_office

#: Имя сервера: у Harness его инструменты станут mcp__kara-office__<имя>.
SERVER_NAME = "kara-office"
SERVER_VERSION = "1.0.0"
PROTOCOL = "2024-11-05"

#: Что умеет сервер. Описания — для модели Harness, поэтому коротко и по делу.
TOOLS = (
    {
        "name": "office_status",
        "description": (
            "Что открыто у владельца: документ Word или книга Excel, активный файл, лист, "
            "выделенное. Ничего не меняет."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "enum": ["word", "excel", "both"],
                        "description": "Где смотреть; both — оба"},
            },
            "required": [],
        },
    },
    {
        "name": "office_read",
        "description": (
            "Прочитать ОТКРЫТЫЙ документ: Word — весь текст или названный абзац; "
            "Excel — диапазон (например B2 или A1:C10)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "enum": ["word", "excel"]},
                "target": {
                    "type": "string",
                    "description": "Word: номер абзаца или пусто; Excel: диапазон",
                },
            },
            "required": ["app"],
        },
    },
    {
        "name": "office_write",
        "description": (
            "Записать в ОТКРЫТЫЙ документ владельца ПО АДРЕСУ (не по курсору): Word — end, "
            "start, номер абзаца или имя закладки; Excel — ячейка или диапазон, значение либо "
            "формула. Документ НЕ сохраняется — сохраняет владелец, Ctrl+Z отменяет правку."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "enum": ["word", "excel"]},
                "target": {"type": "string", "description": "Адрес: end, 3, «Закладка», B2, A1:C3"},
                "text": {"type": "string", "description": "Что записать"},
                "formula": {
                    "type": "boolean",
                    "description": "Excel: текст — формула (можно по-русски: =СУММ(A1:A3))",
                },
            },
            "required": ["app", "text"],
        },
    },
)


def _text(value: str) -> dict:
    """Успешный ответ MCP: содержимое — текстом."""
    return {"content": [{"type": "text", "text": str(value)}]}


def _error(value: str) -> dict:
    """Ответ с ошибкой: модель должна увидеть причину словами."""
    return {"content": [{"type": "text", "text": str(value)}], "isError": True}


def call_tool(name: str, arguments: dict) -> dict:
    """Выполняет инструмент сервера. Ошибки — текстом, без падения сервера."""
    args = arguments or {}
    try:
        if name == "office_status":
            app = str(args.get("app") or "both").strip().lower()
            if app == "both":
                return _text("%s\n%s" % (live_office.describe("word"), live_office.describe("excel")))
            return _text(live_office.describe(app))
        if name == "office_read":
            app = str(args.get("app") or "").strip()
            text = live_office.read(app, str(args.get("target") or ""))
            return _text(text or "(пусто)")
        if name == "office_write":
            app = str(args.get("app") or "").strip()
            result = live_office.write(
                app,
                str(args.get("target") or ""),
                str(args.get("text") or ""),
                as_formula=bool(args.get("formula")),
            )
            if result.get("app") == "excel":
                return _text(
                    "Записано в %s: %s. Документ НЕ сохранён." % (result["target"], result.get("shown") or "ок")
                )
            return _text(
                "Записано в %s (%d знаков). Документ НЕ сохранён."
                % (result.get("target") or "конец", result.get("added_chars") or 0)
            )
    except live_office.LiveError as e:
        return _error(str(e))
    except Exception as e:  # noqa: BLE001 — сервер не должен падать от одного вызова
        return _error("Офисная операция не удалась: %s" % e.__class__.__name__)
    return _error("Неизвестный инструмент: %s" % name)


def handle(request: dict):
    """Обрабатывает одно сообщение JSON-RPC. None — отвечать не нужно."""
    method = str(request.get("method") or "")
    params = request.get("params") or {}
    if method == "initialize":
        return {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }
    if method == "tools/list":
        return {"tools": list(TOOLS)}
    if method == "tools/call":
        return call_tool(str(params.get("name") or ""), params.get("arguments") or {})
    if method == "ping":
        return {}
    if method.startswith("notifications/"):
        return None
    return None


def serve(stdin=None, stdout=None) -> int:
    """Цикл stdio: строка запроса → строка ответа. Возврат по закрытию входа.

    Кодировку вывода задаём ЯВНО: по умолчанию на русской Windows это cp1251, и
    кириллица уехала бы в Harness мусором (проверено живьём 04.12.2026: в консоли
    было «Excel РЅРµ Р·Р°РїСѓС‰РµРЅ»). Протокол MCP — это UTF-8.
    """
    source = stdin or sys.stdin
    sink = stdout or sys.stdout
    try:
        if hasattr(sink, "reconfigure"):
            sink.reconfigure(encoding="utf-8", newline="\n")
        if hasattr(source, "reconfigure"):
            source.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001 — старый Python обойдётся как есть
        pass
    for raw in source:
        line = str(raw).strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if not isinstance(request, dict):
            continue
        answer = handle(request)
        if answer is None:
            continue
        response = {"jsonrpc": "2.0", "id": request.get("id"), "result": answer}
        sink.write(json.dumps(response, ensure_ascii=False) + "\n")
        sink.flush()
    return 0


if __name__ == "__main__":
    sys.exit(serve())
