"""Распознавание: обращение «Кара» и предел ожидания (task-133).

Две находки аудита task-124:

* «кара» — ещё и обычное слово (наказание), поэтому правка ослышек не должна
  трогать его в середине фразы: раньше «это кара за грехи» становилось «это
  Кара за грехи»;
* распознавание без предела держало голосовой ход, если модель застревала, —
  владелец слышал тишину вместо «не расслышала».
"""

import asyncio
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402,F401  (ставит KARA_DATA_DIR до core.*)

from core import stt  # noqa: E402


class FixNameAddressTests(unittest.TestCase):
    """«Кара» правим как обращение, а слово «кара» (наказание) — не трогаем."""

    def test_plain_word_is_untouched(self):
        for text in (
            "Это кара за грехи.",
            "Такая кара нам не нужна.",
            "Тут кара небесная, и только",
        ):
            self.assertEqual(stt.fix_name(text), text, text)

    def test_address_at_phrase_start(self):
        self.assertEqual(stt.fix_name("кара включи музыку"), "Кара включи музыку")
        self.assertEqual(stt.fix_name("Кара, включи музыку"), "Кара, включи музыку")
        self.assertEqual(stt.fix_name("КАРА! Хватит."), "КАРА! Хватит.")
        self.assertEqual(stt.fix_name("Привет. Кара, ты тут?"), "Привет. Кара, ты тут?")

    def test_address_in_commas(self):
        self.assertEqual(
            stt.fix_name("Слушай, Кара, который час"), "Слушай, Кара, который час"
        )

    def test_lowercase_word_in_the_middle_is_untouched(self):
        """Строчное «кара» в середине фразы — это слово, а не имя: не трогаем."""
        self.assertEqual(stt.fix_name("Это, кара, за грехи"), "Это, кара, за грехи")

    def test_typos_are_still_fixed_everywhere(self):
        self.assertEqual(stt.fix_name("Кари, послушай"), "Кара, послушай")
        self.assertEqual(stt.fix_name("скажи Кари привет"), "скажи Кара привет")
        self.assertEqual(stt.fix_name("Карэ, ты тут?"), "Кара, ты тут?")
        self.assertEqual(stt.fix_name("КАРИ, СЛУШАЙ"), "КАРА, СЛУШАЙ")
        self.assertEqual(stt.fix_name("kara help"), "Кара help")

    def test_grammar_forms_are_untouched(self):
        """«Каре», «Кару», «Кары», «Карой» — нормальные формы имени."""
        for form in ("Каре", "Кару", "Кары", "Карой", "каре"):
            text = "Скажи %s про погоду" % form
            self.assertEqual(stt.fix_name(text), text, form)

    def test_other_words_with_kara_are_untouched(self):
        for word in ("картина", "карандаш", "караоке", "карамель", "караул", "карась"):
            text = "Это %s, а не имя" % word
            self.assertEqual(stt.fix_name(text), text, word)

    def test_empty_and_none(self):
        self.assertEqual(stt.fix_name(""), "")
        self.assertIsNone(stt.fix_name(None))


class TranscribeTimeoutTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """У распознавания есть предел ожидания: ход не может висеть вечно."""

    def make_stt(self, model, timeout=stt.TRANSCRIBE_TIMEOUT):
        instance = stt.Stt.__new__(stt.Stt)
        instance._model = model
        instance.device = "cpu"
        instance.timeout = timeout
        return instance

    def test_fast_model_returns_fixed_text(self):
        class Fast:
            def transcribe(self, path, **kwargs):
                class Segment:
                    text = "Кари, привет"

                return [Segment()], {}

        self.assertEqual(self.make_stt(Fast()).transcribe("voice.wav"), "Кара, привет")

    def test_model_error_propagates(self):
        class Bad:
            def transcribe(self, path, **kwargs):
                raise RuntimeError("модель сломалась")

        with self.assertRaises(RuntimeError):
            self.make_stt(Bad()).transcribe("voice.wav")

    def test_hanging_model_is_bounded_by_timeout(self):
        class Hanging:
            def transcribe(self, path, **kwargs):
                threading.Event().wait(10.0)
                return [], {}

        instance = self.make_stt(Hanging(), timeout=0.2)
        started = time.monotonic()
        with self.assertLogs("kara.stt", level="WARNING") as logs:
            with self.assertRaises(stt.TranscriptionTimeout):
                instance.transcribe("voice.wav")
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 3.0, "ожидание не ограничено")
        self.assertIn("не уложилось", "\n".join(logs.output), "о сбое надо честно сказать")

    def test_timeout_is_asyncio_timeout_error(self):
        """main.py ловит asyncio.TimeoutError — наш предел обязан им быть."""
        self.assertTrue(issubclass(stt.TranscriptionTimeout, TimeoutError))
        self.assertTrue(issubclass(stt.TranscriptionTimeout, asyncio.TimeoutError))

    def test_slow_run_is_reported_before_the_timeout(self):
        """Долгое ожидание видно в журнале, а не выглядит зависанием."""
        class Slow:
            def transcribe(self, path, **kwargs):
                time.sleep(0.35)
                return [], {}

        instance = self.make_stt(Slow(), timeout=5.0)
        original_warn = stt.TRANSCRIBE_SLOW_WARN
        stt.TRANSCRIBE_SLOW_WARN = 0.1
        try:
            with self.assertLogs("kara.stt", level="INFO") as logs:
                self.assertEqual(instance.transcribe("voice.wav"), "")
        finally:
            stt.TRANSCRIBE_SLOW_WARN = original_warn
        self.assertIn("дольше", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
