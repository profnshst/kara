import asyncio
import base64
import re
import sys
import tempfile
import time
from pathlib import Path

import keyboard

from .audio import play

from . import apikey
from .apikey import prompt_and_apply, read_key
from .bridge import Bridge
from .chatcontent import build_attachments
from .config import (
    BRIDGE_HOST,
    BRIDGE_PORT,
    HIDE_HOTKEY,
    TTS_VOICE,
    VISION_JPEG_QUALITY,
    VISION_MAX_WIDTH,
    VISION_TTL,
    WELCOME_TEXT,
    WHISPER_COMPUTE,
    WHISPER_DEVICE,
    WHISPER_MODEL,
    apply_settings,
    load_settings,
    save_settings,
)
from .llm import Llm
from .mic import Mic
from .stt import Stt
from .tray import start_tray
from .tts import Tts
from .vision import capture, clipboard_text, grab_clipboard
from .webread import fetch_text, find_urls

MIN_HOLD = 0.25
WELCOME_MARKER = Path(__file__).resolve().parent.parent / ".welcomed"
LOOK_SCREEN_RE = re.compile(
    r"(посмотр\w*|взглян\w*|глян\w*|смотри)\s*(на\s+|во\s+)?экран\w*"
    r"|что\s+(?:у\s+меня\s+)?(?:сейчас\s+)?на\s+экране"
)
F_SCANS = {
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
}


