# -*- coding: utf-8 -*-
"""Инструмент «сложную задачу — Harness».

Владелец 04.12.2026: «на сложных задачах тупит; давай дадим ей скрытое окружение
Harness». Включается галочкой «Подключить Harness» в настройках; пока она снята,
инструмент честно говорит, что движок не подключён.

Задача уходит в `dsh headless` — это одна задача без окна и без диалога. Прогон
бывает длинным (минуты), поэтому Каре выгодно ставить его фоновой задачей: она
скажет «взялась», а результат отдаст, когда движок закончит.
"""

from .. import harness, log
from .limits import READ_OUTPUT_LIMIT
from .registry import MODE_SANDBOX, REGISTRY, ToolSpec, register

_log = log.get("kara.tools.harness")

#: Потолок времени прогона, который разрешаем запросить из инструмента.
MAX_TIMEOUT = 3600.0


def harness_task(args: dict, ctx) -> str:
    """Отдаёт сложную задачу движку Harness и возвращает его ответ."""
    enabled = bool(getattr(ctx, "extra", {}).get("harness_enabled", False))
    if not enabled:
        return (
            "Harness не подключён — включи галочку «Подключить Harness» в настройках "
            "(«Общие»), и я смогу отдавать ему сложные задачи."
        )
    if not harness.available():
        return "Harness не подключён: %s." % (harness.missing_reason() or "движка нет")
    task = str(args.get("task") or "").strip()
    if not task:
        raise harness.HarnessError("Опиши задачу для Harness — что именно сделать.")
    workdir = str(args.get("workdir") or "").strip() or str(ctx.workdir)
    session = str(args.get("session") or "").strip()
    try:
        timeout = float(args.get("timeout") or harness.DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = harness.DEFAULT_TIMEOUT
    timeout = max(30.0, min(timeout, MAX_TIMEOUT))
    #: Процесс отдаём ядру: тогда «стоп» владельца убивает прогон, а не ждёт его.
    register = getattr(ctx, "register_process", None)
    unregister = getattr(ctx, "unregister_process", None)
    report = harness.run(
        task,
        workdir=workdir,
        timeout=timeout,
        session=session,
        on_start=register,
        on_done=unregister,
    )
    return "Harness закончил.\n\n%s\n\nЧто делал: %s" % (report.answer, report.summary())


def register_harness() -> None:
    """Регистрирует инструмент (повторный вызов безопасен)."""
    if REGISTRY.get("harness_task") is not None:
        return
    #: Пишем в журнал: без этой строки нельзя было понять, дошла ли регистрация
    #: до живой Кары (живой случай 04.12.2026 — искали вслепую).
    _log.info("Инструмент Harness зарегистрирован")
    register(
        ToolSpec(
            name="harness_task",
            description=(
                "Отдать СЛОЖНУЮ многошаговую задачу движку Harness — он планирует сам, "
                "работает с файлами и папками, проверяет результат. Нужен, когда задача "
                "требует многих шагов подряд (разобрать десятки файлов, собрать сводку, "
                "пройти по дереву папок, починить скрипт). Для простого чтения или одной "
                "записи он не нужен — хватает своих инструментов. Работает, только если "
                "владелец включил «Подключить Harness» в настройках. Прогон идёт минутами: "
                "ставь его фоновой задачей и скажи владельцу, что взялась. В ответе приходит "
                "отчёт: сколько шагов сделал движок, какие файлы затронул и как продолжить "
                "(session=…). Прогон можно остановить «стопом» — процесс убивается."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": (
                            "Задача для Harness, как её поставил бы человек: что сделать, "
                            "с какими файлами, какой результат нужен"
                        ),
                    },
                    "workdir": {
                        "type": "string",
                        "description": "Папка, где работать (по умолчанию рабочая папка Кары)",
                    },
                    "timeout": {
                        "type": "number",
                        "description": "Потолок времени в секундах (по умолчанию 900, максимум 3600)",
                    },
                    "session": {
                        "type": "string",
                        "description": (
                            "Идентификатор прошлого прогона, чтобы ПРОДОЛЖИТЬ ту же работу "
                            "(он приходит в ответе: «продолжить можно так: session=…»). "
                            "Нужен для уточнений вида «теперь добавь столбец»"
                        ),
                    },
                },
                "required": ["task"],
            },
            handler=harness_task,
            mode=MODE_SANDBOX,
            timeout=MAX_TIMEOUT + 60.0,
            max_output=READ_OUTPUT_LIMIT,
            category="system",
            examples=("разбери папку «отчёты» и собери сводку по месяцам в один файл",),
        )
    )
