"""Машина состояний hotkey-режима ядра (core/main.py) без сети и железа.

Проверяем то, что раньше ломалось незаметно: последовательность состояний при
голосовом ходе, дребезг PTT, сообщение при коротком нажатии, перебивание,
снимок экрана, объяснение буфера, команда toggle и чистый выход.
Глобальные хоткеи НЕ ставятся: keyboard.hook и add_hotkey подменены, а события
подаются через тот же колбэк on_any, который ядро регистрирует само.
"""

import asyncio
import json
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до импорта core)

from core import main as main_mod  # noqa: E402
from core import config  # noqa: E402
from core import paths  # noqa: E402


class FakeBridge:
    def __init__(self):
        self.sent = []
        self.on_message = None
        self._clients = set()
        self.kara = None

    async def start(self):
        return None

    async def send(self, payload):
        self.sent.append(payload)
        # Окно (task-73) подтверждает показ по id — изображаем именно это,
        # иначе ядро честно скажет «в окне показать не удалось».
        if payload.get("type") == "chat_show" and payload.get("id") and self.kara is not None:
            self.kara.note_chat_shown(
                {"type": "chat_shown", "id": payload["id"], "ok": True, "rect": [0, 0, 10, 10]}
            )

    async def send_to(self, client, payload):
        self.sent.append(payload)

    async def reply(self, payload):
        self.sent.append(payload)

    async def wait_client(self, timeout=45.0):
        return True

    def states(self):
        return [m.get("state") for m in self.sent if m.get("type") == "state"]

    def notes(self):
        return [m.get("text") for m in self.sent if m.get("type") == "chat_note"]


class FakeMic:
    def __init__(self, *args, **kwargs):
        self.started = False
        self.stopped = 0

    @property
    def is_active(self):
        return self.started

    def start(self):
        self.started = True

    def stop(self):
        self.started = False
        self.stopped += 1
        return "/tmp/fake.wav", 1.5


class FakeStt:
    def __init__(self, *args, **kwargs):
        self.device = "fake"

    def transcribe(self, path):
        return "привет кара"


class FakeTts:
    instances = []

    def __init__(self, *args, **kwargs):
        self.said = []
        FakeTts.instances.append(self)

    async def synth_cued(self, text):
        self.said.append(text)
        return "/tmp/fake.mp3", [{"t": 0.0, "d": 0.2, "w": "тест"}]


class FakeLlm:
    instances = []

    def __init__(self, *args, **kwargs):
        self.asked = []
        self.notify = None
        self.reminder_tool = None
        self.delay = 0.0
        #: Модель, выбранную в настройках: ядро отдаёт её через use_settings.
        self.model = config.resolve_model({})
        FakeLlm.instances.append(self)

    def use_settings(self, settings):
        """Заглушка повторяет контракт Llm: выбор модели из настроек."""
        self.model = config.resolve_model(settings)

    def ask(self, *args, **kwargs):
        self.asked.append(args[0] if args else "")
        if self.delay:
            time.sleep(self.delay)
        return "Ответ Кары"

    def set_key(self, key):
        pass

    def save_history(self):
        pass

    def clear_history(self):
        pass


class FakeMousePtt:
    """Подмена хука мыши: настоящий ставил бы глобальный хук во время тестов."""

    instances = []

    def __init__(self, on_press, on_release):
        self.on_press = on_press
        self.on_release = on_release
        self._button = 0
        self.started = False
        self.stopped = 0
        self.buttons = []
        FakeMousePtt.instances.append(self)

    @staticmethod
    def available():
        return True

    @property
    def button(self):
        return self._button

    def start(self):
        self.started = True

    def set_button(self, button):
        self._button = int(button or 0)
        self.buttons.append(self._button)

    def stop(self):
        self.stopped += 1


def fake_snapshot(title="Тестовое окно"):
    return types.SimpleNamespace(
        b64="ZmFrZQ==", title=title, width=800, height=600, size=1234, created=time.monotonic()
    )


