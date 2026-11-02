"""Ядро Кары: запуск, горячие клавиши, голосовой и текстовый диалог.

Правила этого модуля:
* ни одного print с ответом модели, буфером или текстом пользователя —
  только log.* и log.content();
* любой ход (голос, чат, буфер, напоминание) обязан вернуть аватар в idle,
  даже если edge-tts, микрофон или модель упали;
* выход — штатный: микрофон, история, мост и окно закрываются по порядку.
"""

import asyncio
import atexit
import base64
import os
import re
import signal
import sys
import time

import keyboard

from . import audio, log, paths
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
from .mic import Mic, remove as remove_wav
from .stt import Stt
from .tray import start_tray
from .tts import Tts, remove as remove_mp3
from .vision import capture, clipboard_text, grab_clipboard
from .webread import fetch_text, find_urls

_log = log.get("kara.main")

# Нажатие короче — дребезг клавиши, ещё короче MIN_HOLD — «слишком коротко».
PTT_DEBOUNCE = 0.04
MIN_HOLD = 0.25
# Лимит запроса к модели и всего хода целиком (модель + озвучка + проигрывание).
LLM_TIMEOUT = 75.0
TURN_TIMEOUT = 150.0

LOOK_SCREEN_RE = re.compile(
    r"(посмотр\w*|взглян\w*|глян\w*|смотри)\s*(на\s+|во\s+)?экран\w*"
    r"|что\s+(?:у\s+меня\s+)?(?:сейчас\s+)?на\s+экране"
)
F_SCANS = {
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
}

_kara_ref = None


def welcome_marker():
    """Метка «приветствие уже показано» — в каталоге данных, не в проекте."""
    return paths.resolve(".welcomed")


