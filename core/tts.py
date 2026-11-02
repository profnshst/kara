import os
import tempfile
import uuid

import edge_tts


class Tts:
    def __init__(self, voice: str):
        self._voice = voice

    async def synth_cued(self, text: str) -> tuple:
        out = os.path.join(tempfile.gettempdir(), f"kara_{uuid.uuid4().hex}.mp3")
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
        return out, words
