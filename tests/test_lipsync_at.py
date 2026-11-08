# -*- coding: utf-8 -*-
"""Метка синхронизации липсинка («at») в сообщениях окну.

Живая жалоба владельца 09.11.2026: «мимика рта не совпадает с озвучкой».
Замер показал, что губы уходили ВПЕРЁД на ~0,3 с: окно якорило часы речи на
момент прихода сообщения, а звук доходит до колонок позже (старт потока ~0,01 с,
первая запись блока ~0,13 с, буфер устройства ~0,18 с). Ядро теперь сообщает, что
слышно СЕЙЧАС, полем ``at`` (секунды от начала фразы, может быть отрицательным).
"""

import asyncio
import unittest

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase

from core import main as main_mod


class FakeBridge:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


class FakePlayer:
    def __init__(self, played=0.0, latency=0.0):
        self.played_seconds = played
        self.latency = latency


class AudioPositionTests(KaraTestCase, unittest.TestCase):
    def test_subtracts_device_latency(self):
        self.assertAlmostEqual(main_mod.audio_position(FakePlayer(0.1, 0.182)), -0.082, places=3)

    def test_zero_when_nothing_played(self):
        self.assertAlmostEqual(main_mod.audio_position(FakePlayer(0.0, 0.182)), -0.182, places=3)

    def test_missing_attributes_are_zero(self):
        class Bare:
            pass

        self.assertEqual(main_mod.audio_position(Bare()), 0.0)

    def test_none_values_are_zero(self):
        player = FakePlayer(None, None)
        self.assertEqual(main_mod.audio_position(player), 0.0)


class SendTalkingTests(KaraTestCase, unittest.TestCase):
    def send(self, **kwargs):
        bridge = FakeBridge()
        asyncio.run(
            main_mod.send_talking(
                bridge, "текст", [{"t": 0.0, "d": 0.2, "w": "раз"}], **kwargs
            )
        )
        return bridge.sent[-1]

    def test_without_marker_field_is_absent(self):
        payload = self.send(append=False)
        self.assertNotIn("at", payload)
        self.assertEqual(payload["state"], "talking")

    def test_marker_is_sent_and_rounded(self):
        payload = self.send(append=False, at=-0.1824567)
        self.assertEqual(payload["at"], -0.182)

    def test_append_keeps_marker(self):
        payload = self.send(append=True, at=1.5)
        self.assertTrue(payload.get("append"))
        self.assertEqual(payload["at"], 1.5)

    def test_positive_marker(self):
        payload = self.send(append=True, at=2.0)
        self.assertEqual(payload["at"], 2.0)


if __name__ == "__main__":
    unittest.main()
