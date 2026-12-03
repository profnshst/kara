# -*- coding: utf-8 -*-
"""Метки липсинка для локального клона: по РЕЧИ, а не по всему куску звука.

Замер 03.12.2026 (scripts/measure_lipsync.py, 5 фраз, эталон — пословные метки
Whisper, приведённые к измеренной речи): пока слова растягивались на весь кусок
вместе с тишиной клона (~0,3 с спереди и ~1,0 с сзади), средняя ошибка начала
слова была 446 мс и в допуск ±0,3 с попадало 34 % слов. После правки — 208 мс и
74 %. Ниже порога ~170 мс не опуститься: столько даёт сам эталон (проверено на
облачных метках, которые точны по построению).
"""

import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import config, tts as tts_mod  # noqa: E402

RATE = tts_mod.LOCAL_VOICE_RATE


def build(lead: float, speech: float, tail: float, amplitude: float = 0.3):
    """Кусок звука как его отдаёт клон: тишина, речь, тишина."""
    tone = amplitude * np.sin(2 * np.pi * 220 * np.arange(int(RATE * speech)) / RATE)
    return np.concatenate([
        np.zeros(int(RATE * lead), dtype="float32"),
        tone.astype("float32"),
        np.zeros(int(RATE * tail), dtype="float32"),
    ])


class SpeechSpanTests(KaraTestCase, unittest.TestCase):
    def test_span_finds_speech_between_silence(self):
        audio = build(0.3, 1.0, 1.0)
        start, end = tts_mod.speech_span(audio, RATE)
        self.assertAlmostEqual(start, 0.3, delta=0.05, msg="начало речи найдено неверно")
        self.assertAlmostEqual(end, 1.3, delta=0.05, msg="конец речи найден неверно")

    def test_pure_silence_returns_whole_fragment(self):
        audio = np.zeros(RATE, dtype="float32")
        start, end = tts_mod.speech_span(audio, RATE)
        self.assertEqual((start, end), (0.0, 1.0))

    def test_empty_and_broken_input_is_safe(self):
        self.assertEqual(tts_mod.speech_span(np.zeros(0, dtype="float32"), RATE), (0.0, 0.0))
        self.assertEqual(tts_mod.speech_span(b"", RATE), (0.0, 0.0))
        short = np.zeros(10, dtype="float32")
        start, end = tts_mod.speech_span(short, RATE)
        self.assertEqual(start, 0.0)
        self.assertAlmostEqual(end, len(short) / RATE, places=6)

    def test_bytes_input_works(self):
        audio = build(0.2, 0.6, 0.4)
        start, end = tts_mod.speech_span(audio.astype("<f4").tobytes(), RATE)
        self.assertAlmostEqual(start, 0.2, delta=0.05)
        self.assertAlmostEqual(end, 0.8, delta=0.05)


class LocalMarksUseSpeechSpanTests(KaraTestCase, unittest.TestCase):
    """Сквозная проверка: метки локального потока начинаются и кончаются с речью."""

    def make_engine(self, audio):
        engine = tts_mod.Tts(config.TTS_VOICE)
        engine.cache_enabled = False
        engine.cloud_allowed = lambda: False
        engine._local_timbre = "moderate"
        engine._applied_timbre = "moderate"

        class FakeClient:
            last_spoken_text = "Сегодня я проверила обновления системы"

            def available(self):
                return True

            def reference(self, name):
                return name

            def say_pcm(self, text, timeout=None):
                return audio, RATE

        client = FakeClient()
        engine._local_client = lambda: client
        return engine

    def run_stream(self, engine, text):
        import asyncio

        async def go():
            async for _pcm, _rate in engine.synth_stream(text):
                pass

        asyncio.run(go())

    def test_marks_start_and_end_with_speech(self):
        audio = build(0.3, 1.2, 1.0)
        engine = self.make_engine(audio)
        self.run_stream(engine, "Сегодня я проверила обновления системы")
        marks = list(engine.last_stream_words or [])
        self.assertTrue(marks, "метки не построены")
        self.assertAlmostEqual(marks[0]["t"], 0.3, delta=0.08, msg="первое слово раньше речи")
        last_end = marks[-1]["t"] + marks[-1]["d"]
        self.assertAlmostEqual(last_end, 1.5, delta=0.08, msg="последнее слово тянется в тишину")

    def test_marks_without_speech_fall_back_to_whole_fragment(self):
        audio = np.zeros(int(RATE * 2), dtype="float32")
        engine = self.make_engine(audio)
        self.run_stream(engine, "Тишина без речи")
        marks = list(engine.last_stream_words or [])
        self.assertTrue(marks, "на тишине метки должны остаться как раньше")
        self.assertLessEqual(marks[-1]["t"] + marks[-1]["d"], 2.05)


if __name__ == "__main__":
    unittest.main()
