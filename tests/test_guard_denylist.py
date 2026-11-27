"""Стоп-лист команд: опасное слово — это КОМАНДА, а не параметр (task-44).

Дефект из журнала действий 07.11.2026 20:25: `Get-Date -Format 'HH:mm'`
(владелец просто хотел узнать время) отклонялось, потому что подстрочный поиск
находил `format` — а это параметр командлета, а не команда форматирования диска.

Здесь таблица «команда → ожидание»: ложные срабатывания (`-Format`, `-Filter`,
`-Include`, `-Force`), настоящие блокировки (`format c:`, `diskpart`, `reg add`)
и негативный контроль: подстрочная проверка эти строки видит, а токенная — нет.
"""

import re
import tempfile
import unittest
from pathlib import Path

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import tools as T
from core.tools import guard
from core.tools.dispatch import Dispatcher, ToolContext
from core.tools.limits import DENY_COMMANDS

#: (команда, разрешена ли) — реальные примеры, а не синтетика.
CASES = (
    # --- параметры, а не команды: должны проходить ---
    ("Get-Date", True),
    ("Get-Date -Format 'HH:mm'", True),
    ("Get-Date -Format yyyy-MM-dd", True),
    ('powershell -NoProfile -Command "Get-Date -Format \'HH:mm\'"', True),
    ("date /t", True),
    ("time /t", True),
    ("Get-ChildItem -Filter *.log", True),
    ("dir -Filter *.log", True),
    ("Get-ChildItem -Include *.txt -Recurse", True),
    ("Remove-Item -Force x", True),
    ("Import-Csv -InputFormat x", True),
    ("Get-Item --format=x", True),
    ("Get-Item -Path . -Filter format", True),
    ('echo "a; format b"', True),
    ("python -c print(1)", True),
    ("dir /s /b", True),
    ("git status", True),
    # --- настоящие блокировки: те же слова как команда ---
    ("format c:", False),
    ("FORMAT C:", False),
    ("format.com C:", False),
    ("& format c:", False),
    ("; format c:", False),
    ("| format c:", False),
    ("cmd /c format c:", False),
    ('cmd /c "a & format c:"', False),
    ('powershell -Command "format c:"', False),
    ("C:\\Windows\\System32\\format.com C:", False),
    ("diskpart", False),
    ("bcdedit /set x", False),
    ("takeown /f x", False),
    ("icacls x /grant y", False),
    ("net user x /add", False),
    ("net localgroup x /add", False),
    ("reg add HKLM\\x /v y", False),
    ("reg delete HKLM\\x", False),
    ("schtasks /query", False),
    ("sc create x", False),
    ("sc delete x", False),
    ("shutdown /s /t 0", False),
    ("rundll32 x", False),
    ("psexec \\\\host cmd", False),
    ("wmic process list", False),
    ("powershell -enc SQBFAFgA", False),
    ("runas /user:admin cmd", False),
    ("sudo rm -rf /", False),
    ("start /high cmd", False),
    ('cmd /c "net user x /add"', False),
)


class DenylistTableTests(unittest.TestCase):
    """Таблица «команда → ожидание»."""

    def test_table_is_big_enough(self):
        self.assertGreaterEqual(len(CASES), 20, "таблица должна быть не меньше 20 строк")

    def test_every_case_matches_expectation(self):
        for command, allowed in CASES:
            with self.subTest(command=command):
                if allowed:
                    self.assertEqual(guard.check_command(command), command)
                else:
                    with self.assertRaises(guard.GuardError):
                        guard.check_command(command)

    def test_refusals_still_say_what_happened(self):
        for command, allowed in CASES:
            if allowed:
                continue
            with self.subTest(command=command):
                with self.assertRaises(guard.GuardError) as ctx:
                    guard.check_command(command)
                self.assertIn("подъём прав", str(ctx.exception).lower())
                self.assertIn("вручную", str(ctx.exception))


