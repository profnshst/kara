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

Почему флаг остановки у каждого игрока свой (аудит task-124, task-133)

    Раньше флаг (_stop_flag) и признак «играет» (_playing) были ОДНИ на модуль.
    Любое новое воспроизведение сбрасывало флаг в начале — значит, barge-in,
    пришедший ровно в этот момент, терялся и ответ доигрывал; уведомление,
    начавшееся во время ответа, снимало остановку для ответа; а is_playing() не
    различал источники. Теперь у каждого проигрывателя СВОЙ флаг (_StopToken),
    а активные игроки лежат в реестре: stop() гасит все, но ничей флаг не трогает
    чужой.
"""

import queue
import threading
import time

import numpy
import sounddevice as sd
import soundfile as sf

from . import log

_log = log.get("kara.audio")

#: Один замок на все операции жизненного цикла потоков PortAudio.
AUDIO_LOCK = threading.RLock()

#: Блок воспроизведения: чаще проверяем флаг остановки — быстрее barge-in.
BLOCK_SECONDS = 0.1

#: Сколько ждём, пока рабочий поток доиграет очередь и закроет своё устройство.
#: Это предел ожидания БЕЗ ПРОГРЕССА (см. StreamPlayer.close): пока звук идёт,
#: ждём сколько нужно, а вот залипший драйвер (вынули наушники, монопольный
#: режим) не должен вешать голосовой ход — раньше join(600) вешал его на 10 минут
#: (находка аудита task-124).
PLAYER_CLOSE_TIMEOUT = 3.0

#: Реестр активных проигрывателей: stop() гасит ВСЕ, но флаг у каждого свой.
_players_lock = threading.Lock()
_players = set()

#: Номер последней остановки. Проигрыватель запоминает его при создании: если
#: между созданием и первым куском успел прийти stop() (barge-in ровно в этот
#: момент), игрок молчит — иначе ответ доиграл бы вопреки остановке.
_stop_generation = 0

#: Диагностический признак «остановку запрашивали». Воспроизведением НЕ
#: управляет (для этого у игроков свои флаги) — оставлен, чтобы внешние проверки
#: видели сам факт запроса.
_stop_flag = threading.Event()


def _current_generation() -> int:
    """Номер текущей «эпохи» остановок (атомарно для игроков)."""
    with _players_lock:
        return _stop_generation


class _StopToken:
    """Флаг остановки ОДНОГО воспроизведения + запись в общем реестре.

    Живёт ровно столько, сколько играет звук: play() и StreamPlayer берут свой
    токен. stop() обходит реестр и поднимает флаги — поэтому остановка не
    теряется, а новый звук не снимает чужую остановку.
    """

    __slots__ = ("stop",)

    def __init__(self) -> None:
        self.stop = threading.Event()

    def request_stop(self) -> None:
        """Просит это воспроизведение остановиться (проверяется между блоками)."""
        self.stop.set()

    def register(self) -> None:
        with _players_lock:
            _players.add(self)

    def unregister(self) -> None:
        with _players_lock:
            _players.discard(self)


def _close_stream(stream) -> None:
    """Закрывает поток PortAudio, если он есть. Ошибки закрытия не важнее звука.

    Закрывать обязан ТОТ ЖЕ поток, который открыл, и всегда под AUDIO_LOCK:
    иначе PortAudio трогают двое, и pythonw.exe падает с 0xc0000005.
    """
    if stream is None:
        return
    with AUDIO_LOCK:
        try:
            stream.stop()
        except Exception:  # noqa: BLE001 — поток мог не успеть запуститься
            pass
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass


def _channels(data) -> int:
    return 1 if data.ndim == 1 else int(data.shape[1])


def _open_stream(samplerate: int, channels: int):
    """Открывает и запускает поток; при неподдерживаемой частоте — с ресемплингом.

    Неудавшийся поток обязательно закрываем (и первый, и второй): иначе при
    занятом или пропавшем устройстве потоки PortAudio копились незакрытыми, и
    через несколько попыток звук переставал открываться вовсе — до перезапуска
    Кары (находка аудита task-124).
    """
    stream = None
    try:
        stream = sd.OutputStream(samplerate=samplerate, channels=channels, dtype="float32")
        stream.start()
        return stream, samplerate, False
    except Exception:
        _close_stream(stream)
        stream = None
        default_rate = int(round(sd.query_devices(kind="output")["default_samplerate"]))
        if default_rate == samplerate:
            raise
    try:
        stream = sd.OutputStream(samplerate=default_rate, channels=channels, dtype="float32")
        stream.start()
        return stream, default_rate, True
    except Exception:
        _close_stream(stream)
        raise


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
    token = _StopToken()
    stream = None
    rate = samplerate
    token.register()
    try:
        with AUDIO_LOCK:
            stream, rate, need_resample = _open_stream(samplerate, channels)
        if need_resample:
            data = _resample(data, samplerate, rate)
        block = max(256, int(rate * BLOCK_SECONDS))
        for offset in range(0, len(data), block):
            if token.stop.is_set():
                break
            chunk = data[offset : offset + block]
            if chunk.size == 0:
                break
            stream.write(numpy.ascontiguousarray(chunk))
    finally:
        token.unregister()
        _close_stream(stream)


class StreamPlayer:
    """Потоковое воспроизведение: куски PCM играются по мере прихода.

    Отличие от play(): там файл уже целиком в памяти, здесь куски приходят по
    сети. Поток PortAudio открывается при первом куске, наполняется из очереди в
    отдельном рабочем потоке и закрывается ТЕМ ЖЕ потоком — из чужого потока
    PortAudio не трогаем (иначе снова 0xc0000005). stop() поднимает флаг ЭТОГО
    игрока: рабочий поток проверит его между блоками, очистит очередь и выйдет.
    """

    def __init__(self, volume: float = 1.0, on_first_audio=None):
        self._volume = float(volume)
        self._on_first_audio = on_first_audio
        self._queue: "queue.Queue" = queue.Queue()
        self._thread = None
        self._stopped = False
        #: Свой флаг остановки: общий флаг ломал barge-in (см. заголовок файла).
        self._token = _StopToken()
        #: «Эпоха» на момент создания: если stop() пришёл до первого куска, игрок
        #: молчит (barge-in не теряется).
        self._generation = _current_generation()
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

    def request_stop(self) -> None:
        """Просит этот игрок остановиться. Именно это зовёт модульный stop()."""
        self._token.request_stop()

    def feed(self, pcm, samplerate: int) -> None:
        """Кладёт кусок (float32, mono) в очередь; вызывающий не ждёт."""
        if self._stopped or pcm is None:
            return
        if _current_generation() != self._generation:
            # Между созданием игрока и первым куском пришла остановка: этот ответ
            # больше не нужен, новых кусков не принимаем (находка task-124).
            self._stopped = True
            self._token.request_stop()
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
            # Регистрируем ДО старта потока: иначе stop(), пришедший между
            # start() и первым блоком, не нашёл бы игрока и потерялся.
            self._token.register()
            self._thread.start()
        self._queue.put(data)

    def close(self, timeout: float = PLAYER_CLOSE_TIMEOUT) -> None:
        """Доиграет очередь и закроет поток. Вызывать из чужого потока можно.

        ``timeout`` — сколько ждать БЕЗ ПРОГРЕССА, а не общий предел: длинный
        ответ доигрывается столько, сколько нужно (played_seconds растут), но
        если они перестали расти, значит драйвер не забирает звук. Тогда просим
        поток выйти и больше не ждём: закрывать его поток PortAudio из чужого
        потока нельзя — 0xc0000005 (находка аудита task-124: прежние 600 с вешали
        голосовой ход на 10 минут).
        """
        thread = self._thread
        if thread is None:
            self._stopped = True
            return
        self._stopped = True        # новые куски игнорируем
        self._queue.put(None)       # доиграть очередь и выйти
        deadline = time.monotonic() + timeout
        played = self.played_seconds
        while thread.is_alive():
            thread.join(timeout=0.05)
            if not thread.is_alive():
                break
            if self.played_seconds > played:
                played = self.played_seconds
                deadline = time.monotonic() + timeout
            elif time.monotonic() >= deadline:
                break
        if thread.is_alive():
            self._token.request_stop()   # выйдет между блоками, когда сможет
            _log.warning(
                "Воспроизведение не двигается уже %.1f с (драйвер не забирает "
                "звук?) — отпускаю ход, устройство закроет сам поток",
                timeout,
            )
            return
        self._drain()               # ни кусков, ни «стоп-метки» в очереди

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
        token = self._token
        try:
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
                if item is None or token.stop.is_set():
                    break
                data = item * self._volume
                if need_resample:
                    data = _resample(data, samplerate, rate)
                for offset in range(0, len(data), block):
                    if token.stop.is_set():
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
                if token.stop.is_set():
                    break
        except Exception as e:  # noqa: BLE001 — звук не должен ронять ход
            self.error = e
        finally:
            self._drain()
            token.unregister()
            _close_stream(stream)


def stop() -> None:
    """Просит остановиться ВСЁ воспроизведение (barge-in).

    Специально НЕ трогает PortAudio: поток закроет тот, кто его открыл.
    """
    global _stop_generation
    _stop_flag.set()
    with _players_lock:
        _stop_generation += 1
        players = list(_players)
    for player in players:
        try:
            player.request_stop()
        except Exception:  # noqa: BLE001 — остановка не важнее хода
            pass


def is_playing() -> bool:
    """Идёт ли воспроизведение прямо сейчас (любой из игроков)."""
    with _players_lock:
        return bool(_players)
