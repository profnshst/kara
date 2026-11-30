"""Инструмент run_script: один сценарий вместо десятка шагов модели.

Это первый шаг «Code Mode» по-нашему. Модель пишет Python-сценарий, внутри
которого есть циклы, условия и фильтрация, а сценарий сам зовёт инструменты Кары
через мост (``kara_tools.call``). В диалог возвращается только итог — промежуточные
данные не гоняются в контекст.

Права не расширяются: сценарий вызывает инструменты через мост, а значит они
проходят через тот же диспетчер с теми же режимами, лимитами и подтверждениями.
Сам сценарий запускается отдельным процессом и требует подтверждения человека:
это чужая программа, и она работает с файлами под правами Кары.

Что важно знать про границы:

* сценарий НЕ получает доступ к диспетчеру напрямую — только к мосту;
* разрешённые инструменты и действия задаёт ядро (``Kara.SCRIPT_TOOL_ACTIONS``);
  по умолчанию — только ЧТЕНИЕ: браузер, память (вспомнить/список) и файлы;
* у сценария свой бюджет вызовов (``bridge.TOOL_CALLS_PER_CONNECTION``),
  отдельный от диалога, иначе длинный цикл съел бы весь ход разговора;
* результат — только stdout сценария; всё, что он напечатал, уходит модели.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import limits
from .registry import MODE_SANDBOX, REGISTRY, ToolError, ToolSpec

#: Мост Кары: адрес и токен. Заполняет ядро при старте (``configure``).
_BRIDGE = {"port": 0, "token": ""}

#: Имя клиента рядом со сценарием: сценарий пишет ``import kara_tools``.
CLIENT_NAME = "kara_tools.py"

#: Обёртка запуска. Нужна из-за ИЗОЛИРОВАННОГО режима поставленного Python:
#: рядом с ``python.exe`` лежит ``python312._pth``, и такой интерпретатор
#: игнорирует ``PYTHONPATH`` (``sys.flags.isolated == 1``) — на этом живой
#: сценарий Кары 28.11.2026 падал с «модуль kara_tools не найден», хотя файл был
#: скопирован рядом. Обёртка добавляет каталог сценария в ``sys.path`` явно и
#: выполняет ``script.py`` как главный модуль: работает и в изолированном режиме,
#: и в обычном.
WRAPPER_NAME = "_kara_run_script.py"
WRAPPER_SOURCE = '''import os
import runpy
import sys

folder = os.path.dirname(os.path.abspath(__file__))
if folder not in sys.path:
    sys.path.insert(0, folder)
runpy.run_path(os.path.join(folder, "script.py"), run_name="__main__")
'''


def configure(port: int = 0, token: str = "") -> None:
    """Запоминает, куда сценарию подключаться. Зовёт ядро после создания моста."""
    _BRIDGE["port"] = int(port or 0)
    _BRIDGE["token"] = str(token or "")


def _client_source() -> str:
    """Исходник клиента: копируем его рядом со сценарием, а не импортируем."""
    return Path(__file__).with_name(CLIENT_NAME).read_text(encoding="utf-8")


def _prepare(folder: Path, script: str) -> Path:
    """Раскладывает в каталоге сценарий, клиента и обёртку; отдаёт путь обёртки."""
    (folder / "script.py").write_text(script, encoding="utf-8")
    (folder / CLIENT_NAME).write_text(_client_source(), encoding="utf-8")
    wrapper = folder / WRAPPER_NAME
    wrapper.write_text(WRAPPER_SOURCE, encoding="utf-8")
    return wrapper


def _run(script: str, ctx, timeout: float) -> str:
    """Запускает сценарий отдельным процессом и возвращает его вывод."""
    if ctx.cancelled():
        raise ToolError("Остановлено пользователем — сценарий не запускаю.")
    workdir = Path(ctx.workdir)
    folder = Path(tempfile.mkdtemp(prefix="kara_script_"))
    try:
        target = _prepare(folder, script)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(folder) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        #: Каталог клиента отдельной переменной: сценарий может дописать его в
        #: sys.path сам, если запускает ещё один Python (в изолированном режиме
        #: одного PYTHONPATH мало — см. пояснение к WRAPPER_NAME).
        env["KARA_TOOLS_DIR"] = str(folder)
        if _BRIDGE["port"]:
            env["KARA_BRIDGE_PORT"] = str(_BRIDGE["port"])
        if _BRIDGE["token"]:
            env["KARA_BRIDGE_TOKEN"] = _BRIDGE["token"]
        proc = subprocess.Popen(
            [sys.executable, str(target)],
            cwd=str(workdir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        ctx.register_process(proc)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc)
            try:
                out, err = proc.communicate(timeout=10)
            except Exception:  # noqa: BLE001 — уже убит, ответ всё равно нужен
                out, err = "", ""
            return (
                "Сценарий не уложился в %.0f с — я его остановила. Если работа "
                "была длинной, разбей её на части. Напечатано до остановки:\n%s"
                % (timeout, _trim(out))
            )
        finally:
            ctx.unregister_process(proc)
        code = proc.returncode
        text = _trim(out)
        if code != 0:
            tail = _trim(err, 1200)
            return (
                "Сценарий завершился с ошибкой (код %s).\n%s\n\nОшибка:\n%s"
                % (code, text or "Вывода нет.", tail or "текста ошибки нет.")
            )
        if not text.strip():
            return "Сценарий выполнился, но ничего не напечатал. Напечатай итог через print()."
        return text
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _kill(proc) -> None:
    """Гасит сценарий вместе с детьми: осиротевший процесс держит мост."""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            check=False,
            timeout=15,
        )
    except Exception:  # noqa: BLE001 — уже мог умереть сам
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def _trim(text: str, limit: int = limits.SCRIPT_OUTPUT_LIMIT) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "\n… (обрезано, всего %d символов)" % len(text)


def _handler(args: dict, ctx) -> str:
    script = str((args or {}).get("script") or "")
    if not script.strip():
        raise ToolError("Пустой сценарий: нужен код на Python.")
    if len(script) > limits.SCRIPT_MAX_CHARS:
        raise ToolError(
            "Сценарий слишком длинный (%d знаков, потолок %d). Собери его короче."
            % (len(script), limits.SCRIPT_MAX_CHARS)
        )
    try:
        timeout = float((args or {}).get("timeout") or limits.SCRIPT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = limits.SCRIPT_TIMEOUT
    timeout = min(max(timeout, 5.0), limits.SCRIPT_TIMEOUT_MAX)
    return _run(script, ctx, timeout)


def register_script() -> None:
    """Регистрирует run_script. Повторный вызов безопасен (ядро может подниматься дважды).

    Регистрируем через ``REGISTRY.register``, а не через модульную функцию
    ``register``: проверка «уже есть» и сама запись обязаны смотреть в ОДИН
    реестр. Иначе проверка и регистрация могут разойтись, и повторный вызов
    упрётся в «уже зарегистрирован» вместо тихого выхода.
    """
    if REGISTRY.get("run_script") is not None:
        return
    REGISTRY.register(
        ToolSpec(
            name="run_script",
            description=(
                "Выполнить один Python-сценарий, который сам зовёт инструменты Кары через мост "
                "(kara_tools.call). Нужен для ПАКЕТНОЙ работы: обойти много страниц, собрать "
                "список, посчитать — за один вызов вместо десятка витков. Из сценария доступны "
                "ТОЛЬКО читающие действия: браузер (browser: open, text, list, wait, json, tabs, search), "
                "память (remember: list, recall) и файлы (read_file, list_dir, find_files). "
                "Документы и таблицы тоже доступны: read_document, excel (read/write), "
                "create_document, edit_document, format_document, office (recalculate/to_pdf/preview) — "
                "так один сценарий собирает отчёт целиком: прочитать таблицу, посчитать формулы, "
                "собрать документ и оформить. Запись по-прежнему спрашивает разрешение у человека. "
                "Всё, что нужно вернуть, печатай через print() — модели уходит только вывод. "
                "Пишущие действия (submit, click, type) из сценария запрещены. "
                "Python в системе искать НЕ нужно: сценарий запускает сам инструмент, "
                "и модуль kara_tools уже подключён — просто напиши import kara_tools. "
                "Требует подтверждения человека."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "script": {
                        "type": "string",
                        "description": (
                            "Код на Python. Инструменты зовутся так: "
                            "import kara_tools; kara_tools.call('browser', action='list', tab=0). "
                            "Печатай итог через print(). Ничего доустанавливать не надо."
                        ),
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Потолок времени в секундах (по умолчанию 60, не больше 110).",
                    },
                },
                "required": ["script"],
            },
            handler=_handler,
            mode=MODE_SANDBOX,
            requires_confirm=True,
            # Запас над собственным таймаутом сценария: диспетчер должен дождаться
            # честного ответа «не уложился», а не убить обработчик первым.
            timeout=limits.SCRIPT_TIMEOUT_MAX + 5,
            max_output=limits.SCRIPT_OUTPUT_LIMIT,
            category="code",
            examples=[
                "import kara_tools\n"
                "links = kara_tools.call('browser', action='list', tab=0)\n"
                "print(links)",
            ],
        )
    )
