"""Перехват JSON из ответов сервера (browser action=json).

Просьба владельца 17.11.2026: «перехват сети — брать данные прямо из ответа
сервера». Это единственный путь там, где список рисует скрипт: в разметке
позиций нет вовсе, и прокрутка их не даст.

Здесь проверяется обвязка: буфер событий, фильтр по адресу, честные отказы,
чтение тела (в том числе base64) и потолок ответа. Само включение сети и живой
перехват проверяются пробой на настоящем Edge — в unittest CDP нет.
"""

import base64
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import browser  # noqa: E402


def response_event(url, request_id, mime="application/json", status=200):
    return {
        "method": "Network.responseReceived",
        "params": {
            "requestId": request_id,
            "response": {"url": url, "mimeType": mime, "status": status},
        },
    }


def finished_event(request_id):
    return {"method": "Network.loadingFinished", "params": {"requestId": request_id}}


class FakeBrowser(browser.Browser):
    """Подставной Browser: отдаёт заданные тела вместо CDP."""

    def __init__(self, bodies=None, missing=()):
        self.bodies = dict(bodies or {})
        self.missing = set(missing)
        self.calls = []
        self._net_seen = []
        self._net_done = set()
        self._ws = None  # сокета нет: ждать событий нечего

    def _ensure_session(self):
        return "fake-session"

    def _call(self, method, params=None, session_id=None, timeout=None):
        self.calls.append(method)
        if method == "Network.getResponseBody":
            request_id = (params or {}).get("requestId")
            if request_id in self.missing:
                raise browser.BrowserError("No resource with given identifier found")
            return self.bodies.get(request_id, {})
        return {}


def body_event(text, encoded=False):
    if encoded:
        return {"body": base64.b64encode(text.encode("utf-8")).decode("ascii"),
                "base64Encoded": True}
    return {"body": text, "base64Encoded": False}


class EventBufferTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_json_response_is_remembered(self):
        fake = FakeBrowser()
        fake._note_event(response_event("https://x/api/items", "r1"))
        self.assertEqual(len(fake._net_seen), 1)
        self.assertEqual(fake._net_seen[0]["url"], "https://x/api/items")
        self.assertEqual(fake._net_seen[0]["status"], 200)

    def test_non_json_response_is_ignored(self):
        fake = FakeBrowser()
        for mime in ("text/html", "image/png", "application/javascript", ""):
            fake._note_event(response_event("https://x/page", "r", mime=mime))
        self.assertEqual(fake._net_seen, [], "в буфер должен идти только JSON")

    def test_other_events_are_ignored(self):
        fake = FakeBrowser()
        fake._note_event({"method": "Network.requestWillBeSent", "params": {}})
        fake._note_event({"method": "Page.loadEventFired", "params": {}})
        self.assertEqual(fake._net_seen, [])

    def test_loading_finished_is_tracked(self):
        fake = FakeBrowser()
        fake._note_event(finished_event("r1"))
        self.assertIn("r1", fake._net_done)

    def test_buffer_is_bounded(self):
        fake = FakeBrowser()
        for i in range(browser.NETWORK_KEEP + 15):
            fake._note_event(response_event("https://x/%d" % i, "r%d" % i))
            fake._note_event(finished_event("r%d" % i))
        self.assertEqual(len(fake._net_seen), browser.NETWORK_KEEP)
        # Хвост буфера сохранён, «хвосты» отметок о завершении не копятся.
        self.assertLessEqual(len(fake._net_done), browser.NETWORK_KEEP)

    def test_json_mime_with_charset_is_caught(self):
        fake = FakeBrowser()
        fake._note_event(response_event("https://x/a", "r1", mime="application/json; charset=utf-8"))
        self.assertEqual(len(fake._net_seen), 1)


class CaptureTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def prepared(self, bodies, events):
        fake = FakeBrowser(bodies)
        for event in events:
            fake._note_event(event)
        return fake

    def test_captured_json_is_returned_as_data(self):
        payload = json.dumps({"items": [{"name": "Аспирин", "price": 108}]})
        fake = self.prepared({"r1": body_event(payload)}, [response_event("https://x/api", "r1")])
        data = json.loads(fake.capture_json())
        self.assertEqual(len(data["captured"]), 1)
        self.assertEqual(data["captured"][0]["json"]["items"][0]["price"], 108)
        self.assertIn("x/api", data["captured"][0]["url"])
        self.assertEqual(data["captured"][0]["status"], 200)
        self.assertGreater(data["captured"][0]["bytes"], 0)

    def test_base64_body_is_decoded(self):
        payload = json.dumps({"цена": 578})
        fake = self.prepared(
            {"r1": body_event(payload, encoded=True)},
            [response_event("https://x/api", "r1")],
        )
        data = json.loads(fake.capture_json())
        self.assertEqual(data["captured"][0]["json"]["цена"], 578)

    def test_pattern_filters_by_url(self):
        payload = json.dumps({"ok": True})
        fake = self.prepared(
            {"r1": body_event(payload), "r2": body_event(payload)},
            [response_event("https://x/api/items", "r1"), response_event("https://x/track", "r2")],
        )
        data = json.loads(fake.capture_json(pattern="items"))
        self.assertEqual(len(data["captured"]), 1)
        self.assertIn("api/items", data["captured"][0]["url"])

    def test_nothing_captured_is_honest(self):
        fake = FakeBrowser()
        answer = fake.capture_json(timeout=1)
        self.assertIn("не поймала", answer)
        self.assertNotEqual(answer.strip(), "")

    def test_pattern_miss_names_the_pattern(self):
        fake = FakeBrowser()
        answer = fake.capture_json(pattern="api/items", timeout=1)
        self.assertIn("api/items", answer)

    def test_evicted_body_does_not_break_the_answer(self):
        payload = json.dumps({"ok": True})
        fake = self.prepared(
            {"r1": body_event(payload)},
            [response_event("https://x/api", "r1")],
        )
        fake.missing = {"r1"}
        answer = fake.capture_json(timeout=1)
        self.assertIn("не поймала", answer, "пропавшее тело — честный отказ, а не падение")

    def test_broken_json_is_returned_raw(self):
        fake = self.prepared(
            {"r1": body_event("не json вовсе")},
            [response_event("https://x/api", "r1")],
        )
        data = json.loads(fake.capture_json())
        self.assertTrue(data["captured"][0]["raw"])
        self.assertIn("не json", data["captured"][0]["json"])

    def test_empty_body_is_skipped(self):
        fake = self.prepared(
            {"r1": body_event("   ")},
            [response_event("https://x/api", "r1")],
        )
        self.assertIn("не поймала", fake.capture_json(timeout=1))

    def test_huge_body_stays_valid_json_and_marks_truncation(self):
        big = json.dumps({"rows": ["позиция %d" % i for i in range(4000)]})
        self.assertGreater(len(big), browser.JSON_MAX_CHARS)
        fake = self.prepared({"r1": body_event(big)}, [response_event("https://x/api", "r1")])
        answer = fake.capture_json()
        self.assertLessEqual(len(answer), browser.JSON_MAX_CHARS)
        data = json.loads(answer)  # JSON обязан остаться целым
        self.assertTrue(data["captured"][0]["truncated"])

    def test_big_list_keeps_structure_not_a_string_stub(self):
        """Большой список ужимается как СПИСОК, а не превращается в обрубок строки."""
        rows = [{"name": "Аспирин %d" % i, "price": 100 + i} for i in range(600)]
        payload = json.dumps({"totalCount": 600, "result": rows})
        self.assertGreater(len(payload), browser.JSON_MAX_CHARS)
        fake = self.prepared(
            {"r1": body_event(payload)}, [response_event("https://x/api", "r1")]
        )
        data = json.loads(fake.capture_json())
        got = data["captured"][0]
        self.assertIsInstance(got["json"], dict, "данные должны остаться данными")
        self.assertEqual(got["json"]["totalCount"], 600, "общее число обязано уцелеть")
        self.assertIsInstance(got["json"]["result"], list)
        self.assertTrue(got["json"]["result"], "первые позиции должны остаться")
        self.assertTrue(got["truncated"])
        self.assertLess(len(got["json"]["result"]), 600)

    def test_shrink_cuts_the_longest_list(self):
        value = {"small": [1, 2], "big": list(range(100)), "text": "x"}
        self.assertTrue(browser._shrink_json(value))
        self.assertEqual(value["small"], [1, 2], "короткие списки не трогаем")
        self.assertLess(len(value["big"]), 100)
        self.assertEqual(value["text"], "x")

    def test_limit_is_clamped(self):
        payload = json.dumps({"ok": True})
        events, bodies = [], {}
        for i in range(5):
            events.append(response_event("https://x/%d" % i, "r%d" % i))
            bodies["r%d" % i] = body_event(payload)
        fake = self.prepared(bodies, events)
        data = json.loads(fake.capture_json(limit=99))
        self.assertLessEqual(len(data["captured"]), browser.JSON_MAX_ITEMS)

    def test_garbage_timeout_and_limit_mean_defaults(self):
        payload = json.dumps({"ok": True})
        fake = self.prepared({"r1": body_event(payload)}, [response_event("https://x/a", "r1")])
        for bad in (0, -3, None, "abc", object()):
            with self.subTest(bad=bad):
                data = json.loads(fake.capture_json(timeout=bad, limit=bad))
                self.assertEqual(len(data["captured"]), 1)

    def test_ready_bodies_are_tried_first(self):
        payload = json.dumps({"ok": True})
        fake = self.prepared(
            {"r1": body_event(payload), "r2": body_event(payload)},
            [response_event("https://x/a", "r1"), response_event("https://x/b", "r2")],
        )
        fake._note_event(finished_event("r2"))
        data = json.loads(fake.capture_json(limit=1))
        self.assertIn("x/b", data["captured"][0]["url"], "готовый ответ должен идти первым")


class NetworkEnableTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_network_is_enabled_with_the_session(self):
        class Probe(browser.Browser):
            def __init__(self):
                self.calls = []
                self._enabled = set()

            def _call(self, method, params=None, session_id=None, timeout=None):
                self.calls.append(method)
                return {}

        probe = Probe()
        probe._enable("s1")
        self.assertIn("Network.enable", probe.calls)
        self.assertIn("Page.enable", probe.calls)
        self.assertIn("s1", probe._enabled)

    def test_enable_is_idempotent(self):
        class Probe(browser.Browser):
            def __init__(self):
                self.calls = []
                self._enabled = set()

            def _call(self, method, params=None, session_id=None, timeout=None):
                self.calls.append(method)
                return {}

        probe = Probe()
        probe._enable("s1")
        probe._enable("s1")
        self.assertEqual(probe.calls.count("Network.enable"), 1)

    def test_network_failure_does_not_break_other_enables(self):
        class Probe(browser.Browser):
            def __init__(self):
                self.calls = []
                self._enabled = set()

            def _call(self, method, params=None, session_id=None, timeout=None):
                self.calls.append(method)
                if method == "Network.enable":
                    raise browser.BrowserError("нет такой возможности")
                return {}

        probe = Probe()
        probe._enable("s1")
        self.assertIn("Page.enable", probe.calls)
        self.assertIn("s1", probe._enabled, "вкладка всё равно считается подготовленной")


class SchemaTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def browser_tool(self):
        from core import llm as llm_mod

        for tool in llm_mod.TOOLS:
            if tool.get("function", {}).get("name") == "browser":
                return tool["function"]
        self.fail("в TOOLS нет инструмента browser")

    def test_json_action_is_offered(self):
        actions = self.browser_tool()["parameters"]["properties"]["action"]["enum"]
        self.assertIn("json", actions)

    def test_json_is_described_as_server_data(self):
        description = self.browser_tool()["parameters"]["properties"]["action"]["description"]
        self.assertIn("json", description)
        self.assertIn("ОТВЕТА СЕРВЕРА", description)

    def test_pattern_is_declared(self):
        props = self.browser_tool()["parameters"]["properties"]
        self.assertIn("pattern", props)


class ChoiceTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Из буфера надо выбирать ДАННЫЕ, а не служебную аналитику.

    Живая проверка 17.11.2026: первым в ответ попадал «mc.yandex.ru/watch»
    (настройки вебвизора), и модель не видела товаров аптеки, хотя ответ с ними
    уже был перехвачен.
    """

    def prepared(self, bodies, events):
        fake = FakeBrowser(bodies)
        for event in events:
            fake._note_event(event)
        return fake

    def test_trackers_are_skipped_by_default(self):
        tracker = json.dumps({"settings": {"webvisor": True}})
        goods = json.dumps({"items": [{"name": "Аспирин", "price": 108}]})
        fake = self.prepared(
            {"r1": body_event(tracker), "r2": body_event(goods)},
            [
                response_event("https://mc.yandex.ru/watch/1", "r1"),
                response_event("https://api.shop/ByPhrase", "r2"),
            ],
        )
        data = json.loads(fake.capture_json())
        urls = [item["url"] for item in data["captured"]]
        self.assertNotIn("https://mc.yandex.ru/watch/1", urls, "счётчик — не данные страницы")
        self.assertIn("https://api.shop/ByPhrase", urls)

    def test_pattern_can_ask_for_anything(self):
        tracker = json.dumps({"settings": {"webvisor": True}})
        fake = self.prepared(
            {"r1": body_event(tracker)},
            [response_event("https://mc.yandex.ru/watch/1", "r1")],
        )
        data = json.loads(fake.capture_json(pattern="mc.yandex"))
        self.assertEqual(len(data["captured"]), 1, "что попросили, то и даём")

    def test_list_like_json_goes_first(self):
        flat = json.dumps({"settings": {"a": 1, "b": 2}})
        goods = json.dumps({"result": [{"name": "Аспирин"}, {"name": "Парацетамол"}]})
        fake = self.prepared(
            {"r1": body_event(flat), "r2": body_event(goods)},
            [response_event("https://api.shop/one", "r1"), response_event("https://api.shop/two", "r2")],
        )
        data = json.loads(fake.capture_json())
        self.assertIn("two", data["captured"][0]["url"], "список данных должен идти первым")

    def test_useful_answer_survives_a_crowded_buffer(self):
        """Полезный ответ может лежать в буфере четвёртым — его не теряем."""
        bodies, events = {}, []
        for i in range(5):
            events.append(response_event("https://api.shop/track%d" % i, "r%d" % i))
            bodies["r%d" % i] = body_event(json.dumps({"n": i}))
        events.append(response_event("https://api.shop/ByPhrase", "r9"))
        bodies["r9"] = body_event(json.dumps({"items": [{"name": "Аспирин", "price": 108}]}))
        fake = self.prepared(bodies, events)
        data = json.loads(fake.capture_json(limit=1))
        self.assertIn("ByPhrase", data["captured"][0]["url"])

    def test_score_prefers_arrays_of_objects(self):
        self.assertGreater(
            browser._json_score({"items": [{"a": 1}, {"b": 2}]}),
            browser._json_score({"settings": {"x": 1, "y": 2}}),
        )
        self.assertEqual(browser._json_score("строка"), 0)
        self.assertEqual(browser._json_score(None), 0)


class ListFallbackTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """`action=list` сам достаёт данные из ответа сервера, если в разметке пусто.

    Живая проверка 17.11.2026: модель выдумывала селектор позиции, тратила на
    это витки и не успевала ответить. Пусть инструмент делает правильный шаг сам.
    """

    NO_DOM = (
        "Список не распознала: на странице нет повторяющихся блоков. "
        "Попробуй action=text или дай селектор позиции."
    )

    def kara(self):
        from core import main as main_mod

        return main_mod.Kara.__new__(main_mod.Kara)

    def test_falls_back_to_server_json(self):
        class Stub:
            def list_items(self, selector="", limit=0):
                return ListFallbackTests.NO_DOM

            def capture_json(self, pattern="", timeout=0, limit=0):
                return '{"captured": [{"url": "https://api/x", "json": {"totalCount": 9}}]}'

        answer = self.kara()._browser_action(Stub(), "list", {})
        self.assertIn("ответа сервера", answer)
        self.assertIn("totalCount", answer)

    def test_dom_result_is_kept_when_found(self):
        class Stub:
            def list_items(self, selector="", limit=0):
                return '{"total": 2, "items": [{"name": "Аспирин"}]}'

            def capture_json(self, *args, **kwargs):
                raise AssertionError("сеть не нужна: разметка дала данные")

        answer = self.kara()._browser_action(Stub(), "list", {})
        self.assertIn("Аспирин", answer)

    def test_honest_when_nothing_anywhere(self):
        class Stub:
            def list_items(self, selector="", limit=0):
                return ListFallbackTests.NO_DOM

            def capture_json(self, pattern="", timeout=0, limit=0):
                return "JSON-ответов не поймала: страница брала данные не запросом."

        answer = self.kara()._browser_action(Stub(), "list", {})
        self.assertIn("не распознала", answer, "нечего показать — так и говорим")

    def test_explicit_selector_does_not_trigger_network(self):
        """Если модель дала селектор и он сработал — сеть не трогаем."""

        class Stub:
            def list_items(self, selector="", limit=0):
                return '{"total": 1, "items": [{"name": "Аспирин"}]}'

            def capture_json(self, *args, **kwargs):
                raise AssertionError("сеть не нужна")

        answer = self.kara()._browser_action(Stub(), "list", {"selector": ".card"})
        self.assertIn("Аспирин", answer)


if __name__ == "__main__":
    unittest.main()
