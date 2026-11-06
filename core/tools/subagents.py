"""Субагенты: отдельные короткие агенты для длинных задач (этап 3).

Зачем
-----
Длинное поручение («разбери эти двадцать файлов и скажи, где расхождения»)
съедает контекст и шаги основного диалога: Кара пересказывает себе всё, что
прочитала, и упирается в лимит шагов. Субагент — это отдельный маленький цикл:

* **своя история** — поручение и всё, что он прочитал, не попадают в диалог Кары;
* **свой, урезанный набор инструментов** — только чтение файлов, список папок и
  команды (``TOOLS_WHITELIST``); ни браузера, ни документов, ни памяти;
* **свой бюджет** — 8 шагов, 180 секунд, не больше 20 субагентов за сессию и не
  больше 2 одновременно;
* **обязательный отчёт родителю** — короткий текст, который возвращается Каре как
  результат инструмента; если субагент запущен «без ожидания», отчёт ещё и
  произносится пользователю.

Почему так, а не «просто ещё один круг модели»
----------------------------------------------
Владелец просил, чтобы цикл жил внутри процесса ядра и чтобы субагенты были
короткими и подотчётными. Отсюда следствия, зашитые в код:

* цикл работает в потоке-демоне того же процесса (не новый процесс, не сеть);
* инструменты субагента идут через **тот же диспетчер**, что и у Кары: guard
  (песочница, стоп-лист, системные пути), лимиты и журнал. Но подтверждения
  пользователя субагенту **недоступны**: разрушительная команда просто
  отклоняется. Иначе посреди фоновой работы вылезал бы диалог «разрешить?», о
  котором субагент ничего не знает, и поручение зависало бы;
* **вложенности нет**: инструмент ``subagent_task`` не входит в его набор, так
  что субагент не может породить субагента;
* аварийный стоп Кары останавливает и субагентов (см. ``cancel_all``).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from .. import log
from .dispatch import Dispatcher, ToolContext
from .registry import MODE_READ, REGISTRY, ToolError, register, ToolSpec

_log = log.get("kara.tools.subagents")

#: Сколько субагентов работают одновременно.
MAX_RUNNING = 2
#: Шагов (обращений к модели) у одного субагента.
MAX_STEPS = 8
#: Сколько живёт один субагент.
TIME_LIMIT = 180.0
#: Сколько субагентов можно запустить за сессию.
MAX_PER_SESSION = 20
#: Потолок отчёта родителю.
REPORT_LIMIT = 2000
#: Сколько вызовов инструментов принимаем за один шаг.
MAX_CALLS_PER_STEP = 2
#: Сколько ждём отчёт в синхронном режиме (чуть больше времени жизни).
WAIT_LIMIT = TIME_LIMIT + 20.0

#: Что субагенту можно. Урезано осознанно: длинные задачи — это чтение и команды.
TOOLS_WHITELIST = ("read_file", "list_dir", "run_command")

STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_ERROR = "error"
STATE_CANCELLED = "cancelled"
STATE_TIMEOUT = "timeout"

STATE_TITLES = {
    STATE_RUNNING: "работает",
    STATE_DONE: "готов",
    STATE_ERROR: "сбой",
    STATE_CANCELLED: "отменён",
    STATE_TIMEOUT: "не уложился",
}

#: Системная подсказка субагента. Короткая и без роли: он рабочий, а не Кара.
SYSTEM_PROMPT = """\
Ты — рабочий агент Кары. Тебе дают одну задачу; выполни её и верни короткий отчёт.

Правила:
- Отвечай по-русски, коротко и по делу: что сделал(а) и что получилось.
- Пользуйся только своими инструментами: read_file, list_dir, run_command.
- Работай только внутри рабочей папки. Разрушительные команды (удаление, установка,
  сеть, реестр) тебе недоступны — не пытайся их вызывать, сразу скажи об этом.
- Не задавай вопросов пользователю: он тебя не видит и не отвечает. Если данных не
  хватает — сделай разумное предположение и отметь его в отчёте.
- Как только задача выполнена, ответь обычным текстом без вызова инструментов: это
  и есть твой отчёт. Больше {steps} шагов у тебя нет.\