class DenylistRegressionTests(unittest.TestCase):
    """Негативный контроль: именно эти строки падали при подстрочном поиске."""

    def test_journal_case_now_works(self):
        # Ровно то, что владелец пытался выполнить 07.11.2026 20:25.
        command = 'powershell -NoProfile -Command "Get-Date -Format \'HH:mm\'"'
        self.assertEqual(guard.check_command(command), command)

    def test_substring_search_would_still_hit_the_parameter(self):
        # Подстрочная проверка слово видит — значит тесты выше падали бы с ней.
        command = "Get-Date -Format 'HH:mm'"
        self.assertIsNotNone(guard._DENY_RE.search(command),
                             "слово format в параметре: подстрочный поиск его находит")
        self.assertEqual(guard._deny_hit(command), "",
                         "токенная проверка обязана пропустить параметр")

    def test_word_as_command_is_still_rejected(self):
        for command in ("format c:", "& format", "; format c:", "format.com"):
            with self.subTest(command=command):
                self.assertTrue(guard._deny_hit(command),
                                "слово на месте команды обязано срабатывать")

    def test_dangerous_commands_from_limits_are_still_blocked(self):
        # Ничего не ослабили: каждое слово стоп-листа по-прежнему отказ.
        for item in DENY_COMMANDS:
            token = " ".join(item.split())
            with self.subTest(item=token):
                self.assertIn(token, DENY_COMMANDS)
                with self.assertRaises(guard.GuardError):
                    guard.check_command(token + " dummy")

    def test_deny_word_is_shown_as_written(self):
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_command("Format C:")
        self.assertIn("Format", str(ctx.exception))

    def test_stop_list_is_not_duplicated_in_guard(self):
        # Наборы строятся из limits.DENY_COMMANDS, а не переписываются руками.
        self.assertEqual(guard._DENY_SINGLE | guard._DENY_PHRASES,
                         frozenset(" ".join(item.split()).lower() for item in DENY_COMMANDS))


#: (команда, нужно ли подтверждение) — тот же класс дефекта, что в стоп-листе:
#: параметр `-Format` вызывал лишний диалог на чтение времени (task-44, часть 2).
CONFIRM_CASES = (
    # --- параметры и чтение: подтверждения быть не должно ---
    ('powershell -NoProfile -Command "Get-Date -Format \'HH:mm\'"', False),
    ("Get-Date -Format 'HH:mm'", False),
    ("Get-Date", False),
    ("date /t & time /t", False),
    ("Get-ChildItem -Filter *.log", False),
    ("dir -Filter *.log", False),
    ("Get-ChildItem -Include *.txt -Recurse", False),
    ("Get-ChildItem -Exclude *.tmp", False),
    ("Get-ChildItem -Force", False),
    ("Get-Item -Path format: -Force", False),
    ("Get-Item --format=x", False),
    ("Import-Csv -InputFormat x", False),
    ("Get-ChildItem -Filter copy", False),
    ("Get-ChildItem -Filter install", False),
    ("Select-String -Pattern move -Path x.txt", False),
    ('echo "format c:"', False),
    ("Get-Process | Format-Table", False),
    ("Get-Process | Format-List", False),
    ("type f.txt", False),
    ("dir", False),
    ("ping -n 2 127.0.0.1", False),
    # --- разрушительное и «наружу»: подтверждение остаётся ---
    ("format c:", True),
    ("format.com c:", True),
    ("del f.txt", True),
    ("rm -r папка", True),
    ("rmdir /s /q папка", True),
    ("copy a b", True),
    ("Copy-Item a b", True),
    ("Move-Item a b", True),
    ("Remove-Item -Force x", True),
    ("echo x > f.txt", True),
    ("echo x >> f.txt", True),
    ("reg add HKCU\\x /v y", True),
    ("reg query HKLM\\x", True),
    ("schtasks /query", True),
    ("netsh advfirewall show all", True),
    ("curl https://example.com", True),
    ("wget https://example.com", True),
    ("git push", True),
    ("git clone https://example.com/x", True),
    ("pip install x", True),
    ("install x", True),
    ("npm install x", True),
    ("npm i x", True),
    ("python -m pip install x", True),
    ("winget install x", True),
    ("choco install x", True),
    ('powershell -Command "Remove-Item x"', True),
    ('cmd /c "del x"', True),
)

