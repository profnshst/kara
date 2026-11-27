"""Тесты core/memory.py: файл памяти, лимиты, секреты, правки руками.

Герметично: каталог данных подменяется на временный (tests/_kara_testbase.py),
сети и ключей не требуется. Проверяется и инструмент remember (core/main.py):
список фактов и то, что «забыть» не срабатывает без явного указания.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import main as main_mod  # noqa: E402
from core import memory  # noqa: E402


def memory_tool_host():
    """Кара без тяжёлого __init__: нужны только поля инструмента remember."""
    return main_mod.Kara.__new__(main_mod.Kara)


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


class MemoryTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    # --- вспомогательное -------------------------------------------------

    def write_memory(self, text: str, encoding: str = "utf-8") -> Path:
        target = memory.file_path()
        target.write_text(text, encoding=encoding, newline="\n")
        return target

    def read_memory(self) -> str:
        return memory.file_path().read_text(encoding="utf-8")

    def temp_files(self) -> list:
        return [p.name for p in self.data.glob("*.tmp")]

    # --- пустая память ---------------------------------------------------

    def test_missing_file_is_empty(self):
        self.assertFalse(memory.file_path().exists())
        self.assertEqual(memory.load(), "")
        self.assertEqual(memory.facts(), [])

    def test_empty_memory_describe_reports_zero(self):
        self.assertIn("0", memory.describe())
        memory.clear()
        self.assertIn("0", memory.describe())

    def test_file_path_is_inside_data_dir(self):
        self.assertUnder(memory.file_path(), self.data)

    def test_frozen_constants(self):
        self.assertEqual(memory.MAX_MEMORY_BYTES, 64000)
        self.assertEqual(memory.MAX_FACT_CHARS, 800)
        self.assertEqual(memory.MAX_FACTS, 400)
        self.assertTrue(issubclass(memory.MemoryError, RuntimeError))

    def test_limit_is_doubled(self):
        """Владелец просил вдвое больше памяти — и 18.11.2026 ещё раз вдвое.

        Файл подошёл к 80 % (25 574 из 32 000), а секция «Проекты» упёрлась в
        свой потолок на 96 % и отказывала в записи. Число фактов не трогали:
        занято 77 из 400 — упор не в нём, а в байтах.
        """
        self.assertEqual(memory.MAX_MEMORY_BYTES, 4 * 16_000)
        self.assertEqual(memory.MAX_FACTS, 2 * 200)
        self.assertEqual(memory.SELECT_MAX_BYTES, 2 * 6_000)
        self.assertEqual(memory.SECTION_LIMITS["Проекты"], 2 * 6_000)

    def test_public_api_exists(self):
        for name in (
            "load", "facts", "add", "replace", "forget", "clear",
            "describe", "looks_like_secret",
        ):
            self.assertTrue(callable(getattr(memory, name)), name)

    # --- добавление ------------------------------------------------------

    def test_add_records_fact_in_facts_and_load(self):
        result = memory.add("Пользователя зовут Дмитрий")
        self.assertTrue(result.startswith("Запомнила: "), result)
        self.assertIn("Дмитрий", result)
        self.assertEqual(memory.facts(), ["Пользователя зовут Дмитрий"])
        self.assertIn("- Пользователя зовут Дмитрий", memory.load())

    def test_file_is_human_readable_markdown(self):
        memory.add("Любит краткие ответы")
        raw = self.read_memory()
        self.assertTrue(raw.startswith("# Память Кары"))
        self.assertIn("\n- Любит краткие ответы\n", raw)

    def test_add_normalizes_whitespace_and_newlines(self):
        memory.add("  Пользователя\n\tзовут   Дмитрий  ")
        self.assertEqual(memory.facts(), ["Пользователя зовут Дмитрий"])

    def test_add_strips_bullet_marker(self):
        memory.add("- зовут Дмитрий")
        self.assertEqual(memory.facts(), ["зовут Дмитрий"])

    def test_duplicate_is_not_added(self):
        memory.add("Зовут Дмитрий")
        result = memory.add("  зовут   ДМИТРИЙ ")
        self.assertEqual(result, "Это уже записано")
        self.assertEqual(len(memory.facts()), 1)

    def test_too_long_fact_is_truncated_with_ellipsis(self):
        long_fact = "а" * (memory.MAX_FACT_CHARS + 50)
        memory.add(long_fact)
        stored = memory.facts()[0]
        self.assertEqual(len(stored), memory.MAX_FACT_CHARS)
        self.assertTrue(stored.endswith("…"))

    def test_empty_fact_is_refused(self):
        self.assertIn("нечего", memory.add("   "))
        self.assertEqual(memory.facts(), [])

    def test_non_string_fact_does_not_crash(self):
        self.assertIn("нечего", memory.add(None))
        self.assertTrue(memory.add(2026).startswith("Запомнила: 2026"))

    # --- секреты ---------------------------------------------------------

    def test_looks_like_secret_true_cases(self):
        secrets = [
            "мой ключ sk-abcdefghijklmnopqrstuvwxyz012345",
            "пароль: 123",
            "Пароль = qwerty",
            "PIN 4321",
            "api key: 7f3a9b2c1d",
            "token = abcdefghijklmnop",
            "X8f2Qp9Lm3Zx7Yt1Vb5Nc4Wd6Rk0Ha2Q",
            "-----BEGIN PRIVATE KEY-----",
        ]
        for text in secrets:
            self.assertTrue(memory.looks_like_secret(text), text)

    def test_looks_like_secret_false_cases(self):
        usual = [
            "Пользователя зовут Дмитрий",
            "Любит краткие ответы",
            "Работает над проектом Кара",
            "Пользователь часто меняет пароли на работе",
            "Любит сорт яблок Пинк Леди",
            "",
            None,
        ]
        for text in usual:
            self.assertFalse(memory.looks_like_secret(text), text)

    def test_secret_is_not_stored_and_file_unchanged(self):
        memory.add("Пользователя зовут Дмитрий")
        before = memory.file_path().read_bytes()
        for text in (
            "ключ sk-abcdefghijklmnopqrstuvwxyz012345",
            "пароль: 123",
            "PIN 4321",
            "X8f2Qp9Lm3Zx7Yt1Vb5Nc4Wd6Rk0Ha2Q",
        ):
            result = memory.add(text)
            self.assertEqual(result, "Не буду хранить ключи и пароли", text)
        self.assertEqual(memory.file_path().read_bytes(), before)
        self.assertEqual(memory.facts(), ["Пользователя зовут Дмитрий"])

    # --- лимиты ----------------------------------------------------------

    def test_fact_limit_refuses_instead_of_dropping_old(self):
        for index in range(memory.MAX_FACTS):
            result = memory.add("факт %03d" % index)
            self.assertTrue(result.startswith("Запомнила"), result)
        extra = memory.add("ещё один факт")
        self.assertIn("Память заполнена", extra)
        facts = memory.facts()
        self.assertEqual(len(facts), memory.MAX_FACTS)
        self.assertIn("факт 000", facts, "старые факты не должны вытесняться")

    def test_load_never_exceeds_byte_limit(self):
        big = "- " + "я" * 300 + "\n"
        self.write_memory("# Память Кары\n\n" + big * 80)
        text = memory.load()
        self.assertTrue(text)
        self.assertLessEqual(utf8_len(text), memory.MAX_MEMORY_BYTES)

    def test_single_huge_handwritten_line_is_cut_by_bytes(self):
        self.write_memory("# Память Кары\n\n- " + "я" * 40000 + "\n")
        text = memory.load()
        self.assertTrue(text)
        self.assertLessEqual(utf8_len(text), memory.MAX_MEMORY_BYTES)
        self.assertEqual(memory.load(), memory.load(), "обрезка должна быть стабильной")

    def test_add_refuses_when_file_already_too_big(self):
        # Строк берём от самого потолка, а не «на глаз»: иначе тест устаревает
        # при каждом удвоении лимита (18.11.2026 так и случилось).
        line = "- " + "я" * 300 + "\n"
        count = memory.MAX_MEMORY_BYTES // len(line.encode("utf-8")) + 5
        self.write_memory("# Память Кары\n\n" + line * count)
        result = memory.add("короткий факт")
        self.assertIn("Память заполнена", result)

    # --- потолок памяти (удвоен 18.11.2026) -------------------------------

    def test_twenty_kilobytes_fit(self):
        """20 000 байт памяти помещаются целиком."""
        fact = "я" * memory.MAX_FACT_CHARS
        for index in range(25):
            result = memory.add("%d %s" % (index, fact))
            self.assertTrue(result.startswith("Запомнила"), result)
        size = utf8_len(self.read_memory())
        self.assertGreater(size, 20_000, "память должна перешагнуть прежние 16 000")
        self.assertLessEqual(size, memory.MAX_MEMORY_BYTES)
        self.assertEqual(len(memory.facts()), 25)

    def test_overflow_is_refused_with_human_text(self):
        """Переполнение названо по-русски — и число берём из самого лимита."""
        fact = "я" * memory.MAX_FACT_CHARS
        result = ""
        for index in range(120):
            result = memory.add("%d %s" % (index, fact))
            if not result.startswith("Запомнила"):
                break
        self.assertIn("Память заполнена", result)
        self.assertIn(memory._ru(memory.MAX_MEMORY_BYTES), result, "лимит назван по-русски")
        self.assertIn("забыть", result.lower())
        self.assertIn("forget", result)
        self.assertIn("Старые факты не тронуты", result)
        for technical in ("WinError", "Traceback", "Exception", "OSError"):
            self.assertNotIn(technical, result)
        self.assertLessEqual(utf8_len(self.read_memory()), memory.MAX_MEMORY_BYTES)
        self.assertGreater(len(memory.facts()), 1, "старые факты должны остаться")

    def test_refusal_keeps_everything_already_written(self):
        fact = "я" * memory.MAX_FACT_CHARS
        accepted = 0
        for index in range(120):
            if not memory.add("%d %s" % (index, fact)).startswith("Запомнила"):
                break
            accepted += 1
        before = self.read_memory()
        result = memory.add("я" * memory.MAX_FACT_CHARS)
        self.assertIn("Память заполнена", result)
        self.assertEqual(self.read_memory(), before, "отказ не должен менять файл")
        self.assertEqual(len(memory.facts()), accepted)

    def test_fact_limit_has_its_own_human_text(self):
        with mock.patch.object(memory, "MAX_FACTS", 3):
            for index in range(3):
                memory.add("короткий факт %d" % index)
            result = memory.add("четвёртый факт")
        self.assertIn("Память заполнена", result)
        self.assertIn("3 факта", result, "потолок назван по-русски")
        self.assertIn("forget", result)
        self.assertNotIn("байт", result, "про байты в этой ветке речи нет")
        for technical in ("WinError", "Traceback", "Exception"):
            self.assertNotIn(technical, result)
        self.assertEqual(len(memory.facts()), 3)

    def test_facts_word_is_russian(self):
        self.assertEqual(memory._facts_word(1), "факт")
        self.assertEqual(memory._facts_word(2), "факта")
        self.assertEqual(memory._facts_word(5), "фактов")
        self.assertEqual(memory._facts_word(11), "фактов")
        self.assertEqual(memory._facts_word(21), "факт")
        self.assertEqual(memory._facts_word(400), "фактов")

    def test_old_memory_bigger_than_sixteen_kb_is_now_fully_usable(self):
        """Память неприкосновенна: старое содержимое не режется и не теряется."""
        lines = ["# Память Кары", "", "старая строка без маркера"]
        lines += ["- Факт %03d: %s" % (index, "я" * 60) for index in range(150)]
        self.write_memory("\n".join(lines) + "\n")
        before = memory.file_path().read_bytes()
        size = utf8_len(before.decode("utf-8"))
        self.assertGreater(size, 16_000, "случай «старый файл больше прежнего лимита»")
        self.assertLess(size, memory.MAX_MEMORY_BYTES)
        old_facts = memory.facts()
        self.assertEqual(len(old_facts), 151)
        # Чтение ничего не переписывает: файл остаётся байт в байт.
        text = memory.load()
        self.assertGreater(utf8_len(text), 16_000, "в промпт уходит вся память")
        self.assertLessEqual(utf8_len(text), memory.MAX_MEMORY_BYTES)
        self.assertIn("Факт 149", text, "последний старый факт не должен теряться")
        memory.describe()
        self.assertEqual(memory.file_path().read_bytes(), before, "чтение записало файл")
        # Дозапись нового факта сохраняет все прежние факты.
        result = memory.add("Новый факт после повышения лимита")
        self.assertTrue(result.startswith("Запомнила"), result)
        self.assertEqual(
            memory.facts(), old_facts + ["Новый факт после повышения лимита"]
        )
        after = self.read_memory()
        for fact in old_facts:
            self.assertIn("- " + fact, after, "прежний факт потерян")

    def test_load_uses_the_same_limit_as_write(self):
        """Лимит промпта и лимит записи — одно число (иначе память резалась бы раньше)."""
        fact = "- " + "я" * 100
        self.write_memory("# Память Кары\n\n" + (fact + "\n") * 200)
        text = memory.load()
        self.assertGreater(utf8_len(text), 16_000, "промпт не должен резать на прежних 16 000")
        self.assertLessEqual(utf8_len(text), memory.MAX_MEMORY_BYTES)

    def test_load_does_not_rewrite_the_file(self):
        self.write_memory("# Память Кары\r\n\r\n- Зовут Дмитрий\r\n- Любит кофе\r\n")
        before = memory.file_path().read_bytes()
        memory.load()
        memory.facts()
        memory.describe()
        self.assertEqual(memory.file_path().read_bytes(), before, "чтение не должно писать файл")

    def test_handwritten_long_fact_is_truncated_only_in_prompt(self):
        self.write_memory("# Память Кары\n\n- " + "х" * 1000 + "\n")
        self.assertEqual(len(memory.facts()[0]), 1000, "в файле — как написал пользователь")
        self.assertLessEqual(
            len(memory.load()), memory.MAX_FACT_CHARS + 2, "в промпт факт идёт обрезанным"
        )

    # --- замена и забывание ----------------------------------------------

    def test_replace_by_fragment_case_insensitive(self):
        memory.add("Пользователя зовут Дмитрий")
        memory.add("Любит кофе")
        result = memory.replace("дмитрий", "Пользователя зовут Дима")
        self.assertTrue(result.startswith("Заменила: "), result)
        self.assertEqual(memory.facts(), ["Пользователя зовут Дима", "Любит кофе"])

    def test_replace_not_found_changes_nothing(self):
        memory.add("Любит кофе")
        before = memory.file_path().read_bytes()
        result = memory.replace("телепортация", "что-то другое")
        self.assertIn("Не нашла", result)
        self.assertEqual(memory.file_path().read_bytes(), before)

    def test_replace_bad_arguments(self):
        memory.add("Любит кофе")
        self.assertIn("какой факт заменить", memory.replace("", "новое"))
        self.assertIn("нечего", memory.replace("кофе", "   "))
        self.assertEqual(memory.facts(), ["Любит кофе"])

    def test_replace_with_secret_is_refused(self):
        memory.add("Пользователя зовут Дмитрий")
        result = memory.replace("Дмитрий", "пароль: 123")
        self.assertEqual(result, "Не буду хранить ключи и пароли")
        self.assertEqual(memory.facts(), ["Пользователя зовут Дмитрий"])

    def test_replace_to_duplicate_of_other_fact_is_refused(self):
        memory.add("Любит кофе")
        memory.add("Любит чай")
        result = memory.replace("кофе", "Любит чай")
        self.assertEqual(result, "Это уже записано")
        self.assertEqual(memory.facts(), ["Любит кофе", "Любит чай"])

    def test_forget_removes_all_matching(self):
        memory.add("Проект «Кара» — сроки")
        memory.add("Проект «Кара» — стек")
        memory.add("Любит кофе")
        result = memory.forget("проект «кара»")
        self.assertEqual(result, "Забыла фактов: 2")
        self.assertEqual(memory.facts(), ["Любит кофе"])

    def test_forget_not_found_changes_nothing(self):
        memory.add("Любит кофе")
        before = memory.file_path().read_bytes()
        self.assertIn("Не нашла", memory.forget("телепортация"))
        self.assertEqual(memory.file_path().read_bytes(), before)

    def test_forget_empty_fragment_does_not_wipe_memory(self):
        memory.add("Любит кофе")
        memory.add("Зовут Дмитрий")
        self.assertIn("что забыть", memory.forget("   "))
        self.assertEqual(len(memory.facts()), 2, "пустой фрагмент не должен стирать всё")

    def test_clear_empties_file_and_facts(self):
        memory.add("Любит кофе")
        memory.add("Зовут Дмитрий")
        memory.clear()
        self.assertEqual(memory.facts(), [])
        self.assertEqual(memory.load(), "")
        self.assertIn("0", memory.describe())
        self.assertTrue(memory.file_path().exists(), "файл остаётся, чтобы его можно было править")
        self.assertTrue(self.read_memory().startswith("# Память Кары"))

    # --- запись и устойчивость -------------------------------------------

    def test_write_is_atomic_utf8_without_bom_and_lf(self):
        memory.add("Любит кофе")
        data = memory.file_path().read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"), "BOM не нужен")
        self.assertNotIn(b"\r\n", data, "перевод строки не зависит от платформы")
        self.assertTrue(data.endswith(b"\n"))
        data.decode("utf-8")

    def test_no_temp_files_left_after_writes(self):
        memory.add("Любит кофе")
        memory.replace("кофе", "Любит чай")
        memory.forget("чай")
        memory.clear()
        memory.add("Зовут Дмитрий")
        self.assertEqual(self.temp_files(), [], "недописанные .tmp не должны копиться")

    def test_write_failure_raises_memory_error_and_cleans_temp(self):
        with mock.patch.object(os, "replace", side_effect=OSError("диск отвалился")):
            with self.assertRaises(memory.MemoryError):
                memory.add("Любит кофе")
        self.assertEqual(self.temp_files(), [])

    def test_broken_binary_file_does_not_break_read(self):
        memory.file_path().write_bytes(b"\xff\xfe\x00\x01binary\x80\x81")
        self.assertIsInstance(memory.facts(), list)
        self.assertIsInstance(memory.load(), str)

    def test_directory_instead_of_file_does_not_break_read(self):
        memory.file_path().mkdir()
        self.assertEqual(memory.facts(), [])
        self.assertEqual(memory.load(), "")

    def test_cp1251_file_is_decoded(self):
        self.write_memory("# Память Кары\n\n- Пользователя зовут Дмитрий\n", encoding="cp1251")
        self.assertEqual(memory.facts(), ["Пользователя зовут Дмитрий"])

    def test_foreign_markdown_is_parsed_leniently(self):
        self.write_memory(
            "# Мои заметки\n"
            "\n"
            "## Раздел\n"
            "---\n"
            "* первый\n"
            "1. второй\n"
            "\n"
            "обычная строка\n"
        )
        self.assertEqual(memory.facts(), ["первый", "второй", "обычная строка"])
        self.assertNotIn("#", memory.load())

    def test_manual_edit_is_picked_up_and_kept_on_next_write(self):
        self.write_memory("# Память Кары\n\n- Зовут Дмитрий\n")
        self.assertEqual(memory.facts(), ["Зовут Дмитрий"])
        memory.add("Любит кофе")
        self.assertIn("- Зовут Дмитрий", self.read_memory())
        self.assertEqual(memory.facts(), ["Зовут Дмитрий", "Любит кофе"])

    def test_secret_line_written_by_hand_is_not_sent_to_prompt(self):
        self.write_memory(
            "# Память Кары\n\n- Зовут Дмитрий\n- ключ sk-abcdefghijklmnopqrstuvwxyz012345\n"
        )
        self.assertNotIn("sk-", memory.load(), "секрет из правленого файла в промпт не идёт")
        self.assertEqual(len(memory.facts()), 2, "и не пропадает из файла")

    # --- describe и логи --------------------------------------------------

    def test_describe_counts_facts_and_time(self):
        memory.add("Зовут Дмитрий")
        memory.add("Любит кофе")
        text = memory.describe()
        self.assertIn("Фактов: 2 из %d" % memory.MAX_FACTS, text)
        self.assertIn("Обновлено:", text)

    def test_content_never_reaches_log(self):
        with self.assertLogs("kara.memory", level="INFO") as logs:
            memory.add("Пользователя зовут Дмитрий")
            memory.add("ключ sk-abcdefghijklmnopqrstuvwxyz012345")
            memory.forget("Дмитрий")
            memory.clear()
        messages = " ".join(record.getMessage() for record in logs.records)
        self.assertNotIn("Дмитрий", messages)
        self.assertNotIn("sk-", messages)
        self.assertIn("факт добавлен", messages)

    def test_describe_does_not_log_content(self):
        memory.add("Секретное увлечение — астрономия")
        with self.assertNoLogs("kara.memory", level="DEBUG"):
            memory.describe()


class RememberToolTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Инструмент remember: список не обрезается молча, forget не срабатывает сам."""

    def make_kara(self):
        kara = memory_tool_host()
        kara._memory_module = lambda: memory
        kara._notes = []
        kara._note_to_gui = lambda text: kara._notes.append(text)
        return kara

    # --- список ----------------------------------------------------------

    def test_list_shows_first_hundred_with_honest_tail(self):
        for index in range(120):
            memory.add("факт %03d" % index)
        result = self.make_kara()._tool_remember({"action": "list"})
        self.assertEqual(result.count("\n- "), main_mod.MEMORY_LIST_LIMIT)
        self.assertIn("- факт 000", result)
        self.assertIn("- факт 099", result)
        self.assertNotIn("факт 119", result)
        self.assertIn(
            "…показаны первые %d из 120" % main_mod.MEMORY_LIST_LIMIT, result
        )

    def test_list_without_truncation_has_no_tail(self):
        memory.add("Зовут Дмитрий")
        memory.add("Любит кофе")
        result = self.make_kara()._tool_remember({"action": "list"})
        self.assertIn("- Зовут Дмитрий", result)
        self.assertNotIn("показаны первые", result)

    def test_list_of_empty_memory(self):
        result = self.make_kara()._tool_remember({"action": "list"})
        self.assertIn("ничего важного", result)

    # --- забывание только по явному указанию ------------------------------

    def test_forget_without_find_does_not_touch_memory(self):
        memory.add("Зовут Дмитрий")
        memory.add("Любит кофе")
        before = memory.file_path().read_bytes()
        kara = self.make_kara()
        result = kara._tool_remember({"action": "forget"})
        self.assertIn("назови фрагмент", result)
        self.assertEqual(memory.file_path().read_bytes(), before, "память изменилась без указания")
        self.assertEqual(len(memory.facts()), 2)
        self.assertEqual(kara._notes, [], "об удалении не сообщаем, его не было")

    def test_forget_with_blank_find_does_not_touch_memory(self):
        memory.add("Зовут Дмитрий")
        before = memory.file_path().read_bytes()
        for blank in ("   ", "", None):
            with self.subTest(blank=blank):
                result = self.make_kara()._tool_remember({"action": "forget", "find": blank})
                self.assertIn("назови фрагмент", result)
        self.assertEqual(memory.file_path().read_bytes(), before)
        self.assertEqual(memory.facts(), ["Зовут Дмитрий"])

    def test_forget_with_find_removes_only_matching(self):
        memory.add("Любит кофе")
        memory.add("Зовут Дмитрий")
        result = self.make_kara()._tool_remember({"action": "forget", "find": "кофе"})
        self.assertIn("Забыла фактов: 1", result)
        self.assertEqual(memory.facts(), ["Зовут Дмитрий"])

    def test_replace_without_find_does_not_touch_memory(self):
        memory.add("Зовут Дмитрий")
        before = memory.file_path().read_bytes()
        result = self.make_kara()._tool_remember(
            {"action": "replace", "text": "Пользователя зовут Дима"}
        )
        self.assertIn("назови фрагмент", result)
        self.assertEqual(memory.file_path().read_bytes(), before)

    def test_memory_module_does_not_forget_empty_fragment(self):
        memory.add("Любит кофе")
        before = memory.file_path().read_bytes()
        for blank in ("", "   ", None):
            with self.subTest(blank=blank):
                self.assertIn("что забыть", memory.forget(blank))
        self.assertEqual(memory.file_path().read_bytes(), before)

    # --- заполнение: модель получает подсказку ---------------------------

    def test_add_when_full_returns_advice_for_the_model(self):
        memory.add("Зовут Дмитрий")
        kara = self.make_kara()
        used = len(memory.file_path().read_bytes())
        with mock.patch.object(memory, "MAX_MEMORY_BYTES", used):
            result = kara._tool_remember({"action": "add", "text": "новый факт"})
        self.assertIn("Память заполнена", result)
        self.assertIn("Скажи человеку, что можно забыть", result)
        self.assertIn("forget", result)
        self.assertEqual(memory.facts(), ["Зовут Дмитрий"], "факт не должен записаться")
        self.assertEqual(kara._notes, [], "в окно не должно уйти «Запомнила»")

    def test_add_when_full_fact_limit(self):
        kara = self.make_kara()
        with mock.patch.object(memory, "MAX_FACTS", 1):
            memory.add("первый факт")
            result = kara._tool_remember({"action": "add", "text": "второй факт"})
        self.assertIn("Память заполнена", result)
        self.assertIn("Скажи человеку, что можно забыть", result)
        self.assertEqual(memory.facts(), ["первый факт"])


class MemoryDurabilityTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Запись памяти: fsync до replace, копия атомарна и в двух поколениях.

    Находки аудита 27.11.2026: (1) memory.md.tmp заменялся без fsync — после
    сбоя питания поверх памяти мог встать пустой/обрезанный файл; (2) копия
    писалась через write_bytes и хранилась в одном поколении — обрезанный .bak
    выглядел рабочим, а прежнюю копию уже затирало.
    """

    def memory_path(self):
        return memory.file_path()

    def write_memory(self, text: str):
        self.memory_path().write_text(text, encoding="utf-8", newline="\n")

    def read_memory(self) -> str:
        return self.memory_path().read_text(encoding="utf-8")

    def test_fsync_is_called_before_replace(self):
        memory.add("Первый факт")
        with mock.patch.object(os, "fsync") as fsync_mock:
            memory.add("Второй факт")
        self.assertTrue(fsync_mock.called, "fsync не вызывается перед os.replace")

    def test_failed_replace_keeps_previous_memory_intact(self):
        memory.add("Первый факт")
        before = self.memory_path().read_bytes()
        with mock.patch.object(os, "replace", side_effect=OSError("диск отвалился")):
            with self.assertRaises(memory.MemoryError):
                memory.add("Второй факт")
        self.assertNotEqual(before, b"", "память была пустой ещё до сбоя")
        self.assertEqual(self.memory_path().read_bytes(), before, "память испорчена")
        self.assertEqual(memory.facts(), ["Первый факт"])

    def test_failed_fsync_keeps_previous_memory_intact(self):
        memory.add("Первый факт")
        before = self.memory_path().read_bytes()
        with mock.patch.object(os, "fsync", side_effect=OSError("сбой записи")):
            with self.assertRaises(memory.MemoryError):
                memory.add("Второй факт")
        self.assertEqual(self.memory_path().read_bytes(), before)
        self.assertEqual(memory.facts(), ["Первый факт"])

    def test_backup_keeps_two_generations(self):
        self.write_memory("# Память\n\n- ВЕРСИЯ 1\n")
        first = memory.backup()
        self.assertTrue(first.endswith("memory.md.bak"), first)
        self.assertIn("ВЕРСИЯ 1", Path(first).read_text(encoding="utf-8"))

        self.write_memory("# Память\n\n- ВЕРСИЯ 2\n")
        memory.backup()
        older = Path(first + ".1")
        self.assertTrue(older.exists(), "предыдущее поколение копии не сохранено")
        self.assertIn("ВЕРСИЯ 1", older.read_text(encoding="utf-8"))
        self.assertIn("ВЕРСИЯ 2", Path(first).read_text(encoding="utf-8"))

        self.write_memory("# Память\n\n- ВЕРСИЯ 3\n")
        memory.backup()
        self.assertIn("ВЕРСИЯ 3", Path(first).read_text(encoding="utf-8"))
        self.assertIn("ВЕРСИЯ 2", older.read_text(encoding="utf-8"))
        self.assertNotIn("ВЕРСИЯ 1", older.read_text(encoding="utf-8"),
                         "должны храниться только два поколения")

    def test_backup_failure_leaves_previous_copy_whole(self):
        self.write_memory("# Память\n\n- ВЕРСИЯ 1\n")
        good = memory.backup()
        self.write_memory("# Память\n\n- ВЕРСИЯ 2\n")
        with mock.patch.object(os, "replace", side_effect=OSError("диск отвалился")):
            self.assertEqual(memory.backup(), "", "сбой должен вернуть пусто")
        text = Path(good).read_text(encoding="utf-8")
        self.assertIn("ВЕРСИЯ 1", text, "прежняя копия испорчена")
        self.assertNotIn("ВЕРСИЯ 2", text)

    def test_backup_leaves_no_temp_files(self):
        self.write_memory("# Память\n\n- Факт\n")
        memory.backup()
        leftovers = [p.name for p in self.data.glob("*.tmp")]
        self.assertEqual(leftovers, [], "временный файл копии остался")

    def test_backup_of_empty_memory_returns_empty(self):
        self.assertFalse(self.memory_path().exists())
        self.assertEqual(memory.backup(), "")


if __name__ == "__main__":
    unittest.main()
