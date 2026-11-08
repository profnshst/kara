"""Потоковое воспроизведение в core/audio.py (task-54).

Герметично: sd.OutputStream подменяется заглушкой, звук никуда не идёт.
Проверяем, что куски играются по мере прихода, что «Стоп!» даёт тишину и
очищает очередь, и что sd.play()/sd.stop() в ядре не вызываются вообще.
"""

import ast
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy
import soundfile as sf

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import audio, paths


class FakeStream:
    """Подмена sd.OutputStream: записывает блоки, ничего не играет.

    ``delay`` имитирует реальное время звучания: без него очередь
    вычерпывается мгновенно и barge-in нечего проверять.
    """

    def __init__(self, samplerate, channels, dtype, delay=0.0):
        self.samplerate = samplerate
        self.channels = channels
        self.dtype = dtype
        self.delay = delay
        self.writes = []
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True

    def write(self, data):
        self.writes.append(int(len(data)))
        if self.delay:
            time.sleep(self.delay)


def pcm(seconds, rate=24000):
    """Кусок «звука» нужной длительности."""
    return numpy.full(int(rate * seconds), 0.1, dtype="float32")


class StreamPlayerTests(KaraTestCase, unittest.TestCase):
    """Куски играются по мере прихода, стоп — мгновенная тишина."""

    def patch_device(self, delay=0.0, opened=None):
        """Подменяет устройство вывода; возвращает список созданных потоков."""
        streams = []
        opened = opened if opened is not None else []

        def factory(samplerate, channels, dtype):
            opened.append(audio.AUDIO_LOCK._is_owned())
            stream = FakeStream(samplerate, channels, dtype, delay=delay)
            streams.append(stream)
            return stream

        patcher = mock.patch.object(audio.sd, "OutputStream", factory)
        patcher.start()
        self.addCleanup(patcher.stop)
        return streams

    def test_chunks_are_played_in_order(self):
        streams = self.patch_device()
        player = audio.StreamPlayer(1.0)

        player.feed(pcm(0.25), 24000)
        player.feed(pcm(0.25), 24000)
        player.feed(pcm(0.25), 24000)
        player.close()

        self.assertTrue(player.wrote_any)
        self.assertEqual(len(streams), 1, "поток должен открыться один раз")
        self.assertTrue(streams[0].started)
        self.assertTrue(streams[0].closed, "поток обязан закрыться")
        # 0.75 с по 0.1 с блока ≈ 8 блоков
        self.assertGreaterEqual(len(streams[0].writes), 6)
        self.assertAlmostEqual(player.played_seconds, 0.75, delta=0.15)

    def test_first_audio_fires_once(self):
        self.patch_device()
        calls = []
        player = audio.StreamPlayer(1.0, on_first_audio=lambda: calls.append(1))

        player.feed(pcm(0.1), 24000)
        player.feed(pcm(0.3), 24000)
        player.close()

        self.assertEqual(len(calls), 1, "first_audio должен сработать ровно раз")

    def test_stream_is_opened_under_audio_lock(self):
        opened = []
        self.patch_device(opened=opened)
        player = audio.StreamPlayer(1.0)
        player.feed(pcm(0.1), 24000)
        player.close()

        self.assertEqual(opened, [True], "жизненный цикл PortAudio — только под AUDIO_LOCK")

    def test_stop_silences_and_drains_queue(self):
        streams = self.patch_device(delay=0.02)
        player = audio.StreamPlayer(1.0)

        player.feed(pcm(1.0), 24000)  # ~10 блоков, играть будет заметное время
        # ждём, пока пойдёт первый блок, и «говорим Стоп!»
        for _ in range(200):
            if streams and streams[0].writes:
                break
            time.sleep(0.005)
        audio.stop()
        player.close()

        self.assertTrue(streams[0].writes, "первый блок должен успеть уйти")
        self.assertLess(
            len(streams[0].writes), 10, "после «Стоп!» очередь должна быть очищена"
        )
        self.assertTrue(streams[0].closed)
        # Очередь пуста: после остановки кусков не осталось.
        self.assertTrue(player._queue.empty())

    def test_previous_stop_does_not_block_new_stream(self):
        """«Стоп!» на прошлом ходу не должен глушить следующий звук.

        Флаг остановки снимается в начале каждого воспроизведения — иначе Кара
        замолчала бы навсегда после первого barge-in.
        """
        self.patch_device()
        audio.stop()  # флаг остался с прошлого хода

        player = audio.StreamPlayer(1.0)
        player.feed(pcm(0.3), 24000)
        player.close()

        self.assertTrue(player.wrote_any, "новый поток обязан играть")

    def test_empty_feed_does_not_open_a_stream(self):
        streams = self.patch_device()
        player = audio.StreamPlayer(1.0)

        player.feed(numpy.zeros(0, dtype="float32"), 24000)
        player.feed(None, 24000)
        player.close()

        self.assertEqual(streams, [], "пустой кусок не должен открывать устройство")
        self.assertFalse(player.wrote_any)


class PlaySkipTests(KaraTestCase, unittest.TestCase):
    """Дополнение файлом после обрыва потока: сыгранное не повторяем."""

    def test_play_skips_already_played_seconds(self):
        path = paths.temp_file(prefix="kara_test_", suffix=".wav")
        rate = 24000
        sf.write(str(path), numpy.full(rate, 0.5, dtype="float32"), rate)

        streams = []

        def factory(samplerate, channels, dtype):
            stream = FakeStream(samplerate, channels, dtype)
            streams.append(stream)
            return stream

        with mock.patch.object(audio.sd, "OutputStream", factory):
            audio.play(str(path), 1.0, 0.5)

        written = sum(streams[0].writes)
        self.assertAlmostEqual(written, rate // 2, delta=rate * 0.15)

    def test_play_returns_immediately_when_everything_is_played(self):
        path = paths.temp_file(prefix="kara_test_", suffix=".wav")
        sf.write(str(path), numpy.full(2400, 0.5, dtype="float32"), 24000)

        streams = []
        with mock.patch.object(
            audio.sd, "OutputStream",
            lambda **kw: streams.append(kw) or FakeStream(24000, 1, "float32"),
        ):
            audio.play(str(path), 1.0, 10.0)  # просим пропустить больше длины

        self.assertEqual(streams, [], "играть нечего — устройство не открываем")


class SoundDeviceGuardTests(KaraTestCase, unittest.TestCase):
    """Страж: sd.play()/sd.stop() в ядре не вызываются (из-за 0xc0000005)."""

    def test_no_sd_play_or_sd_stop_calls(self):
        core = Path(paths.__file__).resolve().parent
        bad = []
        for path in sorted(core.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    owner = node.func.value
                    if (
                        isinstance(owner, ast.Name)
                        and owner.id == "sd"
                        and node.func.attr in ("play", "stop")
                    ):
                        bad.append("%s:%d" % (path.name, node.lineno))
        self.assertEqual(bad, [], "sd.play/sd.stop запрещены: %s" % bad)

    def test_playback_goes_through_output_stream(self):
        """Воспроизведение — только через sd.OutputStream под замком."""
        core = Path(paths.__file__).resolve().parent
        source = (core / "audio.py").read_text(encoding="utf-8")
        self.assertIn("sd.OutputStream", source)
        self.assertIn("AUDIO_LOCK", source)


if __name__ == "__main__":
    unittest.main()
