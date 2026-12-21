"""Фоновые задачи Кары: работа в отдельном потоке, итог — в окно.

Зачем: напоминание — это таймер, который просто говорит текст. А «проверь
обновления и скажи, когда закончишь» требует настоящей работы (запросы, чтение
файлов, сборка отчёта). Такая работа не должна занимать голосовой ход —
пользователь ждёт ответа, — поэтому она уходит в поток, а итог возвращается
колбэком ``notify(text, state)``.

Границы (они же — «чего фоновые задачи НЕ умеют»):
* одновременно работают не больше ``MAX_TASKS`` задач, за окно в 10 минут можно
  запустить не больше ``MAX_PER_10MIN`` — сверх лимита честный отказ, а не очередь;
* одна задача ограничена ``TASK_TIMEOUT``; таймаут НЕ убивает поток (Python этого
  не умеет), а помечает задачу и просит её остановиться флагом отмены;
* запись о задаче живёт в памяти до ``MAX_LIFETIME`` и потом забывается —
  после перезапуска Кары задач нет (на диск ничего не пишется);
* задача не зовёт инструменты и модель: движок не держит ссылку на ядро,
  единственный канал наружу — ``notify``;
* расписания (cron), повторов, приоритетов и очереди ожидания нет: «занято» —
  это отказ, а не «запущу, когда освободится».

Строго stdlib: threading, time, uuid, dataclasses, inspect.
"""

import inspect
import threading
import time
import uuid
from dataclasses import dataclass, fields
from typing import Callable, Dict, List, Optional

from .. import log

_log = log.get("kara.tools.background")

# --- потолки, выбранные владельцем (свои и заметно меньше «взрослых» агентов) --
#: Одновременно выполняющихся задач: больше трёх голосовому ассистенту не нужно.
MAX_TASKS = 3
#: Сколько задач можно запустить за окно в 10 минут (защита от лавины).
MAX_PER_10MIN = 10
#: Окно для MAX_PER_10MIN, секунды.
WINDOW_SECONDS = 600.0
#: Потолок жизни одной записи о задаче (20 часов).
MAX_LIFETIME = 20 * 3600
#: Потолок на выполнение одной задачи (10 минут).
TASK_TIMEOUT = 1800.0

#: Сколько символов результата храним в Task (и отдаём в notify — ещё короче).
MAX_RESULT_CHARS = 12000
#: Сколько символов названия задачи принимаем (остальное отрезаем).
MAX_TITLE_CHARS = 120
#: Сколько символов результата попадает в текст уведомления.
MAX_NOTIFY_CHARS = 400
#: Как часто сторож проверяет таймауты, пока есть работающие задачи.
MONITOR_INTERVAL = 0.25

#: Состояния задачи.
STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_ERROR = "error"
STATE_CANCELLED = "cancelled"
STATE_TIMEOUT = "timeout"

STATE_TITLES = {
    STATE_RUNNING: "выполняется",
    STATE_DONE: "готова",
    STATE_ERROR: "ошибка",
    STATE_CANCELLED: "отменена",
    STATE_TIMEOUT: "не уложилась во время",
}


class BackgroundError(RuntimeError):
    """Отказ фонового движка (текст пригоден для показа пользователю)."""


@dataclass(frozen=True)
class Limits:
    """Потолки движка; меняются в одном месте и только осознанно."""

    max_tasks: int = MAX_TASKS
    per_window: int = MAX_PER_10MIN
    window: float = WINDOW_SECONDS
    task_timeout: float = TASK_TIMEOUT
    max_lifetime: float = MAX_LIFETIME


DEFAULT_LIMITS = Limits()

_LIMIT_FIELDS = frozenset(item.name for item in fields(Limits))


