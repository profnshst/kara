import queue
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

from . import paths

SAMPLE_RATE = 16000
CHANNELS = 1


def remove(path) -> None:
    """Удаляет wav после распознавания — временные файлы не копятся."""
    if not path:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


class Mic:
    def __init__(self, sample_rate: int = SAMPLE_RATE):
        self._rate = sample_rate
        self._queue: "queue.Queue" = queue.Queue()
        self._stream = None

    @property
    def is_active(self) -> bool:
        """Идёт ли запись прямо сейчас."""
        return self._stream is not None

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
        path = paths.temp_file(prefix="kara_ptt_", suffix=".wav")
        sf.write(str(path), audio, self._rate)
        return str(path), audio.shape[0] / self._rate
