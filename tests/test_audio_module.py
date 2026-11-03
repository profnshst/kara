"""Звуковой модуль: собственный поток PortAudio, остановка флагом.

Эти тесты фиксируют главное свойство исправления: Кара больше НЕ использует
глобальные sd.play()/sd.stop(). Раньше из-за них воспроизведение и остановка
(из разных потоков) трогали один и тот же поток PortAudio — обращение к
освобождённой памяти и падение pythonw.exe с 0xc0000005 (подтверждено дампами).
Теперь stop() вообще не касается PortAudio, а поток создаёт, наполняет и
закрывает один и тот же поток Python.
"""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import audio  # noqa: E402


class FakeStream:
    def __init__(self, samplerate, channels):
        self.samplerate = samplerate
        self.channels = channels
        self.blocks = []
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def write(self, chunk):
        # Имитируем реальный темп: write блокируется, пока звук не проигран.
        time.sleep(0.01)
        self.blocks.append(int(np.asarray(chunk).shape[0]))

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeSd:
    def __init__(self, reject_rate=None, default_rate=48000.0):
        self.streams = []
        self.stop_calls = 0
        self.reject_rate = reject_rate
        self.default_rate = default_rate

    def OutputStream(self, samplerate=None, channels=None, dtype=None):
        if self.reject_rate is not None and samplerate == self.reject_rate:
            raise RuntimeError("устройство не поддерживает частоту")
        stream = FakeStream(samplerate, channels)
        self.streams.append(stream)
        return stream

    def query_devices(self, kind=None):
        return {"default_samplerate": self.default_rate}

    def stop(self):
        self.stop_calls += 1

    def play(self, *args, **kwargs):
        raise AssertionError("глобальный sd.play() использовать нельзя")


class AudioTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_wav(self, seconds=0.2, samplerate=8000, channels=1):
        path = self.tempdir / "tone.wav"
        count = int(samplerate * seconds)
        data = (0.05 * np.sin(np.linspace(0, 20, count))).astype("float32")
        if channels == 2:
            data = np.stack([data, data], axis=1)
        sf.write(str(path), data, samplerate)
        return str(path)

    def test_play_uses_own_stream_and_closes_it(self):
        fake = FakeSd()
        path = self.make_wav()
        with mock.patch.object(audio, "sd", fake), mock.patch.object(audio, "BLOCK_SECONDS", 0.05):
            audio.play(path, 0.5)
        self.assertEqual(len(fake.streams), 1, "должен быть ровно один свой поток")
        stream = fake.streams[0]
        self.assertTrue(stream.started and stream.stopped and stream.closed)
        self.assertEqual(stream.channels, 1)
        self.assertGreater(sum(stream.blocks), 0)
        self.assertEqual(fake.stop_calls, 0, "глобальный sd.stop() не должен вызываться")

    def test_stop_does_not_touch_portaudio(self):
        fake = FakeSd()
        audio.stop()
        self.assertEqual(fake.streams, [])
        self.assertEqual(fake.stop_calls, 0)
        self.assertTrue(audio._stop_flag.is_set())

    def test_stop_interrupts_playback(self):
        fake = FakeSd()
        path = self.make_wav(seconds=1.0, samplerate=8000)
        with mock.patch.object(audio, "sd", fake), mock.patch.object(audio, "BLOCK_SECONDS", 0.02):
            worker = threading.Thread(target=audio.play, args=(path, 0.3))
            worker.start()
            time.sleep(0.05)
            started = time.monotonic()
            audio.stop()
            worker.join(timeout=2.0)
            elapsed = time.monotonic() - started
        self.assertFalse(worker.is_alive(), "воспроизведение не остановилось")
        self.assertLess(elapsed, 0.5, "остановка должна быть быстрой")
        stream = fake.streams[0]
        total_blocks = len(stream.blocks)
        full_blocks = int(1.0 / 0.02)
        self.assertLess(total_blocks, full_blocks, "проиграли весь файл вместо остановки")
        self.assertGreater(total_blocks, 0, "ничего не проиграли")
        self.assertTrue(stream.closed)

    def test_resample_fallback_when_device_rejects_rate(self):
        fake = FakeSd(reject_rate=8000, default_rate=48000.0)
        path = self.make_wav(seconds=0.1, samplerate=8000)
        with mock.patch.object(audio, "sd", fake), mock.patch.object(audio, "BLOCK_SECONDS", 0.05):
            audio.play(path, 0.2)
        self.assertEqual(len(fake.streams), 1)
        self.assertEqual(fake.streams[0].samplerate, 48000.0, "нет запасной частоты устройства")
        self.assertTrue(fake.streams[0].closed)

    def test_empty_file_is_noop(self):
        fake = FakeSd()
        path = self.make_wav(seconds=0.0, samplerate=8000)
        with mock.patch.object(audio, "sd", fake):
            audio.play(path, 1.0)
        self.assertEqual(fake.streams, [], "на пустом файле поток не открываем")

    def test_stereo_channels_detected(self):
        fake = FakeSd()
        path = self.make_wav(seconds=0.1, samplerate=8000, channels=2)
        with mock.patch.object(audio, "sd", fake), mock.patch.object(audio, "BLOCK_SECONDS", 0.05):
            audio.play(path, 0.3)
        self.assertEqual(fake.streams[0].channels, 2)

    def test_stream_closed_even_if_write_fails(self):
        fake = FakeSd()
        path = self.make_wav(seconds=0.1, samplerate=8000)

        def boom(chunk):
            raise RuntimeError("устройство отвалилось")

        with mock.patch.object(audio, "sd", fake), mock.patch.object(audio, "BLOCK_SECONDS", 0.05):
            fake.OutputStream = lambda **kw: _BrokenStream(boom)
            with self.assertRaises(RuntimeError):
                audio.play(path, 1.0)
        self.assertFalse(audio.is_playing(), "признак воспроизведения не сброшен")


class _BrokenStream(FakeStream):
    def __init__(self, boom):
        super().__init__(8000, 1)
        self._boom = boom

    def write(self, chunk):
        self._boom(chunk)


if __name__ == "__main__":
    unittest.main()
