"""Озвучка: запасной встроенный голос Windows.

04.11.2026 сервис Microsoft три минуты на каждую фразу отвечал «No audio was
received», и Кара молчала — распознавание и ответы при этом работали. Теперь при
отказе облака она говорит встроенным голосом Windows, который не зависит от сети.
"""

import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import tts as tts_mod  # noqa: E402


def _fake_audio(path, size=64):
    Path(path).write_bytes(b"RIFF" + b"\x00" * size)
    return True


class TtsFallbackTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_cloud_failure_falls_back_to_windows_voice(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")

        async def boom(text, out):
            raise RuntimeError("No audio was received")

        engine._synth_once = boom
        seen = {}

        def fake_sapi(text, out):
            seen["text"] = text
            return _fake_audio(out)

        with mock.patch.object(tts_mod, "sapi_available", lambda: True), mock.patch.object(
            tts_mod, "sapi_wav", fake_sapi
        ):
            path, words = asyncio.run(engine.synth_cued("проверка голоса"))

        self.assertTrue(path.endswith(".wav"), "ожидался файл встроенного голоса: %s" % path)
        self.assertEqual(words, [], "у встроенного голоса нет меток слов")
        self.assertEqual(seen.get("text"), "проверка голоса", "текст не дошёл до голоса")
        self.assertGreater(Path(path).stat().st_size, 0)
        Path(path).unlink()

    def test_empty_response_from_cloud_also_falls_back(self):
        """Сервис может ответить 200 и без аудио — это тот же сбой."""
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")

        async def empty(text, out):
            Path(out).write_bytes(b"")
            return []

        engine._synth_once = empty
        with mock.patch.object(tts_mod, "sapi_available", lambda: True), mock.patch.object(
            tts_mod, "sapi_wav", lambda text, out: _fake_audio(out)
        ):
            path, words = asyncio.run(engine.synth_cued("проверка"))
        self.assertTrue(path.endswith(".wav"))
        Path(path).unlink()

    def test_working_cloud_is_used_and_windows_voice_untouched(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")

        async def ok(text, out):
            Path(out).write_bytes(b"ID3" + b"\x00" * 32)
            return [{"t": 0.0, "d": 0.2, "w": "проверка"}]

        engine._synth_once = ok
        called = []
        with mock.patch.object(tts_mod, "sapi_wav", lambda *a: called.append(1) or True):
            path, words = asyncio.run(engine.synth_cued("проверка"))
        self.assertTrue(path.endswith(".mp3"), path)
        self.assertEqual(len(words), 1)
        self.assertEqual(called, [], "запасной голос не нужен, когда облако работает")
        Path(path).unlink()

    def test_both_paths_failed_reports_error(self):
        engine = tts_mod.Tts("нет")

        async def boom(text, out):
            raise RuntimeError("нет сети")

        engine._synth_once = boom
        with mock.patch.object(tts_mod, "sapi_available", lambda: True), mock.patch.object(
            tts_mod, "sapi_wav", lambda *a: False
        ):
            with self.assertRaises(RuntimeError):
                asyncio.run(engine.synth_cued("проверка"))

    def test_without_windows_voice_error_is_raised(self):
        engine = tts_mod.Tts("нет")

        async def boom(text, out):
            raise RuntimeError("нет сети")

        engine._synth_once = boom
        with mock.patch.object(tts_mod, "sapi_available", lambda: False):
            with self.assertRaises(RuntimeError):
                asyncio.run(engine.synth_cued("проверка"))

    def test_empty_text_refused_early(self):
        engine = tts_mod.Tts("голос")
        with self.assertRaises(ValueError):
            asyncio.run(engine.synth_cued("   "))


class SapiVoiceTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Настоящий встроенный голос — только для Windows с установленным голосом."""

    @unittest.skipUnless(sys.platform == "win32", "только Windows")
    def test_windows_voice_produces_playable_wav(self):
        from core import paths

        out = paths.temp_file(prefix="kara_sapi_test_", suffix=".wav")
        if not tts_mod.sapi_wav("Проверка голоса", out):
            self.skipTest("в системе нет встроенного голоса Windows")
        try:
            import soundfile as sf

            data, rate = sf.read(str(out), dtype="float32")
            self.assertGreater(len(data), rate // 2, "слишком короткая запись")
            self.assertGreater(rate, 8000)
        finally:
            Path(out).unlink(missing_ok=True)


#: Подмена сервиса: «висящая» попытка без аудио (как было при receive_timeout=60).
class HungService:
    instances = 0
    hang = 0.2
    last_kwargs = {}
    last_boundary = None

    def __init__(self, text, voice, boundary=None, **kwargs):
        HungService.instances += 1
        HungService.last_kwargs = dict(kwargs)
        HungService.last_boundary = boundary

    async def stream(self):
        await asyncio.sleep(HungService.hang)
        raise RuntimeError("после паузы: сервис не отдал аудио")
        yield  # noqa: unreachable — это генератор


class TimeoutPolicyTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Свои таймауты вместо штатных 10/60 секунд (task-94)."""

    def test_timeouts_are_seconds_not_minutes(self):
        self.assertLessEqual(tts_mod.STREAM_CONNECT_TIMEOUT, 10)
        self.assertLessEqual(tts_mod.STREAM_RECEIVE_TIMEOUT, 10)
        self.assertGreater(tts_mod.STREAM_RECEIVE_TIMEOUT, tts_mod.STREAM_CONNECT_TIMEOUT)

    def test_client_factory_passes_our_timeouts(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        with mock.patch.object(tts_mod.edge_tts, "Communicate", HungService):
            engine._communicate("Привет")

        self.assertEqual(
            HungService.last_kwargs.get("connect_timeout"), tts_mod.STREAM_CONNECT_TIMEOUT
        )
        self.assertEqual(
            HungService.last_kwargs.get("receive_timeout"), tts_mod.STREAM_RECEIVE_TIMEOUT
        )
        self.assertEqual(HungService.last_boundary, "WordBoundary")

    def test_client_is_created_in_one_place(self):
        """Оба пути (файл и поток) обязаны брать клиента из одной фабрики."""
        source = Path(tts_mod.__file__).read_text(encoding="utf-8")
        self.assertEqual(
            source.count("edge_tts.Communicate("),
            1,
            "клиент создаётся в одном месте — иначе таймауты снова разъедутся",
        )
        self.assertEqual(source.count("self._communicate("), 2, "ожидались файл и поток")


class SingleAttemptTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """После неудачи потока — сразу файловый путь, без трёх попыток."""

    async def _drain(self, engine):
        got = []
        async for pcm, rate in engine.synth_stream("Привет"):
            got.append((pcm, rate))
        return got

    def test_stream_is_tried_once(self):
        HungService.instances = 0
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        with mock.patch.object(tts_mod.edge_tts, "Communicate", HungService), \
                mock.patch.object(engine, "_cache_lookup", lambda text: None):
            got = asyncio.run(self._drain(engine))

        self.assertEqual(got, [])
        self.assertEqual(
            HungService.instances, 1, "повтор потока и давал хвосты 20–57 с"
        )

    def test_failure_returns_without_retries(self):
        """Замер на подмене: время ≈ одна попытка, а не три с паузами."""
        HungService.instances = 0
        HungService.hang = 0.2
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")

        start = time.perf_counter()
        with mock.patch.object(tts_mod.edge_tts, "Communicate", HungService), \
                mock.patch.object(engine, "_cache_lookup", lambda text: None):
            asyncio.run(self._drain(engine))
        elapsed = time.perf_counter() - start

        # Одна попытка 0,2 с. Прежняя схема: 3 попытки + паузы 0,2 и 0,4 = 1,2 с.
        self.assertLess(
            elapsed, HungService.hang * 2, "похоже, попыток больше одной: %.2f с" % elapsed
        )
        self.assertEqual(HungService.instances, 1)

    def test_failure_is_logged_as_info_not_warning(self):
        """Откат на файл — нормальный путь, а не сбой: журнал не должен пугать."""
        HungService.instances = 0
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        with self.assertLogs("kara.tts", level="INFO") as logs:
            with mock.patch.object(tts_mod.edge_tts, "Communicate", HungService), \
                    mock.patch.object(engine, "_cache_lookup", lambda text: None):
                asyncio.run(self._drain(engine))

        text = "\n".join(logs.output)
        self.assertIn("файловым путём", text)
        self.assertNotIn("WARNING", text)


if __name__ == "__main__":
    unittest.main()
