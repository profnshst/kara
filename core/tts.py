import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import edge_tts
import numpy

from . import log, paths

_log = log.get("kara.tts")

# Сервис edge-tts периодически закрывает поток без единого байта аудио
# (NoAudioReceived): это транзиентный сбой сервиса, а не ошибка текста.
# Файловый путь: ДВЕ попытки, а не три (замер 20.11.2026: при приступе отказ
# приходит за ~3 с — третья попытка это ещё ~3 с тишины впустую). Пауза 0,6 с:
# за 0,2 с сервис не успевает очнуться, а 0,5–0,7 — успевает (повтор проходил).
ATTEMPTS = 2
RETRY_PAUSE = 0.6

# --- предохранитель против приступов облака --------------------------------
# edge-tts — бесплатная неофициальная конечная точка: отказывает приступами
# (20.11.2026: 8 отказов NoAudioReceived на 8 фраз, при этом в здоровом
# состоянии ответ 0,8–1,3 с). Долбить сервис и ждать в такой приступ
# бессмысленно: два отказа в коротком окне — значит дальше будет только
# тишина, поэтому уходим на встроенный голос Windows и BREAKER_HOLD секунд
# облако не трогаем. Это штатное поведение: в журнал пишем INFO, не WARNING.
BREAKER_WINDOW = 30.0   # за какое окно считаем отказы облака, секунды
BREAKER_THRESHOLD = 2   # столько отказов в окне открывает предохранитель
BREAKER_HOLD = 60.0     # сколько не трогаем облако, секунды

# --- обрывы потока: СВОИ таймауты вместо штатных секунд-минут ----------------
# Причина задержек, найденная 20.11.2026: у edge_tts.Communicate по умолчанию
# connect_timeout=10 и receive_timeout=60, а Кара эти параметры не задавала.
# Поэтому «сервис не прислал аудио» означало зависание до минуты, а попыток
# потока было три — в живой сессии это дало медиану синтеза 9,2 с и максимум
# 57,9 с. Замер того же сервиса с этой машины: поток отдаёт ПЕРВЫЙ кусок за
# 0,78–4,05 с (весь поток 1,1–8,5 с), файловый путь готов за 1,16–1,31 с.
# Значит свои пределы — секунды: подключение 5 с, чтение 6 с.
STREAM_CONNECT_TIMEOUT = 5
STREAM_RECEIVE_TIMEOUT = 6

# --- кэш коротких фраз ------------------------------------------------------
#: Кэшируем ТОЛЬКО короткие реплики. Смысл: служебные и повторяющиеся фразы
#: («Готово.», «Сейчас: …», «Секунду…») синтезируются один раз, а содержимое
#: разговора (пересказы писем, ответы по существу) в кэш не попадает вовсе.
CACHE_MAX_CHARS = 160
#: Сколько файлов держим: кэш лежит в KARA_TEMP_DIR и не должен расти бесконечно.
CACHE_MAX_FILES = 50
#: Имя каталога кэша внутри KARA_TEMP_DIR.
CACHE_FOLDER = "tts-cache"

#: Фраза для прогрева: её никто не слышит, важен только поднятый сеанс связи.
#: Первый синтез в сессии платит за установку соединения — по замерам это
#: секунды, и платить их в момент ответа пользователю незачем.
WARMUP_TEXT = "Ага."

# Запасной голос — встроенный синтез Windows (System.Speech). Он работает без
# интернета, поэтому Кара не замолкает, когда облако отказывает. Так было
# 04.11.2026: сервис Microsoft три минуты на каждую фразу отвечал «No audio was
# received», и Кара молчала, хотя распознавание и ответы работали.
SAPI_TIMEOUT = 90.0

_SAPI_SCRIPT = """
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $ru = $synth.GetInstalledVoices() |
    Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'ru*' } |
    Select-Object -First 1
  if ($ru) { $synth.SelectVoice($ru.VoiceInfo.Name) }
  $synth.SetOutputToWaveFile($env:KARA_SAPI_OUT)
  $synth.Speak($env:KARA_SAPI_TEXT)
} finally {
  $synth.Dispose()
}
"""


def sapi_available() -> bool:
    """Есть ли встроенный голос Windows (запасной путь озвучки)."""
    return sys.platform == "win32"