def normalize_limits(raw) -> Limits:
    """Limits | dict | None → Limits с проверкой значений."""
    if raw is None:
        return DEFAULT_LIMITS
    if isinstance(raw, Limits):
        limits = raw
    elif isinstance(raw, dict):
        unknown = sorted(set(raw) - _LIMIT_FIELDS)
        if unknown:
            raise BackgroundError(
                "Неизвестные поля лимитов: %s. Можно: %s"
                % (", ".join(unknown), ", ".join(sorted(_LIMIT_FIELDS)))
            )
        limits = Limits(**raw)
    else:
        raise BackgroundError("limits должен быть Limits или словарём, а не %r" % (type(raw).__name__,))
    for name in ("max_tasks", "per_window"):
        value = getattr(limits, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise BackgroundError("Лимит %s должен быть целым числом ≥ 1" % name)
    for name in ("window", "task_timeout", "max_lifetime"):
        value = getattr(limits, name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise BackgroundError("Лимит %s должен быть числом > 0" % name)
    return limits


@dataclass
class Task:
    """Одна фоновая задача. Поля — «снимок» для окна/трея."""

    id: str
    title: str
    state: str
    started: float
    finished: float
    result: str
    error: str

    @property
    def alive(self) -> bool:
        return self.state == STATE_RUNNING

    @property
    def seconds(self) -> float:
        """Сколько задача заняла (или занимает сейчас)."""
        return max(0.0, (self.finished or self.started) - self.started)


def _clean_title(title) -> str:
    text = " ".join(str(title or "").split())
    if not text:
        raise BackgroundError("Нужно название задачи — что именно делаю")
    return text[:MAX_TITLE_CHARS]


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _window_text(seconds: float) -> str:
    """Окно лимита по-человечески: «10 мин» или «45 с»."""
    if seconds >= 120:
        return "%d мин" % int(round(seconds / 60))
    return "%d с" % int(seconds)


#: Имена, по которым узнаём параметр-флаг отмены у работы с необязательным аргументом.
_CANCEL_NAME_HINTS = ("cancel", "cancelled", "cancel_event", "stop", "stopped", "abort")


def _wants_cancel_flag(work: Callable) -> bool:
    """Принимает ли work флаг отмены: work(cancel_event) или work().

    Правила (по убыванию уверенности):
    * ``*args`` — принимает, передаём флаг;
    * ровно один обязательный позиционный параметр — это флаг;
    * один необязательный параметр — флаг только если он назван как флаг
      (``cancel_event=None``); иначе это обычное замыкание вроде
      ``lambda index=0: ...``, и подсовывать ему Event нельзя;
    * иначе — работа без аргументов.

    Ошибки разбора сигнатуры (встроенные функции, обёртки) трактуем как «без
    аргументов»: работа без аргумента поддерживается всегда.
    """
    try:
        signature = inspect.signature(work)
    except (TypeError, ValueError):
        return False
    parameters = list(signature.parameters.values())
    if any(item.kind == item.VAR_POSITIONAL for item in parameters):
        return True
    positional = [
        item for item in parameters
        if item.kind in (item.POSITIONAL_ONLY, item.POSITIONAL_OR_KEYWORD)
    ]
    required = [item for item in positional if item.default is inspect.Parameter.empty]
    if len(required) == 1:
        return True
    if len(required) == 0 and len(positional) == 1:
        name = positional[0].name.lower()
        return any(hint in name for hint in _CANCEL_NAME_HINTS)
    return False


class Runner:
    """Движок фоновых задач: submit/get/list/cancel/cancel_all/stats/wait."""

    def __init__(self, *, notify=None, limits=None, clock=time.monotonic):
        self._notify_callback = notify
        self._limits = normalize_limits(limits)
        self._clock = clock if callable(clock) else time.monotonic
        self._lock = threading.Lock()
        self._tasks: Dict[str, Task] = {}
        self._events: Dict[str, threading.Event] = {}
        self._running: set = set()
        self._submissions: List[float] = []
        self._monitor = None

    # --- публичный интерфейс ---------------------------------------------
    @property
    def limits(self) -> Limits:
        return self._limits

    def submit(self, title: str, work: Callable) -> str:
        """Запускает work в фоновом потоке и возвращает id задачи."""
        if not callable(work):
            raise BackgroundError("Нужна функция work — что именно делать")
        clean_title = _clean_title(title)
        self._maintain()
        with self._lock:
            now = self._clock()
            self._submissions = [
                moment for moment in self._submissions
                if now - moment < self._limits.window
            ]
            running = len(self._running)
            if running >= self._limits.max_tasks:
                raise BackgroundError(
                    "Не могу взять ещё одну задачу: уже выполняется %d из %d. "
                    "Дождись, пока закончится хотя бы одна." % (running, self._limits.max_tasks)
                )
            used = len(self._submissions)
            if used >= self._limits.per_window:
                oldest = min(self._submissions)
                wait = max(0.0, self._limits.window - (now - oldest))
                raise BackgroundError(
                    "За последние %s запущено уже %d задач — это потолок. "
                    "Следующую можно через %d с."
                    % (_window_text(self._limits.window), self._limits.per_window, int(wait))
                )
            task = Task(
                id=uuid.uuid4().hex,
                title=clean_title,
                state=STATE_RUNNING,
                started=now,
                finished=0.0,
                result="",
                error="",
            )
            event = threading.Event()
            wants_flag = _wants_cancel_flag(work)
            self._tasks[task.id] = task
            self._events[task.id] = event
            self._running.add(task.id)
            self._submissions.append(now)
        # Уведомление о старте — строго ДО запуска работы: иначе очень быстрая
        # задача успела бы сообщить «готова» раньше, чем «запущена».
        self._notify("Задача «%s» запущена." % clean_title, STATE_RUNNING)
        thread = threading.Thread(
            target=self._run,
            args=(task, work, event, wants_flag),
            name="kara-bg-" + task.id[:8],
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError as e:
            with self._lock:
                self._tasks.pop(task.id, None)
                self._events.pop(task.id, None)
                self._running.discard(task.id)
                if self._submissions:
                    self._submissions.pop()
            self._notify(
                "Задача «%s» не запустилась: не удалось создать поток." % clean_title,
                STATE_ERROR,
            )
            raise BackgroundError("Не смогла запустить поток задачи: %s" % e) from e
        self._ensure_monitor()
        _log.info("Фоновая задача %s запущена: %s", task.id[:8], clean_title)
        return task.id

    def get(self, task_id: str) -> Optional[Task]:
        """Снимок задачи или None."""
        self._maintain()
        with self._lock:
            task = self._tasks.get(str(task_id))
            return _copy(task) if task is not None else None

    def list(self) -> List[Task]:
        """Все известные задачи: сначала запущенные, затем завершённые."""
        self._maintain()
        with self._lock:
            tasks = [_copy(task) for task in self._tasks.values()]
        tasks.sort(key=lambda item: (item.state != STATE_RUNNING, item.started, item.id))
        return tasks

    def cancel(self, task_id: str) -> str:
        """Просит задачу остановиться. Возвращает понятный текст для человека."""
        self._maintain()
        notification = None
        with self._lock:
            task = self._tasks.get(str(task_id))
            if task is None:
                return "Такой задачи нет: %s" % task_id
            if task.state != STATE_RUNNING:
                return "Задача «%s» уже %s — отменять нечего." % (
                    task.title, STATE_TITLES.get(task.state, task.state)
                )
            task.state = STATE_CANCELLED
            task.finished = self._clock()
            event = self._events.get(task.id)
            if event is not None:
                event.set()
            self._running.discard(task.id)
            text = (
                "Отменяю задачу «%s»: она остановится, когда проверит флаг отмены."
                % task.title
            )
            notification = ("Задача «%s» отменена." % task.title, STATE_CANCELLED)
        _log.info("Фоновая задача %s отменена", task_id)
        if notification is not None:
            self._notify(*notification)
        return text

    def cancel_all(self) -> int:
        """Отменяет все идущие задачи; возвращает, сколько реально отменила."""
        self._maintain()
        with self._lock:
            running = list(self._running)
        cancelled = 0
        for task_id in running:
            with self._lock:
                task = self._tasks.get(task_id)
                if task is None or task.state != STATE_RUNNING:
                    continue
            self.cancel(task_id)
            cancelled += 1
        return cancelled

    def stats(self) -> dict:
        """Состояние движка для трея и журнала (без ссылок на задачи)."""
        self._maintain()
        with self._lock:
            tasks = list(self._tasks.values())
            by_state = {state: 0 for state in STATE_TITLES}
            for task in tasks:
                by_state[task.state] = by_state.get(task.state, 0) + 1
            return {
                "running": len(self._running),
                "tasks": len(tasks),
                "done": by_state.get(STATE_DONE, 0),
                "failed": by_state.get(STATE_ERROR, 0),
                "cancelled": by_state.get(STATE_CANCELLED, 0),
                "timed_out": by_state.get(STATE_TIMEOUT, 0),
                "limit_tasks": self._limits.max_tasks,
                "limit_per_window": self._limits.per_window,
                "window_seconds": self._limits.window,
                "window_used": len(self._submissions),
                "task_timeout": self._limits.task_timeout,
                "max_lifetime": self._limits.max_lifetime,
            }

    def wait(self, task_id: str, timeout: float) -> Optional[Task]:
        """Ждёт завершения задачи (для тестов и для «дождись и покажи»).

        Возвращает снимок задачи: с состоянием running, если время вышло,
        и None, если такой задачи нет. Не бросает.
        """
        try:
            budget = float(timeout)
        except (TypeError, ValueError):
            budget = 0.0
        deadline = time.monotonic() + max(0.0, budget)
        while True:
            self._maintain()
            task = self.get(task_id)
            if task is None or task.state != STATE_RUNNING:
                return task
            if time.monotonic() >= deadline:
                return task
            time.sleep(0.01)

    # --- внутреннее ------------------------------------------------------
    def _ensure_monitor(self) -> None:
        """Один сторож на движок: без него таймаут заметили бы только по запросу."""
        with self._lock:
            if self._monitor is not None and self._monitor.is_alive():
                return
            monitor = threading.Thread(
                target=self._monitor_loop, name="kara-bg-monitor", daemon=True
            )
            self._monitor = monitor
            monitor.start()

    def _monitor_loop(self) -> None:
        while True:
            time.sleep(MONITOR_INTERVAL)
            self._maintain()
            with self._lock:
                if not self._running:
                    self._monitor = None
                    return

    def _maintain(self) -> None:
        """Проверяет таймауты и срок жизни; уведомления шлёт уже без блокировки."""
        for text, state in self._expire():
            self._notify(text, state)

    def _expire(self) -> list:
        pending = []
        with self._lock:
            now = self._clock()
            for task_id in list(self._running):
                task = self._tasks.get(task_id)
                if task is None or task.state != STATE_RUNNING:
                    self._running.discard(task_id)
                    continue
                if now - task.started < self._limits.task_timeout:
                    continue
                task.state = STATE_TIMEOUT
                task.error = "не уложилась в %s" % _window_text(self._limits.task_timeout)
                task.finished = now
                event = self._events.get(task_id)
                if event is not None:
                    event.set()
                self._running.discard(task_id)
                pending.append((self._notice_text(task), STATE_TIMEOUT))
                _log.warning("Фоновая задача %s не уложилась в таймаут", task_id[:8])
            for task_id, task in list(self._tasks.items()):
                if task.finished and now - task.finished > self._limits.max_lifetime:
                    del self._tasks[task_id]
                    self._events.pop(task_id, None)
        return pending

    def _run(self, task: Task, work: Callable, event: threading.Event, wants_flag: bool) -> None:
        try:
            result = work(event) if wants_flag else work()
            if result is None:
                result = ""
            elif not isinstance(result, str):
                result = str(result)
            self._finish(task, STATE_DONE, result=_clip(result, MAX_RESULT_CHARS))
        except Exception as e:  # noqa: BLE001 — ошибка работы не должна никого будить
            self._finish(
                task, STATE_ERROR, error=_clip("%s: %s" % (type(e).__name__, e), MAX_RESULT_CHARS)
            )

    def _finish(self, task: Task, state: str, result: str = "", error: str = "") -> None:
        with self._lock:
            if task.state != STATE_RUNNING:
                # Задачу уже отменили или сняли по таймауту: поздний итог не
                # перетирает решение пользователя.
                _log.info("Поздний итог задачи %s проигнорирован (состояние %s)",
                          task.id[:8], task.state)
                self._events.pop(task.id, None)
                return
            task.state = state
            task.result = result
            task.error = error
            task.finished = self._clock()
            self._running.discard(task.id)
            self._events.pop(task.id, None)
            text = self._notice_text(task)
        _log.info("Фоновая задача %s завершена: %s", task.id[:8], state)
        self._notify(text, state)

    def _notice_text(self, task: Task) -> str:
        """Человеческий текст уведомления: его читает и озвучка, и окно."""
        title = task.title
        if task.state == STATE_DONE:
            if task.result:
                return "Задача «%s» готова: %s" % (title, _clip(task.result, MAX_NOTIFY_CHARS))
            return "Задача «%s» готова." % title
        if task.state == STATE_ERROR:
            return "Задача «%s» не удалась: %s" % (title, _clip(task.error, MAX_NOTIFY_CHARS))
        if task.state == STATE_CANCELLED:
            return "Задача «%s» отменена." % title
        if task.state == STATE_TIMEOUT:
            return "Задача «%s» %s — попросила её остановиться." % (title, task.error)
        return "Задача «%s»: %s" % (title, STATE_TITLES.get(task.state, task.state))

    def _notify(self, text: str, state: str) -> None:
        callback = self._notify_callback
        if callback is None:
            return
        try:
            callback(text, state)
        except Exception as e:  # noqa: BLE001 — колбэк не должен ронять движок
            _log.warning("Колбэк notify упал: %s", e.__class__.__name__)


def _copy(task: Task) -> Task:
    """Копия задачи: наружу не отдаём объект, который меняет рабочий поток."""
    return Task(
        id=task.id,
        title=task.title,
        state=task.state,
        started=task.started,
        finished=task.finished,
        result=task.result,
        error=task.error,
    )
