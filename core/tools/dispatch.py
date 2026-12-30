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
from . import guard, limits
from .registry import MODE_ORDER, REGISTRY, ToolError, ToolSpec

_log = log.get("kara.tools")

#: Виды действий, для которых просьба человека считается согласием, поэтому
#: кнопок в окне нет (та же пара, что в ядре: ``Kara.CONSENT_KINDS``). Нужны,
#: чтобы журнал называл источник подтверждения честно, а не «пользователь»
#: всегда. Совпадение с ядром проверяет tests/test_journal_confirm.py.
_CONSENT_KINDS = frozenset({"file_write", "form_submit"})

#: Инструменты, у которых аргумент «name» — это имя ФАЙЛА (путь), а не что-то ещё.
#: Живой баг 30.12.2026: диспетчер разворачивал «name» в путь у ВСЕХ инструментов —
#: ui_click(name="Проверить") искал «C:\...\Documents\Кара\Проверить» и не находил
#: кнопку; так же ломались ui_text/ui_scroll (название элемента), find_files (маска)
#: и voice_profile (имя человека). Теперь «name» — путь только там, где это
#: действительно файл; у оконных инструментов это название кнопки/элемента.
_NAME_AS_PATH_TOOLS = frozenset({
    "read_document", "edit_document", "format_document", "excel", "office",
})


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
        """Начало нового хода: счётчики хода сбрасываются, сессия — нет.

        Здесь же снимается флаг «прервать текущий инструмент»: он ставится при
        таймауте (run, ниже) и живёт до конца хода — этого требует работающая
        команда, которая видит его в своём цикле опроса (builtin.py). Но ход
        кончился — флаг обязан исчезнуть, иначе КАЖДАЯ следующая команда
        отвечала бы «Остановлено пользователем» до перезапуска Кары (находка
        аудита 19.11.2026: один таймаут ломал работу до конца сессии).
        Снимаем в начале хода, а не после таймаута: сразу после таймаута
        обработчик ещё жив и должен увидеть сигнал.
        """
        with self._lock:
            self._turn_calls = 0
            self._turn_started = self._clock()
            self._turn_spent = 0.0
            self.ctx.extra.pop("cancel", None)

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
        # Флаг таймаута — тоже признак «работу прекратили»: раз пользователь
        # разрешил снова, он не должен блокировать следующие команды.
        with self._lock:
            self.ctx.extra.pop("cancel", None)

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
        """Проверяет пути и команду; выход за рабочую папку — повод СПРОСИТЬ.

        Разделяем два случая:
        * системные места (Windows, Program Files, ProgramData, устройства) —
          отказ, который не открывается даже разрешением пользователя;
        * просто «вне рабочей папки» — не отказ, а подтверждение с показом пути
          (владелец: «выход из неё — только по явному разрешению»).
        """
        guard = self._guard()
        prepared = dict(args)
        outside: list = []
        try:
            command = prepared.get("command")
            if isinstance(command, str):
                # Разрешение пользователя должно работать одинаково и для
                # аргументов-путей, и для путей внутри команды. guard умеет
                # allow_outside с версии, где это добавили; если его ещё нет —
                # работаем как раньше (жёсткий отказ).
                try:
                    prepared["command"] = guard.check_command(
                        command, workdir=self.ctx.workdir, allow_outside=self.ctx.allow_outside
                    )
                except TypeError:
                    prepared["command"] = guard.check_command(command, workdir=self.ctx.workdir)
                outside.extend(self._outside_paths(prepared["command"]))
            # «name» — путь только у файловых инструментов (см. _NAME_AS_PATH_TOOLS);
            # у оконных ui_click/ui_text/ui_scroll это название элемента, у find_files —
            # маска, у voice_profile — имя человека: в путь их превращать нельзя.
            name_as_path = getattr(spec, "name", "") in _NAME_AS_PATH_TOOLS
            path_keys = ("path", "name", "file") if name_as_path else ("path", "file")
            for key in path_keys:
                value = prepared.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                # Выдуманный путь профиля (живая жалоба владельца 11.11.2026):
                # хвост «…\Documents\Kara\<файл>» ведём в рабочую папку, а
                # остальное объясняем словами вместо «[WinError 5]».
                fixed, note = guard.fix_guessed_path(value, self.ctx.workdir)
                if fixed is None and note:
                    raise ToolRefused(guard.no_such_folder(value, self.ctx.workdir))
                if fixed is not None:
                    _log.info("Выдуманный путь %s → %s", value, fixed)
                    prepared[key] = str(fixed)
                    value = str(fixed)
                write = self._is_write_spec(spec)
                try:
                    resolved_value = str(
                        guard.check_path(
                            value,
                            self.ctx.mode,
                            self.ctx.workdir,
                            write=write,
                            allow_outside=self.ctx.allow_outside,
                        )
                    )
                except Exception as e:  # noqa: BLE001 — решаем: запрет или разрешение
                    if self._forbidden(value) or (
                        write and guard.is_write_forbidden_path(value)
                    ):
                        # Закрыто навсегда: устройства, биометрия, файлы Кары и
                        # системные места для записи. Разрешение не помогает.
                        raise ToolRefused(str(e)) from e
                    outside.append(str(value))
                    continue
                prepared[key] = resolved_value
                # Путь вне рабочей папки: чтение свободно, запись спрашивает
                # человека (раньше здесь был жёсткий отказ — владелец отменил).
                if not guard.is_inside(resolved_value, self.ctx.workdir):
                    outside.append(resolved_value)
        except ToolRefused:
            raise
        except Exception as e:  # noqa: BLE001 — любая проверка = отказ с текстом
            raise ToolRefused(str(e) or "Действие не разрешено в текущем режиме.") from e
        # Чтение свободно везде, а запись вне рабочей папки спрашивает человек:
        # отдельного запрета «вне папки» больше нет — список путей нужен только
        # для текста подтверждения и решения «спрашивать или нет».
        self.ctx.extra["outside_paths"] = outside
        return prepared

    def _is_write_spec(self, spec: ToolSpec) -> bool:
        """Меняет ли инструмент файлы (для guard это отдельные правила)."""
        return bool(getattr(spec, "destructive", False)) or spec.name in (
            "write_file",
            "edit_file",
        )

    def _guard(self):
        guard = self.ctx.guard
        if guard is None:
            from . import guard as guard_module

            guard = guard_module
        return guard

    def _forbidden(self, raw: str) -> bool:
        """Пути, которые не открывает даже разрешение пользователя.

        Устройства, служебные имена, биометрия и служебные файлы Кары — закрыты и
        для чтения. Системные ПАПКИ Windows сюда НЕ входят: их закрывает только
        запись (`guard.is_write_forbidden_path`), чтение владелец разрешил везде
        (14.11.2026).
        """
        guard = self._guard()
        checker = getattr(guard, "is_forbidden_path", None)
        if callable(checker):
            try:
                if checker(raw):
                    return True
            except Exception as e:  # noqa: BLE001 — отказ важнее диагностики
                _log.debug("Проверка запрещённого пути не удалась: %s", e.__class__.__name__)
        text = str(raw).lower().replace("/", "\\")
        if "\\\\.\\" in text or "\\\\?\\" in text:
            return True
        head = Path(text).name.split(".")[0].upper()
        return head in {"CON", "NUL", "PRN", "AUX"} or head.startswith("COM") or head.startswith("LPT")

    def _outside_paths(self, command: str) -> list:
        """Абсолютные пути из строки команды, которые выходят за рабочую папку.

        Ищем то, что реально может увести наружу: путь с диском, UNC-путь,
        «cd /» и «cd C:\\» (корень диска); переменные окружения раскрываем.
        Без этой проверки песочница обходилась одной командой — нашла qa-verify.
        """
        import os
        import re

        text = os.path.expandvars(str(command))
        found: list = []
        for pattern in (r"[A-Za-z]:[\\/][^\s\"';|&>]*", r"\\\\[^\s\"';|&>]+"):
            found.extend(re.findall(pattern, text))
        if re.search(r"\bcd\s+/\s*(?:$|[&|;])", text) or re.search(
            r"\bcd\s+[A-Za-z]:[\\/]?\s*(?:$|[&|;])", text
        ):
            found.append("корень диска")
        outside = []
        # Читающие команды («dir D:\Games») вне рабочей папки ничего не меняют —
        # их не спрашиваем (владелец: «чтение свободно везде»).
        read_only = bool(self._guard().looks_read_only(command))
        for candidate in found:
            if self._forbidden(candidate):
                # Устройства, биометрия и файлы Кары — запрет, который не
                # открывается разрешением, даже для чтения.
                raise ToolRefused(
                    "Путь «%s» — системное место: с ним не работаю ни в каком режиме." % candidate
                )
            if candidate == "корень диска":
                if not read_only:
                    outside.append(candidate)
                continue
            if self._guard().is_write_forbidden_path(candidate) and not read_only:
                # Системное место и запись: жёсткий отказ, а не подтверждение.
                raise ToolRefused(
                    "Путь «%s» — системное место: писать туда нельзя ни с каким "
                    "разрешением. Выбери папку для своих файлов." % candidate
                )
            try:
                resolved = self._guard().check_path(
                    candidate,
                    self.ctx.mode,
                    self.ctx.workdir,
                    allow_outside=self.ctx.allow_outside,
                )
            except Exception:  # noqa: BLE001 — жалоба guard: запрещено навсегда
                if not read_only:
                    outside.append(candidate)
                continue
            # Путь разобрался, но он вне рабочей папки: для читающих команд это
            # норма (чтение свободно), для остальных — повод спросить человека.
            if not read_only and not self._guard().is_inside(resolved, self.ctx.workdir):
                outside.append(candidate)
        return outside

    def _destructive(self, spec: ToolSpec, args: dict) -> bool:
        guard = self._guard()
        outside = self.ctx.extra.get("outside_paths") or []
        command = args.get("command")
        if outside:
            # Вне рабочей папки спрашиваем только за ЗАПИСЬ: чтение свободно
            # (владелец: «читать где угодно»). Для команд решает вид команды:
            # «dir D:\Games» — чтение, «copy … D:\…» — запись.
            if self._is_write_spec(spec):
                return True
            if isinstance(command, str) and not guard.looks_read_only(command):
                return True
        # getattr: часть проверок подставляет лёгкую заглушку вместо ToolSpec.
        setting = getattr(spec, "confirm_setting", "")
        if setting and not bool(self.ctx.extra.get(setting, True)):
            # Владелец разрешил это действие заранее (галочка в настройках).
            return False
        if spec.destructive:
            return True
        if isinstance(command, str):
            return bool(guard.needs_confirm(command))
        if spec.name == "write_file":
            # Перезапись существующего файла — разрушительное действие. Путь
            # считаем от РАБОЧЕЙ ПАПКИ: относительный путь, проверенный от
            # каталога процесса, указывал бы не туда, и перезапись прошла бы без
            # подтверждения (нашла живая проверка 05.11.2026).
            raw = args.get("path")
            if not raw:
                return False
            try:
                path = Path(str(raw))
                if not path.is_absolute():
                    path = Path(str(self.ctx.workdir)) / path
                return path.exists()
            except OSError:
                return True
        return bool(spec.requires_confirm)

    def _confirm(self, spec: ToolSpec, args: dict) -> str:
        if not self._destructive(spec, args):
            return ""
        text = _confirm_text(spec, args, self.ctx.extra.get("outside_paths") or [])
        # Запись файла по просьбе самого пользователя подтверждения не требует
        # (владелец: «не спрашивать, если я сам попросил») — тем же правилом
        # живут документы и браузер. Выход за рабочую папку и разрушительные
        # команды спрашиваем всегда.
        if spec.name == "write_file" and not self.ctx.extra.get("outside_paths"):
            kind = "file_write"
        else:
            kind = "destructive"
        if not self.ctx.confirm(text, kind):
            # Отказ тоже видно в журнале: иначе запись выглядит как «ничего не было».
            self.ctx.confirmed_by = "отказ"
            raise ToolRefused("Пользователь не подтвердил действие — ничего не сделала.")
        # Кто подтвердил — в журнал: без этого записи не отличать друг от друга.
        self.ctx.confirmed_by = self._confirmed_by(kind)
        return self.ctx.confirmed_by

    def _confirmed_by(self, kind: str) -> str:
        """Фактический источник подтверждения — его и пишем в журнал.

        ``confirm`` возвращает только «да/нет», поэтому источник выводим из правил
        ядра: для ``file_write`` при ``user_asked`` кнопок не было — согласием была
        сама просьба человека (``Kara.CONSENT_KINDS``, см. ``_CONSENT_KINDS``).
        Без этого в журнале стояло «подтвердил: пользователь» даже там, где никто
        ничего не подтверждал.
        """
        if kind in _CONSENT_KINDS and getattr(self.ctx, "user_asked", False):
            return "по просьбе самого человека без диалога"
        return "подтвердил человек в окне"

    # --- исполнение ----------------------------------------------------------

    def _execute(self, spec: ToolSpec, args: dict) -> str:
        timeout = max(1.0, min(float(spec.timeout), limits.COMMAND_TIMEOUT_MAX))
        box: dict = {}
        started = self._clock()
        # Пока инструмент работает, диспетчер САМ отслеживает его процесс и сам
        # отвечает на вопрос «нас остановили» — иначе аварийный стоп не убивал бы
        # уже запущенную команду (проверено тестом).
        ctx = self.ctx
        # Флаг «прервать» — на ЭТОТ вызов. Иначе один таймаут блокировал бы
        # остаток хода: следующая команда отвечала бы «Остановлено пользователем»
        # (находка аудита 27.11.2026). Истёкший обработчик свой сигнал уже
        # получил, а его процесс убит — новый вызов должен начинать с чистого
        # флага.
        ctx.extra.pop("cancel", None)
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
            # Инструмент не уложился: просим его прерваться (обработчик видит
            # флаг и/или свой убитый процесс) и отвечаем ЧЕСТНО: остановить
            # насовсем мы его не можем — он ещё жив, поэтому «не успела», а не
            # «остановила». Флаг снимется сам при следующем вызове (и в
            # start_turn), чтобы ход продолжал работать.
            ctx.extra["cancel"] = True
            proc = self._proc
            if proc is not None:
                _kill_tree(proc)
            raise ToolRefused(
                "«%s» не успела за %.0f с: прервала её, но часть работы могла "
                "доделаться в фоне — проверь результат." % (spec.name, timeout)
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


def _confirm_text(spec: ToolSpec, args: dict, outside: list = None) -> str:
    outside = outside or []
    note = ""
    if outside:
        note = "\n\nВнимание: действие выходит за рабочую папку — %s" % ", ".join(outside[:5])
    if spec.name == "run_command":
        return (
            "Выполнить команду?\n\n%s%s\n\nЭто может изменить данные."
            % (str(args.get("command") or "")[:300], note)
        )
    if spec.name == "write_file":
        return "Записать файл «%s»?%s" % (Path(str(args.get("path") or "")).name, note)
    if spec.name == "run_script":
        # Человек должен видеть, ЧТО именно выполняется: это чужая программа под
        # правами Кары, и «да» без текста было бы доверием наугад.
        code = str(args.get("script") or "")
        lines = [line for line in code.splitlines() if line.strip()]
        head = "\n".join(lines[:12])
        if len(lines) > 12:
            head += "\n… ещё %d строк" % (len(lines) - 12)
        return (
            "Выполнить сценарий? Он работает отдельной программой под правами Кары "
            "и сам вызывает инструменты.\n\n%s%s" % (head[:800], note)
        )
    return "Разрешить действие «%s»?%s" % (spec.name, note)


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
