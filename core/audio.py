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

import queue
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


def play(path: str, volume: float = 1.0, skip_seconds: float = 0.0) -> None:
    """Играет файл целиком или до вызова stop(). Управление возвращает всегда.

    ``skip_seconds`` — сколько секунд начала пропустить: нужно, когда часть фразы
    уже сыграна потоком и файловый путь дополняет остаток (чтобы не повторяться).
    """
    data, samplerate = sf.read(path, dtype="float32")
    if getattr(data, "size", 0) == 0:
        return
    if skip_seconds > 0:
        skip = int(float(skip_seconds) * samplerate)
        if skip >= len(data):
            return  # всё уже прозвучало
        data = data[skip:]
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


class StreamPlayer:
    """Потоковое воспроизведение: куски PCM играются по мере прихода.

    Отличие от play(): там файл уже целиком в памяти, здесь куски приходят по
    сети. Поток PortAudio открывается при первом куске, наполняется из очереди в
    отдельном рабочем потоке и закрывается ТЕМ ЖЕ потоком — из чужого потока
    PortAudio не трогаем (иначе снова 0xc0000005). stop() только поднимает общий
    флаг: рабочий поток проверит его между блоками, очистит очередь и выйдет сам.
    """

    def __init__(self, volume: float = 1.0, on_first_audio=None):
        self._volume = float(volume)
        self._on_first_audio = on_first_audio
        self._queue: "queue.Queue" = queue.Queue()
        self._thread = None
        self._stopped = False
        #: Сколько секунд реально ушло в устройство (для дополнения файлом).
        self.played_seconds = 0.0
        #: Задержка устройства: сколько звука ещё «в пути» к колонкам. Нужна
        #: липсинку: окно двигает губы по тому, что СЛЫШНО, а не по тому, что
        #: отдано в поток (жалоба владельца 09.11.2026 — губы уходили вперёд).
        self.latency = 0.0
        #: Ушёл ли в устройство хотя бы один блок.
        self.wrote_any = False
        #: Исключение рабочего потока (если было) — наружу не бросаем.
        self.error = None

    def feed(self, pcm, samplerate: int) -> None:
        """Кладёт кусок (float32, mono) в очередь; вызывающий не ждёт."""
        if self._stopped or pcm is None:
            return
        data = numpy.asarray(pcm, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        data = numpy.ascontiguousarray(data.reshape(-1))
        if data.size == 0:
            return
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._work, args=(int(samplerate),), daemon=True
            )
            self._thread.start()
        self._queue.put(data)

    def close(self, timeout: float = 600.0) -> None:
        """Доигрывает очередь и закрывает поток. Вызывать в рабочем потоке."""
        if self._thread is None:
            self._stopped = True
            return
        self._queue.put(None)
        self._thread.join(timeout=timeout)
        self._stopped = True

    def _drain(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def _work(self, samplerate: int) -> None:
        stream = None
        rate = samplerate
        need_resample = False
        try:
            _stop_flag.clear()
            _playing.set()
            with AUDIO_LOCK:
                stream, rate, need_resample = _open_stream(samplerate, 1)
            try:
                # Задержка буфера устройства: её вычитаем при расчёте метки
                # липсинка («что сейчас слышно»). Если драйвер не сообщает —
                # считаем нулевой и работаем как раньше.
                self.latency = float(getattr(stream, "latency", 0.0) or 0.0)
            except Exception:
                self.latency = 0.0
            block = max(256, int(rate * BLOCK_SECONDS))
            first = True
            while True:
                item = self._queue.get()
                if item is None or _stop_flag.is_set():
                    break
                data = item * self._volume
                if need_resample:
                    data = _resample(data, samplerate, rate)
                for offset in range(0, len(data), block):
                    if _stop_flag.is_set():
                        break
                    piece = numpy.ascontiguousarray(data[offset : offset + block])
                    if piece.size == 0:
                        continue
                    stream.write(piece)
                    self.wrote_any = True
                    self.played_seconds += piece.size / float(rate)
                    if first:
                        first = False
                        if self._on_first_audio is not None:
                            try:
                                self._on_first_audio()
                            except Exception:
                                pass
                if _stop_flag.is_set():
                    break
        except Exception as e:  # noqa: BLE001 — звук не должен ронять ход
            self.error = e
        finally:
            _playing.clear()
            self._drain()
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
