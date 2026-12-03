# -*- coding: utf-8 -*-
"""Обрезка тишины по краям записи (VAD-подготовка микрофона).

Зачем: человек жмёт кнопку раньше, чем начинает говорить, и отпускает позже — на
краях остаётся тишина. Смысла она не добавляет, но удлиняет запись и распознавание
(разбор 03.12.2026). Режем ОСТОРОЖНО: запас вокруг речи и никаких сюрпризов на
чистой тишине.
"""

import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import mic  # noqa: E402

RATE = 16000


def build(lead: float, speech: float, tail: float, amplitude: float = 0.3):
    tone = amplitude * np.sin(
        2 * np.pi * 220 * np.arange(int(RATE * speech)) / RATE
    )
    return np.concatenate([
        np.zeros(int(RATE * lead), dtype="float32"),
        tone.astype("float32"),
        np.zeros(int(RATE * tail), dtype="float32"),
    ])


class TrimSilenceTests(KaraTestCase, unittest.TestCase):
    def test_edges_are_trimmed_with_margin(self):
        audio = build(1.0, 1.0, 2.0)
        trimmed = mic.trim_silence(audio, RATE)
        seconds = len(trimmed) / RATE
        self.assertLess(seconds, 2.0, "тишина не обрезана: %.2f с" % seconds)
        self.assertGreaterEqual(seconds, 1.0, "срезали саму речь: %.2f с" % seconds)
        self.assertLessEqual(
            seconds, 1.0 + 2 * mic.TRIM_MARGIN_S + 0.1, "запас больше обещанного"
        )

    def test_speech_without_silence_is_untouched(self):
        audio = build(0.0, 0.5, 0.0)
        self.assertEqual(len(mic.trim_silence(audio, RATE)), len(audio))

    def test_pure_silence_is_not_cut_to_nothing(self):
        """Речи не нашли — запись не трогаем: пусть решает распознавание."""
        silence = np.zeros(RATE * 2, dtype="float32")
        self.assertEqual(len(mic.trim_silence(silence, RATE)), len(silence))

    def test_empty_and_broken_input_is_safe(self):
        empty = np.zeros((0, 1), dtype="float32")
        self.assertEqual(mic.trim_silence(empty, RATE).shape, (0, 1))
        self.assertIsNone(mic.trim_silence(None, RATE))
        short = np.zeros(5, dtype="float32")
        self.assertEqual(len(mic.trim_silence(short, RATE)), 5)
        self.assertEqual(len(mic.trim_silence(short, 0)), 5)

    def test_stereo_keeps_shape(self):
        mono = build(0.5, 0.5, 0.5)
        stereo = np.stack([mono, mono], axis=1)
        trimmed = mic.trim_silence(stereo, RATE)
        self.assertEqual(trimmed.ndim, 2, "каналы потерялись")
        self.assertEqual(trimmed.shape[1], 2)
        self.assertLess(len(trimmed), len(stereo))

    def test_quiet_speech_is_kept(self):
        """Тихая речь (шёпот) не должна считаться тишиной."""
        audio = build(0.5, 0.5, 0.5, amplitude=0.05)
        trimmed = mic.trim_silence(audio, RATE)
        self.assertGreater(len(trimmed) / RATE, 0.5, "тихую речь приняли за тишину")


if __name__ == "__main__":
    unittest.main()