def startup_maintenance() -> None:
    """Переносит старые файлы в каталог данных и чистит временные."""
    moved = paths.migrate_legacy()
    if moved:
        _log.info("Перенесла старые файлы в %s: %s", paths.DATA_DIR, ", ".join(moved))
    removed = paths.cleanup_temp(3600)
    if removed:
        _log.info("Удалено старых временных файлов: %d", removed)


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
        self._turn = None
        self._closed = False
        self._closing = False
        self.settings = load_settings()

    async def start(self) -> None:
        self._serve = asyncio.create_task(self.bridge.start())
        await asyncio.sleep(0.3)
        if self._serve.done():
            self._serve.result()
        await self._idle()

    async def stop(self) -> None:
        """Закрывает мост: сервер websockets и все подключённые окна."""
        serve = self._serve
        self._serve = None
        if serve is not None:
            serve.cancel()
            await asyncio.gather(serve, return_exceptions=True)

    async def _send(self, payload: dict) -> None:
        """Отправка в окно, которая не падает и переживает отмену хода."""
        try:
            await asyncio.shield(self.bridge.send(payload))
        except BaseException:
            pass

    async def _idle(self) -> None:
        """Гарантированно возвращает аватар в покой."""
        await self._send({"type": "state", "state": "idle"})

    async def shutdown(self, notify_gui: bool = True) -> None:
        """Штатное завершение: звук, микрофон, история, окно, мост."""
        if self._closed:
            return
        self._closed = True
        self._closing = True
        try:
            audio.stop()
        except Exception:
            pass
        if self.mic.is_active:
            try:
                path, _ = self.mic.stop()
                remove_wav(path)
            except Exception as e:
                _log.warning("Не удалось остановить микрофон: %s", e)
        try:
            self.llm.save_history()
        except Exception as e:
            _log.warning("Не удалось сохранить историю: %s", e)
        if notify_gui:
            await self._send({"type": "command", "command": "quit"})
        await self.stop()
        _log.info("Кара остановлена")

    def cleanup_sync(self) -> None:
        """Аварийная очистка без цикла событий (atexit, падение ядра)."""
        if self._closed:
            return
        self._closed = True
        self._closing = True
        try:
            audio.stop()
        except Exception:
            pass
        if self.mic.is_active:
            try:
                path, _ = self.mic.stop()
                remove_wav(path)
            except Exception as e:
                _log.warning("Не удалось остановить микрофон: %s", e)
        try:
            self.llm.save_history()
        except Exception as e:
            _log.warning("Не удалось сохранить историю: %s", e)

    def ensure_stt(self) -> Stt:
        if self.stt is None:
            _log.info("Загружаю Whisper (%s)…", WHISPER_MODEL)
            self.stt = Stt(WHISPER_MODEL, WHISPER_DEVICE, WHISPER_COMPUTE)
        return self.stt

    async def transcribe(self, path: str) -> str:
        loop = asyncio.get_running_loop()

        def work() -> str:
            return self.ensure_stt().transcribe(path)

        return await loop.run_in_executor(None, work)

    async def ask_llm(self, *args) -> str:
        """Запрос к модели с таймаутом; у клиента свой лимит REQUEST_TIMEOUT."""
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(None, self.llm.ask, *args)
        try:
            return await asyncio.wait_for(future, LLM_TIMEOUT)
        except asyncio.TimeoutError:
            _log.warning("Модель не ответила за %.1f с", LLM_TIMEOUT)
            raise

    async def notify_user(self, text: str, voice: bool = True) -> None:
        """Короткое сообщение пользователю: в окно чата и, если нужно, голосом."""
        await self._send({"type": "chat_note", "text": text})
        if voice:
            try:
                await self.speak(text)
            except Exception as e:
                _log.warning("Не удалось озвучить сообщение: %s", e)
        await self._idle()

    async def barge_in(self) -> None:
        """Прерывает текущий ход и глушит озвучку (barge-in по кнопке)."""
        audio.stop()
        task = self._turn
        self._turn = None
        if task is None or task.done():
            return
        _log.info("Barge-in: прерываю текущий ход")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def converse(self, text: str) -> None:
        """Голосовой ход: вопрос → ответ → озвучка. Всегда возвращает покой."""
        shot = self.pending_shot
        self.pending_shot = None
        try:
            if shot is not None and time.monotonic() - shot.created > VISION_TTL:
                _log.info("Скриншот устарел — не прикладываю")
                shot = None
            if shot is not None:
                _log.info("Прикладываю скриншот: %s", shot.title or "экран")
            await self.bridge.send({"type": "state", "state": "thinking"})
            answer = await self.ask_llm(text, shot.b64 if shot is not None else None)
            _log.info("Ответ получен: %s", log.content(answer))
            try:
                await self.speak(answer)
            except Exception as e:
                # Озвучка упала — текст всё равно должен дойти до пользователя.
                _log.warning("Озвучка не удалась: %s", e)
                await self._send({"type": "chat_note", "text": answer})
        except asyncio.CancelledError:
            _log.info("Голосовой ход прерван")
            raise
        except asyncio.TimeoutError:
            await self.notify_user("Модель не ответила вовремя — попробуй ещё раз.")
        except Exception as e:
            _log.warning("Ошибка ответа: %s", e)
            await self._send({"type": "state", "state": "error"})
            await asyncio.sleep(1.0)
            await self.notify_user("Что-то пошло не так. Попробуй ещё раз.", voice=False)
        finally:
            await self._idle()

    async def speak(self, text: str) -> None:
        """Озвучивает текст; всегда глушит звук, чистит mp3 и гасит состояние."""
        loop = asyncio.get_running_loop()
        mp3 = None
        try:
            mp3, words = await self.tts.synth_cued(text)
            await self.bridge.send(
                {"type": "state", "state": "talking", "text": text, "words": words}
            )
            volume = float(self.settings.get("tts_volume", 0.8))
            await loop.run_in_executor(None, audio.play, mp3, volume)
        finally:
            audio.stop()
            if mp3:
                remove_mp3(mp3)
            await self._idle()

    async def voice_turn(self, path: str) -> None:
        """Голосовой ход целиком: распознавание wav → ответ → озвучка."""
        try:
            try:
                text = await self.transcribe(path)
            except Exception as e:
                _log.warning("Ошибка распознавания: %s", e)
                await self.notify_user("Не смогла распознать запись.", voice=False)
                return
            finally:
                remove_wav(path)
            _log.info("Распознано: %s", log.content(text or "(тишина)"))
            if not text:
                return
            if LOOK_SCREEN_RE.search(text.lower()):
                try:
                    shot = await asyncio.get_running_loop().run_in_executor(
                        None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                    )
                    self.pending_shot = shot
                    _log.info(
                        "Скриншот по команде: %s %dx%d (%d КБ)",
                        shot.title or "экран",
                        shot.width,
                        shot.height,
                        shot.size // 1024,
                    )
                except Exception as e:
                    _log.warning("Ошибка скриншота: %s", e)
            await self.converse(text)
        finally:
            await self._idle()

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
                    p = paths.temp_file(prefix="kara_paste_", suffix=".jpg")
                    p.write_bytes(base64.b64decode(snap.b64))
                    return "image", str(p), ""
                txt = clipboard_text()
                if txt:
                    return "text", "", txt
                return "none", "", ""

            got = await loop.run_in_executor(None, paste_grab)
            if got[0] == "image":
                _log.info("Чат: вставлена картинка из буфера")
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
                _log.warning("Настройки не сохранены: %s", errors)
            else:
                _log.info("Настройки сохранены")

    async def do_chat(self, payload: dict) -> None:
        loop = asyncio.get_running_loop()
        text = str(payload.get("text") or "").strip()
        files = [p for p in (payload.get("files") or []) if isinstance(p, str)]
        voice = bool(payload.get("voice", True))
        try:
            await self.bridge.send({"type": "state", "state": "thinking"})
            texts, images, notes = await loop.run_in_executor(
                None, build_attachments, files
            )
            for note in notes:
                await self.bridge.send({"type": "chat_note", "text": note})
            pages = []
            for url in find_urls(text)[:2]:
                page = await loop.run_in_executor(None, fetch_text, url)
                pages.append("Содержимое страницы %s:\n%s" % (url, page))
                _log.info("Открыла ссылку: %s", url)
            if LOOK_SCREEN_RE.search(text.lower()):
                try:
                    self.pending_shot = await loop.run_in_executor(
                        None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                    )
                except Exception as e:
                    _log.warning("Ошибка скриншота: %s", e)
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
                _log.info("Скриншот устарел — не прикладываю")
                shot = None
            if shot is not None:
                images = images + [shot.b64]
            answer = await self.ask_llm(
                text, None, images, "\n\n".join(texts + pages) or None
            )
            _log.info("Ответ получен: %s", log.content(answer))
            await self.bridge.send({"type": "chat_assistant", "text": answer})
            if voice:
                try:
                    await self.speak(answer)
                except Exception as e:
                    _log.warning("Озвучка не удалась: %s", e)
        except asyncio.CancelledError:
            _log.info("Ход в чате прерван")
            if not self._closing:
                # Окно чата блокирует ввод до ответа — снимаем блокировку.
                await self._send(
                    {"type": "chat_assistant", "text": "Прервано — слушаю тебя."}
                )
            raise
        except asyncio.TimeoutError:
            await self._send(
                {
                    "type": "chat_assistant",
                    "text": "Модель не ответила вовремя. Попробуй ещё раз.",
                }
            )
        except Exception as e:
            _log.warning("Ошибка чата: %s", e)
            await self._send(
                {"type": "chat_assistant", "text": "Что-то пошло не так: %s" % e}
            )
        finally:
            await self._idle()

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

        try:
            grabbed = await loop.run_in_executor(None, grab)
            if grabbed is None:
                _log.info("Буфер обмена пуст")
                await self.speak("Буфер обмена пуст. Скопируй что-нибудь и нажми ещё раз.")
                return
            if grabbed[0] == "image":
                snap = grabbed[1]
                self.pending_shot = snap
                _log.info(
                    "Буфер: картинка %dx%d (%d КБ)",
                    snap.width,
                    snap.height,
                    snap.size // 1024,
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
                _log.info("Буфер: текст (%d символов)", size)
                await self.converse(
                    "Пользователь скопировал в буфер обмена текст:\n\n«%s»\n\n"
                    "Коротко объясни, что это такое. Если это ссылка, термин или код — "
                    "поясни в двух словах, зачем это может понадобиться." % content
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _log.warning("Ошибка буфера: %s", e)
            await self._send({"type": "state", "state": "error"})
            await asyncio.sleep(1.0)
        finally:
            await self._idle()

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
        _log.info(
            "Напоминание поставлено: %s через %.1f мин", log.content(text), minutes
        )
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
        _log.info("Напоминание сработало: %s", log.content(text))
        await self.bridge.send({"type": "reminder", "text": text})
        try:
            await self.speak("Напоминание: " + text)
        except Exception as e:
            _log.warning("Ошибка озвучки напоминания: %s", e)
        finally:
            await self._idle()


def install_signal_handlers(loop, events) -> None:
    """SIGINT/SIGTERM/SIGBREAK → штатное завершение через очередь событий.

    Первый сигнал запускает штатную очистку, повторный — выходит немедленно,
    чтобы зависшее завершение нельзя было не прервать.
    """
    seen = {"count": 0}

    def handler(_signum, _frame) -> None:
        seen["count"] += 1
        if seen["count"] > 1:
            os._exit(1)
        try:
            loop.call_soon_threadsafe(events.put_nowait, "quit")
        except RuntimeError:
            pass

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, handler)
        except (OSError, ValueError):
            _log.warning("Не удалось перехватить %s", name)


async def hotkey_mode() -> None:
    global _kara_ref
    kara = Kara()
    _kara_ref = kara
    await kara.start()
    loop = asyncio.get_running_loop()
    kara._loop = loop
    events: asyncio.Queue = asyncio.Queue()
    kara._events = events
    kara.bridge.on_message = kara.handle_gui
    install_signal_handlers(loop, events)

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
            _log.debug("Клавиша без привязки: %s (scan %s)", name, e.scan_code)

    # Глобально вешаем только удержание голоса и скрытие аватара.
    # Клавиша диалога (chat_key) остаётся локальной для окна Кары — иначе
    # глобальная буква перехватывала бы набор текста в любом приложении.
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

    async def ensure_api_key() -> bool:
        """Ключ проверяется при каждом запуске, а не только при первом.

        Раньше окно ввода открывалось лишь до появления файла .welcomed, поэтому
        пропавший ключ (переустановка, чистка каталога данных) приводил к тихой
        поломке: Кара запускалась и не отвечала, ничего не объясняя.
        """
        if read_key():
            return True
        if not await kara.bridge.wait_client(45):
            _log.warning("Окно не подключилось — ввод ключа отложен до следующего запуска")
            return False
        _log.info("Ключ API не задан — открываю окно ввода")
        await asyncio.to_thread(prompt_and_apply, kara, loop)
        if not read_key():
            _log.warning("Ключ так и не задан — Кара не сможет отвечать")
            await kara.bridge.send(
                {
                    "type": "chat_note",
                    "text": "Нет API-ключа: трей → «API-ключ…». Без него Кара не отвечает.",
                }
            )
            return False
        _log.info("Ключ API задан")
        return True

    async def first_run_welcome() -> None:
        marker = welcome_marker()
        if marker.exists():
            return
        try:
            _log.info("Первый запуск — приветствие")
            await kara.speak(WELCOME_TEXT)
            marker.write_text("ok", encoding="utf-8")
        except Exception as e:
            _log.warning("Не удалось проиграть приветствие: %s", e)

    async def startup_checks() -> None:
        if not await ensure_api_key():
            return
        await first_run_welcome()

    welcome_task = asyncio.create_task(startup_checks())
    drag_task = asyncio.create_task(drag_watch())
    try:
        start_tray(kara, loop)
    except Exception as e:
        _log.warning("Трей недоступен: %s", e)
    _log.info(
        "Кара core запущен (мост %s:%s). Держи %s и говори, отпусти — Кара ответит. "
        "%s — показать экран, %s — объяснить буфер. Клавиша %s открывает диалог, "
        "когда окно Кары активно (глобально — пункт трея «Диалог с Карой…»). "
        "Ctrl+C — выход.",
        BRIDGE_HOST,
        BRIDGE_PORT,
        kara.settings["ptt_key"].upper(),
        kara.settings["see_hotkey"].upper(),
        kara.settings["clip_hotkey"].upper(),
        kara.settings["chat_key"].upper(),
    )

    recording = False
    busy = False
    press_at = 0.0
    current_turn = None

    def on_turn_done(task: asyncio.Task) -> None:
        nonlocal busy, current_turn
        if current_turn is not task:
            return  # это уже отработанный старый ход
        current_turn = None
        busy = False
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            _log.warning("Ход завершился ошибкой: %s", exc)
            asyncio.ensure_future(kara._idle())

    async def timed_turn(coro) -> None:
        """Ход целиком с таймаутом; barge-in отменяет его как задачу."""
        try:
            await asyncio.wait_for(coro, TURN_TIMEOUT)
        except asyncio.CancelledError:
            _log.info("Ход отменён")
            raise
        except asyncio.TimeoutError:
            _log.warning("Ход прерван по таймауту (%.0f с)", TURN_TIMEOUT)
            await kara.notify_user("Ответа всё нет — попробуй ещё раз.")

    def spawn_turn(coro) -> None:
        nonlocal busy, current_turn
        if busy:
            return
        busy = True
        task = asyncio.ensure_future(timed_turn(coro))
        current_turn = task
        kara._turn = task
        task.add_done_callback(on_turn_done)

    try:
        while True:
            kind = await events.get()
            if isinstance(kind, tuple):
                name, payload = kind
                if name != "chat" or busy:
                    continue
                spawn_turn(kara.do_chat(payload))
                continue
            if kind == "quit":
                _log.info("Завершаю работу по сигналу")
                break
            if kind == "clip":
                if busy or recording:
                    continue
                spawn_turn(kara.explain_clipboard())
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
                    _log.warning("Ошибка скриншота: %s", e)
                    continue
                kara.pending_shot = shot
                _log.info(
                    "Скриншот: %s %dx%d (%d КБ) — приложу к следующему вопросу",
                    shot.title or "экран",
                    shot.width,
                    shot.height,
                    shot.size // 1024,
                )
                if not recording and not busy:
                    await kara.bridge.send({"type": "state", "state": "seeing"})
                    await asyncio.sleep(1.2)
                    await kara._idle()
                continue
            if kind == "llm_search":
                await kara.bridge.send({"type": "state", "state": "searching"})
                continue
            if kind == "llm_thinking":
                await kara.bridge.send({"type": "state", "state": "thinking"})
                continue
            if kind == "press":
                if busy:
                    # Barge-in: пользователь заговорил — прерываем ответ.
                    await kara.barge_in()
                    busy = False
                    current_turn = None
                if not recording:
                    try:
                        kara.mic.start()
                    except Exception as e:
                        _log.warning("Ошибка микрофона: %s", e)
                        await kara.notify_user("Микрофон недоступен.", voice=False)
                        continue
                    recording = True
                    press_at = time.monotonic()
                    await kara.bridge.send({"type": "state", "state": "listening"})
            elif kind == "release" and recording:
                recording = False
                hold = time.monotonic() - press_at
                try:
                    path, duration = kara.mic.stop()
                except Exception as e:
                    # Сбой звуковой карты не должен ронять ядро: сообщаем и в покой.
                    _log.warning("Не удалось остановить микрофон: %s", e)
                    await kara.notify_user("Микрофон недоступен — запись прервана.", voice=False)
                    continue
                if hold < PTT_DEBOUNCE:
                    # Дребезг клавиши: молча выбрасываем, это не попытка говорить.
                    _log.debug("Дребезг PTT (%.0f мс) — игнорирую", hold * 1000)
                    remove_wav(path)
                    await kara._idle()
                    continue
                if hold < MIN_HOLD:
                    _log.info("Слишком короткое нажатие (%.2f с)", hold)
                    remove_wav(path)
                    await kara.notify_user(
                        "Слишком короткое нажатие — удерживай %s, пока говоришь."
                        % kara.settings["ptt_key"].upper()
                    )
                    continue
                _log.debug("Запись: %.2f с (звук %.2f с)", hold, duration)
                spawn_turn(kara.voice_turn(path))
    finally:
        welcome_task.cancel()
        drag_task.cancel()
        if recording:
            try:
                path, _ = kara.mic.stop()
                remove_wav(path)
            except Exception:
                pass
        if current_turn is not None and not current_turn.done():
            kara._closing = True
            current_turn.cancel()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        await kara.shutdown()


async def console_mode() -> None:
    global _kara_ref
    kara = Kara()
    _kara_ref = kara
    await kara.start()
    _log.info(
        "Kara core запущен (мост %s:%s). Пустая строка — выход, !stt — распознать wav.",
        BRIDGE_HOST,
        BRIDGE_PORT,
    )
    loop = asyncio.get_running_loop()
    kara._loop = loop
    kara.bridge.on_message = kara.handle_gui
    try:
        while True:
            try:
                text = (await loop.run_in_executor(None, input, "> ")).strip()
            except EOFError:
                break
            if not text:
                break
            if text == "!stt":
                path = (
                    await loop.run_in_executor(None, input, "путь к аудио: ")
                ).strip().strip('"')
                await kara.bridge.send({"type": "state", "state": "listening"})
                _log.info("Распознаю…")
                heard = await kara.transcribe(path)
                _log.info("Распознано: %s", log.content(heard or "(пусто)"))
                if not heard:
                    await kara._idle()
                    continue
                text = heard
            await kara.converse(text)
    finally:
        # В консольном режиме окно аватара не закрываем: это отладочный запуск.
        await kara.shutdown(notify_gui=False)


def sync_cleanup() -> None:
    """Аварийная очистка для atexit: микрофон, история, звук."""
    kara = _kara_ref
    if kara is not None:
        kara.cleanup_sync()


async def main() -> None:
    log.setup("--verbose" in sys.argv or "-v" in sys.argv)
    startup_maintenance()
    atexit.register(sync_cleanup)
    if "--console" in sys.argv:
        await console_mode()
    else:
        await hotkey_mode()


if __name__ == "__main__":
    exit_code = 0
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        _log.exception("Критическая ошибка ядра")
        exit_code = 1
    finally:
        sync_cleanup()
    # faster-whisper/numpy тянут Intel OpenMP, который иногда падает в
    # forrtl-abort при финализации интерпретатора. Всё уже закрыто штатно,
    # поэтому выходим сразу — так процесс завершается чисто.
    os._exit(exit_code)