"""


class SubagentError(RuntimeError):
    """Отказ движка субагентов (текст пригоден для показа пользователю)."""


@dataclass
class Limits:
    """Потолки субагентов: меняются в одном месте."""

    running: int = MAX_RUNNING
    steps: int = MAX_STEPS
    seconds: float = TIME_LIMIT
    per_session: int = MAX_PER_SESSION


DEFAULT_LIMITS = Limits()


@dataclass
class Report:
    """Итог работы субагента: то, что видит и родитель, и пользователь."""

    id: str
    title: str
    task: str
    state: str
    started: float
    finished: float = 0.0
    steps: int = 0
    result: str = ""
    error: str = ""

    @property
    def alive(self) -> bool:
        return self.state == STATE_RUNNING

    @property
    def seconds(self) -> float:
        return max(0.0, (self.finished or self.started) - self.started)


def _clip(text: str, limit: int = REPORT_LIMIT) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _text(part) -> str:
    """Текст из ответа модели: у разных клиентов поле бывает None."""
    return str(getattr(part, "content", "") or "").strip()


def default_client_factory():
    """Клиент модели для субагента: свой, из ключа владельца.

    Отдельный клиент, а не общий с ``Llm``: субагент работает в своём потоке, и
    ему не нужно делить историю и блокировки с диалогом.
    """
    from openai import OpenAI

    from ..apikey import read_key
    from ..config import ZVENOAI_BASE_URL

    key = read_key()
    if not key:
        raise SubagentError("Нет ключа API — субагент не может работать.")
    return OpenAI(api_key=key, base_url=ZVENOAI_BASE_URL, timeout=60.0, max_retries=1)


def _model_name() -> str:
    from ..config import ZVENOAI_MODEL

    return ZVENOAI_MODEL


def tool_schemas() -> list:
    """Схемы только разрешённых инструментов (для запроса к модели)."""
    schemas = []
    for item in REGISTRY.schemas():
        if item.get("function", {}).get("name") in TOOLS_WHITELIST:
            schemas.append(item)
    return schemas


def _assistant_msg(msg) -> dict:
    """Сообщение ассистента с вызовами инструментов — как в llm.py."""
    calls = getattr(msg, "tool_calls", None) or []
    return {
        "role": "assistant",
        "content": getattr(msg, "content", "") or "",
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in calls
        ],
    }


def _call_args(call) -> dict:
    try:
        args = json.loads(getattr(call.function, "arguments", "") or "{}")
    except Exception:  # noqa: BLE001 — мусор от модели не должен ронять цикл
        return {}
    return args if isinstance(args, dict) else {}


class Runner:
    """Движок субагентов: submit/get/list/cancel/cancel_all/stats/wait."""

    def __init__(
        self,
        *,
        client_factory: Optional[Callable] = None,
        context_factory: Optional[Callable] = None,
        notify: Optional[Callable] = None,
        limits: Optional[Limits] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._client_factory = client_factory or default_client_factory
        self._context_factory = context_factory
        self._notify_callback = notify
        self._limits = limits or DEFAULT_LIMITS
        self._clock = clock if callable(clock) else time.monotonic
        self._lock = threading.Lock()
        self._reports: Dict[str, Report] = {}
        self._events: Dict[str, threading.Event] = {}
        self._running: set = set()
        self._started_total = 0

    # --- публичный интерфейс ---------------------------------------------

    @property
    def limits(self) -> Limits:
        return self._limits

    def submit(self, task: str, title: str = "") -> str:
        """Запускает субагента и возвращает его id."""
        text = " ".join(str(task or "").split())
        if not text:
            raise SubagentError("Нужна задача для субагента — что именно сделать.")
        clean_title = " ".join(str(title or "").split()) or _clip(text, 60)
        with self._lock:
            if len(self._running) >= self._limits.running:
                raise SubagentError(
                    "Уже работают %d субагента из %d. Дождись их отчётов."
                    % (len(self._running), self._limits.running)
                )
            if self._started_total >= self._limits.per_session:
                raise SubagentError(
                    "За эту сессию запущено %d субагентов — это потолок."
                    % self._limits.per_session
                )
            report = Report(
                id=uuid.uuid4().hex,
                title=clean_title,
                task=text,
                state=STATE_RUNNING,
                started=self._clock(),
            )
            event = threading.Event()
            self._reports[report.id] = report
            self._events[report.id] = event
            self._running.add(report.id)
            self._started_total += 1
        self._notify("Субагент «%s» начал работу." % clean_title, STATE_RUNNING)
        thread = threading.Thread(
            target=self._work,
            args=(report, event),
            name="kara-subagent-" + report.id[:8],
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError as exc:
            self._finish(report, STATE_ERROR, error="не удалось запустить поток")
            raise SubagentError("Не смогла запустить субагента: %s" % exc) from exc
        _log.info("Субагент %s запущен: %s", report.id[:8], clean_title)
        return report.id

    def get(self, subagent_id: str) -> Optional[Report]:
        with self._lock:
            report = self._reports.get(str(subagent_id))
            return _copy(report) if report is not None else None

    def list(self) -> List[Report]:
        with self._lock:
            items = [_copy(report) for report in self._reports.values()]
        items.sort(key=lambda item: (item.state != STATE_RUNNING, item.started))
        return items

    def cancel(self, subagent_id: str) -> str:
        with self._lock:
            report = self._reports.get(str(subagent_id))
            if report is None:
                return "Такого субагента нет."
            if report.state != STATE_RUNNING:
                return "Субагент «%s» уже %s." % (
                    report.title,
                    STATE_TITLES.get(report.state, report.state),
                )
            event = self._events.get(report.id)
            if event is not None:
                event.set()
            result = "Прошу субагента «%s» остановиться — он завершится на ближайшем шаге." % report.title
        _log.info("Субагент %s отменяется", subagent_id[:8])
        return result

    def cancel_all(self) -> int:
        """Останавливает всех: вызывается аварийным стопом и при выходе Кары."""
        with self._lock:
            running = list(self._running)
        for subagent_id in running:
            with self._lock:
                event = self._events.get(subagent_id)
            if event is not None:
                event.set()
        return len(running)

    def stats(self) -> dict:
        with self._lock:
            items = list(self._reports.values())
            by_state = {state: 0 for state in STATE_TITLES}
            for report in items:
                by_state[report.state] = by_state.get(report.state, 0) + 1
            return {
                "running": len(self._running),
                "total": len(items),
                "started": self._started_total,
                "done": by_state.get(STATE_DONE, 0),
                "failed": by_state.get(STATE_ERROR, 0),
                "cancelled": by_state.get(STATE_CANCELLED, 0),
                "timed_out": by_state.get(STATE_TIMEOUT, 0),
                "limit_running": self._limits.running,
                "limit_steps": self._limits.steps,
                "limit_seconds": self._limits.seconds,
                "limit_per_session": self._limits.per_session,
            }

    def wait(self, subagent_id: str, timeout: float = WAIT_LIMIT) -> Optional[Report]:
        """Ждёт отчёт (для синхронного режима инструмента и для тестов)."""
        try:
            budget = float(timeout)
        except (TypeError, ValueError):
            budget = 0.0
        deadline = time.monotonic() + max(0.0, budget)
        while True:
            report = self.get(subagent_id)
            if report is None or report.state != STATE_RUNNING:
                return report
            if time.monotonic() >= deadline:
                return report
            time.sleep(0.02)

    # --- сам цикл ---------------------------------------------------------

    def _work(self, report: Report, event: threading.Event) -> None:
        try:
            client = self._client_factory()
        except SubagentError as exc:
            self._finish(report, STATE_ERROR, error=str(exc))
            return
        except Exception as exc:  # noqa: BLE001 — клиент не должен ронять ядро
            self._finish(report, STATE_ERROR, error="клиент модели недоступен: %s" % exc.__class__.__name__)
            return
        try:
            self._loop(report, event, client)
        except Exception as exc:  # noqa: BLE001 — наружу только текст
            _log.warning("Субагент %s упал: %s", report.id[:8], exc.__class__.__name__)
            self._finish(report, STATE_ERROR, error="сбой работы: %s" % exc.__class__.__name__)

    def _loop(self, report: Report, event: threading.Event, client) -> None:
        dispatcher = self._dispatcher(event)
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT.format(steps=self._limits.steps)},
            {"role": "user", "content": report.task},
        ]
        schemas = tool_schemas()
        for _step in range(self._limits.steps):
            if event.is_set():
                self._finish(report, STATE_CANCELLED, error="остановлен по просьбе")
                return
            if self._clock() - report.started > self._limits.seconds:
                self._finish(report, STATE_TIMEOUT, error="не уложился в %.0f с" % self._limits.seconds)
                return
            response = client.chat.completions.create(
                model=_model_name(),
                messages=messages,
                tools=schemas or None,
                stream=False,
            )
            message = response.choices[0].message
            calls = getattr(message, "tool_calls", None) or []
            report.steps += 1
            if not calls:
                text = _text(message)
                if not text:
                    self._finish(report, STATE_ERROR, error="субагент вернул пустой отчёт")
                    return
                self._finish(report, STATE_DONE, result=_clip(text))
                return
            messages.append(_assistant_msg(message))
            for call in calls[:MAX_CALLS_PER_STEP]:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": self._run_tool(dispatcher, call),
                    }
                )
        self._finish(
            report,
            STATE_TIMEOUT,
            error="израсходовал %d шагов и не закончил" % self._limits.steps,
        )

    def _dispatcher(self, event: threading.Event) -> Dispatcher:
        if self._context_factory is None:
            raise SubagentError("Субагент не может работать: ядро не подключило контекст.")
        try:
            context: ToolContext = self._context_factory(event)
        except TypeError:
            context = self._context_factory()
        # Субагент не спрашивает пользователя: подтверждение = отказ.
        context.confirm = lambda text, kind: False
        context.user_asked = False
        return Dispatcher(context)

    def _run_tool(self, dispatcher: Dispatcher, call) -> str:
        """Один вызов инструмента субагента. Возвращает текст для модели."""
        name = str(getattr(getattr(call, "function", None), "name", "") or "")
        if name not in TOOLS_WHITELIST:
            return (
                "Инструмент «%s» субагенту недоступен. Доступны: %s."
                % (name, ", ".join(TOOLS_WHITELIST))
            )
        args = _call_args(call)
        if name == "run_command":
            command = str(args.get("command") or "")
            try:
                from . import guard

                if guard.needs_confirm(command):
                    return (
                        "Разрушительные команды субагенту недоступны: он работает без "
                        "подтверждения пользователя. Опиши это в отчёте."
                    )
            except Exception as exc:  # noqa: BLE001 — проверка не должна ломать вызов
                _log.debug("Проверка команды субагента не удалась: %s", exc.__class__.__name__)
        try:
            return str(dispatcher.run(name, args))
        except ToolError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            _log.warning("Инструмент субагента %s упал: %s", name, exc.__class__.__name__)
            return "Инструмент не сработал: %s." % exc.__class__.__name__

    # --- завершение -------------------------------------------------------

    def _finish(self, report: Report, state: str, result: str = "", error: str = "") -> None:
        with self._lock:
            if report.state != STATE_RUNNING:
                return
            report.state = state
            report.result = result
            report.error = error
            report.finished = self._clock()
            self._running.discard(report.id)
            self._events.pop(report.id, None)
            text = self._notice(report)
        _log.info("Субагент %s завершён: %s", report.id[:8], state)
        self._notify(text, state)

    def _notice(self, report: Report) -> str:
        """Текст отчёта для пользователя (его же видит и озвучка)."""
        if report.state == STATE_DONE:
            return "Субагент «%s» готов: %s" % (report.title, report.result or "без подробностей")
        if report.state == STATE_ERROR:
            return "Субагент «%s» не справился: %s" % (report.title, report.error or "сбой")
        if report.state == STATE_CANCELLED:
            return "Субагент «%s» остановлен." % report.title
        return "Субагент «%s» %s." % (report.title, report.error or STATE_TITLES[report.state])

    def _notify(self, text: str, state: str) -> None:
        callback = self._notify_callback
        if callback is None:
            return
        try:
            callback(text, state)
        except Exception as exc:  # noqa: BLE001 — колбэк не должен ронять движок
            _log.warning("Колбэк субагентов упал: %s", exc.__class__.__name__)


def _copy(report: Report) -> Report:
    return Report(
        id=report.id,
        title=report.title,
        task=report.task,
        state=report.state,
        started=report.started,
        finished=report.finished,
        steps=report.steps,
        result=report.result,
        error=report.error,
    )


# --- инструмент для Кары ---------------------------------------------------

_runner: Optional[Runner] = None


def set_runner(runner: Optional[Runner]) -> None:
    """Подключает движок (вызывает ядро при старте)."""
    global _runner
    _runner = runner


def runner() -> Optional[Runner]:
    return _runner


def _describe(report: Report) -> str:
    state = STATE_TITLES.get(report.state, report.state)
    text = "«%s» — %s, шагов %d (%.0f с)" % (
        report.title,
        state,
        report.steps,
        report.seconds,
    )
    if report.result:
        text += "\n  отчёт: %s" % _clip(report.result, 300)
    if report.error:
        text += "\n  причина: %s" % report.error
    return text


def subagent_task(args: dict, ctx: ToolContext = None) -> str:
    """Инструмент: поручить длинную задачу короткому агенту. Не бросает наружу.

    ``ctx`` необязателен: диспетчер всегда передаёт контекст, но инструмент можно
    позвать и напрямую (документация, тесты) — субагенту он не нужен, работу
    делает собственный движок.
    """
    data = args if isinstance(args, dict) else {}
    action = str(data.get("action") or "run").strip().lower()
    engine = _runner
    if engine is None:
        return "Субагенты сейчас недоступны: ядро их не подключило."

    if action == "run":
        task = str(data.get("task") or "").strip()
        if not task:
            return "Не сказала, что поручить субагенту: нужен текст задачи."
        wait = data.get("wait")
        wait = True if wait is None else bool(wait)
        try:
            subagent_id = engine.submit(task, str(data.get("title") or ""))
        except SubagentError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 — модели нужен текст
            return "Не удалось запустить субагента: %s." % exc.__class__.__name__
        if not wait:
            return "Поручила субагенту: %s. Отчёт придёт сам." % _clip(task, 80)
        report = engine.wait(subagent_id)
        if report is None:
            return "Субагент потерялся — попробуй ещё раз."
        if report.state == STATE_RUNNING:
            return (
                "Субагент «%s» ещё работает (шагов %d). Спроси отчёт позже."
                % (report.title, report.steps)
            )
        if report.state == STATE_DONE:
            return "Отчёт субагента «%s» (шагов %d):\n%s" % (
                report.title,
                report.steps,
                report.result,
            )
        return "Субагент «%s» не закончил: %s" % (report.title, report.error or report.state)

    if action == "list":
        items = engine.list()
        if not items:
            return "Субагентов не запускала."
        return "Субагенты:\n" + "\n".join("- " + _describe(item) for item in items[:10])

    if action == "status":
        subagent_id = str(data.get("task_id") or "").strip()
        if not subagent_id:
            stats = engine.stats()
            return "Субагенты: всего %s, работают %s, готово %s." % (
                stats.get("total", 0),
                stats.get("running", 0),
                stats.get("done", 0),
            )
        report = engine.get(subagent_id)
        if report is None:
            return "Такого субагента не помню."
        return _describe(report)

    if action == "cancel":
        subagent_id = str(data.get("task_id") or "").strip()
        if not subagent_id:
            return "Не сказала, какого субагента останавливать."
        return engine.cancel(subagent_id)

    return "Не понимаю действие «%s»: умею run, list, status, cancel." % action


def register_tool() -> None:
    """Регистрирует инструмент (вызывает ядро до заморозки реестра)."""
    if REGISTRY.get("subagent_task") is not None:
        return
    register(
        ToolSpec(
            name="subagent_task",
            description=(
                "Субагент — отдельный короткий агент для длинной задачи. Дай ему поручение "
                "текстом: он сам сделает до %d шагов (читает файлы, смотрит папки, "
                "выполняет безобидные команды) и вернёт короткий отчёт. Используй, когда "
                "работа длинная и её не стоит тащить в диалог: «разбери все файлы в папке и "
                "скажи, где расхождения», «посчитай, сколько строк в каждом логе». "
                "Разрушительные действия субагенту недоступны. Одновременно работают %d, "
                "живёт %d секунд. По умолчанию ждём отчёт и возвращаем его; поставь "
                "wait=false, если хочешь отпустить его в фон." % (MAX_STEPS, MAX_RUNNING, int(TIME_LIMIT))
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["run", "list", "status", "cancel"],
                        "description": "run — поручить задачу, list — кто работал, status — подробности, cancel — остановить",
                    },
                    "task": {
                        "type": "string",
                        "description": "Что именно должен сделать субагент: одна конкретная задача своими словами",
                    },
                    "title": {
                        "type": "string",
                        "description": "Короткое название для отчёта, необязательно",
                    },
                    "wait": {
                        "type": "boolean",
                        "description": "Ждать отчёт (по умолчанию да) или отпустить субагента в фон",
                    },
                    "task_id": {
                        "type": "string",
                        "description": "Номер субагента для status и cancel",
                    },
                },
                "required": ["action"],
            },
            handler=subagent_task,
            mode=MODE_READ,
            timeout=WAIT_LIMIT + 10.0,
            max_output=REPORT_LIMIT + 500,
            category="system",
            examples=("разбери файлы в рабочей папке и скажи, где расхождения",),
        )
    )
