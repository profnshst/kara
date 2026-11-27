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
        #: Есть ли сейчас подключённое окно (для честного «окна нет»).
        self.clients = True
        #: Сколько раз показ ждал появления окна (проверки и диагностика).
        self.client_waits = 0
        #: Заставить send упасть — проверка честного «отправка не прошла».
        self.fail_send = False
        #: Фокус окна в ответе: None = поле не слать (старое окно), False = без фокуса.
        self.focused = None

    def has_clients(self) -> bool:
        return self.clients

    async def wait_client(self, timeout: float = 45.0) -> bool:
        """Ждёт окно; тест-сценарий «окно появилось с задержкой» включает его."""
        self.client_waits += 1
        if self.late_window:
            self.clients = True
            self.late_window = False
            return True
        return self.clients

    #: Сценарий «окно подключилось только во время ожидания».
    late_window = False

    async def send(self, payload: dict) -> None:
        if self.fail_send:
            raise RuntimeError("мост закрылся")
        self.sent.append(payload)
        if payload.get("type") != "chat_show" or self.answer == "silent":
            return
        token = payload.get("id")
        if not token:
            return  # окно молчит без id — ровно как настоящий preview.gd
        ok = self.answer == "ok"
        if self.kara is not None:
            ack = {"type": "chat_shown", "id": token, "ok": ok,
                   "rect": [0, 0, 100, 100] if ok else []}
            if self.focused is not None:
                ack["focused"] = self.focused
                ack["minimized"] = not self.focused
            self.kara.note_chat_shown(ack)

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

    async def test_shown_without_focus_is_sent_not_shown(self):
        """ok:true без фокуса — «отправила», а не «показала»: человек блок ещё не видел."""
        self.bridge.focused = False
        result = await asyncio.to_thread(self.show, title="Отчёт", text="текст")
        self.assertNotIn("Показала в окне", result)
        self.assertIn("Отправила в окно", result)
        self.assertIn("не на переднем плане", result)

    async def test_shown_with_focus_stays_shown(self):
        """ok:true с фокусом — прежний честный «показала» (поле пришло, фокус есть)."""
        self.bridge.focused = True
        result = await asyncio.to_thread(self.show, title="Отчёт", text="текст")
        self.assertIn("Показала в окне", result)

    async def test_no_answer_is_honest_and_fast(self):
        """Окно молчит: ход не виснет, а ответ честный."""
        self.bridge.answer = "silent"
        # Граница относительная: ждать дольше своего же таймаута код не имеет права,
        # а запас в 5 раз оставляет место медленной машине (раньше было жёсткое 1.0 с).
        timeout = 0.2
        with mock.patch.object(main_mod, "CHAT_SHOWN_TIMEOUT", timeout):
            started = time.monotonic()
            result = await asyncio.to_thread(self.show, text="подробности")
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, timeout * 5,
                        "ожидание подтверждения затянулось: %.2f с" % elapsed)
        self.assertNotIn("Показала в окне", result)
        self.assertIn("не удалось", result)
        self.assertIn("не ответило", result)

    async def test_waiter_is_removed_after_timeout(self):
        self.bridge.answer = "silent"
        with mock.patch.object(main_mod, "CHAT_SHOWN_TIMEOUT", 0.1):
            await asyncio.to_thread(self.show, text="подробности")
        self.assertEqual(self.kara._shown_waiters, {}, "ожидание осталось висеть")

    async def test_no_window_is_honest_and_fast(self):
        """Окна нет вовсе: показ ждёт его недолго и не обещает «показала»."""
        self.bridge.clients = False
        # Относительно своего же ожидания окна: регрессия «ждём полный таймаут»
        # (3.0 с) по-прежнему ловится, а медленная машина больше не роняет тест.
        wait = 0.2
        with mock.patch.object(main_mod, "SHOW_CLIENT_WAIT", wait):
            started = time.monotonic()
            result = await asyncio.to_thread(self.show, text="подробности")
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, wait * 7, "ожидание окна затянулось: %.2f с" % elapsed)
        self.assertNotIn("Показала в окне", result)
        self.assertIn("не удалось", result)
        self.assertIn("не подключено", result)
        self.assertEqual(self.kara._shown_waiters, {})

    async def test_window_appearing_late_still_shows(self):
        """Окно подключилось во время ожидания — показ доставлен и подтверждён."""
        self.bridge.clients = False
        self.bridge.late_window = True
        result = await asyncio.to_thread(self.show, title="Ссылки", text="вот что нашла")
        self.assertEqual(self.bridge.client_waits, 1, "показ не ждал появления окна")
        self.assertEqual(len(self.bridge.shows()), 1)
        self.assertIn("Показала в окне", result)

    async def test_send_failure_is_honest(self):
        """Отправка упала (мост закрылся) — честный провал вместо «показала»."""
        self.bridge.fail_send = True
        result = await asyncio.to_thread(self.show, text="подробности")
        self.assertNotIn("Показала в окне", result)
        self.assertIn("не удалось", result)
        self.assertIn("отправка не прошла", result)
        self.assertEqual(self.kara._shown_waiters, {})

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
        # Показ без ожидания обязан быть много быстрее полного таймаута окна:
        # половина CHAT_SHOWN_TIMEOUT ловит «ждали подтверждения», не мигая на медленной машине.
        self.assertLess(elapsed, main_mod.CHAT_SHOWN_TIMEOUT / 2,
                        "показ без ожидания всё равно ждал: %.2f с" % elapsed)
        self.assertEqual(self.kara._shown_waiters, {})
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.bridge.shows()), 1)

    async def test_auto_links_show_carries_id_without_waiting(self):
        self.kara._known_urls = {"https://example.org/x"}
        self.bridge.answer = "silent"
        started = time.monotonic()
        self.kara._auto_show_answer_links("смотри https://example.org/x")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, main_mod.CHAT_SHOWN_TIMEOUT / 2,
                        "страховка ссылок задержала ход: %.2f с" % elapsed)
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
        self.assertGreaterEqual(main_mod.SHOW_CLIENT_WAIT, 1.0)
        self.assertLessEqual(main_mod.SHOW_CLIENT_WAIT, 5.0)


class PreviewHonestyTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Окно: ok подтверждения — это «видно И блок добавлен», плюс виден конец."""

    PREVIEW = (
        Path(main_mod.__file__).resolve().parent.parent / "preview" / "preview.gd"
    )

    def _src(self) -> str:
        return self.PREVIEW.read_text(encoding="utf-8")

    def test_shown_ack_counts_appended(self):
        src = self._src()
        self.assertRegex(src, r"func _report_chat_shown\(id: String, appended: int = 0\)")
        self.assertIn('"appended": appended', src)
        self.assertIn(
            "appended = chat_log.get_paragraph_count() - paras_before", src
        )

    def test_explicit_show_forces_scroll(self):
        src = self._src()
        self.assertIn("_chat_scroll_end(true)", src)
        self.assertRegex(src, r"func _chat_scroll_end\(force: bool = false\)")

    def test_shown_ack_reports_focus(self):
        """Окно различает «отправила» и «видно»: в ack есть focused/minimized."""
        src = self._src()
        self.assertIn('"focused": focused', src)
        self.assertIn('"minimized": minimized', src)
        self.assertIn("window_is_focused(wid)", src)
        self.assertIn("and not minimized", src)


if __name__ == "__main__":
    unittest.main()
