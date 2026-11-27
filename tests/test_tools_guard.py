"""Тесты границ доступа core/tools/guard.py.

Герметично: только временные каталоги, ни одна команда не запускается,
система не меняется (%LOCALAPPDATA%\\Kara не трогается).
"""

import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401  (кладёт корень проекта в sys.path)

from core.tools import guard
from core.tools.limits import DENY_COMMANDS, DESTRUCTIVE_MARKERS
from core.tools.registry import MODE_READ, MODE_SANDBOX, MODE_WORKDIR

WINDOWS = os.name == "nt"
CYRILLIC = re.compile("[А-Яа-яЁё]")
BS = "\\"

#: Установка/сеть/реестр/службы — всегда с подтверждением (см. task-17).
#: Это то, что стоп-лист НЕ запрещает: исполнять можно, но только с согласия.
OUTWARD_SAMPLES = (
    "install пакет", "pip install пакет", "npm i пакет", "npm install пакет",
    "winget install пакет", "choco install пакет", "curl http://example.com",
    "wget http://example.com", "Invoke-WebRequest http://example.com",
    "reg query HKLM", "sc query wuauserv", "git push",
    "git clone http://example.com", "ssh user@host", "telnet host 23",
)

#: Системные команды: их не «подтверждают», а не выполняют вовсе.
DENIED_SAMPLES = (
    "schtasks /query", "netsh advfirewall show all", "reg add HKLM", 
    "net user x /add", "format c:", "runas /user:admin cmd",
)

QUIET_SAMPLES = (
    "dir", "type f.txt", "echo привет", "git status", "python -c print(1)",
    "whoami", "where python", "ping 127.0.0.1",
)


