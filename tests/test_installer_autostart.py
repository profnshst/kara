r"""Автозапуск Кары обязан переживать переустановку.

Живая жалоба владельца 23.11.2026: «Кара не поднялась после старта компьютера».
Причина — переустановка 22.11.2026. Деинсталлятор удаляет значение Run
(RegDeleteValue плюс uninsdeletevalue), а новая установка создаёт его только
при отмеченном пункте autostart, который в мастере по умолчанию снят. Служба
голоса при этом поднималась — её запись в Run безусловная, — а ядро нет.

Схема: состояние автозапуска запоминается в маркере рядом с данными
пользователя (%LOCALAPPDATA%\Kara\autostart.state, папка переживает удаление),
и установка возвращает запись Run по маркеру. Маркер обновляет и само
приложение, когда владелец переключает галочку автозапуска.

Синтаксис Pascal подтверждается компиляцией ISCC при сборке — здесь только
инварианты исходников.
"""

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT, KaraTestCase  # noqa: E402

ISS = (PROJECT_ROOT / "installer" / "kara.iss").read_text(encoding="utf-8")
TRAY = (PROJECT_ROOT / "core" / "tray.py").read_text(encoding="utf-8")

RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _between(start_marker: str, stop_marker: str) -> str:
    """Кусок [Code] от одного объявления до другого (без регулярных выражений)."""
    start = ISS.index(start_marker)
    stop = ISS.index(stop_marker, start)
    return ISS[start:stop]


class InstallerAutostartSourceTests(unittest.TestCase):
    """Исходники установщика: маркер пишет удаление, читает установка."""

    def test_run_key_and_marker_are_single_sourced(self):
        self.assertIn("RunKeyPath = '%s'" % RUN_SUBKEY, ISS)
        self.assertIn("AutostartMarkerName = 'autostart.state'", ISS)

    def test_uninstall_remembers_before_deleting_value(self):
        body = _between("procedure CurUninstallStepChanged", "function ExecPowerShell")
        self.assertIn("usUninstall", body, "маркер пишется не на шаге удаления")
        self.assertIn("RememberAutostart();", body)
        self.assertIn("RegDeleteValue", body)
        self.assertLess(
            body.index("RememberAutostart();"),
            body.index("RegDeleteValue"),
            "значение Run удаляется раньше, чем запоминается автозапуск",
        )

    def test_install_restores_run_value(self):
        body = _between("procedure CurStepChanged", "procedure CurUninstallStepChanged")
        self.assertIn("ssPostInstall", body)
        self.assertIn("ApplyAutostart();", body)

    def test_declined_checkbox_is_respected(self):
        """Явно снятая галочка не должна включать автозапуск обратно.

        Пункт мастера по умолчанию СНЯТ, поэтому «снята» сама по себе ничего не
        значит — иначе переустановка снова теряла бы автозапуск (жалоба 23.11).
        Но если владелец трогал именно эту строку и оставил её снятой, его выбор
        уважаем: запись Run не возвращаем, а маркер стираем.
        """
        body = _between("procedure ApplyAutostart", "procedure InitializeWizard")
        self.assertIn("AutostartTouched", body)
        self.assertIn("WizardIsTaskSelected('autostart')", body)
        self.assertIn("RegDeleteValue", body)
        self.assertIn("DeleteFile(AutostartMarkerPath())", body)

    def test_silent_install_uses_the_marker(self):
        """Тихая установка (/VERYSILENT): выбора в мастере нет — решает маркер."""
        body = _between("procedure ApplyAutostart", "procedure InitializeWizard")
        self.assertIn("WizardSilent()", body)

    def test_marker_makes_the_checkbox_visible(self):
        """Маркер отмечает пункт в мастере: владелец видит, что автозапуск вернётся."""
        body = _between("procedure InitializeWizard", "procedure CurPageChanged")
        self.assertIn("AutostartMarkerPath()", body)
        self.assertIn("WizardForm.TasksList.Checked[AutostartIndex] := True", body)
        self.assertIn("OnClickCheck := @AutostartTaskClicked", body)

    def test_marker_path_is_app_data_dir(self):
        self.assertIn("procedure RememberAutostart", ISS)
        self.assertIn("procedure RestoreAutostart", ISS)
        self.assertIn(
            "ExpandConstant('{localappdata}\\Kara\\' + AutostartMarkerName)", ISS,
            "маркер пишется не в каталог данных Кары",
        )

    def test_marker_name_matches_the_application(self):
        """Имя маркера у установщика и у приложения обязано совпадать.

        Разойдутся — и приложение будет считать автозапуск выключенным, а
        установщик вернёт его из маркера; либо наоборот, и выбор владельца
        потеряется молча.
        """
        in_iss = re.search(r"AutostartMarkerName\s*=\s*'([^']+)'", ISS)
        in_app = re.search(r'AUTOSTART_MARKER\s*=\s*"([^"]+)"', TRAY)
        self.assertIsNotNone(in_iss, "в установщике нет имени маркера")
        self.assertIsNotNone(in_app, "в core/tray.py нет AUTOSTART_MARKER")
        self.assertEqual(in_iss.group(1), in_app.group(1))
        self.assertIn("paths.resolve(AUTOSTART_MARKER)", TRAY)

    def test_restored_command_matches_the_registry_task(self):
        """Команда автозапуска одна: её пишут и задача мастера, и [Code]."""
        registry_line = next(
            line for line in ISS.splitlines()
            if line.startswith("Root: HKCU") and 'ValueName: "{#MyAppName}"' in line
        )
        code = _between("function AutostartCommand", "function AutostartMarkerPath")
        for fragment in ("wscript.exe //B //Nologo", "scripts\\kara_launch.vbs", "scripts\\start_kara.ps1"):
            self.assertIn(fragment, registry_line, "задача autostart пишет другую команду")
            self.assertIn(fragment, code, "восстановление пишет другую команду")

    def test_autostart_task_still_opt_in(self):
        """Пункт мастера остаётся необязательным: схема маркера его не заменяет."""
        self.assertIn('Name: "autostart"', ISS)
        self.assertIn('Flags: unchecked', ISS)


