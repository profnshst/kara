"""Тесты инструмента show_in_chat: схема, диспетчер, передача в запрос, промпт.

Всё герметично: без сети, без ключа и без настоящего клиента OpenAI —
запросы к модели подменяются фейковым клиентом.
"""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import llm as llm_mod  # noqa: E402
from core.llm import SYSTEM_PROMPT, TOOLS, Llm  # noqa: E402

TOOL_NAME = "show_in_chat"


def tool_by_name(name: str):
    for tool in TOOLS:
        if tool.get("function", {}).get("name") == name:
            return tool
    return None


def make_call(name: str, arguments):
    """tool_call в том виде, в каком его отдаёт клиент OpenAI."""
    return SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def response(content=None, tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0) if self.responses else response("готово")


class FakeClient:
    def __init__(self, responses=()):
        self.completions = FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


class SchemaTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_tool_is_present_in_tools(self):
        self.assertIsNotNone(tool_by_name(TOOL_NAME), "инструмента нет в TOOLS")

    def test_description_explains_when_to_use(self):
        description = tool_by_name(TOOL_NAME)["function"]["description"]
        self.assertIn("окн", description.lower())
        self.assertIn("прочитать", description)

    def test_parameters_shape(self):
        params = tool_by_name(TOOL_NAME)["function"]["parameters"]
        self.assertEqual(params["type"], "object")
        props = params["properties"]
        self.assertEqual(set(props), {"title", "text", "links"})
        self.assertEqual(props["title"]["type"], "string")
        self.assertEqual(props["text"]["type"], "string")
        self.assertEqual(props["links"]["type"], "array")
        items = props["links"]["items"]
        self.assertEqual(items["type"], "object")
        self.assertEqual(set(items["properties"]), {"url", "title"})
        self.assertEqual(items["properties"]["url"]["type"], "string")
        self.assertEqual(items["properties"]["title"]["type"], "string")
        self.assertEqual(items["required"], ["url"], "url обязан быть в required")

    def test_required_list_is_empty(self):
        params = tool_by_name(TOOL_NAME)["function"]["parameters"]
        self.assertEqual(params.get("required", []), [])

    def test_all_tools_are_valid_functions(self):
        names = []
        for tool in TOOLS:
            self.assertEqual(tool.get("type"), "function")
            function = tool.get("function", {})
            self.assertTrue(function.get("name"))
            self.assertTrue(function.get("description"))
            self.assertEqual(function.get("parameters", {}).get("type"), "object")
            names.append(function["name"])
        self.assertEqual(len(names), len(set(names)), "имена инструментов дублируются")
        self.assertIn(TOOL_NAME, names)
        self.assertIn("web_search", names)
        self.assertIn("set_reminder", names)

    def test_tools_are_json_serializable(self):
        text = json.dumps(TOOLS, ensure_ascii=False)
        self.assertTrue(text.startswith("["), "инструменты уходят списком")
        self.assertIn("web_search", text, "схемы потерялись при сериализации")


class DispatchTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.llm = Llm()

    def test_callback_is_called_and_its_text_returned(self):
        seen = []
        args = {
            "title": "Википедия",
            "text": "",
            "links": [{"url": "https://ru.wikipedia.org/", "title": "Википедия"}],
        }
        self.llm.show_tool = lambda got: seen.append(got) or "Показала в окне."
        result = self.llm._exec_tool(make_call(TOOL_NAME, json.dumps(args, ensure_ascii=False)))
        self.assertEqual(result, "Показала в окне.")
        self.assertEqual(seen, [args])

    def test_missing_callback_returns_unavailable(self):
        self.llm.show_tool = None
        result = self.llm._exec_tool(make_call(TOOL_NAME, "{}"))
        self.assertEqual(result, "Показ сейчас недоступен.")

    def test_show_tool_defaults_to_none(self):
        self.assertIsNone(self.llm.show_tool)

    def test_broken_arguments_do_not_break_dispatch(self):
        seen = []
        self.llm.show_tool = lambda got: seen.append(got) or "ок"
        broken = [
            "не json вовсе",
            "[1, 2, 3]",
            "null",
            "42",
            '"строка"',
            "",
            None,
        ]
        for raw in broken:
            with self.subTest(arguments=raw):
                result = self.llm._exec_tool(make_call(TOOL_NAME, raw))
                self.assertEqual(result, "ок")
        self.assertEqual(seen, [{} for _ in broken], "битые аргументы должны приходить как {}")

    def test_call_without_function_attribute_is_safe(self):
        self.assertEqual(self.llm._exec_tool(SimpleNamespace()), "Неизвестный инструмент.")
        self.assertEqual(
            self.llm._exec_tool(SimpleNamespace(function=SimpleNamespace())),
            "Неизвестный инструмент.",
        )

    def test_other_tools_still_work(self):
        calls = []
        self.llm.reminder_tool = lambda args: calls.append(args) or "Напоминание установлено"
        result = self.llm._exec_tool(
            make_call("set_reminder", json.dumps({"delay_minutes": 5, "text": "чай"}))
        )
        self.assertEqual(result, "Напоминание установлено")
        self.assertEqual(calls, [{"delay_minutes": 5, "text": "чай"}])
        self.llm.reminder_tool = None
        self.assertEqual(
            self.llm._exec_tool(make_call("set_reminder", "{}")),
            "Напоминания сейчас недоступны.",
        )


class RequestTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.llm = Llm()

    def test_tool_is_sent_to_model(self):
        client = FakeClient([response("привет")])
        self.llm._client = client
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 1):
            self.llm.ask("привет")
        self.assertEqual(len(client.completions.calls), 1)
        sent = client.completions.calls[0]["tools"]
        names = [tool["function"]["name"] for tool in sent]
        self.assertIn(TOOL_NAME, names)
        # Набор инструментов расширяется (документы, Excel, браузер), поэтому
        # проверяем наличие и порядок первых трёх, а не точный список целиком.
        self.assertEqual(names[:3], ["web_search", "set_reminder", TOOL_NAME])

    def test_tool_call_result_goes_back_to_model(self):
        seen = []
        call = make_call(
            TOOL_NAME,
            json.dumps({"title": "Википедия", "links": [{"url": "https://ru.wikipedia.org/"}]}),
        )
        client = FakeClient([response(None, [call]), response("Показываю в окне.")])
        self.llm._client = client
        self.llm.show_tool = lambda args: seen.append(args) or "Показала ссылку."
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 1):
            answer = self.llm.ask("покажи ссылку на Википедию")
        self.assertEqual(answer, "Показываю в окне.")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["title"], "Википедия")
        second = client.completions.calls[1]
        tool_messages = [m for m in second["messages"] if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0]["content"], "Показала ссылку.")
        self.assertNotIn("tools", second, "на последнем ходу инструменты не передаются")

    def test_missing_callback_result_reaches_model(self):
        call = make_call(TOOL_NAME, "{}")
        client = FakeClient([response(None, [call]), response("Хорошо.")])
        self.llm._client = client
        self.llm.show_tool = None
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 1):
            self.llm.ask("покажи что-нибудь")
        tool_messages = [
            m for m in client.completions.calls[1]["messages"] if m.get("role") == "tool"
        ]
        self.assertEqual(tool_messages[0]["content"], "Показ сейчас недоступен.")


class PromptTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.prompt = SYSTEM_PROMPT
        self.llm = Llm()

    def test_prompt_mentions_window_tool(self):
        self.assertIn(TOOL_NAME, self.prompt)
        self.assertIn("текстовое окно", self.prompt)

    def test_prompt_offers_long_text_and_lists(self):
        self.assertIn("списки", self.prompt)
        self.assertIn("код", self.prompt)

    def test_prompt_forbids_reading_links_aloud(self):
        self.assertIn("Ссылки голосом не читай", self.prompt)
        self.assertIn("показываю в окне", self.prompt)
        self.assertIn("вслух", self.prompt)

    def test_prompt_requires_honest_links(self):
        self.assertIn("Адреса не выдумывай", self.prompt)
        self.assertIn("реально встретились", self.prompt)
        self.assertIn("инструмент не вызывай", self.prompt)

    def test_prompt_limits_links_per_call(self):
        self.assertIn("двух-трёх ссылок", self.prompt)

    def test_prompt_keeps_small_talk_out_of_tool(self):
        self.assertIn("Для обычной беседы инструмент не нужен", self.prompt)
        self.assertIn("не повторяй в окне то, что уже сказано голосом", self.prompt)

    def test_prompt_keeps_character_and_brevity(self):
        self.assertIn("Ты — Кара", self.prompt)
        self.assertIn("Ты не выходишь из роли Кары", self.prompt)
        # С task-86 характер живёт в душе (core/soul.py) и подставляется блоком
        # «Кто я (моя душа)». Без души там короткая запасная строка — и в ней
        # по-прежнему есть женский род и краткость.
        full = self.llm._system_prompt()
        self.assertIn("## Кто я (моя душа)", full)
        self.assertIn("Я — Кара, голосовой ассистент", full)
        self.assertIn("женском роде", full)

    def test_system_prompt_keeps_rules_and_adds_time(self):
        full = self.llm._system_prompt()
        self.assertIn(TOOL_NAME, full)
        # С task-42 время идёт одной строкой «Сейчас: …» (core/clock.py).
        self.assertIn("Сейчас:", full)


if __name__ == "__main__":
    unittest.main()
