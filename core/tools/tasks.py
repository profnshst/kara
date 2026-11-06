"""Инструмент фоновых задач: «сделай это в фоне и скажи, когда закончишь».

Движок живёт в :mod:`core.tools.background` (потоки, лимиты, отчёты). Здесь —
только инструмент для модели и точка подключения движка к ядру: ядро при старте
вызывает :func:`set_runner` и :func:`set_context_factory`, а модель через
`background_task` ставит работу в фон.

Что можно запускать в фоне
--------------------------
Любой уже зарегистрированный инструмент (`run_command`, `read_file`, …). Работа
идёт через СВОЙ диспетчер с СВОИМ контекстом: у фоновой задачи не должно быть
общих изменяемых полей с текущим ходом диалога, потому что диспетчер на время
вызова подменяет `ctx.register_process`/`ctx.cancelled` — при общей контексте
фоновая задача и диалог затёрли бы друг другу аварийный стоп.

Это принципиально: фоновая команда обязана проходить те же проверки, что и
обычная, — guard (песочница, стоп-лист, системные пути), подтверждение
разрушительного и запись в журнал. Поэтому здесь вызывается `Dispatcher`, а не
обработчик инструмента напрямую.

Лимиты — из :mod:`core.tools.background` (3 задачи одновременно, 10 за 10 минут,
600 с на задачу): владелец просил, чтобы лимиты были свои и заметно строже
«взрослых» агентов.
"""

from __future__ import annotations

from . import background
from .dispatch import Dispatcher, ToolContext
from .registry import MODE_READ, REGISTRY, ToolError, register, ToolSpec

MAX_TITLE = 120

#: Движок задач (ставит ядро при старте).
_runner = None
#: Фабрика контекста инструмента: factory(cancel_event) -> ToolContext.
_context_factory = None


def set_runner(runner) -> None:
    """Подключает движок фоновых задач (вызывает ядро при старте)."""
    global _runner
    _runner = runner


def set_context_factory(factory) -> None:
    """Подключает фабрику контекста: у ядра свои рабочая папка, режим и подтверждения."""
    global _context_factory
    _context_factory = factory


def runner():
    """Текущий движок задач (или None, если ядро его не подключило)."""
    return _runner


def _new_context(cancel_event):
    """Свой контекст для фоновой задачи: у диспетчера нет общих полей с диалогом."""
    if _context_factory is None:
        raise ToolError("Фоновая задача не может работать: ядро не подключило контекст.")
    try:
        return _context_factory(cancel_event)
    except TypeError:
        # Ядро может не принимать флаг отмены — это не повод отказывать.
        return _context_factory()


def _run_tool_in_background(tool: str, payload: dict, cancel_event) -> str:
    """Выполняет инструмент в потоке задачи. Возвращает текст для отчёта."""
    dispatcher = Dispatcher(_new_context(cancel_event))
    return dispatcher.run(tool, payload)


def _describe(task) -> str:
    state = background.STATE_TITLES.get(task.state, task.state)
    return "%s — %s (%.0f с)" % (task.title, state, getattr(task, "seconds", 0.0))


def background_task(args: dict, ctx: ToolContext) -> str:
    """Ставит работу в фон и отчитывается о задачах. Никогда не бросает наружу."""
    action = str(args.get("action") or "").strip().lower() or "list"
    engine = _runner
    if engine is None:
        return "Фоновые задачи сейчас недоступны: ядро их не подключило."

    if action == "run":
        tool = str(args.get("tool") or "").strip()
        if not tool:
            return "Не указала, что запускать в фоне: нужен параметр tool."
        if tool == "background_task":
            return "Фоновая задача не может запускать саму себя — назови обычный инструмент."
        spec = REGISTRY.get(tool)
        if spec is None:
            return "Не знаю такого инструмента: %s." % tool
        raw_payload = args.get("args")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        title = str(args.get("title") or spec.name).strip()[:MAX_TITLE] or spec.name

        def work(cancel_event=None):
            return _run_tool_in_background(tool, payload, cancel_event)

        try:
            task_id = engine.submit(title, work)
        except background.BackgroundError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            return "Не удалось поставить задачу в фон: %s." % exc.__class__.__name__
        return "Взяла в фон: %s. Сообщу, когда закончу." % title

    if action == "list":
        tasks = engine.list()
        if not tasks:
            return "Фоновых задач нет."
        return "Фоновые задачи:\n" + "\n".join("- " + _describe(task) for task in tasks[:10])

    if action == "status":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            stats = engine.stats()
            return "Фоновые задачи: всего %s, идут %s, готово %s." % (
                stats.get("tasks", "?"),
                stats.get("running", "?"),
                stats.get("done", "?"),
            )
        task = engine.get(task_id)
        if task is None:
            return "Такой задачи не помню."
        text = _describe(task)
        if task.result:
            text += "\nРезультат: %s" % task.result[:400]
        if task.error:
            text += "\nОшибка: %s" % task.error[:200]
        return text

    if action == "cancel":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            return "Не указала, какую задачу отменять."
        return engine.cancel(task_id)

    return "Не понимаю действие «%s»: умею run, list, status, cancel." % action


def register_task_tool() -> None:
    """Регистрирует инструмент в реестре (вызывает ядро до freeze)."""
    if REGISTRY.get("background_task") is not None:
        return
    register(
        ToolSpec(
            name="background_task",
            description=(
                "Фоновая задача: выполнить работу в фоне и сообщить пользователю, когда "
                "закончишь. Нужна для длинных дел — «проверь обновления и скажи, когда "
                "готово», «обработай файлы в папке». В фоне можно запускать любой "
                "инструмент (tool) с его аргументами (args). Отчёт придёт сам, голосом и "
                "в окно; состояние можно спросить (status) или отменить (cancel). "
                "Потолки: 3 задачи одновременно, 10 за 10 минут, 10 минут на задачу."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["run", "list", "status", "cancel"],
                        "description": "run — запустить в фоне, list — что в работе, status — подробности, cancel — отменить",
                    },
                    "title": {
                        "type": "string",
                        "description": "Короткое название задачи для отчёта, например «проверка обновлений»",
                    },
                    "tool": {
                        "type": "string",
                        "description": "Имя инструмента для запуска, например run_command",
                    },
                    "args": {
                        "type": "object",
                        "description": 'Аргументы инструмента, например {"command": "dir"}',
                    },
                    "task_id": {
                        "type": "string",
                        "description": "Номер задачи для status и cancel",
                    },
                },
                "required": ["action"],
            },
            handler=background_task,
            mode=MODE_READ,
            max_output=2000,
            category="system",
            examples=("проверь обновления Windows и скажи, когда закончишь",),
        )
    )
