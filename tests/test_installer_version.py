"""Контракт установщика (kara.iss + update_stop.ps1).

Пункт поручения 15.11.2026 про обновление поверх работающей Кары:
* версия читается из реестра (DisplayVersion); та же/новее — внятный отказ;
* перед обновлением процессы гасит helper, берущий ТОЛЬКО папку установки;
* %LOCALAPPDATA%\Kara, ключ DPAPI и стенд разработки не трогаются.
Синтаксис Pascal и PowerShell подтверждается компиляцией ISCC — здесь только
инварианты исходников.
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT

ISS = (PROJECT_ROOT / "installer" / "kara.iss").read_text(encoding="utf-8")
STOP = (PROJECT_ROOT / "installer" / "update_stop.ps1").read_text(encoding="utf-8")
BUILD = (PROJECT_ROOT / "build.ps1").read_text(encoding="utf-8")


class InstallerVersionTests(unittest.TestCase):
    def test_version_helpers_present(self):
        self.assertIn("function CompareVersions", ISS)
        self.assertIn("function GetInstalledVersion", ISS)
        self.assertIn("'DisplayVersion'", ISS)
        self.assertIn("function UninstallKey", ISS)

    def test_same_or_newer_refused(self):
        self.assertIn(
            "CompareVersions(Installed, '{#MyAppVersion}') >= 0", ISS,
            "нет сравнения версий перед установкой",
        )
        pos = ISS.index("не новее")
        tail = ISS[pos:pos + 300]
        self.assertIn("Result := False", tail, "отказ без остановки установки")
        self.assertIn("mbCriticalError", tail, "отказ без внятного сообщения")
        self.assertIn("Параметры → Приложения", tail)

    def test_update_stops_running_kara(self):
        self.assertIn("procedure StopInstalledKara", ISS)
        self.assertIn("StopInstalledKara();", ISS)
        self.assertIn("ExtractTemporaryFile('update_stop.ps1')", ISS)
        self.assertIn('Source: "update_stop.ps1"; DestDir: "{tmp}"; Flags: dontcopy', ISS)
        self.assertIn("-InstallDir", ISS)

    def test_fresh_install_has_no_check(self):
        """Без установленной версии проверка не мешает первой установке."""
        pos = ISS.index("function InitializeSetup")
        fn = ISS[pos:pos + 900]
        self.assertIn("Installed = ''", fn)

    def test_user_data_not_touched(self):
        lowered = ISS.lower()
        section = lowered[lowered.index("[uninstalldelete]"):lowered.index("[code]")]
        self.assertIn('name: "{app}"', section)
        self.assertNotIn("localappdata\\kara", section)
        # Секция удаления не содержит ничего, кроме папки установки: ключ
        # DPAPI (key.bin) и данные %LOCALAPPDATA%\Kara установщик не стирает.
        self.assertNotIn("key.bin", section)

    def test_version_still_single_sourced(self):
        self.assertRegex(BUILD, r'"/DMyAppVersion=\$version"')
        self.assertIn("ISCC", BUILD)


class StopHelperTests(unittest.TestCase):
    def test_only_install_dir_is_killed(self):
        self.assertIn("$exe.StartsWith($root)", STOP)
        self.assertIn("($root + '\\scripts\\')", STOP)
        self.assertIn("-InstallDir", STOP)

    def test_self_and_ancestors_protected(self):
        self.assertIn("Get-ProtectedPids", STOP)
        self.assertIn("$guard.ContainsKey", STOP)

    def test_empty_or_missing_dir_is_noop(self):
        self.assertIn("IsNullOrWhiteSpace($InstallDir)", STOP)
        self.assertIn("Test-Path -LiteralPath $root", STOP)

    def test_exit_codes(self):
        self.assertIn("exit 1", STOP)
        self.assertIn("exit 0", STOP)

    def test_no_user_data_paths(self):
        self.assertNotIn("$env:LOCALAPPDATA", STOP)
        self.assertNotIn("key.bin", STOP.lower())


if __name__ == "__main__":
    unittest.main()
