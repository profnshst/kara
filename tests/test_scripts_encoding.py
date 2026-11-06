"""Кодировка и разбор скриптов поставки.

Проверка появилась после двух реальных случаев: .ps1 в UTF-8 без BOM читается
Windows PowerShell 5.1 как cp1251, кириллица в комментариях превращается в мусор
с кавычками, и скрипт вообще не разбирается (из-за этого молча не запускался
сторож ядра, а установленный лаунчер зависал). pwsh 7 тот же файл читает
нормально, поэтому проверять надо именно 5.1 — он есть и в Windows 10, и в 11,
и именно им запускаются наши скрипты.
"""

import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

ROOT = _kara_testbase.PROJECT_ROOT
SKIP_PARTS = (
    ".venv",
    # Окружение экспорта голосовой модели (torch + speechbrain): инструмент
    # сборочной машины, внутрь попадают чужие .ps1 из пакетов — проверять их BOM
    # смысла нет (каталог в .gitignore).
    ".build-voice",
    ".godot",
    "installer\\stage",
    "installer/stage",
    "dist",
    "install",
)


def project_ps1() -> list:
    result = []
    for path in ROOT.rglob("*.ps1"):
        text = str(path)
        if any(part in text for part in SKIP_PARTS):
            continue
        result.append(path)
    return sorted(result)


class ScriptEncodingTests(unittest.TestCase):
    def test_scripts_are_utf8_with_bom_and_crlf(self):
        """Все .ps1 — UTF-8 с BOM и CRLF.

        Без BOM PowerShell 5.1 читает файл как cp1251: кириллица в комментариях
        превращается в мусор, среди которого попадаются кавычки, и скрипт ломается.
        """
        broken = []
        for path in project_ps1():
            raw = path.read_bytes()
            if not raw.startswith(b"\xef\xbb\xbf"):
                broken.append("%s: нет BOM" % path.name)
                continue
            if b"\r\n" not in raw:
                broken.append("%s: нет CRLF" % path.name)
        self.assertEqual(broken, [], "скрипты с неверной кодировкой: %s" % broken)

    def test_scripts_parse_in_windows_powershell(self):
        """Скрипты обязаны разбираться тем PowerShell, которым их запускают."""
        failures = []
        for path in project_ps1():
            command = (
                "$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                "'%s',[ref]$null,[ref]$e); if($e){ $e | ForEach-Object { $_.Message } }" % path
            )
            try:
                done = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-Command", command],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except (OSError, subprocess.TimeoutExpired) as e:
                self.skipTest("PowerShell 5.1 недоступен: %s" % e.__class__.__name__)
            if done.returncode != 0 or (done.stdout or "").strip():
                failures.append("%s: %s" % (path.name, (done.stdout or done.stderr).strip()[:120]))
        self.assertEqual(failures, [], "скрипты не разбираются в PowerShell 5.1: %s" % failures)


if __name__ == "__main__":
    unittest.main()
