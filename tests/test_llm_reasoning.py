"""Уровень рассуждений модели: закреплён явно, но не ломает работу при отказе.

Владелец 18.11.2026: «Не забудь про medium — правильный выбор». Так и есть: у
GPT-6 Luna ступени none/low/medium/high/xhigh/max, и на low многошаговые задачи
почти не решаются — а Кара работает с инструментами в несколько шагов. Замер на
одной задаче: low 135 выходных токенов / 2,7 с, medium 197 / 2,8 с, high 173 / 5,8 с.

Параметр необязательный и у разных моделей разный (у DeepSeek — число 1–100),
поэтому проверяем и отказ: шлюз не знает параметра — Кара обязана продолжить
работу без него, а не замолчать.
"""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import config, llm as llm_mod  # noqa: E402


class FakeCompletions:
    """Подставной chat.completions: запоминает kwargs и умеет «отказать»."""

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None and len(self.calls) == 1:
            raise self.error
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="ок", tool_calls=None))]
        )


def make_llm(error=None):
    obj = llm_mod.Llm.__new__(llm_mod.Llm)
    completions = FakeCompletions(error)
    obj._client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=completions)
    )
    obj._reasoning_rejected = False
    return obj, completions


class ReasoningLevelTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_default_level_is_medium(self):
        self.assertEqual(config.ZVENOAI_REASONING, "medium")

    def test_level_is_sent_with_the_request(self):
        obj, completions = make_llm()
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", "medium"):
            obj._create(model="m", messages=[], stream=False)
        self.assertEqual(completions.calls[0].get("reasoning_effort"), "medium")

    def test_empty_level_sends_nothing(self):
        obj, completions = make_llm()
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
            obj._create(model="m", messages=[], stream=False)
        self.assertNotIn("reasoning_effort", completions.calls[0])

    def test_unknown_parameter_retries_without_it(self):
        obj, completions = make_llm(Exception("Unrecognized request argument: reasoning_effort"))
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", "medium"):
            answer = obj._create(model="m", messages=[], stream=False)
        self.assertEqual(answer.choices[0].message.content, "ок")
        self.assertEqual(len(completions.calls), 2, "должен быть повтор без параметра")
        self.assertIn("reasoning_effort", completions.calls[0])
        self.assertNotIn("reasoning_effort", completions.calls[1])
        self.assertTrue(obj._reasoning_rejected, "отказ должен запомниться")

    def test_after_refusal_parameter_is_not_sent_again(self):
        obj, completions = make_llm(Exception("unsupported parameter reasoning_effort"))
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", "medium"):
            obj._create(model="m", messages=[], stream=False)
            obj._create(model="m", messages=[], stream=False)
        self.assertEqual(len(completions.calls), 3, "второй запрос — уже без повтора")
        self.assertNotIn("reasoning_effort", completions.calls[1])
        self.assertNotIn("reasoning_effort", completions.calls[2])

    def test_other_errors_are_not_swallowed(self):
        """Сеть и лимиты не маскируем: они должны идти наверх как раньше."""
        obj, completions = make_llm(Exception("Connection error"))
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", "medium"):
            with self.assertRaises(Exception) as caught:
                obj._create(model="m", messages=[], stream=False)
        self.assertIn("Connection error", str(caught.exception))
        self.assertEqual(len(completions.calls), 1, "повторять сетевую ошибку тут нельзя")
        self.assertFalse(obj._reasoning_rejected)

    def test_llm_without_init_does_not_break(self):
        """Тесты и встраивание создают Llm через __new__ — атрибута может не быть."""
        obj, completions = make_llm()
        del obj._reasoning_rejected
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", "medium"):
            obj._create(model="m", messages=[], stream=False)
        self.assertEqual(completions.calls[0].get("reasoning_effort"), "medium")


class ErrorRecognitionTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_unknown_parameter_is_recognized(self):
        for text in (
            "Unrecognized request argument supplied: reasoning_effort",
            "unsupported parameter: reasoning_effort",
            "invalid_request_error: unknown parameter reasoning",
            "unexpected keyword argument 'reasoning_effort'",
        ):
            with self.subTest(text=text):
                self.assertTrue(llm_mod.looks_like_unknown_parameter(Exception(text)))

    def test_other_errors_are_not_mistaken_for_parameter_errors(self):
        for text in ("Connection error", "Rate limit exceeded", "401 Unauthorized",
                     "Таймаут запроса"):
            with self.subTest(text=text):
                self.assertFalse(llm_mod.looks_like_unknown_parameter(Exception(text)))


if __name__ == "__main__":
    unittest.main()
