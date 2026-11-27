"""Список со страницы данными (action=list) и ожидание (action=wait).

Живая просьба владельца 17.11.2026: «тогда список я буду получать данными, а не
обрывками с экрана — и по аптекам, и по любым другим сайтам». Выжимка
(action=text) для списка не годится: она режет страницу до заголовка и первого
блока, поэтому цена и наличие теряются.

Здесь проверяется обвязка вокруг JS: лимиты, честная неполнота, безопасная
подстановка селектора и опрос ожидания. Сама выборка позиций из DOM — живая:
её проверяет `scripts`-проба на настоящем Edge (в unittest CDP нет).
"""

import json
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import browser  # noqa: E402


class FakeBrowser(browser.Browser):
    """Подставной Browser: отдаёт заранее заданный ответ вместо CDP."""

    def __init__(self, answer="{}"):
        self.answer = answer
        self.expressions = []
        self.sessions = 0

    def _ensure_session(self):
        self.sessions += 1
        return "fake-session"

    def _eval_string(self, expression, session_id=None):
        self.expressions.append(expression)
        if callable(self.answer):
            return self.answer(expression)
        return self.answer


def payload(items, **extra):
    data = {
        "total": len(items),
        "shown": len(items),
        "truncated": False,
        "selector": "auto",
        "items": items,
    }
    data.update(extra)
    return json.dumps(data, ensure_ascii=False)


class ListLimitsTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_ceiling_is_above_the_text_digest(self):
        """Список — данные, а не выжимка: ему нужен свой, больший потолок."""
        self.assertGreater(browser.LIST_MAX_CHARS, browser.MAX_TOOL_TEXT_CHARS)
        self.assertGreater(browser.LIST_DEFAULT_ITEMS, 0)
        self.assertGreaterEqual(browser.LIST_MAX_ITEMS, browser.LIST_DEFAULT_ITEMS)

    def test_default_limit_is_used_for_garbage(self):
        for bad in (0, -5, None, "abc", object()):
            with self.subTest(bad=bad):
                fake = FakeBrowser(payload([{"name": "Аспирин", "price": "120", "href": ""}]))
                browser.Browser.list_items(fake, "", bad)
                self.assertIn(
                    "const LIMIT = %d;" % browser.LIST_DEFAULT_ITEMS, fake.expressions[0]
                )

    def test_limit_is_clamped_to_maximum(self):
        fake = FakeBrowser(payload([{"name": "Аспирин", "price": "120", "href": ""}]))
        browser.Browser.list_items(fake, "", 10_000)
        self.assertIn("const LIMIT = %d;" % browser.LIST_MAX_ITEMS, fake.expressions[0])

    def test_requested_limit_reaches_the_page(self):
        fake = FakeBrowser(payload([{"name": "Аспирин", "price": "120", "href": ""}]))
        browser.Browser.list_items(fake, "", 7)
        self.assertIn("const LIMIT = 7;", fake.expressions[0])


class ListAnswerTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_items_are_returned_as_data(self):
        rows = [
            {"name": "Аспирин 500 мг", "price": "120", "href": "https://apt/1"},
            {"name": "Парацетамол", "price": "80", "href": "https://apt/2"},
        ]
        fake = FakeBrowser(payload(rows))
        answer = browser.Browser.list_items(fake, "")
        data = json.loads(answer)
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["shown"], 2)
        self.assertEqual(data["items"][0]["name"], "Аспирин 500 мг")
        self.assertEqual(data["items"][0]["price"], "120")
        self.assertIn("apt/1", data["items"][0]["href"])

    def test_cyrillic_is_not_escaped_into_noise(self):
        fake = FakeBrowser(payload([{"name": "Аспирин", "price": "120", "href": ""}]))
        self.assertIn("Аспирин", browser.Browser.list_items(fake, ""))

    def test_empty_page_is_honest_not_silent(self):
        fake = FakeBrowser(json.dumps({"total": 0, "shown": 0, "items": []}))
        answer = browser.Browser.list_items(fake, "")
        self.assertIn("не распознала", answer)
        self.assertNotEqual(answer.strip(), "")

    def test_broken_json_does_not_raise(self):
        for junk in ("", "не json", "[1,2,3]", "null"):
            with self.subTest(junk=junk):
                fake = FakeBrowser(junk)
                answer = browser.Browser.list_items(fake, "")
                self.assertTrue(answer.strip(), "пустой ответ вместо объяснения")

    def test_too_long_list_drops_items_and_stays_valid_json(self):
        rows = [
            {"name": "Позиция %d" % i, "price": "100", "href": "https://apt/%d" % i}
            for i in range(browser.LIST_MAX_ITEMS)
        ]
        fake = FakeBrowser(payload(rows))
        answer = browser.Browser.list_items(fake, "")
        self.assertLessEqual(len(answer), browser.LIST_MAX_CHARS)
        data = json.loads(answer)  # JSON обязан остаться целым
        self.assertTrue(data["truncated"], "неполнота должна быть видна")
        self.assertEqual(data["shown"], len(data["items"]))
        self.assertLess(data["shown"], len(rows))


class SelectorSafetyTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Селектор приходит от модели — он не должен превращаться в код."""

    def test_selector_is_embedded_as_a_string_literal(self):
        evil = 'a"); alert(1); //'
        fake = FakeBrowser(payload([{"name": "x", "price": "", "href": ""}]))
        browser.Browser.list_items(fake, evil)
        expression = fake.expressions[0]
        self.assertNotIn("__SELECTOR__", expression, "подстановка не сработала")
        self.assertIn(json.dumps(evil), expression, "селектор должен быть строкой в кавычках")

    def test_selector_with_cyrillic_survives(self):
        """Кириллица уезжает в JS экранированной — так безопаснее.

        json.dumps по умолчанию экранирует не-ASCII, и это НАМЕРЕHHО: иначе
        селектор с U+2028/U+2029 (разделители строк в JS) разорвал бы строковый
        литерал и превратился бы в код. В браузере \\u0442 — та же «т».
        """
        fake = FakeBrowser(payload([{"name": "x", "price": "", "href": ""}]))
        browser.Browser.list_items(fake, "div.товар")
        self.assertIn(json.dumps("div.товар"), fake.expressions[0])
        self.assertIn("\\u0442", fake.expressions[0])

    def test_empty_selector_means_autodetect(self):
        fake = FakeBrowser(payload([{"name": "x", "price": "", "href": ""}]))
        browser.Browser.list_items(fake, "")
        self.assertIn('""', fake.expressions[0])


class WaitTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_wait_returns_ok_when_element_appears(self):
        fake = FakeBrowser("1")
        with mock.patch.object(browser, "WAIT_POLL_STEP", 0.0):
            result = browser.Browser.wait_for(fake, selector="#cart", timeout=1)
        self.assertTrue(result["ok"])
        self.assertIn("#cart", result["reason"])

    def test_wait_reports_timeout_honestly(self):
        fake = FakeBrowser("")
        with mock.patch.object(browser, "WAIT_POLL_STEP", 0.0):
            result = browser.Browser.wait_for(fake, selector="#cart", timeout=1)
        self.assertFalse(result["ok"])
        self.assertIn("#cart", result["reason"])

    def test_wait_by_text(self):
        fake = FakeBrowser("1")
        with mock.patch.object(browser, "WAIT_POLL_STEP", 0.0):
            result = browser.Browser.wait_for(fake, text="Корзина", timeout=1)
        self.assertTrue(result["ok"])
        self.assertIn("Корзина", result["reason"])

    def test_wait_without_arguments_waits_for_full_load(self):
        fake = FakeBrowser("complete")
        with mock.patch.object(browser, "WAIT_POLL_STEP", 0.0):
            result = browser.Browser.wait_for(fake, timeout=1)
        self.assertTrue(result["ok"])
        self.assertIn("загрузка", result["reason"])

    def test_timeout_is_clamped(self):
        fake = FakeBrowser("1")
        timeout_ms = 10_000
        with mock.patch.object(browser, "WAIT_POLL_STEP", 0.0):
            started = time.monotonic()
            browser.Browser.wait_for(fake, selector="#x", timeout=timeout_ms)
            spent = time.monotonic() - started
        # Четверть запрошенного таймаута (2.5 с вместо прежней секунды): регрессия
        # «ждали все 10 с» ловится, а медленная машина тест не роняет.
        self.assertLess(spent, timeout_ms / 4000.0,
                        "успешное ожидание не должно ждать таймаут")

    def test_garbage_timeout_falls_back_to_default(self):
        fake = FakeBrowser("1")
        with mock.patch.object(browser, "WAIT_POLL_STEP", 0.0):
            result = browser.Browser.wait_for(fake, selector="#x", timeout="abc")
        self.assertTrue(result["ok"])

    def test_text_is_embedded_safely(self):
        fake = FakeBrowser("1")
        evil = 'x"); alert(1); //'
        with mock.patch.object(browser, "WAIT_POLL_STEP", 0.0):
            browser.Browser.wait_for(fake, text=evil, timeout=1)
        self.assertIn(json.dumps(evil), fake.expressions[0])


class ToolSchemaTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Модель должна видеть новые действия — иначе они бесполезны."""

    def setUp(self):
        _kara_testbase.KaraTestCase.setUp(self)
        from core import llm as llm_mod

        self.llm = llm_mod

    def browser_tool(self):
        for tool in self.llm.TOOLS:
            if tool.get("function", {}).get("name") == "browser":
                return tool["function"]
        self.fail("в TOOLS нет инструмента browser")

    def test_list_and_wait_are_offered(self):
        actions = self.browser_tool()["parameters"]["properties"]["action"]["enum"]
        self.assertIn("list", actions)
        self.assertIn("wait", actions)

    def test_list_is_described_as_data(self):
        description = self.browser_tool()["description"]
        self.assertIn("list", description)
        self.assertIn("данн", description.lower(), "описание должно обещать данные, а не текст")

    def test_limit_and_timeout_are_declared(self):
        props = self.browser_tool()["parameters"]["properties"]
        self.assertIn("limit", props)
        self.assertIn("timeout", props)


class JavascriptSyntaxTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Выражения обязаны быть синтаксически целыми.

    Живой случай 17.11.2026: в JS-комментарий попал `\\n`, Python превратил его
    в настоящий перенос строки, комментарий оборвался — и выражение молча
    возвращало пустоту. Кара отвечала «список не разобрался» вместо цен.
    Проверяем парсером Node (если он есть в системе): это ловит любую такую
    поломку, а не только эту.
    """

    def node_check(self, source, name):
        node = shutil.which("node")
        if not node:
            self.skipTest("node не найден — синтаксис JS проверить нечем")
        path = self.data / ("%s.js" % name)
        path.write_text(source, encoding="utf-8")
        done = subprocess.run(
            [node, "--check", str(path)], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(
            done.returncode, 0, "JS не разбирается: %s" % (done.stderr or "")[:400]
        )

    def test_list_expression_parses(self):
        source = browser._JS_LIST.replace("__SELECTOR__", json.dumps("")).replace(
            "__LIMIT__", "30"
        )
        self.node_check(source, "kara_list")

    def test_wait_expressions_parse(self):
        self.node_check(
            browser._JS_WAIT_SELECTOR.replace("__SELECTOR__", json.dumps("#x")),
            "kara_wait_selector",
        )
        self.node_check(
            browser._JS_WAIT_TEXT.replace("__TEXT__", json.dumps("текст")),
            "kara_wait_text",
        )

    def test_substitution_leaves_no_placeholders(self):
        sources = [
            browser._JS_LIST.replace("__SELECTOR__", json.dumps("")).replace("__LIMIT__", "30"),
            browser._JS_WAIT_SELECTOR.replace("__SELECTOR__", json.dumps("#x")),
            browser._JS_WAIT_TEXT.replace("__TEXT__", json.dumps("т")),
        ]
        for source in sources:
            for marker in ("__SELECTOR__", "__LIMIT__", "__TEXT__"):
                self.assertNotIn(marker, source)


if __name__ == "__main__":
    unittest.main()
