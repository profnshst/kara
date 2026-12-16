# -*- coding: utf-8 -*-
"""Обязательная проверка результата перед «готово» (требование владельца 16.12.2026).

«Прежде чем сказать готово, Кара обязательно проверяет, что действие действительно
выполнено»: после изменения файла или экрана — перечитать файл или сделать свежий
look_screen; если проверка не прошла — честно сказать, что не выполнено.

Здесь проверяем ДВЕ вещи: правило в промпте и то, что ядро само просит проверить
результат, если модель пытается ответить «Готово» сразу после изменения.
"""

import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import llm as llm_mod  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ClassificationTests(KaraTestCase, unittest.TestCase):
    """Какие вызовы меняют файл/экран, а какие — нет."""

    def test_write_tools_mutate(self):
        for name in ("write_file", "edit_document", "create_document", "edit_live_document",
                     "format_document", "harness_task"):
            self.assertTrue(llm_mod.mutates_screen_or_files(name, {}), name)

    def test_excel_only_write_mutates(self):
        self.assertTrue(llm_mod.mutates_screen_or_files("excel", {"action": "write"}))
        self.assertFalse(llm_mod.mutates_screen_or_files("excel", {"action": "read"}))

    def test_browser_only_navigation_actions_mutate(self):
        self.assertTrue(llm_mod.mutates_screen_or_files("browser", {"action": "click"}))
        self.assertTrue(llm_mod.mutates_screen_or_files("browser", {"action": "type"}))
        self.assertFalse(llm_mod.mutates_screen_or_files("browser", {"action": "text"}))
        self.assertFalse(llm_mod.mutates_screen_or_files("browser", {"action": "open"}))

    def test_read_tools_do_not_mutate(self):
        for name in ("read_file", "read_document", "list_dir", "web_search", "look_screen"):
            self.assertFalse(llm_mod.mutates_screen_or_files(name, {}), name)


class VerificationFlowTests(KaraTestCase, unittest.TestCase):
    """Ядро просит проверить результат, когда модель пытается сказать «Готово»."""

    def engine(self, script):
        """Подставной движок: script — список («tool», имя, аргументы) или («text», текст)."""
        requests = []

        class Completions:
            def create(self, **kwargs):
                requests.append(kwargs)
                kind = script.pop(0)
                if kind[0] == "tool":
                    call = SimpleNamespace(
                        id="c%d" % len(requests),
                        function=SimpleNamespace(name=kind[1], arguments="{}"),
                    )
                    message = SimpleNamespace(content=None, tool_calls=[call])
                else:
                    message = SimpleNamespace(content=kind[1], tool_calls=[])
                return SimpleNamespace(choices=[SimpleNamespace(message=message)])

        client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
        engine = llm_mod.Llm({"model": "deepseek/deepseek-v4.1-flash"})
        engine._client = client
        engine._exec_tool = lambda call: "инструмент %s выполнен" % call.function.name
        engine._save_history = lambda: None
        return engine, requests

    @staticmethod
    def _has_nudge(request) -> bool:
        for item in request.get("messages", []):
            text = str(item.get("content") or "")
            if item.get("role") == "user" and "ПРОВЕРЬ результат" in text:
                return True
        return False

    def nudge_requests(self, requests):
        """Номера запросов, в которых напоминание появилось ВПЕРВЫЕ (момент напоминания).

        В переписке напоминание остаётся и в следующих запросах — это не новый
        повод, поэтому считаем только переход «без напоминания → с напоминанием».
        """
        found = []
        seen = False
        for index, request in enumerate(requests):
            current = self._has_nudge(request)
            if current and not seen:
                found.append(index)
            seen = current
        return found

    def test_model_is_asked_to_verify_before_gotovo(self):
        engine, requests = self.engine([
            ("tool", "edit_document", {}),
            ("text", "Готово, дописала."),
            ("tool", "read_document", {}),
            ("text", "Готово."),
        ])
        answer = engine.ask("Допиши абзац в документ")
        self.assertIn("Готово", answer)
        nudges = self.nudge_requests(requests)
        self.assertEqual(len(nudges), 1, "ядро не попросило проверить результат")
        self.assertEqual(nudges[0], 2, "напоминание должно прийти после попытки сказать «Готово»")
        self.assertEqual(len(requests), 4, "после напоминания модель должна была перечитать файл")

    def test_no_nudge_for_read_only_tool(self):
        engine, requests = self.engine([
            ("tool", "read_file", {}),
            ("text", "Готово."),
        ])
        engine.ask("Что в файле?")
        self.assertEqual(self.nudge_requests(requests), [], "напоминание пришло без изменения")

    def test_nudge_only_once_per_turn(self):
        engine, requests = self.engine([
            ("tool", "create_document", {}),
            ("text", "Готово."),
            ("text", "Готово, всё сделала."),
        ])
        answer = engine.ask("Создай документ")
        self.assertTrue(answer)
        self.assertEqual(len(self.nudge_requests(requests)), 1,
                         "напоминание должно быть один раз за ход")

    def test_prompt_requires_verification(self):
        prompt = llm_mod.SYSTEM_PROMPT
        self.assertIn("ПЕРЕД СЛОВОМ «готово»", prompt)
        self.assertIn("look_screen", prompt)
        self.assertIn("ПЕРЕЧИТАЙ", prompt)
        self.assertIn("НЕ говори «готово»", prompt)


if __name__ == "__main__":
    unittest.main()