class Kara:
    def __init__(self):
        self.bridge = Bridge(BRIDGE_HOST, BRIDGE_PORT)
        self.tts = Tts(TTS_VOICE)
        self.llm = Llm()
        self.llm.reminder_tool = self.reminder_tool
        self.stt = None
        self.mic = Mic()
        self.pending_shot = None
        self._serve = None
        self._loop = None
        self._events = None
        self._keys = None
        self.settings = load_settings()

    async def start(self) -> None:
        self._serve = asyncio.create_task(self.bridge.start())
        await asyncio.sleep(0.3)
        if self._serve.done():
            self._serve.result()
        await self.bridge.send({"type": "state", "state": "idle"})

    async def stop(self) -> None:
        if self._serve is not None:
            self._serve.cancel()

    def ensure_stt(self) -> Stt:
        if self.stt is None:
            print("Загружаю Whisper (%s)..." % WHISPER_MODEL)
            self.stt = Stt(WHISPER_MODEL, WHISPER_DEVICE, WHISPER_COMPUTE)
        return self.stt

    async def transcribe(self, path: str) -> str:
        loop = asyncio.get_running_loop()

        def work() -> str:
            return self.ensure_stt().transcribe(path)

        return await loop.run_in_executor(None, work)

    async def converse(self, text: str) -> None:
        loop = asyncio.get_running_loop()
        shot = self.pending_shot
        self.pending_shot = None
        if shot is not None and time.monotonic() - shot.created > VISION_TTL:
            print("Скриншот устарел — не прикладываю")
            shot = None
        if shot is not None:
            print("Прикладываю скриншот: %s" % (shot.title or "экран"))
        await self.bridge.send({"type": "state", "state": "thinking"})
        try:
            image = shot.b64 if shot is not None else None
            answer = await loop.run_in_executor(None, self.llm.ask, text, image)
        except Exception as e:
            print("Ошибка LLM:", e)
            await self.bridge.send({"type": "state", "state": "error"})
            await asyncio.sleep(1.5)
            await self.bridge.send({"type": "state", "state": "idle"})
            return
        print("Кара:", answer)
        await self.speak(answer)

    async def speak(self, text: str) -> None:
        loop = asyncio.get_running_loop()
        mp3, words = await self.tts.synth_cued(text)
        await self.bridge.send(
            {"type": "state", "state": "talking", "text": text, "words": words}
        )
        volume = float(self.settings.get("tts_volume", 0.8))
        await loop.run_in_executor(None, play, mp3, volume)
        await self.bridge.send({"type": "state", "state": "idle"})

    async def handle_gui(self, payload: dict) -> None:
        kind = payload.get("type")
        if kind == "chat_user" and self._events is not None:
            self._events.put_nowait(("chat", payload))
        elif kind == "get_settings":
            await self.bridge.send({"type": "settings", "settings": self.settings})
        elif kind == "chat_clipboard_paste":
            loop = asyncio.get_running_loop()

            def paste_grab():
                snap = grab_clipboard(VISION_MAX_WIDTH, VISION_JPEG_QUALITY)
                if snap is not None:
                    d = Path(tempfile.gettempdir()) / "kara_paste"
                    d.mkdir(parents=True, exist_ok=True)
                    p = d / ("kara_%d.jpg" % int(time.time() * 1000))
                    p.write_bytes(base64.b64decode(snap.b64))
                    return "image", str(p), ""
                txt = clipboard_text()
                if txt:
                    return "text", "", txt
                return "none", "", ""

            got = await loop.run_in_executor(None, paste_grab)
            if got[0] == "image":
                print("Чат: вставлена картинка из буфера")
            await self.bridge.send(
                {
                    "type": "chat_clipboard_paste_result",
                    "kind": got[0],
                    "path": got[1],
                    "text": got[2],
                }
            )
        elif kind == "save_settings":
            merged, errors = apply_settings(payload.get("settings"), self.settings)
            if not errors:
                self.settings = merged
                save_settings(merged)
            if self._keys is not None:
                self._keys.update(
                    ptt=self.settings["ptt_key"],
                    see=self.settings["see_hotkey"],
                    clip=self.settings["clip_hotkey"],
                )
            await self.bridge.send(
                {"type": "settings", "settings": self.settings, "errors": errors}
            )
            if errors:
                print("Настройки не сохранены:", errors)
            else:
                print("Настройки сохранены:", self.settings)

    async def do_chat(self, payload: dict) -> None:
        loop = asyncio.get_running_loop()
        text = str(payload.get("text") or "").strip()
        files = [p for p in (payload.get("files") or []) if isinstance(p, str)]
        voice = bool(payload.get("voice", True))
        await self.bridge.send({"type": "state", "state": "thinking"})
        try:
            texts, images, notes = await loop.run_in_executor(
                None, build_attachments, files
            )
            for note in notes:
                await self.bridge.send({"type": "chat_note", "text": note})
            pages = []
            for url in find_urls(text)[:2]:
                page = await loop.run_in_executor(None, fetch_text, url)
                pages.append("Содержимое страницы %s:\n%s" % (url, page))
                print("Открыла ссылку:", url)
            if LOOK_SCREEN_RE.search(text.lower()):
                try:
                    self.pending_shot = await loop.run_in_executor(
                        None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                    )
                except Exception as e:
                    print("Ошибка скриншота:", e)
            if not text:
                if pages:
                    text = "Пользователь прислал ссылку. Кратко расскажи, о чём эта страница и что там главное."
                elif images and not texts:
                    text = "Пользователь прислал картинки без вопроса. Расскажи, что на них."
                elif texts:
                    text = "Пользователь прислал файлы без вопроса. Кратко расскажи, что внутри."
                else:
                    text = "Пользователь прислал пустое сообщение — вежливо спроси, что он хотел."
            shot = self.pending_shot
            self.pending_shot = None
            if shot is not None and time.monotonic() - shot.created > VISION_TTL:
                print("Скриншот устарел — не прикладываю")
                shot = None
            if shot is not None:
                images = images + [shot.b64]
            answer = await loop.run_in_executor(
                None, self.llm.ask, text, None, images, "\n\n".join(texts + pages) or None
            )
        except Exception as e:
            print("Ошибка чата:", e)
            await self.bridge.send(
                {"type": "chat_assistant", "text": "Что-то пошло не так: %s" % e}
            )
            await self.bridge.send({"type": "state", "state": "idle"})
            return
        print("Кара (чат):", answer)
        await self.bridge.send({"type": "chat_assistant", "text": answer})
        if voice:
            await self.speak(answer)
        else:
            await self.bridge.send({"type": "state", "state": "idle"})

    async def explain_clipboard(self) -> None:
        loop = asyncio.get_running_loop()

        def grab():
            img = grab_clipboard(VISION_MAX_WIDTH, VISION_JPEG_QUALITY)
            if img is not None:
                return ("image", img)
            txt = clipboard_text()
            if txt and txt.strip():
                return ("text", txt.strip())
            return None

        grabbed = await loop.run_in_executor(None, grab)
        if grabbed is None:
            print("Буфер обмена пуст")
            await self.speak("Буфер обмена пуст. Скопируй что-нибудь и нажми ещё раз.")
            return
        if grabbed[0] == "image":
            snap = grabbed[1]
            self.pending_shot = snap
            print(
                "Буфер: картинка %dx%d (%d КБ)"
                % (snap.width, snap.height, snap.size // 1024)
            )
            await self.converse(
                "Пользователь скопировал в буфер обмена картинку — она приложена к сообщению. "
                "Скажи коротко, что на ней изображено и что там примечательного."
            )
        else:
            content = grabbed[1]
            size = len(content)
            if size > 4000:
                content = content[:4000] + "…"
            print("Буфер: текст (%d символов)" % size)
            await self.converse(
                "Пользователь скопировал в буфер обмена текст:\n\n«%s»\n\n"
                "Коротко объясни, что это такое. Если это ссылка, термин или код — "
                "поясни в двух словах, зачем это может понадобиться." % content
            )

    def reminder_tool(self, args: dict) -> str:
        try:
            minutes = float(args.get("delay_minutes", 0))
        except (TypeError, ValueError):
            return "Не смогла разобрать delay_minutes — нужно число минут."
        text = str(args.get("text") or "").strip() or "Напоминание"
        if minutes < 0.1:
            minutes = 0.1
        if minutes > 10080:
            minutes = 10080
        if self._loop is None:
            return "Напоминания сейчас недоступны."
        self._loop.call_soon_threadsafe(self._spawn_reminder, minutes * 60.0, text)
        print("Напоминание поставлено: %.60s через %.1f мин" % (text, minutes))
        if minutes < 1:
            when = "меньше чем через минуту"
        elif minutes < 60:
            when = "через %d мин" % round(minutes)
        else:
            when = "через %.1f ч" % (minutes / 60.0)
        return "Напоминание установлено (%s): %s" % (when, text)

    def _spawn_reminder(self, delay: float, text: str) -> None:
        asyncio.get_running_loop().create_task(self._fire_reminder(delay, text))

    async def _fire_reminder(self, delay: float, text: str) -> None:
        await asyncio.sleep(delay)
        print("Напоминание сработало:", text)
        await self.bridge.send({"type": "reminder", "text": text})
        try:
            await self.speak("Напоминание: " + text)
        except Exception as e:
            print("Ошибка озвучки напоминания:", e)


async def hotkey_mode() -> None:
    kara = Kara()
    await kara.start()
    loop = asyncio.get_running_loop()
    kara._loop = loop
    events: asyncio.Queue = asyncio.Queue()
    kara._events = events
    kara.bridge.on_message = kara.handle_gui

    keys = {
        "ptt": kara.settings["ptt_key"],
        "see": kara.settings["see_hotkey"],
        "clip": kara.settings["clip_hotkey"],
    }
    kara._keys = keys

    def on_any(e) -> None:
        name = (e.name or "").lower()
        if name == keys["ptt"]:
            loop.call_soon_threadsafe(
                events.put_nowait, "press" if e.event_type == "down" else "release"
            )
            return
        if e.event_type != "down":
            return
        now = time.monotonic()
        if name == keys["see"] or e.scan_code == F_SCANS.get(keys["see"], -1):
            if now - see_state["t"] < 1.5:
                return
            see_state["t"] = now
            loop.call_soon_threadsafe(events.put_nowait, "see")
            return
        if name == keys["clip"] or e.scan_code == F_SCANS.get(keys["clip"], -1):
            if now - clip_state["t"] < 1.0:
                return
            clip_state["t"] = now
            loop.call_soon_threadsafe(events.put_nowait, "clip")
            return
        if (
            name
            and name not in (keys["ptt"], keys["see"], keys["clip"])
            and name.startswith("f")
            and len(name) <= 3
        ):
            print("Клавиша без привязки:", name, e.scan_code)

    keyboard.add_hotkey(HIDE_HOTKEY, lambda: loop.call_soon_threadsafe(events.put_nowait, "toggle"))
    see_state = {"t": 0.0}
    clip_state = {"t": 0.0}
    keyboard.hook(on_any)

    def on_llm(kind: str) -> None:
        loop.call_soon_threadsafe(events.put_nowait, "llm_" + kind)

    kara.llm.notify = on_llm

    async def drag_watch() -> None:
        last = False
        while True:
            await asyncio.sleep(0.15)
            on = keyboard.is_pressed("ctrl") and keyboard.is_pressed("alt")
            if on != last:
                last = on
                await kara.bridge.send({"type": "command", "command": "drag", "on": on})

    async def welcome() -> None:
        if WELCOME_MARKER.exists():
            return
        if not await kara.bridge.wait_client(45):
            print("Превью не подключилось — приветствие отложено до следующего запуска")
            return
        if not read_key():
            print("Ключ API не задан — открываю окно ввода")
            await asyncio.to_thread(prompt_and_apply, kara, loop)
        if not read_key():
            print("Ключ так и не задан — приветствие пропущено")
            return
        try:
            print("Первый запуск — приветствие")
            await kara.speak(WELCOME_TEXT)
            WELCOME_MARKER.write_text("ok", encoding="utf-8")
        except Exception as e:
            print("Не удалось проиграть приветствие:", e)

    welcome_task = asyncio.create_task(welcome())
    drag_task = asyncio.create_task(drag_watch())
    try:
        start_tray(kara, loop)
    except Exception as e:
        print("Трей недоступен:", e)
    print(
        "Кара core запущен (мост %s:%s). Держи %s и говори, отпусти — Кара ответит. "
        "%s — показать экран, %s — объяснить буфер, %s — окно диалога. Ctrl+C — выход."
        % (
            BRIDGE_HOST,
            BRIDGE_PORT,
            kara.settings["ptt_key"].upper(),
            kara.settings["see_hotkey"].upper(),
            kara.settings["clip_hotkey"].upper(),
            kara.settings["chat_key"].upper(),
        )
    )
    recording = False
    busy = False
    try:
        while True:
            kind = await events.get()
            if isinstance(kind, tuple):
                name, payload = kind
                if name != "chat" or busy:
                    continue
                busy = True
                try:
                    await kara.do_chat(payload)
                except Exception as e:
                    print("Ошибка чата:", e)
                    await kara.bridge.send(
                        {"type": "chat_assistant", "text": "Что-то пошло не так: %s" % e}
                    )
                    await kara.bridge.send({"type": "state", "state": "idle"})
                busy = False
                continue
            if kind == "clip":
                if busy or recording:
                    continue
                busy = True
                try:
                    await kara.explain_clipboard()
                except Exception as e:
                    print("Ошибка буфера:", e)
                    await kara.bridge.send({"type": "state", "state": "error"})
                    await asyncio.sleep(1.5)
                    await kara.bridge.send({"type": "state", "state": "idle"})
                busy = False
                continue
            if kind == "toggle":
                await kara.bridge.send({"type": "command", "command": "toggle"})
                continue
            if kind == "see":
                try:
                    shot = await loop.run_in_executor(
                        None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                    )
                except Exception as e:
                    print("Ошибка скриншота:", e)
                    continue
                kara.pending_shot = shot
                print(
                    "Скриншот: %s %dx%d (%d КБ) — приложу к следующему вопросу"
                    % (shot.title or "экран", shot.width, shot.height, shot.size // 1024)
                )
                if not recording and not busy:
                    await kara.bridge.send({"type": "state", "state": "seeing"})
                    await asyncio.sleep(1.2)
                    await kara.bridge.send({"type": "state", "state": "idle"})
                continue
            if kind == "llm_search":
                await kara.bridge.send({"type": "state", "state": "searching"})
                continue
            if kind == "llm_thinking":
                await kara.bridge.send({"type": "state", "state": "thinking"})
                continue
            if kind == "press" and not recording and not busy:
                try:
                    kara.mic.start()
                except Exception as e:
                    print("Ошибка микрофона:", e)
                    await kara.bridge.send({"type": "state", "state": "error"})
                    await asyncio.sleep(1.5)
                    await kara.bridge.send({"type": "state", "state": "idle"})
                    continue
                recording = True
                await kara.bridge.send({"type": "state", "state": "listening"})
            elif kind == "release" and recording:
                recording = False
                path, duration = kara.mic.stop()
                if duration < MIN_HOLD:
                    print("Слишком короткое нажатие (%.2f с)" % duration)
                    await kara.bridge.send({"type": "state", "state": "idle"})
                    continue
                busy = True
                try:
                    text = await kara.transcribe(path)
                except Exception as e:
                    print("Ошибка STT:", e)
                    await kara.bridge.send({"type": "state", "state": "error"})
                    await asyncio.sleep(1.5)
                    await kara.bridge.send({"type": "state", "state": "idle"})
                    busy = False
                    continue
                print("Ты:", text or "(тишина)")
                if text:
                    if LOOK_SCREEN_RE.search(text.lower()):
                        try:
                            kara.pending_shot = await loop.run_in_executor(
                                None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                            )
                            print(
                                "Скриншот по команде: %s %dx%d (%d КБ)"
                                % (
                                    kara.pending_shot.title or "экран",
                                    kara.pending_shot.width,
                                    kara.pending_shot.height,
                                    kara.pending_shot.size // 1024,
                                )
                            )
                        except Exception as e:
                            print("Ошибка скриншота:", e)
                    try:
                        await kara.converse(text)
                    except Exception as e:
                        print("Ошибка ответа:", e)
                        await kara.bridge.send({"type": "state", "state": "error"})
                        await asyncio.sleep(1.5)
                        await kara.bridge.send({"type": "state", "state": "idle"})
                else:
                    await kara.bridge.send({"type": "state", "state": "idle"})
                busy = False
    finally:
        welcome_task.cancel()
        drag_task.cancel()
        if recording:
            try:
                kara.mic.stop()
            except Exception:
                pass
        await kara.stop()


async def console_mode() -> None:
    kara = Kara()
    await kara.start()
    print(
        "Kara core запущен (мост %s:%s). Пустая строка — выход, !stt — распознать wav."
        % (BRIDGE_HOST, BRIDGE_PORT)
    )
    loop = asyncio.get_running_loop()
    kara._loop = loop
    kara.bridge.on_message = kara.handle_gui
    while True:
        text = (await loop.run_in_executor(None, input, "> ")).strip()
        if not text:
            break
        if text == "!stt":
            path = (
                await loop.run_in_executor(None, input, "путь к аудио: ")
            ).strip().strip('"')
            await kara.bridge.send({"type": "state", "state": "listening"})
            print("Распознаю...")
            heard = await kara.transcribe(path)
            print("Распознано:", heard or "(пусто)")
            if not heard:
                await kara.bridge.send({"type": "state", "state": "idle"})
                continue
            text = heard
        await kara.converse(text)
    await kara.stop()


async def main() -> None:
    if "--console" in sys.argv:
        await console_mode()
    else:
        await hotkey_mode()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
