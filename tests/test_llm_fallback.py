"""Запасная модель: основная не ответила — один повтор на запасной.

22.11.2026 владелец выбрал основной DeepSeek V4.1 Flash («из всех моделей, что
были в основе Кары, DeepSeek был душевней»), а Claude Haiku 5.5 оставил
кандидатом и запасным. Запасная не должна подменять основную в обычном
разговоре: она включается, только когда основная не ответила вовсе — сеть,
отказ шлюза, ошибка запроса. Повтор ровно один, чтобы две неудачи подряд не
превращались в тихое молчание.

Тесты подставные: ни одного настоящего запроса к API.
"""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import llm as llm_mod  # noqa: E402

PRIMARY = "deepseek/deepseek-v4.1-flash"
FALLBACK = "anthropic/claude-haiku-5.5"


class FakeCompletions:
    """Подставной chat.completions: падает на выбранных моделях, иначе отвечает."""

    def __init__(self, fail_models=()):
        self.calls = []
        self.fail_models = set(fail_models)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("model") in self.fail_models:
            raise RuntimeError("модель недоступна")
        return types.SimpleNamespace(
            choices=[
                types.SimpleNamespace(
                    message=types.SimpleNamespace(content="ок", tool_calls=None)
                )
            ]
        )


def make_llm(fail_models=()):
    obj = llm_mod.Llm.__new__(llm_mod.Llm)
    completions = FakeCompletions(fail_models)
    obj._client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=completions)
    )
    obj._reasoning_rejected = False
    return obj, completions


class FallbackModelTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_primary_success_does_not_touch_fallback(self):
        obj, completions = make_llm()
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
            answer = obj._create_with_fallback(
                model=PRIMARY, messages=[], stream=False
            )
        self.assertEqual(answer.choices[0].message.content, "ок")
        self.assertEqual([call["model"] for call in completions.calls], [PRIMARY])

    def test_primary_failure_retries_once_on_fallback(self):
        obj, completions = make_llm(fail_models={PRIMARY})
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
            answer = obj._create_with_fallback(
                model=PRIMARY, messages=[], stream=False
            )
        self.assertEqual(answer.choices[0].message.content, "ок")
        self.assertEqual(
            [call["model"] for call in completions.calls], [PRIMARY, FALLBACK]
        )

    def test_fallback_failure_is_not_swallowed(self):
        obj, completions = make_llm(fail_models={PRIMARY, FALLBACK})
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
            with self.assertRaises(RuntimeError):
                obj._create_with_fallback(model=PRIMARY, messages=[], stream=False)
        self.assertEqual(len(completions.calls), 2, "повтор ровно один")

    def test_empty_fallback_keeps_original_error(self):
        obj, completions = make_llm(fail_models={PRIMARY})
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
            with mock.patch.object(llm_mod, "ZVENOAI_MODEL_FALLBACK", ""):
                with self.assertRaises(RuntimeError):
                    obj._create_with_fallback(
                        model=PRIMARY, messages=[], stream=False
                    )
        self.assertEqual(len(completions.calls), 1)

    def test_fallback_same_as_primary_is_not_retried(self):
        obj, completions = make_llm(fail_models={PRIMARY})
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
            with mock.patch.object(llm_mod, "ZVENOAI_MODEL_FALLBACK", PRIMARY):
                with self.assertRaises(RuntimeError):
                    obj._create_with_fallback(
                        model=PRIMARY, messages=[], stream=False
                    )
        self.assertEqual(len(completions.calls), 1)

    def test_fallback_request_keeps_reasoning_level(self):
        obj, completions = make_llm(fail_models={PRIMARY})
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", "medium"):
            obj._create_with_fallback(model=PRIMARY, messages=[], stream=False)
        self.assertEqual(completions.calls[1].get("reasoning_effort"), "medium")

    def test_fallback_is_logged(self):
        obj, completions = make_llm(fail_models={PRIMARY})
        with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
            with mock.patch.object(llm_mod._log, "warning") as warning:
                obj._create_with_fallback(model=PRIMARY, messages=[], stream=False)
        self.assertTrue(warning.called, "подмена модели не должна быть молчаливой")

    def test_ask_uses_fallback_path(self):
        """Сквозная проверка: разговорный ask() тоже уходит на запасную модель."""
        obj, completions = make_llm(fail_models={PRIMARY})
        obj._history = [{"role": "system", "content": ""}]
        obj._save_history = lambda: None
        obj._system_prompt = lambda question="": "система"
        obj._tool_schemas = lambda: []
        obj.tool_images = []
        with mock.patch.object(llm_mod, "ZVENOAI_MODEL", PRIMARY):
            with mock.patch.object(llm_mod, "ZVENOAI_MODEL_FALLBACK", FALLBACK):
                with mock.patch.object(llm_mod, "ZVENOAI_REASONING", ""):
                    answer = obj.ask("привет")
        self.assertEqual(answer, "ок")
        self.assertEqual(
            [call["model"] for call in completions.calls], [PRIMARY, FALLBACK]
        )


if __name__ == "__main__":
    unittest.main()
