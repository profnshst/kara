r"""Контракт установщика (kara.iss + update_stop.ps1).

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

    def test_stop_path_is_normalized(self):
        r"""InstallLocation приходит с обратным слэшем; в кавычках он ломает путь.

        Установка 21.11.2026 упала именно так: помощник получил путь с
        обрезанной кавычкой («...\Kara»), не нашёл папку и молча ничего не
        погасил — установщик не смог заменить работающий Kara.exe.
        """
        self.assertIn("function NormalizeDir", ISS)
        self.assertIn("AppDir := NormalizeDir(GetAppDir());", ISS)

    def test_fresh_install_has_no_check(self):
        """Без установленной версии проверка не мешает первой установке."""
        pos = ISS.index("function InitializeSetup")
        fn = ISS[pos:pos + 900]
        self.assertIn("Installed = ''", fn)

    def test_user_data_not_touched(self):
        # Секции ищем по строке-заголовку, а не по первому вхождению текста:
        # «[Code]» упоминается и в комментарии, и такое упоминание раньше
        # обрезало секцию удаления до пустой строки.
        start = re.search(r"(?m)^\[UninstallDelete\]\s*$", ISS)
        end = re.search(r"(?m)^\[Code\]\s*$", ISS)
        self.assertIsNotNone(start, "в установщике нет секции [UninstallDelete]")
        self.assertIsNotNone(end, "в установщике нет секции [Code]")
        section = ISS[start.end():end.start()].lower()
        self.assertIn('name: "{app}"', section)
        self.assertNotIn("localappdata\\kara", section)
        # Секция удаления не содержит ничего, кроме папки установки: ключ
        # DPAPI (key.bin) и данные %LOCALAPPDATA%\Kara установщик не стирает.
        self.assertNotIn("key.bin", section)

    def test_version_still_single_sourced(self):
        self.assertRegex(BUILD, r'"/DMyAppVersion=\$version"')
        self.assertIn("ISCC", BUILD)

    def test_build_stages_voice_references(self):
        r"""Эталоны голоса в git не хранятся — build.ps1 берёт их с машины сборки.

        Кара должна ставиться «из коробки»: без эталона клону нечего подражать,
        поэтому установщик обязан их принести. При этом в git записей нет
        (tests/test_voice_privacy.py), так что чистая копия репозитория берёт
        их из установленного компонента, а при -RequireVoiceTts требует.
        """
        self.assertIn("Kara\\voice-local\\voice", BUILD)
        self.assertIn("Эталонов голоса нет", BUILD)
        self.assertIn("$RequireVoiceTts", BUILD)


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

    def test_trailing_backslash_and_quote_normalized(self):
        r"""Путь из реестра с обратным слэшем на конце не должен обрезаться.

        В кавычках хвостовой "\" экранирует кавычку, и Windows передаёт путь
        без закрывающей кавычки — помощник молча выходит, ничего не погасив.
        """
        self.assertIn("$InstallDir.Trim().Trim('\"')", STOP)
        self.assertIn("$InstallDir.TrimEnd('\\')", STOP)

    def test_exit_codes(self):
        self.assertIn("exit 1", STOP)
        self.assertIn("exit 0", STOP)

    def test_no_user_data_paths(self):
        self.assertNotIn("$env:LOCALAPPDATA", STOP)
        self.assertNotIn("key.bin", STOP.lower())


class ModelChoiceTests(unittest.TestCase):
    """Модель по умолчанию: установщик, пример .env и код обязаны совпадать.

    22.11.2026 владелец вернул `deepseek/deepseek-v4.1-flash` вместо GPT-6 Luna:
    «из всех моделей, что были в основе Кары, DeepSeek был душевней». Claude
    Haiku 5.5 осталась кандидатом и запасной моделью. Правки только в
    установленном `.env` мало: `.env` генерирует Inno Setup, поэтому
    переустановка тихо вернула бы прежнюю модель. Отсюда проверка всех трёх
    мест разом — они не имеют права разойтись.
    """

    EXPECTED = "deepseek/deepseek-v4.1-flash"

    def model_from(self, text: str, pattern: str) -> str:
        found = re.search(pattern, text)
        self.assertIsNotNone(found, "не нашла модель по шаблону %r" % pattern)
        return found.group(1)

    def test_all_places_name_the_same_model(self):
        example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        config = (PROJECT_ROOT / "core" / "config.py").read_text(encoding="utf-8")
        models = {
            "installer": self.model_from(ISS, r"ZVENOAI_MODEL=([\w./-]+)"),
            ".env.example": self.model_from(example, r"ZVENOAI_MODEL=([\w./-]+)"),
            "config.py": self.model_from(
                config, r'ZVENOAI_MODEL = os\.getenv\("ZVENOAI_MODEL", "([\w./-]+)"\)'
            ),
        }
        self.assertEqual(
            set(models.values()), {self.EXPECTED},
            "модель разошлась по файлам: %s — переустановка вернёт другую" % models,
        )

    def test_installer_description_names_the_model(self):
        """В мастере установки модель названа — человек должен видеть, что ставит."""
        self.assertIn("нейросеть ZvenoAI", ISS)
        self.assertIn("DeepSeek", ISS)
        self.assertNotIn("OpenAI GPT", ISS)

    def test_fallback_model_is_named(self):
        """Запасная модель названа в примере и в коде — иначе она потеряется.

        Установщик кладёт её в .env только для НОВЫХ установок; у уже
        установленной Кары .env не перезаписывается, поэтому значение по
        умолчанию в коде — единственная гарантия, что запасная модель есть.
        """
        example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        config = (PROJECT_ROOT / "core" / "config.py").read_text(encoding="utf-8")
        self.assertIn(
            "ZVENOAI_MODEL_FALLBACK=anthropic/claude-haiku-5.5", example
        )
        self.assertIn(
            'ZVENOAI_MODEL_FALLBACK", "anthropic/claude-haiku-5.5"', config
        )


if __name__ == "__main__":
    unittest.main()
