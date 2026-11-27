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
        self.assertLess(elapsed, 1.5, "остановка должна быть быстрой (граница с запасом на загруженную машину)")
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

    # --- task-133: утечка PortAudio, свой флаг остановки, close() -------------

    def test_failed_open_closes_the_stream(self):
        """Неудавшийся поток PortAudio обязан закрыться (находка аудита task-124).

        Иначе при занятом/пропавшем устройстве потоки копятся незакрытыми, и
        через несколько попыток звук перестаёт открываться вовсе.
        """
        created = []

        class NoStart(FakeStream):
            def start(self):
                raise RuntimeError("устройство занято")

        fake = FakeSd(default_rate=8000.0)
        fake.OutputStream = lambda **kw: _collect(created, NoStart(kw.get("samplerate"), kw.get("channels")))
        path = self.make_wav(seconds=0.1, samplerate=8000)

        with mock.patch.object(audio, "sd", fake):
            with self.assertRaises(RuntimeError):
                audio.play(path, 1.0)

        self.assertEqual(len(created), 1, "поток создан ровно один раз")
        self.assertTrue(created[0].closed, "неудавшийся поток остался незакрытым")

    def test_stop_before_first_chunk_keeps_silence(self):
        """Barge-in между созданием игрока и первым куском не теряется.

        Раньше флаг был общий, и первый же feed()/начало работы его сбрасывали:
        ответ доигрывал вопреки остановке (находка аудита task-124).
        """
        fake = FakeSd()
        with mock.patch.object(audio, "sd", fake):
            player = audio.StreamPlayer(1.0)
            audio.stop()  # barge-in ровно в этот момент
            player.feed(np.full(2400, 0.1, dtype="float32"), 24000)
            player.close()

        self.assertFalse(player.wrote_any, "ответ не должен звучать после barge-in")
        self.assertEqual(fake.streams, [], "устройство даже не открываем")
        self.assertFalse(audio.is_playing())

    def test_stop_does_not_silence_new_player(self):
        """Остановка прошлого хода не глушит новый звук (свой флаг у каждого)."""
        fake = FakeSd()
        with mock.patch.object(audio, "sd", fake), mock.patch.object(audio, "BLOCK_SECONDS", 0.05):
            audio.stop()  # остановка «прошлого хода»
            player = audio.StreamPlayer(1.0)
            player.feed(np.full(2400, 0.1, dtype="float32"), 24000)
            player.close()

        self.assertTrue(player.wrote_any, "новый звук обязан играть")
        self.assertFalse(audio.is_playing())

    def test_close_gives_up_on_stalled_driver(self):
        """Залипший драйвер не вешает ход: close() ждёт прогресса, а не минут.

        Прежний join(timeout=600) держал голосовой ход до 10 минут (находка
        аудита task-124).
        """
        release = threading.Event()
        streams = []

        class Stalling(FakeStream):
            def write(self, chunk):
                release.wait(5.0)  # драйвер не забирает звук

        fake = FakeSd()
        fake.OutputStream = lambda **kw: _collect(
            streams, Stalling(kw.get("samplerate"), kw.get("channels"))
        )
        player = None
        try:
            with mock.patch.object(audio, "sd", fake):
                player = audio.StreamPlayer(1.0)
                player.feed(np.full(24000, 0.1, dtype="float32"), 24000)
                for _ in range(400):
                    if streams:
                        break
                    time.sleep(0.005)
                started = time.monotonic()
                player.close(timeout=0.2)
                elapsed = time.monotonic() - started
            self.assertTrue(streams, "поток должен был открыться")
            self.assertLess(elapsed, 2.0, "close() завис на залипшем драйвере")
        finally:
            release.set()
            if player is not None and player._thread is not None:
                player._thread.join(timeout=3.0)

    def test_is_playing_clears_after_close(self):
        fake = FakeSd()
        self.assertFalse(audio.is_playing())
        with mock.patch.object(audio, "sd", fake), mock.patch.object(audio, "BLOCK_SECONDS", 0.05):
            player = audio.StreamPlayer(1.0)
            player.feed(np.full(240, 0.1, dtype="float32"), 24000)
            player.close()
        self.assertFalse(audio.is_playing(), "признак воспроизведения не сброшен")


class _BrokenStream(FakeStream):
    def __init__(self, boom):
        super().__init__(8000, 1)
        self._boom = boom

    def write(self, chunk):
        self._boom(chunk)


def _collect(bucket, item):
    """Кладёт поток в список и возвращает его же (для lambda-заглушки)."""
    bucket.append(item)
    return item


if __name__ == "__main__":
    unittest.main()
