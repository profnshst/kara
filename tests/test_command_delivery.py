"""Живая жалоба владельца 05.11.2026: Кара не смогла проверить обновления.

Разбор дал три дефекта, и каждый закрыт здесь тестом:

* команда уходила через ``cmd /c``, поэтому «$» и вложенные кавычки пропадали:
  «$s = New-Object» доходило до PowerShell как «=New-Object», а
  «powershell -File "путь"» превращалось в «Путь содержит недопустимые знаки»;
* проверка перезаписи файла считалась от каталога процесса, а не от рабочей
  папки — относительный путь не опознавался, и перезапись шла без подтверждения;
* технический вывод инструмента попадал в реплику и произносился вслух.
"""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core.main import speech_text  # noqa: E402
from core.tools import builtin  # noqa: E402
from core.tools.dispatch import Dispatcher, ToolContext  # noqa: E402
from core.tools.registry import MODE_SANDBOX  # noqa: E402


class PowerShellDetection(unittest.TestCase):
    """Что считаем командой PowerShell: её нельзя гнать через cmd /c."""

    def test_dollar_means_powershell(self):
        self.assertTrue(builtin._looks_like_powershell("$s = New-Object -ComObject X"))

    def test_prefixed_commands(self):
        for command in (
            'powershell -NoProfile -File "скрипт.ps1"',
            "pwsh -Command Get-Date",
            "PowerShell -NoProfile -Command 1",
        ):
            self.assertTrue(builtin._looks_like_powershell(command), command)

    def test_cmdlets_mean_powershell(self):
        self.assertTrue(
            builtin._looks_like_powershell("Get-Service | Where-Object Name -eq spooler")
        )

    def test_plain_cmd_is_not_powershell(self):
        for command in ("dir", "python script.py", "git status", "echo привет"):
            self.assertFalse(builtin._looks_like_powershell(command), command)


class ExitCodeExplanation(unittest.TestCase):
    """Код возврата должен быть понятен человеку, а не «4294770688»."""

    def test_zero_stays_zero(self):
        self.assertEqual(builtin._explain_code(0), "0")

    def test_known_codes(self):
        self.assertIn("команда не найдена", builtin._explain_code(9009))
        self.assertIn("доступ запрещён", builtin._explain_code(5))

    def test_reported_windows_code(self):
        text = builtin._explain_code(4294770688)
        self.assertIn("0xFFFD0000", text)
        self.assertIn("PowerShell", text)

    def test_unknown_hresult_shows_hex(self):
        text = builtin._explain_code(3221225477)
        self.assertIn("0xC0000005", text)


