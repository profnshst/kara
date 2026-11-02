import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["WHISPER_MODEL"] = "base"

from core.audio import play
from core.config import TTS_VOICE, WHISPER_COMPUTE, WHISPER_DEVICE
from core.stt import Stt
from core.tts import Tts, remove as remove_mp3


async def run() -> None:
    tts = Tts(TTS_VOICE)
    phrase = "Привет! Я Кара, твой голосовой ассистент."
    print("1) Синтез речи:", phrase)
    mp3, words = await tts.synth_cued(phrase)
    print("   готово:", mp3, os.path.getsize(mp3), "байт,", len(words), "слов")
    try:
        print("2) Воспроизведение (вы должны услышать голос)...")
        await asyncio.to_thread(play, mp3)
        print("3) Распознавание через faster-whisper (base)...")
        stt = Stt("base", WHISPER_DEVICE, WHISPER_COMPUTE)
        heard = stt.transcribe(mp3)
    finally:
        remove_mp3(mp3)
    print("   распознано:", heard or "(пусто)")
    ok = bool(heard) and "кара" in heard.lower()
    print("ИТОГ:", "OK" if ok else "ПРОВЕРЬ ВРУЧНУЮ")


if __name__ == "__main__":
    asyncio.run(run())
