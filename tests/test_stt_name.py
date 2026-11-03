"""Имя ассистента в распознавании речи.

Жалоба владельца: вместо «Кара» модель выдаёт «Кари», «Карэ» и подобное.
Проверяем обе части решения: подсказки декодеру (hotwords + initial_prompt)
и детерминированную правку ослышек.
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import stt  # noqa: E402


class FixNameTests(unittest.TestCase):
    def test_typos_become_the_name(self):
        for typo in ("Кари", "Карэ", "Карра", "Каррэ", "Кэрэ", "Кэра", "Караа", "kara", "Kara"):
            self.assertEqual(stt.fix_name("%s, послушай" % typo), "Кара, послушай", typo)

    def test_correct_name_is_kept(self):
        self.assertEqual(stt.fix_name("Кара, включи музыку"), "Кара, включи музыку")
        # Имя собственное пишем с большой буквы, даже если распозналось строчными.
        self.assertEqual(stt.fix_name("кара включи музыку"), "Кара включи музыку")

    def test_case_is_preserved(self):
        self.assertEqual(stt.fix_name("КАРИ, СЛУШАЙ"), "КАРА, СЛУШАЙ")
        self.assertEqual(stt.fix_name("Кари, слушай"), "Кара, слушай")
        self.assertEqual(stt.fix_name("кари, слушай"), "Кара, слушай")

    def test_grammar_forms_are_not_touched(self):
        """«Каре», «Кару», «Кары», «Карой» — нормальные формы имени."""
        for form in ("Каре", "Кару", "Кары", "Карой", "каре", "кару"):
            text = "Скажи %s про погоду" % form
            self.assertEqual(stt.fix_name(text), text, form)

    def test_other_words_with_kara_are_not_touched(self):
        for word in ("картина", "карандаш", "караоке", "карамель", "караул", "карьера", "карась"):
            text = "Это %s, а не имя" % word
            self.assertEqual(stt.fix_name(text), text, word)

    def test_multiple_occurrences(self):
        text = "Кари, скажи Кари что Карэ пришла"
        self.assertEqual(stt.fix_name(text), "Кара, скажи Кара что Кара пришла")

    def test_punctuation_and_empty(self):
        self.assertEqual(stt.fix_name("Кари! Ты тут?"), "Кара! Ты тут?")
        self.assertEqual(stt.fix_name(""), "")
        self.assertIsNone(stt.fix_name(None))


class TranscribeTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    class FakeModel:
        def __init__(self, text="Кари, привет"):
            self.text = text
            self.calls = []

        def transcribe(self, path, **kwargs):
            self.calls.append(kwargs)

            class Segment:
                def __init__(self, text):
                    self.text = text

            return [Segment(self.text)], {"language": "ru"}

    def make_stt(self, model):
        instance = stt.Stt.__new__(stt.Stt)
        instance._model = model
        instance.device = "cpu"
        return instance

    def test_hints_are_passed_to_the_model(self):
        model = self.FakeModel()
        result = self.make_stt(model).transcribe("voice.wav")
        self.assertEqual(len(model.calls), 1)
        call = model.calls[0]
        self.assertEqual(call["language"], "ru")
        self.assertTrue(call["vad_filter"])
        self.assertEqual(call["hotwords"], "Кара")
        self.assertIn("Кара", call["initial_prompt"])
        self.assertEqual(result, "Кара, привет", "ослышка должна быть исправлена")

    def test_works_without_hotwords_support(self):
        """Если версия faster-whisper не знает hotwords — работаем без него."""
        model = self.FakeModel()
        with mock.patch.object(stt, "_SUPPORTS_HOTWORDS", False):
            result = self.make_stt(model).transcribe("voice.wav")
        self.assertNotIn("hotwords", model.calls[0])
        self.assertIn("initial_prompt", model.calls[0])
        self.assertEqual(result, "Кара, привет")

    def test_plain_speech_is_unchanged(self):
        model = self.FakeModel("Покажи прогноз на завтра")
        self.assertEqual(self.make_stt(model).transcribe("v.wav"), "Покажи прогноз на завтра")

    def test_segments_are_joined(self):
        class Multi:
            def transcribe(self, path, **kwargs):
                class Segment:
                    def __init__(self, text):
                        self.text = text

                return [Segment(" Кари,"), Segment(" покажи почту ")], {}

        self.assertEqual(self.make_stt(Multi()).transcribe("v.wav"), "Кара, покажи почту")


if __name__ == "__main__":
    unittest.main()
