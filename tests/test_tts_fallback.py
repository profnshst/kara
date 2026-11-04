"""Озвучка: запасной встроенный голос Windows.

04.11.2026 сервис Microsoft три минуты на каждую фразу отвечал «No audio was
received», и Кара молчала — распознавание и ответы при этом работали. Теперь при
отказе облака она говорит встроенным голосом Windows, который не зависит от сети.
"""

import asyncio
import sys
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


if __name__ == "__main__":
    unittest.main()
