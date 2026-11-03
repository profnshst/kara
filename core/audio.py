"""Воспроизведение звука для Кары.

Почему собственный поток, а не sd.play()/sd.stop()

    sounddevice хранит «последний» поток в глобальной переменной _last_callback,
    а sd.stop() этот поток останавливает И ЗАКРЫВАЕТ. В Каре воспроизведение
    идёт в рабочем потоке, а остановка (barge-in и finally в speak()) — из
    главного. Два потока одновременно останавливали и закрывали один и тот же
    объект PortAudio → обращение к освобождённой памяти внутри PortAudio →
    порча кучи → падение pythonw.exe с 0xc0000005 в ntdll. Подтверждено двумя
    дампами (02.11 23:04 и 03.11 20:14, одинаковая сигнатура): стек главного
    потока внутри _cffi_backend → libportaudio64bit → winmmbase → rpcrt4.

    Здесь поток создаётся, наполняется и закрывается в ОДНОМ потоке, общего
    состояния нет, а stop() только поднимает флаг: воспроизведение проверяет его
    между блоками и выходит само. Операции жизненного цикла PortAudio
    (открыть/закрыть/старт/стоп) сериализованы AUDIO_LOCK — его же использует
    микрофон, чтобы два потока не трогали устройства одновременно.
"""

import threading

import numpy
import sounddevice as sd
import soundfile as sf

#: Один замок на все операции жизненного цикла потоков PortAudio.
AUDIO_LOCK = threading.RLock()

#: Блок воспроизведения: чаще проверяем флаг остановки — быстрее barge-in.
BLOCK_SECONDS = 0.1

_stop_flag = threading.Event()
_playing = threading.Event()


def _channels(data) -> int:
    return 1 if data.ndim == 1 else int(data.shape[1])


def _open_stream(samplerate: int, channels: int):
    """Открывает и запускает поток; при неподдерживаемой частоте — с ресемплингом."""
    try:
        stream = sd.OutputStream(samplerate=samplerate, channels=channels, dtype="float32")
        stream.start()
        return stream, samplerate, False
    except Exception:
        default_rate = int(round(sd.query_devices(kind="output")["default_samplerate"]))
        if default_rate == samplerate:
            raise
        stream = sd.OutputStream(samplerate=default_rate, channels=channels, dtype="float32")
        stream.start()
        return stream, default_rate, True


def _resample(data, src_rate: int, dst_rate: int):
    """Простая линейная передискретизация — только если устройство не умеет частоту файла."""
    count = int(round(len(data) * dst_rate / float(src_rate)))
    src_index = numpy.linspace(0.0, len(data) - 1.0, num=count)
    if data.ndim == 1:
        return numpy.interp(src_index, numpy.arange(len(data)), data).astype("float32")
    channels = [numpy.interp(src_index, numpy.arange(len(data)), data[:, ch]) for ch in range(data.shape[1])]
    return numpy.stack(channels, axis=1).astype("float32")


def play(path: str, volume: float = 1.0) -> None:
    """Играет файл целиком или до вызова stop(). Управление возвращает всегда."""
    data, samplerate = sf.read(path, dtype="float32")
    if getattr(data, "size", 0) == 0:
        return
    data = data * float(volume)
    channels = _channels(data)
    _stop_flag.clear()
    stream = None
    rate = samplerate
    _playing.set()
    try:
        with AUDIO_LOCK:
            stream, rate, need_resample = _open_stream(samplerate, channels)
        if need_resample:
            data = _resample(data, samplerate, rate)
        block = max(256, int(rate * BLOCK_SECONDS))
        for offset in range(0, len(data), block):
            if _stop_flag.is_set():
                break
            chunk = data[offset : offset + block]
            if chunk.size == 0:
                break
            stream.write(numpy.ascontiguousarray(chunk))
    finally:
        _playing.clear()
        if stream is not None:
            with AUDIO_LOCK:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass


def stop() -> None:
    """Просит воспроизведение остановиться (barge-in).

    Специально НЕ трогает PortAudio: поток закроет тот, кто его открыл.
    """
    _stop_flag.set()


def is_playing() -> bool:
    """Идёт ли воспроизведение прямо сейчас."""
    return _playing.is_set()
