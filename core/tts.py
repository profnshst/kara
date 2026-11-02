import asyncio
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

    async def synth_cued(self, text: str) -> tuple:
        """Синтезирует речь в наш временный каталог; возвращает (путь, слова).

        Транзиентный сбой повторяется. Пустой ответ сервиса (0 байт аудио, но
        без исключения) — тоже сбой: иначе наружу ушёл бы пустой mp3, который
        потом не проигрывается (LibsndfileError). Пустой текст отсекаем сразу,
        чтобы не ходить в сеть и не создавать временный файл.
        """
        if not text or not text.strip():
            raise ValueError("нечего синтезировать: пустой текст")
        out = paths.temp_file(prefix="kara_", suffix=".mp3")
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
                        return str(out), words
                    last = RuntimeError("сервис вернул ответ без аудио")
                _log.warning(
                    "Синтез не удался (попытка %d/%d): %s", attempt, ATTEMPTS, last
                )
                if attempt < ATTEMPTS:
                    await asyncio.sleep(RETRY_PAUSE * attempt)
            raise last
        except BaseException:
            # Недописанный файл не нужен: синтез не удался или был отменён.
            remove(out)
            raise
