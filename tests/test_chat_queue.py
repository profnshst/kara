"""Тесты очереди реплик из окна (task-60).

Живой дефект 1.8.1: пока ход не закончен, новое сообщение чата молча
отбрасывалось (`if name != "chat" or busy: continue`), а окно к этому моменту уже
разблокировало ввод — владелец успевал спросить дальше и не получал ответа.

Здесь две группы проверок: чистая логика `ChatQueue` и поведение самого цикла
событий ядра (сеть, железо, LLM и TTS подменены, как в
tests/test_main_state_machine.py).
"""

import asyncio
import json
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до импорта core)

from core import main as main_mod  # noqa: E402

NOTICE = "Услышала — отвечу, как договорю."


class ChatQueueUnitTests(unittest.TestCase):
    """Чистая логика очереди: порядок, заметка один раз, очистка."""

    def test_empty_queue_is_false(self):
        queue = main_mod.ChatQueue()
        self.assertFalse(queue)
        self.assertEqual(len(queue), 0)
        self.assertIsNone(queue.take())

    def test_order_is_kept(self):
        queue = main_mod.ChatQueue()
        for text in ("раз", "два", "три"):
            queue.push({"text": text})
        taken = [queue.take()["text"] for _ in range(3)]
        self.assertEqual(taken, ["раз", "два", "три"])
        self.assertIsNone(queue.take())

    def test_notice_only_once_per_series(self):
        queue = main_mod.ChatQueue()
        self.assertTrue(queue.push({"text": "раз"}), "первую реплику сопровождаем заметкой")
        self.assertFalse(queue.push({"text": "два"}), "вторую — молча")
        self.assertFalse(queue.push({"text": "три"}))
        queue.take()
        queue.take()
        queue.take()
        self.assertTrue(queue.push({"text": "четыре"}), "новая серия — снова заметка")

    def test_clear_forgets_everything(self):
        queue = main_mod.ChatQueue()
        queue.push({"text": "раз"})
        queue.clear()
        self.assertFalse(queue)
        self.assertTrue(queue.push({"text": "два"}), "после очистки серия начинается заново")

    def test_notice_text(self):
        self.assertEqual(main_mod.ChatQueue.NOTICE, NOTICE)


class FakeBridge:
    def __init__(self):
        self.sent = []
        self.on_message = None

    async def start(self):
        return None

    async def send(self, payload):
        self.sent.append(payload)

    async def send_except_current(self, payload):
        self.sent.append(payload)

    async def send_to(self, client, payload):
        self.sent.append(payload)

    async def reply(self, payload):
        self.sent.append(payload)

    async def wait_client(self, timeout=45.0):
        return True

    def has_clients(self):
        return True

    def texts(self, kind):
        return [m.get("text") for m in self.sent if m.get("type") == kind]

    def notes(self):
        return self.texts("chat_note")


class FakeMic:
    def __init__(self, *args, **kwargs):
        self.started = False

    @property
    def is_active(self):
        return self.started

    def start(self):
        self.started = True

    def stop(self):
        self.started = False
        return "/tmp/fake.wav", 1.5


class FakeStt:
    def __init__(self, *args, **kwargs):
        self.device = "fake"

    def transcribe(self, path):
        return "голосовая реплика"


class FakeTts:
    instances = []

    def __init__(self, *args, **kwargs):
        self.said = []
        FakeTts.instances.append(self)

    async def synth_cued(self, text):
        self.said.append(text)
        return "/tmp/fake.mp3", []


