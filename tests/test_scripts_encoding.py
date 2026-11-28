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


def project_iss() -> list:
    """Сценарии Inno Setup поставки (стенд сборки не считаем).

    Пропуск считаем по ИМЕНАМ КАТАЛОГОВ, а не по подстроке пути: подстрока
    «install» из SKIP_PARTS иначе выкидывает и сам `installer\\kara.iss` —
    проверка становилась пустой и молча зелёной.
    """
    skip_dirs = {".venv", ".build-voice", ".godot", "stage", "dist", "install"}
    result = []
    for path in ROOT.rglob("*.iss"):
        if set(path.relative_to(ROOT).parts[:-1]) & skip_dirs:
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


class InstallerEncodingTests(unittest.TestCase):
    def test_installer_is_utf8_with_bom(self):
        r"""Сценарий Inno Setup — UTF-8 с BOM, иначе кириллица едет.

        Inno Setup 6 читает файл как UTF-8 только при наличии BOM; без него
        берётся системная ANSI-кодировка, и кириллица в подписях мастера и в
        сообщениях [Code] превращается в мусор. Ошибка тихая: сценарий
        компилируется и установка идёт, а человек видит кракозябры. Проверка
        появилась 23.11.2026, когда правка установщика срезала BOM.
        """
        broken = [
            path.name for path in project_iss()
            if not path.read_bytes().startswith(b"\xef\xbb\xbf")
        ]
        self.assertEqual(broken, [], "сценарии установщика без BOM: %s" % broken)

    def test_installer_exists_at_all(self):
        """Проверка выше бессмысленна, если сценарий переименовали."""
        self.assertTrue(project_iss(), "не нашла ни одного .iss в поставке")


class BrokenTextTests(unittest.TestCase):
    """В поставляемых текстах нет потерянных символов и двойного BOM.

    Живой случай 28.11.2026 (нашёл аудит): в `installer/kara.iss` на странице
    ввода ключа стояло «Введите ключ ??ручную» — два байта не пережили
    пересохранение файла; рядом в `build.ps1` в комментарии — «написаны на ??ём».
    Это U+FFFD, а не опечатка: знак потерян, и человек видит вопросительные ромбы
    в мастере установки.
    """

    def _texts(self) -> list:
        return sorted(set(project_ps1()) | set(project_iss()))

    def test_no_replacement_characters(self):
        broken = []
        for path in self._texts():
            text = path.read_bytes().decode("utf-8", errors="replace")
            if "\ufffd" not in text:
                continue
            line = next(
                (num for num, value in enumerate(text.splitlines(), 1) if "\ufffd" in value),
                0,
            )
            broken.append("%s:%d" % (path.name, line))
        self.assertEqual(broken, [], "битые символы (U+FFFD) в текстах: %s" % broken)

    def test_no_double_bom(self):
        """Второй BOM ломает разбор: PowerShell 5.1 падает на build.ps1.

        Проверка появилась после починки 28.11.2026: скрипт правки текста дописал
        BOM файлу, у которого он уже был, и PowerShell 5.1 перестал разбирать
        `build.ps1` («The assignment expression is not valid»).
        """
        broken = [
            path.name
            for path in self._texts()
            if path.read_bytes().startswith(b"\xef\xbb\xbf\xef\xbb\xbf")
        ]
        self.assertEqual(broken, [], "файлы с двойным BOM: %s" % broken)


if __name__ == "__main__":
    unittest.main()
