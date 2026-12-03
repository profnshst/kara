import queue
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

from . import paths
from .audio import AUDIO_LOCK

SAMPLE_RATE = 16000
CHANNELS = 1


#: Порог «тишины» по RMS и запас вокруг речи. Порог низкий нарочно: лучше
#: оставить лишнюю тишину, чем срезать начало слова (урок распознавания имён).
SILENCE_RMS = 0.006
#: Сколько секунд речи оставляем по краям, даже если там тихо.
TRIM_MARGIN_S = 0.25
#: Длина окна, по которому считаем громкость (секунды).
TRIM_WINDOW_S = 0.02


def trim_silence(audio, rate: int, threshold: float = SILENCE_RMS,
                 margin: float = TRIM_MARGIN_S):
    """Обрезает тишину по краям записи, оставляя запас вокруг речи.

    Зачем: человек жмёт кнопку раньше, чем начинает говорить, и отпускает позже —
    на краях остаётся тишина. Смысла она не добавляет, но удлиняет запись, а
    распознавание идёт дольше. Режем ОСТОРОЖНО: запас с каждой стороны, а если
    речи не нашли вовсе — возвращаем запись как есть (пусть лучше разберётся
    распознавание, чем мы отрежем всё).
    """
    if audio is None or getattr(audio, "size", 0) == 0 or rate <= 0:
        return audio
    mono = audio if audio.ndim == 1 else audio.mean(axis=1)
    window = max(1, int(rate * TRIM_WINDOW_S))
    usable = (len(mono) // window) * window
    if usable <= 0:
        return audio
    frames = mono[:usable].reshape(-1, window)
    loud = np.sqrt((frames ** 2).mean(axis=1)) > float(threshold)
    indexes = np.flatnonzero(loud)
    if indexes.size == 0:
        return audio
    margin_frames = max(1, int(margin / TRIM_WINDOW_S))
    start = max(0, int(indexes[0]) - margin_frames) * window
    end = min(len(mono), (int(indexes[-1]) + 1 + margin_frames) * window)
    if end <= start:
        return audio
    return audio[start:end]


def remove(path) -> None:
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
        # Проверка и захват — под общим замком звука: два одновременных start()
        # (кнопка и жест/окно) иначе открыли бы два потока, и один потерялся бы
        # незакрытым (находка аудита task-124).
        with AUDIO_LOCK:
            if self._stream is not None:
                return
            self._queue = queue.Queue()
            # Жизненный цикл потоков PortAudio сериализован общим замком: иначе
            # открытие микрофона может пересечься с открытием/закрытием потока
            # воспроизведения в другом потоке (см. core/audio.py — из-за этого
            # pythonw.exe падал с 0xc0000005).
            stream = sd.InputStream(
                samplerate=self._rate,
                channels=CHANNELS,
                dtype="float32",
                callback=lambda indata, frames, t, status: self._queue.put(indata.copy()),
            )
            try:
                stream.start()
            except BaseException:
                # Поток не поднялся (устройство занято/недоступно): нельзя оставлять
                # его в self._stream. Иначе is_active навсегда врёт, следующий
                # start() ничего не открывает, и микрофон «залипает» до перезапуска
                # Кары, а каждая запись выходит пустой (0.00 с).
                try:
                    stream.close()
                except Exception:
                    pass
                raise
            self._stream = stream

    def stop(self) -> tuple:
        # Захват потока и его закрытие — под тем же замком: иначе stop() может
        # закрыть поток, который в этот момент открывает start().
        with AUDIO_LOCK:
            if self._stream is None:
                raise RuntimeError("запись не была запущена")
            stream = self._stream
            # Снимаем признак активности ДО остановки: если stop() упадёт, микрофон
            # не останется «активным» навсегда, а следующий start() сработает.
            self._stream = None
            try:
                stream.stop()
            finally:
                stream.close()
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
        audio = trim_silence(audio, self._rate)
        path = paths.temp_file(prefix="kara_ptt_", suffix=".wav")
        sf.write(str(path), audio, self._rate)
        return str(path), audio.shape[0] / self._rate
