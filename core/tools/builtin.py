"""Инструменты этапа 1: команды и файлы — с лимитами и понятными отказами.

Каждый инструмент зарегистрирован в общем реестре, поэтому схема для модели и
раздел «что я умею» собираются автоматически. Проверки путей/команд и
подтверждения делает диспетчер (dispatch.py) — здесь только сама работа.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

from .. import log
from . import limits
from .dispatch import ToolContext
from .registry import MODE_READ, MODE_SANDBOX, REGISTRY, ToolError, register, ToolSpec

_log = log.get("kara.tools.builtin")

#: Имя команды для рабочей папки: cmd /c понимает и «dir», и «python x.py».
_SHELL = "cmd"


def _journal():
    """Журнал (может быть ещё не готов — тогда просто нет записи о копии)."""
    try:
        from . import journal as journal_module

        return journal_module
    except Exception:  # noqa: BLE001
        return None


def _kill(proc) -> None:
    from .dispatch import _kill_tree

    _kill_tree(proc)


def _decode(data: bytes) -> str:
    """Расшифровывает вывод команды.

    cmd на русской Windows пишет в cp866, а не в UTF-8: без этого «echo привет»
    приходило мусором (нашла qa-verify). Пробуем по очереди — от строгого к
    терпимому.
    """
    for encoding in ("utf-8", "cp866", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _reader(stream, cap: int, box: dict, key: str) -> None:
    """Читает поток с потолком: бесконечный вывод не должен съедать память."""
    parts: list = []
    size = 0
    overflow = False
    while True:
        try:
            chunk = stream.read(4096)
        except Exception:  # noqa: BLE001
            break
        if not chunk:
            break
        size += len(chunk)
        if size > cap:
            parts.append(chunk[: max(0, cap - (size - len(chunk)))])
            overflow = True
            break
        parts.append(chunk)
    box[key] = _decode(b"".join(parts))
    if overflow:
        box["overflow"] = True


def run_command(args: dict, ctx: ToolContext) -> str:
    """Выполняет команду в рабочей папке. Диспетчер уже проверил команду и спросил."""
    command = str(args.get("command") or "").strip()
    if not command:
        raise ToolError("Пустая команда.")
    try:
        timeout = float(args.get("timeout") or limits.COMMAND_TIMEOUT)
    except (TypeError, ValueError):
        timeout = limits.COMMAND_TIMEOUT
    timeout = max(1.0, min(timeout, limits.COMMAND_TIMEOUT_MAX))
    cap = limits.COMMAND_OUTPUT_LIMIT * 4  # читаем с запасом, модели отдаём меньше
    try:
        proc = subprocess.Popen(
            [_SHELL, "/c", command],
            cwd=str(ctx.workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as e:
        raise ToolError("Не удалось запустить команду: %s" % e.__class__.__name__) from e
    ctx.register_process(proc)
    box: dict = {}
    readers = [
        threading.Thread(target=_reader, args=(proc.stdout, cap, box, "out"), daemon=True),
        threading.Thread(target=_reader, args=(proc.stderr, cap, box, "err"), daemon=True),
    ]
    for thread in readers:
        thread.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    overflow = False
    while True:
        if proc.poll() is not None:
            break
        if ctx.cancelled() or ctx.extra.get("cancel"):
            _kill(proc)
            ctx.unregister_process(proc)
            raise ToolError("Остановлено пользователем — команда прервана.")
        if box.get("overflow"):
            overflow = True
            _kill(proc)
            break
        if time.monotonic() > deadline:
            timed_out = True
            _kill(proc)
            break
        time.sleep(0.05)
    for thread in readers:
        thread.join(2.0)
    ctx.unregister_process(proc)
    code = proc.poll()
    out = (box.get("out") or "").strip()
    err = (box.get("err") or "").strip()
    parts = []
    if timed_out:
        parts.append("Команда не успела за %.0f с и была остановлена." % timeout)
    if overflow:
        parts.append(
            "Вывод слишком большой — читала только первые %d символов." % limits.COMMAND_OUTPUT_LIMIT
        )
    if out:
        parts.append(out)
    if err:
        parts.append("Ошибки:\n" + err)
    if code not in (0, None):
        parts.append("Код возврата: %s" % code)
    if not parts:
        parts.append("Команда выполнена, вывода нет (код 0).")
    return "\n".join(parts)


def read_file(args: dict, ctx: ToolContext) -> str:
    """Читает текстовый файл (частично, если большой)."""
    raw = str(args.get("path") or "").strip()
    if not raw:
        raise ToolError("Не указан путь к файлу.")
    path = Path(raw)
    if path.is_dir():
        return list_dir({"path": raw}, ctx)
    try:
        size = path.stat().st_size
    except OSError as e:
        raise ToolError("Файл не читается: %s" % e.__class__.__name__) from e
    limit = limits.READ_MAX_BYTES
    with open(path, "rb") as fh:
        data = fh.read(limit)
    text = data.decode("utf-8", errors="replace")
    note = ""
    if size > limit:
        note = "\n… (файл %d КБ, показаны первые %d КБ)" % (size // 1024, limit // 1024)
    if len(text) > limits.READ_OUTPUT_LIMIT:
        text = text[: limits.READ_OUTPUT_LIMIT]
        note += "\n… (текст обрезан до %d символов)" % limits.READ_OUTPUT_LIMIT
    return "%s (%d байт)\n\n%s%s" % (path.name, size, text, note)


def write_file(args: dict, ctx: ToolContext) -> str:
    """Пишет файл: сначала копия для отката, потом атомарная замена."""
    raw = str(args.get("path") or "").strip()
    content = args.get("content")
    if not raw:
        raise ToolError("Не указан путь к файлу.")
    if content is None:
        raise ToolError("Не указано содержимое файла.")
    data = str(content).encode("utf-8")
    if len(data) > limits.WRITE_MAX_BYTES:
        raise ToolError(
            "Текст больше %d КБ — столько за раз не пишу." % (limits.WRITE_MAX_BYTES // 1024)
        )
    path = Path(raw)
    backup = None
    journal = _journal()
    if journal is not None and path.exists():
        try:
            backup = journal.backup(path)
        except Exception as e:  # noqa: BLE001 — копия не должна мешать записи
            _log.warning("Копия для отката не сделана: %s", e.__class__.__name__)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".kara-tmp")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    except OSError as e:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise ToolError("Не удалось записать файл: %s" % e.__class__.__name__) from e
    tail = " Копия для отката: %s." % backup.name if backup else ""
    return "Записала %s (%d байт).%s" % (path, len(data), tail)


def list_dir(args: dict, ctx: ToolContext) -> str:
    """Показывает содержимое папки — чтобы Кара понимала, что рядом."""
    raw = str(args.get("path") or ".").strip() or "."
    path = Path(raw)
    if not path.is_dir():
        raise ToolError("Это не папка: %s" % path)
    try:
        items = sorted(path.iterdir(), key=lambda p: (p.is_dir() is False, p.name.lower()))
    except OSError as e:
        raise ToolError("Папка не читается: %s" % e.__class__.__name__) from e
    lines = []
    for item in items[:200]:
        try:
            if item.is_dir():
                lines.append("[папка] %s" % item.name)
            else:
                lines.append("%s (%d КБ)" % (item.name, item.stat().st_size // 1024))
        except OSError:
            continue
    if len(items) > 200:
        lines.append("… и ещё %d объектов" % (len(items) - 200))
    return "%s\n%s" % (path, "\n".join(lines) or "(пусто)")


def register_builtin() -> None:
    """Регистрирует инструменты этапа 1 (повторный вызов безопасен).

    Реестр глобальный, а регистрация вызывается и при старте ядра, и в тестах —
    поэтому повторный вызов просто ничего не делает.
    """
    if REGISTRY.get("run_command") is not None:
        return
    register(
        ToolSpec(
            name="run_command",
            description=(
                "Выполнить команду в рабочей папке Кары и вернуть её вывод. Работает в "
                "пределах выданного пользователем доступа; разрушительные команды "
                "выполняются только после подтверждения. Возвращает stdout, stderr и код возврата."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Команда (cmd /c): dir, python script.py, git status…"},
                    "timeout": {"type": "number", "description": "Секунды, по умолчанию 30 (потолок 120)"},
                },
                "required": ["command"],
            },
            handler=run_command,
            mode=MODE_SANDBOX,
            timeout=limits.COMMAND_TIMEOUT_MAX,
            max_output=limits.COMMAND_OUTPUT_LIMIT,
            category="system",
            examples=("dir", "python script.py"),
        )
    )
    register(
        ToolSpec(
            name="read_file",
            description=(
                "Прочитать текстовый файл по пути (внутри разрешённой папки). Большие файлы "
                "читаются частично — с пометкой, сколько показано."
            ),
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Путь к файлу"}},
                "required": ["path"],
            },
            handler=read_file,
            mode=MODE_READ,
            max_output=limits.READ_OUTPUT_LIMIT,
            category="files",
        )
    )
    register(
        ToolSpec(
            name="write_file",
            description=(
                "Записать текстовый файл (создать или перезаписать). Перед перезаписью "
                "делается копия для отката; существующий файл требует подтверждения."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Путь к файлу"},
                    "content": {"type": "string", "description": "Содержимое (текст UTF-8)"},
                },
                "required": ["path", "content"],
            },
            handler=write_file,
            mode=MODE_SANDBOX,
            destructive=False,  # перезапись существующего файла диспетчер спросит сам
            max_output=1000,
            category="files",
        )
    )
    register(
        ToolSpec(
            name="list_dir",
            description="Показать содержимое папки: файлы с размерами и вложенные папки.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Папка (по умолчанию рабочая)"}},
            },
            handler=list_dir,
            mode=MODE_READ,
            max_output=6000,
            category="files",
        )
    )