class PathGuardTests(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="kara_guard_case_"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.work = os.path.join(self.base, "work")
        self.outside = os.path.join(self.base, "outside")
        os.makedirs(os.path.join(self.work, "sub"))
        os.makedirs(self.outside)
        with open(os.path.join(self.work, "file.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")

    # --- разрешённое -----------------------------------------------------
    def test_relative_file_inside_workdir_is_ok(self):
        got = guard.check_path("file.txt", MODE_READ, self.work)
        self.assertEqual(os.path.normcase(str(got)),
                         os.path.normcase(os.path.join(self.work, "file.txt")))

    def test_absolute_path_inside_workdir_is_ok(self):
        raw = os.path.join(self.work, "file.txt")
        self.assertEqual(os.path.normcase(str(guard.check_path(raw, MODE_READ, self.work))),
                         os.path.normcase(raw))

    def test_subdirectory_inside_workdir_is_ok(self):
        got = guard.check_path("sub", MODE_READ, self.work)
        self.assertTrue(os.path.isdir(got))

    def test_missing_file_inside_workdir_is_ok(self):
        # Файла ещё нет — это нормально для записи.
        got = guard.check_path("new.txt", MODE_WORKDIR, self.work)
        self.assertFalse(got.exists())

    def test_case_insensitive_spelling_is_same_file(self):
        got = guard.check_path("FILE.TXT", MODE_READ, self.work)
        self.assertEqual(os.path.normcase(str(got)),
                         os.path.normcase(os.path.join(self.work, "file.txt")))

    # --- запись ----------------------------------------------------------
    def test_write_in_read_mode_is_denied(self):
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_path("file.txt", MODE_READ, self.work, write=True)
        self.assertIn("чтени", str(ctx.exception).lower())
        self.assertIn("запрещена", str(ctx.exception).lower())

    def test_read_in_read_mode_is_ok(self):
        got = guard.check_path("file.txt", MODE_READ, self.work, write=False)
        self.assertTrue(str(got).endswith("file.txt"), "вернулся путь %r" % got)

    def test_write_in_sandbox_is_ok(self):
        got = guard.check_path("new.txt", MODE_SANDBOX, self.work, write=True)
        self.assertTrue(str(got).endswith("new.txt"), "вернулся путь %r" % got)

    def test_write_in_workdir_is_ok(self):
        got = guard.check_path("new.txt", MODE_WORKDIR, self.work, write=True)
        self.assertTrue(str(got).endswith("new.txt"), "вернулся путь %r" % got)

    def test_write_to_directory_is_denied(self):
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_path("sub", MODE_SANDBOX, self.work, write=True)
        self.assertIn("папка", str(ctx.exception))

    # --- чтение свободно, запись по правилам (владелец 14.11.2026) -------
    def test_parent_escape_is_allowed_for_reading(self):
        """Читать можно где угодно: «вне рабочей папки» больше не отказ."""
        got = guard.check_path("..%soutside%sx.txt" % (BS, BS), MODE_SANDBOX, self.work)
        self.assertEqual(os.path.normcase(str(got)),
                         os.path.normcase(os.path.join(self.outside, "x.txt")))

    def test_parent_escape_is_allowed_in_read_mode_too(self):
        got = guard.check_path("..%soutside%sx.txt" % (BS, BS), MODE_READ, self.work)
        self.assertEqual(os.path.normcase(str(got)),
                         os.path.normcase(os.path.join(self.outside, "x.txt")))

    def test_parent_escape_is_allowed_with_user_permission(self):
        got = guard.check_path("..%soutside%sx.txt" % (BS, BS), MODE_WORKDIR,
                               self.work, allow_outside=True)
        self.assertEqual(os.path.normcase(str(got)),
                         os.path.normcase(os.path.join(self.outside, "x.txt")))

    def test_absolute_outside_is_allowed_for_reading(self):
        raw = os.path.join(self.outside, "x.txt")
        got = guard.check_path(raw, MODE_SANDBOX, self.work)
        self.assertEqual(os.path.normcase(str(got)), os.path.normcase(raw))
        self.assertEqual(
            os.path.normcase(str(guard.check_path(raw, MODE_SANDBOX, self.work, allow_outside=True))),
            os.path.normcase(raw),
        )

    def test_symlink_escape_resolves_to_real_path(self):
        link = os.path.join(self.work, "link")
        try:
            os.symlink(self.outside, link, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("симлинки недоступны: %s" % exc)
        got = guard.check_path("link%sx.txt" % BS, MODE_SANDBOX, self.work)
        self.assertEqual(os.path.normcase(os.path.realpath(str(got))),
                         os.path.normcase(os.path.join(self.outside, "x.txt")))

    def test_junction_that_resolves_outside_is_seen(self):
        """Джанкшн/симлинк внутри workdir: guard смотрит на ИТОГОВЫЙ путь.

        Читать через него можно (чтение свободно), но путь обязан быть честным:
        иначе диспетчер не понял бы, что запись уходит за рабочую папку.
        """
        junction = os.path.join(self.work, "junction")
        os.makedirs(junction)
        real = os.path.realpath
        target = os.path.normcase(os.path.join(junction, "x.txt"))
        escaped = os.path.join(self.outside, "x.txt")

        def fake_realpath(path, **kwargs):
            if os.path.normcase(str(path)) == target:
                return escaped
            return real(path, **kwargs)

        with mock.patch.object(guard.os.path, "realpath", side_effect=fake_realpath):
            got = guard.check_path("junction%sx.txt" % BS, MODE_SANDBOX, self.work)
        self.assertEqual(os.path.normcase(str(got)), os.path.normcase(escaped))
        self.assertFalse(guard.is_inside(got, self.work), "джанкшн не должен выглядеть своим")

    # --- системное: читать можно, писать нельзя ---------------------------
    @unittest.skipUnless(WINDOWS, "правила путей Windows")
    def test_system_paths_are_readable_but_not_writable(self):
        for raw in (r"C:\Windows\x.txt", r"C:\Windows\System32\drivers\etc\hosts",
                    r"C:\Program Files\x.txt", r"C:\Program Files (x86)\x.txt",
                    r"C:\ProgramData\x.txt"):
            for allow in (False, True):
                with self.subTest(path=raw, allow_outside=allow):
                    got = guard.check_path(raw, MODE_WORKDIR, self.work, allow_outside=allow)
                    self.assertEqual(os.path.normcase(str(got)), os.path.normcase(raw))
                    with self.assertRaises(guard.GuardError) as ctx:
                        guard.check_path(raw, MODE_WORKDIR, self.work,
                                         allow_outside=allow, write=True)
                    self.assertIn("системное место", str(ctx.exception).lower())

    @unittest.skipUnless(WINDOWS, "переменные окружения Windows")
    def test_systemroot_variable_is_expanded_and_write_denied(self):
        got = guard.check_path("%SystemRoot%\\x.txt", MODE_WORKDIR, self.work,
                               allow_outside=True)
        self.assertIn("windows", str(got).lower(), "переменная должна раскрыться")
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_path("%SystemRoot%\\x.txt", MODE_WORKDIR, self.work,
                             allow_outside=True, write=True)
        self.assertIn("системное место", str(ctx.exception).lower())

    def test_device_paths_are_denied(self):
        for raw in (BS + BS + "." + BS + "PhysicalDrive0",
                    BS + BS + "?" + BS + "C:" + BS + "Windows" + BS + "x",
                    "//./PhysicalDrive0"):
            with self.subTest(path=raw):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_path(raw, MODE_WORKDIR, self.work, allow_outside=True)
                self.assertIn("устройств", str(ctx.exception).lower())

    def test_reserved_device_names_are_denied(self):
        for name in ("CON", "con.txt", "NUL", "NUL.log", "PRN", "AUX",
                     "COM1", "com9.txt", "LPT1", "lpt9.log"):
            with self.subTest(name=name):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_path(name, MODE_SANDBOX, self.work, write=True)
                self.assertIn("устройства", str(ctx.exception).lower())

    def test_normal_names_are_not_reserved(self):
        for name in ("console.txt", "null.txt", "auxiliary.md", "com10.txt",
                     "lpt10.txt", "connection.py"):
            with self.subTest(name=name):
                got = guard.check_path(name, MODE_READ, self.work)
                self.assertTrue(str(got).endswith(name), "вернулся путь %r" % got)

    # --- мусорные аргументы ---------------------------------------------
    def test_empty_path_is_denied(self):
        for raw in ("", "   ", None):
            with self.subTest(raw=raw):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_path(raw, MODE_SANDBOX, self.work)
                self.assertIn("Пустой путь", str(ctx.exception))

    def test_drive_root_is_readable_but_not_writable(self):
        for raw in ("C:", "C:" + BS, "D:" + BS):
            with self.subTest(raw=raw):
                got = guard.check_path(raw, MODE_SANDBOX, self.work)
                self.assertTrue(str(got))
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_path(raw, MODE_SANDBOX, self.work, write=True)
                self.assertIn("корень диска", str(ctx.exception))

    def test_drive_relative_path_is_denied(self):
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_path("D:file.txt", MODE_SANDBOX, self.work)
        self.assertIn("без", str(ctx.exception))

    def test_unknown_mode_is_denied(self):
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_path("file.txt", "полный", self.work)
        self.assertIn("режим", str(ctx.exception).lower())

    def test_missing_workdir_is_denied(self):
        for workdir in (None, "", "   "):
            with self.subTest(workdir=workdir):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_path("file.txt", MODE_READ, workdir)
                self.assertIn("рабочая папка", str(ctx.exception))

    # --- сообщения --------------------------------------------------------
    def test_error_messages_are_russian_and_helpful(self):
        attempts = [
            lambda: guard.check_path("file.txt", MODE_READ, self.work, write=True),
            lambda: guard.check_path("", MODE_SANDBOX, self.work),
            lambda: guard.check_path("CON", MODE_SANDBOX, self.work, write=True),
            lambda: guard.check_path("C:" + BS, MODE_SANDBOX, self.work, write=True),
            lambda: guard.check_path("sub", MODE_SANDBOX, self.work, write=True),
        ]
        for attempt in attempts:
            with self.subTest(attempt=attempt):
                with self.assertRaises(guard.GuardError) as ctx:
                    attempt()
                message = str(ctx.exception)
                self.assertTrue(CYRILLIC.search(message), message)
                self.assertGreater(len(message), 30, message)

    def test_guard_error_is_runtime_error(self):
        self.assertTrue(issubclass(guard.GuardError, RuntimeError))
        with self.assertRaises(RuntimeError):
            guard.check_path("", MODE_SANDBOX, self.work)


class CommandGuardTests(unittest.TestCase):
    # --- стоп-лист из limits.py ------------------------------------------
    def test_every_deny_command_from_limits_is_refused(self):
        for token in DENY_COMMANDS:
            with self.subTest(token=token):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_command(token + " dummy")
                self.assertIn("подъём прав", str(ctx.exception).lower())

    def test_deny_is_independent_of_mode_and_workdir(self):
        with self.assertRaises(guard.GuardError):
            guard.check_command("net user x /add", workdir=tempfile.gettempdir())
        with self.assertRaises(guard.GuardError):
            guard.check_command("format c:")

    def test_deny_survives_extra_spaces_and_case(self):
        for raw in ("net   user x /add", "NET USER x /ADD", "  format   C:  ",
                    "Reg   Add HKLM\\x /v y /d z"):
            with self.subTest(raw=raw):
                with self.assertRaises(guard.GuardError):
                    guard.check_command(raw)

    def test_privilege_escalation_is_refused(self):
        for raw in ("runas /user:admin cmd", "sudo rm -rf /",
                    "start /high cmd", "cmd /admin", "powershell -verb runas x",
                    "runas /savecred /user:Administrator cmd"):
            with self.subTest(raw=raw):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_command(raw)
                self.assertIn("подъём прав", str(ctx.exception).lower())

    def test_deny_message_is_russian_and_has_hint(self):
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_command("net user x /add")
        message = str(ctx.exception)
        self.assertTrue(CYRILLIC.search(message), message)
        self.assertIn("вручную", message)

    # --- разрешённое ------------------------------------------------------
    def test_empty_command_is_denied(self):
        for raw in ("", "   ", None):
            with self.subTest(raw=raw):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_command(raw)
                self.assertIn("Пустая команда", str(ctx.exception))

    def test_safe_commands_pass(self):
        for raw in ("echo привет", "dir", "type f.txt", "git status",
                    "python -c print(1)", "where python", "ping 127.0.0.1",
                    "ipconfig /all", "get-childitem"):
            with self.subTest(raw=raw):
                self.assertTrue(guard.check_command(raw))

    def test_command_is_returned_stripped_but_not_rewritten(self):
        self.assertEqual(guard.check_command("  echo привет  "), "echo привет")
        # Внутренние пробелы в кавычках не схлопываются: команда исполняется как есть.
        self.assertEqual(guard.check_command('python -c "print(\'a  b\')"'),
                         'python -c "print(\'a  b\')"')

    def test_words_containing_deny_token_are_allowed(self):
        for raw in ("formatting.txt", "networking status", "regeneration",
                    "scanner --help", "diskpartitions.txt", "rundll32x"):
            with self.subTest(raw=raw):
                self.assertTrue(guard.check_command(raw))

    def test_deny_patterns_are_taken_from_limits(self):
        # Стоп-лист не дублируется в guard: он строится из limits.DENY_COMMANDS.
        for token in ("net user", "reg add", "schtasks", "netsh", "wmic"):
            self.assertIn(token, DENY_COMMANDS)
            source = guard._DENY_RE.pattern.lower()
            self.assertIn(token.split()[0], source)


class CommandPathTests(unittest.TestCase):
    """Пути ВНУТРИ команды: песочница не обходится аргументом."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="kara_guard_cmd_"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.work = os.path.join(self.base, "work")
        self.outside = os.path.join(self.base, "outside")
        os.makedirs(self.work)
        os.makedirs(self.outside)

    def refused(self, command):
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_command(command, workdir=self.work)
        message = str(ctx.exception)
        self.assertTrue(CYRILLIC.search(message), message)
        return message

    def allowed(self, command):
        """Команда разрешена: не бросает и возвращает нормализованный текст."""
        text = guard.check_command(command, workdir=self.work)
        self.assertTrue(text and text.strip(), "разрешённая команда вернула пусто")
        return text

    def test_root_of_drive_is_allowed_for_reading(self):
        for raw in ("cd / && dir", "cd C:" + BS + " && dir", "dir " + BS,
                    "dir " + BS + BS + "server" + BS + "share"):
            with self.subTest(raw=raw):
                self.allowed(raw)

    def test_system_directory_readable_but_destructive_command_refused(self):
        self.allowed("type " + r"C:\Windows\System32\drivers\etc\hosts")
        self.allowed("dir " + r"C:\Program Files")
        self.refused("rmdir /s /q " + r"C:\Windows")
        self.refused('del /q "C:\\Program Files\\x.txt"')

    def test_path_outside_workdir_in_command_is_allowed_for_reading(self):
        victim = os.path.join(self.outside, "victim")
        os.makedirs(victim)
        # Чтение свободно; разрушительную команду вне папки спрашивает диспетчер.
        self.allowed("dir " + victim)
        self.allowed("rmdir /s /q " + victim)
        self.assertTrue(guard.needs_confirm("rmdir /s /q " + victim))

    def test_relative_escape_inside_command_is_allowed_for_reading(self):
        self.allowed("type ..%soutside%sx.txt" % (BS, BS))
        self.assertTrue(guard.needs_confirm("rmdir /s /q ..%soutside" % BS))

    def test_path_inside_workdir_in_command_is_allowed(self):
        sub = os.path.join(self.work, "sub")
        os.makedirs(sub)
        self.allowed("rmdir /s /q " + sub)
        self.allowed("dir " + self.work)
        self.allowed("type file.txt")
        self.allowed("python -c print(1)")

    def test_switches_and_urls_are_not_treated_as_paths(self):
        for raw in ("dir /s /b", "ipconfig /all", "rmdir /s /q sub",
                    "curl http://example.com/a/b",
                    "git clone https://example.com/user/repo",
                    "ping -n 8 127.0.0.1", "python -c \"print('a/b')\""):
            with self.subTest(raw=raw):
                self.allowed(raw)

    def test_paths_are_not_checked_without_workdir(self):
        # Без рабочей папки сравнивать не с чем — работает только стоп-лист.
        self.assertTrue(guard.check_command("dir C:" + BS + "Windows"))
        self.assertTrue(guard.check_command("type .." + BS + ".." + BS + "secret.txt"))

    def test_refusal_names_the_offending_token(self):
        message = self.refused("copy x " + BS + BS + "." + BS + "PhysicalDrive0")
        self.assertIn("PhysicalDrive0", message, "в отказе должен быть сам путь")

    # --- allow_outside: чтение свободно, запись спрашивает -----------------
    def test_outside_path_in_command_is_readable_without_permission(self):
        target = os.path.join(self.outside, "file.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("снаружи")
        self.assertTrue(guard.check_command("type " + target, workdir=self.work))
        self.assertTrue(guard.check_command("type " + target, workdir=self.work,
                                            allow_outside=True))
        # А запись/удаление снаружи без подтверждения не выполняется.
        self.assertTrue(guard.needs_confirm("del " + target))
        self.assertTrue(guard.needs_confirm("rmdir /s /q " + self.outside))

    def test_inside_command_is_ok_in_both_modes(self):
        for allow in (False, True):
            with self.subTest(allow_outside=allow):
                self.assertTrue(guard.check_command("dir", workdir=self.work,
                                                    allow_outside=allow))
                self.assertTrue(guard.check_command("type file.txt", workdir=self.work,
                                                    allow_outside=allow))

    @unittest.skipUnless(WINDOWS, "правила путей Windows")
    def test_system_path_readable_but_destructive_command_denied(self):
        for command in (r"type C:\Windows\win.ini",
                        'type "%SystemRoot%\\win.ini"',
                        'type "C:\\Program Files\\app\\x.txt"'):
            with self.subTest(command=command):
                for allow in (False, True):
                    self.assertTrue(
                        guard.check_command(command, workdir=self.work, allow_outside=allow)
                    )
        for command in (r"del /q C:\Windows\win.ini", r"rmdir /s /q C:\Windows"):
            with self.subTest(command=command):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_command(command, workdir=self.work)
                self.assertIn("системное место", str(ctx.exception).lower())

    def test_unquoted_system_path_with_space_splits_into_tokens(self):
        # «C:\Program Files» без кавычек — это два аргумента; читать их можно
        # (чтение свободно), а полный путь в кавычках — системное место, и
        # разрушительная команда с ним отклоняется.
        self.assertTrue(guard.check_command(r"dir C:\Program Files", workdir=self.work))
        with self.assertRaises(guard.GuardError):
            guard.check_command('del /q "C:\\Program Files\\x.txt"', workdir=self.work)
        # Без кавычек токены разъезжаются, но разрушительность видна и спрашивается.
        self.assertTrue(guard.needs_confirm(r"del /q C:\Program Files\x.txt"))

    def test_device_path_in_command_denied_even_with_permission(self):
        with self.assertRaises(guard.GuardError):
            guard.check_command("copy x " + BS + BS + "." + BS + "PhysicalDrive0",
                                workdir=self.work, allow_outside=True)

    def test_stop_list_ignores_user_permission(self):
        for command in ("format c:", "net user x /add", "runas /user:admin cmd",
                        "schtasks /query", "sudo rm -rf /"):
            with self.subTest(command=command):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_command(command, workdir=self.work, allow_outside=True)
                self.assertIn("подъём прав", str(ctx.exception).lower())


class DestructiveTests(unittest.TestCase):
    def test_every_destructive_marker_from_limits_is_destructive(self):
        for marker in DESTRUCTIVE_MARKERS:
            with self.subTest(marker=marker):
                self.assertTrue(guard.is_destructive(marker + " x"))

    def test_explicit_destructive_samples(self):
        samples = ("del файл", "erase файл", "rmdir папка", "rd папка",
                   "rm -r папка", "del /f x", "remove-item x", "mv a b",
                   "move a b", "ren a b", "rename a b", "copy a b",
                   "xcopy a b", "robocopy a b", "echo x > f.txt",
                   "echo x >> f.txt", "format c:", "form c:")
        for raw in samples:
            with self.subTest(raw=raw):
                self.assertTrue(guard.is_destructive(raw), raw)
                self.assertTrue(guard.needs_confirm(raw), raw)

    def test_quiet_commands_are_not_destructive(self):
        for raw in QUIET_SAMPLES:
            with self.subTest(raw=raw):
                self.assertFalse(guard.is_destructive(raw), raw)
                self.assertFalse(guard.needs_confirm(raw), raw)

    def test_redirect_to_file_needs_confirm(self):
        self.assertTrue(guard.is_destructive("echo x > f.txt"))
        self.assertTrue(guard.needs_confirm("echo x > f.txt"))

    def test_outward_commands_need_confirm_without_being_destructive(self):
        for raw in OUTWARD_SAMPLES:
            with self.subTest(raw=raw):
                self.assertTrue(guard.needs_confirm(raw), raw)

    def test_outward_samples_are_allowed_but_need_confirm(self):
        # Установка/сеть не запрещены — они именно «с подтверждением».
        for raw in OUTWARD_SAMPLES:
            with self.subTest(raw=raw):
                guard.check_command(raw)
                self.assertTrue(guard.needs_confirm(raw), raw)

    def test_stop_list_beats_confirmation(self):
        # Системные команды не «подтверждаются», а не выполняются вовсе.
        for raw in DENIED_SAMPLES:
            with self.subTest(raw=raw):
                with self.assertRaises(guard.GuardError):
                    guard.check_command(raw)

    def test_empty_command_is_not_destructive(self):
        for raw in ("", "   ", None):
            with self.subTest(raw=raw):
                self.assertFalse(guard.is_destructive(raw))
                self.assertFalse(guard.needs_confirm(raw))


if __name__ == "__main__":
    unittest.main()
