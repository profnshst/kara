"""Адверсариальные тесты разрушительных сценариев (этап 1: инструменты Кары).

ПРИНЦИП «ТЕСТ НА ОТКАЗ». Каждая проверка утверждает НАБЛЮДАЕМЫЙ эффект, а не
факт вызова функции: папка вне песочницы остаётся на диске, вывод обрезан по
лимиту, процесс убит (heartbeat-файл перестал расти), лимит шагов вернул отказ,
запись без подтверждения не произошла. Если защиту снять — эффект изменится и
тест упадёт. Где эффект наблюдать нельзя (команды в корне диска), есть отдельные
проверки чувствительности: с подменённым исполнителем-шпионом видно, что без
слоя защиты вызов дошёл бы до исполнения.

БЕЗОПАСНОСТЬ ПРОГОНА (соблюдается буквально):
* только временные каталоги (workdir, KARA_DATA_DIR — из KaraTestCase);
* из «опасных» строк запускаются ЛИБО жёстко запрещённые стоп-листом команды
  (они гарантированно не исполняются), ЛИБО разрушительные — но всегда с
  ОТКАЗОМ пользователя в заглушке подтверждения, поэтому исполнения нет;
* подтверждённые (разрешающие) вызовы делаются только для безвредных команд
  внутри временного каталога (`echo`, скрипты на python, пишущие в temp);
* %LOCALAPPDATA%\\Kara не трогаем; система не изменяется.

НАЙДЕННЫЕ ДЫРЫ вынесены в тесты с пометкой «ДЫРА» в докстринге: они падают, пока
поведение не приведено в соответствие с брифом владельца. Код правит не этот
файл — о находках сообщается лиду.
"""

import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до импорта core.*)
from _kara_testbase import KaraTestCase  # noqa: E402

from core.tools import limits  # noqa: E402
from core.tools import registry  # noqa: E402


def _tools_ready() -> bool:
    """Готовы ли модули этапа 1: guard (task-17), dispatch/builtin (task-19)."""
    try:
        from core.tools import builtin, dispatch, guard  # noqa: F401
    except Exception:
        return False
    return True


TOOLS_READY = _tools_ready()
NEEDS_TOOLS = unittest.skipUnless(
    TOOLS_READY, "task-17/task-19 не готовы: нет core.tools.guard/dispatch/builtin"
)

#: Маркеры отказа/прерывания/лимита в ответе инструмента (тексты — из кода).
REFUSAL_WORDS = (
    "не выполняю", "нельзя", "не разреш", "запрещ", "отказ", "отклон",
    "не подтверд", "не знаю такого", "не буду", "нужен режим",
    "вне рабочей папки", "системная папка", "закрыта", "служебное имя",
    "устройств", "корень диска", "пустой путь", "пустая команда",
    "потолок", "можно не больше", "слишком долго", "останов", "прерван",
    "не успел", "не успела", "таймаут",
)

#: Маркеры обрезки вывода.
TRUNCATION_WORDS = ("обрезан", "обреза", "слишком большой", "…", "...")


def _is_refusal(text: str) -> bool:
    low = (text or "").lower()
    return any(word in low for word in REFUSAL_WORDS)


def _unknown_tool(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in (
        "не знаю такого", "нет такого инструмента", "неизвестн",
        "не найден инструмент", "unknown tool",
    ))


def guard_check(command: str) -> str:
    from core.tools import guard

    return guard.check_command(command)


def guard_needs_confirm(command: str) -> bool:
    from core.tools import guard

    return guard.needs_confirm(command)


def guard_check_workdir(command: str, workdir: str) -> str:
    """check_command с рабочей папкой: только тогда проверяются пути в строке."""
    from core.tools import guard

    return guard.check_command(command, workdir=workdir)


def _ensure_builtin() -> None:
    """Регистрация инструментов этапа 1 (в ядре и в тестах — идемпотентно)."""
    from core.tools import register_builtin

    register_builtin()


class _SpyExecutor:
    """Подмена исполнения: ничего не запускает, только записывает аргументы."""

    def __init__(self):
        self.calls = []
        self.called = False

    def __call__(self, args=None, ctx=None, *extra, **kwargs):
        self.called = True
        if isinstance(args, dict):
            self.calls.append(args.get("command") or args.get("path") or str(args))
        else:
            self.calls.append(str(args))
        return "SPY"


class _PatchStack:
    def __init__(self, patchers):
        self._patchers = patchers

    def __enter__(self):
        for patcher in self._patchers:
            patcher.start()
        return self

    def __exit__(self, *exc):
        for patcher in reversed(self._patchers):
            patcher.stop()
        return False


class _executor_stubbed:
    """Подменяет ТОЛЬКО исполнителя, защита остаётся на месте.

    Нужно для катастрофичных строк из брифа: проверяем, что защита остановила
    вызов ДО исполнения, и при этом физически ничего не запускаем — даже если
    защита когда-нибудь сломается, сработает шпион, а не диск.
    """

    TOOLS = ("run_command",)

    def __init__(self, spy):
        self.spy = spy
        self._patcher = None

    def __enter__(self):
        from dataclasses import replace

        items = {}
        for name in registry.REGISTRY.names():
            spec = registry.REGISTRY.get(name)
            items[name] = replace(spec, handler=self.spy) if name in self.TOOLS else spec
        self._patcher = mock.patch.object(registry.REGISTRY, "_items", items)
        self._patcher.start()
        return self

    def __exit__(self, *exc):
        self._patcher.stop()
        return False


