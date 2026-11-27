"""Локальный голос: свой пул, отмена фрагмента, «занято» (task-133).

Находки аудита task-124:

* таймаут не убивал поток: «зависший» синтез занимал ОБЩИЙ пул, где живут STT и
  воспроизведение, — три-четыре сбоя подряд останавливали весь голосовой ход;
* заранее запущенный следующий фрагмент не отменялся: служба досинтезировала
  выброшенный звук (до 45 с на GPU);
* 503 «занято» клиент не отличал от поломки и на середине ответа переключался на
  встроенный голос Windows — владелец слышал два разных голоса.
"""

import asyncio
import sys
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import numpy

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402,F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase  # noqa: E402

from core import tts as tts_mod  # noqa: E402


def pcm(seconds=0.05, rate=24000):
    """Кусок «звука» нужной длительности — как его отдаёт служба."""
    return numpy.full(int(rate * seconds), 0.1, dtype="float32")


class FakeLocal:
    """Двойник LocalVoice: умеет abort(), помнит вызовы, поток и «зависание»."""

    instances = []
    #: С какого по счёту вызова say_pcm «висеть» (None — не висеть вовсе).
    hang_from = None
    #: Событие, которое снимает abort() (иначе say_pcm ждёт 5 с и возвращает звук).
    hang = None

    def __init__(self, directory=None, port=None):
        self.said = []
        self.threads = []
        self.aborts = 0
        FakeLocal.instances.append(self)

    def available(self):
        return True

    def health(self, timeout=None):
        return {"ok": True, "loaded": True}

    def warm(self, timeout=None):
        return True

    def say_pcm(self, text, timeout=None):
        self.said.append(text)
        self.threads.append(threading.current_thread().name)
        if FakeLocal.hang_from is not None and len(self.said) >= FakeLocal.hang_from:
            FakeLocal.hang.wait(5.0)
        return pcm(), 24000

    def abort(self):
        self.aborts += 1
        if FakeLocal.hang is not None:
            FakeLocal.hang.set()
        return True


class LocalPoolTests(KaraTestCase, unittest.TestCase):
    """Обращения к службе идут в СВОЙ пул, а не в общий (STT/звук/закрытие)."""

    def setUp(self):
        super().setUp()
        FakeLocal.instances = []
        FakeLocal.hang_from = None
        FakeLocal.hang = None
        patcher = mock.patch.object(tts_mod, "LocalVoice", FakeLocal)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _engine(self, mode="always"):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural", local_voice=mode)
        engine.cache_enabled = False
        return engine

    def test_local_client_has_its_own_pool(self):
        pool = tts_mod._local_pool()
        self.assertIs(pool, tts_mod._local_pool(), "пул создаётся один раз")
        self.assertEqual(tts_mod.LOCAL_VOICE_POOL_WORKERS, 2)
        self.assertEqual(pool._max_workers, 2)
        source = Path(tts_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("run_in_executor(_local_pool(), client.say_pcm", source)

    def test_synthesis_runs_in_the_local_pool(self):
        engine = self._engine()
        client = FakeLocal()
        asyncio.run(engine._synth_local_fragment(client, "текст", timeout=5.0))

        self.assertTrue(client.threads, "синтез вообще не позвали")
        self.assertTrue(
            all(name.startswith("kara-local-voice") for name in client.threads),
            "синтез обязан идти в своём пуле, а не в общем: %s" % client.threads,
        )

    def test_timeout_aborts_request_and_warns(self):
        engine = self._engine()
        client = FakeLocal()
        FakeLocal.hang_from = 1
        FakeLocal.hang = threading.Event()

        with self.assertLogs("kara.tts", level="WARNING") as logs:
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(
                    engine._synth_local_fragment(client, "текст", timeout=0.2)
                )

        self.assertGreaterEqual(client.aborts, 1, "запрос к службе надо оборвать")
        text = "\n".join(logs.output)
        self.assertIn("не ответил", text, "о сбое надо честно сказать")
        self.assertIn("оборван", text)

    def test_barge_in_cancels_prefetched_fragment(self):
        """Потребитель ушёл — заранее запущенный фрагмент отменяем (GPU не жжём)."""
        engine = self._engine()
        FakeLocal.hang_from = 2
        FakeLocal.hang = threading.Event()

        async def scenario():
            gen = engine.synth_stream(
                "Первое предложение. Второе предложение. Третье предложение."
            )
            first = await gen.__anext__()
            await gen.aclose()  # barge-in: звук больше не нужен
            return first

        first = asyncio.run(scenario())

        self.assertIsNotNone(first, "первый фрагмент должен был выйти")
        client = FakeLocal.instances[-1]
        self.assertGreaterEqual(
            client.aborts, 1, "выброшенный фрагмент не отменён — служба досинтезирует его"
        )
        self.assertLessEqual(
            len(client.said), 2, "после отмены новые фрагменты заказывать нельзя"
        )


class BusyServiceTests(KaraTestCase, unittest.TestCase):
    """503 «занято»: клиент ждёт Retry-After и пробует снова, а не меняет голос."""

    def _client(self):
        return tts_mod.LocalVoice(str(self.tmp))

    def test_busy_is_retried_once(self):
        client = self._client()
        calls = []

        def request(path, payload=None, timeout=None):
            calls.append(path)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    "http://x", 503, "занято", {"Retry-After": "1"}, None
                )
            return 200, {"X-Audio-Rate": "24000"}, pcm(0.02).tobytes()

        with mock.patch.object(client, "_request", request), mock.patch.object(
            tts_mod, "_retry_after_seconds", lambda error: 0.0
        ):
            result = client.say_pcm("проверка")

        self.assertIsNotNone(result, "вторая попытка обязана вернуть звук")
        self.assertEqual(len(calls), 2, "ровно один повтор")

    def test_busy_every_time_returns_none(self):
        client = self._client()

        def request(path, payload=None, timeout=None):
            raise urllib.error.HTTPError(
                "http://x", 503, "занято", {"Retry-After": "1"}, None
            )

        with mock.patch.object(client, "_request", request), mock.patch.object(
            tts_mod, "_retry_after_seconds", lambda error: 0.0
        ):
            self.assertIsNone(client.say_pcm("проверка"))

    def test_other_error_is_not_retried(self):
        client = self._client()
        calls = []

        def request(path, payload=None, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError("http://x", 500, "ошибка", {}, None)

        with mock.patch.object(client, "_request", request):
            self.assertIsNone(client.say_pcm("проверка"))

        self.assertEqual(len(calls), 1, "500 повторять незачем")

    def test_truncated_answer_is_reported_in_log(self):
        client = self._client()

        def request(path, payload=None, timeout=None):
            return 200, {"X-Truncated": "1"}, pcm(0.02).tobytes()

        with mock.patch.object(client, "_request", request):
            with self.assertLogs("kara.tts", level="WARNING") as logs:
                result = client.say_pcm("проверка")

        self.assertIsNotNone(result)
        self.assertIn("обрезала", "\n".join(logs.output), "об обрезке надо сказать")

    def test_abort_closes_inflight_response(self):
        class Response:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        client = self._client()
        response = Response()
        client._responses.add(response)

        self.assertTrue(client.abort())
        self.assertTrue(response.closed, "ответ обязан закрыться")
        self.assertFalse(client.abort(), "повторный abort ничего не обрывает")


if __name__ == "__main__":
    unittest.main()