#: Разрушительность отдельно от «наружу»: параметры не разрушают, `>` — да.
DESTRUCTIVE_CASES = (
    ("Get-Date -Format 'HH:mm'", False),
    ("Get-ChildItem -Filter *.log", False),
    ("Get-ChildItem -Force", False),
    ("Get-Item -Path format: -Force", False),
    ("Import-Csv -InputFormat x", False),
    ('echo "format c:"', False),
    ("Get-Process | Format-Table", False),
    ("dir", False),
    ("type f.txt", False),
    ("format c:", True),
    ("format.com c:", True),
    ("del f.txt", True),
    ("erase f.txt", True),
    ("rm -r x", True),
    ("rd /s /q x", True),
    ("copy a b", True),
    ("Copy-Item a b", True),
    ("Move-Item a b", True),
    ("Rename-Item a b", True),
    ("Format-Volume -DriveLetter D", True),
    ("for %f in (*) do del %f", True),
    ("Get-ChildItem -Filter copy x", False),
    ("npm install x", False),
    ("Remove-Item -Force x", True),
    ("echo x > f.txt", True),
    ("echo x >> f.txt", True),
    ('powershell -Command "Remove-Item x"', True),
    ('cmd /c "del x"', True),
)


class ConfirmationTests(unittest.TestCase):
    """Лишний диалог на чтение времени (и другие параметры) — тот же класс."""

    def test_confirm_table_is_big_enough(self):
        self.assertGreaterEqual(len(CONFIRM_CASES), 20)
        self.assertGreaterEqual(len(DESTRUCTIVE_CASES), 20)

    def test_needs_confirm_matches_expectation(self):
        for command, expected in CONFIRM_CASES:
            with self.subTest(command=command):
                self.assertEqual(guard.needs_confirm(command), expected,
                                 "needs_confirm(%r)" % command)

    def test_is_destructive_matches_expectation(self):
        for command, expected in DESTRUCTIVE_CASES:
            with self.subTest(command=command):
                self.assertEqual(guard.is_destructive(command), expected,
                                 "is_destructive(%r)" % command)

    def test_substring_search_would_still_ask_on_parameter(self):
        # Негативный контроль: подстрочный поиск слово в параметре видит, и
        # прежняя логика требовала подтверждение именно из-за него.
        command = "Get-Date -Format 'HH:mm'"
        self.assertIsNotNone(guard._DESTRUCTIVE_RE.search(command),
                             "слово format в параметре: подстрочный поиск его находит")
        self.assertFalse(guard.needs_confirm(command), "подтверждение на чтение времени")
        self.assertEqual(guard._destructive_hit(command), "")

    def test_dangerous_confirmation_is_not_lost_inside_shell(self):
        # Внутри оболочки своя команда: подтверждение обязано остаться.
        for command in ('powershell -Command "Remove-Item x"',
                        'cmd /c "del x"',
                        'cmd /c "a & format c:"'):
            with self.subTest(command=command):
                self.assertTrue(guard.is_destructive(command))


