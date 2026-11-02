from pathlib import Path

import edge_tts

from . import paths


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

    async def synth_cued(self, text: str) -> tuple:
        """Синтезирует речь в наш временный каталог; возвращает (путь, слова)."""
        out = paths.temp_file(prefix="kara_", suffix=".mp3")
        words = []
        try:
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
        except BaseException:
            # Недописанный файл не нужен: синтез не удался или был отменён.
            remove(out)
            raise
        return str(out), words