def sapi_wav(text: str, out: Path) -> bool:
    """Пишет речь встроенным голосом Windows в WAV. Возвращает успех.

    Текст передаём переменной окружения: так кириллица доходит без возни с
    кавычками и кодировкой командной строки.
    """
    if not sapi_available():
        return False
    env = dict(os.environ)
    env["KARA_SAPI_TEXT"] = text
    env["KARA_SAPI_OUT"] = str(out)
    try:
        done = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _SAPI_SCRIPT,
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=SAPI_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as e:
        _log.warning("Встроенный голос Windows не сработал: %s", e.__class__.__name__)
        return False
    if done.returncode != 0 or not out.exists() or out.stat().st_size <= 0:
        _log.warning("Встроенный голос Windows не дал звука (код %s)", done.returncode)
        return False
    return True


def remove(path) -> None:
    """Удаляет mp3 после воспроизведения — временные файлы не копятся."""
    if not path:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


def _mp3_decoder():
    """Инкрементальный декодер MP3.

    PyAV уже в поставке (78 МБ), поэтому новый вес не появляется. Важно, что он
    умеет `parse()` — то есть принимает ЧАСТЬ файла и отдаёт готовые кадры:
    именно так куски сети превращаются в звук по мере прихода.
    """
    import av  # noqa: PLC0415 — тяжёлый импорт, нужен только на потоковом пути

    return av.CodecContext.create("mp3", "r")


def _frame_to_pcm(frame):
    """Кадр PyAV -> mono float32 (в диапазоне [-1, 1]).

    `to_ndarray()` в этой версии PyAV не принимает format=, поэтому приводим тип
    сами: edge-tts отдаёт mp3, который декодируется в int16 (s16p).
    """
    data = frame.to_ndarray()
    if data.dtype == numpy.int16:
        data = data.astype("float32") / 32768.0
    elif data.dtype == numpy.int32:
        data = data.astype("float32") / 2147483648.0
    elif data.dtype == numpy.uint8:
        data = (data.astype("float32") - 128.0) / 128.0
    else:
        data = data.astype("float32")
    if data.ndim == 2 and data.shape[0] > 1:
        data = data.mean(axis=0)
    else:
        data = data.reshape(-1)
    return numpy.ascontiguousarray(data, dtype="float32")


def _decode_mp3_file(path):
    """MP3-файл (например, из кэша) -> куски PCM mono float32."""
    import av  # noqa: PLC0415 — тяжёлый импорт, нужен только на пути звука

    container = av.open(str(path))
    try:
        for frame in container.decode(audio=0):
            pcm = _frame_to_pcm(frame)
            if pcm.size:
                yield pcm, int(frame.sample_rate)
    finally:
        container.close()


class _CloudOnBreaker(RuntimeError):
    """Облако не трогаем: предохранитель открыт. Ведёт прямо к встроенному голосу."""


