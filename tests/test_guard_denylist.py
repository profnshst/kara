"""Стоп-лист команд: опасное слово — это КОМАНДА, а не параметр (task-44).

Дефект из журнала действий 07.11.2026 20:25: `Get-Date -Format 'HH:mm'`
(владелец просто хотел узнать время) отклонялось, потому что подстрочный поиск
находил `format` — а это параметр командлета, а не команда форматирования диска.

Здесь таблица «команда → ожидание»: ложные срабатывания (`-Format`, `-Filter`,
`-Include`, `-Force`), настоящие блокировки (`format c:`, `diskpart`, `reg add`)
и негативный контроль: подстрочная проверка эти строки видит, а токенная — нет.
"""

import unittest

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)

from core.tools import guard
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


if __name__ == "__main__":
    unittest.main()
