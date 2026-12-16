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
        # Якорь — сам диалог мастера: фраза «не новее» есть и в
        # строке журнала для тихого режима, а она идёт раньше по файлу.
        pos = ISS.index("MsgBox(")
        tail = ISS[pos:pos + 360]
        self.assertIn("Result := False", tail, "отказ без остановки установки")
        self.assertIn("mbCriticalError", tail, "отказ без внятного сообщения")
        #: 16.12.2026: текст уехал в [CustomMessages] (двуязычный установщик),
        #: поэтому сам диалог ссылается на AlreadyInstalled, а фраза — в файле.
        self.assertIn("CustomMessage('AlreadyInstalled')", tail)
        self.assertIn("Параметры → Приложения", ISS)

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
        self.assertIn("$exe.StartsWith($needle)", STOP)
        self.assertIn("$needle + '\\scripts\\'", STOP)
        self.assertIn("-InstallDir", STOP)

    def test_self_and_ancestors_protected(self):
        self.assertIn("Get-ProtectedPids", STOP)
        self.assertIn("$guard.ContainsKey", STOP)

    def test_empty_or_missing_dir_is_noop(self):
        self.assertIn("IsNullOrWhiteSpace($root)", STOP)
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

    def test_does_not_touch_owner_data(self):
        """Данные владельца помощник не читает и не удаляет.

        Он трогает ровно две вещи: процессы из папки установки и службу
        локального голоса (её каталог и метку voice.state рядом с данными).
        Ни память, ни история, ни настройки, ни ключ, ни профили голоса здесь не
        упоминаются: иначе обновление могло бы унести данные владельца.
        """
        for name in ("memory.md", "history.json", "settings.json", "remembrance", "soul.md"):
            self.assertNotIn(name, STOP)
        self.assertNotIn("key.bin", STOP.lower())
        self.assertNotIn("Remove-Item -Recurse", STOP)
        self.assertIn("voice.state", STOP)

    def test_voice_service_is_restarted_after_update(self):
        """Служба локального голоса гасится перед копированием и поднимается после.

        Без этого обновление заменяло файлы на диске, а работающий процесс жил
        СТАРЫМ кодом до выхода из системы, и файлы могли быть заняты.
        """
        self.assertIn("Stop-All $voiceRoot $true", STOP)
        self.assertIn("Set-Content -LiteralPath $voiceState", STOP)
        self.assertIn("RestartVoiceService", ISS)
        self.assertIn("voice.state", ISS)

    def test_voice_marker_is_cleared_only_after_the_service_answers(self):
        """Метку voice.state снимаем ТОЛЬКО когда служба ответила.

        Живой случай 28.11.2026 (жалоба владельца «отвечает голосом от виндовс»):
        метку стирали сразу после запуска запускалки, а та поднимает службу с
        задержкой 30 с. Подъём не удался — метки уже нет, и клон молчал до входа
        в Windows. Теперь установщик спрашивает /health и ждёт ответа.
        """
        self.assertIn("VoiceServiceAnswers", ISS)
        self.assertIn("http://127.0.0.1:8756/health", ISS)
        self.assertIn("Sleep(3000)", ISS, "ожидание ответа службы пропало")
        self.assertGreater(
            ISS.index("DeleteFile(State)"),
            ISS.index("if Result then"),
            "метку снимают до проверки, что служба ответила",
        )
        self.assertIn("метку ОСТАВЛЯЮ", ISS, "в неудаче метка должна оставаться")

    def test_voice_restart_does_not_wait_30_seconds(self):
        """При обновлении службу поднимает start.ps1, а не запускалка для входа.

        Запускалка нарочно спит 30 с (чтобы не толкаться с системой при входе) —
        в установке эта задержка только удлиняет молчание клона.
        """
        body = ISS.split("function RestartVoiceService", 1)[1].split(
            "procedure InitializeWizard", 1
        )[0]
        starter = body.split("Starter := ExpandConstant", 1)[1]
        self.assertIn("start.ps1", starter.split(";", 1)[0])
        self.assertLess(
            body.index(r"voice-local\start.ps1"),
            body.index("voice_launch.vbs"),
            "start.ps1 должен проверяться раньше запускалки",
        )