class HotkeyModeTest(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _kara_testbase.KaraTestCase.setUp(self)
        FakeLlm.instances = []
        FakeTts.instances = []
        FakeMousePtt.instances = []
        # Помечаем «первый запуск пройден»: иначе стартовое приветствие шумит
        # в состояниях и мешает проверять именно голосовой ход.
        (self.data / ".welcomed").write_text("ok", encoding="utf-8")
        # Микрофон по кнопке мыши 4 — проверяем и подключение, и работу.
        (self.data / "settings.json").write_text(
            json.dumps(
                {
                    "ptt_key": "f9",
                    "see_hotkey": "f10",
                    "clip_hotkey": "f8",
                    "chat_key": "c",
                    "tts_volume": 0.8,
                    "ptt_mouse": 4,
                }
            ),
            encoding="utf-8",
        )
        self.bridge = FakeBridge()
        self.created = []
        self.hide_callback = None
        self.on_any = None
        self.capture_calls = []

        outer = self

        class RecordingKara(main_mod.Kara):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                outer.created.append(self)

        def fake_capture(max_width, quality):
            outer.capture_calls.append((max_width, quality))
            return fake_snapshot()

        def fake_add_hotkey(keys, callback):
            outer.hide_callback = callback

        def fake_hook(callback):
            outer.on_any = callback

        patches = [
            mock.patch.object(main_mod, "Kara", RecordingKara),
            mock.patch.object(main_mod, "Bridge", lambda host, port: self.bridge),
            mock.patch.object(main_mod, "Mic", FakeMic),
            mock.patch.object(main_mod, "Stt", FakeStt),
            mock.patch.object(main_mod, "Tts", FakeTts),
            mock.patch.object(main_mod, "Llm", FakeLlm),
            mock.patch.object(main_mod, "MousePtt", FakeMousePtt),
            mock.patch.object(main_mod, "start_tray", lambda kara, loop: None),
            mock.patch.object(main_mod, "read_key", lambda: "sk-test"),
            mock.patch.object(main_mod, "prompt_and_apply", lambda kara, loop: None),
            mock.patch.object(main_mod, "capture", fake_capture),
            mock.patch.object(main_mod, "grab_clipboard", lambda *a: None),
            mock.patch.object(main_mod, "clipboard_text", lambda: "скопированный текст"),
            mock.patch.object(main_mod, "find_urls", lambda text: []),
            mock.patch.object(main_mod, "remove_wav", lambda path: None),
            mock.patch.object(main_mod, "remove_mp3", lambda path: None),
            mock.patch.object(main_mod.audio, "play", lambda *a, **k: None),
            mock.patch.object(main_mod.audio, "stop", lambda: None),
            mock.patch.object(main_mod.keyboard, "add_hotkey", fake_add_hotkey),
            mock.patch.object(main_mod.keyboard, "hook", fake_hook),
            mock.patch.object(main_mod.keyboard, "is_pressed", lambda key: False),
            mock.patch.object(main_mod.keyboard, "unhook_all", lambda: None),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.task = asyncio.ensure_future(main_mod.hotkey_mode())
        await self.wait_for(lambda: self.on_any is not None, "ядро не зарегистрировало хук")
        # Гасим стартовые сообщения (приветствие/начальный idle).
        await asyncio.sleep(0.4)
        self.bridge.sent.clear()

    async def asyncTearDown(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
            try:
                # Ждём ОГРАНИЧЕННО: ход может стоять в executor-потоке (отмена
                # корутины не прерывает уже запущенную функцию), и при загруженной
                # машине бесконечное ожидание превращалось в зависание всего
                # набора — воспроизводилось при двух одновременных прогонах.
                await asyncio.wait_for(
                    asyncio.gather(self.task, return_exceptions=True), timeout=5.0
                )
            except asyncio.TimeoutError:
                pass
        _kara_testbase.KaraTestCase.tearDown(self)

    async def wait_for(self, predicate, message="условие не выполнено", timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.02)
        raise AssertionError(message)

    def key_event(self, name, event_type, scan_code=67):
        return types.SimpleNamespace(name=name, event_type=event_type, scan_code=scan_code)

    async def press(self, key="f9"):
        self.on_any(self.key_event(key, "down"))
        await self.wait_for(lambda: "listening" in self.bridge.states(), "нет состояния listening")

    async def release(self, key="f9"):
        self.on_any(self.key_event(key, "up"))

    # --- сценарии --------------------------------------------------------

    async def test_voice_turn_goes_through_all_states(self):
        await self.press()
        await asyncio.sleep(0.3)
        await self.release()
        await self.wait_for(
            lambda: "Ответ Кары" in " ".join(FakeTts.instances[0].said),
            "ответ не был озвучен",
        )
        await self.wait_for(
            lambda: self.bridge.states()[-1:] == ["idle"],
            "ход не завершился покоем: %s" % self.bridge.states(),
        )
        states = self.bridge.states()
        self.assertEqual(states[0], "listening")
        self.assertIn("thinking", states)
        self.assertIn("talking", states)
        self.assertEqual(states[-1], "idle", "ход не завершился покоем: %s" % states)
        self.assertTrue(FakeLlm.instances[0].asked, "модель не опрашивалась")
        self.assertEqual(
            FakeLlm.instances[0].asked[0], "привет кара", "в модель ушёл не распознанный текст"
        )
        self.assertIn(
            "Ответ Кары", " ".join(FakeTts.instances[0].said), "ответ не был озвучен"
        )
        # Скриншот не запрашивали — вложение не прикладывается.

    async def test_key_debounce_is_ignored_silently(self):
        # Порог дребезга берём заведомо большим: иначе под нагрузкой пауза между
        # нажатием и отпусканием успевает превысить 40 мс и тест «плывёт».
        with mock.patch.object(main_mod, "PTT_DEBOUNCE", 5.0):
            self.on_any(self.key_event("f9", "down"))
            await self.wait_for(lambda: "listening" in self.bridge.states(), "нет listening")
            await asyncio.sleep(0.01)
            await self.release()
            await asyncio.sleep(0.3)
        self.assertNotIn("thinking", self.bridge.states(), "дребезг всё-таки ушёл в модель")
        self.assertEqual(self.bridge.notes(), [], "дребезг не должен показывать сообщение")
        self.assertEqual(self.bridge.states()[-1], "idle")

    def test_thresholds_are_expected(self):
        """Значения порогов фиксируем отдельно от проверок поведения."""
        self.assertEqual(main_mod.PTT_DEBOUNCE, 0.04)
        self.assertEqual(main_mod.MIN_HOLD, 0.25)

    async def test_short_press_tells_user_instead_of_silence(self):
        # MIN_HOLD завышаем: любое короткое нажатие должно дать сообщение,
        # независимо от загрузки машины.
        with mock.patch.object(main_mod, "MIN_HOLD", 30.0):
            self.on_any(self.key_event("f9", "down"))
            await self.wait_for(lambda: "listening" in self.bridge.states(), "нет listening")
            await asyncio.sleep(0.12)
            await self.release()
            await self.wait_for(lambda: bool(self.bridge.notes()), "нет сообщения о коротком нажатии")
        note = self.bridge.notes()[-1]
        self.assertIn("короткое", note.lower())
        self.assertNotIn("thinking", self.bridge.states(), "короткое нажатие ушло в модель")

    async def test_barge_in_interrupts_answer(self):
        # Инстанс Llm создан вместе с Kara в asyncSetUp — берём его, не сбрасывая список.
        fake_llm = FakeLlm.instances[0]
        # Первый ход делаем долгим, чтобы успеть его прервать.
        await self.press()
        await asyncio.sleep(0.3)
        self.bridge.sent.clear()
        fake_llm.delay = 0.8
        await self.release()
        await self.wait_for(lambda: "thinking" in self.bridge.states(), "ход не начался")
        # Пользователь заговорил во время ответа.
        self.on_any(self.key_event("f9", "down"))
        await self.wait_for(lambda: "listening" in self.bridge.states(), "перебивание не началось")
        await asyncio.sleep(0.3)
        self.assertNotIn("talking", self.bridge.states(), "прерванный ход всё-таки заговорил")

    async def test_see_hotkey_takes_screenshot(self):
        self.on_any(self.key_event("f10", "down", scan_code=68))
        await self.wait_for(lambda: "seeing" in self.bridge.states(), "нет состояния seeing")
        self.assertTrue(self.capture_calls, "скриншот не запрашивался")
        self.assertIsNotNone(self.created[0].pending_shot, "скриншот не сохранён для вопроса")
        await self.wait_for(lambda: "idle" in self.bridge.states(), "нет возврата в покой")

    async def test_clip_hotkey_explains_clipboard(self):
        self.on_any(self.key_event("f8", "down", scan_code=66))
        await self.wait_for(
            lambda: "talking" in self.bridge.states() or bool(FakeLlm.instances[0].asked),
            "объяснение буфера не сработало",
        )
        asked = " ".join(FakeLlm.instances[0].asked)
        self.assertIn("скопированный текст", asked, "в модель ушёл не буфер")

    async def test_toggle_command_from_hide_hotkey(self):
        self.assertIsNotNone(self.hide_callback, "хоткей скрытия не зарегистрирован")
        self.hide_callback()
        await self.wait_for(
            lambda: any(m.get("command") == "toggle" for m in self.bridge.sent),
            "команда toggle не отправлена",
        )

    async def test_quit_finishes_cleanly(self):
        self.on_any(self.key_event("x", "down"))  # не горячая клавиша — не должно ломать
        await asyncio.sleep(0.1)
        # Событие quit кладёт сигнальный обработчик; проверим через очередь сигнала.
        self.created[0]._events.put_nowait("quit")
        await asyncio.wait_for(self.task, timeout=5.0)
        self.assertTrue(
            any(m.get("command") == "quit" for m in self.bridge.sent),
            "окну не отправлена команда выхода",
        )
        self.assertEqual(FakeMousePtt.instances[0].stopped, 1, "хук мыши не снят при выходе")

    # --- микрофон кнопкой мыши ------------------------------------------

    async def test_mouse_button_drives_microphone(self):
        """Кнопка мыши из настроек действительно включает запись и ход."""
        self.assertTrue(FakeMousePtt.instances, "хук мыши не создан")
        mouse = FakeMousePtt.instances[0]
        self.assertTrue(mouse.started, "хук не активирован")
        self.assertEqual(mouse.buttons[0], 4, "кнопка из настроек не применена")

        mouse.on_press()
        await self.wait_for(lambda: "listening" in self.bridge.states(), "мышь не начала запись")
        await asyncio.sleep(0.3)
        mouse.on_release()
        await self.wait_for(
            lambda: "Ответ Кары" in " ".join(FakeTts.instances[0].said),
            "ход по кнопке мыши не дошёл до озвучки",
        )
        # Озвучка начинается до отправки talking и заканчивается idle: ждём покой.
        await self.wait_for(
            lambda: self.bridge.states()[-1:] == ["idle"], "ход не завершился покоем"
        )
        self.assertEqual(self.bridge.states()[0], "listening")

    async def test_settings_change_applies_mouse_button_immediately(self):
        """Смена кнопки в настройках применяется на ходу."""
        mouse = FakeMousePtt.instances[0]
        await self.created[0].handle_gui({"type": "save_settings", "settings": {"ptt_mouse": 5}})
        self.assertEqual(mouse.button, 5, "новая кнопка не применена")
        await self.created[0].handle_gui({"type": "save_settings", "settings": {"ptt_mouse": 0}})
        self.assertEqual(mouse.button, 0, "выключение не применено")

    async def test_settings_change_switches_model_immediately(self):
        """Смена модели в настройках применяется на ходу, без перезапуска.

        Просьба владельца 01.12.2026: выбор модели (DeepSeek / GLM / Kimi) в
        «Настройках…» — следующая реплика должна идти уже новой моделью.
        """
        kara = self.created[0]
        await kara.handle_gui(
            {"type": "save_settings", "settings": {"model": "z-ai/glm-5.3-flash"}}
        )
        self.assertEqual(kara.settings["model"], "z-ai/glm-5.3-flash")
        self.assertEqual(kara.llm.model, "z-ai/glm-5.3-flash", "модель не переключилась")
        await kara.handle_gui(
            {"type": "save_settings", "settings": {"model": "moonshotai/kimi-k3"}}
        )
        self.assertEqual(kara.llm.model, "moonshotai/kimi-k3", "вторая смена не сработала")

    async def test_show_in_chat_sends_payload_to_window(self):
        """Инструмент показа отправляет chat_show с id и получает подтверждение."""
        kara = self.created[0]
        self.bridge.kara = kara
        # Проверяем именно доставку блока и подтверждение показа, поэтому
        # разрешаем показывать и неподтверждённые адреса: по умолчанию (False,
        # см. task-118) выдуманные адреса в окно не попадают вовсе.
        kara.settings["sources_show_unverified"] = True
        kara.note_known_urls("смотри https://example.com/a")
        # show_in_chat зовётся из потока модели: ждём подтверждение там же, а не
        # в цикле событий (иначе ожидание блокировало бы сам цикл).
        result = await asyncio.to_thread(
            kara.show_in_chat,
            {"title": "Ссылки", "text": "текст", "links": [{"url": "https://example.com/a"}]},
        )
        await self.wait_for(
            lambda: any(m.get("type") == "chat_show" for m in self.bridge.sent),
            "блок показа не ушёл в окно",
        )
        payload = [m for m in self.bridge.sent if m.get("type") == "chat_show"][-1]
        self.assertEqual(payload["title"], "Ссылки")
        self.assertEqual(payload["links"][0]["url"], "https://example.com/a")
        self.assertTrue(payload.get("id"), "chat_show без id — окно промолчит")
        self.assertIn("Показала в окне", result)
        self.bridge.kara = None


if __name__ == "__main__":
    unittest.main()
