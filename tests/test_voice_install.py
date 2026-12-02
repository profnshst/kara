# -*- coding: utf-8 -*-
"""Установка локального голоса «из коробки»: uv едет вместе с Карой.

Живая жалоба владельца 02.12.2026: у людей локальный голос не поднимался —
«нет компонентов Python». Причина: у комплектного Python Кары вырезан модуль
venv (проверено: `python -m venv` → «No module named venv»), поэтому на машине
без своего Python установка падала. Теперь в поставку идёт uv: он сам скачивает
нужный CPython 3.12, создаёт окружение и ставит пакеты.
"""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class VoiceInstallUvTests(unittest.TestCase):
    def read(self, rel: str) -> str:
        return (ROOT / rel).read_text(encoding="utf-8-sig")

    def test_install_script_accepts_uv_path(self):
        text = self.read("voice-local/install.ps1")
        self.assertIn("[string]$UvPath", text, "install.ps1 не принимает путь к uv")
        self.assertIn("venv --python 3.12 --seed", text, "окружение создаётся не через uv")
        self.assertIn(
            "pip install --python $script:VoicePython",
            text,
            "пакеты ставятся не через uv",
        )

    def test_install_script_works_without_own_python(self):
        """Нет Python на машине, но есть uv — установка обязана идти дальше."""
        text = self.read("voice-local/install.ps1")
        self.assertIn(
            "if (-not $python -and -not $script:Uv)",
            text,
            "нет ветки «uv вместо своего Python»: снова упадёт без Python",
        )
        self.assertIn("function Find-Uv", text, "нет поиска uv")
        self.assertIn("$script:Uv", text, "uv не запоминается в скрипте")

    def test_installer_passes_uv_path(self):
        text = self.read("installer/kara.iss")
        self.assertEqual(
            text.count('-UvPath ""{app}\\tools\\uv.exe""'),
            2,
            "обе ветки запуска (pwsh и powershell) должны передавать uv из поставки",
        )

    def test_build_stages_uv(self):
        text = self.read("build.ps1")
        self.assertIn("uv.exe", text, "сборка не кладёт uv в поставку")
        self.assertIn("tools", text, "нет папки tools в поставке")
        self.assertIn("uv-x86_64-pc-windows-msvc.zip", text, "нет запасного скачивания uv")

    def test_verify_stage_requires_uv(self):
        text = self.read("scripts/verify_stage.ps1")
        self.assertIn("tools\\uv.exe", text, "проверка стенда не требует uv")

    def test_install_script_keeps_bom(self):
        """BOM обязателен: PowerShell 5.1 без него читает кириллицу как cp1251."""
        raw = (ROOT / "voice-local" / "install.ps1").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "install.ps1 потерял BOM")


if __name__ == "__main__":
    unittest.main()