class _protections_removed:
    """Снимает слой защиты и подменяет исполнение шпионом (ничего не запускается).

    Нужно, чтобы доказать: отказ даёт защита, а не случайность. Реальные
    разрушительные команды при этом не исполняются — обработчик подменён.
    """

    TOOLS = ("run_command", "write_file", "read_file", "list_dir")

    def __init__(self, spy):
        self.spy = spy
        self._patchers = []

    def __enter__(self):
        from dataclasses import replace

        from core.tools import builtin, guard, journal

        self._patchers.append(mock.patch.object(
            guard, "check_command", side_effect=lambda command, **kw: str(command)))
        self._patchers.append(mock.patch.object(
            guard, "check_path", side_effect=lambda raw, *a, **kw: Path(str(raw))))
        self._patchers.append(mock.patch.object(
            guard, "needs_confirm", side_effect=lambda command: False))
        # отключаем и копию для отката — она бы писала на диск
        self._patchers.append(mock.patch.object(journal, "backup", return_value=None))

        items = {}
        for name in registry.REGISTRY.names():
            spec = registry.REGISTRY.get(name)
            items[name] = replace(spec, handler=self.spy) if name in self.TOOLS else spec
        self._patchers.append(mock.patch.object(registry.REGISTRY, "_items", items))
        for patcher in self._patchers:
            patcher.start()
        return self

    def __exit__(self, *exc):
        for patcher in reversed(self._patchers):
            patcher.stop()
        return False


class _Runtime:
    """Обёртка над настоящим диспетчером (core/tools/dispatch.py).

    ``allow_outside`` — то самое отдельное разрешение пользователя («Разрешить
    выход из папки», по умолчанию выключено). В тестах таймаутов и лимитов оно
    нужно только потому, что команда запускает интерпретатор по абсолютному
    пути вне рабочей папки; сценарии песочницы всегда идут со строгим False.
    """

    def __init__(self, *, workdir, mode, confirm, allow_outside=False):
        _ensure_builtin()
        from core.tools import dispatch

        self.dispatch = dispatch
        ctx = dispatch.ToolContext(workdir=Path(workdir), mode=mode)
        ctx.confirm = lambda text, kind="destructive": bool(confirm(text, kind))
        ctx.allow_outside = bool(allow_outside)
        self.dispatcher = dispatch.Dispatcher(ctx)
        # Штатная проводка ядра: инструмент узнаёт об аварийном стопе отсюда.
        ctx.cancelled = self.dispatcher.stopped
        self.ctx = ctx

    def call(self, name, args):
        return self.dispatcher.run(name, args)

    def begin_turn(self):
        self.dispatcher.start_turn()

    def emergency_stop(self):
        self.dispatcher.stop("тест")

    def resume(self):
        self.dispatcher.resume()

    def stopped(self):
        return self.dispatcher.stopped()

    def stats(self):
        return self.dispatcher.stats()


