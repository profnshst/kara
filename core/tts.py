import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import edge_tts

from . import log, paths

_log = log.get("kara.tts")

# Сервис edge-tts периодически закрывает поток без единого байта аудио
# (NoAudioReceived): это транзиентный сбой сервиса, а не ошибка текста —
# повтор сразу после него обычно успешен. Замерено на реальном сервисе:
# 2 сбоя на 12 синтезов (~17 %), оба вылечены немедленным повтором.
# Без повторов Кара молчала примерно в каждой шестой озвучке.
ATTEMPTS = 3
RETRY_PAUSE = 0.2

#: Заполняющая реакция: играется сразу после распознавания, пока модель думает.
#: Это НЕ часть ответа — речь не меняется ни на слово, просто ожидание перестаёт
#: быть тишиной. Синтезируется заранее (см. warmup), поэтому звучит мгновенно.
FILLER_TEXT = "Секунду…"
#: Сколько ждём ответ модели, прежде чем сказать «Секунду…». Меньше — реакция
#: начнёт накладываться на быстрые ответы, больше — человек успеет удивиться
#: тишине. Подтверждено владельцем: 0.7 с и только в голосовых ходах.
FILLER_DELAY = 0.7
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


class Tts:
    def __init__(self, voice: str):
        self._voice = voice
        #: True, если последний синтез сделан запасным голосом Windows.
        self.used_fallback = False
        #: Путь к заранее синтезированной заполняющей реакции (None — не готова).
        self._filler = None
        #: Прогревали ли синтез в этой сессии (повторный прогрев не нужен).
        self._warmed = False

    @property
    def filler_path(self):
        """Путь к готовой заполняющей реакции или None, если её нет.

        Файл НЕ удаляется после проигрывания: это одна и та же короткая фраза на
        каждый ход. Поэтому играть её нужно напрямую (мимо speak()), а не через
        него — speak() чистит mp3 после воспроизведения.
        """
        return self._filler

    def drop_filler(self) -> None:
        """Убирает файл заполняющей реакции (при выходе или перед перезаписью)."""
        if self._filler:
            remove(self._filler)
            self._filler = None

    async def warmup(self) -> bool:
        """Готовит синтез заранее: поднимает сеанс связи и рендерит «Секунду…».

        Зачем: первый синтез в сессии платит за установку соединения (по замерам
        — секунды), а заполняющая реакция обязана звучать мгновенно. Заодно это
        проверка, что голос вообще работает, — до того, как пользователь ждёт
        ответ.

        Никогда не бросает исключение: прогрев не важнее самой работы Кары.
        Возвращает True, если заполняющая реакция готова. Вызывать лучше фоновой
        задачей при старте, чтобы не задерживать запуск.
        """
        if self._warmed and self._filler:
            return True
        started = time.monotonic()
        warmed = False
        try:
            path, _words = await self._synth_to_file(WARMUP_TEXT)
            remove(path)
            warmed = True
        except Exception as e:  # noqa: BLE001 — прогрев не должен ничего ломать
            _log.warning("Прогрев синтеза не удался: %s", e.__class__.__name__)
        if warmed:
            try:
                path, _words = await self._synth_to_file(FILLER_TEXT, prefix="kara_filler_")
                self.drop_filler()
                self._filler = path
            except Exception as e:  # noqa: BLE001
                _log.warning(
                    "Заполняющая реакция не синтезировалась: %s", e.__class__.__name__
                )
        self._warmed = True
        _log.info(
            "Прогрев синтеза: %.2f с, заполняющая реакция %s",
            time.monotonic() - started,
            "готова" if self._filler else "не готова",
        )
        return bool(self._filler)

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
