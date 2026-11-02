import os
import queue
import tempfile
import time

import numpy as np
import sounddevice as sd
import soundfile as sf

SAMPLE_RATE = 16000
CHANNELS = 1


class Mic:
    def __init__(self, sample_rate: int = SAMPLE_RATE):
        self._rate = sample_rate
        self._queue: "queue.Queue" = queue.Queue()
        self._stream = None

    def start(self) -> None:
        if self._stream is not None:
            return
        self._queue = queue.Queue()
        self._stream = sd.InputStream(
            samplerate=self._rate,
            channels=CHANNELS,
            dtype="float32",
            callback=lambda indata, frames, t, status: self._queue.put(indata.copy()),
        )
        self._stream.start()

    def stop(self) -> tuple:
        if self._stream is None:
            raise RuntimeError("запись не была запущена")
        self._stream.stop()
        self._stream.close()
        self._stream = None
        chunks = []
        while True:
            try:
                chunks.append(self._queue.get_nowait())
            except queue.Empty:
                break
        if chunks:
            audio = np.concatenate(chunks)
        else:
            audio = np.zeros((0, CHANNELS), dtype="float32")
        path = os.path.join(
            tempfile.gettempdir(), "kara_ptt_%d.wav" % int(time.monotonic() * 1000)
        )
        sf.write(path, audio, self._rate)
        return path, audio.shape[0] / self._rate