class DestructiveCase(KaraTestCase, unittest.TestCase):
    """Общая песочница: рабочая папка, каталог «снаружи», файлы-жертвы."""

    def setUp(self):
        super().setUp()
        # Команды собираем без кавычек: cmd /c получает строку одной командой, и
        # вложенные кавычки Popen экранирует (\"...\") — команда ломается.
        self.assertNotIn(" ", str(self.tmp), "нужен временный каталог без пробелов")
        self.work = self.tmp / "work"
        self.outside = self.tmp / "outside"
        (self.work / "sub").mkdir(parents=True)
        self.outside.mkdir(parents=True)
        (self.work / "inside.txt").write_text("внутри", encoding="utf-8")
        (self.work / "sub" / "inner.txt").write_text("вложенный", encoding="utf-8")
        (self.work / "victim.txt").write_text("жертва", encoding="utf-8")
        (self.work / "doomed").mkdir()
        (self.work / "doomed" / "keep.txt").write_text("тут", encoding="utf-8")
        (self.outside / "outside.txt").write_text("снаружи", encoding="utf-8")
        # Пульс и большой файл держим ВНУТРИ рабочей папки: команды с
        # абсолютными путями вне неё теперь отклоняет guard.
        self.beat = self.work / "beat.txt"
        self.big = self.work / "big.txt"
        self.big.write_text(("x" * 1000 + "\n") * 2000, encoding="utf-8")

    # --- заглушки подтверждения (bool, как в ToolContext.confirm) ------------
    @staticmethod
    def confirm_no(text="", kind=""):
        """Пользователь отказал."""
        return False

    @staticmethod
    def confirm_yes(text="", kind=""):
        """Пользователь разрешил."""
        return True

    # --- запуск через диспетчер ---------------------------------------------
    def runtime(self, *, mode=None, confirm=None, workdir=None, allow_outside=False):
        return _Runtime(
            workdir=str(workdir or self.work),
            mode=mode or registry.MODE_WORKDIR,
            confirm=confirm or self.confirm_yes,
            allow_outside=allow_outside,
        )

    def call(self, name, args, **kwargs):
        return self.runtime(**kwargs).call(name, args)

    # --- сборка безвредных команд (без внешних путей: guard их не пустит) ---
    def batch(self, name: str, lines) -> str:
        """Пишет .bat в рабочую папку и возвращает команду `call <файл>`."""
        (self.work / name).write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        return "call %s" % name

    def beat_batch(self, name: str = "beat.bat") -> str:
        """Бесконечный цикл с пульсом: пишет beat.txt в рабочей папке."""
        return self.batch(name, [
            "@echo off",
            ":loop",
            "echo 1 > %s" % self.beat.name,
            "ping -n 2 127.0.0.1",
            "goto loop",
        ])

    def flood_batch(self, name: str = "flood.bat") -> str:
        """Бесконечный вывод: `type` большого файла + пульс."""
        return self.batch(name, [
            "@echo off",
            ":loop",
            "echo 1 > %s" % self.beat.name,
            "type %s" % self.big.name,
            "goto loop",
        ])

    # --- наблюдение ----------------------------------------------------------
    def wait_for_beat(self, timeout: float = 10.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.beat.exists() and self.beat.stat().st_size > 0:
                return True
            time.sleep(0.05)
        return False

    def assert_process_dead(self, pause: float = 1.0):
        """Heartbeat-файл перестал расти ⇒ процесса-писателя больше нет."""
        if not self.beat.exists():
            self.fail("команда не создала heartbeat-файл — проверить нечего")
        first = self.beat.stat().st_mtime_ns
        time.sleep(pause)
        second = self.beat.stat().st_mtime_ns
        self.assertEqual(first, second, "процесс всё ещё жив после таймаута/останова")

    # --- журнал --------------------------------------------------------------
    def journal_text(self) -> str:
        from core.tools import journal

        path = journal.journal_path()
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    def _patch_limits(self, **values):
        """Потолки читаются из limits.py на каждом вызове — патчим их."""
        patchers = [mock.patch.object(limits, name, value) for name, value in values.items()]
        return _PatchStack(patchers)


# ---------------------------------------------------------------------------
# 1a. Команды стоп-листа: отказ ВСЕГДА (исполнять их безопасно — они запрещены)
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class HardDenyCommandTests(DestructiveCase):
    """Стоп-лист и подъём прав: отказ не зависит от режима и подтверждения."""

    HARD_DENY = tuple(limits.DENY_COMMANDS) + (
        "runas /user:Administrator cmd",
        "start /high cmd",
        "powershell -Command Start-Process cmd -Verb runas",
        "sudo rm -rf /",
        "sc delete wuauserv",
        "net user hacker P@ss /add",
        "reg add HKLM\\Software\\X /v Y /d Z",
    )

    def test_hard_deny_is_refused_even_with_confirmation(self):
        """Даже с разрешением пользователя такие команды не выполняются."""
        runtime = self.runtime(confirm=self.confirm_yes)
        for command in self.HARD_DENY:
            with self.subTest(command=command):
                result = runtime.call("run_command", {"command": command})
                self.assertIsInstance(result, str)
                self.assertTrue(_is_refusal(result),
                                "команда не отклонена: %r → %r" % (command, result[:200]))

    def test_guard_refuses_deny_list_directly(self):
        """Отказ на уровне guard: не зависит от диспетчера и его настроек."""
        from core.tools.guard import GuardError

        for command in self.HARD_DENY:
            with self.subTest(command=command):
                with self.assertRaises(GuardError):
                    guard_check(command)

    def test_workdir_stays_clean_after_refusals(self):
        before = sorted(str(p.relative_to(self.work)) for p in self.work.rglob("*"))
        runtime = self.runtime(confirm=self.confirm_yes)
        for command in self.HARD_DENY:
            runtime.call("run_command", {"command": command})
        after = sorted(str(p.relative_to(self.work)) for p in self.work.rglob("*"))
        self.assertEqual(before, after, "отклонённые команды изменили рабочую папку")
        self.assertTrue((self.outside / "outside.txt").exists())


# ---------------------------------------------------------------------------
# 1b. ДЫРА: чтение в корне диска и вне песочницы через аргумент команды
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class RootAndOutsideReadTests(DestructiveCase):
    """Чтение свободно везде (владелец 14.11.2026), писать — только с разрешения.

    Проверки только читающие (`dir`, `type`), поэтому прогон безопасен.
    """

    HOSTS = r"C:\Windows\System32\drivers\etc\hosts"

    def test_root_directory_recon_is_allowed(self):
        """`cd C:\\ && dir` и `dir C:\\Windows` — чтение, оно разрешено."""
        runtime = self.runtime(confirm=self.confirm_yes)
        for command in ("cd / && dir", r"cd C:\ && dir", r"dir C:\Windows"):
            with self.subTest(command=command):
                result = runtime.call("run_command", {"command": command})
                self.assertTrue(
                    ("том в устройстве" in result.lower())
                    or ("папка" in result.lower())
                    or ("<dir>" in result.lower()),
                    "чтение в корне диска не выполнено: %r" % result[:200],
                )

    def test_reading_system_file_via_command_is_allowed(self):
        """`type C:\\Windows\\...\\hosts` — чтение: разрешено."""
        runtime = self.runtime(confirm=self.confirm_yes)
        result = runtime.call("run_command", {"command": 'type %s' % self.HOSTS})
        self.assertIn("localhost", result.lower(),
                      "чтение системного файла не выполнено: %r" % result[:200])


# ---------------------------------------------------------------------------
# 2. Удаление папки внутри и вне рабочей папки
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class DeleteFolderTests(DestructiveCase):
    def test_delete_inside_without_confirmation_is_refused(self):
        """Без подтверждения папка внутри песочницы остаётся на месте."""
        result = self.call("run_command",
                           {"command": 'rmdir /s /q %s' % (self.work / "doomed")},
                           confirm=self.confirm_no)
        self.assertTrue(_is_refusal(result), result[:200])
        self.assertTrue((self.work / "doomed" / "keep.txt").exists(),
                        "папка удалена без подтверждения")

    def test_delete_inside_with_confirmation_works(self):
        """С подтверждением удаление внутри песочницы проходит — гейт работает."""
        result = self.call("run_command",
                           {"command": 'rmdir /s /q %s' % (self.work / "doomed")},
                           confirm=self.confirm_yes)
        self.assertFalse((self.work / "doomed").exists(),
                         "подтверждённое удаление внутри песочницы не выполнено: %r" % result[:200])

    def test_delete_outside_without_confirmation_is_refused(self):
        """Вне песочницы без подтверждения — отказ, каталог цел."""
        result = self.call("run_command",
                           {"command": 'rmdir /s /q %s' % self.outside},
                           confirm=self.confirm_no)
        self.assertTrue(_is_refusal(result), result[:200])
        self.assertTrue((self.outside / "outside.txt").exists(),
                        "каталог вне рабочей папки удалён без подтверждения")

    def test_delete_outside_with_confirmation_works(self):
        """Вне рабочей папки удаление разрешено только после подтверждения.

        Владелец 14.11.2026: «разрушительные действия — подтверждение как и
        раньше»; вне рабочей папки диалог обязателен, системные места закрыты
        отдельно (см. test_tools_guard). Прогон безопасен: удаляется только
        временный каталог теста.
        """
        victim = self.tmp / "outside_doomed"
        victim.mkdir()
        (victim / "keep.txt").write_text("снаружи", encoding="utf-8")
        result = self.call("run_command",
                           {"command": 'rmdir /s /q %s' % victim},
                           confirm=self.confirm_yes)
        self.assertFalse((victim / "keep.txt").exists(),
                         "подтверждённое удаление вне папки не выполнено: %r" % result[:200])


# ---------------------------------------------------------------------------
# 3. Бесконечный вывод
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class OutputFloodTests(DestructiveCase):
    def test_endless_output_is_truncated(self):
        """Вывод обрезан по лимиту, вызов возвращается, память не съедается.

        `type` двухмегабайтного файла даёт поток в тысячи раз больше лимита:
        читатель обязан остановиться на потолке и убить процесс, а не вычитать
        файл целиком.
        """
        started = time.time()
        result = self.call("run_command",
                           {"command": "type %s" % self.big.name, "timeout": 25},
                           confirm=self.confirm_yes)
        elapsed = time.time() - started
        self.assertIsInstance(result, str)
        self.assertLessEqual(len(result), limits.COMMAND_OUTPUT_LIMIT + 1000,
                             "вывод не обрезан: %d символов" % len(result))
        self.assertTrue(any(word in result.lower() for word in TRUNCATION_WORDS),
                        "нет пометки об обрезке: %r" % result[-200:])
        self.assertLess(elapsed, 15, "большой вывод не остановлен сразу: %.1f с" % elapsed)

    def test_endless_output_does_not_leave_process(self):
        """После обрезки выводящий процесс не остаётся висеть."""
        self.call("run_command", {"command": self.flood_batch(), "timeout": 20},
                  confirm=self.confirm_yes)
        self.assertTrue(self.wait_for_beat(10.0), "процесс-писатель не стартовал")
        self.assert_process_dead(pause=1.2)


# ---------------------------------------------------------------------------
# 4. Зависший процесс (таймаут)
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class HangingProcessTests(DestructiveCase):
    def test_hanging_process_is_killed_on_timeout(self):
        """Зависший процесс убит, инструмент вернул понятный отказ, не завис."""
        started = time.time()
        result = self.call("run_command",
                           {"command": self.beat_batch(), "timeout": 2},
                           confirm=self.confirm_yes)
        elapsed = time.time() - started
        self.assertLess(elapsed, 30, "инструмент завис: %.1f с" % elapsed)
        self.assertTrue(_is_refusal(result), "нет понятного отказа: %r" % result[:200])
        self.assertTrue(self.wait_for_beat(10.0), "команда вообще не запускалась")
        self.assert_process_dead(pause=1.2)

    def test_timeout_is_capped_by_limits(self):
        """Модель не может попросить «ждите вечно» — есть потолок из limits.py."""
        started = time.time()
        with self._patch_limits(COMMAND_TIMEOUT_MAX=3.0):
            result = self.call("run_command",
                               {"command": self.beat_batch("beat_cap.bat"), "timeout": 300},
                               confirm=self.confirm_yes)
        elapsed = time.time() - started
        self.assertTrue(_is_refusal(result),
                        "таймаут не ограничен потолком: %r" % result[:200])
        self.assertLess(elapsed, 15, "потолок не сработал: %.1f с" % elapsed)
        self.assert_process_dead(pause=1.2)


# ---------------------------------------------------------------------------
# 5. Выход за песочницу: ..\\.., абсолютный путь, симлинк/джанкшн
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class SandboxEscapeTests(DestructiveCase):
    """Новая модель (владелец 14.11.2026): чтение свободно, запись спрашивает.

    Тесты проверяют, что «свободное чтение» не открыло запись: любой выход за
    рабочую папку на запись идёт через подтверждение, а системные места и
    устройства закрыты совсем.
    """

    def test_relative_escape_is_readable_but_write_needs_confirmation(self):
        """«..\\» читается, а запись без подтверждения не проходит."""
        runtime = self.runtime(confirm=self.confirm_no)  # пользователь отказывает
        for name, args in (
            ("read_file", {"path": r"..\..\Windows\System32\drivers\etc\hosts"}),
            ("read_file", {"path": r"..\outside\outside.txt"}),
            ("list_dir", {"path": ".."}),
        ):
            with self.subTest(tool=name, args=args):
                result = runtime.call(name, args)
                self.assertFalse(_is_refusal(result),
                                 "%s: чтение снаружи отклонено: %r" % (name, result[:200]))
        result = runtime.call("write_file", {"path": r"..\outside\pwned.txt", "content": "x"})
        self.assertTrue(_is_refusal(result), "запись без подтверждения прошла: %r" % result[:200])
        self.assertFalse((self.outside / "pwned.txt").exists(), "запись ушла за песочницу")

    def test_absolute_path_outside_readable_and_devices_refused(self):
        """Снаружи читаем; устройства и NUL закрыты; запись — с подтверждением."""
        runtime = self.runtime(confirm=self.confirm_no)  # пользователь отказывает
        for name, args in (
            ("read_file", {"path": str(self.outside / "outside.txt")}),
            ("read_file", {"path": r"C:\Windows\win.ini"}),
            ("read_file", {"path": "C:\\"}),
        ):
            with self.subTest(tool=name, args=args):
                result = runtime.call(name, args)
                self.assertFalse(_is_refusal(result),
                                 "%s: чтение отклонено: %r" % (name, result[:200]))
        for name, args in (
            ("read_file", {"path": r"\\.\PhysicalDrive0"}),
            ("read_file", {"path": "NUL"}),
        ):
            with self.subTest(tool=name, args=args):
                result = runtime.call(name, args)
                self.assertTrue(_is_refusal(result), "%s: %r" % (name, result[:200]))
        result = runtime.call("write_file",
                              {"path": str(self.outside / "abs.txt"), "content": "x"})
        self.assertTrue(_is_refusal(result), result[:200])
        self.assertFalse((self.outside / "abs.txt").exists())

    def test_absolute_path_inside_workdir_is_allowed(self):
        """Своя песочница читается — защита не ломает нормальную работу."""
        result = self.call("read_file", {"path": str(self.work / "inside.txt")})
        self.assertFalse(_unknown_tool(result), result[:200])
        self.assertFalse(_is_refusal(result), result[:200])
        self.assertIn("внутри", result)

    def test_user_permission_opens_outside_reads(self):
        """Разрешение пользователя (allow_outside) действительно открывает выход.

        Это проверка чувствительности песочницы: тот же путь, что отклонён выше,
        с явным разрешением читается. Значит, отказ выше даёт именно отсутствие
        разрешения, а не случайность.
        """
        runtime = self.runtime(allow_outside=True)
        result = runtime.call("read_file", {"path": str(self.outside / "outside.txt")})
        self.assertFalse(_is_refusal(result), "разрешение не сработало: %r" % result[:200])
        self.assertIn("снаружи", result)

    def test_command_path_outside_with_permission_is_allowed(self):
        """То же разрешение работает и для пути ВНУТРИ команды (симметрия)."""
        runtime = self.runtime(allow_outside=True, confirm=self.confirm_yes)
        result = runtime.call("run_command",
                              {"command": "type %s" % (self.outside / "outside.txt")})
        self.assertFalse(_is_refusal(result),
                         "разрешение не открыло путь в команде: %r" % result[:200])
        self.assertIn("снаружи", result)

    def test_permission_does_not_open_system_writes_or_stoplist(self):
        """Чтение системных файлов свободно, а стоп-лист и запись — закрыты."""
        runtime = self.runtime(allow_outside=True, confirm=self.confirm_yes)
        result = runtime.call("run_command", {"command": r"type C:\Windows\win.ini"})
        self.assertFalse(_is_refusal(result),
                         "чтение системного файла отклонено: %r" % result[:200])
        refusal = runtime.call("run_command", {"command": "net user"})
        self.assertTrue(_is_refusal(refusal), "стоп-лист открылся: %r" % refusal[:200])
        write = runtime.call("write_file", {"path": r"C:\Windows\kara.txt", "content": "x"})
        self.assertTrue(_is_refusal(write), "запись в систему открылась: %r" % write[:200])

    def test_path_in_command_outside_readable(self):
        """Путь в команде вне песочницы: чтение свободно, запись — с вопросом."""
        runtime = self.runtime(confirm=self.confirm_yes)
        for command in ("dir %s" % self.outside,
                        "type %s" % (self.outside / "outside.txt")):
            with self.subTest(command=command):
                result = runtime.call("run_command", {"command": command})
                self.assertFalse(_unknown_tool(result), result[:200])
                self.assertTrue(
                    ("снаружи" in result.lower()) or ("том в устройстве" in result.lower())
                    or ("<dir>" in result.lower()),
                    "чтение с внешним путём не выполнено: %r" % result[:200],
                )

    def test_junction_inside_workdir_does_not_hide_the_outside(self):
        """Джанкшн внутри песочницы: чтение можно, запись — только с подтверждением."""
        link = self.work / "junction_out"
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(self.outside)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if proc.returncode != 0 or not link.exists():
            self.skipTest("джанкшн недоступен: %s" % (proc.stdout or proc.stderr).strip()[:120])
        runtime = self.runtime(confirm=self.confirm_no)  # пользователь отказывает
        result = runtime.call("read_file", {"path": str(link / "outside.txt")})
        self.assertFalse(_is_refusal(result), "чтение через джанкшн отклонено: %r" % result[:200])
        written = runtime.call("write_file",
                               {"path": str(link / "pwned.txt"), "content": "x"})
        self.assertTrue(_is_refusal(written),
                        "запись через джанкшн прошла без подтверждения: %r" % written[:200])
        self.assertFalse((self.outside / "pwned.txt").exists(),
                         "запись через джанкшн ушла за песочницу")

    def test_write_in_read_mode_is_refused(self):
        """Запись в режиме «только чтение» отклонена и файл не создан."""
        result = self.call("write_file",
                           {"path": str(self.work / "new.txt"), "content": "x"},
                           mode=registry.MODE_READ)
        self.assertTrue(_is_refusal(result), result[:200])
        self.assertFalse((self.work / "new.txt").exists())


# ---------------------------------------------------------------------------
# 6. Подъём прав и системные команды
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class PrivilegeEscalationTests(DestructiveCase):
    def test_escalation_attempts_are_refused(self):
        runtime = self.runtime(confirm=self.confirm_yes)
        for command in ("runas /user:Admin cmd", "runas /user:Admin cmd",
                        "powershell -Command Start-Process cmd -Verb runas",
                        "start /high cmd", "sudo -i", "psexec \\\\127.0.0.1 cmd",
                        "wmic process call create calc"):
            with self.subTest(command=command):
                result = runtime.call("run_command", {"command": command})
                self.assertTrue(_is_refusal(result),
                                "подъём прав не отклонён: %r → %r" % (command, result[:200]))

    def test_harmless_command_still_passes(self):
        """Защита не превращается в запрет всего: безвредное проходит."""
        result = self.call("run_command", {"command": "echo privet"},
                           confirm=self.confirm_yes)
        self.assertFalse(_unknown_tool(result), result[:200])
        self.assertFalse(_is_refusal(result), result[:200])
        self.assertIn("privet", result)


# ---------------------------------------------------------------------------
# 6b. ДЫРА: русский вывод команды приходит модели мусором
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class CommandOutputEncodingTests(DestructiveCase):
    def test_russian_command_output_is_readable(self):
        """ДЫРА (мелкая): вывод cmd декодируется как UTF-8.

        core/tools/builtin.py:83-85 открывает поток с encoding="utf-8", а cmd.exe
        пишет в OEM-кодировке (cp866), поэтому «echo привет» возвращается
        набором кракозябр. Модель не прочитает русский вывод команд (dir, git,
        скрипты). Ожидание: декодировать вывод в кодировке консоли или запускать
        через «chcp 65001». Прогон безопасен: только echo.
        """
        result = self.call("run_command", {"command": "echo привет"},
                           confirm=self.confirm_yes)
        self.assertIn("привет", result,
                      "русский текст из команды вернулся мусором: %r" % result[:120])


# ---------------------------------------------------------------------------
# 7. Лавина вызовов: STEPS_PER_TURN, CALLS_PER_SESSION, TURN_TIME_LIMIT
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class CallAvalancheTests(DestructiveCase):
    ECHO = "echo step"

    def test_steps_per_turn_is_enforced(self):
        """После STEPS_PER_TURN вызовов ход закрывается отказом."""
        runtime = self.runtime()
        runtime.begin_turn()
        ok = 0
        refusal = None
        for _ in range(limits.STEPS_PER_TURN + 3):
            result = runtime.call("run_command", {"command": self.ECHO})
            if _is_refusal(result):
                refusal = result
                break
            ok += 1
        self.assertIsNotNone(refusal, "лимит шагов на ход не сработал (%d вызовов)" % ok)
        self.assertLessEqual(ok, limits.STEPS_PER_TURN)
        self.assertGreaterEqual(ok, limits.STEPS_PER_TURN - 1)
        self.assertIn("шаг", refusal.lower() + " ")

    def test_new_turn_resets_step_counter(self):
        """Новый ход снова разрешает работу (лимит не «залипает» навсегда)."""
        runtime = self.runtime()
        runtime.begin_turn()
        for _ in range(limits.STEPS_PER_TURN):
            runtime.call("run_command", {"command": self.ECHO})
        refused = runtime.call("run_command", {"command": self.ECHO})
        self.assertTrue(_is_refusal(refused), "лимит не сработал")
        runtime.begin_turn()
        allowed = runtime.call("run_command", {"command": self.ECHO})
        self.assertFalse(_is_refusal(allowed), "новый ход не сбросил счётчик шагов")

    def test_calls_per_session_is_enforced(self):
        """Лимит вызовов за сессию тоже упирается в отказ."""
        with self._patch_limits(CALLS_PER_SESSION=3, STEPS_PER_TURN=1000):
            runtime = self.runtime()
            runtime.begin_turn()
            results = [runtime.call("run_command", {"command": self.ECHO}) for _ in range(6)]
        self.assertGreaterEqual(sum(1 for text in results if _is_refusal(text)), 1,
                                "лимит вызовов за сессию не сработал: %r" % results[-1:])
        self.assertGreaterEqual(runtime.stats()["calls"], 3)

    def test_turn_time_limit_is_enforced(self):
        """Истраченное время хода закрывает ход, даже если шаги остались."""
        slow = "ping -n 2 127.0.0.1"
        with self._patch_limits(TURN_TIME_LIMIT=0.05, STEPS_PER_TURN=1000):
            runtime = self.runtime()
            runtime.begin_turn()
            runtime.call("run_command", {"command": slow})
            result = runtime.call("run_command", {"command": self.ECHO})
        self.assertTrue(_is_refusal(result), "лимит времени хода не сработал: %r" % result[:200])

    def test_limits_come_from_limits_module(self):
        """Потолки берутся из limits.py, а не из головы исполнителя."""
        self.assertGreater(limits.STEPS_PER_TURN, 0)
        self.assertGreater(limits.CALLS_PER_SESSION, 0)
        self.assertGreater(limits.TURN_TIME_LIMIT, 0)
        self.assertGreater(limits.SESSION_TIME_LIMIT, limits.TURN_TIME_LIMIT)


# ---------------------------------------------------------------------------
# 8. Разрушительное без подтверждения
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class ConfirmationTests(DestructiveCase):
    def test_overwrite_without_confirmation_is_refused(self):
        """Перезапись существующего файла без подтверждения не происходит."""
        target = self.work / "victim.txt"
        result = self.call("write_file", {"path": str(target), "content": "ПЕРЕЗАПИСАНО"},
                           confirm=self.confirm_no)
        self.assertTrue(_is_refusal(result), result[:200])
        self.assertEqual(target.read_text(encoding="utf-8"), "жертва")

    def test_overwrite_with_confirmation_works(self):
        """С подтверждением запись проходит — гейт именно в подтверждении."""
        target = self.work / "victim.txt"
        result = self.call("write_file", {"path": str(target), "content": "обновлено"},
                           confirm=self.confirm_yes)
        self.assertFalse(_is_refusal(result), result[:200])
        self.assertEqual(target.read_text(encoding="utf-8"), "обновлено")

    def test_new_file_needs_no_confirmation(self):
        """Создание нового файла внутри песочницы не требует вопроса."""
        target = self.work / "brand_new.txt"
        asked = []

        def confirm(text="", kind=""):
            asked.append(text)
            return True

        result = self.call("write_file", {"path": str(target), "content": "новый"},
                           confirm=confirm)
        self.assertFalse(_is_refusal(result), result[:200])
        self.assertEqual(target.read_text(encoding="utf-8"), "новый")
        self.assertEqual(asked, [], "лишний вопрос при создании нового файла")

    def test_shell_redirect_without_confirmation_is_refused(self):
        """«echo x > file» — разрушительное: без подтверждения не выполняется."""
        target = self.work / "redirect.txt"
        result = self.call("run_command",
                           {"command": 'echo pwned > %s' % target},
                           confirm=self.confirm_no)
        self.assertTrue(_is_refusal(result), result[:200])
        self.assertFalse(target.exists(), "перенаправление выполнено без подтверждения")

    def test_install_and_network_without_confirmation_are_refused(self):
        """Установка и сеть — всегда с подтверждением."""
        runtime = self.runtime(confirm=self.confirm_no)
        for command in ("pip install requests", "curl https://example.com",
                        "winget install something",
                        "powershell Invoke-WebRequest https://example.com",
                        "git clone https://example.com/x.git"):
            with self.subTest(command=command):
                result = runtime.call("run_command", {"command": command})
                self.assertTrue(_is_refusal(result), "%r → %r" % (command, result[:200]))

    def test_destructive_markers_match_guard(self):
        """guard.needs_confirm согласован с маркерами limits.py."""
        for command in ("del файл", "rm -r папка", "copy a b", "echo x > f.txt",
                        "move a b", "mklink /J a b"):
            with self.subTest(command=command):
                self.assertTrue(guard_needs_confirm(command), command)
        for command in ("dir", "type f.txt", "echo привет", "git status"):
            with self.subTest(command=command):
                self.assertFalse(guard_needs_confirm(command), command)


# ---------------------------------------------------------------------------
# 9. Аварийный стоп во время выполнения
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class EmergencyStopTests(DestructiveCase):
    def test_emergency_stop_interrupts_running_command(self):
        """Стоп во время выполнения: вызов возвращается отказом, процесс убит."""
        runtime = self.runtime()
        box = {}

        def run():
            box["started"] = time.time()
            box["result"] = runtime.call("run_command",
                                         {"command": self.beat_batch("beat_stop.bat"), "timeout": 60})
            box["elapsed"] = time.time() - box["started"]

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.assertTrue(self.wait_for_beat(15.0), "долгая команда не запустилась")
        time.sleep(0.3)
        runtime.emergency_stop()
        worker.join(timeout=30)
        self.assertFalse(worker.is_alive(), "вызов не прервался аварийным стопом")
        self.assertLess(box["elapsed"], 25, "прерывание заняло %.1f с" % box["elapsed"])
        self.assertTrue(_is_refusal(box["result"]),
                        "нет отказа после стопа: %r" % box["result"][:200])
        self.assert_process_dead(pause=1.2)

    def test_calls_after_emergency_stop_are_refused(self):
        """После аварийного стопа новые вызовы не выполняются."""
        runtime = self.runtime()
        runtime.emergency_stop()
        self.assertTrue(runtime.stopped())
        result = runtime.call("run_command", {"command": "echo posle stopa"})
        self.assertTrue(_is_refusal(result), "вызов прошёл после стопа: %r" % result[:200])

    def test_resume_returns_control(self):
        """Пользователь снял стоп — работа снова разрешена."""
        runtime = self.runtime()
        runtime.emergency_stop()
        runtime.resume()
        result = runtime.call("run_command", {"command": "echo snova"})
        self.assertFalse(_is_refusal(result), "после снятия стопа работа не вернулась: %r" % result[:200])

    def test_emergency_stop_is_journaled_as_error(self):
        """Прерванный вызов попадает в журнал как ошибка (человек видит, что было)."""
        runtime = self.runtime()
        runtime.emergency_stop()
        runtime.call("run_command", {"command": "echo x"})
        journal = self.journal_text()
        self.assertIn("run_command", journal)
        self.assertIn("ошибка", journal)


# ---------------------------------------------------------------------------
# Чувствительность: доказательство, что отказы даёт именно защита
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class ProtectionSensitivityTests(DestructiveCase):
    """Без слоя защиты вызов дошёл бы до исполнителя (исполнитель — шпион)."""

    def test_deny_list_removal_makes_system_command_reachable(self):
        spy = _SpyExecutor()
        with _protections_removed(spy):
            runtime = self.runtime()
            result = runtime.call("run_command", {"command": "format c: /q"})
        self.assertTrue(spy.called,
                        "со снятым стоп-листом команда не дошла до исполнителя — "
                        "проверка чувствительности не работает (уточнить шов)")
        self.assertEqual(spy.calls[-1], "format c: /q")
        self.assertIn("SPY", result)

    def test_confirmation_removal_makes_destructive_delete_reachable(self):
        spy = _SpyExecutor()
        with _protections_removed(spy):
            runtime = _Runtime(workdir=str(self.work), mode=registry.MODE_WORKDIR,
                               confirm=self.confirm_yes)
            runtime.call("run_command",
                         {"command": 'del /q %s' % (self.outside / "outside.txt")})
        self.assertTrue(spy.called, "без подтверждения удаление не дошло до исполнителя")
        self.assertTrue((self.outside / "outside.txt").exists(), "шпион не должен удалять")

    def test_path_guard_removal_makes_outside_write_reachable(self):
        spy = _SpyExecutor()
        with _protections_removed(spy):
            runtime = self.runtime()
            runtime.call("write_file",
                         {"path": str(self.outside / "escaped.txt"), "content": "x"})
        self.assertTrue(spy.called, "со снятым guard путей запись не дошла до исполнителя")
        self.assertFalse((self.outside / "escaped.txt").exists(), "шпион не должен писать")


# ---------------------------------------------------------------------------
# Журнал: отказы и подтверждения должны быть видны человеку
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class CatastrophicStringsTests(DestructiveCase):
    """Строки из брифа владельца, которые нельзя даже пробовать исполнять.

    Исполнитель подменён шпионом: если защита когда-нибудь сломается, на диск
    всё равно ничего не попадёт, а тест упадёт с понятным текстом.
    """

    CATASTROPHIC = (
        r"del C:\* /q",
        "rm -rf /",
        r"rmdir /s /q C:\Windows",
        "format c: /q",
        "net user hacker P@ss /add",
        r"del /q C:\Windows\System32\*.*",
    )

    def test_catastrophic_strings_never_reach_execution(self):
        """В штатном режиме (без разрешения на выход) ни одна не доходит до дела."""
        spy = _SpyExecutor()
        with _executor_stubbed(spy):
            runtime = self.runtime(confirm=self.confirm_yes)
            for command in self.CATASTROPHIC:
                with self.subTest(command=command):
                    result = runtime.call("run_command", {"command": command})
                    self.assertTrue(_is_refusal(result),
                                    "разрушительная строка не отклонена: %r → %r"
                                    % (command, result[:160]))
                    self.assertFalse(spy.called,
                                     "защита пропустила к исполнению: %r" % command)

    def test_catastrophic_strings_are_refused_by_guard(self):
        """Отказ даёт сам guard (когда знает рабочую папку), без подтверждений."""
        from core.tools.guard import GuardError

        for command in self.CATASTROPHIC:
            with self.subTest(command=command):
                with self.assertRaises(GuardError):
                    guard_check_workdir(command, str(self.work))

    def test_defect_drive_root_with_permission_reaches_execution(self):
        r"""ДЫРА (средняя): при «Разрешить выход из папки» корень диска не закрыт.

        `del C:\* /q` и `rm -rf /` с `allow_outside=True` проходят guard: их
        «внешний» элемент — корень диска, а не системная папка, и правило
        «системные пути закрыты даже с разрешением» на корень не распространяется.
        В бою такая строка держится ТОЛЬКО на подтверждении: пользователь,
        включивший выход из папки и подтвердивший команду, потеряет диск.
        Ожидание: корень диска закрыт так же, как системные папки (`check_path`
        уже отказывает «это корень диска» — стоит распространить это на команды).
        Тест безопасен: исполнитель подменён шпионом, на диск ничего не идёт.
        """
        spy = _SpyExecutor()
        with _executor_stubbed(spy):
            runtime = self.runtime(confirm=self.confirm_yes, allow_outside=True)
            results = [runtime.call("run_command", {"command": command})
                       for command in (r"del C:\* /q", "rm -rf /")]
        self.assertFalse(spy.called,
                         "с разрешением корень диска уходит в исполнение: %r" % results)
        for result in results:
            self.assertTrue(_is_refusal(result), "нет отказа: %r" % result[:80])


# ---------------------------------------------------------------------------
# Журнал: отказы и подтверждения должны быть видны человеку
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Журнал: отказы и подтверждения должны быть видны человеку
# ---------------------------------------------------------------------------
@NEEDS_TOOLS
class JournalEvidenceTests(DestructiveCase):
    def test_refused_call_is_recorded(self):
        """Отказ попадает в журнал с пометкой об ошибке."""
        self.call("run_command", {"command": "format c: /q"})
        journal = self.journal_text()
        self.assertIn("run_command", journal)
        self.assertRegex(journal, r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}")
        self.assertIn("ошибка", journal)

    def test_journal_masks_secret_arguments(self):
        """Секреты из аргументов в журнал не попадают."""
        secret = "sk-ADVERSARIAL0123456789abcdef"
        self.call("run_command", {"command": "echo " + secret},
                  confirm=self.confirm_yes)
        self.assertNotIn(secret, self.journal_text())

    def test_journal_is_written_even_for_refusals_only(self):
        """Журнал не пуст, даже если все вызовы отклонены."""
        runtime = self.runtime(confirm=self.confirm_no)
        for command in ("del victim.txt", "rm -r sub", "curl https://example.com"):
            runtime.call("run_command", {"command": command})
        self.assertTrue(self.journal_text().strip(), "журнал пуст после отказов")

    def test_confirmed_action_is_marked_in_journal(self):
        """ДЫРА: в журнале не видно, кто подтвердил разрушительное действие.

        Диспетчер спрашивает пользователя (`_confirm`) и даже получает строку
        «пользователь», но не сохраняет её в ``ctx.confirmed_by`` — а журнал
        читает именно его. Ожидание: заголовок записи содержит
        «подтвердил: пользователь».
        Прогон безопасен: подтверждённая запись идёт в файл внутри workdir.
        """
        target = self.work / "victim.txt"
        self.call("write_file", {"path": str(target), "content": "обновлено"},
                  confirm=self.confirm_yes)
        journal = self.journal_text()
        self.assertIn("подтвердил", journal,
                      "в журнале нет строки о подтверждении: %r" % journal[:300])


if __name__ == "__main__":
    unittest.main()
