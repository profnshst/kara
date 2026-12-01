# -*- coding: utf-8 -*-
"""Бюджет хода не считает время, пока Кара говорит.

Живой случай 01.12.2026: ответ 1185 знаков — это ≈100 секунд речи. Ход стартовал,
ответ пришёл, Кара заговорила, и на 150-й секунде ход обрывался на полуслове
вместе с ложным «Ответа всё нет — попробуй ещё раз». В журнале 45 таких обрывов.

Проверяем: время речи продлевает срок, зависший ход по-прежнему снимается,
ошибка хода уходит наверх.
"""

import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import main as main_mod  # noqa: E402


class TurnBudgetTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.kara = main_mod.Kara.__new__(main_mod.Kara)
        self.kara._speech_clock = None
        self.kara._speech_total = 0.0
        self.notified = []

        async def notify(text):
            self.notified.append(text)

        self.kara.notify_user = notify

    def _timed(self, coro, limit=0.4):
        with mock.patch.object(main_mod, "TURN_TIMEOUT", limit):
            asyncio.run(self.kara.timed_turn(coro))

    # --- учёт речи ---------------------------------------------------------

    def test_speech_credit_counts_ongoing_speech(self):
        self.kara.speech_begin()
        time.sleep(0.12)
        during = self.kara.speech_credit()
        self.assertGreaterEqual(during, 0.1, "идущая речь должна считаться")
        self.kara.speech_end()
        after = self.kara.speech_credit()
        self.assertGreaterEqual(after, during, "счётчик речи не должен уменьшаться")
        self.assertIsNone(self.kara._speech_clock)

    def test_speech_end_without_begin_is_safe(self):
        self.kara.speech_end()
        self.assertEqual(self.kara.speech_credit(), 0.0)

    # --- бюджет хода -------------------------------------------------------

    def test_long_speech_does_not_get_cut(self):
        """Ответ длиннее бюджета, но Кара говорит — ход не обрываем."""
        done = {"value": None}

        async def turn():
            self.kara.speech_begin()
            for _ in range(6):
                await asyncio.sleep(0.1)
            self.kara.speech_end()
            done["value"] = "ответ прозвучал"

        self._timed(turn(), limit=0.3)
        self.assertEqual(done["value"], "ответ прозвучал", "ход оборвали во время речи")
        self.assertEqual(self.notified, [], "ложное «Ответа всё нет» недопустимо")

    def test_hung_turn_is_still_cut(self):
        """Ход без шагов и без речи снимается по бюджету."""

        async def turn():
            await asyncio.sleep(5)

        started = time.monotonic()
        self._timed(turn(), limit=0.3)
        spent = time.monotonic() - started
        self.assertLess(spent, 2.0, "зависший ход обязан сниматься быстро: %.1f с" % spent)
        self.assertEqual(self.notified, ["Ответа всё нет — попробуй ещё раз."])

    def test_work_after_speech_still_counts(self):
        """Речь продлевает срок, но не отменяет его: после речи счёт идёт снова."""
        done = {"value": None}

        async def turn():
            self.kara.speech_begin()
            await asyncio.sleep(0.2)
            self.kara.speech_end()
            await asyncio.sleep(5)  # зависли уже ПОСЛЕ речи
            done["value"] = "не должно случиться"

        self._timed(turn(), limit=0.4)
        self.assertIsNone(done["value"], "зависание после речи обязано сниматься")
        self.assertEqual(len(self.notified), 1)

    def test_turn_error_goes_up(self):
        """Ошибка хода не глотается: наверху её видно."""

        async def turn():
            raise RuntimeError("сломалось")

        with self.assertRaises(RuntimeError):
            self._timed(turn(), limit=5.0)

    def test_finished_turn_returns_quietly(self):
        async def turn():
            return "готово"

        self._timed(turn(), limit=5.0)
        self.assertEqual(self.notified, [])


if __name__ == "__main__":
    unittest.main()
