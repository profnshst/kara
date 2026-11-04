"""Тесты core/memory.py: файл памяти, лимиты, секреты, правки руками.

Герметично: каталог данных подменяется на временный (tests/_kara_testbase.py),
сети и ключей не требуется.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import memory  # noqa: E402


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
        self.assertEqual(memory.MAX_MEMORY_BYTES, 16000)
        self.assertEqual(memory.MAX_FACT_CHARS, 400)
        self.assertEqual(memory.MAX_FACTS, 200)
        self.assertTrue(issubclass(memory.MemoryError, RuntimeError))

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
        self.write_memory("# Память Кары\n\n" + ("- " + "я" * 300 + "\n") * 80)
        result = memory.add("короткий факт")
        self.assertIn("Память заполнена", result)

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


if __name__ == "__main__":
    unittest.main()
