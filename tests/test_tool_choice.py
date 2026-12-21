# -*- coding: utf-8 -*-
"""Выбор инструмента по таблице и правило «отдам Харнессу — только с вызовом».

Владелец 21.12.2026: у Кары много инструментов с пересекающимися функциями
(прочитать страницу — browser / ui_text / look_screen; кликнуть — ui_click /
cursor), и она берёт первый вспомнившийся, а не лучший под задачу: лишние круги,
«не сработало», расход токенов.

Что проверяем:
* в инструкции (SYSTEM_PROMPT) есть таблица выбора «задача → инструмент» с
  примерами владельца;
* фраза «отдам Харнессу» допустима только в том же ответе, где вызов
  harness_task уже сделан; ядро ловит обещание без вызова (переспрос, затем
  вырезка), а не оставляет на совесть модели;
* фоновый harness_task (background_task с tool=harness_task) тоже считается
  вызовом.
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402


class ToolChoiceTableTests(KaraTestCase, unittest.TestCase):
    def test_table_is_in_the_system_prompt(self):
        from core import llm

        text = llm.SYSTEM_PROMPT
        self.assertIn("таблица выбора", text.lower(), "нет таблицы выбора инструментов")
        self.assertIn("| Задача | Инструмент |", text, "таблица не в виде «задача → инструмент»")
        self.assertIn("Не бери первый вспомнившийся", text, "нет правила «не бери первый»")

    def test_owner_examples_map_to_the_right_tools(self):
        from core import llm

        text = llm.SYSTEM_PROMPT
        rows = (
            ("Прочитать страницу, где работает обычный браузер", "ui_text"),
            ("Нажать по известному названию элемента", "ui_click"),
            ("Браузер со своей отрисовкой / незнакомый экран", "look_screen"),
            ("Браузер со своей отрисовкой / незнакомый экран", "cursor"),
            ("Прочитать текст в открытом документе", "live_document"),
            ("Прочитать текст в открытом документе", "read_document"),
            ("Сложная многошаговая работа", "harness_task"),
        )
        for task, tool in rows:
            variants = [line for line in text.splitlines() if line.startswith("| ") and task in line]
            self.assertTrue(variants, "нет строки таблицы про: %s" % task)
            self.assertTrue(any(tool in line for line in variants),
                            "в строке «%s» нет инструмента %s" % (task, tool))

    def test_table_says_what_to_do_when_tool_failed(self):
        from core import llm

        text = llm.SYSTEM_PROMPT
        self.assertIn("перейди к соседнему из таблицы", text,
                      "нет правила «не жми не тот инструмент ещё раз»")
        self.assertIn("а не десять своих вызовов подряд", text,
                      "нет противопоставления harness_task десяти вызовам")


class HarnessPromiseRegexTests(KaraTestCase, unittest.TestCase):
    def test_promise_phrases_are_detected(self):
        from core import llm

        for phrase in (
            "Отдам Харнессу — пусть разберётся.",
            "Отдаю задачу Харнессу.",
            "Передам это Харнессу.",
            "Поручу Харнессу разобрать папку.",
            "Харнесс займётся этим.",
            "Harness сделает сводку.",
            "Задача уходит Харнессу.",
            "Поставила в фон Харнессу.",
        ):
            self.assertTrue(llm.harness_promise(phrase), "не поймано обещание: %s" % phrase)

    def test_plain_mentions_are_not_promises(self):
        from core import llm

        for phrase in (
            "Харнесс не подключён.",
            "Я вызывала harness_task.",
            "Готово, всё сделала сама.",
            "Покажу в окне.",
            "Я передам ему это позже.",
        ):
            self.assertFalse(llm.harness_promise(phrase), "ложное срабатывание: %s" % phrase)

    def test_strip_removes_only_the_promise_sentence(self):
        from core import llm

        text = "Готово, разобралась. Отдам Харнессу — он соберёт сводку."
        clean = llm.strip_harness_promise(text)
        self.assertIn("Готово, разобралась.", clean)
        self.assertNotIn("Харнесс", clean)
        self.assertFalse(llm.harness_promise(clean))

    def test_strip_never_returns_a_promise(self):
        from core import llm

        clean = llm.strip_harness_promise("Отдам Харнессу.")
        self.assertTrue(clean)
        self.assertNotIn("Харнесс", clean)
        self.assertFalse(llm.harness_promise(clean))


class _PromiseEngineMixin:
    """Фейковый Llm: ответы (content, [(tool_name, args_json), …]) по очереди."""

    def _engine(self, responses, harness_enabled=True):
        from core import llm as llm_mod
        from core.tools import harness_tool, office_live

        office_live.register_live_office()
        harness_tool.register_harness()

        requests = []
        executed = []
        seq = list(responses)

        def make(item):
            content, calls = item
            tcs = [
                SimpleNamespace(
                    id="c%d" % i,
                    function=SimpleNamespace(name=name, arguments=args),
                )
                for i, (name, args) in enumerate(calls)
            ]
            message = SimpleNamespace(content=content, tool_calls=tcs or None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

        class Completions:
            def create(self, **kwargs):
                requests.append(kwargs)
                item = seq.pop(0) if seq else ("Готово.", [])
                return make(item)

        client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
        engine = llm_mod.Llm({"harness_enabled": harness_enabled})
        engine._client = client
        engine._exec_tool = lambda call: executed.append(call.function.name) or "ок"
        engine._save_history = lambda: None
        return engine, requests, executed


class PromiseEnforcementTests(_PromiseEngineMixin, KaraTestCase, unittest.TestCase):
    def test_promise_without_call_is_requestioned(self):
        engine, requests, _ = self._engine([
            ("Отдам Харнессу — он разберётся с папкой.", []),
            ("Хорошо, соберу сводку сама: файлов пять.", []),
        ])
        answer = engine.ask("собери сводку по папке")
        self.assertGreaterEqual(len(requests), 2, "обещание без вызова не поймано — модель не переспросили")
        corrective = [
            item
            for request in requests
            for item in request.get("messages", [])
            if item.get("role") == "user" and "НЕ было" in str(item.get("content") or "")
        ]
        self.assertTrue(corrective, "нет сообщения-поправки про harness_task")
        self.assertIn("только в том же ответе", str(corrective[0].get("content") or ""))
        self.assertNotIn("Отдам Харнессу", answer)
        self.assertIn("сама", answer)

    def test_promise_allowed_when_harness_task_was_called(self):
        engine, requests, executed = self._engine([
            ("", [("harness_task", '{"task": "собери сводку по папке"}')]),
            # после harness_task ядро штатно просит проверить результат —
            # модель отвечает на это своим итогом (влезает «проверь»).
            ("Отдала Харнессу — вот отчёт: сводка готова.", []),
            ("Отдала Харнессу — вот отчёт: сводка готова.", []),
        ])
        answer = engine.ask("собери сводку по папке")
        self.assertIn("harness_task", executed, "вызов harness_task не дошёл")
        self.assertIn("Харнессу", answer, "фразу убрали, хотя вызов был")
        corrective = [
            item
            for request in requests
            for item in request.get("messages", [])
            if item.get("role") == "user" and "НЕ было" in str(item.get("content") or "")
        ]
        self.assertEqual(corrective, [], "переспросили, хотя harness_task вызван")

    def test_stubborn_promise_is_stripped(self):
        engine, _, _ = self._engine([
            ("Отдам Харнессу.", []),
            ("Отдам Харнессу — не сомневайся.", []),
        ])
        answer = engine.ask("разбери папку")
        self.assertNotIn("Харнесс", answer, "обещание всё же ушло владельцу")
        self.assertFalse(__import__("core.llm", fromlist=["harness_promise"]).harness_promise(answer))
        self.assertTrue(answer.strip())

    def test_background_harness_counts_as_call(self):
        engine, requests, executed = self._engine([
            ("", [("background_task",
                   '{"action": "run", "title": "сводка", "tool": "harness_task", '
                   '"args": {"task": "собрать сводку"}}')]),
            ("Отдала задачу Харнессу в фон — скажет, когда готово.", []),
        ])
        answer = engine.ask("собери сводку по папке")
        self.assertIn("background_task", executed)
        self.assertIn("Харнессу", answer, "фоновый harness_task не зачли за вызов")
        corrective = [
            item
            for request in requests
            for item in request.get("messages", [])
            if item.get("role") == "user" and "НЕ было" in str(item.get("content") or "")
        ]
        self.assertEqual(corrective, [], "переспросили, хотя задача ушла в фон")

    def test_no_promise_no_extra_request(self):
        engine, requests, _ = self._engine([
            ("Готово: сводка собрана.", []),
        ])
        answer = engine.ask("собери сводку")
        self.assertEqual(answer, "Готово: сводка собрана.")
        self.assertEqual(len(requests), 1, "лишний запрос без обещания")

    def test_plain_harness_mention_is_not_requestioned(self):
        engine, requests, _ = self._engine([
            ("Harness не подключён — включи галочку в настройках.", []),
        ])
        answer = engine.ask("отдай это Харнессу")
        self.assertIn("не подключён", answer)
        self.assertEqual(len(requests), 1, "обычное упоминание Харнесса приняли за обещание")

    def test_promise_when_harness_unavailable_is_still_caught(self):
        engine, requests, _ = self._engine([
            ("Отдам Харнессу.", []),
            ("Сделаю сама.", []),
        ], harness_enabled=False)
        answer = engine.ask("разбери папку")
        self.assertNotIn("Харнесс", answer)
        self.assertGreaterEqual(len(requests), 2, "обещание при выключенном Harness не поймано")
        joined = " ".join(
            str(item.get("content") or "")
            for request in requests
            for item in request.get("messages", [])
            if item.get("role") == "user"
        )
        self.assertIn("нельзя", joined, "не сказали, что вызвать harness_task сейчас нельзя")


class HarnessLimitTests(KaraTestCase, unittest.TestCase):
    """Владелец 21.12.2026: «увеличь ограничения для работы её Харнесса в три раза»."""

    def test_harness_limits_are_tripled(self):
        from core import harness, main
        from core.tools import background as bg, harness_tool, limits

        self.assertEqual(harness.DEFAULT_TIMEOUT, 2700.0)
        self.assertEqual(harness.MAX_ANSWER_CHARS, 24000)
        self.assertEqual(harness_tool.MAX_TIMEOUT, 10800.0)
        self.assertEqual(limits.COMMAND_TIMEOUT_MAX, 10800.0)
        self.assertEqual(limits.TURN_TIME_LIMIT, 1800.0)
        self.assertEqual(limits.SESSION_TIME_LIMIT, 10800.0)
        self.assertEqual(main.LLM_TIMEOUT, 1800.0)
        self.assertEqual(main.TURN_TIMEOUT, 900.0)
        self.assertEqual(bg.TASK_TIMEOUT, 1800.0)
        self.assertEqual(bg.MAX_RESULT_CHARS, 12000)

    def test_tool_description_matches_new_numbers(self):
        from core.tools import harness_tool
        from core.tools.registry import REGISTRY

        harness_tool.register_harness()
        schemas = {item["function"]["name"]: item["function"] for item in REGISTRY.schemas()}
        fn = schemas.get("harness_task")
        self.assertIsNotNone(fn, "harness_task пропал из схем")
        description = str(fn["parameters"]["properties"]["timeout"].get("description") or "")
        self.assertIn("2700", description)
        self.assertIn("10800", description)

    def test_bounds_stay_sane(self):
        from core import main
        from core.tools import limits

        # Потолки выросли, но не исчезли: крепкий верхний предел обязан остаться.
        self.assertLessEqual(limits.TURN_TIME_LIMIT, 1800.0)
        self.assertLessEqual(main.TURN_TIMEOUT, 900.0)
        self.assertLessEqual(limits.STEPS_PER_TURN, 40, "шаги не трогали — они не про Harness")


class CuaHarnessPatchTests(KaraTestCase, unittest.TestCase):
    """Computer Use (cua) у Харнесса: MCP-сервер dsh_cua в патче, если CLI 0.3+ есть."""

    def _patch_with_cli(self, cli):
        from core import harness

        original = harness.cua_cli
        harness.cua_cli = lambda: cli
        try:
            return harness.patch_text()
        finally:
            harness.cua_cli = original

    def test_cua_row_is_added_when_cli_available(self):
        text = self._patch_with_cli(r"C:\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd")
        self.assertIn("mcp-dsh-cua", text)
        self.assertIn("serverName: dsh_cua", text)
        self.assertIn("'--profile', 'cua-mcp'", text)
        self.assertIn("DSH_CUA_CONSENT: allow", text)
        self.assertIn("toolCallTimeoutMs: 600000", text)
        self.assertIn("failOnStartupError: false", text)

    def test_no_cua_row_without_cli(self):
        text = self._patch_with_cli("")
        self.assertNotIn("cua-mcp", text, "cua-mcp добавлен, хотя CLI 0.3+ нет")
        self.assertNotIn("mcp-dsh-cua", text)

    def test_cua_cli_points_to_dsh_app_cli(self):
        from core import harness

        path = harness.cua_cli()
        if path:  # на машине без приложения DSH — пусто; это нормально
            self.assertTrue(path.lower().endswith("dsh.cmd"))
            self.assertIn("deepseek harness", path.lower())

    def test_prompt_knows_harness_can_do_computer_use(self):
        from core import llm

        text = llm.SYSTEM_PROMPT
        self.assertIn("Computer Use", text)
        self.assertIn("cua_run_code", text)


if __name__ == "__main__":
    unittest.main()
