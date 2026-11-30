"""Тесты голосового тракта Kara: синтез, распознавание, микрофон, воспроизведение.

Герметичность: сеть, звуковая карта и микрофон НЕ используются. edge-tts,
faster-whisper, sounddevice и soundfile подменяются заглушками, поэтому набор
проходит на машине без устройств и без интернета. Реальные проверки (живой
edge-tts, модель Whisper из кэша, запись с «Микрофон (Storm Pro)», настоящее
воспроизведение) выполнены отдельным сценарием и в набор не входят.

Три теста здесь — регрессионные, на найденные дефекты:
* test_synth_retries_transient_failure / test_synth_gives_up_and_cleans_up —
  транзиентный NoAudioReceived от edge-tts (замерено ~17 % вызовов) раньше
  приводил к тишине вместо озвучки;
* test_stt_warmup_catches_lazy_failure — прогрев Whisper не потреблял ленивый
  генератор, поэтому сбой устройства не откатывался на cpu;
* test_failed_start_leaves_no_phantom_stream — сбой start() оставлял поток в
  self._stream, микрофон «залипал» и писал пустые файлы.
"""

import asyncio
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import audio, main, mic, paths, stt, tts

#: edge_tts в core/tts.py импортируется лениво (см. _communicate),
#: поэтому подменяем класс у самого модуля.
import edge_tts

#: core/stt.py импортирует faster_whisper лениво (в __init__),
#: поэтому подменяем класс у самого модуля.
import faster_whisper

TEMP_PATTERNS = ("kara_*.mp3", "kara_ptt_*.wav")


def leftovers(folder) -> list:
    out = []
    for pattern in TEMP_PATTERNS:
        out += sorted(p.name for p in Path(folder).glob(pattern))
    return out


# --- заглушка edge-tts ----------------------------------------------------


def audio_chunk(data: bytes) -> dict:
    return {"type": "audio", "data": data}


def word_chunk(text: str, offset_ticks: int, duration_ticks: int) -> dict:
    return {
        "type": "WordBoundary",
        "text": text,
        "offset": offset_ticks,
        "duration": duration_ticks,
    }


class FakeCommunicate:
    """Подмена edge_tts.Communicate: отдаёт заданный сценарий по номеру вызова.

    Сценарий — список чанков; исключение внутри списка всплывает на этом месте
    потока, как у настоящего сервиса. Последний сценарий повторяется.
    """

    scripts: list = []
    calls = 0
    last_kwargs: dict = {}

    def __init__(self, text, voice, boundary=None, **kwargs):
        FakeCommunicate.last_kwargs = {
            "text": text,
            "voice": voice,
            "boundary": boundary,
        }

    async def stream(self):
        index = FakeCommunicate.calls
        FakeCommunicate.calls += 1
        script = FakeCommunicate.scripts[min(index, len(FakeCommunicate.scripts) - 1)]
        for chunk in script:
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk


class TtsTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        FakeCommunicate.scripts = []
        FakeCommunicate.calls = 0
        patcher = mock.patch.object(edge_tts, "Communicate", FakeCommunicate)
        patcher.start()
        self.addCleanup(patcher.stop)
        pause = mock.patch.object(tts, "RETRY_PAUSE", 0)
        pause.start()
        self.addCleanup(pause.stop)
        self.engine = tts.Tts("ru-RU-SvetlanaNeural")

    async def test_synth_writes_file_and_parses_word_timings(self):
        FakeCommunicate.scripts = [
            [
                audio_chunk(b"\xff\xf3" + b"\x11" * 500),
                word_chunk("Привет,", 1_000_000, 5_000_000),
                word_chunk("Кара!", 6_500_000, 4_000_000),
            ]
        ]
        path, words = await self.engine.synth_cued("Привет, Кара!")

        self.assertTrue(Path(path).is_file())
        self.assertEqual(Path(path).parent, Path(self.tempdir))
        self.assertEqual(Path(path).stat().st_size, 502)
        self.assertEqual(len(words), 2)
        self.assertEqual([w["w"] for w in words], ["Привет,", "Кара!"])
        self.assertEqual(words[0], {"t": 0.1, "d": 0.5, "w": "Привет,"})
        self.assertEqual(words[1], {"t": 0.65, "d": 0.4, "w": "Кара!"})
        stamps = [w["t"] for w in words]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(FakeCommunicate.last_kwargs["boundary"], "WordBoundary")
        self.assertEqual(FakeCommunicate.last_kwargs["voice"], "ru-RU-SvetlanaNeural")

    async def test_synth_stops_after_first_failure_and_cleans_truncated_file(self):
        # Первая попытка успела записать мусор и оборвалась — как реальный
        # NoAudioReceived/обрыв сети. Порог предохранителя теперь ОДИН отказ
        # (30.11.2026: не ждём повторов, сразу уходим на локальный голос),
        # поэтому второй попытки не будет, а мусор обязан быть убран.
        FakeCommunicate.scripts = [
            [audio_chunk(b"A" * 400), RuntimeError("обрыв сети")],
            [audio_chunk(b"B" * 200), word_chunk("Да", 0, 2_000_000)],
        ]
        with self.assertLogs("kara.tts", level="WARNING") as logs:
            with mock.patch.object(tts, "sapi_available", lambda: False):
                with self.assertRaises(RuntimeError):
                    await self.engine.synth_cued("Да")

        self.assertEqual(FakeCommunicate.calls, 1, "второй попытки быть не должно")
        self.assertEqual(leftovers(self.tempdir), [], "обрывок файла обязан быть убран")
        self.assertIn("попытка 1/%d" % tts.ATTEMPTS, "\n".join(logs.output))

    async def test_synth_gives_up_and_cleans_up(self):
        FakeCommunicate.scripts = [[RuntimeError("сервис молчит")]]
        # Запасного встроенного голоса здесь нет намеренно: проверяем именно
        # «сдался и убрал за собой», когда ни облако, ни Windows не помогли.
        with mock.patch.object(tts, "sapi_available", lambda: False):
            with self.assertLogs("kara.tts", level="WARNING"):
                with self.assertRaises(RuntimeError):
                    await self.engine.synth_cued("Проверка")

        self.assertEqual(
            FakeCommunicate.calls, 1, "один отказ открывает предохранитель — повторов нет"
        )
        self.assertEqual(leftovers(self.tempdir), [])

    async def test_synth_treats_empty_audio_as_failure(self):
        # Реальный сервис на текст из пробелов отвечает пустым потоком БЕЗ
        # исключения: наружу ушёл бы mp3 на 0 байт, который не проигрывается.
        FakeCommunicate.scripts = [[]]
        with mock.patch.object(tts, "sapi_available", lambda: False):
            with self.assertLogs("kara.tts", level="WARNING"):
                with self.assertRaises(RuntimeError):
                    await self.engine.synth_cued("...")
        self.assertEqual(leftovers(self.tempdir), [])

    async def test_synth_rejects_blank_text_without_network(self):
        for blank in ("", "   ", "\n\t"):
            with self.assertRaises(ValueError):
                await self.engine.synth_cued(blank)
        self.assertEqual(FakeCommunicate.calls, 0)
        self.assertEqual(leftovers(self.tempdir), [])

    async def test_synth_cancel_removes_partial_file(self):
        FakeCommunicate.scripts = [
            [audio_chunk(b"C" * 300), asyncio.CancelledError()]
        ]
        with self.assertRaises(asyncio.CancelledError):
            await self.engine.synth_cued("Отмена")
        self.assertEqual(leftovers(self.tempdir), [])

    def test_remove_deletes_and_tolerates_missing(self):
        target = paths.temp_file(prefix="kara_", suffix=".mp3")
        target.write_bytes(b"x")
        tts.remove(str(target))
        self.assertFalse(target.exists())
        tts.remove(None)
        tts.remove(str(self.tempdir / "нет-такого.mp3"))


# --- заглушка faster-whisper ---------------------------------------------


class FakeSegment:
    def __init__(self, text):
        self.text = text


class FakeWhisperModel:
    """Подмена WhisperModel: transcribe отдаёт ЛЕНИВЫЙ генератор, как настоящий."""

    created: list = []

    def __init__(self, model_size, device="auto", compute_type="auto"):
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.fail_lazy = None
        self.segments = []
        self.transcribe_calls = []
        FakeWhisperModel.created.append(self)

    def transcribe(self, audio_data, language=None, **kwargs):
        self.transcribe_calls.append({"language": language, **kwargs})
        fail = self.fail_lazy
        segments = list(self.segments)

        def generate():
            if fail is not None:
                raise fail
            for segment in segments:
                yield segment

        return generate(), {"language": language}


def model_factory(failures=None, segments=None):
    """Класс-подмена: failures — {(device, compute): исключение при итерации}."""
    failures = dict(failures or {})
    texts = list(segments or [])

    class Model(FakeWhisperModel):
        def __init__(self, model_size, device="auto", compute_type="auto"):
            super().__init__(model_size, device, compute_type)
            self.fail_lazy = failures.get((device, compute_type))
            self.segments = [FakeSegment(t) for t in texts]

    return Model


class SttTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        FakeWhisperModel.created = []

    def patch_model(self, factory):
        # Подмена библиотеки: заодно фиксируем возможность hotwords у заглушки.
        # Иначе ленивая проверка в core/stt.py посчитает её по FAKE и запомнит
        # результат — тест на подсказки в другом модуле упал бы от порядка прогона.
        flag = mock.patch.object(stt, "_SUPPORTS_HOTWORDS", False)
        flag.start()
        self.addCleanup(flag.stop)
        patcher = mock.patch.object(faster_whisper, "WhisperModel", factory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_warmup_catches_lazy_failure(self):
        """Регресс: без итерации генератора сбой CUDA не замечался.

        С 16.11.2026 отказ GPU пишется как INFO («работаю на процессоре»): это
        нормальный запасной путь, а не поломка (решение владельца, task-89).
        """
        self.patch_model(
            model_factory({("cuda", "float16"): RuntimeError("CUDA недоступна")})
        )
        with self.assertLogs("kara.stt", level="INFO") as logs:
            engine = stt.Stt("small", "cuda", "float16")

        self.assertEqual(engine.device, "cpu")
        text = "\n".join(logs.output)
        self.assertIn("cuda/float16", text)
        self.assertIn("CUDA недоступна", text)
        self.assertIn("работаю на процессоре", text)
        self.assertNotIn("WARNING", text, "это не сбой, а нормальный откат")
        self.assertEqual(
            [(m.device, m.compute_type) for m in FakeWhisperModel.created],
            [("cuda", "float16"), ("cpu", "int8")],
        )

    def test_working_primary_device_is_kept(self):
        self.patch_model(model_factory())
        with self.assertLogs("kara.stt", level="INFO") as logs:
            engine = stt.Stt("small", "cuda", "float16")
        self.assertEqual(engine.device, "cuda")
        self.assertEqual(len(FakeWhisperModel.created), 1)
        self.assertIn("Распознавание: cuda/float16", "\n".join(logs.output))

    def test_all_candidates_failing_raises(self):
        self.patch_model(
            model_factory(
                {
                    ("cuda", "float16"): RuntimeError("нет cuDNN"),
                    ("cpu", "int8"): RuntimeError("нет модели"),
                }
            )
        )
        with self.assertLogs("kara.stt", level="INFO") as logs:
            with self.assertRaises(RuntimeError):
                stt.Stt("small", "cuda", "float16")
        # Отказ GPU — INFO (норма), отказ CPU — WARNING (поломка).
        self.assertEqual(len(logs.output), 2)
        warnings = [line for line in logs.output if "WARNING" in line]
        self.assertEqual(len(warnings), 1, "предупреждать надо только про CPU")

    def test_cpu_int8_candidate_is_not_duplicated(self):
        self.patch_model(model_factory())
        stt.Stt("small", "cpu", "int8")
        self.assertEqual(len(FakeWhisperModel.created), 1)

    def test_transcribe_joins_segments_and_uses_vad(self):
        self.patch_model(model_factory(segments=["  Привет,  ", " Кара!  "]))
        engine = stt.Stt("base", "cpu", "int8")
        self.assertEqual(engine.transcribe("x.wav"), "Привет, Кара!")

        calls = FakeWhisperModel.created[0].transcribe_calls
        self.assertEqual(len(calls), 2)  # прогрев + реальный вызов
        self.assertEqual(calls[0]["language"], "ru")
        self.assertTrue(calls[1]["vad_filter"])

    def test_empty_transcript_stays_empty(self):
        self.patch_model(model_factory(segments=[]))
        engine = stt.Stt("base", "cpu", "int8")
        self.assertEqual(engine.transcribe("x.wav"), "")


# --- заглушка sounddevice.InputStream ------------------------------------


class FakeStream:
    def __init__(self, fail_start=False, fail_stop=False, **kwargs):
        self.kwargs = kwargs
        self.callback = kwargs.get("callback")
        self.fail_start = fail_start
        self.fail_stop = fail_stop
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        if self.fail_start:
            raise RuntimeError("Device unavailable")
        self.started = True

    def stop(self):
        if self.fail_stop:
            raise RuntimeError("stop failed")
        self.stopped = True

    def close(self):
        self.closed = True

    def feed(self, frames=16000, value=0.01):
        data = np.full((frames, 1), value, dtype="float32")
        self.callback(data, frames, None, None)


class MicTests(KaraTestCase, unittest.TestCase):
    def patch_stream(self, stream):
        """Подменяет sd.InputStream; поток получает те же kwargs, что и настоящий."""

        def factory(**kwargs):
            stream.kwargs = kwargs
            stream.callback = kwargs.get("callback")
            return stream

        patcher = mock.patch.object(mic.sd, "InputStream", factory)
        patcher.start()
        self.addCleanup(patcher.stop)
        return stream

    def test_stop_without_start_raises(self):
        with self.assertRaises(RuntimeError):
            mic.Mic().stop()

    def test_repeated_start_is_harmless(self):
        created = []
        stream = FakeStream()

        def factory(**kwargs):
            created.append(stream)
            return stream

        patcher = mock.patch.object(mic.sd, "InputStream", factory)
        patcher.start()
        self.addCleanup(patcher.stop)

        device = mic.Mic()
        device.start()
        device.start()
        self.assertEqual(len(created), 1)
        self.assertTrue(device.is_active)
        device.stop()

    def test_failed_start_leaves_no_phantom_stream(self):
        """Регресс: сбой start() оставлял поток, микрофон залипал навсегда."""
        broken = FakeStream(fail_start=True)
        self.patch_stream(broken)
        device = mic.Mic()

        with self.assertRaises(RuntimeError):
            device.start()
        self.assertFalse(device.is_active)
        self.assertTrue(broken.closed)

        # После сбоя следующий start() обязан реально открыть поток.
        healthy = FakeStream()
        self.patch_stream(healthy)
        device.start()
        self.assertTrue(device.is_active)
        self.assertTrue(healthy.started)
        healthy.feed(frames=16000)
        path, duration = device.stop()
        self.assertEqual(duration, 1.0)

    def test_stop_clears_state_even_if_stream_stop_fails(self):
        stream = FakeStream(fail_stop=True)
        self.patch_stream(stream)
        device = mic.Mic()
        device.start()
        with self.assertRaises(RuntimeError):
            device.stop()
        self.assertFalse(device.is_active)
        self.assertTrue(stream.closed)

    def test_stop_writes_16k_mono_wav_with_real_duration(self):
        stream = FakeStream()
        self.patch_stream(stream)
        device = mic.Mic()
        device.start()
        self.assertTrue(device.is_active)
        stream.feed(frames=8000, value=0.25)
        stream.feed(frames=8000, value=-0.25)
        path, duration = device.stop()

        self.assertFalse(device.is_active)
        self.assertEqual(Path(path).parent, Path(self.tempdir))
        self.assertEqual(round(duration, 6), 1.0)
        info = sf.info(path)
        self.assertEqual(info.samplerate, mic.SAMPLE_RATE)
        self.assertEqual(info.channels, mic.CHANNELS)
        self.assertEqual(round(info.duration, 6), 1.0)
        data, _ = sf.read(path, dtype="float32", always_2d=True)
        self.assertEqual(data.shape, (16000, 1))
        self.assertAlmostEqual(float(np.abs(data).max()), 0.25, places=6)
        self.assertTrue(float(np.abs(data).max()) > 0)

    def test_stop_without_audio_writes_empty_wav(self):
        stream = FakeStream()
        self.patch_stream(stream)
        device = mic.Mic()
        device.start()
        path, duration = device.stop()
        self.assertEqual(duration, 0.0)
        info = sf.info(path)
        self.assertEqual(info.frames, 0)

    def test_remove_deletes_and_tolerates_missing(self):
        target = paths.temp_file(prefix="kara_ptt_", suffix=".wav")
        target.write_bytes(b"x")
        mic.remove(str(target))
        self.assertFalse(target.exists())
        mic.remove(None)
        mic.remove(str(self.tempdir / "нет-такого.wav"))


# --- воспроизведение -----------------------------------------------------


class AudioTests(KaraTestCase, unittest.TestCase):
    def test_play_scales_volume_and_blocks(self):
        """Громкость применяется к блокам, которые уходят в свой поток PortAudio.

        Глобальный sd.play() больше не используется: именно его (вместе с
        sd.stop() из другого потока) общий поток и приводил к падению pythonw.exe
        с 0xc0000005 — см. tests/test_audio_module.py и HANDOFF §15.
        """
        data = np.array([0.0, 0.4, -0.8], dtype="float32")
        seen = {"chunks": [], "samplerate": None}

        class Stream:
            def __init__(self, samplerate=None, channels=None, dtype=None):
                seen["samplerate"] = samplerate
                seen["channels"] = channels
                self.started = self.closed = False

            def start(self):
                self.started = True

            def write(self, chunk):
                seen["chunks"].append(np.array(chunk))

            def stop(self):
                pass

            def close(self):
                self.closed = True

        with mock.patch.object(audio.sf, "read", lambda p, dtype=None: (data, 24000)):
            with mock.patch.object(audio.sd, "OutputStream", Stream):
                audio.play("voice.mp3", 0.5)
                half = float(max(np.abs(c).max() for c in seen["chunks"]))
                seen["chunks"].clear()
                audio.play("voice.mp3", 0.05)
                low = float(max(np.abs(c).max() for c in seen["chunks"]))

        self.assertAlmostEqual(half, 0.4, places=6)
        self.assertAlmostEqual(low, 0.04, places=6)
        self.assertAlmostEqual(low / half, 0.1, places=6)
        self.assertEqual(seen["samplerate"], 24000)

    def test_stop_does_not_touch_sound_device(self):
        """Остановка — только флаг: PortAudio трогает тот, кто открыл поток."""
        calls = []
        with mock.patch.object(audio.sd, "stop", lambda: calls.append(1)):
            with mock.patch.object(audio.sd, "play", lambda *a, **k: calls.append("play")):
                audio.stop()
        self.assertEqual(calls, [], "stop() не должен дёргать sd.stop()/sd.play()")
        self.assertTrue(audio._stop_flag.is_set(), "флаг остановки не поднят")

    def test_play_propagates_unreadable_file(self):
        def boom(path, dtype=None):
            raise RuntimeError("не читается")

        with mock.patch.object(audio.sf, "read", boom):
            with self.assertRaises(RuntimeError):
                audio.play("битый.mp3", 0.05)


# --- взаимодействие с голосовым ходом core/main.py -----------------------


class VoiceTurnTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Проверяем связку с core/main.py импортом и подменой, без хоткеев."""

    def make_kara(self):
        kara = main.Kara.__new__(main.Kara)
        kara._turn = None
        kara.settings = {"tts_volume": 0.05}
        kara.bridge = mock.Mock()
        kara.bridge.send = mock.AsyncMock()
        return kara

    async def test_speak_removes_mp3_and_always_stops_audio(self):
        kara = self.make_kara()
        mp3 = paths.temp_file(prefix="kara_", suffix=".mp3")
        mp3.write_bytes(b"\xff\xf3" + b"\x00" * 1000)

        class FakeTts:
            async def synth_cued(self, text):
                return str(mp3), [{"t": 0.0, "d": 0.3, "w": "тест"}]

        kara.tts = FakeTts()
        played = []
        stopped = []
        with mock.patch.object(audio, "play", lambda p, v: played.append((p, v))):
            with mock.patch.object(audio, "stop", lambda: stopped.append(1)):
                await kara.speak("тест")

        self.assertFalse(mp3.exists())
        self.assertEqual(played, [(str(mp3), 0.05)])
        self.assertEqual(stopped, [1])
        self.assertEqual(leftovers(self.tempdir), [])
        states = [c.args[0]["state"] for c in kara.bridge.send.await_args_list]
        self.assertIn("talking", states)
        self.assertEqual(states[-1], "idle")

    async def test_speak_cleans_up_when_playback_fails(self):
        kara = self.make_kara()
        mp3 = paths.temp_file(prefix="kara_", suffix=".mp3")
        mp3.write_bytes(b"\xff\xf3" + b"\x00" * 1000)

        class FakeTts:
            async def synth_cued(self, text):
                return str(mp3), []

        kara.tts = FakeTts()
        stopped = []

        def boom(path, volume):
            raise RuntimeError("нет звуковой карты")

        with mock.patch.object(audio, "play", boom):
            with mock.patch.object(audio, "stop", lambda: stopped.append(1)):
                with self.assertRaises(RuntimeError):
                    await kara.speak("тест")

        self.assertFalse(mp3.exists())
        self.assertEqual(stopped, [1])
        self.assertEqual(leftovers(self.tempdir), [])

    async def test_barge_in_stops_audio_and_cancels_turn(self):
        kara = self.make_kara()
        started = asyncio.Event()

        async def long_turn():
            started.set()
            await asyncio.sleep(30)

        turn = asyncio.ensure_future(long_turn())
        kara._turn = turn
        await started.wait()

        stopped = []
        with mock.patch.object(audio, "stop", lambda: stopped.append(1)):
            await kara.barge_in()

        self.assertTrue(turn.cancelled())
        self.assertEqual(stopped, [1])
        self.assertIsNone(kara._turn)

    async def test_barge_in_without_turn_is_safe(self):
        kara = self.make_kara()
        stopped = []
        with mock.patch.object(audio, "stop", lambda: stopped.append(1)):
            await kara.barge_in()
        self.assertEqual(stopped, [1])


if __name__ == "__main__":
    unittest.main()
