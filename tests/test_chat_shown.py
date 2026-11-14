"""Честное подтверждение показа (task-74).

Владелец 13.11.2026 несколько раз слышал «показала в окне», а окно не появлялось.
Окно (task-73) готово отвечать `{"type":"chat_shown","id":…,"ok":…,"rect":[…]}`,
но только если в запросе был `id`. Здесь проверяется, что ядро:

* шлёт `id` в каждом `chat_show` (через один помощник);
* ждёт подтверждения с тем же `id` и не дольше таймаута;
* говорит модели правду: `ok:true` → «показала», `ok:false`/таймаут → «не удалось»;
* не тормозит речь (показ «выстрелил и забыл» там, где ждать нельзя).
"""

import asyncio
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до импорта core)

from core import main as main_mod  # noqa: E402


class FakeBridge:
    """Мост-двойник: запоминает отправленное и умеет отвечать как окно."""

    def __init__(self):
        self.sent = []
        self.answer = "ok"  # "ok" | "hidden" | "silent"
        self.kara = None

    def has_clients(self) -> bool:
        return True

    async def send(self, payload: dict) -> None:
        self.sent.append(payload)
        if payload.get("type") != "chat_show" or self.answer == "silent":
            return
        token = payload.get("id")
        if not token:
            return  # окно молчит без id — ровно как настоящий preview.gd
        ok = self.answer == "ok"
        if self.kara is not None:
            self.kara.note_chat_shown({"type": "chat_shown", "id": token, "ok": ok,
                                       "rect": [0, 0, 100, 100] if ok else []})

    def shows(self) -> list:
        return [item for item in self.sent if item.get("type") == "chat_show"]


def make_kara(bridge: FakeBridge) -> "main_mod.Kara":
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.settings = {"workdir": ""}
    kara.bridge = bridge
    bridge.kara = kara
    kara._loop = None
    kara._shown_waiters = {}
    kara._confirm_waiters = {}
    kara._known_urls = set()
    kara._shown_urls = set()
    kara._details_shown = False
    return kara


class AsyncCase(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _kara_testbase.KaraTestCase.setUp(self)
        self.bridge = FakeBridge()
        self.kara = make_kara(self.bridge)
        self.kara._loop = asyncio.get_running_loop()

    def show(self, **args):
        return self.kara.show_in_chat(args)


class ChatShownTests(AsyncCase):
    async def test_chat_show_carries_id_and_reports_shown(self):
        self.bridge.answer = "ok"
        # show_in_chat зовётся из потока модели — проверяем так же, иначе ожидание
        # подтверждения блокировало бы сам цикл событий.
        result = await asyncio.to_thread(self.show, title="Ссылки", text="вот что нашла")
        shows = self.bridge.shows()
        self.assertEqual(len(shows), 1)
        self.assertTrue(shows[0].get("id"), "chat_show ушёл без id — окно промолчит")
        self.assertIn("Показала в окне", result)

    async def test_hidden_window_is_honest(self):
        """Окно ответило ok:false — «показала» говорить нельзя."""
        self.bridge.answer = "hidden"
        result = await asyncio.to_thread(self.show, text="подробности")
        self.assertNotIn("Показала в окне", result)
        self.assertIn("не удалось", result)
        self.assertIn("скрыто", result)

    async def test_no_answer_is_honest_and_fast(self):
        """Окно молчит: ход не виснет, а ответ честный."""
        self.bridge.answer = "silent"
        with mock.patch.object(main_mod, "CHAT_SHOWN_TIMEOUT", 0.2):
            started = time.monotonic()
            result = await asyncio.to_thread(self.show, text="подробности")
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0, "ожидание подтверждения затянулось: %.2f с" % elapsed)
        self.assertNotIn("Показала в окне", result)
        self.assertIn("не удалось", result)
        self.assertIn("не ответило", result)

    async def test_waiter_is_removed_after_timeout(self):
        self.bridge.answer = "silent"
        with mock.patch.object(main_mod, "CHAT_SHOWN_TIMEOUT", 0.1):
            await asyncio.to_thread(self.show, text="подробности")
        self.assertEqual(self.kara._shown_waiters, {}, "ожидание осталось висеть")

    async def test_unknown_chat_shown_is_ignored(self):
        """Ответ на неизвестный id не должен ломать ядро."""
        self.kara.note_chat_shown({"type": "chat_shown", "id": "чужой", "ok": True})
        self.assertEqual(self.kara._shown_waiters, {})

    async def test_handle_gui_routes_chat_shown(self):
        """Входящий chat_shown доходит до ожидающего показа."""
        payload = self.kara._chat_show_payload("Заголовок", "текст", [])
        waiter = {"event": __import__("threading").Event(), "ok": False, "rect": None}
        self.kara._shown_waiters[payload["id"]] = waiter
        await self.kara.handle_gui(
            {"type": "chat_shown", "id": payload["id"], "ok": True, "rect": [1, 2, 3, 4]}
        )
        self.assertTrue(waiter["ok"])
        self.assertTrue(waiter["event"].is_set())

    async def test_fire_and_forget_does_not_wait(self):
        """Там, где ждать нельзя (ссылки в конце хода), показ не тормозит."""
        self.bridge.answer = "silent"
        payload = self.kara._chat_show_payload("Ссылки", "", [])
        started = time.monotonic()
        self.kara._send_chat_show(payload, wait=False)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.2, "показ без ожидания всё равно ждал: %.2f с" % elapsed)
        self.assertEqual(self.kara._shown_waiters, {})
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.bridge.shows()), 1)

    async def test_auto_links_show_carries_id_without_waiting(self):
        self.kara._known_urls = {"https://example.org/x"}
        self.bridge.answer = "silent"
        started = time.monotonic()
        self.kara._auto_show_answer_links("смотри https://example.org/x")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.2, "страховка ссылок задержала ход: %.2f с" % elapsed)
        await asyncio.sleep(0.1)
        shows = self.bridge.shows()
        self.assertTrue(shows and shows[0].get("id"), "ссылки ушли без id")

    async def test_journal_show_carries_id(self):
        self.kara.show_journal()
        await asyncio.sleep(0.1)
        shows = self.bridge.shows()
        self.assertTrue(shows, "журнал не ушёл в окно")
        self.assertTrue(shows[0].get("id"))


class SingleBuilderTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Все chat_show собираются одним помощником — иначе id где-то забудут."""

    def test_only_one_place_builds_chat_show(self):
        source = (Path(main_mod.__file__)).read_text(encoding="utf-8")
        raw = re.findall(r'"type":\s*"chat_show"', source)
        self.assertEqual(
            len(raw), 1, "сырых chat_show должно быть ровно одно — в _chat_show_payload"
        )

    def test_chat_shown_is_handled(self):
        source = (Path(main_mod.__file__)).read_text(encoding="utf-8")
        self.assertIn('kind == "chat_shown"', source)
        self.assertIn("def note_chat_shown", source)

    def test_timeout_is_reasonable(self):
        self.assertGreaterEqual(main_mod.CHAT_SHOWN_TIMEOUT, 1.0)
        self.assertLessEqual(main_mod.CHAT_SHOWN_TIMEOUT, 3.0)


if __name__ == "__main__":
    unittest.main()