class AutostartMarkerTests(KaraTestCase, unittest.TestCase):
    """Приложение синхронизирует маркер, не трогая настоящий реестр."""

    def test_toggle_writes_and_removes_marker(self):
        from core import tray

        with mock.patch.object(tray, "winreg"):
            tray.set_autostart(True)
        self.assertTrue(tray.autostart_marker_path().is_file(), "маркер не записан")

        with mock.patch.object(tray, "winreg"):
            tray.set_autostart(False)
        self.assertFalse(tray.autostart_marker_path().exists(), "маркер не удалён")

    def test_marker_lives_in_data_dir(self):
        from core import paths, tray

        self.assertEqual(
            tray.autostart_marker_path(),
            Path(paths.DATA_DIR) / "autostart.state",
        )

    def test_marker_failure_does_not_break_toggle(self):
        """Маркер — подсказка установщику, а не сама настройка: реестр важнее."""
        from core import tray

        registry = mock.MagicMock()
        with mock.patch.object(tray, "winreg", registry), \
                mock.patch.object(tray, "autostart_command", return_value="cmd"), \
                mock.patch.object(tray, "autostart_marker_path", side_effect=OSError("нет места")):
            tray.set_autostart(True)  # не должно бросить

        registry.SetValueEx.assert_called_once()

    def test_registry_failure_keeps_marker_untouched(self):
        """Не смогли записать в реестр — маркер не трогаем: он про прежнее состояние."""
        from core import tray

        registry = mock.MagicMock()
        registry.OpenKey.side_effect = OSError("нет доступа")
        with mock.patch.object(tray, "winreg", registry):
            tray.set_autostart(True)
        self.assertFalse(tray.autostart_marker_path().exists())


if __name__ == "__main__":
    unittest.main()