class RunCommandLaunch(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Настоящий запуск: командлет PowerShell обязан дойти целиком."""

    def _run(self, command):
        ctx = ToolContext(workdir=self.tmp, mode=MODE_SANDBOX)
        return builtin.run_command({"command": command}, ctx)

    def test_powershell_variable_survives(self):
        out = self._run("$s = 'МОЙ'; Write-Output ('var=' + $s)")
        self.assertIn("var=МОЙ", out, "переменная не дошла до PowerShell: %r" % out)

    def test_parallel_without_pwsh_is_explained_not_launched(self):
        """Без pwsh 7 команда с -Parallel не запускается: понятный текст вместо кракозябр."""
        legacy = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

        def which(name):
            return legacy if name == "powershell" else None

        with mock.patch.object(builtin.shutil, "which", which), mock.patch.object(
            builtin, "PWSH_KNOWN_PATHS", ()
        ), mock.patch.object(builtin.subprocess, "Popen") as popen:
            with self.assertRaises(builtin.ToolError) as ctx:
                self._run("(1..3 | ForEach-Object -Parallel { $_ }) -join ','")
        popen.assert_not_called()
        text = str(ctx.exception)
        self.assertIn("-Parallel", text)
        self.assertIn("PowerShell 7", text)
        self.assertIn("winget install Microsoft.PowerShell", text)
        self.assertIn("последовательно", text)
        self.assertNotIn("WinError", text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn("Parameter set", text)

    def test_skipcertificatecheck_without_pwsh_is_explained(self):
        legacy = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

        def which(name):
            return legacy if name == "powershell" else None

        with mock.patch.object(builtin.shutil, "which", which), mock.patch.object(
            builtin, "PWSH_KNOWN_PATHS", ()
        ):
            text = builtin.check_pwsh_features(
                "Invoke-WebRequest -Uri 'https://example.org' -SkipCertificateCheck"
            )
        self.assertIn("-SkipCertificateCheck", text)
        self.assertIn("PowerShell 7", text)

    def test_plain_command_still_runs_without_pwsh(self):
        legacy = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

        def which(name):
            return legacy if name == "powershell" else None

        with mock.patch.object(builtin.shutil, "which", which), mock.patch.object(
            builtin, "PWSH_KNOWN_PATHS", ()
        ):
            self.assertEqual(builtin.check_pwsh_features("$v = Get-Date; $v"), "")
            self.assertEqual(builtin.check_pwsh_features("dir"), "")
            with mock.patch.object(builtin.subprocess, "Popen") as popen:
                builtin._launch_command("$v = Get-Date; $v", str(self.tmp))
        self.assertEqual(popen.call_args[0][0][0], legacy, "обычная команда должна запускаться")

    def test_parallel_lookalikes_are_not_refused(self):
        """Параметр ищем как параметр: в кавычках и у чужой программы — не он."""
        legacy = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

        def which(name):
            return legacy if name == "powershell" else None

        with mock.patch.object(builtin.shutil, "which", which), mock.patch.object(
            builtin, "PWSH_KNOWN_PATHS", ()
        ):
            self.assertEqual(builtin.check_pwsh_features('Write-Output "-Parallel"'), "")
            self.assertEqual(builtin.check_pwsh_features("tool.exe -Parallel"), "")

    def test_explicit_powershell_5_1_with_parallel_is_explained(self):
        """Даже если модель сама позвала 5.1 с -Parallel — объясняем, а не запускаем."""
        self.assertIn(
            "-Parallel", builtin.check_pwsh_features("powershell -Parallel { $_ }")
        )

    def test_parallel_with_pwsh_is_not_blocked(self):
        exe = builtin._powershell_exe()
        if "pwsh" not in exe.lower():
            self.skipTest("pwsh 7 не найден")
        self.assertEqual(
            builtin.check_pwsh_features("(1..3 | ForEach-Object -Parallel { $_ }) -join ','"), ""
        )

    def test_commands_go_through_pwsh7_when_available(self):
        """Живой сценарий владельца: в 5.1 нет ForEach-Object -Parallel."""
        exe = builtin._powershell_exe()
        if "pwsh" not in exe.lower():
            self.skipTest("pwsh 7 не найден — параллельный перебор недоступен")
        version = self._run("$PSVersionTable.PSVersion.Major")
        self.assertIn("7", version, "команды должны идти через pwsh 7: %r" % version)
        out = self._run(
            "(1..4 | ForEach-Object -Parallel { $_ } -ThrottleLimit 2 | Sort-Object) -join ','"
        )
        self.assertIn("1,2,3,4", out, "параллельный перебор не выполнился: %r" % out)

    def test_cwd_is_core_workdir(self):
        """Команда без явного cwd не падает: cwd процесса — рабочая папка."""
        marker = self.tmp / "тут-мы.txt"
        marker.write_text("ok", encoding="utf-8")
        out = self._run("cd")
        self.assertIn(str(self.tmp), out.replace("/", "\\"), "cwd не наша папка: %r" % out)

    def test_nested_quotes_survive(self):
        out = self._run('Write-Output ("скобки=" + (2 + 2))')
        self.assertIn("скобки=4", out)

    def test_plain_command_still_works(self):
        out = self._run("echo проверка-команд")
        self.assertIn("проверка-команд", out)

    def test_exit_code_is_explained(self):
        out = self._run("exit /b 9009")
        self.assertIn("команда не найдена", out.lower())


class OverwriteDetection(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Перезапись существующего файла — повод спросить, и путь считается от папки."""

    def _dispatcher(self):
        return Dispatcher(ToolContext(workdir=self.tmp, mode=MODE_SANDBOX))

    def _spec(self):
        return types.SimpleNamespace(
            name="write_file", destructive=False, requires_confirm=False
        )

    def test_relative_existing_file_needs_confirmation(self):
        target = Path(self.tmp) / "готовый.txt"
        target.write_text("старое", encoding="utf-8")
        self.assertTrue(
            self._dispatcher()._destructive(self._spec(), {"path": "готовый.txt"}),
            "относительный путь не опознан — перезапись прошла бы без подтверждения",
        )

    def test_new_relative_file_needs_no_confirmation(self):
        self.assertFalse(
            self._dispatcher()._destructive(self._spec(), {"path": "новый.txt"})
        )

    def test_absolute_existing_file_needs_confirmation(self):
        target = Path(self.tmp) / "абс.txt"
        target.write_text("старое", encoding="utf-8")
        self.assertTrue(
            self._dispatcher()._destructive(self._spec(), {"path": str(target)})
        )


class SpeechSeparation(unittest.TestCase):
    """Технический вывод остаётся в журнале и окне, но не в речи."""

    def test_technical_lines_removed(self):
        answer = (
            "Проверила обновления, новых нет.\n"
            "Код возврата: 4294770688 (PowerShell не приняла путь или параметр)\n"
            "Ошибки:\nчто-то пошло не так"
        )
        spoken = speech_text(answer)
        self.assertIn("обновления", spoken)
        self.assertNotIn("Код возврата", spoken)
        self.assertNotIn("Ошибки:", spoken)
        self.assertNotIn("4294770688", spoken)

    def test_only_technical_gets_short_phrase(self):
        spoken = speech_text("Код возврата: 1 (общая ошибка команды)")
        self.assertEqual(spoken, "Готово. Подробности в окне.")

    def test_code_fence_removed(self):
        spoken = speech_text("Смотри:\n```powershell\nGet-Date\n```\nготово")
        self.assertNotIn("Get-Date", spoken)
        self.assertIn("готово", spoken)

    def test_normal_speech_untouched(self):
        self.assertEqual(speech_text("Доброе утро, Хозяин."), "Доброе утро, Хозяин.")


class FallbackAnswer(unittest.TestCase):
    """Запасной ответ не должен произносить технический вывод."""

    def _llm(self):
        from core import llm as llm_mod

        return llm_mod.Llm.__new__(llm_mod.Llm)

    def test_technical_result_is_not_repeated(self):
        text = self._llm()._fallback_answer(
            [{"role": "tool", "content": "Код возврата: 1 (общая ошибка команды)"}]
        )
        self.assertNotIn("Код возврата", text)
        self.assertNotIn("общая ошибка", text)

    def test_human_result_is_repeated(self):
        text = self._llm()._fallback_answer(
            [{"role": "tool", "content": "Открыла Яндекс: заголовок «Яндекс»"}]
        )
        self.assertIn("Яндекс", text)

    def test_empty_draft(self):
        self.assertEqual(self._llm()._fallback_answer([]), "Готово.")


class ToolOutputToWindow(unittest.TestCase):
    """Технический вывод уходит в окно — но не в голос."""

    def _kara(self):
        from core import main as main_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        posted = []
        kara._note_to_gui = lambda text: posted.append(text)
        return kara, posted

    def test_run_command_output_is_posted_to_window(self):
        kara, posted = self._kara()
        kara._show_tool_output("run_command", "Вывод: привет\nКод возврата: 1 (общая ошибка)")
        self.assertEqual(len(posted), 1)
        self.assertIn("Вывод: привет", posted[0])

    def test_other_tools_are_not_posted(self):
        kara, posted = self._kara()
        kara._show_tool_output("list_dir", "файл.txt — 10 байт")
        self.assertEqual(posted, [])

    def test_empty_output_is_not_posted(self):
        kara, posted = self._kara()
        kara._show_tool_output("run_command", "   ")
        self.assertEqual(posted, [])


class CommandEnvironment(_kara_testbase.KaraTestCase, unittest.TestCase):
    """`python` в командах обязан находиться (просьба владельца 28.11.2026).

    Живая жалоба Кары: «команда python в системе вообще не находится» — каталога
    своего интерпретатора в PATH не было, и `python script.py` падал.
    """

    def test_own_python_dir_goes_first_in_path(self):
        env = builtin.command_env()
        folder = str(Path(sys.executable).parent)
        self.assertTrue(env["PATH"].lower().startswith(folder.lower()), env["PATH"][:200])
        self.assertEqual(env["KARA_PYTHON"], sys.executable)

    def test_old_path_is_kept(self):
        """Свой каталог ставим ПЕРВЫМ, чужой PATH не выбрасываем."""
        with mock.patch.dict(builtin.os.environ, {"PATH": r"C:\Windows\System32"}):
            env = builtin.command_env()
        self.assertIn(r"C:\Windows\System32", env["PATH"])

    def test_path_is_not_duplicated(self):
        env = builtin.command_env()
        again = builtin.command_env()
        self.assertEqual(env["PATH"].lower().count(str(Path(sys.executable).parent).lower()), 1)
        self.assertEqual(again["PATH"], env["PATH"])

    def test_python_really_runs_in_a_command(self):
        """Настоящая проверка: команда `python` доходит до интерпретатора."""
        ctx = ToolContext(workdir=self.tmp, mode=MODE_SANDBOX)
        out = builtin.run_command({"command": 'python -c "print(6*7)"'}, ctx)
        self.assertIn("42", out, "python не нашёлся в PATH команды: %r" % out)


if __name__ == "__main__":
    unittest.main()
