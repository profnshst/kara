"""Что Кара знает о себе: возможности, ограничения и связь с инструментами.

Главная проверка здесь — отсутствие расхождений: список возможностей и реальный
набор инструментов модели обязаны совпадать в обе стороны. Иначе Кара начнёт
обещать то, чего не умеет, или молчать о том, что умеет.
"""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import capabilities  # noqa: E402
from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402


class CapabilityListTests(unittest.TestCase):
    def test_list_is_not_empty_and_covers_key_features(self):
        titles = " ".join(capabilities.titles()).lower()
        for word in ("голос", "экран", "память", "браузер", "документ", "таблиц"):
            self.assertIn(word, titles, word)

    def test_summary_is_compact_enough_for_the_prompt(self):
        text = capabilities.summary()
        self.assertLess(len(text), 6000, "выжимка не должна раздувать промпт")
        self.assertIn("Чего не умею", text)
        for limit in capabilities.LIMITS:
            self.assertIn(limit, text)

    def test_describe_all_and_by_topic(self):
        everything = capabilities.describe("")
        for item in capabilities.CAPABILITIES:
            self.assertIn(item["title"], everything, item["title"])
        browser = capabilities.describe("браузер")
        self.assertIn("Браузер Edge", browser)
        self.assertNotIn("Напоминания", browser, "лишние возможности не нужны")
        unknown = capabilities.describe("телепортация")
        self.assertIn("ничего нет", unknown)
        # В ответе про неизвестную тему — вся выжимка: проверяем по описанию,
        # потому что выжимка содержит именно summary, а не заголовки.
        self.assertIn("Слушаю и отвечаю голосом", unknown, "в ответе должен быть общий список")

    def test_describe_mentions_limits(self):
        self.assertIn("OCR", capabilities.describe("pdf"))
        self.assertIn("60 МБ", capabilities.describe(""))


class NoDriftTests(unittest.TestCase):
    def test_every_tool_is_described(self):
        """Каждый инструмент модели должен быть описан в возможностях."""
        declared = set(capabilities.tool_names())
        real = {t["function"]["name"] for t in llm_mod.TOOLS}
        self.assertEqual(real - declared, set(), "инструмент есть, но о нём не сказано")
        self.assertEqual(declared - real, set(), "обещано то, чего нет в инструментах")

    def test_delegated_tools_are_all_described(self):
        declared = set(capabilities.tool_names())
        self.assertEqual(llm_mod.DELEGATED_TOOLS - declared, set())

    def test_keys_in_capabilities_are_real(self):
        """Горячие клавиши в описании должны совпадать с настройками по умолчанию."""
        from core import config

        defaults = {v.lower() for v in config.DEFAULTS.values() if isinstance(v, str)}
        for item in capabilities.CAPABILITIES:
            for key in item.get("keys") or []:
                if key == "Ctrl+Alt" or key == "Esc":
                    continue  # модификатор и выход настраиваются иначе
                self.assertIn(key.lower(), defaults, "%s: клавиша %s не найдена" % (item["id"], key))


class PromptInjectionTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_llm(self, memory: str = ""):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = (lambda: memory) if memory else None
        return llm

    def test_prompt_contains_capabilities(self):
        prompt = self.make_llm()._system_prompt()
        self.assertIn("Что ты умеешь", prompt)
        self.assertIn("Слушаю и отвечаю голосом", prompt)
        self.assertIn("OCR", prompt, "ограничения тоже должны быть в промпте")
        self.assertIn("F9", prompt, "про горячую клавишу разговора Кара должна знать")
        self.assertIn("Чего не умею", prompt)
        # Дата и время в промпте: с task-42 строка формата «Сейчас: …»
        # (её считает core/clock.py на каждый запрос, а не при старте).
        self.assertIn("Сейчас:", prompt)

    def test_prompt_contains_memory_when_present(self):
        prompt = self.make_llm("- зовут Дмитрий\n- любит краткие ответы")._system_prompt()
        self.assertIn("Что ты помнишь о пользователе", prompt)
        self.assertIn("Дмитрий", prompt)

    def test_prompt_without_memory_has_no_memory_section(self):
        self.assertNotIn("Что ты помнишь о пользователе", self.make_llm()._system_prompt())

    def test_broken_memory_provider_does_not_break_prompt(self):
        def boom():
            raise RuntimeError("файл недоступен")

        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = boom
        self.assertNotIn("Что ты помнишь", llm._system_prompt())


class FakeMemory:
    def __init__(self, result: str = "Запомнила: зовут Дмитрий"):
        self.calls: list = []
        self.result = result
        self._facts = ["зовут Дмитрий"]

    def load(self) -> str:
        return "\n".join(self._facts)

    def facts(self) -> list:
        return list(self._facts)

    def add(self, fact: str, section=None) -> str:
        # section принимаем: ядро передаёт секцию памяти (просьба владельца
        # 17.11.2026), и двойник обязан повторять живой контракт модуля.
        self.calls.append(("add", fact, section))
        return self.result

    def replace(self, fragment: str, fact: str) -> str:
        self.calls.append(("replace", fragment, fact))
        return "Заменила: %s" % fact

    def forget(self, fragment: str) -> str:
        self.calls.append(("forget", fragment))
        return "Убрала: %s" % fragment

    def clear(self) -> None:
        self.calls.append(("clear",))


class MemoryToolTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_kara(self, memory=None):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = types.SimpleNamespace(tool_images=[], memory_provider=None)
        kara.bridge = types.SimpleNamespace(has_clients=lambda: False)
        kara._loop = None
        kara._memory = memory or FakeMemory()
        kara._notes: list = []
        kara._note_to_gui = lambda text: kara._notes.append(text)
        kara._memory_text = lambda: kara._memory.load() if hasattr(kara._memory, "load") else ""
        kara._memory_module = lambda: kara._memory
        return kara

    def test_add_records_and_tells_user(self):
        kara = self.make_kara()
        with mock.patch.object(main_mod.Kara, "_tool_remember", main_mod.Kara._tool_remember):
            result = kara._tool_remember({"action": "add", "text": "зовут Дмитрий"})
        self.assertIn("Запомнила", result)
        self.assertTrue(any("Запомнила" in note for note in kara._notes), "в окно должна уйти заметка")

    def test_secret_refusal_is_passed_through(self):
        kara = self.make_kara(FakeMemory(result="Не буду хранить ключи и пароли"))
        result = kara._tool_remember({"action": "add", "text": "ключ sk-123"})
        self.assertIn("Не буду хранить", result)
        self.assertEqual(kara._notes, [], "о секрете не сообщаем как о запомненном")

    def test_list_replace_forget(self):
        kara = self.make_kara()
        self.assertIn("зовут Дмитрий", kara._tool_remember({"action": "list"}))
        self.assertIn("Заменила", kara._tool_remember({"action": "replace", "find": "Дмитрий", "text": "зовут Дима"}))
        self.assertIn("Убрала", kara._tool_remember({"action": "forget", "find": "Дима"}))

    def test_bad_arguments(self):
        kara = self.make_kara()
        self.assertIn("что запомнить", kara._tool_remember({"action": "add"}))
        self.assertIn("назови фрагмент", kara._tool_remember({"action": "forget"}))
        self.assertIn("на что заменить", kara._tool_remember({"action": "replace", "find": "x"}))
        self.assertIn("Не поняла действие", kara._tool_remember({"action": "забыть всё"}))

    def test_list_capabilities_tool(self):
        kara = self.make_kara()
        result = kara.run_tool("list_capabilities", {"topic": "браузер"})
        self.assertIn("Браузер Edge", result)


if __name__ == "__main__":
    unittest.main()
