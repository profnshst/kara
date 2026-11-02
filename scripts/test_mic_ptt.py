import asyncio
import ctypes
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["WHISPER_MODEL"] = "base"

import keyboard

from core.audio import play
from core.config import PTT_KEY, TTS_VOICE, WHISPER_COMPUTE, WHISPER_DEVICE
from core.mic import Mic, remove as remove_wav
from core.stt import Stt
from core.tts import Tts, remove as remove_mp3


def vk(key: str) -> int:
    k = key.lower()
    if k.startswith("f") and k[1:].isdigit():
        return 0x70 + int(k[1:]) - 1
    return ord(k.upper())


async def run() -> None:
    tts = Tts(TTS_VOICE)
    mic = Mic()
    phrase = "Проверка микрофона. Я Кара, твой голосовой ассистент."
    print("1) Синтез фразы:", phrase)
    mp3, _words = await tts.synth_cued(phrase)

    events = []
    keyboard.on_press_key(PTT_KEY, lambda e: events.append("press"))
    keyboard.on_release_key(PTT_KEY, lambda e: events.append("release"))

    keybd = ctypes.windll.user32.keybd_event
    vkey = vk(PTT_KEY)
    scan = ctypes.windll.user32.MapVirtualKeyW(vkey, 0)
    print("2) Нажимаю %s, играю фразу в колонки, отпускаю %s..." % (PTT_KEY.upper(), PTT_KEY.upper()))
    keybd(vkey, scan, 0, 0)
    await asyncio.sleep(0.2)
    mic.start()
    await asyncio.to_thread(play, mp3)
    keybd(vkey, scan, 2, 0)
    await asyncio.sleep(0.4)
    path, duration = mic.stop()
    time.sleep(0.2)

    ok_keys = "press" in events and "release" in events
    ok_len = duration >= 1.0
    print("3) События клавиши:", events, "| запись:", path, "(%.2f с)" % duration)
    if not ok_len:
        print("   ВНИМАНИЕ: запись слишком короткая — колонки не играли или микрофон не писался")

    print("4) Распознавание через faster-whisper (base)...")
    stt = Stt("base", WHISPER_DEVICE, WHISPER_COMPUTE)
    heard = stt.transcribe(path)
    remove_mp3(mp3)
    remove_wav(path)
    print("   распознано:", heard or "(пусто)")

    ok = ok_keys and ok_len
    print("Горячая клавиша:", "OK" if ok_keys else "FAIL", "| Длительность записи:", "OK" if ok_len else "FAIL")
    if heard:
        print("Акустический тракт (колонки->микрофон):", "OK" if len(heard) > 5 else "слабый")
    print("ИТОГ:", "OK" if ok else "FAIL")


if __name__ == "__main__":
    asyncio.run(run())
