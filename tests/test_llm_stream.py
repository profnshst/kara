# -*- coding: utf-8 -*-
"""Поток ответа модели: текст отдаётся по мере прихода.

Зачем (разбор 03.12.2026): без потока Кара ждала весь ответ целиком — в живом
журнале есть ход, где «модель 34,08 с», и только потом начинался синтез. С
потоком первая фраза уходит в озвучку почти сразу.
"""

import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import llm as llm_mod  # noqa: E402


def chunk(content=None, tool_calls=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def tool_delta(index, call_id=None, name=None, arguments=None):
    return SimpleNamespace(
        index=index, id=call_id, function=SimpleNamespace(name=name, arguments=arguments)
    )


def response(content=None, tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class FakeCompletions:
    """Отдаёт потоки кусков или готовые ответы — по очереди."""

    def __init__(self, items):
        self.items = list(items)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.items.pop(0) if self.items else []
        if kwargs.get("stream"):
            if isinstance(item, Exception):
                raise item
            return iter(item)
        return item


class FakeClient:
    def __init__(self, items):
        self.completions = FakeCompletions(items)
        self.chat = SimpleNamespace(completions=self.completions)


class StreamTests(KaraTestCase, unittest.TestCase):
    def make_llm(self, items):
        with mock.patch.object(llm_mod, "ZVENOAI_API_KEY", "test-key"):
            engine = llm_mod.Llm({})
        engine._client = FakeClient(items)
        engine._save_history = lambda: None
        return engine

    def test_deltas_arrive_in_order_and_text_assembles(self):
        engine = self.make_llm([[chunk("При"), chunk("вет"), chunk("!")]])
        seen = []
        answer = engine.ask("привет", on_delta=seen.append)
        self.assertEqual(seen, ["При", "вет", "!"], "куски пришли не по порядку")
        self.assertEqual(answer, "Привет!")
        self.assertTrue(engine._client.completions.calls[0].get("stream"), "запрос без потока")

    def test_without_callback_the_old_path_is_used(self):
        engine = self.make_llm([response("готово")])
        answer = engine.ask("привет")
        self.assertEqual(answer, "готово")
        self.assertFalse(
            engine._client.completions.calls[0].get("stream"),
            "без просьбы о потоке запрос должен идти как раньше",
        )

    def test_tool_calls_are_assembled_from_deltas(self):
        """Имя и аргументы вызова приходят кусками — их надо склеить."""
        stream = [
            chunk(tool_calls=[tool_delta(0, call_id="c1", name="read_file", arguments='{"pa')]),
            chunk(tool_calls=[tool_delta(0, arguments='th": "a.txt"}')]),
        ]
        engine = self.make_llm([stream, [chunk("файл прочитан")]])
        executed = []
        engine._exec_tool = lambda call: executed.append(
            (call.id, call.function.name, call.function.arguments)
        ) or "содержимое"
        seen = []
        answer = engine.ask("прочитай файл", on_delta=seen.append)
        self.assertEqual(
            executed, [("c1", "read_file", '{"path": "a.txt"}')], "вызов собран неверно"
        )
        self.assertEqual(answer, "файл прочитан")
        self.assertEqual(seen, ["файл прочитан"], "в озвучку ушёл не только ответ")

    def test_broken_stream_keeps_what_was_said(self):
        class Boom:
            def __iter__(self):
                yield chunk("Начало ответа")
                raise ConnectionResetError("обрыв")

        engine = self.make_llm([Boom()])
        seen = []
        with self.assertLogs("kara.llm", level="WARNING"):
            answer = engine.ask("вопрос", on_delta=seen.append)
        self.assertEqual(answer, "Начало ответа", "сказанное потеряно")
        self.assertEqual(seen, ["Начало ответа"])

    def test_broken_stream_without_text_raises(self):
        class Boom:
            def __iter__(self):
                raise ConnectionResetError("обрыв")
                yield chunk("нет")

        engine = self.make_llm([Boom()])
        with self.assertRaises(ConnectionResetError):
            engine.ask("вопрос", on_delta=lambda piece: None)

    def test_markup_in_stream_is_still_caught(self):
        """Разметку вызова ловим и в потоке: переспрос работает как раньше."""
        stream = [chunk("<|DSML|invoke name=\"browser\">"), chunk("</|DSML|>")]
        engine = self.make_llm([stream, [chunk("обычный ответ")]])
        seen = []
        answer = engine.ask("открой браузер", on_delta=seen.append)
        self.assertEqual(answer, "обычный ответ", "переспрос после разметки не сработал")
        self.assertEqual(len(engine._client.completions.calls), 2)


if __name__ == "__main__":
    unittest.main()
