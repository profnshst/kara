# -*- coding: utf-8 -*-
"""Двуязычность Кары: русский / английский (требование владельца 16.12.2026).

«В настройках и при установке надо добавить выбор языка (русский/английский).
Кару сделать двуязычной.»

Проверяем: настройку и resolve, английский слой промпта, язык распознавания,
голос облака/встроенного синтеза, приветствие и пустой ответ, окно настроек,
установщик (выбор языка + KARA_LANGUAGE в .env).
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import config, llm as llm_mod, stt as stt_mod, tts as tts_mod  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]


class LanguageSettingTests(KaraTestCase, unittest.TestCase):
    def test_default_is_russian(self):
        self.assertEqual(config.DEFAULTS["language"], "")
        self.assertIn("language", config.FIELD_NAMES)

    def test_resolve(self):
        self.assertEqual(config.resolve_language({"language": "en"}), "en")
        self.assertEqual(config.resolve_language({"language": "ru"}), "ru")
        self.assertEqual(config.resolve_language({}), config.LANGUAGE_DEFAULT)

    def test_installer_default_becomes_default_language(self):
        """Если в settings.json язык не выбран — действует язык установки."""
        old = config.LANGUAGE_DEFAULT
        try:
            config.LANGUAGE_DEFAULT = "en"
            self.assertEqual(config.resolve_language({}), "en")
            self.assertEqual(config.resolve_language({"language": "ru"}), "ru",
                             "выбор в настройках важнее языка установки")
        finally:
            config.LANGUAGE_DEFAULT = old

    def test_apply_settings_validates(self):
        merged, errors = config.apply_settings({"language": "en"}, {})
        self.assertEqual(errors, {})
        self.assertEqual(merged["language"], "en")
        merged, _ = config.apply_settings({"language": "de"}, {})
        self.assertEqual(merged["language"], "", "незнакомый язык — как при установке")

    def test_welcome_text(self):
        self.assertEqual(config.welcome_text("en"), config.WELCOME_TEXT_EN)
        self.assertEqual(config.welcome_text("ru"), config.WELCOME_TEXT)
        self.assertIn("Kara", config.WELCOME_TEXT_EN)
        self.assertIn("F9", config.WELCOME_TEXT_EN)


class EnglishPromptTests(KaraTestCase, unittest.TestCase):
    def test_english_layer_in_prompt(self):
        engine = llm_mod.Llm({"language": "en"})
        prompt = engine._system_prompt("hello")
        self.assertIn("Language / Язык", prompt)
        self.assertIn("Reply in English", prompt)
        self.assertIn("answer in Russian", prompt)

    def test_russian_prompt_has_no_english_layer(self):
        engine = llm_mod.Llm({"language": "ru"})
        prompt = engine._system_prompt("привет")
        self.assertNotIn("Reply in English", prompt)

    def test_prompt_tells_to_match_user_language(self):
        self.assertIn("Отвечай на языке, на котором к тебе обращаются", llm_mod.SYSTEM_PROMPT)


class SpeechLanguageTests(KaraTestCase, unittest.TestCase):
    def test_stt_language_normalizer(self):
        self.assertEqual(stt_mod.normalize_language("en"), "en")
        self.assertEqual(stt_mod.normalize_language("EN"), "en")
        self.assertEqual(stt_mod.normalize_language("ru"), "ru")
        self.assertEqual(stt_mod.normalize_language(""), "ru")
        self.assertEqual(stt_mod.normalize_language(None), "ru")

    def test_stt_uses_its_language(self):
        source = (ROOT / "core" / "stt.py").read_text(encoding="utf-8")
        self.assertIn("normalize_language", source)
        self.assertIn('"language": language', source)
        self.assertIn("HOTWORDS_EN", source)
        self.assertIn("NAME_PROMPT_EN", source)

    def test_tts_switches_voice(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine.set_language("en")
        self.assertEqual(engine._voice, config.TTS_VOICE_EN)
        engine.set_language("ru")
        self.assertEqual(engine._voice, "ru-RU-SvetlanaNeural")

    def test_sapi_voice_picks_language(self):
        source = (ROOT / "core" / "tts.py").read_text(encoding="utf-8")
        self.assertIn("KARA_SAPI_LANG", source)
        self.assertIn("Culture.Name -like ($lang + '*')", source)


class SettingsAndInstallerTests(KaraTestCase, unittest.TestCase):
    def test_settings_ui_has_language_selector(self):
        source = (ROOT / "core" / "settings_ui.py").read_text(encoding="utf-8")
        self.assertIn("Язык / Language", source)
        self.assertIn('"language": lang_by_label.get(language_var.get(), "")', source)

    def test_main_applies_language(self):
        source = (ROOT / "core" / "main.py").read_text(encoding="utf-8")
        self.assertIn("welcome_text(resolve_language", source)
        self.assertIn("EMPTY_ANSWER_REPLY_EN", source)
        self.assertIn("language=stt_lang", source)
        self.assertIn("self.stt.language = language", source)
        self.assertIn("self.tts.set_language(language)", source)

    def test_installer_offers_both_languages(self):
        source = (ROOT / "installer" / "kara.iss").read_text(encoding="utf-8-sig")
        self.assertIn('Name: "russian"; MessagesFile', source)
        self.assertIn('Name: "english"; MessagesFile', source)
        self.assertIn("[CustomMessages]", source)
        self.assertIn("english.RunKara=", source)
        self.assertIn("KARA_LANGUAGE=en", source)
        self.assertIn("KARA_LANGUAGE=ru", source)

    def test_installer_english_messages_exist(self):
        source = (ROOT / "installer" / "kara.iss").read_text(encoding="utf-8-sig")
        for name in ("KeyPageTitle", "KeyPageSubtitle", "KeyPageField",
                     "AlreadyInstalled", "KeySaveFailed", "AutostartDesc",
                     "RunVoiceLocal", "RunOffice", "RunStt"):
            self.assertIn("russian.%s=" % name, source, name)
            self.assertIn("english.%s=" % name, source, name)


if __name__ == "__main__":
    unittest.main()
