"""Диспетчер инструментов: единственная дорога от модели к исполнителям.

Идея простая: **ни один инструмент не выполняется сам по себе**. Модель называет имя
и аргументы, дальше диспетчер по очереди проверяет:

1. аварийный стоп (пользователь нажал «Стоп!» или дважды Esc) — сразу отказ;
2. лимиты: вызовов за ход/сессию и времени (STEPS_PER_TURN, TURN_TIME_LIMIT,
   CALLS_PER_SESSION, SESSION_TIME_LIMIT) — чтобы Кара не могла уйти в лавину;
3. режим доступа: у инструмента есть минимальный режим, и если текущий ниже —
   отказ с подсказкой «переключите в трее» (режим меняет ТОЛЬКО пользователь);
4. границы (guard): путь внутри разрешённого, команда не из стоп-листа;
5. подтверждение: разрушительное — ВСЕГДА, даже в полном доступе; просьба
   пользователя считается согласием только для неразрушительных действий;
6. исполнение с таймаутом, обрезкой вывода и возможностью прервать процесс;
7. журнал: время, инструмент, аргументы, результат, кто подтвердил.

Ошибки наружу уходят понятным текстом (модель их читает), без трейсбеков.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .. import log
from . import limits
from .registry import MODE_ORDER, REGISTRY, ToolError, ToolSpec

_log = log.get("kara.tools")


class ToolRefused(ToolError):
    """Отказ диспетчера: режим, лимит, подтверждение, аварийный стоп."""


@dataclass
class ToolContext:
    """Всё, что нужно инструменту для работы и для отчёта."""

    workdir: Path
    mode: str
    #: (текст вопроса, вид) -> разрешено ли. Ставится ядром (кнопки в окне).
    confirm: Callable[[str, str], bool] = lambda text, kind: False
    #: Запросы подтверждения пользователю: сколько и по какому поводу (для журнала).
    confirmed_by: str = ""
    #: Путь, который пользователь разрешил явно (выход из рабочей папки).
    allow_outside: bool = False
    #: Пользователь сам попросил — согласие для неразрушительных действий.
    user_asked: bool = False
    #: Проверка «нас остановили» (инструмент должен уметь прерваться).
    cancelled: Callable[[], bool] = lambda: False
    #: Регистрация процесса: по аварийному стопу диспетчер его убьёт.
    register_process: Callable[[object], None] = lambda proc: None
    unregister_process: Callable[[object], None] = lambda proc: None
    journal: object = None
    guard: object = None
    #: Дополнительные данные инструмента (заполняет сам обработчик при нужде).
    extra: dict = field(default_factory=dict)


class Dispatcher:
    """Проверяет и исполняет вызовы инструментов."""

    def __init__(
        self,
        context: ToolContext,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.ctx = context
        self._clock = clock
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._proc = None
        self._calls = 0
        self._spent = 0.0
        self._turn_calls = 0
        self._turn_started = self._clock()
        self._turn_spent = 0.0

    # --- учёт и остановка ----------------------------------------------------

    def start_turn(self) -> None:
        """Начало нового хода: счётчики хода сбрасываются, сессия — нет."""
        with self._lock:
            self._turn_calls = 0
            self._turn_started = self._clock()
            self._turn_spent = 0.0

    def stop(self, reason: str = "пользователь") -> None:
        """Аварийный стоп: запрет новых вызовов и убийство текущего процесса."""
        self._stop.set()
        proc = self._proc
        if proc is not None:
            _kill_tree(proc)
        _log.warning("Аварийный стоп (%s): выполнение прекращено", reason)

    def resume(self) -> None:
        """Снять аварийный стоп (пользователь снова разрешил работу)."""
        self._stop.clear()

    def stopped(self) -> bool:
        return self._stop.is_set()

    def stats(self) -> dict:
        with self._lock:
            return {
                "calls": self._calls,
                "spent": round(self._spent, 1),
                "turn_calls": self._turn_calls,
                "turn_spent": round(self._turn_spent, 1),
                "stopped": self._stop.is_set(),
            }

    # --- основной путь -------------------------------------------------------

    def run(self, name: str, args: dict) -> str:
        spec = REGISTRY.get(name)
        started = self._clock()
        if spec is None:
            return "Не знаю такого инструмента: %s." % name
        try:
            self._check_stop()
            self._check_limits(spec)
            self._check_mode(spec)
            prepared = self._check_bounds(spec, args or {})
            confirmed = self._confirm(spec, prepared)
            result = self._execute(spec, prepared)
            ok = True
        except ToolRefused as e:
            result, ok, confirmed = str(e), False, ""
        except ToolError as e:
            result, ok, confirmed = str(e), False, ""
        except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            _log.warning("Инструмент %s упал: %s", name, e.__class__.__name__)
            result, ok, confirmed = "Инструмент не сработал: %s." % e, False, ""
        seconds = self._clock() - started
        self._note(name, args or {}, result, seconds, ok)
        return result

    # --- проверки ------------------------------------------------------------

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise ToolRefused("Остановлено пользователем — ничего не выполняю.")

    def _check_limits(self, spec: ToolSpec) -> None:
        with self._lock:
            if self._calls >= limits.CALLS_PER_SESSION:
                raise ToolRefused(
                    "За эту сессию сделано %d вызовов инструментов — это потолок. "
                    "Перезапустите Кару, если нужно продолжать." % limits.CALLS_PER_SESSION
                )
            if self._spent >= limits.SESSION_TIME_LIMIT:
                raise ToolRefused("Инструменты работали уже %.0f мин — потолок сессии."
                                  % (limits.SESSION_TIME_LIMIT / 60.0))
            if self._turn_calls >= limits.STEPS_PER_TURN:
                raise ToolRefused(
                    "За один ход можно не больше %d шагов — сделайте следующий шаг "
                    "отдельной просьбой." % limits.STEPS_PER_TURN
                )
            if self._turn_spent >= limits.TURN_TIME_LIMIT:
                raise ToolRefused("Этот ход длится слишком долго (%.0f с) — остановилась."
                                  % limits.TURN_TIME_LIMIT)

    def _check_mode(self, spec: ToolSpec) -> None:
        if MODE_ORDER[self.ctx.mode] < MODE_ORDER[spec.mode]:
            from .registry import MODE_TITLES

            raise ToolRefused(
                "Для «%s» нужен режим доступа «%s», а сейчас «%s». Режим переключает "
                "пользователь (трей → Доступ Кары)."
                % (spec.name, MODE_TITLES.get(spec.mode, spec.mode), MODE_TITLES.get(self.ctx.mode, self.ctx.mode))
            )

    def _check_bounds(self, spec: ToolSpec, args: dict) -> dict:
        """Приводит аргументы к безопасному виду: пути и команды проверяет guard.

        Отказ проверки — это ОТКАЗ (а не «инструмент сломался»): формулировка
        важна, модель читает её и должна понять, что делать дальше.
        """
        guard = self.ctx.guard
        if guard is None:
            from . import guard as guard_module

            guard = guard_module
        prepared = dict(args)
        try:
            command = prepared.get("command")
            if isinstance(command, str):
                prepared["command"] = guard.check_command(command, workdir=self.ctx.workdir)
            for key in ("path", "name", "file"):
                value = prepared.get(key)
                if isinstance(value, str) and value.strip():
                    write = spec.category == "files" and spec.name in ("write_file", "edit_file")
                    prepared[key] = str(
                        guard.check_path(
                            value,
                            self.ctx.mode,
                            self.ctx.workdir,
                            write=write,
                            allow_outside=self.ctx.allow_outside,
                        )
                    )
        except Exception as e:  # noqa: BLE001 — любая проверка = отказ с текстом
            raise ToolRefused(str(e) or "Действие не разрешено в текущем режиме.") from e
        return prepared

    def _destructive(self, spec: ToolSpec, args: dict) -> bool:
        if spec.destructive:
            return True
        command = args.get("command")
        if isinstance(command, str):
            guard = self.ctx.guard
            if guard is None:
                from . import guard as guard_module

                guard = guard_module
            return bool(guard.needs_confirm(command))
        if spec.name == "write_file":
            # Перезапись существующего файла — разрушительное действие.
            path = args.get("path")
            try:
                return bool(path) and Path(str(path)).exists()
            except OSError:
                return True
        return bool(spec.requires_confirm)

    def _confirm(self, spec: ToolSpec, args: dict) -> str:
        if not self._destructive(spec, args):
            return ""
        who = "пользователь"
        text = _confirm_text(spec, args)
        if not self.ctx.confirm(text, "destructive"):
            raise ToolRefused("Пользователь не подтвердил действие — ничего не сделала.")
        return who

    # --- исполнение ----------------------------------------------------------

    def _execute(self, spec: ToolSpec, args: dict) -> str:
        timeout = max(1.0, min(float(spec.timeout), limits.COMMAND_TIMEOUT_MAX))
        box: dict = {}
        started = self._clock()
        # Пока инструмент работает, диспетчер САМ отслеживает его процесс и сам
        # отвечает на вопрос «нас остановили» — иначе аварийный стоп не убивал бы
        # уже запущенную команду (проверено тестом).
        ctx = self.ctx
        previous = (ctx.register_process, ctx.unregister_process, ctx.cancelled)
        ctx.register_process = self._track_process
        ctx.unregister_process = self._untrack_process
        ctx.cancelled = self.stopped

        def work() -> None:
            try:
                box["result"] = spec.handler(args, ctx)
            except ToolError as e:
                box["error"] = str(e)
            except Exception as e:  # noqa: BLE001
                _log.warning("Инструмент %s: %s", spec.name, e.__class__.__name__)
                box["error"] = "Не получилось: %s." % e

        thread = threading.Thread(target=work, name="kara-tool-%s" % spec.name, daemon=True)
        thread.start()
        thread.join(timeout)
        seconds = self._clock() - started
        ctx.register_process, ctx.unregister_process, ctx.cancelled = previous
        with self._lock:
            self._calls += 1
            self._turn_calls += 1
            self._spent += seconds
            self._turn_spent += seconds
        if thread.is_alive():
            # Инструмент не уложился: просим его прерваться и отвечаем отказом.
            ctx.extra["cancel"] = True
            proc = self._proc
            if proc is not None:
                _kill_tree(proc)
            raise ToolRefused(
                "«%s» не успел за %.0f с и был остановлен." % (spec.name, timeout)
            )
        if "error" in box:
            raise ToolError(box["error"])
        return _trim(str(box.get("result") or ""), spec.max_output)

    def _track_process(self, proc) -> None:
        with self._lock:
            self._proc = proc

    def _untrack_process(self, proc) -> None:
        with self._lock:
            if self._proc is proc:
                self._proc = None

    # --- журнал --------------------------------------------------------------

    def _note(self, name: str, args: dict, result: str, seconds: float, ok: bool) -> None:
        journal = self.ctx.journal
        if journal is None:
            try:
                from . import journal as journal_module

                journal = journal_module
            except Exception:  # noqa: BLE001 — журнал не важнее работы
                return
        try:
            journal.record(
                name,
                args,
                result,
                mode=self.ctx.mode,
                confirmed=self.ctx.confirmed_by,
                ok=ok,
                seconds=seconds,
            )
        except Exception as e:  # noqa: BLE001
            _log.warning("Журнал не записал вызов %s: %s", name, e.__class__.__name__)


def _confirm_text(spec: ToolSpec, args: dict) -> str:
    if spec.name == "run_command":
        return "Выполнить команду?\n\n%s\n\nЭто может изменить данные." % str(args.get("command") or "")[:300]
    if spec.name == "write_file":
        return "Записать файл «%s»?" % Path(str(args.get("path") or "")).name
    return "Разрешить действие «%s»?" % spec.name


def _trim(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + "\n… (обрезано, всего %d символов)" % len(text)


def _kill_tree(proc) -> None:
    """Гасит процесс вместе с потомками (иначе дочерние останутся висеть)."""
    try:
        import subprocess

        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass
