"""Секции памяти, выборочная вставка и уборка (просьба владельца 17.11.2026).

Владелец попросил три механизма — потолок на секцию, детерминированную запись и
уборку — и отдельно потребовал: «память Кары должна сохраниться». Поэтому здесь
главные проверки не про удобство, а про СОХРАННОСТЬ: разбор чужого файла,
round-trip без потерь и жёсткие отказы уборки, если она теряет формулировки.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import memory  # noqa: E402


class MemoryBase(_kara_testbase.KaraTestCase):
    def write_memory(self, text: str) -> None:
        memory.file_path().write_text(text, encoding="utf-8")

    def read_memory(self) -> str:
        return memory.file_path().read_text(encoding="utf-8")


class SectionFileTests(MemoryBase, unittest.TestCase):
    """Файл: старый формат читается, новый — понимается."""

    def test_legacy_file_without_sections_goes_to_default(self):
        self.write_memory("# Память Кары\n\n- первый факт\n- второй факт\n")
        self.assertEqual(memory.facts(), ["первый факт", "второй факт"])
        self.assertEqual(memory.sections(), {"Разное": ["первый факт", "второй факт"]})

    def test_sections_are_parsed(self):
        self.write_memory(
            "# Память Кары\n\n## Профиль\n\n- зовут Хозяин\n\n## Проекты\n\n- делает Кару\n"
        )
        self.assertEqual(
            memory.sections(),
            {"Профиль": ["зовут Хозяин"], "Проекты": ["делает Кару"]},
        )

    def test_unknown_header_falls_back_to_default(self):
        """Чужой markdown читается терпимо, как и раньше."""
        self.write_memory("# Заметки\n\n## Моё\n\n- факт один\n")
        self.assertEqual(memory.facts(), ["факт один"])

    def test_round_trip_keeps_every_fact(self):
        """Разбор -> запись -> разбор: ни один факт и ни один порядок не теряется."""
        self.write_memory(
            "# Память Кары\n\n- старый факт\n\n## Проекты\n\n- проект раз\n- проект два\n"
        )
        before = memory.sections()
        memory.add("новый факт", section="Профиль")
        after = memory.sections()
        for name, items in before.items():
            self.assertEqual(after.get(name), items, "секция «%s» изменилась" % name)
        self.assertIn("новый факт", after["Профиль"])

    def test_add_goes_to_the_named_section(self):
        memory.add("зовут Хозяин", section="Профиль")
        self.assertEqual(memory.sections(), {"Профиль": ["зовут Хозяин"]})

    def test_unknown_section_means_default(self):
        memory.add("факт", section="Куда-то")
        self.assertEqual(list(memory.sections()), ["Разное"])

    def test_empty_section_means_default(self):
        memory.add("факт")
        self.assertEqual(list(memory.sections()), ["Разное"])

    def test_file_keeps_header_and_section_markup(self):
        memory.add("зовут Хозяин", section="Профиль")
        raw = self.read_memory()
        self.assertTrue(raw.startswith("# Память Кары"))
        self.assertIn("## Профиль", raw)
        self.assertIn("\n- зовут Хозяин\n", raw)


class SectionLimitTests(MemoryBase, unittest.TestCase):
    """Потолок на КАЖДУЮ секцию — первый из трёх механизмов."""

    def fill(self, section: str, count: int = 90) -> str:
        """Заполняет секцию до отказа; возвращает последний ответ.

        90 фактов по ~270 байт — с запасом на удвоенный потолок секции (12 000).
        """
        answer = ""
        for index in range(count):
            answer = memory.add(
                "факт %d секции: %s" % (index, "слово%d " % index * 25),
                section=section,
            )
            if not answer.startswith("Запомнила"):
                return answer
        return answer

    def test_full_section_refuses_and_names_itself(self):
        answer = self.fill("Профиль")
        self.assertIn("Профиль", answer, "отказ обязан называть секцию")
        self.assertIn("заполнена", answer)

    def test_other_sections_still_accept(self):
        self.fill("Профиль")
        result = memory.add("совсем другой факт", section="Проекты")
        self.assertTrue(result.startswith("Запомнила"), result)

    def test_default_section_has_the_common_ceiling(self):
        """«Разное» — туда попадает неразобранное, потолок у него общий."""
        self.assertEqual(
            memory.SECTION_LIMITS[memory.DEFAULT_SECTION], memory.MAX_MEMORY_BYTES
        )

    def test_every_section_has_a_ceiling(self):
        for name in memory.SECTIONS:
            self.assertIn(name, memory.SECTION_LIMITS, name)
            self.assertGreater(memory.SECTION_LIMITS[name], 0, name)


class SelectTests(MemoryBase, unittest.TestCase):
    """Выборочная вставка: в промпт идёт не весь файл, а нужное."""

    def prepare(self):
        memory.add("Пользователя зовут Хозяин", section="Профиль")
        memory.add("Любит краткие ответы без воды", section="Предпочтения")
        memory.add("Работает над программой Кары", section="Проекты")
        for index in range(20):
            memory.add("Эпизод номер %d про разные дела" % index, section="Эпизоды")

    def test_profile_is_always_included(self):
        self.prepare()
        text = memory.select("сколько сейчас времени")
        self.assertIn("Хозяин", text, "профиль обязан быть всегда")

    def test_matching_fact_is_included(self):
        self.prepare()
        text = memory.select("что ты знаешь про краткие ответы?")
        self.assertIn("краткие ответы", text)

    def test_irrelevant_facts_are_dropped(self):
        self.prepare()
        text = memory.select("какая сегодня погода")
        self.assertNotIn("Эпизод номер 7", text, "двадцать эпизодов в промпт не нужны")

    def test_floor_keeps_something_for_a_strange_question(self):
        self.prepare()
        text = memory.select("абракадабра")
        self.assertTrue(text.strip(), "Кара не должна остаться совсем без памяти")
        self.assertGreaterEqual(len(text.splitlines()), memory.SELECT_FLOOR_FACTS)

    def test_memory_question_returns_everything(self):
        self.prepare()
        text = memory.select("что ты обо мне помнишь?")
        self.assertIn("Эпизод номер 19", text, "на вопрос о памяти отдаём всё")

    def test_prompt_is_much_smaller_than_the_whole_file(self):
        self.prepare()
        self.assertGreater(len(memory.load()), len(memory.select("какая погода")) * 2)

    def test_cap_is_respected(self):
        for index in range(200):
            memory.add("длинный факт %d: %s" % (index, "слово " * 60), section="Эпизоды")
        text = memory.select("факт")
        self.assertLessEqual(len(text.encode("utf-8")), memory.SELECT_MAX_BYTES)

    def test_secret_never_reaches_the_prompt(self):
        self.write_memory("# Память Кары\n\n- ключ sk-abcdefghijklmnopqrstuvwxyz012345\n")
        self.assertNotIn("sk-", memory.select("ключ"))
        self.assertNotIn("sk-", memory.load())

    def test_empty_memory_selects_nothing(self):
        self.assertEqual(memory.select("что угодно"), "")


class CompactGuardTests(MemoryBase, unittest.TestCase):
    """Уборка: третий механизм — и самая опасная операция, поэтому с проверками."""

    def test_good_compaction_is_written_and_backed_up(self):
        memory.add("Пользователя зовут Хозяин", section="Профиль")
        memory.add("Любит кофе", section="Предпочтения")
        new = "# Память Кары\n\n## Профиль\n\n- Пользователя зовут Хозяин\n"
        result = memory.replace_all(new)
        self.assertIn("уплотнена", result)
        self.assertTrue(memory.file_path().with_name("memory.md.bak").is_file())
        self.assertEqual(memory.facts(), ["Пользователя зовут Хозяин"])

    def test_empty_result_is_refused(self):
        memory.add("важный факт")
        self.assertIn("пуст", memory.replace_all(""))
        self.assertEqual(memory.facts(), ["важный факт"])

    def test_secret_in_result_is_refused(self):
        memory.add("важный факт")
        result = memory.replace_all("- ключ sk-abcdefghijklmnopqrstuvwxyz012345")
        self.assertIn("секрет", result)
        self.assertEqual(memory.facts(), ["важный факт"])

    def test_losing_half_the_facts_is_refused(self):
        for index in range(10):
            memory.add("факт номер %d про разные дела" % index)
        self.assertIn("потер", memory.replace_all("- факт номер 0 про разные дела"))
        self.assertEqual(len(memory.facts()), 10)

    def test_rewording_is_refused(self):
        """Формулировки — это и есть память: переписать их «своими словами» нельзя."""
        memory.add("Хозяин живёт в Твери и любит крепкий кофе по утрам")
        result = memory.replace_all("- совершенно другая фраза про погоду и дела")
        self.assertIn("формулировки", result)
        self.assertIn("Твери", memory.facts()[0])

    def test_merging_duplicates_is_allowed(self):
        memory.add("Любит крепкий кофе по утрам")
        memory.add("Любит крепкий кофе по утрам всегда")
        result = memory.replace_all("- Любит крепкий кофе по утрам")
        self.assertIn("уплотнена", result)
        self.assertEqual(memory.facts(), ["Любит крепкий кофе по утрам"])

    def test_stats_reports_sections_and_prompt_size(self):
        memory.add("зовут Хозяин", section="Профиль")
        memory.add("любит кофе", section="Предпочтения")
        stats = memory.stats()
        self.assertEqual(stats["facts"], 2)
        self.assertEqual(stats["sections"]["Профиль"], 1)
        self.assertGreater(stats["bytes"], 0)
        self.assertLessEqual(stats["prompt_bytes"], stats["bytes"])


class WiringTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Промпт обязан получать ВОПРОС, иначе выборка бессмысленна."""

    def test_llm_passes_the_question_to_the_provider(self):
        from core import llm as llm_mod

        seen = []
        obj = llm_mod.Llm.__new__(llm_mod.Llm)
        obj.memory_provider = lambda question="": seen.append(question) or "память"
        obj.soul_provider = None
        obj.capabilities_provider = None
        obj.speaker_provider = None
        obj.workdir_provider = None
        text = llm_mod.Llm._system_prompt(obj, "как меня зовут?")
        self.assertIn("память", text)
        self.assertEqual(seen, ["как меня зовут?"])

    def test_old_provider_without_question_still_works(self):
        from core import llm as llm_mod

        obj = llm_mod.Llm.__new__(llm_mod.Llm)
        obj.memory_provider = lambda: "старый шов"
        obj.soul_provider = None
        obj.capabilities_provider = None
        obj.speaker_provider = None
        obj.workdir_provider = None
        self.assertIn("старый шов", llm_mod.Llm._system_prompt(obj, "вопрос"))

    def test_broken_provider_does_not_break_the_prompt(self):
        from core import llm as llm_mod

        obj = llm_mod.Llm.__new__(llm_mod.Llm)
        obj.memory_provider = lambda question="": 1 / 0
        obj.soul_provider = None
        obj.capabilities_provider = None
        obj.speaker_provider = None
        obj.workdir_provider = None
        self.assertTrue(llm_mod.Llm._system_prompt(obj, "вопрос"))

    def test_remember_tool_offers_sections(self):
        from core import llm as llm_mod

        tool = [t for t in llm_mod.TOOLS if t["function"]["name"] == "remember"][0]
        section = tool["function"]["parameters"]["properties"]["section"]
        self.assertEqual(set(section["enum"]), set(memory.SECTIONS))


if __name__ == "__main__":
    unittest.main()
