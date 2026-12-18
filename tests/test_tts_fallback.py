"""Озвучка: запасной встроенный голос Windows.

04.11.2026 сервис Microsoft три минуты на каждую фразу отвечал «No audio was
received», и Кара молчала — распознавание и ответы при этом работали. Теперь при
отказе облака она говорит встроенным голосом Windows, который не зависит от сети.
"""

import asyncio
import base64
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import tts as tts_mod  # noqa: E402

#: edge_tts теперь импортируется в core/tts.py лениво (см. _communicate),
#: поэтому подменяем класс у самого модуля — код берёт его оттуда.
import edge_tts  # noqa: E402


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
        with mock.patch.object(edge_tts, "Communicate", HungService):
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
        with mock.patch.object(edge_tts, "Communicate", HungService), \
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
        with mock.patch.object(edge_tts, "Communicate", HungService), \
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
            with mock.patch.object(edge_tts, "Communicate", HungService), \
                    mock.patch.object(engine, "_cache_lookup", lambda text: None):
                asyncio.run(self._drain(engine))

        text = "\n".join(logs.output)
        self.assertIn("локальным клоном по фрагментам", text)
        self.assertNotIn("WARNING", text)


class BreakerTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Предохранитель облака (task-96): при приступе сразу встроенный голос.

    Замер 20.11.2026: сервис отказывал приступами (8 отказов на 8 фраз), отказ
    приходит за ~3 с. Прежняя схема (три попытки с паузами) давала на ход
    14–43 с тишины. Теперь: два отказа в окне 30 с → облако не трогаем 60 с.
    """

    def setUp(self):
        super().setUp()
        self.engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        self.engine.cache_enabled = False

    def _sapi(self, ok=True):
        """Подмена встроенного голоса: пишет файл, в сеть/звук не ходит."""
        return (
            mock.patch.object(tts_mod, "sapi_available", lambda: True),
            mock.patch.object(tts_mod, "sapi_wav", lambda text, out: _fake_audio(out) if ok else False),
        )

    def _cloud_boom(self, counter):
        async def boom(text, out):
            counter["calls"] += 1
            raise RuntimeError("No audio was received")

        return boom

    def test_one_failed_attempt_then_local_voice(self):
        """Первый отказ облака сразу уводит на локальный голос.

        Раньше внутри одной фразы было две попытки, и лишь вторая открывала
        предохранитель: первая неудачная фраза стоила лишних секунд ожидания
        (живой замер 30.11.2026). Теперь порог — один отказ.
        """
        self.assertEqual(tts_mod.ATTEMPTS, 2, "запасной предел попыток остаётся")
        self.assertEqual(tts_mod.BREAKER_THRESHOLD, 1, "порог предохранителя — один отказ")
        self.assertTrue(
            0.5 <= tts_mod.RETRY_PAUSE <= 0.7,
            "пауза повторa должна быть 0,5–0,7 с: %.2f" % tts_mod.RETRY_PAUSE,
        )
        counter = {"calls": 0}
        self.engine._synth_once = self._cloud_boom(counter)
        avail, wav = self._sapi()
        with avail, wav:
            asyncio.run(self.engine.synth_cued("проверка"))
        self.assertEqual(
            counter["calls"], 1, "облако спросили %d раз вместо 1" % counter["calls"]
        )
        self.assertTrue(self.engine.cloud_blocked(), "один отказ обязан открыть предохранитель")

    def test_breaker_opens_on_first_failure_and_next_utterance_skips_cloud(self):
        """Первый отказ → облако не зовём, сразу локальный голос."""
        counter = {"calls": 0}
        self.engine._synth_once = self._cloud_boom(counter)
        avail, wav = self._sapi()
        with avail, wav:
            with self.assertLogs("kara.tts", level="INFO") as logs:
                asyncio.run(self.engine.synth_cued("первая фраза"))
                self.assertTrue(self.engine.cloud_blocked(), "предохранитель не открылся")
                first_calls = counter["calls"]
                path, words = asyncio.run(self.engine.synth_cued("вторая фраза"))
            text = "\n".join(logs.output)

        self.assertEqual(path[-4:], ".wav", "вторая фраза должна звучать встроенным голосом")
        self.assertEqual(counter["calls"], first_calls, "облако всё-таки спросили при открытом предохранителе")
        self.assertEqual(first_calls, 1)
        self.assertIn("отключён на 60 с", text)
        Path(path).unlink()

    def test_breaker_has_no_warning_on_normal_behaviour(self):
        """Открытие предохранителя — штатное поведение: только INFO."""
        counter = {"calls": 0}
        self.engine._synth_once = self._cloud_boom(counter)
        self.engine._blocked_until = time.monotonic() + 60.0  # предохранитель уже открыт
        avail, wav = self._sapi()
        with avail, wav:
            with self.assertLogs("kara.tts", level="INFO") as logs:
                asyncio.run(self.engine.synth_cued("проверка"))
        text = "\n".join(logs.output)
        self.assertNotIn("WARNING", text, "штатное поведение не должно пугать: %s" % text)

    def test_breaker_expires_and_cloud_is_tried_again(self):
        """Окно истекло → снова пробуем облако (и успех закрывает предохранитель)."""
        counter = {"calls": 0}

        async def ok(text, out):
            counter["calls"] += 1
            Path(out).write_bytes(b"ID3" + b"\x00" * 16)
            return []

        self.engine._blocked_until = time.monotonic() - 1.0  # окно истекло
        self.engine._synth_once = ok
        path, words = asyncio.run(self.engine.synth_cued("проверка"))
        self.assertTrue(path.endswith(".mp3"), path)
        self.assertEqual(counter["calls"], 1, "после окна облако снова должно вызываться")
        self.assertFalse(self.engine.cloud_blocked(), "успех должен закрывать предохранитель")
        Path(path).unlink()

    def test_success_resets_failure_counter(self):
        """Успех облака сбрасывает счётчик отказов и закрывает предохранитель."""
        state = {"calls": 0}

        async def ok(text, out):
            state["calls"] += 1
            Path(out).write_bytes(b"ID3" + b"\x00" * 16)
            return []

        self.engine._synth_once = ok
        # Один отказ уже был — предохранитель открыт (порог 1).
        self.engine._note_cloud_failure(RuntimeError("сеть"))
        self.assertTrue(self.engine.cloud_blocked(), "один отказ обязан открыть предохранитель")
        self.assertEqual(len(self.engine._fail_times), 1)
        # Окно истекло: облако снова спрашиваем, и успех всё чистит.
        self.engine._blocked_until = 0.0
        path, words = asyncio.run(self.engine.synth_cued("первая"))
        self.assertFalse(self.engine.cloud_blocked(), "успех обязан закрыть предохранитель")
        self.assertEqual(self.engine._fail_times, [], "успех должен сбросить счётчик")
        self.assertEqual(state["calls"], 1, "после окна облако обязано быть спрошено")
        self.assertTrue(path.endswith(".mp3"))
        Path(path).unlink()

    def test_stream_is_skipped_when_breaker_open(self):
        """Поток тоже не трогает облако при открытом предохранителе."""
        self.engine._blocked_until = time.monotonic() + 60.0
        called = []

        async def stream_once(text):
            called.append(text)
            yield None

        self.engine._stream_once = stream_once

        async def drain():
            return [chunk async for chunk in self.engine.synth_stream("проверка")]

        self.assertEqual(asyncio.run(drain()), [])
        self.assertEqual(called, [], "поток полез в облако при открытом предохранителе")


class FakeLocalVoice:
    """Подмена локального компонента голоса: в сеть не ходит."""

    available_ok = True
    health_payload = {"ok": True, "loaded": True, "sample_rate": 24000}
    say_result = None
    instances = []
    health_error = None

    def __init__(self, directory=None, port=None):
        self.directory = directory
        self.port = port
        self.available_ok = FakeLocalVoice.available_ok
        self.health_payload = dict(FakeLocalVoice.health_payload)
        self.say_result = FakeLocalVoice.say_result
        self.said = []
        self.warmed = False
        self.warm_error = None
        self.idle_seconds = []
        self.engine_names = []
        self.speeds = []
        self.references = []
        self.health_calls = 0
        FakeLocalVoice.instances.append(self)

    def available(self):
        return self.available_ok

    def health(self, timeout=None):
        self.health_calls += 1
        if FakeLocalVoice.health_error is not None:
            raise FakeLocalVoice.health_error
        return dict(self.health_payload)

    def say_pcm(self, text, timeout=None):
        self.said.append(text)
        return self.say_result

    def warm(self, timeout=None):
        if self.warm_error is not None:
            raise self.warm_error
        self.warmed = True
        return True

    def idle(self, seconds, timeout=None):
        self.idle_seconds.append(int(seconds))
        return True

    def engine(self, name, timeout=None):
        self.engine_names.append(str(name))
        return True

    def speed(self, value, timeout=None):
        self.speeds.append(float(value))
        return True

    def reference(self, name, timeout=None):
        self.references.append(str(name))
        return True


def _pcm(seconds=0.1, rate=24000):
    import numpy

    return numpy.zeros(int(seconds * rate), dtype="float32"), rate


class LocalVoicePolicyTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Третья ступень голоса (task-98): облако → клон Светланы → встроенный.

    Служба подменяется целиком: в сеть тесты не ходят, звук не играют.
    """

    def setUp(self):
        super().setUp()
        FakeLocalVoice.instances = []
        FakeLocalVoice.available_ok = True
        FakeLocalVoice.health_payload = {"ok": True, "loaded": True}
        FakeLocalVoice.say_result = _pcm()
        self.sapi_called = []
        patcher = mock.patch.object(tts_mod, "LocalVoice", FakeLocalVoice)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _engine(self, mode="fallback"):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural", local_voice=mode)
        engine.cache_enabled = False
        return engine

    def _cloud_boom(self, counter):
        async def boom(text, out):
            counter["calls"] += 1
            raise RuntimeError("No audio was received")

        return boom

    def _cloud_ok(self, counter):
        async def ok(text, out):
            counter["calls"] += 1
            Path(out).write_bytes(b"ID3" + b"\x00" * 16)
            return []

        return ok

    def _sapi(self):
        return (
            mock.patch.object(tts_mod, "sapi_available", lambda: True),
            mock.patch.object(
                tts_mod,
                "sapi_wav",
                lambda text, out: self.sapi_called.append(text) or _fake_audio(out),
            ),
        )

    def test_off_never_touches_local_component(self):
        counter = {"calls": 0}
        engine = self._engine(mode="off")
        engine._synth_once = self._cloud_ok(counter)
        path, _ = asyncio.run(engine.synth_cued("проверка"))
        self.assertTrue(path.endswith(".mp3"), path)
        self.assertEqual(FakeLocalVoice.instances, [], "выключенный клон не должен даже создаваться")
        Path(path).unlink()

    def test_component_absent_cloud_works_as_before(self):
        FakeLocalVoice.available_ok = False
        counter = {"calls": 0}
        engine = self._engine()
        engine._synth_once = self._cloud_ok(counter)
        path, _ = asyncio.run(engine.synth_cued("проверка"))
        self.assertTrue(path.endswith(".mp3"), path)
        self.assertEqual(counter["calls"], 1)
        self.assertTrue(
            all(not item.said for item in FakeLocalVoice.instances),
            "клон не должен синтезировать, когда облако работает",
        )
        Path(path).unlink()

    def test_cloud_failure_goes_to_local_clone(self):
        counter = {"calls": 0}
        engine = self._engine()
        engine._synth_once = self._cloud_boom(counter)
        with self.assertLogs("kara.tts", level="INFO") as logs:
            with self._sapi()[0], self._sapi()[1]:
                path, words = asyncio.run(engine.synth_cued("проверка клона"))
        self.assertTrue(path.endswith(".wav"), "ожидался звук клона: %s" % path)
        self.assertEqual(words, [], "у клона нет меток слов")
        self.assertEqual(FakeLocalVoice.instances[0].said, ["проверка клона"])
        self.assertIn("клон Светланы", "\n".join(logs.output))
        self.assertFalse(engine.used_fallback, "клон — не запасной голос Windows")
        self.assertEqual(self.sapi_called, [], "SAPI не нужен, если клон ответил")
        import soundfile as sf

        data, rate = sf.read(path)
        self.assertEqual(int(rate), 24000)
        self.assertGreater(len(data), 0)
        Path(path).unlink()

    def test_local_failure_falls_to_windows_voice(self):
        FakeLocalVoice.health_payload = {"ok": False}
        counter = {"calls": 0}
        engine = self._engine()
        engine._synth_once = self._cloud_boom(counter)
        with self.assertLogs("kara.tts", level="INFO") as logs:
            with self._sapi()[0], self._sapi()[1]:
                path, _ = asyncio.run(engine.synth_cued("проверка"))
        self.assertTrue(path.endswith(".wav"), path)
        self.assertEqual(self.sapi_called, ["проверка"], "должна была сработать SAPI")
        self.assertTrue(engine.used_fallback)
        self.assertIn("нездоров", "\n".join(logs.output))
        Path(path).unlink()

    def test_local_say_no_audio_falls_to_windows_voice(self):
        FakeLocalVoice.say_result = None  # как 500/таймаут: звука нет
        counter = {"calls": 0}
        engine = self._engine()
        engine._synth_once = self._cloud_boom(counter)
        with self.assertLogs("kara.tts", level="INFO") as logs:
            with self._sapi()[0], self._sapi()[1]:
                path, _ = asyncio.run(engine.synth_cued("проверка"))
        self.assertEqual(self.sapi_called, ["проверка"])
        self.assertIn("не дал звука", "\n".join(logs.output))
        Path(path).unlink()

    def test_always_never_calls_cloud(self):
        counter = {"calls": 0}
        engine = self._engine(mode="always")
        engine._synth_once = self._cloud_boom(counter)
        with self._sapi()[0], self._sapi()[1]:
            path, _ = asyncio.run(engine.synth_cued("только клон"))
        self.assertEqual(counter["calls"], 0, "в режиме always облако не вызывается")
        self.assertTrue(path.endswith(".wav"), path)
        self.assertEqual(FakeLocalVoice.instances[0].said, ["только клон"])
        Path(path).unlink()

    def test_breaker_open_uses_local_clone_not_windows_voice(self):
        counter = {"calls": 0}
        engine = self._engine()
        engine._synth_once = self._cloud_boom(counter)
        engine._blocked_until = time.monotonic() + 60.0  # предохранитель открыт
        with self.assertLogs("kara.tts", level="INFO"):
            with self._sapi()[0], self._sapi()[1]:
                path, _ = asyncio.run(engine.synth_cued("приступ облака"))
        self.assertEqual(counter["calls"], 0, "при открытом предохранителе облако не трогаем")
        self.assertTrue(path.endswith(".wav"), path)
        self.assertEqual(FakeLocalVoice.instances[0].said, ["приступ облака"])
        self.assertEqual(self.sapi_called, [], "клон есть — SAPI не нужна")
        Path(path).unlink()

    def test_breaker_open_without_component_uses_windows_voice(self):
        FakeLocalVoice.available_ok = False
        engine = self._engine()
        engine._blocked_until = time.monotonic() + 60.0
        with self._sapi()[0], self._sapi()[1]:
            path, _ = asyncio.run(engine.synth_cued("без клона"))
        self.assertEqual(self.sapi_called, ["без клона"])
        Path(path).unlink()

    def test_warmup_warms_local_component(self):
        engine = self._engine()
        engine._synth_once = self._cloud_ok({"calls": 0})

        async def drain():
            return await engine.warmup()

        asyncio.run(drain())
        self.assertTrue(FakeLocalVoice.instances[0].warmed, "клон должен прогреваться при старте")

    def test_always_warmup_does_not_warm_cloud(self):
        counter = {"calls": 0}
        engine = self._engine(mode="always")
        engine._synth_once = self._cloud_boom(counter)

        async def drain():
            return await engine.warmup()

        asyncio.run(drain())
        self.assertEqual(counter["calls"], 0, "в режиме always облако не греем")
        self.assertTrue(FakeLocalVoice.instances[0].warmed)


class LocalVoiceClientTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Разбор ответа службы: сырой float32le, моно, 24 кГц (без конвертаций)."""

    def _client(self, directory):
        return tts_mod.LocalVoice(str(directory))

    def _service(self, client, status=200, headers=None, body=b""):
        return mock.patch.object(
            client, "_request", lambda path, payload=None, timeout=None: (status, headers or {}, body)
        )

    def test_pcm_is_float32le_24k(self):
        import numpy

        samples = numpy.array([0.0, 0.5, -0.5, 1.0], dtype="<f4")
        client = self._client(self.tmp)
        with self._service(client, 200, {"X-Audio-Rate": "24000"}, samples.tobytes()):
            pcm, rate = client.say_pcm("проверка")
        self.assertEqual(rate, 24000)
        self.assertEqual(len(pcm), 4)
        self.assertAlmostEqual(float(pcm[3]), 1.0, places=5)
        self.assertEqual(str(pcm.dtype), "float32")

    def test_rate_defaults_to_24000_without_header(self):
        import numpy

        client = self._client(self.tmp)
        with self._service(client, 200, {}, numpy.zeros(8, dtype="<f4").tobytes()):
            _pcm, rate = client.say_pcm("проверка")
        self.assertEqual(rate, 24000)

    def test_service_error_returns_none(self):
        client = self._client(self.tmp)
        with self._service(client, 500, {}, b'{"ok":false}'):
            self.assertIsNone(client.say_pcm("проверка"))

    def test_component_absent_without_folder(self):
        client = self._client(self.tmp / "нет-такой-папки")
        self.assertFalse(client.available())

    def test_component_present_with_external_python(self):
        folder = self.tmp / "voice-local"
        folder.mkdir()
        (folder / tts_mod.LOCAL_VOICE_TOKEN).write_text("токен\n", encoding="utf-8")
        client = self._client(folder)
        with mock.patch.dict(tts_mod.os.environ, {"KARA_LOCAL_VOICE_PYTHON": ""}):
            self.assertFalse(client.available(), "без python компонента нет")
        external = self.tmp / "python.exe"
        external.write_bytes(b"x")
        with mock.patch.dict(tts_mod.os.environ, {"KARA_LOCAL_VOICE_PYTHON": str(external)}):
            self.assertTrue(client.available(), "внешний python — рабочий путь, так и живём")


class LocalWarmupTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Фоновый прогрев клона и его простой (task-101).

    Замеры 20.11.2026: загрузка модели 11–31 с, выгрузка на 181–183 с простоя —
    пауза в разговоре наказывала следующий ответ. Теперь модель греется в фоне
    в начале хода, а простой настраивается из окна.
    """

    def setUp(self):
        super().setUp()
        FakeLocalVoice.instances = []
        FakeLocalVoice.available_ok = True
        FakeLocalVoice.health_payload = {"ok": True, "loaded": False}
        FakeLocalVoice.health_error = None
        #: Настоящий клиент — для проверки HTTP-разбора (ниже он подменён).
        self.real_local_voice = tts_mod.LocalVoice
        patcher = mock.patch.object(tts_mod, "LocalVoice", FakeLocalVoice)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _engine(self, mode="fallback"):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural", local_voice=mode)
        engine.cache_enabled = False
        return engine

    def _wait_warm(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if FakeLocalVoice.instances and FakeLocalVoice.instances[0].warmed:
                return True
            time.sleep(0.02)
        return bool(FakeLocalVoice.instances and FakeLocalVoice.instances[0].warmed)

    def test_unloaded_model_is_warmed_in_background_without_waiting(self):
        engine = self._engine()
        started = time.perf_counter()
        kicked = engine.kick_local_warmup()
        elapsed = time.perf_counter() - started
        self.assertTrue(kicked)
        self.assertLess(elapsed, 1.0, "ход не должен ждать прогрев (фоновый прогрев идёт позже): %.2f с" % elapsed)
        self.assertTrue(self._wait_warm(), "модель так и не прогрелась в фоне")
        self.assertEqual(FakeLocalVoice.instances[0].health_calls, 1)

    def test_loaded_model_is_not_warmed(self):
        FakeLocalVoice.health_payload = {"ok": True, "loaded": True}
        engine = self._engine()
        self.assertTrue(engine.kick_local_warmup())
        time.sleep(0.15)
        self.assertFalse(FakeLocalVoice.instances[0].warmed, "загруженную модель не греем заново")

    def test_without_component_nothing_is_called(self):
        FakeLocalVoice.available_ok = False
        engine = self._engine()
        self.assertFalse(engine.kick_local_warmup())
        self.assertFalse(engine.push_local_idle(5))

    def test_warm_error_does_not_break_turn(self):
        FakeLocalVoice.health_payload = {"ok": True, "loaded": False}
        engine = self._engine()
        self.assertTrue(engine.kick_local_warmup())
        FakeLocalVoice.instances[0].warm_error = RuntimeError("служба упала")
        time.sleep(0.2)
        self.assertFalse(engine._local_warming, "флаг прогрева должен сняться")

    def test_health_error_is_swallowed(self):
        FakeLocalVoice.health_error = RuntimeError("нет связи")
        engine = self._engine()
        self.assertTrue(engine.kick_local_warmup())
        time.sleep(0.2)
        self.assertFalse(FakeLocalVoice.instances[0].warmed)

    # --- упавшую службу ядро поднимает само (живой случай 28.11.2026) --------

    def test_dead_service_is_started_by_core(self):
        """Службу погасило обновление и не подняло — ядро обязано заметить это
        и поднять её само, а не молчать встроенным голосом до перезагрузки."""
        FakeLocalVoice.health_payload = {}
        engine = self._engine()
        started = []
        engine._start_local_service = lambda: (started.append(True), True)[1]
        self.assertTrue(engine.kick_local_warmup())
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not started:
            time.sleep(0.02)
        self.assertTrue(started, "ядро не попыталось поднять упавшую службу")
        self.assertFalse(
            FakeLocalVoice.instances[0].warmed, "греть нечего: службы нет"
        )

    def test_start_runs_start_script_and_keeps_cooldown(self):
        import shutil
        import tempfile

        folder = Path(tempfile.mkdtemp(prefix="kara_voice_start_"))
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "start.ps1").write_text("# запуск службы", encoding="utf-8")
        engine = self._engine()
        engine._local = mock.Mock(directory=folder)

        with mock.patch.object(tts_mod.subprocess, "Popen") as popen:
            self.assertTrue(engine._start_local_service())
            self.assertFalse(
                engine._start_local_service(), "второй подъём — только после паузы"
            )
        self.assertEqual(popen.call_count, 1, "служба поднимается один раз за паузу")
        argv = " ".join(str(part) for part in popen.call_args[0][0])
        self.assertIn("start.ps1", argv)

    def test_without_start_script_there_is_nothing_to_start(self):
        import shutil
        import tempfile

        folder = Path(tempfile.mkdtemp(prefix="kara_voice_nostart_"))
        self.addCleanup(shutil.rmtree, folder, True)
        engine = self._engine()
        engine._local = mock.Mock(directory=folder)
        with mock.patch.object(tts_mod.subprocess, "Popen") as popen:
            self.assertFalse(engine._start_local_service())
        popen.assert_not_called()
        self.assertFalse(engine._local_warming)

    def test_health_is_checked_no_more_than_once_per_interval(self):
        engine = self._engine()
        self.assertTrue(engine.kick_local_warmup())
        self._wait_warm()
        self.assertFalse(engine.kick_local_warmup(), "второй раз в окне интервала не проверяем")
        self.assertEqual(FakeLocalVoice.instances[0].health_calls, 1)

    def test_idle_is_pushed_as_seconds(self):
        engine = self._engine()
        self.assertTrue(engine.push_local_idle(7))
        self.assertEqual(FakeLocalVoice.instances[0].idle_seconds, [420])

    def test_idle_ignores_garbage(self):
        engine = self._engine()
        self.assertFalse(engine.push_local_idle("ерунда"))
        self.assertFalse(engine.push_local_idle(0))
        self.assertTrue(
            all(not item.idle_seconds for item in FakeLocalVoice.instances),
            "мусор не должен уходить в компонент",
        )

    def test_idle_unknown_endpoint_is_not_an_error(self):
        """Старый компонент без /idle: 404 — просто живём дальше."""
        with mock.patch.object(tts_mod, "LocalVoice", self.real_local_voice):
            client = tts_mod.LocalVoice(str(self.tmp))
            with mock.patch.object(
                client, "_request", lambda path, payload=None, timeout=None: (404, {}, b"")
            ):
                self.assertFalse(client.idle(300))

    def test_core_pushes_idle_on_settings_change(self):
        """Ядро выставляет простой при применении настроек (и при старте)."""
        from core import main as main_mod

        engine = self._engine()
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = engine
        kara.settings = {}
        kara.apply_voice_policy(
            {"local_voice": "fallback", "local_voice_dir": "", "local_voice_idle": 3}
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not FakeLocalVoice.instances[0].idle_seconds:
            time.sleep(0.02)
        self.assertEqual(FakeLocalVoice.instances[0].idle_seconds, [180])

    def test_core_does_not_push_idle_when_voice_off(self):
        from core import main as main_mod

        engine = self._engine(mode="off")
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = engine
        kara.settings = {}
        kara.apply_voice_policy({"local_voice": "off", "local_voice_idle": 3})
        time.sleep(0.15)
        self.assertTrue(
            all(not item.idle_seconds for item in FakeLocalVoice.instances),
            "при выключенном голосе простой в компонент не шлём",
        )


class FragmentSplitTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Дробление ответа на фрагменты для локального синтеза (task-104)."""

    def test_three_sentences(self):
        parts = tts_mod.split_for_local_stream("Привет. Как дела? Всё хорошо.")
        self.assertEqual(parts, ["Привет.", "Как дела?", "Всё хорошо."])

    def test_short_answer_is_one_fragment(self):
        self.assertEqual(tts_mod.split_for_local_stream("Готово."), ["Готово."])

    def test_long_sentence_is_cut_by_commas(self):
        text = ("Я проверила обновления, посмотрела журнал системы, сверила даты "
                "последних записей, и оказалось, что всё в порядке, обновлений нет.")
        parts = tts_mod.split_for_local_stream(text, limit=60)
        self.assertGreater(len(parts), 1, "длинное предложение должно дробиться")
        self.assertTrue(all(len(part) <= 80 for part in parts), [len(p) for p in parts])
        self.assertEqual(" ".join(parts).replace("  ", " "), text)

    def test_very_long_without_separators_is_cut_by_words(self):
        parts = tts_mod.split_for_local_stream("слово " * 80, limit=100)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 120 for part in parts))

    def test_empty_text(self):
        self.assertEqual(tts_mod.split_for_local_stream("   "), [])
        self.assertEqual(tts_mod.split_for_local_stream(None), [])

    def test_emoji_only_fragment_is_skipped(self):
        """«🌿» отдельным фрагментом не идёт в синтез (иначе служба отвечала 500)."""
        text = ("Хорошо, Танечка, иди спокойно. Как Володя придёт и разберётся "
                "с окном — я на месте. 🌿")
        parts = tts_mod.split_for_local_stream(text)
        self.assertEqual(parts, ["Хорошо, Танечка, иди спокойно.",
                                 "Как Володя придёт и разберётся с окном — я на месте."])

    def test_speakable(self):
        self.assertTrue(tts_mod.speakable("Готово."))
        self.assertTrue(tts_mod.speakable("ok"))
        self.assertTrue(tts_mod.speakable("1 250"))
        self.assertFalse(tts_mod.speakable("🌿"))
        self.assertFalse(tts_mod.speakable("…"))
        self.assertFalse(tts_mod.speakable("—"))
        self.assertFalse(tts_mod.speakable("   "))

    def test_emoji_only_answer_is_not_split(self):
        self.assertEqual(tts_mod.split_for_local_stream(" 🌿 "), [])


class ApproximateWordMarksTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Приблизительные метки слов для локального голоса (task-106).

    Локальные движки не отдают WordBoundary, поэтому окну нужна хоть какая-то
    шкала: иначе губы двигаются случайной «болтовнёй».
    """

    def test_marks_match_words_in_order(self):
        marks = tts_mod.approximate_word_marks("Я проверила обновления системы.", 2.4)
        self.assertEqual(
            [m["w"] for m in marks], ["Я", "проверила", "обновления", "системы."]
        )

    def test_t_is_monotone_and_starts_at_zero(self):
        marks = tts_mod.approximate_word_marks("Раз два три четыре", 2.0)
        self.assertEqual(marks[0]["t"], 0.0)
        for earlier, later in zip(marks, marks[1:]):
            self.assertLess(earlier["t"], later["t"])
            self.assertGreater(earlier["d"], 0.0)

    def test_sum_of_durations_matches_audio(self):
        for duration in (0.4, 1.0, 2.4, 7.5):
            with self.subTest(duration=duration):
                marks = tts_mod.approximate_word_marks("Раз два три четыре пять", duration)
                total = sum(m["d"] for m in marks)
                self.assertAlmostEqual(total, duration, delta=0.02)
                last_end = marks[-1]["t"] + marks[-1]["d"]
                self.assertAlmostEqual(last_end, duration, delta=0.02)

    def test_longer_words_get_more_time(self):
        marks = tts_mod.approximate_word_marks("Я проверила", 1.0)
        self.assertGreater(marks[1]["d"], marks[0]["d"], "длинное слово звучит дольше")

    def test_every_word_gets_a_minimum(self):
        marks = tts_mod.approximate_word_marks("а б в г д е ж з и к л м н о п р", 0.2)
        self.assertTrue(all(m["d"] > 0 for m in marks))
        self.assertAlmostEqual(sum(m["d"] for m in marks), 0.2, delta=0.02)

    def test_offset_accumulates_across_fragments(self):
        first = tts_mod.approximate_word_marks("Первое предложение.", 1.0)
        second = tts_mod.approximate_word_marks("Второе предложение.", 1.0, offset=1.0)
        self.assertEqual(second[0]["t"], 1.0, "второй фрагмент не должен начинаться с нуля")
        self.assertGreater(second[0]["t"], first[-1]["t"])

    def test_empty_text_or_silence_gives_no_marks(self):
        self.assertEqual(tts_mod.approximate_word_marks("   ", 1.0), [])
        self.assertEqual(tts_mod.approximate_word_marks("", 1.0), [])
        self.assertEqual(tts_mod.approximate_word_marks("Слово", 0.0), [])
        self.assertEqual(tts_mod.approximate_word_marks(None, 1.0), [])

    def test_marks_are_rounded_to_milliseconds(self):
        marks = tts_mod.approximate_word_marks("Раз два три", 1.234)
        for mark in marks:
            self.assertEqual(round(mark["t"], 3), mark["t"])
            self.assertEqual(round(mark["d"], 3), mark["d"])


class LocalFragmentStreamTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Локальный поток по фрагментам: первый звук не ждёт остальных (task-104)."""

    TEXT = "Первое предложение. Второе предложение. Третье предложение."

    def setUp(self):
        super().setUp()
        FakeLocalVoice.instances = []
        FakeLocalVoice.available_ok = True
        FakeLocalVoice.health_payload = {"ok": True, "loaded": True}
        FakeLocalVoice.say_result = _pcm(0.05)
        #: Подменяем синтез у класса-двойника, поэтому возвращаем как было:
        #: иначе подмена утечёт в другие проверки файла.
        original_say = FakeLocalVoice.say_pcm
        self.addCleanup(lambda: setattr(FakeLocalVoice, "say_pcm", original_say))
        patcher = mock.patch.object(tts_mod, "LocalVoice", FakeLocalVoice)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _engine(self, mode="always"):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural", local_voice=mode)
        engine.cache_enabled = False
        return engine

    async def _drain(self, engine, text):
        chunks = []
        async for chunk in engine.synth_stream(text):
            chunks.append(chunk)
        return chunks

    def test_first_fragment_goes_out_without_waiting_for_second(self):
        """Первый фрагмент играется, пока второй ещё синтезируется."""
        engine = self._engine()
        release = threading.Event()
        said = []

        def say(text, timeout=None):
            said.append(text)
            if len(said) == 2:
                # Второй фрагмент «синтезируется долго»: если бы поток ждал его
                # перед первым звуком, эта проверка не дошла бы до конца.
                release.wait(2.0)
            return _pcm(0.05)

        FakeLocalVoice.say_pcm = staticmethod(say)

        async def scenario():
            gen = engine.synth_stream(self.TEXT)
            first = await asyncio.wait_for(anext(gen), timeout=1.0)
            started = list(said)
            release.set()
            rest = [chunk async for chunk in gen]
            return first, started, rest

        first, started, rest = asyncio.run(scenario())
        self.assertIsNotNone(first)
        self.assertEqual(started[0], "Первое предложение.", "первым ушло не первое предложение")
        self.assertEqual(len(rest), 2, "ожидались ещё два фрагмента")
        self.assertEqual(
            said, ["Первое предложение.", "Второе предложение.", "Третье предложение."]
        )

    def test_order_of_fragments_is_strict(self):
        engine = self._engine()
        said = []
        FakeLocalVoice.say_pcm = staticmethod(
            lambda text, timeout=None: said.append(text) or _pcm(0.02)
        )
        chunks = asyncio.run(self._drain(engine, self.TEXT))
        self.assertEqual(len(chunks), 3)
        self.assertEqual(
            said, ["Первое предложение.", "Второе предложение.", "Третье предложение."]
        )
        self.assertEqual(engine.last_stream_remainder, "")

    def test_error_on_second_fragment_leaves_remainder(self):
        engine = self._engine()
        calls = []

        def say(text, timeout=None):
            calls.append(text)
            if text == "Второе предложение.":
                raise RuntimeError("служба упала")
            return _pcm(0.02)

        FakeLocalVoice.say_pcm = staticmethod(say)
        with self.assertLogs("kara.tts", level="INFO") as logs:
            chunks = asyncio.run(self._drain(engine, self.TEXT))
        self.assertEqual(len(chunks), 1, "первый фрагмент должен был прозвучать")
        self.assertTrue(engine.last_stream_broken, "вызывающий должен добрать остаток")
        self.assertEqual(engine.last_stream_remainder, "Второе предложение. Третье предложение.")
        self.assertIn("остаток", "\n".join(logs.output).lower())

    def test_error_on_first_fragment_gives_full_text_as_remainder(self):
        engine = self._engine()

        def say(text, timeout=None):
            raise RuntimeError("служба упала")

        FakeLocalVoice.say_pcm = staticmethod(say)
        chunks = asyncio.run(self._drain(engine, self.TEXT))
        self.assertEqual(chunks, [])
        self.assertFalse(engine.last_stream_broken, "звука не было — поток не «оборвался»")
        self.assertEqual(engine.last_stream_remainder, self.TEXT)

    def test_short_answer_streams_as_one_fragment(self):
        engine = self._engine()
        chunks = asyncio.run(self._drain(engine, "Готово."))
        self.assertEqual(len(chunks), 1)
        self.assertEqual(engine.last_stream_remainder, "")

    def test_component_absent_gives_remainder_for_next_step(self):
        FakeLocalVoice.available_ok = False
        engine = self._engine()
        chunks = asyncio.run(self._drain(engine, self.TEXT))
        self.assertEqual(chunks, [])
        self.assertEqual(engine.last_stream_remainder, self.TEXT)

    # --- метки слов (task-106) ---------------------------------------------

    def test_stream_fills_word_marks_for_every_word(self):
        engine = self._engine()
        asyncio.run(self._drain(engine, self.TEXT))
        words = [mark["w"] for mark in engine.last_stream_words]
        self.assertEqual(
            len(words), len(self.TEXT.split()), "меток должно быть по числу слов"
        )
        for expected, mark in zip(self.TEXT.split(), engine.last_stream_words):
            self.assertEqual(mark["w"], expected, "порядок слов должен сохраниться")

    def test_marks_accumulate_across_fragments(self):
        engine = self._engine()
        asyncio.run(self._drain(engine, self.TEXT))
        marks = engine.last_stream_words
        self.assertEqual(marks[0]["t"], 0.0)
        for earlier, later in zip(marks, marks[1:]):
            self.assertLessEqual(earlier["t"], later["t"])
        # Второй фрагмент начинается не с нуля: его первое слово идёт после
        # первого фрагмента.
        second_fragment_word = next(m for m in marks if m["w"] == "Второе")
        self.assertGreater(second_fragment_word["t"], 0.0)
        # Сумма длительностей сходится с длительностью всего звука.
        total = sum(m["d"] for m in marks)
        self.assertAlmostEqual(total, 3 * 0.05, delta=0.05)

    def test_marks_are_ready_for_the_window_portion_sender(self):
        """`last_stream_words` растёт по фрагментам — окно получает их через append.

        Сам механизм отправки (`send_talking(..., append=True)`) уже проверен в
        tests/test_tts_streaming.py: здесь важно, что локальный путь наполняет
        ровно то поле, из которого его читает speak().
        """
        engine = self._engine()
        seen = []
        gen = engine.synth_stream(self.TEXT)

        async def drain():
            async for _chunk in gen:
                seen.append(len(engine.last_stream_words))

        asyncio.run(drain())
        self.assertEqual(len(seen), 3, "три фрагмента — три порции слов")
        self.assertEqual(seen, sorted(seen), "список слов должен только расти")
        self.assertLess(seen[0], seen[-1])


class LocalTimeoutTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Предел ожидания локального синтеза (правка 21.11.2026).

    Живая жалоба владельца: модель клона выгрузилась по простою (887 с > 300 с),
    пришёл запрос, началась загрузка — и прежние 25 с истекли раньше, чем пришёл
    звук. В режиме «только локальный» облака в цепочке нет, поэтому владелец
    сразу услышал встроенный голос Windows.
    """

    def setUp(self):
        super().setUp()
        FakeLocalVoice.instances = []
        FakeLocalVoice.available_ok = True
        FakeLocalVoice.health_payload = {"ok": True, "loaded": True}
        FakeLocalVoice.say_result = _pcm(0.05)
        self.sapi_called = []
        #: Подменяем синтез у класса-двойника — возвращаем как было, иначе
        #: подмена утечёт в другие проверки файла.
        original_say = FakeLocalVoice.say_pcm
        self.addCleanup(lambda: setattr(FakeLocalVoice, "say_pcm", original_say))
        patcher = mock.patch.object(tts_mod, "LocalVoice", FakeLocalVoice)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _engine(self, mode="always"):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural", local_voice=mode)
        engine.cache_enabled = False
        return engine

    def _sapi(self):
        return (
            mock.patch.object(tts_mod, "sapi_available", lambda: True),
            mock.patch.object(
                tts_mod,
                "sapi_wav",
                lambda text, out: self.sapi_called.append(text) or _fake_audio(out),
            ),
        )

    def test_timeout_covers_model_load_and_synthesis(self):
        """Загрузка после простоя до 30 с + синтез до 3 с должны укладываться."""
        self.assertGreaterEqual(
            tts_mod.LOCAL_VOICE_SAY_TIMEOUT,
            30.0 + 3.0,
            "предел обязан покрывать загрузку модели и синтез",
        )
        self.assertGreaterEqual(tts_mod.LOCAL_VOICE_SAY_TIMEOUT_WARM, 30.0)
        self.assertLess(
            tts_mod.LOCAL_VOICE_SAY_TIMEOUT_WARM,
            tts_mod.LOCAL_VOICE_SAY_TIMEOUT,
            "первому фрагменту (он платит за загрузку) предел больше",
        )

    def test_delayed_answer_does_not_fall_back_to_windows_voice(self):
        """Медленный, но живой клон — не повод менять голос."""
        engine = self._engine()
        FakeLocalVoice.say_pcm = staticmethod(
            lambda text, timeout=None: (time.sleep(0.4), _pcm(0.05))[1]
        )
        with mock.patch.object(tts_mod, "LOCAL_VOICE_SAY_TIMEOUT", 1.5), mock.patch.object(
            tts_mod, "LOCAL_VOICE_SAY_TIMEOUT_WARM", 1.5
        ):
            with self._sapi()[0], self._sapi()[1]:
                path, _ = asyncio.run(engine.synth_cued("Медленный, но живой клон."))
        self.assertTrue(path.endswith(".wav"), "ожидался звук клона: %s" % path)
        self.assertEqual(self.sapi_called, [], "встроенный голос тут не нужен")
        self.assertFalse(engine.used_fallback)
        Path(path).unlink()

    def test_silent_component_still_falls_back(self):
        """А тот, кто не отвечает вовсе, по-прежнему уступает место SAPI."""
        engine = self._engine()
        FakeLocalVoice.say_pcm = staticmethod(
            lambda text, timeout=None: (time.sleep(0.5), _pcm(0.05))[1]
        )
        with mock.patch.object(tts_mod, "LOCAL_VOICE_SAY_TIMEOUT", 0.15), mock.patch.object(
            tts_mod, "LOCAL_VOICE_SAY_TIMEOUT_WARM", 0.15
        ):
            with self.assertLogs("kara.tts", level="INFO") as logs:
                with self._sapi()[0], self._sapi()[1]:
                    path, _ = asyncio.run(engine.synth_cued("Клон молчит."))
        self.assertEqual(self.sapi_called, ["Клон молчит."], "должна была сработать SAPI")
        self.assertIn("не ответил за", "\n".join(logs.output))
        Path(path).unlink()

    def test_long_wait_is_explained_in_the_journal(self):
        """По журналу должно быть видно причину: «клон загружает модель»."""
        engine = self._engine()
        FakeLocalVoice.say_pcm = staticmethod(
            lambda text, timeout=None: (time.sleep(0.3), _pcm(0.05))[1]
        )
        with mock.patch.object(tts_mod, "LOCAL_VOICE_SLOW_WARN", 0.05), mock.patch.object(
            tts_mod, "LOCAL_VOICE_SAY_TIMEOUT", 1.5
        ):
            with self.assertLogs("kara.tts", level="INFO") as logs:
                chunks = []
                async def drain():
                    async for chunk in engine.synth_stream("Клон грузит модель."):
                        chunks.append(chunk)
                asyncio.run(drain())
        self.assertTrue(chunks, "звук клона должен был дойти")
        self.assertIn("загружает модель", "\n".join(logs.output))

    def test_stream_timeout_leaves_remainder_for_next_step(self):
        """Обрыв по таймауту на потоке: остаток уходит следующей ступенью."""
        engine = self._engine()
        FakeLocalVoice.say_pcm = staticmethod(
            lambda text, timeout=None: (time.sleep(0.5), _pcm(0.05))[1]
        )
        with mock.patch.object(tts_mod, "LOCAL_VOICE_SAY_TIMEOUT", 0.15), mock.patch.object(
            tts_mod, "LOCAL_VOICE_SAY_TIMEOUT_WARM", 0.15
        ):
            chunks = []

            async def drain():
                async for chunk in engine.synth_stream("Первое. Второе."):
                    chunks.append(chunk)

            asyncio.run(drain())
        self.assertEqual(chunks, [])
        self.assertEqual(engine.last_stream_remainder, "Первое. Второе.")


class LocalEngineTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Выбор движка локального голоса (task-107): XTTS / F5."""

    def setUp(self):
        super().setUp()
        FakeLocalVoice.instances = []
        FakeLocalVoice.available_ok = True
        FakeLocalVoice.health_payload = {"ok": True, "loaded": True}
        self.real_local_voice = tts_mod.LocalVoice
        patcher = mock.patch.object(tts_mod, "LocalVoice", FakeLocalVoice)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _engine(self, mode="fallback"):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural", local_voice=mode)
        engine.cache_enabled = False
        return engine

    def test_engine_is_pushed_to_component(self):
        engine = self._engine()
        self.assertTrue(engine.push_local_engine("f5-ru"))
        self.assertEqual(FakeLocalVoice.instances[0].engine_names, ["f5-ru"])

    def test_engine_name_is_normalized(self):
        engine = self._engine()
        engine.push_local_engine("  F5-RU  ")
        self.assertEqual(FakeLocalVoice.instances[0].engine_names, ["f5-ru"])

    def test_empty_engine_is_ignored(self):
        engine = self._engine()
        self.assertFalse(engine.push_local_engine(""))
        self.assertFalse(engine.push_local_engine(None))

    def test_without_component_nothing_is_called(self):
        FakeLocalVoice.available_ok = False
        engine = self._engine()
        self.assertFalse(engine.push_local_engine("f5-ru"))

    def test_old_component_without_endpoint_is_not_an_error(self):
        """Старый компонент отвечает 404 на /engine — просто живём дальше."""
        with mock.patch.object(tts_mod, "LocalVoice", self.real_local_voice):
            client = tts_mod.LocalVoice(str(self.tmp))
            with mock.patch.object(
                client, "_request", lambda path, payload=None, timeout=None: (404, {}, b"")
            ):
                self.assertFalse(client.engine("f5-ru"))

    def test_core_pushes_engine_on_settings_change(self):
        from core import main as main_mod

        engine = self._engine()
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = engine
        kara.settings = {}
        kara.apply_voice_policy(
            {"local_voice": "fallback", "local_voice_engine": "f5-ru", "local_voice_idle": 5}
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not FakeLocalVoice.instances[0].engine_names:
            time.sleep(0.02)
        self.assertEqual(FakeLocalVoice.instances[0].engine_names, ["f5-ru"])

    def test_core_does_not_push_engine_when_voice_off(self):
        from core import main as main_mod

        engine = self._engine(mode="off")
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = engine
        kara.settings = {}
        kara.apply_voice_policy({"local_voice": "off", "local_voice_engine": "f5-ru"})
        time.sleep(0.15)
        self.assertTrue(
            all(not item.engine_names for item in FakeLocalVoice.instances),
            "при выключенном голосе движок в компонент не шлём",
        )


class LocalTuningTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Скорость речи и тембр клона (task-110): отправка в компонент."""

    def setUp(self):
        super().setUp()
        FakeLocalVoice.instances = []
        FakeLocalVoice.available_ok = True
        FakeLocalVoice.health_payload = {"ok": True, "loaded": True}
        self.real_local_voice = tts_mod.LocalVoice
        patcher = mock.patch.object(tts_mod, "LocalVoice", FakeLocalVoice)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _engine(self, mode="fallback"):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural", local_voice=mode)
        engine.cache_enabled = False
        return engine

    def test_speed_and_timbre_are_pushed(self):
        engine = self._engine()
        self.assertTrue(engine.push_local_tuning(0.9, "question"))
        instance = FakeLocalVoice.instances[0]
        self.assertEqual(instance.speeds, [0.9])
        self.assertEqual(instance.references, ["question"])

    def test_timbre_name_is_normalized(self):
        engine = self._engine()
        engine.push_local_tuning(0.85, "  CALM  ")
        self.assertEqual(FakeLocalVoice.instances[0].references, ["calm"])

    def test_without_component_nothing_is_called(self):
        FakeLocalVoice.available_ok = False
        engine = self._engine()
        self.assertFalse(engine.push_local_tuning(0.9, "question"))

    def test_old_component_without_endpoints_is_not_an_error(self):
        """Старый компонент отвечает 404 на /speed и /reference — не беда."""
        with mock.patch.object(tts_mod, "LocalVoice", self.real_local_voice):
            client = tts_mod.LocalVoice(str(self.tmp))
            with mock.patch.object(
                client, "_request", lambda path, payload=None, timeout=None: (404, {}, b"")
            ):
                self.assertFalse(client.speed(0.9))
                self.assertFalse(client.reference("question"))

    def test_core_pushes_tuning_on_settings_change(self):
        from core import main as main_mod

        engine = self._engine()
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = engine
        kara.settings = {}
        kara.apply_voice_policy(
            {
                "local_voice": "fallback",
                "local_voice_speed": 0.9,
                "local_voice_timbre": "calm",
            }
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not FakeLocalVoice.instances[0].speeds:
            time.sleep(0.02)
        instance = FakeLocalVoice.instances[0]
        self.assertEqual(instance.speeds, [0.9])
        self.assertEqual(instance.references, ["calm"])

    def test_core_does_not_push_tuning_when_voice_off(self):
        from core import main as main_mod

        engine = self._engine(mode="off")
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = engine
        kara.settings = {}
        kara.apply_voice_policy(
            {"local_voice": "off", "local_voice_speed": 0.9, "local_voice_timbre": "calm"}
        )
        time.sleep(0.15)
        self.assertTrue(
            all(not item.speeds and not item.references for item in FakeLocalVoice.instances),
            "при выключенном голосе скорость и тембр не шлём",
        )


class CloudRetryTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Обрыв службы лечится повтором внутри edge-tts, а не отказом Кары.

    Живая жалоба владельца 30.11.2026: «часто облачный голос отваливается».
    Замер: с нашими параметрами 1 отказ из 6, ошибка «No audio was received».
    Причина — до 7.4 edge-tts НЕ повторяла оборванное соединение вовсе, а обрывы
    у службы идут окнами; каждый обрыв становился отказом и щёлкал предохранителем.
    """

    def test_client_gets_retry_parameters(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        seen = {}

        class FakeCommunicate:
            def __init__(self, text, voice, **kwargs):
                seen.update(kwargs)

        import types

        with mock.patch.dict(
            "sys.modules", {"edge_tts": types.SimpleNamespace(Communicate=FakeCommunicate)}
        ):
            engine._communicate("привет")
        self.assertEqual(seen.get("max_retries"), tts_mod.CLOUD_RETRIES)
        self.assertEqual(seen.get("retry_delay"), tts_mod.CLOUD_RETRY_DELAY)
        self.assertEqual(seen.get("receive_timeout"), tts_mod.STREAM_RECEIVE_TIMEOUT)

    def test_old_library_without_retries_still_speaks(self):
        """Старая edge-tts повторов не знает — облако обязано работать без них."""
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        seen = {}

        class OldCommunicate:
            def __init__(self, text, voice, boundary=None, connect_timeout=None,
                         receive_timeout=None):
                seen["called"] = True

        import types

        with mock.patch.dict(
            "sys.modules", {"edge_tts": types.SimpleNamespace(Communicate=OldCommunicate)}
        ):
            engine._communicate("привет")
        self.assertTrue(seen.get("called"), "старая версия должна получить вызов")

    def test_outage_classification(self):
        class NoAudioReceived(Exception):
            pass

        class Dropped(Exception):
            close_code = 1006

        self.assertTrue(tts_mod._is_service_outage(None), "пустой ответ — считаем сбоем")
        self.assertFalse(
            tts_mod._is_service_outage(NoAudioReceived()),
            "«голосу нечего сказать» — не сбой службы",
        )
        self.assertTrue(tts_mod._is_service_outage(Dropped()), "обрыв соединения — сбой")
        self.assertTrue(tts_mod._is_service_outage(RuntimeError("сеть")), "сеть — сбой")

    def test_one_bad_phrase_does_not_disable_cloud_for_everyone(self):
        class NoAudioReceived(Exception):
            pass

        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._note_cloud_failure(NoAudioReceived())
        engine._note_cloud_failure(NoAudioReceived())
        self.assertFalse(
            engine.cloud_blocked(),
            "неудачная фраза не повод выключать облако на минуту для всех",
        )

    def test_service_outage_still_trips_the_breaker(self):
        class Dropped(Exception):
            close_code = 1006

        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._note_cloud_failure(Dropped())
        engine._note_cloud_failure(Dropped())
        self.assertTrue(engine.cloud_blocked(), "сбой службы обязан щёлкать предохранителем")


class StreamFallbackTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Обрыв облака в потоке → локальный клон ПО ФРАГМЕНТАМ, а не файлом.

    Живой замер 30.11.2026: облако срывалось, ответ уходил в файловый путь, а там
    клон синтезирует текст целиком — «85,3 с звука» за 81,6 с, то есть 40–90 с
    тишины до первого звука. Фрагментами первый кусок играется сразу.
    """

    def _engine(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine.cache_enabled = False
        return engine

    def test_cloud_failure_goes_to_local_fragments(self):
        engine = self._engine()
        asked = []

        async def boom(text):
            raise RuntimeError("ConnectionClosedBeforeAudio")
            yield  # pragma: no cover — это генератор

        async def local(text):
            asked.append(text)
            yield "pcm", 24000

        engine._stream_once = boom
        engine._local_stream = local
        got = []

        async def drain():
            async for chunk in engine.synth_stream("Привет, это проверка"):
                got.append(chunk)

        with mock.patch.object(engine, "cloud_allowed", lambda: True):
            asyncio.run(drain())
        self.assertEqual(got, [("pcm", 24000)], "локальный клон не отдал звук")
        self.assertEqual(asked, ["Привет, это проверка"], "в клон должен уйти весь текст")
        self.assertFalse(
            engine.last_stream_broken, "файловый путь не нужен: клон уже отдал звук"
        )

    def test_broken_mid_stream_still_asks_file_path(self):
        """Часть уже сыграна — остаток добирает файловый путь, как раньше."""
        engine = self._engine()

        async def half(text):
            yield "pcm", 24000
            raise RuntimeError("ConnectionClosedBeforeAudio")

        engine._stream_once = half
        got = []

        async def drain():
            async for chunk in engine.synth_stream("Привет"):
                got.append(chunk)

        with mock.patch.object(engine, "cloud_allowed", lambda: True):
            asyncio.run(drain())
        self.assertEqual(got, [("pcm", 24000)])
        self.assertTrue(engine.last_stream_broken, "обрыв после звука помечается для остатка")

    def test_stream_path_has_no_library_retries(self):
        """Поток — быстрая проба: повторов внутри библиотеки у него нет."""
        self.assertEqual(tts_mod.STREAM_RETRIES, 0)
        engine = self._engine()
        seen = {}

        class FakeCommunicate:
            def __init__(self, text, voice, **kwargs):
                seen.update(kwargs)

        import types

        with mock.patch.dict(
            "sys.modules", {"edge_tts": types.SimpleNamespace(Communicate=FakeCommunicate)}
        ):
            engine._communicate("привет", retries=tts_mod.STREAM_RETRIES)
        self.assertEqual(seen.get("max_retries"), 0, "поток обязан падать быстро")

    def test_spoken_remainder_cuts_after_last_word(self):
        """Граница прозвучавшего считается по меткам слов от службы."""
        engine = self._engine()
        engine.last_stream_words = [
            {"t": 0.0, "d": 0.4, "w": "Сегодня"},
            {"t": 0.5, "d": 0.4, "w": "я"},
            {"t": 1.0, "d": 0.5, "w": "проверила"},
            {"t": 1.6, "d": 0.5, "w": "обновления"},
        ]
        text = "Сегодня я проверила обновления системы и посмотрела расписание."
        self.assertEqual(
            engine._spoken_remainder(text, 1.7),
            "обновления системы и посмотрела расписание.",
        )
        self.assertEqual(
            engine._spoken_remainder(text, 0.1),
            "я проверила обновления системы и посмотрела расписание.",
        )
        self.assertEqual(
            engine._spoken_remainder(text, 99.0), "системы и посмотрела расписание."
        )

    def test_spoken_remainder_keeps_text_after_repeated_words(self):
        """Повтор слова не должен «съедать» середину ответа.

        Разбор 03.12.2026: граница искалась последним вхождением слова, и при
        повторе («Привет, это Кара. Привет ещё раз…») остаток обрезался слишком
        далеко — Кара теряла кусок ответа.
        """
        engine = self._engine()
        engine.last_stream_words = [
            {"t": 0.0, "d": 0.4, "w": "Привет"},
            {"t": 0.5, "d": 0.4, "w": "это"},
            {"t": 1.0, "d": 0.4, "w": "Кара"},
        ]
        text = "Привет, это Кара. Привет ещё раз, это Кара снова."
        self.assertEqual(
            engine._spoken_remainder(text, 1.5),
            "Привет ещё раз, это Кара снова.",
            "середина ответа потеряна",
        )

    def test_spoken_remainder_without_marks_is_empty(self):
        """Меток нет — границу не выдумываем: остаток доберёт файловый путь."""
        engine = self._engine()
        engine.last_stream_words = []
        self.assertEqual(engine._spoken_remainder("Привет, это проверка", 3.0), "")

    def test_mid_stream_break_sends_remainder_to_local_fragments(self):
        """Обрыв после начала звука: остаток идёт клону по фрагментам.

        Разбор 01.12.2026: раньше остаток уходил в файловый путь одним запросом
        на весь текст — 41,7 с синтеза при пределе 60 с, и Кара скатывалась во
        встроенный голос (пять таких случаев за сутки).
        """
        engine = self._engine()
        asked = []

        async def half(text):
            engine.last_stream_words = [
                {"t": 0.0, "d": 0.5, "w": "Сегодня"},
                {"t": 0.6, "d": 0.5, "w": "проверила"},
            ]
            yield "x" * 100, 100  # ровно одна секунда звука
            raise RuntimeError("TimeoutError")

        async def local(text):
            asked.append(text)
            yield "local", 24000

        engine._stream_once = half
        engine._local_stream = local
        got = []

        async def drain():
            async for chunk in engine.synth_stream("Сегодня проверила обновления системы"):
                got.append(chunk)

        with mock.patch.object(engine, "cloud_allowed", lambda: True):
            asyncio.run(drain())
        self.assertEqual(got[0], ("x" * 100, 100))
        self.assertEqual(got[-1], ("local", 24000))
        self.assertEqual(asked, ["обновления системы"], "остаток должен уйти в клон")
        self.assertFalse(
            engine.last_stream_broken, "файловый путь не нужен: остаток отдан фрагментами"
        )

    def test_local_file_path_synthesises_in_fragments(self):
        """Файловый путь тоже режет текст: один длинный запрос упирался в предел."""
        engine = self._engine()
        calls = []

        class FakeClient:
            def available(self):
                return True

            def health(self):
                return {"ok": True}

        async def piece(client, fragment, timeout=None):
            calls.append(fragment)
            return (numpy.full(max(1, len(fragment)), 0.1, dtype="float32"), 24000)

        engine._synth_local_fragment = piece
        text = (
            "Сегодня я разобралась с делами. Проверила обновления системы. "
            "Посмотрела расписание на завтра и напомню про список покупок."
        )
        with mock.patch.object(engine, "_local_client", lambda: FakeClient()):
            result = asyncio.run(engine._try_local(text))
        self.assertIsNotNone(result, "клон должен был отдать звук")
        path, _words = result
        self.assertGreater(len(calls), 1, "текст обязан уйти фрагментами, а не целиком")
        self.assertNotIn(text, calls, "целиком длинный текст больше не отправляем")
        self.assertTrue(Path(path).is_file())
        Path(path).unlink()

    def test_local_file_path_keeps_partial_audio_when_later_fragment_fails(self):
        """Упал не первый фрагмент — отдаём что есть, а не роботизированный голос."""
        engine = self._engine()
        calls = []

        class FakeClient:
            def available(self):
                return True

            def health(self):
                return {"ok": True}

        async def piece(client, fragment, timeout=None):
            calls.append(fragment)
            if len(calls) > 1:
                return None
            return (numpy.full(100, 0.1, dtype="float32"), 24000)

        engine._synth_local_fragment = piece
        text = "Первое предложение здесь. Второе предложение тоже есть."
        with mock.patch.object(engine, "_local_client", lambda: FakeClient()):
            result = asyncio.run(engine._try_local(text))
        self.assertIsNotNone(result, "частичный звук лучше встроенного голоса")
        path, _words = result
        self.assertTrue(Path(path).is_file())
        Path(path).unlink()


class EmotionTimbreTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Клон реагирует на эмоцию фразы: эмодзи, многоточие, вопрос.

    Просьба владельца 01.12.2026: «здорово, если локальный синтезатор реагирует
    на её эмодзи». Компонент меняет эталон на ходу, модель не перезагружается.
    """

    def test_emoji_and_marks_choose_timbre(self):
        self.assertEqual(tts_mod.emotion_timbre("Ура, наконец-то выходные! 😄"), "energetic")
        self.assertEqual(tts_mod.emotion_timbre("Мне очень жаль, это грустно 😔"), "calm")
        self.assertEqual(tts_mod.emotion_timbre("Я подумаю..."), "calm")

    def test_warm_tone_for_hearts_and_soft_marks(self):
        """Тёплый тон — сердечки и мягкие знаки (просьба Кары 03.12.2026)."""
        for text in ("Спасибо тебе большое! ❤️", "Обнимаю 🤗", "Как хорошо~"):
            self.assertEqual(tts_mod.emotion_timbre(text), "warm", "не тёплый: %r" % text)

    def test_soft_sign_letter_is_not_warm(self):
        """Буква «ь» есть почти в каждом слове — тёплым стал бы любой ответ."""
        for text in ("Сегодня я проверила обновления.", "Большой отчёт готов."):
            self.assertEqual(tts_mod.emotion_timbre(text), "", "ложное тепло: %r" % text)

    def test_warm_uses_calm_reference_and_slower_speed(self):
        """Тёплый = мягкий эталон + чуть медленнее: своего эталона у компонента нет."""
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._local_timbre = "moderate"
        engine._applied_timbre = "moderate"
        engine._local_speed = 0.85
        engine._applied_speed = 0.85
        calls = []

        class FakeClient:
            def reference(self, name):
                calls.append(("reference", name))
                return True

            def speed(self, value):
                calls.append(("speed", value))
                return True

        engine.begin_utterance()
        engine._apply_emotion_timbre(FakeClient(), "Спасибо тебе! ❤️")
        self.assertIn(("reference", "calm"), calls, "тёплый не взял мягкий эталон")
        self.assertIn(("speed", 0.8), calls, "тёплый не замедлил темп")

    def test_neutral_answer_returns_owner_speed(self):
        """После тёплого ответа нейтральный обязан вернуть темп владельца."""
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._local_timbre = "moderate"
        engine._applied_timbre = "calm"
        engine._local_speed = 0.85
        engine._applied_speed = 0.8
        calls = []

        class FakeClient:
            def reference(self, name):
                calls.append(("reference", name))
                return True

            def speed(self, value):
                calls.append(("speed", value))
                return True

        engine.begin_utterance()
        engine._apply_emotion_timbre(FakeClient(), "Сегодня вторник.")
        self.assertIn(("reference", "moderate"), calls, "эталон владельца не вернулся")
        self.assertIn(("speed", 0.85), calls, "темп владельца не вернулся")

    def test_warm_is_chosen_once_per_answer(self):
        """Внутри ответа тон не меняется — иначе возвращается «тараторенье»."""
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._local_timbre = "moderate"
        engine._applied_timbre = "moderate"
        engine._local_speed = 0.85
        engine._applied_speed = 0.85
        calls = []

        class FakeClient:
            def reference(self, name):
                calls.append(name)
                return True

            def speed(self, value):
                return True

        client = FakeClient()
        engine.begin_utterance()
        engine._apply_emotion_timbre(client, "Спасибо! ❤️")
        engine._apply_emotion_timbre(client, "И ещё вот что...")
        self.assertEqual(calls, ["calm"], "тон сменился посреди ответа")

    def test_question_alone_does_not_switch_timbre(self):
        """Вопрос в конце тембр не меняет: Кара спрашивает постоянно.

        Разбор 03.12.2026: эталоны разной длины меняют темп речи (3,9 с против
        4,4 с), и переключение на каждый вопрос звучало как «тараторит».
        """
        self.assertEqual(tts_mod.emotion_timbre("Ты хочешь, чтобы я напомнила?"), "")

    def test_neutral_phrase_keeps_owner_choice(self):
        for text in ("Сегодня вторник.", "Готово.", "Я проверила обновления системы."):
            self.assertEqual(tts_mod.emotion_timbre(text), "", "нейтральная: %r" % text)

    def test_timbre_is_chosen_once_per_answer(self):
        """Решение принимает ПЕРВОЕ предложение, дальше голос не меняется."""
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._local_timbre = "moderate"
        engine._applied_timbre = "moderate"
        engine.begin_utterance()
        calls = []

        class FakeClient:
            def reference(self, name):
                calls.append(name)
                return True

        client = FakeClient()
        engine._apply_emotion_timbre(client, "Сегодня я проверила обновления.")
        engine._apply_emotion_timbre(client, "Ура! Всё получилось! 😄")
        self.assertEqual(calls, [], "голос не должен меняться посреди ответа")

    def test_begin_utterance_allows_a_new_choice(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._local_timbre = "moderate"
        engine._applied_timbre = "moderate"
        calls = []

        class FakeClient:
            def reference(self, name):
                calls.append(name)
                return True

        client = FakeClient()
        engine.begin_utterance()
        engine._apply_emotion_timbre(client, "Ура! 😄")
        engine.begin_utterance()
        engine._apply_emotion_timbre(client, "Мне грустно... 😔")
        self.assertEqual(calls, ["energetic", "calm"], "новый ответ — новый выбор")

    def test_dead_service_does_not_break_speech(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        engine._local_timbre = "moderate"

        class BadClient:
            def reference(self, name):
                raise RuntimeError("служба недоступна")

        engine._apply_emotion_timbre(BadClient(), "Ура! 😄")  # не должно бросать


class SpokenTextTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Метки липсинка берём из текста, который РЕАЛЬНО прозвучал.

    Живая жалоба 03.12.2026: «липсинк иногда сбивается на локальном голосе, на
    числительных особенно заметно». Причина: служба разворачивает «1 250» в
    «тысяча двести пятьдесят», а метки строились по исходному тексту с цифрами —
    одно слово вместо четырёх.
    """

    def _client(self):
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        client = engine._local_client()
        return engine, client

    def test_spoken_text_is_taken_from_the_header(self):
        engine, client = self._client()
        spoken = "Заказ на тысяча двести пятьдесят рублей"
        encoded = base64.b64encode(spoken.encode("utf-8")).decode("ascii")
        pcm = numpy.zeros(2400, dtype="<f4").tobytes()

        def fake_request(path, payload, timeout=None):
            return 200, {"X-Audio-Rate": "24000", "X-Spoken-B64": encoded}, pcm

        client._request = fake_request
        result = client.say_pcm("Заказ на 1 250 рублей")
        self.assertIsNotNone(result)
        self.assertEqual(client.last_spoken_text, spoken)

    def test_broken_header_does_not_break_synthesis(self):
        engine, client = self._client()
        pcm = numpy.zeros(2400, dtype="<f4").tobytes()

        def fake_request(path, payload, timeout=None):
            return 200, {"X-Audio-Rate": "24000", "X-Spoken-B64": "!!!не base64!!!"}, pcm

        client._request = fake_request
        self.assertIsNotNone(client.say_pcm("текст"))
        self.assertEqual(client.last_spoken_text, "")

    def test_marks_use_spoken_text(self):
        """В метках должны быть слова из прозвучавшего текста, а не цифры."""
        engine = tts_mod.Tts("ru-RU-SvetlanaNeural")
        marks = tts_mod.approximate_word_marks("тысяча двести пятьдесят рублей", 4.0)
        self.assertEqual(len(marks), 4, "числительное должно дать четыре метки")
        with_digits = tts_mod.approximate_word_marks("1 250 рублей", 4.0)
        self.assertLess(len(with_digits), len(marks), "по цифрам меток меньше")


if __name__ == "__main__":
    unittest.main()