class Tts:
    def __init__(self, voice: str):
        self._voice = voice
        #: True, если последний синтез сделан запасным голосом Windows.
        self.used_fallback = False
        #: Прогревали ли синтез в этой сессии (повторный прогрев не нужен).
        self._warmed = False
        #: Кэш коротких фраз можно выключить (проверки, отладка).
        self.cache_enabled = True
        #: Слова (WordBoundary) последнего ПОТОКОВОГО синтеза — для липсинка.
        self.last_stream_words = []
        #: Оборвался ли последний поток ПОСЛЕ того, как уже пошёл звук: тогда
        #: вызывающий дополняет остаток фразы из файла.
        self.last_stream_broken = False
        #: Предохранитель облака: времена последних отказов (монотонные секунды).
        self._fail_times: list = []
        #: До какого монотонного времени облако не трогаем (0.0 — можно звать).
        self._blocked_until = 0.0

    def _communicate(self, text: str):
        """Клиент сервиса с НАШИМИ таймаутами (штатные — 10 и 60 секунд).

        Одно место создания клиента: и файловый путь, и поток получают один и
        тот же предел ожидания. Именно из-за штатного receive_timeout=60 попытка
        без аудио висела до минуты.
        """
        return edge_tts.Communicate(
            text,
            self._voice,
            boundary="WordBoundary",
            connect_timeout=STREAM_CONNECT_TIMEOUT,
            receive_timeout=STREAM_RECEIVE_TIMEOUT,
        )

    # --- кэш коротких фраз --------------------------------------------------

    def _cache_dir(self) -> Path:
        return paths.TEMP_DIR / CACHE_FOLDER

    def _cache_key(self, text: str) -> str:
        """Ключ кэша: текст + голос (голос не меняется, но пусть будет в ключе)."""
        raw = ("%s\x00%s" % (self._voice, text)).encode("utf-8")
        return hashlib.sha1(raw).hexdigest()

    def _cache_paths(self, text: str):
        base = self._cache_dir() / self._cache_key(text)
        return base.with_suffix(".mp3"), base.with_suffix(".json")

    def _cache_lookup(self, text: str):
        """(путь, слова) из кэша или None. Только короткие фразы."""
        if not self.cache_enabled or len(text) > CACHE_MAX_CHARS:
            return None
        try:
            mp3, meta = self._cache_paths(text)
            if not mp3.is_file() or mp3.stat().st_size == 0:
                return None
            words = json.loads(meta.read_text(encoding="utf-8")) if meta.is_file() else []
            os.utime(mp3, None)  # отмечаем как «свежий»: чистим давно не нужное
            return mp3, list(words)
        except Exception:  # noqa: BLE001 — кэш не важнее синтеза
            return None

    def _cache_store(self, text: str, data: bytes, words: list) -> None:
        """Кладёт КОРОТКУЮ фразу в кэш. Любая беда — просто не кэшируем."""
        if not self.cache_enabled or len(text) > CACHE_MAX_CHARS or not data:
            return
        try:
            folder = self._cache_dir()
            folder.mkdir(parents=True, exist_ok=True)
            mp3, meta = self._cache_paths(text)
            mp3.write_bytes(data)
            meta.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
            self._cache_prune()
        except Exception as e:  # noqa: BLE001 — кэш не важнее ответа
            _log.debug("Кэш фраз не записался: %s", e.__class__.__name__)

    def _cache_prune(self) -> None:
        """Держим не больше CACHE_MAX_FILES фраз, начиная с самых старых."""
        try:
            files = sorted(
                self._cache_dir().glob("*.mp3"), key=lambda item: item.stat().st_mtime
            )
            for old in files[:-CACHE_MAX_FILES] if len(files) > CACHE_MAX_FILES else []:
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 — чистка не важнее работы
            pass

    async def warmup(self) -> bool:
        """Готовит синтез заранее: поднимает сеанс связи холостой фразой.

        Зачем: первый синтез в сессии платит за установку соединения (по замерам
        — секунды), и платить их в момент ответа пользователю незачем. Заодно это
        проверка, что голос вообще работает, — до того, как человек ждёт ответ.
        Фразу никто не слышит: файл сразу удаляется.

        Никогда не бросает исключение: прогрев не важнее самой работы Кары.
        Возвращает True, если сеанс поднялся. Вызывать лучше фоновой задачей при
        старте, чтобы не задерживать запуск.
        """
        if self._warmed:
            return True
        if self.cloud_blocked():
            # Облако на предохранителе: прогревать нечего, сеанс не поднимем.
            _log.debug("Прогрев синтеза пропущен: облако на предохранителе")
            return False
        started = time.monotonic()
        warmed = False
        try:
            path, _words = await self._synth_to_file(WARMUP_TEXT)
            remove(path)
            warmed = True
        except Exception as e:  # noqa: BLE001 — прогрев не должен ничего ломать
            _log.warning("Прогрев синтеза не удался: %s", e.__class__.__name__)
        self._warmed = warmed
        _log.info(
            "Прогрев синтеза: %.2f с (%s)",
            time.monotonic() - started,
            "готов" if warmed else "не удался",
        )
        return warmed

    async def _synth_once(self, text: str, out: Path) -> list:
        """Одна попытка синтеза; файл каждый раз перезаписывается с нуля."""
        words = []
        communicate = self._communicate(text)
        with open(out, "wb") as f:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    f.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    words.append(
                        {
                            "t": round(chunk["offset"] / 1e7, 3),
                            "d": round(chunk["duration"] / 1e7, 3),
                            "w": chunk["text"],
                        }
                    )
        return words

    # --- предохранитель от приступов облака ----------------------------------

    def cloud_blocked(self) -> bool:
        """Открыт ли предохранитель: облако сейчас не трогаем."""
        return self._blocked_until > time.monotonic()

    def reset_breaker(self) -> None:
        """Сбрасывает предохранитель и счётчик отказов (проверки, ручной сброс)."""
        self._fail_times = []
        self._blocked_until = 0.0

    def _note_cloud_failure(self) -> None:
        """Считает отказ облака: два отказа в окне — предохранитель на минуту."""
        now = time.monotonic()
        self._fail_times = [t for t in self._fail_times if now - t <= BREAKER_WINDOW]
        self._fail_times.append(now)
        if len(self._fail_times) < BREAKER_THRESHOLD or self._blocked_until > now:
            return
        self._blocked_until = now + BREAKER_HOLD
        _log.info(
            "Облачный синтез отключён на %.0f с: %d отказа за %.0f с — отвечаю "
            "встроенным голосом Windows",
            BREAKER_HOLD,
            len(self._fail_times),
            BREAKER_WINDOW,
        )

    def _note_cloud_success(self) -> None:
        """Успех облака: счётчик отказов сброшен, предохранитель закрыт."""
        was_blocked = self._blocked_until > 0.0
        self._fail_times = []
        self._blocked_until = 0.0
        if was_blocked:
            _log.info("Облачный синтез снова работает — возвращаюсь к облачному голосу")

    async def synth_cued(self, text: str, prefix: str = "kara_") -> tuple:
        """Синтезирует РЕЧЬ КАРЫ в наш временный каталог; возвращает (путь, слова).

        Это единственная публичная точка синтеза: её зовёт speak() ядра, поэтому
        весь пользовательский текст проходит один путь. Прогрев и заполняющая
        реакция пользуются внутренним воркером напрямую — их фразы не речь Кары,
        а служебные (см. warmup).
        """
        return await self._synth_to_file(text, prefix)

    async def _synth_to_file(self, text: str, prefix: str = "kara_") -> tuple:
        """Синтез в файл: повторы, запасной голос Windows, чистка при отмене.

        Транзиентный сбой повторяется. Пустой ответ сервиса (0 байт аудио, но
        без исключения) — тоже сбой: иначе наружу ушёл бы пустой mp3, который
        потом не проигрывается (LibsndfileError). Пустой текст отсекаем сразу,
        чтобы не ходить в сеть и не создавать временный файл.

        ``prefix`` позволяет пометить файл по назначению (например, заполняющая
        реакция) — по имени в каталоге сразу видно, что это.
        """
        if not text or not text.strip():
            raise ValueError("нечего синтезировать: пустой текст")
        # Кэш: одинаковую короткую фразу не синтезируем дважды. Из кэша файл
        # КОПИРУЕМ — speak() удаляет полученный mp3 после проигрывания, и кэш
        # нельзя отдавать ему «в руки».
        cached = self._cache_lookup(text)
        if cached is not None:
            cached_path, cached_words = cached
            try:
                out = paths.temp_file(prefix=prefix, suffix=".mp3")
                shutil.copyfile(str(cached_path), str(out))
                _log.info("Синтез из кэша: %d символов", len(text))
                return str(out), cached_words
            except Exception as e:  # noqa: BLE001 — не вышло, синтезируем как обычно
                _log.debug("Кэш не отдался: %s", e.__class__.__name__)
        out = paths.temp_file(prefix=prefix, suffix=".mp3")
        try:
            if self.cloud_blocked():
                # Предохранитель открыт: не тратим тишину на заведомо мёртвый сервис.
                _log.debug("Облако на предохранителе — сразу встроенный голос")
                raise _CloudOnBreaker("облачный синтез на предохранителе")
            last = None
            for attempt in range(1, ATTEMPTS + 1):
                if self.cloud_blocked():
                    # Предохранитель открылся на предыдущем отказе: не тратим
                    # ещё ~3 с тишины на заведомо мёртвый сервис.
                    break
                try:
                    words = await self._synth_once(text, out)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    last = e
                    self._note_cloud_failure()
                else:
                    if out.stat().st_size > 0:
                        self._note_cloud_success()
                        if self.used_fallback:
                            # Облако вернулось — возвращаемся к основному голосу,
                            # чтобы Кара не осталась «на запасном» до перезапуска.
                            _log.info("Облачный голос снова работает — возвращаюсь к нему")
                            self.used_fallback = False
                        try:
                            self._cache_store(text, out.read_bytes(), words)
                        except Exception:  # noqa: BLE001 — кэш не важнее ответа
                            pass
                        return str(out), words
                    last = RuntimeError("сервис вернул ответ без аудио")
                    self._note_cloud_failure()
                _log.warning(
                    "Синтез не удался (попытка %d/%d): %s", attempt, ATTEMPTS, last
                )
                if attempt < ATTEMPTS and not self.cloud_blocked():
                    await asyncio.sleep(RETRY_PAUSE)
            if last is None:
                raise _CloudOnBreaker("облачный синтез на предохранителе")
            raise last
        except asyncio.CancelledError:
            remove(out)
            raise
        except BaseException as e:  # noqa: BLE001 — облако не отдало аудио
            # Запасной путь: встроенный голос Windows. Без него Кара молчит
            # ровно тогда, когда сервис недоступен, — а это самое обидное.
            wav = paths.temp_file(prefix="kara_sapi_", suffix=".wav")
            loop = asyncio.get_running_loop()
            ok = False
            if sapi_available():
                try:
                    ok = await loop.run_in_executor(None, sapi_wav, text, wav)
                except Exception as se:  # noqa: BLE001
                    _log.warning("Запасная озвучка не сработала: %s", se.__class__.__name__)
            if ok:
                if isinstance(e, _CloudOnBreaker):
                    # Штатное поведение предохранителя: не пугаем владельца WARNING.
                    _log.info("Говорю встроенным голосом Windows: облако на предохранителе")
                else:
                    _log.warning(
                        "Облачный голос недоступен (%s) — говорю встроенным голосом Windows",
                        e,
                    )
                self.used_fallback = True
                remove(out)
                return str(wav), []
            remove(out)
            remove(wav)
            raise

    async def _stream_once(self, text: str):
        """Один проход потока edge-tts: отдаёт (PCM mono, частота) и копит слова.

        Тот же голос и та же интонация, что у файлового пути: это тот же поток
        сервиса, просто мы не ждём конца файла. Пустой чанк аудио (у edge-tts
        бывает) пропускаем; если аудио не пришло вовсе — это ошибка, наверх.

        Заодно складывает байты mp3 в кэш: короткая фраза второй раз возьмётся
        оттуда, без сети.
        """
        self.last_stream_words = []
        codec = _mp3_decoder()
        communicate = self._communicate(text)
        raw = bytearray()
        got_audio = False
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                data = chunk["data"]
                if not data:
                    continue
                raw += data
                for packet in codec.parse(data):
                    for frame in codec.decode(packet):
                        pcm = _frame_to_pcm(frame)
                        if pcm.size:
                            got_audio = True
                            yield pcm, int(frame.sample_rate)
            elif chunk["type"] == "WordBoundary":
                self.last_stream_words.append(
                    {
                        "t": round(chunk["offset"] / 1e7, 3),
                        "d": round(chunk["duration"] / 1e7, 3),
                        "w": chunk["text"],
                    }
                )
        if not got_audio:
            raise RuntimeError("сервис вернул поток без аудио")
        self._cache_store(text, bytes(raw), list(self.last_stream_words))

    async def synth_stream(self, text: str):
        """Отдаёт речь КУСКАМИ по мере прихода: (PCM mono float32, частота).

        Зачем: файловый путь ждёт весь mp3 и только потом начинает говорить —
        отсюда секунды тишины. Здесь первый кусок играется сразу.

        Порядок: кэш короткой фразы → ОДНА попытка потока → файловый путь (его
        решает speak()). Сбои не выходят наружу исключением: генератор просто
        заканчивается. Если часть уже сыграна и поток оборвался, вызывающий
        дополнит остаток из файла (last_stream_broken).
        """
        if not text or not text.strip():
            raise ValueError("нечего синтезировать: пустой текст")
        self.last_stream_broken = False
        if self.cloud_blocked():
            # Предохранитель открыт: поток не пробуем, вызывающий сразу возьмёт
            # встроенный голос (файловый путь тоже видит предохранитель).
            _log.debug("Поток синтеза пропущен: облако на предохранителе")
            return
        # Кэш: короткая фраза уже синтезировалась — отдаём её без сети.
        cached = self._cache_lookup(text)
        if cached is not None:
            cached_path, cached_words = cached
            self.last_stream_words = list(cached_words)
            try:
                for pcm, rate in _decode_mp3_file(cached_path):
                    yield pcm, rate
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — битый кэш не повод молчать
                _log.debug("Кэш не прочитался: %s", e.__class__.__name__)
                self.last_stream_words = []
        # РОВНО ОДНА попытка потока, без повторов. Обоснование: после неудачи
        # файловый путь (core/tts.py::_synth_to_file) даёт ТОТ ЖЕ голос за
        # ~1,3 с, а вторая потоковая попытка стоила бы ещё до 6 с. Прежние три
        # попытки с штатным receive_timeout=60 с и давали хвосты 20–57 с
        # (живая сессия 20.11.2026: медиана синтеза 9,2 с, максимум 57,9 с).
        produced = False
        agen = self._stream_once(text)
        try:
            async for pcm, rate in agen:
                produced = True
                yield pcm, rate
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — облако шумит: идём файловым путём
            self._note_cloud_failure()
            _log.info(
                "Поток синтеза не удался (%s) — играю файловым путём",
                e.__class__.__name__,
            )
            if produced:
                # Часть уже звучит: повторять нельзя (будет дубль) — помечаем
                # обрыв, вызывающий дополнит остаток из файла.
                self.last_stream_broken = True
        else:
            if produced:
                self._note_cloud_success()
        finally:
            try:
                await agen.aclose()
            except Exception:  # noqa: BLE001 — закрытие не важнее ответа
                pass
        return