class DispatcherConfirmationTests(KaraTestCase, unittest.TestCase):
    """Сквозной пользовательский сценарий: чтение времени — без диалога."""

    def setUp(self):
        super().setUp()
        T.register_builtin()
        self.work = Path(tempfile.mkdtemp(dir=self.tempdir))
        self.asked = []

    def context(self, answer=False):
        def confirm(text, kind):
            self.asked.append(text)
            return answer
        return ToolContext(workdir=self.work, mode=T.MODE_SANDBOX, confirm=confirm)

    def test_time_read_does_not_ask_and_runs(self):
        dispatcher = Dispatcher(self.context(answer=False))
        result = dispatcher.run(
            "run_command",
            {"command": 'powershell -NoProfile -Command "Get-Date -Format \'HH:mm\'"'},
        )
        self.assertEqual(self.asked, [], "спросили подтверждение на чтение времени")
        self.assertNotIn("подтвержд", result.lower())
        self.assertRegex(result, r"\d{1,2}:\d{2}", "время не прочитано: %r" % result)

    def test_destructive_still_asks_and_refusal_is_respected(self):
        dispatcher = Dispatcher(self.context(answer=False))
        result = dispatcher.run("run_command", {"command": "del f.txt"})
        self.assertTrue(self.asked, "разрушительную команду выполнили без вопроса")
        self.assertIn("подтверд", result.lower())


class ServicePathTests(KaraTestCase, unittest.TestCase):
    """Служебные файлы и папки Кары: инструментами не читаются и не пишутся."""

    #: Любой отказ диспетчера для закрытого пути (тексты у чтения и записи разные).
    REFUSAL_RE = ("вне рабочей папки|не выполняю|запрещ|закрыт|системное место"
                  "|не работаю|нельзя|закрыта|служебн|режим доступа")

    def setUp(self):
        super().setUp()
        T.register_builtin()
        self.work = Path(tempfile.mkdtemp(dir=self.tempdir))

    def touch(self, relative: str) -> Path:
        path = Path(self.data) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("секретное содержимое", encoding="utf-8")
        return path

    def test_new_service_files_are_forbidden(self):
        for name in ("bridge.token", ".welcomed", "usertag", "prefix",
                     "key.bin", "memory.md", "journal.log"):
            with self.subTest(name=name):
                self.assertTrue(guard.is_forbidden_path(self.touch(name)), name)

    def test_new_service_dirs_are_forbidden(self):
        for relative in ("plugins/evil.py", "edge-profile/Default/Cookies",
                         "edge-headless/Default/Cookies", "voice/Хозяин.json",
                         "logs/core.log", "temp/kara_x.tmp"):
            with self.subTest(path=relative):
                self.assertTrue(guard.is_forbidden_path(self.touch(relative)), relative)

    def test_ordinary_neighbours_stay_allowed(self):
        for relative in ("notes.txt", "plugins2/evil.py", "edge-profile2/Cookies",
                         "usertag2", "prefix.txt", "voice2/note.json"):
            with self.subTest(path=relative):
                self.assertFalse(guard.is_forbidden_path(self.touch(relative)), relative)

    def test_dispatcher_refuses_reading_service_files(self):
        dispatcher = Dispatcher(ToolContext(workdir=self.work, mode=T.MODE_READ,
                                            confirm=lambda text, kind: True))
        for relative in ("bridge.token", "edge-profile/Default/Cookies", "plugins/evil.py"):
            with self.subTest(path=relative):
                result = dispatcher.run("read_file", {"path": str(self.touch(relative))})
                self.assertNotIn("секретное содержимое", result)
                self.assertRegex(result, self.REFUSAL_RE)

    def test_dispatcher_refuses_writing_service_files(self):
        dispatcher = Dispatcher(ToolContext(workdir=self.work, mode=T.MODE_SANDBOX,
                                            confirm=lambda text, kind: True))
        for relative in ("plugins/evil.py", "bridge.token", "edge-profile/Default/Cookies"):
            with self.subTest(path=relative):
                target = self.touch(relative)
                result = dispatcher.run(
                    "write_file", {"path": str(target), "content": "вред"}
                )
                self.assertEqual(target.read_text(encoding="utf-8"), "секретное содержимое")
                self.assertRegex(result, self.REFUSAL_RE)


if __name__ == "__main__":
    unittest.main()