class StagePayloadTests(unittest.TestCase):
    def test_avatar_model_is_not_copied_as_files(self):
        """Модель аватара едет только внутри PCK, а не отдельными файлами.

        Раньше в {app} копировались все assets (90 МБ) — двойной груз: модель уже
        упакована в preview\Kara.exe. Ядру из assets нужна одна иконка трея.
        """
        self.assertIn("'assets\\icon'", BUILD)
        self.assertNotIn("Copy-Item (Join-Path $root 'assets') $stage", BUILD)

    def test_old_installs_lose_the_duplicate_model(self):
        """У уже установленных копий лишнюю модель надо убрать явно.

        Установщик копирует поверх и лишнее не удаляет ([UninstallDelete] при
        обновлении не срабатывает), поэтому 90 МБ остались бы на каждой копии.
        """
        self.assertIn('Type: filesandordirs; Name: "{app}\\assets\\models"', ISS)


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

    def test_installer_refreshes_superseded_model(self):
        """Установка поверх прежней копии обязана подтянуть модель к нынешней.

        Живая жалоба владельца 25.11.2026: у розданных людям Кары «осталась
        джипет Луна», хотя в его собственной модель уже DeepSeek. Причина: `.env`
        существующей установки установщик не перезаписывает (там настройки
        владельца), а сборки до 1.12.37 писали туда `openai/gpt-6-luna`.
        Теперь установщик заменяет ТОЛЬКО это прежнее значение по умолчанию.
        """
        self.assertIn("function RefreshEnvModel", ISS, "починки модели нет")
        self.assertIn("openai/gpt-6-luna", ISS, "прежняя модель не названа")
        self.assertIn("RefreshEnvModel(Path)", ISS, "починка не вызывается")
        self.assertRegex(
            ISS,
            r"Lines\[I\] := 'ZVENOAI_MODEL=%s'" % re.escape(self.EXPECTED),
            "замена обязана называть нынешнюю модель — иначе копии разойдутся",
        )

    def test_refresh_touches_only_the_superseded_line(self):
        """Свой выбор владельца починка не трогает: смотрим только строку модели.

        Условие узкое с двух сторон: строка обязана НАЧИНАТЬСЯ с `ZVENOAI_MODEL=`
        (значит, не закомментирована и не чужая) и содержать именно прежнее
        значение по умолчанию. `anthropic/claude-haiku-5.5` остаётся на месте:
        это осознанный выбор владельца, а не устаревший образец.
        """
        self.assertIn("Pos('ZVENOAI_MODEL=', Lines[I]) = 1", ISS)
        self.assertIn("Pos('openai/gpt-6-luna', Lines[I]) > 0", ISS)
        self.assertNotIn("Pos('anthropic/claude-haiku-5.5', Lines[I])", ISS)

    def test_refresh_keeps_the_owner_settings(self):
        """Файл настроек переписывается целиком — значит, читается как UTF-8.

        `.env` лежит в UTF-8 с BOM (так его пишет SaveStringsToUTF8File), и в нём
        кириллица в комментариях. Если читать его как ANSI, комментарии уедут
        кракозябрами. Проверяем, что читаем файл штатным загрузчиком, а не
        хитрым самодельным разбором, и что перезапись — только при изменении.
        """
        self.assertIn("if not LoadStringsFromFile(Path, Lines) then", ISS)
        self.assertRegex(ISS, r"if Result then\s+SaveStringsToUTF8File\(Path, Lines, False\);")
        self.assertIn("if FileExists(Path) then", ISS)

    def test_silent_refusal_does_not_wait_for_a_click(self):
        """Тихий режим не должен ждать клика в невидимом окне.

        Живой случай 25.11.2026: установщик, запущенный с /VERYSILENT на ту же
        версию, показал диалог «она не новее» — тихим режимом такое окно не
        подавляется, и установка висела, пока процесс не снимут руками. Теперь
        в тихом режиме пишем строку в журнал и выходим сразу.
        """
        setup = ISS.split("function InitializeSetup()", 1)[1].split(
            "function KeyHelperScript", 1
        )[0]
        self.assertIn("if WizardSilent() then", setup, "тихий режим не различается")
        self.assertIn("Log(", setup, "в журнал ничего не пишется")
        self.assertLess(
            setup.index("if WizardSilent() then"),
            setup.index("MsgBox("),
            "окно показывается раньше проверки тихого режима",
        )
        self.assertIn("Result := False;", setup, "отказ не возвращается наверх")



class ExportHygieneTests(unittest.TestCase):
    """Что попадает в экспорт окна: лишнее в PCK не тащим."""

    def _preset(self) -> str:
        return (PROJECT_ROOT / "export_presets.cfg").read_text(encoding="utf-8")

    def test_voice_samples_are_not_packed(self):
        """Эталоны голоса лежат в компоненте, а не в PCK окна.

        Godot импортирует *.wav из дерева проекта, и они попадали в PCK
        (preview/Kara.exe) второй копией: окно их не проигрывает — голос читает
        компонент из %LOCALAPPDATA%\\Kara\\voice-local. Исключаем папку целиком.
        """
        self.assertIn("voice-local/*", self._preset())

    def test_dev_scripts_and_test_scenes_are_not_packed(self):
        preset = self._preset()
        for needed in ("scripts/*", "addons/*", "preview/test_*.gd", ".welcomed"):
            self.assertIn(needed, preset, "в exclude_filter нет %s" % needed)
if __name__ == "__main__":
    unittest.main()
