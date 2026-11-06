"""Запись голоса: короткая фраза не должна становиться образцом профиля.

Живая проверка 06.11.2026: владелец записал профиль, а потом его же голос
опознавался как «неуверенно» и даже «чужой» (сходство ниже 0.45). Одна из причин —
слишком короткие записи-образцы: из фразы в 1–1.5 секунды отпечаток выходит
шумным, и усреднённый профиль перестаёт узнавать хозяина. Поэтому теперь короткая
запись не считается образцом: Каре приходится попросить фразу подлиннее.
"""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

import numpy  # noqa: E402

from core import main as main_mod  # noqa: E402


class EnrollLengthTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def _kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = {"ptt_key": "f9"}
        kara._enroll = {"name": "Хозяин", "samples": [], "deadline": 1e18}
        kara._enroll_task = None
        kara._loop = None
        self.notified = []
        kara.notify_user = self._capture
        kara._enroll_prompt = self._prompt
        self.prompts = []
        return kara

    async def _capture(self, text, voice=True):
        self.notified.append(text)

    async def _prompt(self, number):
        self.prompts.append(number)

    def _take(self, kara, seconds):
        pair = (numpy.zeros(int(16000 * seconds), dtype="float32"), 16000)
        with mock.patch("core.tools.voice.read_wav_pair", return_value=pair), mock.patch.object(
            main_mod, "remove_wav", lambda path: None
        ):
            asyncio.run(kara._enroll_take("нет-такого.wav"))

    def test_short_phrase_is_not_counted(self):
        kara = self._kara()
        self._take(kara, 1.4)
        self.assertEqual(kara._enroll["samples"], [], "короткая фраза попала в образцы")
        self.assertTrue(self.notified, "владельцу не сказали повторить")
        self.assertIn("коротк", " ".join(self.notified).lower())
        self.assertEqual(self.prompts, [], "не должны просить следующую фразу")

    def test_long_enough_phrase_is_counted_and_prompts_next(self):
        kara = self._kara()
        self._take(kara, 3.0)
        self.assertEqual(len(kara._enroll["samples"]), 1)
        self.assertEqual(self.prompts, [2], "после первой записи ждём вторую")

    def test_threshold_matches_spec(self):
        # 3–5 секунд — требование владельца; минимум не должен быть ниже 2 с.
        self.assertGreaterEqual(main_mod.VOICE_ENROLL_MIN_SECONDS, 2.0)
        self.assertLess(main_mod.VOICE_ENROLL_MIN_SECONDS, 3.0)


if __name__ == "__main__":
    unittest.main()
