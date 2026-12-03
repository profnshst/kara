# -*- coding: utf-8 -*-
"""Свои пулы потоков: занятый тракт не должен останавливать остальные.

Причина (task-124 и разбор 03.12.2026): `run_in_executor(None, …)` берёт общий
пул, и одна зависшая операция вычерпывает его. Так уже было с локальным синтезом;
теперь свои пулы у модели, распознавания и звука.
"""

import asyncio
import pathlib
import sys
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import executors  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]


class PoolTests(KaraTestCase, unittest.TestCase):
    def test_pools_are_distinct_and_reused(self):
        llm = executors.llm_pool()
        stt = executors.stt_pool()
        audio = executors.audio_pool()
        self.assertIsNot(llm, stt)
        self.assertIsNot(stt, audio)
        self.assertIsNot(llm, audio)
        self.assertIs(llm, executors.llm_pool(), "пул должен создаваться один раз")
        self.assertIs(audio, executors.audio_pool())

    def test_pools_have_small_fixed_size(self):
        self.assertEqual(executors.llm_pool()._max_workers, executors.LLM_POOL_WORKERS)
        self.assertEqual(executors.stt_pool()._max_workers, executors.STT_POOL_WORKERS)
        self.assertEqual(executors.audio_pool()._max_workers, executors.AUDIO_POOL_WORKERS)
        for name, pool in (("llm", executors.llm_pool()), ("stt", executors.stt_pool()),
                           ("audio", executors.audio_pool())):
            self.assertLessEqual(pool._max_workers, 4, "очередь тут не нужна: %s" % name)

    def test_busy_llm_pool_does_not_block_audio(self):
        """Главное обещание: зависшая модель не задерживает звук."""
        release = threading.Event()
        started = threading.Event()

        def hang():
            started.set()
            release.wait(10.0)

        async def scenario():
            loop = asyncio.get_running_loop()
            # Занимаем ВСЕ потоки пула модели.
            blockers = [
                loop.run_in_executor(executors.llm_pool(), hang)
                for _ in range(executors.LLM_POOL_WORKERS)
            ]
            while not started.is_set():
                await asyncio.sleep(0.01)
            began = time.monotonic()
            await loop.run_in_executor(executors.audio_pool(), lambda: None)
            spent = time.monotonic() - began
            release.set()
            await asyncio.gather(*blockers, return_exceptions=True)
            return spent

        spent = asyncio.run(scenario())
        self.assertLess(spent, 1.0, "звук ждал пул модели %.2f с" % spent)


class PoolWiringTests(unittest.TestCase):
    """Долгие операции обязаны ходить через свои пулы, а не через общий."""

    def read(self, rel: str) -> str:
        return (ROOT / rel).read_text(encoding="utf-8-sig")

    def test_long_operations_use_own_pools(self):
        text = self.read("core/main.py")
        for expected in (
            "executors.llm_pool(), call",
            "executors.llm_pool(), self.llm.compact_memory",
            "executors.stt_pool(), work",
            "executors.stt_pool(), ensure",
            "executors.audio_pool(), player.close",
            "executors.audio_pool(), play_file",
        ):
            self.assertIn(expected, text, "не через свой пул: %s" % expected)

    def test_model_call_goes_through_llm_pool(self):
        text = self.read("core/main.py")
        self.assertIn("self.llm.ask, *args", text, "вызов модели пропал")
        self.assertIn(
            "future = loop.run_in_executor(executors.llm_pool(), call)",
            text,
            "запрос к модели ушёл в общий пул",
        )

    def test_default_pool_not_used_for_these_paths(self):
        text = self.read("core/main.py")
        for forbidden in (
            "run_in_executor(None, play_file",
            "run_in_executor(None, player.close",
            "run_in_executor(None, work)",
            "run_in_executor(\n                None, functools.partial(self.llm.ask",
        ):
            self.assertNotIn(forbidden, text, "остался общий пул: %s" % forbidden)


if __name__ == "__main__":
    unittest.main()