class SlowLlm:
    """Модель с задержкой: даёт тесту время отправить вторую реплику в ход."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.asked = []
        self.delay = 0.4
        self.concurrent = 0
        self.max_concurrent = 0
        self.lock = threading.Lock()
        self.notify = None
        self.reminder_tool = None
        SlowLlm.instances.append(self)

    def ask(self, *args, **kwargs):
        question = args[0] if args else ""
        with self.lock:
            self.asked.append(question)
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            time.sleep(self.delay)
        finally:
            with self.lock:
                self.concurrent -= 1
        return "Ответ на «%s»" % question

    def set_key(self, key):
        pass

    def save_history(self):
        pass

    def clear_history(self):
        pass


class FakeMousePtt:
    instances = []

    def __init__(self, on_press, on_release):
        self.on_press = on_press
        self.on_release = on_release
        self._button = 0
        FakeMousePtt.instances.append(self)

    @staticmethod
    def available():
        return True

    @property
    def button(self):
        return self._button

    def start(self):
        pass

    def set_button(self, button):
        self._button = int(button or 0)

    def stop(self):
        pass


class ChatQueueLoopTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Поведение цикла событий: реплика во время хода не теряется."""

    async def asyncSetUp(self):
        _kara_testbase.KaraTestCase.setUp(self)
        FakeTts.instances = []
        SlowLlm.instances = []
        FakeMousePtt.instances = []
        (self.data / ".welcomed").write_text("ok", encoding="utf-8")
        (self.data / "settings.json").write_text(
            json.dumps({"ptt_key": "f9", "see_hotkey": "f10", "clip_hotkey": "f8",
                        "chat_key": "c", "tts_volume": 0.8, "ptt_mouse": 0}),
            encoding="utf-8",
        )
        self.bridge = FakeBridge()
        self.created = []
        self.on_any = None
        self.stops = []
        outer = self

        class RecordingKara(main_mod.Kara):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                outer.created.append(self)

        def fake_hook(callback):
            outer.on_any = callback

        patches = [
            mock.patch.object(main_mod, "Kara", RecordingKara),
            mock.patch.object(main_mod, "Bridge", lambda host, port: self.bridge),
            mock.patch.object(main_mod, "Mic", FakeMic),
            mock.patch.object(main_mod, "Stt", FakeStt),
            mock.patch.object(main_mod, "Tts", FakeTts),
            mock.patch.object(main_mod, "Llm", SlowLlm),
            mock.patch.object(main_mod, "MousePtt", FakeMousePtt),
            mock.patch.object(main_mod, "start_tray", lambda kara, loop: None),
            mock.patch.object(main_mod, "read_key", lambda: "sk-test"),
            mock.patch.object(main_mod, "prompt_and_apply", lambda kara, loop: None),
            mock.patch.object(main_mod, "find_urls", lambda text: []),
            mock.patch.object(main_mod, "remove_wav", lambda path: None),
            mock.patch.object(main_mod, "remove_mp3", lambda path: None),
            mock.patch.object(main_mod.audio, "play", lambda *a, **k: None),
            mock.patch.object(main_mod.audio, "stop", lambda: self.stops.append(time.monotonic())),
            mock.patch.object(main_mod.keyboard, "add_hotkey", lambda keys, cb: None),
            mock.patch.object(main_mod.keyboard, "hook", fake_hook),
            mock.patch.object(main_mod.keyboard, "is_pressed", lambda key: False),
            mock.patch.object(main_mod.keyboard, "unhook_all", lambda: None),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.task = asyncio.ensure_future(main_mod.hotkey_mode())
        await self.wait_for(lambda: self.on_any is not None, "ядро не запустилось")
        await asyncio.sleep(0.3)
        self.kara = self.created[0]
        self.llm = SlowLlm.instances[0]
        self.bridge.sent.clear()
        # Считаем именно наши остановки озвучки (у speak() свои, штатные) и наши
        # заметки про очередь. Оригиналы запоминаем ДО подмены: иначе подмена
        # вызывает саму себя.
        self.stop_calls = []
        self.notice_calls = []
        original_stop = self.kara.stop_speaking
        original_notice = self.kara.note_queued_chat

        async def count_stop():
            self.stop_calls.append(time.monotonic())
            await original_stop()

        async def count_notice():
            self.notice_calls.append(time.monotonic())
            await original_notice()

        self.kara.stop_speaking = count_stop
        self.kara.note_queued_chat = count_notice

    async def asyncTearDown(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(self.task, return_exceptions=True), timeout=5.0
                )
            except asyncio.TimeoutError:
                pass
        _kara_testbase.KaraTestCase.tearDown(self)

    async def wait_for(self, predicate, message="условие не выполнено", timeout=6.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.02)
        kinds = [m.get("type") for m in self.bridge.sent]
        error = None
        if self.task is not None and self.task.done() and not self.task.cancelled():
            error = self.task.exception()
        raise AssertionError(
            "%s | спрошено: %s | события в очереди: %s | отправлено в окно: %s | ход: %s | ошибка ядра: %r"
            % (message, self.llm.asked, self.kara._events.qsize(), kinds, self.kara._turn, error)
        )

    def chat(self, text, voice=True):
        """Реплика из окна — тем же путём, каким её присылает мост.

        `handle_gui` — корутина (её ждёт мост), поэтому ставим её в цикл, а не
        вызываем синхронно: иначе сообщение до ядра просто не дойдёт.
        """
        payload = {"type": "chat_user", "text": text, "voice": voice}
        asyncio.ensure_future(self.kara.handle_gui(payload))

    async def turn_finished(self):
        await self.wait_for(
            lambda: self.kara._turn is not None and self.kara._turn.done(),
            "ход не завершился",
        )
        await asyncio.sleep(0.1)

    # --- сценарии --------------------------------------------------------

    async def test_message_during_turn_is_answered_after(self):
        self.llm.delay = 0.5
        self.chat("первый вопрос")
        await self.wait_for(lambda: self.llm.asked == ["первый вопрос"], "первый ход не начался")
        # Владелец уже прочитал ответ и спрашивает снова, пока Кара говорит.
        self.chat("второй вопрос")
        await self.wait_for(
            lambda: "второй вопрос" in self.llm.asked, "реплика из окна потеряна"
        )
        self.assertEqual(self.llm.asked, ["первый вопрос", "второй вопрос"], "порядок сбит")

    async def test_three_messages_keep_order(self):
        self.llm.delay = 0.35
        self.chat("раз")
        await self.wait_for(lambda: self.llm.asked == ["раз"], "первый ход не начался")
        self.chat("два")
        self.chat("три")
        await self.wait_for(lambda: len(self.llm.asked) == 3, "очередь не разобрана: %s" % self.llm.asked)
        self.assertEqual(self.llm.asked, ["раз", "два", "три"])

    async def test_speech_is_stopped_and_notice_sent_once(self):
        self.llm.delay = 0.5
        self.chat("первый")
        await self.wait_for(lambda: self.llm.asked == ["первый"], "ход не начался")
        self.chat("второй")
        self.chat("третий")
        await self.wait_for(lambda: len(self.llm.asked) == 3, "очередь не разобрана")
        self.assertGreaterEqual(len(self.stop_calls), 1, "озвучка не остановлена")
        self.assertTrue(self.stops, "audio.stop не вызван")
        self.assertEqual(
            self.bridge.notes().count(NOTICE), 1, "заметка про очередь должна быть одна на серию"
        )

    async def test_notice_repeats_for_new_series(self):
        self.llm.delay = 0.4
        self.chat("раз")
        await self.wait_for(lambda: self.llm.asked == ["раз"], "ход не начался")
        self.chat("два")
        await self.wait_for(lambda: len(self.llm.asked) == 2, "очередь не разобрана")
        await self.turn_finished()
        self.chat("три")
        await self.wait_for(
            lambda: self.llm.asked[-1:] == ["три"], "третий ход не начался"
        )
        self.chat("четыре")
        await self.wait_for(lambda: len(self.llm.asked) == 4, "вторая серия не разобрана")
        self.assertEqual(self.bridge.notes().count(NOTICE), 2)

    async def test_no_two_turns_at_once_and_busy_does_not_stick(self):
        self.llm.delay = 0.4
        self.chat("раз")
        await self.wait_for(lambda: self.llm.asked == ["раз"], "ход не начался")
        self.chat("два")
        self.chat("три")
        await self.wait_for(lambda: len(self.llm.asked) == 3, "очередь не разобрана")
        self.assertEqual(self.llm.max_concurrent, 1, "два хода шли одновременно")
        await self.turn_finished()
        self.assertFalse(self.kara._closing)
        # busy отпущен: следующая реплика обрабатывается сразу.
        self.chat("четыре")
        await self.wait_for(lambda: "четыре" in self.llm.asked, "busy залип")

    async def test_answer_reaches_window_and_speech(self):
        self.llm.delay = 0.3
        self.chat("первый")
        await self.wait_for(lambda: self.llm.asked == ["первый"], "ход не начался")
        self.chat("второй")
        await self.wait_for(lambda: len(self.llm.asked) == 2, "очередь не разобрана")
        await self.wait_for(
            lambda: any("Ответ на «второй»" in text for text in self.bridge.texts("chat_assistant")),
            "ответ на отложенную реплику не ушёл в окно",
        )
        self.assertTrue(
            any("Ответ на «второй»" in text for text in FakeTts.instances[0].said),
            "ответ на отложенную реплику не озвучен",
        )

    async def test_negative_control_without_queue_loses_message(self):
        """Со снятой очередью реплика теряется — значит тест выше её ловит."""
        self.llm.delay = 0.5
        with mock.patch.object(main_mod.ChatQueue, "push", lambda self, payload: False):
            self.chat("первый")
            await self.wait_for(lambda: self.llm.asked == ["первый"], "ход не начался")
            self.chat("второй")
            await self.turn_finished()
            time.sleep(0.1)
        self.assertEqual(self.llm.asked, ["первый"], "без очереди реплика должна потеряться")

    async def test_message_after_turn_is_not_queued(self):
        """Обычный путь не изменился: свободное ядро отвечает сразу."""
        self.llm.delay = 0.0
        self.chat("сразу")
        await self.wait_for(lambda: self.llm.asked == ["сразу"], "ход не начался")
        self.assertEqual(self.notice_calls, [], "заметка про очередь не нужна")
        self.assertEqual(self.stop_calls, [], "глушить нечего")


if __name__ == "__main__":
    unittest.main()
