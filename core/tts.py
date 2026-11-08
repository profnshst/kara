import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import edge_tts
import numpy

from . import log, paths

_log = log.get("kara.tts")

# Сервис edge-tts периодически закрывает поток без единого байта аудио
# (NoAudioReceived): это транзиентный сбой сервиса, а не ошибка текста —
# повтор сразу после него обычно успешен. Замерено на реальном сервисе:
# 2 сбоя на 12 синтезов (~17 %), оба вылечены немедленным повтором.
# Без повторов Кара молчала примерно в каждой шестой озвучке.
ATTEMPTS = 3
RETRY_PAUSE = 0.2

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


class Tts:
    def __init__(self, voice: str):
        self._voice = voice
        #: True, если последний синтез сделан запасным голосом Windows.
        self.used_fallback = False
        #: Прогревали ли синтез в этой сессии (повторный прогрев не нужен).
        self._warmed = False
        #: Слова (WordBoundary) последнего ПОТОКОВОГО синтеза — для липсинка.
        self.last_stream_words = []
        #: Оборвался ли последний поток ПОСЛЕ того, как уже пошёл звук: тогда
        #: вызывающий дополняет остаток фразы из файла.
        self.last_stream_broken = False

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
        communicate = edge_tts.Communicate(text, self._voice, boundary="WordBoundary")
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
        out = paths.temp_file(prefix=prefix, suffix=".mp3")
        try:
            last = None
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    words = await self._synth_once(text, out)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    last = e
                else:
                    if out.stat().st_size > 0:
                        if self.used_fallback:
                            # Облако вернулось — возвращаемся к основному голосу,
                            # чтобы Кара не осталась «на запасном» до перезапуска.
                            _log.info("Облачный голос снова работает — возвращаюсь к нему")
                            self.used_fallback = False
                        return str(out), words
                    last = RuntimeError("сервис вернул ответ без аудио")
                _log.warning(
                    "Синтез не удался (попытка %d/%d): %s", attempt, ATTEMPTS, last
                )
                if attempt < ATTEMPTS:
                    await asyncio.sleep(RETRY_PAUSE * attempt)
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
        """
        self.last_stream_words = []
        codec = _mp3_decoder()
        communicate = edge_tts.Communicate(text, self._voice, boundary="WordBoundary")
        got_audio = False
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                data = chunk["data"]
                if not data:
                    continue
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

    async def synth_stream(self, text: str):
        """Отдаёт речь КУСКАМИ по мере прихода: (PCM mono float32, частота).

        Зачем: файловый путь ждёт весь mp3 и только потом начинает говорить —
        отсюда секунды тишины. Здесь первый кусок играется сразу.

        Сбои не выходят наружу исключением: генератор просто заканчивается.
        Если не пришло НИ ОДНОГО куска — speak() откатится на файловый путь
        (а тот, при отказе сервиса, — на встроенный голос Windows). Если часть
        уже сыграна и поток оборвался, вызывающий дополняет остаток из файла.
        """
        if not text or not text.strip():
            raise ValueError("нечего синтезировать: пустой текст")
        self.last_stream_broken = False
        for attempt in range(1, ATTEMPTS + 1):
            produced = False
            try:
                async for pcm, rate in self._stream_once(text):
                    produced = True
                    yield pcm, rate
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — облако шумит, повторяем
                _log.warning(
                    "Поток синтеза оборвался (попытка %d/%d): %s",
                    attempt,
                    ATTEMPTS,
                    e.__class__.__name__,
                )
                if produced:
                    # Часть уже звучит: повторять нельзя (будет дубль), поэтому
                    # помечаем обрыв — вызывающий дополнит остаток из файла.
                    self.last_stream_broken = True
                    return
            else:
                if produced:
                    return
                _log.warning("Поток синтеза без аудио (попытка %d/%d)", attempt, ATTEMPTS)
            if attempt < ATTEMPTS:
                await asyncio.sleep(RETRY_PAUSE * attempt)
        return
