"""Тесты рабочей папки Кары (task-67).

Живая жалоба владельца: `run_command` работал в корне профиля
(`C:\\Users\\Пользователь`) и падал с «(WinError 5) Отказано в доступе» ещё до
чтения файлов, хотя доступ был полный. Значит, дело в самой папке: корень
профиля, корень диска и служебную папку Кары рабочей делать нельзя, а
недоступную папку надо заменить и объяснить это человеку.

Память и историю Кары (%LOCALAPPDATA%\\Kara) эти тесты не трогают: пути подменяет
_kara_testbase, проверка записи — один временный файл в проверяемой папке.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до импорта core)

from core import config, main as main_mod, paths, settings_ui  # noqa: E402
from core.tools import builtin  # noqa: E402
from core.tools.dispatch import ToolContext  # noqa: E402
from core.tools.registry import MODE_SANDBOX  # noqa: E402


def make_kara(settings=None, note=None):
    """Kara без запуска ядра: нужны только настройки и заметка в окно."""
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.settings = dict(config.DEFAULTS)
    kara.settings.update(settings or {})
    kara.notes = []
    kara._note_to_gui = lambda text: kara.notes.append(text)
    if note is not None:
        kara._note_to_gui = note
    return kara


class ResolveWorkdirTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Одна точка резолвера: негодную папку заменяем и объясняем."""

    def test_profile_root_is_replaced_with_kara_folder(self):
        kara = make_kara({"workdir": str(Path.home())})
        chosen = kara._workdir()
        self.assertNotEqual(chosen.resolve(), Path.home().resolve(), "корень профиля недопустим")
        self.assertEqual(chosen.name, main_mod.SAVE_DIR_NAME)
        self.assertTrue(chosen.is_dir())
        self.assertTrue(kara.notes, "человеку надо объяснить замену папки")
        self.assertIn("выберите другую", " ".join(kara.notes).lower())

    def test_drive_root_is_replaced(self):
        kara = make_kara({"workdir": str(Path.home().anchor)})
        chosen = kara._workdir()
        self.assertNotEqual(str(chosen), str(Path.home().anchor))
        self.assertEqual(chosen.name, main_mod.SAVE_DIR_NAME)

    def test_data_folder_is_never_a_workdir(self):
        """Служебная папка Кары — это память и история, а не рабочая папка."""
        kara = make_kara({"workdir": str(paths.DATA_DIR)})
        chosen = kara._workdir()
        self.assertNotEqual(chosen.resolve(), paths.DATA_DIR.resolve())
        self.assertTrue(kara.notes)

    def test_good_folder_is_used_as_is(self):
        folder = self.tmp / "Моя папка"
        folder.mkdir()
        kara = make_kara({"workdir": str(folder)})
        self.assertEqual(kara._workdir().resolve(), folder.resolve())
        self.assertEqual(kara.notes, [], "годную папку менять не за чем")

    def test_empty_setting_means_default_folder(self):
        kara = make_kara({"workdir": ""})
        chosen = kara._workdir()
        self.assertEqual(chosen.name, main_mod.SAVE_DIR_NAME)
        self.assertTrue(chosen.is_dir())

    def test_unavailable_folder_falls_back_and_answers_once(self):
        """Недоступную папку заменяем и объясняем — один раз на настройку."""
        bad = self.tmp / "Закрытая"
        bad.mkdir()
        kara = make_kara({"workdir": str(bad)})
        real = kara._workdir_problem

        def fake(directory):
            if str(directory) == str(bad):
                return "Windows не разрешает чтение или запись"
            return real(directory)

        kara._workdir_problem = fake
        chosen = kara._workdir()
        self.assertEqual(chosen.name, main_mod.SAVE_DIR_NAME, "не подменили недоступную папку")
        self.assertEqual(len(kara.notes), 1)
        self.assertIn("Windows не разрешает работу", kara.notes[0])
        kara._workdir()  # повторный вызов — из кэша
        self.assertEqual(len(kara.notes), 1, "в окно не должно лететь одно и то же")
        self.assertNotIn("Traceback", kara.notes[0])

    def test_file_instead_of_folder_is_replaced(self):
        """Путь занят файлом: папку не создать — берём папку Кары, не падаем."""
        fake_dir = self.tmp / "Не папка"
        fake_dir.write_text("я файл", encoding="utf-8")
        kara = make_kara({"workdir": str(fake_dir)})
        chosen = kara._workdir()
        self.assertTrue(chosen.is_dir())
        self.assertEqual(chosen.name, main_mod.SAVE_DIR_NAME)

    def test_change_of_setting_rechecks(self):
        """Смена настройки проверяется заново, а не берётся из кэша."""
        kara = make_kara({"workdir": str(Path.home())})
        first = kara._workdir()
        folder = self.tmp / "Новая"
        folder.mkdir()
        kara.settings["workdir"] = str(folder)
        self.assertEqual(kara._workdir().resolve(), folder.resolve())
        self.assertNotEqual(first.resolve(), folder.resolve())

    def test_probe_leaves_no_files_behind(self):
        folder = self.tmp / "Проба"
        folder.mkdir()
        kara = make_kara()
        self.assertEqual(kara._workdir_problem(folder), "")
        leftovers = list(folder.glob(main_mod.WORKDIR_PROBE_PREFIX + "*"))
        self.assertEqual(leftovers, [], "временный файл проверки обязан удаляться")

    def test_probe_does_not_touch_existing_files(self):
        folder = self.tmp / "Чужие файлы"
        folder.mkdir()
        keep = folder / "важное.txt"
        keep.write_text("не трогать", encoding="utf-8")
        make_kara()._workdir_problem(folder)
        self.assertEqual(keep.read_text(encoding="utf-8"), "не трогать")
        self.assertEqual([p.name for p in folder.iterdir()], ["важное.txt"])


class SettingsValidationTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Настройки: негодный путь не принимаем, хороший — сохраняем и читаем."""

    def test_root_problem_is_detected(self):
        home = Path.home()
        self.assertIn("корень профиля", config.workdir_root_problem(str(home)))
        self.assertIn("корень диска", config.workdir_root_problem(str(home.anchor)))
        self.assertIn("служебная папка", config.workdir_root_problem(str(paths.DATA_DIR)))
        self.assertEqual(config.workdir_root_problem(str(self.tmp)), "")
        self.assertEqual(config.workdir_root_problem(""), "")

    def test_apply_settings_rejects_bad_workdir(self):
        for bad in (str(Path.home()), str(Path.home().anchor), str(paths.DATA_DIR)):
            with self.subTest(bad=bad):
                merged, errors = config.apply_settings({"workdir": bad}, config.DEFAULTS)
                self.assertIn("workdir", errors)
                self.assertEqual(merged["workdir"], config.DEFAULTS["workdir"])

    def test_apply_settings_accepts_good_workdir(self):
        folder = self.tmp / "Документы Кары"
        merged, errors = config.apply_settings({"workdir": str(folder)})
        self.assertNotIn("workdir", errors)
        self.assertEqual(merged["workdir"], str(folder))

    def test_workdir_survives_save_and_load(self):
        folder = self.tmp / "Рабочая"
        folder.mkdir()
        merged, errors = config.apply_settings({"workdir": str(folder)}, config.DEFAULTS)
        self.assertEqual(errors, {})
        config.save_settings(merged)
        self.assertEqual(config.load_settings()["workdir"], str(folder))

    def test_garbage_in_file_does_not_break_load(self):
        (self.data / "settings.json").write_text(
            json.dumps({"workdir": str(Path.home()), "tts_volume": 0.5}), encoding="utf-8"
        )
        loaded = config.load_settings()
        self.assertEqual(loaded["workdir"], config.DEFAULTS["workdir"])
        self.assertEqual(loaded["tts_volume"], 0.5)


class SettingsUiTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Выбор папки человеком: сохраняется и сразу уходит инструментам."""

    def test_apply_workdir_saves_and_updates_dispatcher(self):
        folder = self.tmp / "Выбранная"
        folder.mkdir()
        kara = make_kara()
        dispatcher = mock.Mock()
        dispatcher.ctx = mock.Mock()
        dispatcher.ctx.workdir = None
        kara._dispatcher = dispatcher
        actual = settings_ui.apply_workdir(kara, str(folder))
        self.assertEqual(Path(actual).resolve(), folder.resolve())
        self.assertEqual(kara.settings["workdir"], str(folder))
        self.assertEqual(dispatcher.ctx.workdir.resolve(), folder.resolve())
        self.assertEqual(config.load_settings()["workdir"], str(folder))

    def test_apply_workdir_default_resets_setting(self):
        kara = make_kara({"workdir": str(self.tmp / "Старая")})
        actual = settings_ui.apply_workdir(kara, "")
        self.assertEqual(kara.settings["workdir"], "")
        self.assertEqual(Path(actual).name, main_mod.SAVE_DIR_NAME)
        self.assertEqual(config.load_settings()["workdir"], "")

    def test_apply_workdir_does_not_touch_old_folder(self):
        """Смена папки ничего не переносит и не удаляет."""
        old = self.tmp / "Старая"
        old.mkdir()
        keep = old / "файл.txt"
        keep.write_text("остаётся", encoding="utf-8")
        kara = make_kara({"workdir": str(old)})
        new = self.tmp / "Новая"
        new.mkdir()
        settings_ui.apply_workdir(kara, str(new))
        self.assertTrue(keep.exists(), "старую папку трогать нельзя")
        self.assertEqual(keep.read_text(encoding="utf-8"), "остаётся")

    def test_apply_workdir_replaces_bad_choice(self):
        kara = make_kara()
        actual = settings_ui.apply_workdir(kara, str(Path.home()))
        self.assertEqual(Path(actual).name, main_mod.SAVE_DIR_NAME)
        self.assertTrue(kara.notes, "о замене надо сказать в окне")

    def test_access_tab_has_folder_picker(self):
        import tkinter as tk

        kara = make_kara()
        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, None)
        except tk.TclError as e:  # нет дисплея — честно пропускаем
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        try:
            texts = self._widget_texts(root)
        finally:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
        self.assertIn("Рабочая папка:", texts)
        self.assertIn("Выбрать…", texts)
        self.assertIn("По умолчанию", texts)

    def _widget_texts(self, widget) -> list:
        found = []
        try:
            text = widget.cget("text")
        except Exception:  # noqa: BLE001
            text = ""
        if text:
            found.append(str(text))
        for child in widget.winfo_children():
            found.extend(self._widget_texts(child))
        return found


class CommandErrorTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Человеческие ошибки вместо системных и целая починка PowerShell."""

    def _run(self, command, workdir=None):
        ctx = ToolContext(workdir=workdir or self.tmp, mode=MODE_SANDBOX)
        return builtin.run_command({"command": command}, ctx)

    def test_powershell_variable_and_cmdlet_still_work(self):
        """Регресс: «$» и командлеты обязаны доходить до PowerShell целиком."""
        out = self._run("$v = Get-Date; $v")
        self.assertNotIn("Отказано в доступе", out)
        self.assertRegex(out, r"\d{2}:\d{2}", "командлет не выполнился: %r" % out)

    def test_powershell_marker_detection(self):
        self.assertTrue(builtin._looks_like_powershell("$v = Get-Date; $v"))
        self.assertTrue(builtin._looks_like_powershell("Get-ChildItem"))
        self.assertFalse(builtin._looks_like_powershell("dir"))

    def test_powershell_command_is_one_argument(self):
        """Строка с «$» уходит ОДНИМ аргументом -Command (её не портит cmd)."""
        with mock.patch.object(builtin.subprocess, "Popen") as popen:
            builtin._launch_command("$v = Get-Date; $v", str(self.tmp))
        argv = popen.call_args[0][0]
        self.assertIsInstance(argv, list)
        self.assertIn("-Command", argv)
        self.assertEqual(argv[-1], "$v = Get-Date; $v")

    def test_plain_command_still_goes_through_shell(self):
        with mock.patch.object(builtin.subprocess, "Popen") as popen:
            builtin._launch_command("dir", str(self.tmp))
        self.assertTrue(popen.call_args[1].get("shell"), "обычная команда — через shell")

    def test_denied_stderr_becomes_hint(self):
        out = self._run('echo WinError 5: Отказано в доступе 1>&2')
        self.assertIn("Смените папку", out)
        self.assertNotIn("WinError", out, "системный текст показывать не нужно")
        self.assertNotIn("Отказано в доступе", out)

    def test_permission_error_on_launch_becomes_hint(self):
        def boom(command, workdir):
            raise PermissionError(13, "Access is denied")

        with mock.patch.object(builtin, "_launch_command", boom):
            with self.assertRaises(builtin.ToolError) as ctx:
                self._run("dir")
        text = str(ctx.exception)
        self.assertIn("Смените папку", text)
        self.assertNotIn("WinError", text)
        self.assertNotIn("Traceback", text)

    def test_other_launch_error_stays_short(self):
        def boom(command, workdir):
            raise OSError(2, "что-то другое")

        with mock.patch.object(builtin, "_launch_command", boom):
            with self.assertRaises(builtin.ToolError) as ctx:
                self._run("dir")
        text = str(ctx.exception)
        self.assertNotIn("Traceback", text)
        self.assertIn("Не удалось запустить команду", text)

    def test_denied_hint_mentions_settings(self):
        hint = builtin._denied_hint(r"C:\Users\Пользователь")
        self.assertIn("Настройки", hint)
        self.assertIn("Доступ", hint)
        self.assertIn(r"C:\Users\Пользователь", hint)

    def test_command_runs_in_workdir(self):
        """Команда по-прежнему выполняется именно в рабочей папке."""
        marker = self.tmp / "маркер.txt"
        marker.write_text("тут", encoding="utf-8")
        out = self._run("dir")
        self.assertIn("маркер.txt", out)


class PowerShellChoiceTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Команды идут через pwsh 7, если он есть: в 5.1 нет -Parallel."""

    def test_prefers_pwsh_when_available(self):
        fake = str(self.tmp / "pwsh.exe")

        def which(name):
            return fake if name == "pwsh" else None

        with mock.patch.object(builtin.shutil, "which", which):
            self.assertEqual(builtin._powershell_exe(), fake)
            with mock.patch.object(builtin.subprocess, "Popen") as popen:
                builtin._launch_command("$v = 1; $v", str(self.tmp))
        self.assertEqual(popen.call_args[0][0][0], fake, "команда должна идти через pwsh")

    def test_falls_back_to_windows_powershell(self):
        legacy = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

        def which(name):
            return legacy if name == "powershell" else None

        with mock.patch.object(builtin.shutil, "which", which), mock.patch.object(
            builtin, "PWSH_KNOWN_PATHS", ()
        ):
            self.assertEqual(builtin._powershell_exe(), legacy)
            with mock.patch.object(builtin.subprocess, "Popen") as popen:
                builtin._launch_command("$v = 1; $v", str(self.tmp))
        self.assertEqual(popen.call_args[0][0][0], legacy)

    def test_known_install_path_is_used_without_path(self):
        fake = self.tmp / "pwsh.exe"
        fake.write_text("", encoding="utf-8")
        with mock.patch.object(builtin.shutil, "which", lambda name: None), mock.patch.object(
            builtin, "PWSH_KNOWN_PATHS", (str(fake),)
        ):
            self.assertEqual(builtin._powershell_exe(), str(fake))

    def test_model_written_powershell_is_rewritten_to_pwsh(self):
        exe = r"C:\Program Files\PowerShell\7\pwsh.exe"
        self.assertTrue(
            builtin._rewrite_powershell_head('powershell -File "x.ps1"', exe).startswith(
                '"%s"' % exe
            )
        )
        self.assertEqual(
            builtin._rewrite_powershell_head('powershell.exe -Command "1"', exe),
            '"%s" -Command "1"' % exe,
        )

    def test_explicit_path_is_not_rewritten(self):
        legacy = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -File x.ps1"
        self.assertEqual(
            builtin._rewrite_powershell_head(legacy, r"C:\Program Files\PowerShell\7\pwsh.exe"),
            legacy,
        )
        self.assertEqual(
            builtin._rewrite_powershell_head("pwsh -File x.ps1", r"C:\pwsh.exe"),
            "pwsh -File x.ps1",
        )

    def test_workdir_is_set_for_every_launch_branch(self):
        for command in ("$v = 1; $v", 'powershell -File "x.ps1"', "dir"):
            with self.subTest(command=command):
                with mock.patch.object(builtin.subprocess, "Popen") as popen:
                    builtin._launch_command(command, str(self.tmp))
                self.assertEqual(str(popen.call_args[1].get("cwd")), str(self.tmp))


class ProcessCwdTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """cwd процесса ядра: рабочая папка при старте и при смене."""

    def test_chdir_on_start_and_on_change(self):
        first = self.tmp / "Первая"
        second = self.tmp / "Вторая"
        first.mkdir()
        second.mkdir()
        kara = make_kara({"workdir": str(first)})
        calls = []
        with mock.patch.object(main_mod.os, "chdir", lambda path: calls.append(path)):
            self.assertEqual(kara._workdir().resolve(), first.resolve())
            self.assertEqual(len(calls), 1, "cwd не выставлен при старте")
            self.assertEqual(Path(calls[0]).resolve(), first.resolve())
            kara.settings["workdir"] = str(second)
            self.assertEqual(kara._workdir().resolve(), second.resolve())
        self.assertEqual(len(calls), 2, "cwd не выставлен при смене папки")
        self.assertEqual(Path(calls[1]).resolve(), second.resolve())

    def test_chdir_failure_does_not_break_workdir(self):
        folder = self.tmp / "Папка"
        folder.mkdir()
        kara = make_kara({"workdir": str(folder)})

        def boom(path):
            raise OSError(13, "нельзя")

        with mock.patch.object(main_mod.os, "chdir", boom):
            self.assertEqual(kara._workdir().resolve(), folder.resolve())

    def test_defaults_never_include_profile_root(self):
        kara = make_kara()
        home = Path.home().resolve()
        for candidate in kara._default_workdirs():
            self.assertNotEqual(candidate.resolve(), home)
            self.assertEqual(candidate.name, main_mod.SAVE_DIR_NAME)


class GuessedPathTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Кара не должна выдумывать путь профиля (живая жалоба владельца)."""

    def setUp(self):
        super().setUp()
        self.work = self.tmp / "Рабочая"
        self.work.mkdir()
        self.ctx = ToolContext(workdir=self.work, mode=MODE_SANDBOX)
        self.guessed = r"C:\Users\Пользователь\Documents\Kara\проверка-диалога.txt"

    def test_guessed_profile_with_kara_tail_goes_to_workdir(self):
        path = builtin.resolve_in_workdir(self.guessed, self.ctx)
        self.assertEqual(path, self.work / "проверка-диалога.txt")
        self.assertTrue(str(path).startswith(str(self.work)), "вышли за рабочую папку")

    def test_write_file_lands_in_workdir(self):
        out = builtin.write_file({"path": self.guessed, "content": "тест"}, self.ctx)
        written = self.work / "проверка-диалога.txt"
        self.assertTrue(written.exists(), out)
        self.assertEqual(written.read_text(encoding="utf-8"), "тест")
        self.assertIn(str(written), out, "модель должна увидеть настоящий путь")

    def test_read_file_uses_workdir_after_substitution(self):
        (self.work / "заметка.txt").write_text("привет", encoding="utf-8")
        guessed = r"C:\Users\Пользователь\Documents\Кара\заметка.txt"
        self.assertIn("привет", builtin.read_file({"path": guessed}, self.ctx))

    def test_list_dir_uses_workdir_after_substitution(self):
        (self.work / "файл.txt").write_text("x", encoding="utf-8")
        guessed = r"C:\Users\Пользователь\Documents\Kara"
        out = builtin.list_dir({"path": guessed}, self.ctx)
        self.assertIn("файл.txt", out)

    def test_foreign_profile_without_tail_is_refused_humanly(self):
        for path in (
            r"C:\Users\Пользователь\секрет.txt",
            r"C:\Users\User\Documents\отчёт.docx",
        ):
            with self.subTest(path=path):
                with self.assertRaises(builtin.ToolError) as ctx:
                    builtin.resolve_in_workdir(path, self.ctx)
                text = str(ctx.exception)
                self.assertIn("Такой папки нет", text)
                self.assertIn(str(self.work), text)
                self.assertNotIn("WinError", text)
                self.assertNotIn("Traceback", text)

    def test_own_profile_path_is_not_rewritten(self):
        own = str(Path.home() / "Documents" / "нет-такого-файла.txt")
        fixed, note = builtin.fix_guessed_path(own, self.work)
        self.assertIsNone(fixed)
        self.assertEqual(note, "", "свой профиль — не выдумка")

    def test_existing_guessed_folder_is_not_rewritten(self):
        """Если папка реально есть, путь не подменяем (его назвали осознанно)."""
        real = self.tmp / "Другой профиль"
        real.mkdir()
        (real / "файл.txt").write_text("тут", encoding="utf-8")
        out = builtin.read_file({"path": str(real / "файл.txt")}, self.ctx)
        self.assertIn("тут", out)

    def test_documents_refuse_and_map_too(self):
        """То же правило для документов: read_document и компания."""
        kara = make_kara({"workdir": str(self.work)})
        name = "доклад.docx"
        (self.work / name).write_bytes(b"PK\x03\x04")
        mapped, err = kara._resolve_file(
            r"C:\Users\Пользователь\Documents\Kara\%s" % name, main_mod.DOCX_EXTS
        )
        self.assertEqual(err, "")
        self.assertEqual(mapped, self.work / name)
        missing, err = kara._resolve_file(
            r"C:\Users\Пользователь\Documents\Kara\нет.docx", main_mod.DOCX_EXTS
        )
        self.assertIsNone(missing)
        self.assertIn("Такой папки нет", err)
        self.assertNotIn("WinError", err)
        refused, err = kara._resolve_file(
            r"C:\Users\Пользователь\секрет.docx", main_mod.DOCX_EXTS
        )
        self.assertIsNone(refused)
        self.assertIn("Такой папки нет", err)

    def test_dispatcher_maps_guessed_path_even_in_sandbox(self):
        """Правило работает на уровне диспетчера — во всех режимах."""
        from core.tools.dispatch import Dispatcher
        from core.tools.registry import MODE_SANDBOX

        builtin.register_builtin()
        ctx = ToolContext(
            workdir=self.work, mode=MODE_SANDBOX, allow_outside=False, confirm=lambda *a: True
        )
        dispatcher = Dispatcher(ctx)
        result = dispatcher.run("write_file", {"path": self.guessed, "content": "тест"})
        self.assertTrue((self.work / "проверка-диалога.txt").exists(), result)
        self.assertIn(str(self.work), result, "модель должна увидеть настоящий путь")

    def test_dispatcher_refuses_foreign_profile_humanly(self):
        from core.tools.dispatch import Dispatcher
        from core.tools.registry import MODE_SANDBOX

        builtin.register_builtin()
        ctx = ToolContext(
            workdir=self.work, mode=MODE_SANDBOX, allow_outside=False, confirm=lambda *a: True
        )
        dispatcher = Dispatcher(ctx)
        result = dispatcher.run("read_file", {"path": r"C:\Users\Пользователь\секрет.txt"})
        self.assertIn("Такой папки нет", result)
        self.assertIn(str(self.work), result)
        self.assertNotIn("WinError", result)
        self.assertNotIn("Traceback", result)

    def test_prompt_reports_real_workdir(self):
        from core import llm as llm_mod

        kara = make_kara({"workdir": str(self.work)})
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = None
        llm.speaker_provider = None
        llm.workdir_provider = kara._workdir_text
        prompt = llm._system_prompt()
        self.assertIn("Твоя рабочая папка: %s" % self.work, prompt)
        self.assertEqual(prompt.count("## Твоя рабочая папка"), 1)
        self.assertIn("называй просто имя файла", prompt)
        self.assertIn("только если человек сам его назвал", prompt)
        self.assertIn(r"C:\Users\<имя>\…", prompt, "нет запрета угадывать профиль")

    def test_prompt_without_provider_has_no_block(self):
        from core import llm as llm_mod

        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = None
        llm.speaker_provider = None
        llm.workdir_provider = None
        prompt = llm._system_prompt()
        self.assertNotIn("## Твоя рабочая папка", prompt)


class FreeReadTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """task-71: чтение свободно везде, запись — по подтверждению."""

    def setUp(self):
        super().setUp()
        from core.tools import builtin as builtin_mod

        builtin_mod.register_builtin()
        self.work = self.tmp / "Рабочая"
        self.outside = self.tmp / "Снаружи"
        self.work.mkdir()
        self.outside.mkdir()
        (self.outside / "данные.txt").write_text("снаружи", encoding="utf-8")

    def _dispatcher(self, confirm=None, mode=None, allow_outside=False):
        from core.tools.dispatch import Dispatcher
        from core.tools.registry import MODE_SANDBOX

        ctx = ToolContext(
            workdir=self.work,
            mode=mode or MODE_SANDBOX,
            confirm=confirm or (lambda text, kind: False),
            allow_outside=allow_outside,
        )
        return Dispatcher(ctx)

    def test_read_outside_workdir_is_allowed(self):
        result = self._dispatcher().run("read_file", {"path": str(self.outside / "данные.txt")})
        self.assertIn("снаружи", result)

    def test_list_dir_outside_workdir_is_allowed(self):
        result = self._dispatcher().run("list_dir", {"path": str(self.outside)})
        self.assertIn("данные.txt", result)

    def test_drive_root_listing_is_allowed(self):
        root = os.path.abspath(os.sep)
        result = self._dispatcher().run("list_dir", {"path": root})
        self.assertFalse(("вне рабочей" in result.lower()) or ("нельзя" in result.lower()),
                         "корень диска закрыт для чтения: %r" % result[:160])

    def test_write_outside_asks_and_refusal_keeps_file_away(self):
        outside_file = self.outside / "новый.txt"
        asked = []
        dispatcher = self._dispatcher(confirm=lambda text, kind: asked.append(kind) or False)
        result = dispatcher.run("write_file", {"path": str(outside_file), "content": "x"})
        self.assertTrue(asked, "запись вне папки прошла без вопроса")
        self.assertFalse(outside_file.exists(), result)
        self.assertIn("не подтвердил", result.lower())

    def test_write_outside_with_permission_works(self):
        outside_file = self.outside / "разрешённый.txt"
        dispatcher = self._dispatcher(confirm=lambda text, kind: True)
        dispatcher.run("write_file", {"path": str(outside_file), "content": "ок"})
        self.assertEqual(outside_file.read_text(encoding="utf-8"), "ок")

    def test_write_inside_has_no_question(self):
        asked = []
        dispatcher = self._dispatcher(confirm=lambda text, kind: asked.append(kind) or True)
        dispatcher.run("write_file", {"path": "внутри.txt", "content": "x"})
        self.assertEqual(asked, [], "лишний вопрос внутри рабочей папки")
        self.assertTrue((self.work / "внутри.txt").exists())

    def test_write_to_system_place_refused_humanly(self):
        dispatcher = self._dispatcher(confirm=lambda text, kind: True)
        result = dispatcher.run("write_file", {"path": r"C:\Windows\kara.txt", "content": "x"})
        self.assertIn("системное место", result.lower())
        self.assertNotIn("WinError", result)
        self.assertNotIn("Traceback", result)

    def test_write_to_drive_root_refused(self):
        dispatcher = self._dispatcher(confirm=lambda text, kind: True)
        result = dispatcher.run("write_file", {"path": "C:\\kara.txt", "content": "x"})
        self.assertIn("системное место", result.lower())

    def test_read_mode_forbids_writes_anywhere(self):
        from core.tools.registry import MODE_READ

        dispatcher = self._dispatcher(confirm=lambda text, kind: True, mode=MODE_READ)
        result = dispatcher.run("write_file", {"path": "внутри.txt", "content": "x"})
        self.assertFalse((self.work / "внутри.txt").exists(), result)

    def test_devices_and_kara_files_are_never_opened(self):
        dispatcher = self._dispatcher()
        for path in (r"\\.\PhysicalDrive0", "NUL"):
            with self.subTest(path=path):
                result = dispatcher.run("read_file", {"path": path})
                self.assertTrue(
                    any(word in result.lower() for word in ("устройств", "нельзя", "закрыт", "не читается")),
                    result[:160],
                )
        memory = Path(paths.DATA_DIR) / "memory.md"
        result = dispatcher.run("read_file", {"path": str(memory)})
        self.assertTrue(
            any(word in result.lower() for word in ("служебн", "не читается", "нельзя")),
            result[:160],
        )

    def test_modes_tell_about_writing(self):
        from core.tools.registry import MODE_READ, MODE_SANDBOX, MODE_TITLES, MODE_WORKDIR

        self.assertIn("чтени", MODE_TITLES[MODE_READ].lower())
        self.assertIn("запис", MODE_TITLES[MODE_SANDBOX].lower())
        self.assertIn("запис", MODE_TITLES[MODE_WORKDIR].lower())

    def test_prompt_tells_about_free_reading_and_find(self):
        from core import llm as llm_mod

        kara = make_kara({"workdir": str(self.work)})
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = None
        llm.speaker_provider = None
        llm.workdir_provider = kara._workdir_text
        prompt = llm._system_prompt()
        self.assertIn("Читать и искать можно где угодно", prompt)
        self.assertIn("find_files", prompt)
        self.assertIn("только после разрешения человека", prompt)


class FindFilesTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """task-71: поиск по имени и маске без чтения содержимого."""

    def setUp(self):
        super().setUp()
        from core.tools import builtin as builtin_mod

        builtin_mod.register_builtin()
        self.work = self.tmp / "Рабочая"
        self.work.mkdir()
        self.ctx = ToolContext(workdir=self.work, mode=MODE_SANDBOX)
        (self.work / "папка-раз").mkdir()
        (self.work / "папка-два").mkdir()
        (self.work / "папка-раз" / "Tanki.exe").write_text("СОДЕРЖИМОЕ-МАРКЕР", encoding="utf-8")
        (self.work / "папка-два" / "Tanki.exe").write_text("другое", encoding="utf-8")
        (self.work / "отчёт.pdf").write_text("pdf", encoding="utf-8")

    def test_finds_by_name_in_two_folders(self):
        result = builtin.find_files({"name": "Tanki.exe", "path": str(self.work)}, self.ctx)
        self.assertIn("папка-раз", result)
        self.assertIn("папка-два", result)
        self.assertIn("Нашла по «Tanki.exe»: 2", result)

    def test_mask_search(self):
        result = builtin.find_files({"name": "*.pdf", "path": str(self.work)}, self.ctx)
        self.assertIn("отчёт.pdf", result)
        self.assertNotIn("Tanki.exe", result)

    def test_does_not_read_contents(self):
        result = builtin.find_files({"name": "Tanki", "path": str(self.work)}, self.ctx)
        self.assertNotIn("СОДЕРЖИМОЕ-МАРКЕР", result, "поиск прочитал содержимое файла")

    def test_limit_is_kept(self):
        for index in range(5):
            (self.work / ("файл-%d.txt" % index)).write_text("x", encoding="utf-8")
        result = builtin.find_files(
            {"name": "*.txt", "path": str(self.work), "limit": 2}, self.ctx
        )
        self.assertIn("Нашла по «*.txt»: 2", result)
        self.assertIn("уточни имя", result)

    def test_noisy_folders_are_skipped(self):
        noisy = self.work / "node_modules"
        noisy.mkdir()
        (noisy / "Tanki-hidden.exe").write_text("x", encoding="utf-8")
        result = builtin.find_files({"name": "Tanki-hidden", "path": str(self.work)}, self.ctx)
        self.assertIn("Ничего не нашла", result)

    def test_depth_limit(self):
        deep = self.work
        for index in range(4):
            deep = deep / ("уровень%d" % index)
            deep.mkdir()
        (deep / "глубокий.txt").write_text("x", encoding="utf-8")
        found = builtin.find_files(
            {"name": "глубокий.txt", "path": str(self.work), "max_depth": 8}, self.ctx
        )
        self.assertIn("глубокий.txt", found)
        shallow = builtin.find_files(
            {"name": "глубокий.txt", "path": str(self.work), "max_depth": 2}, self.ctx
        )
        self.assertIn("Ничего не нашла", shallow)

    def test_empty_name_is_rejected(self):
        with self.assertRaises(builtin.ToolError):
            builtin.find_files({"name": "  "}, self.ctx)

    def test_tool_is_registered_for_reading(self):
        from core.tools.registry import MODE_READ, REGISTRY

        spec = REGISTRY.get("find_files")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.mode, MODE_READ)
        self.assertIn("name", spec.parameters["properties"])


if __name__ == "__main__":
    unittest.main()
