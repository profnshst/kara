# -*- coding: utf-8 -*-
"""Тишина в микрофоне: Кара не должна «повисать» молча.

Живой случай 18.12.2026: микрофон Storm Pro был замьючен в Windows (Core Audio:
mute=True), Кара получала полную тишину, VAD вырезал всю запись, распознавание
отдавало пустой текст — и голосовой ход заканчивался БЕЗ единого слова. Владелец
видел, что окно мигнуло и пропало, и говорил «Кара повисла».

Теперь при пустом распознавании — предупреждение в журнал и короткое
«Не расслышала — повтори, пожалуйста.». Модель при этом не зовём.
"""

import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (страховка данных: KARA_DATA_DIR во временный)
from _kara_testbase import KaraTestCase  # noqa: E402

from core import main as main_mod  # noqa: E402


class SilentRecognitionTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def test_empty_stt_speaks_not_repeats(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = {}
        kara._speaker = None
        kara._enroll_active = lambda: False
        calls = {"converse": 0, "notes": []}

        async def no_speaker(path):
            return None

        async def transcribe(path):
            return ""

        async def converse(text, ts=None):
            calls["converse"] += 1

        async def notify_user(text, voice=True):
            calls["notes"].append(text)

        async def idle(*args, **kwargs):
            return None

        kara.identify_speaker = no_speaker
        kara.transcribe = transcribe
        kara.converse = converse
        kara.notify_user = notify_user
        kara._idle = idle

        with mock.patch.object(main_mod, "remove_wav", lambda path: None), \
                self.assertLogs("kara.main", level="WARNING") as logs:
            await kara.voice_turn("фраза.wav")

        self.assertEqual(calls["converse"], 0, "молчаливую реплику модели не отдаём")
        self.assertTrue(calls["notes"], "Кара обязана сказать, что не расслышала")
        self.assertIn("Не расслышала", calls["notes"][0])
        self.assertIn("VAD", "\n".join(logs.output), "причина видна в журнале")

    async def test_real_text_still_goes_to_converse(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = {}
        kara._speaker = None
        kara._enroll_active = lambda: False
        calls = {"texts": []}

        async def no_speaker(path):
            return None

        async def transcribe(path):
            return "привет, Кара"

        async def converse(text, ts=None):
            calls["texts"].append(text)

        async def notify_user(text, voice=True):
            raise AssertionError("обычная реплика не должна шуметь «не расслышала»")

        async def idle(*args, **kwargs):
            return None

        kara.identify_speaker = no_speaker
        kara.transcribe = transcribe
        kara.converse = converse
        kara.notify_user = notify_user
        kara._idle = idle

        with mock.patch.object(main_mod, "remove_wav", lambda path: None):
            await kara.voice_turn("фраза.wav")

        self.assertEqual(calls["texts"], ["привет, Кара"])


if __name__ == "__main__":
    unittest.main()
