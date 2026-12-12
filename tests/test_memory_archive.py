"""Тесты архива памяти: суточные копии, индекс, «вспомнить» по прошлым копиям.

Зачем отдельный файл: архив — новая часть долгой памяти (просьба владельца
21.11.2026). Копии делаются не чаще раза в день, в промпт НЕ идут и нужны
только для remember action=recall. Здесь проверяются края, на которых архив
ломается молча:

* суточная логика (отпечаток и дата, force, две копии в одну секунду);
* битый индекс и сбой записи индекса (копия не должна остаться сиротой);
* папка архива, занятая файлом (mkdir падает — память не меняется);
* «вспомнить»: deep=True, deep=False при пустой и непустой текущей памяти,
  отсутствие повторов и удалённый файл копии;
* интеграция с Карой: maybe_snapshot_memory и _tool_remember.

Герметично: подмена путей и времени, реальные файлы только во временной папке.
"""

import hashlib
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (до core.*: уводит DATA_DIR во временную папку)

from core import main as main_mod  # noqa: E402
from core import memory  # noqa: E402


class FrozenTime:
    """Подмена модуля time: суточная логика архива проверяется без ожидания.

    snapshot() берёт дату и метку времени через time.strftime, поэтому подмены
    одной этой функции достаточно. Остальные атрибуты (localtime, monotonic)
    делегируются настоящему модулю — describe() и замеры продолжают работать.
    """

    def __init__(self, day: str = "2026-11-22", clock: str = "09:00:00"):
        self.day = day
        self.clock = clock

    def strftime(self, fmt, *args):
        if args:
            return time.strftime(fmt, *args)
        if fmt == "%Y-%m-%d":
            return self.day
        if fmt == "%H:%M:%S":
            return self.clock
        if fmt == "%Y-%m-%d-%H%M%S":
            return "%s-%s" % (self.day, self.clock.replace(":", ""))
        return time.strftime(fmt)

    def __getattr__(self, name):
        return getattr(time, name)


class ArchiveTestCase(_kara_testbase.KaraTestCase):
    """Общая обвязка: архив, индекс, подмена времени."""

    def setUp(self):
        super().setUp()
        self.arch = memory.archive_dir()

    # --- вспомогательное ---------------------------------------------------

    def freeze(self, day: str = "2026-11-22", clock: str = "09:00:00") -> FrozenTime:
        """Заморозить время в memory и main (у них свои импорты time)."""
        frozen = FrozenTime(day, clock)
        for module in (memory, main_mod):
            patcher = mock.patch.object(module, "time", frozen)
            patcher.start()
            self.addCleanup(patcher.stop)
        return frozen

    def copy_files(self) -> list:
        return sorted(path.name for path in self.arch.glob("memory-*.md"))

    def index_path(self) -> Path:
        return self.arch / memory.ARCHIVE_INDEX_NAME

    def index_rows(self) -> list:
        if not self.index_path().exists():
            return []
        return json.loads(self.index_path().read_text(encoding="utf-8"))

    def make_kara(self):
        """Кара без полной инициализации: нужен только модуль памяти."""
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._memory_module = lambda: memory
        kara._notes = []
        kara._note_to_gui = kara._notes.append
        return kara


class ArchiveSnapshotTests(ArchiveTestCase, unittest.TestCase):
    """Копия делается раз в день и только при изменении памяти."""

    def test_empty_file_makes_no_copy(self):
        memory.file_path().write_bytes(b"")
        self.assertEqual(memory.snapshot(), "")
        self.assertFalse(self.arch.exists(), "папка архива не нужна без памяти")

    def test_snapshot_saves_copy_and_index(self):
        memory.add("Марина ходит в бассейн")
        memory.add("Любит кофе")
        result = memory.snapshot()
        self.assertIn("Копия памяти сохранена", result)
        self.assertIn("(2 факта)", result)
        self.assertEqual(len(self.copy_files()), 1)
        self.assertEqual(len(self.index_rows()), 1)

    def test_copy_is_byte_identical_to_memory_file(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot()
        name = self.copy_files()[0]
        saved = (self.arch / name).read_bytes()
        self.assertEqual(saved, memory.file_path().read_bytes())

    def test_snapshot_does_not_change_memory(self):
        memory.add("Марина ходит в бассейн")
        before = memory.file_path().read_bytes()
        memory.snapshot()
        self.assertEqual(memory.file_path().read_bytes(), before)

    def test_second_copy_same_day_same_digest_is_skipped(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        self.assertNotEqual(memory.snapshot(), "")
        frozen.clock = "18:00:00"
        self.assertEqual(memory.snapshot(), "", "отпечаток тот же — копия не нужна")
        self.assertEqual(len(self.copy_files()), 1)
        self.assertEqual(len(self.index_rows()), 1)

    def test_second_copy_same_day_changed_memory_is_skipped(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        memory.snapshot()
        frozen.clock = "18:00:00"
        memory.add("Любит кофе")
        self.assertEqual(memory.snapshot(), "", "сегодня копия уже была")
        self.assertEqual(len(self.copy_files()), 1)

    def test_next_day_copies_changed_memory(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        memory.snapshot()
        frozen.day = "2026-11-23"
        frozen.clock = "08:00:00"
        memory.add("Любит кофе")
        self.assertNotEqual(memory.snapshot(), "")
        self.assertEqual(len(self.copy_files()), 2)
        rows = self.index_rows()
        self.assertEqual([row["date"] for row in rows], ["2026-11-22", "2026-11-23"])

    def test_next_day_unchanged_memory_is_not_copied(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        memory.snapshot()
        frozen.day = "2026-11-23"
        self.assertEqual(memory.snapshot(), "", "память не изменилась — копия лишняя")
        self.assertEqual(len(self.copy_files()), 1)

    def test_force_copies_even_same_day(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        memory.snapshot()
        frozen.clock = "12:00:00"
        self.assertNotEqual(memory.snapshot(force=True), "")
        self.assertEqual(len(self.copy_files()), 2)

    def test_force_twice_in_same_second_does_not_overwrite(self):
        self.freeze()
        memory.add("Марина ходит в бассейн")
        first = memory.snapshot(force=True)
        second = memory.snapshot(force=True)
        self.assertNotEqual(first, "")
        self.assertNotEqual(second, "")
        self.assertEqual(len(self.copy_files()), 2, "вторая копия не затёрла первую")
        self.assertIn("memory-2026-11-22-090000.md", self.copy_files())
        self.assertIn("memory-2026-11-22-090000-2.md", self.copy_files())

    def test_reason_is_recorded(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot()
        self.assertEqual(self.index_rows()[-1]["reason"], "daily")
        memory.snapshot(force=True, reason="before-compaction")
        self.assertEqual(self.index_rows()[-1]["reason"], "before-compaction")

    def test_index_records_bytes_and_facts(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        memory.add("Любит кофе")
        memory.snapshot()
        row = self.index_rows()[-1]
        raw = memory.file_path().read_bytes()
        self.assertEqual(row["bytes"], len(raw))
        self.assertEqual(row["facts"], 2)
        self.assertEqual(row["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(row["date"], frozen.day)
        self.assertEqual(row["time"], frozen.clock)
        self.assertIn(row["file"], self.copy_files())

    def test_no_temp_files_left_in_archive(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot()
        self.assertEqual(list(self.arch.glob("*.tmp")), [])
        self.assertEqual(list(self.data.glob("*.tmp")), [])

    def test_index_file_lives_in_data_dir_with_expected_fields(self):
        """Индекс — обычный JSON в папке данных: его можно прочитать и разобрать."""
        frozen = self.freeze()
        memory.add("Зовут Дмитрий")
        memory.snapshot()
        path = self.data / memory.ARCHIVE_DIR_NAME / memory.ARCHIVE_INDEX_NAME
        self.assertTrue(path.is_file(), "индекс лежит в папке данных, а не рядом с памятью")
        rows = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        for key in ("date", "time", "file", "bytes", "facts", "sha256", "reason"):
            self.assertIn(key, row, "поле %s в индексе" % key)
        raw = memory.file_path().read_bytes()
        self.assertEqual(row["date"], frozen.day)
        self.assertEqual(row["time"], frozen.clock)
        self.assertEqual(row["reason"], "daily")
        self.assertEqual(row["facts"], 1)
        self.assertEqual(row["bytes"], len(raw))
        self.assertEqual(row["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(row["file"], self.copy_files()[0])


class ArchiveFailureTests(ArchiveTestCase, unittest.TestCase):
    """Сбои архива не должны менять память и оставлять мусор."""

    def test_broken_index_is_ignored(self):
        self.arch.mkdir(parents=True)
        self.index_path().write_text("это не json", encoding="utf-8")
        memory.add("Марина ходит в бассейн")
        self.assertNotEqual(memory.snapshot(), "")
        self.assertEqual(len(memory.archive_list()), 1, "битый индекс заменён новым")

    def test_index_not_a_list_is_ignored(self):
        self.arch.mkdir(parents=True)
        self.index_path().write_text("{}", encoding="utf-8")
        memory.add("Марина ходит в бассейн")
        self.assertNotEqual(memory.snapshot(), "")
        self.assertEqual(len(memory.archive_list()), 1)

    def test_index_write_failure_leaves_no_orphan_copy(self):
        memory.add("Марина ходит в бассейн")
        before = memory.file_path().read_bytes()
        with mock.patch.object(
            memory, "_write_archive_index", side_effect=OSError("нет места")
        ):
            with self.assertLogs("kara.memory", level="WARNING") as logs:
                result = memory.snapshot()
        self.assertEqual(result, "")
        self.assertIn("индекс не записан", "\n".join(logs.output))
        self.assertEqual(self.copy_files(), [], "копия без индекса — сирота")
        self.assertFalse(self.index_path().exists())
        self.assertEqual(memory.file_path().read_bytes(), before, "память не тронута")

    def test_archive_dir_occupied_by_file(self):
        memory.add("Марина ходит в бассейн")
        before = memory.file_path().read_bytes()
        self.arch.write_bytes("не папка".encode("utf-8"))
        with self.assertLogs("kara.memory", level="WARNING") as logs:
            result = memory.snapshot()
        self.assertEqual(result, "")
        self.assertIn("копия не создана", "\n".join(logs.output))
        self.assertTrue(self.arch.is_file(), "чужой файл не удалён")
        self.assertEqual(memory.file_path().read_bytes(), before, "память не тронута")
        self.assertFalse(memory.archive_list(), "индекс не должен появиться")

    def test_missing_archive_file_is_skipped_by_recall(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot(force=True)
        name = self.copy_files()[0]
        (self.arch / name).unlink()
        memory.forget("бассейн")
        result = memory.recall("бассейн")
        self.assertIn("ни в памяти, ни в её копиях", result)


class ArchivePruneTests(ArchiveTestCase, unittest.TestCase):
    """Старые копии удаляются по ARCHIVE_KEEP, но не роняют вызов."""

    def test_prune_keeps_last_copies(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        with mock.patch.object(memory, "ARCHIVE_KEEP", 2):
            for clock in ("09:00:00", "09:01:00", "09:02:00"):
                frozen.clock = clock
                memory.snapshot(force=True)
        self.assertEqual(len(self.copy_files()), 2)
        self.assertEqual(len(self.index_rows()), 2)
        self.assertNotIn("memory-2026-11-22-090000.md", self.copy_files())

    def test_prune_tolerates_missing_file(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        with mock.patch.object(memory, "ARCHIVE_KEEP", 1):
            frozen.clock = "09:00:00"
            memory.snapshot(force=True)
            frozen.clock = "09:01:00"
            memory.snapshot(force=True)
            (self.arch / "memory-2026-11-22-090100.md").unlink()
            frozen.clock = "09:02:00"
            self.assertNotEqual(memory.snapshot(force=True), "")
        self.assertEqual(len(self.index_rows()), 1)
        self.assertEqual(len(self.copy_files()), 1)


class ArchiveNotInPromptTests(ArchiveTestCase, unittest.TestCase):
    """Копии — отдельные файлы и в подсказку модели не попадают."""

    def test_archive_is_not_in_prompt(self):
        memory.add("Зовут Дмитрий")
        memory.snapshot(force=True)
        memory.clear()
        self.assertEqual(memory.load(), "")
        self.assertEqual(memory.facts(), [])
        self.assertNotIn("Дмитрий", memory.raw_text())
        self.assertEqual(len(memory.archive_list()), 1, "копия на месте")

    def test_archive_is_not_in_select(self):
        memory.add("Зовут Дмитрий")
        memory.snapshot(force=True)
        memory.clear()
        self.assertEqual(memory.select("Дмитрий"), "")
        self.assertEqual(memory.select(""), "")

    def test_archive_files_are_separate_from_memory_file(self):
        memory.add("Зовут Дмитрий")
        memory.snapshot()
        self.assertEqual(memory.file_path().parent, self.data)
        self.assertEqual(self.arch, self.data / memory.ARCHIVE_DIR_NAME)
        self.assertNotIn(memory.file_path(), list(self.arch.glob("*")))


class ArchiveStatsTests(ArchiveTestCase, unittest.TestCase):
    """Сводка архива — человеческим языком и по-русски."""

    def test_stats_empty(self):
        self.assertEqual(memory.archive_stats(), "Архив памяти пуст.")

    def test_stats_single_copy_word(self):
        frozen = self.freeze()
        memory.add("Зовут Дмитрий")
        memory.snapshot()
        text = memory.archive_stats()
        self.assertIn("1 копия", text)
        self.assertIn(frozen.day, text)

    def test_stats_counts_copies(self):
        frozen = self.freeze()
        memory.add("Зовут Дмитрий")
        memory.snapshot()
        frozen.day = "2026-11-23"
        memory.add("Любит кофе")
        memory.snapshot()
        text = memory.archive_stats()
        self.assertIn("2 копии", text)
        self.assertIn("с 2026-11-22 по 2026-11-23", text)


class RecallTests(ArchiveTestCase, unittest.TestCase):
    """«Вспомнить»: текущая память всегда, архив — по запросу или если пусто."""

    def test_recall_needs_words(self):
        for query in ("", "   ", "что где"):
            with self.subTest(query=query):
                self.assertIn("назовите слова", memory.recall(query))

    def test_recall_finds_current_fact(self):
        memory.add("Марина ходит в бассейн")
        result = memory.recall("бассейн")
        self.assertIn("В текущей памяти:", result)
        self.assertIn("Марина ходит в бассейн", result)
        self.assertNotIn("прошлых копиях", result)

    def test_recall_word_forms(self):
        memory.add("Марина ходит в бассейн")
        self.assertIn("бассейн", memory.recall("Марину"), "формы одного слова")

    def test_recall_without_hits_and_archive(self):
        memory.add("Марина ходит в бассейн")
        self.assertIn("ни в памяти, ни в её копиях", memory.recall("самолёт"))

    def test_recall_searches_archive_when_current_empty(self):
        frozen = self.freeze()
        memory.add("Марина ходит в бассейн")
        memory.snapshot(force=True)
        memory.forget("бассейн")
        result = memory.recall("бассейн")
        self.assertIn("В прошлых копиях памяти:", result)
        self.assertIn("Марина ходит в бассейн", result)
        self.assertIn("[%s]" % frozen.day, result, "у копии есть дата")

    def test_recall_deep_skips_archive_when_current_has_hits(self):
        memory.add("Марина ходит в бассейн")
        memory.add("Марина любит кофе")
        memory.snapshot(force=True)
        memory.forget("бассейн")
        result = memory.recall("Марина")
        self.assertIn("В текущей памяти:", result)
        self.assertNotIn("прошлых копиях", result, "deep=False и есть попадания")
        self.assertNotIn("бассейн", result)

    def test_recall_deep_searches_archive_despite_current_hits(self):
        memory.add("Марина ходит в бассейн")
        memory.add("Марина любит кофе")
        memory.snapshot(force=True)
        memory.forget("бассейн")
        result = memory.recall("Марина", deep=True)
        self.assertIn("В текущей памяти:", result)
        self.assertIn("В прошлых копиях памяти:", result)
        self.assertIn("бассейн", result, "факт из копии найден")

    def test_recall_deep_does_not_duplicate_known_facts(self):
        memory.add("Марина любит кофе")
        memory.snapshot(force=True)
        result = memory.recall("Марина", deep=True)
        self.assertEqual(result.count("кофе"), 1, "факт не повторён из копии")

    def test_recall_does_not_change_memory(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot(force=True)
        before = memory.file_path().read_bytes()
        rows_before = len(memory.archive_list())
        memory.recall("бассейн", deep=True)
        self.assertEqual(memory.file_path().read_bytes(), before)
        self.assertEqual(len(memory.archive_list()), rows_before)


class MemoryWordHelpersTests(ArchiveTestCase, unittest.TestCase):
    """Поиск слов запроса: стоп-слова, короткие слова и формы."""

    def test_question_words_drops_stop_and_short_words(self):
        words = memory._question_words("Где Марина пьёт кофе")
        self.assertIn("марина", words)
        self.assertIn("кофе", words)
        # «пьёт» — четыре знака, значит значимое слово и должно остаться.
        self.assertIn("пьёт", words)
        self.assertNotIn("где", words, "служебное слово")
        self.assertNotIn("и", words, "слишком короткое слово")

    def test_words_keeps_words_from_three_letters(self):
        self.assertEqual(memory._words("Кот и пёс"), {"кот", "пёс"})

    def test_related_matches_word_forms(self):
        self.assertTrue(memory._related("марину", "марина"))
        self.assertTrue(memory._related("бассейн", "бассейном"))
        self.assertFalse(memory._related("дом", "домик"), "короткая основа не сравнивается")


class MainArchiveTests(ArchiveTestCase, unittest.TestCase):
    """Кара: суточная копия в покое и инструмент remember action=recall."""

    def test_maybe_snapshot_copies_once_per_day(self):
        frozen = self.freeze()
        kara = self.make_kara()
        memory.add("Марина ходит в бассейн")
        kara.maybe_snapshot_memory()
        self.assertEqual(len(self.copy_files()), 1)
        memory.add("Любит кофе")
        kara.maybe_snapshot_memory()
        self.assertEqual(len(self.copy_files()), 1, "в тот же день копия не повторяется")
        frozen.day = "2026-11-23"
        kara.maybe_snapshot_memory()
        self.assertEqual(len(self.copy_files()), 2, "на следующий день — новая копия")

    def test_maybe_snapshot_survives_errors(self):
        kara = self.make_kara()

        def boom():
            raise RuntimeError("память недоступна")

        kara._memory_module = boom
        with self.assertLogs("kara.main", level="WARNING") as logs:
            kara.maybe_snapshot_memory()
        self.assertIn("Архив памяти", "\n".join(logs.output))

    def test_tool_remember_recall_uses_archive(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot(force=True)
        memory.forget("бассейн")
        kara = self.make_kara()
        result = kara._tool_remember({"action": "recall", "query": "бассейн"})
        self.assertIn("прошлых копиях", result)
        self.assertIn("бассейн", result)

    def test_tool_remember_recall_deep_flag(self):
        memory.add("Марина ходит в бассейн")
        memory.add("Марина любит кофе")
        memory.snapshot(force=True)
        memory.forget("бассейн")
        kara = self.make_kara()
        shallow = kara._tool_remember({"action": "recall", "query": "Марина"})
        self.assertNotIn("прошлых копиях", shallow)
        deep = kara._tool_remember(
            {"action": "recall", "query": "Марина", "deep": True}
        )
        self.assertIn("прошлых копиях", deep)

    def test_tool_remember_list_has_no_archive_facts(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot(force=True)
        memory.forget("бассейн")
        kara = self.make_kara()
        result = kara._tool_remember({"action": "list"})
        self.assertNotIn("бассейн", result, "список — только текущая память")


class ArchiveFolderTests(ArchiveTestCase, unittest.TestCase):
    """Папка копий — remembrance, прежние копии переезжают без потери истории.

    Просьба владельца 22.11.2026: копии памяти должны лежать в отдельной папке
    remembrance и не мешаться с остальными файлами. Прежние копии из
    memory-archive переезжают сами — иначе история молча потерялась бы.
    """

    def legacy_dir(self) -> Path:
        return self.data / memory.ARCHIVE_DIR_NAME_LEGACY

    def write_legacy(self, name: str, text: str) -> Path:
        folder = self.legacy_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        target.write_text(text, encoding="utf-8")
        return target

    def write_legacy_index(self, rows: list) -> None:
        folder = self.legacy_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / memory.ARCHIVE_INDEX_NAME).write_text(
            json.dumps(rows, ensure_ascii=False), encoding="utf-8"
        )

    def test_folder_is_named_remembrance(self):
        self.assertEqual(memory.ARCHIVE_DIR_NAME, "remembrance")
        self.assertEqual(self.arch, self.data / "remembrance")

    def test_legacy_copies_move_to_new_folder(self):
        memory.add("Любит кофе")
        self.write_legacy("memory-2026-11-20_120000.md", "# Память\n\n- Любит кофе\n")
        self.write_legacy_index(
            [{"file": "memory-2026-11-20_120000.md", "date": "2026-11-20"}]
        )
        folder = memory.archive_dir()
        self.assertEqual(folder, self.data / "remembrance")
        self.assertTrue((folder / "memory-2026-11-20_120000.md").is_file())
        self.assertFalse(self.legacy_dir().exists(), "прежняя папка убрана")
        self.assertTrue((folder / memory.ARCHIVE_INDEX_NAME).is_file())

    def test_legacy_copy_is_recalled(self):
        memory.add("Любит кофе")
        self.write_legacy("memory-2026-11-20_120000.md", "# Память\n\n- Ходит в бассейн\n")
        self.write_legacy_index(
            [{"file": "memory-2026-11-20_120000.md", "date": "2026-11-20"}]
        )
        found = memory.recall("бассейн", deep=True)
        self.assertIn("бассейн", found)
        self.assertIn("2026-11-20", found)

    def test_collision_keeps_both_copies(self):
        memory.add("Любит кофе")
        memory.snapshot(force=True)
        name = self.index_rows()[0]["file"]
        self.write_legacy(name, "# Память\n\n- Старая копия\n")
        self.write_legacy_index([{"file": name, "date": "2026-11-20"}])
        memory.archive_dir()
        names = self.copy_files()
        self.assertEqual(len(names), 2, "обе копии сохранены")
        self.assertIn(name, names)
        self.assertIn(name.replace(".md", "-2.md"), names)
        self.assertEqual(len(self.index_rows()), 2, "индекс знает об обеих копиях")

    def test_empty_legacy_folder_is_removed(self):
        self.legacy_dir().mkdir(parents=True)
        memory.archive_dir()
        self.assertFalse(self.legacy_dir().exists())

    def test_legacy_folder_without_index_is_still_moved(self):
        memory.add("Любит кофе")
        self.write_legacy("memory-2026-11-20_120000.md", "# Память\n\n- Любит кофе\n")
        memory.archive_dir()
        self.assertTrue((self.arch / "memory-2026-11-20_120000.md").is_file())
        self.assertEqual(self.index_rows(), [], "строки индекса не выдуманы")


class ArchivePromptTests(ArchiveTestCase, unittest.TestCase):
    """Блок промпта: Кара знает, где лежат её воспоминания.

    Просьба владельца 22.11.2026: Кара должна знать, где её воспоминания.
    Блок строится из фактического пути и сводки архива, но не раскрывает
    содержимое копий — их читает только инструмент remember action=recall.
    """

    def make_llm(self):
        from core import llm as llm_mod

        return llm_mod.Llm.__new__(llm_mod.Llm)

    def make_llm_with_archive(self):
        """Транспорт с подключённым блоком ядра — как в main.py."""
        llm = self.make_llm()
        llm.archive_provider = self.make_kara()._archive_text
        return llm

    def test_archive_text_names_folder(self):
        memory.add("Любит кофе")
        memory.snapshot(force=True)
        text = self.make_kara()._archive_text()
        self.assertIn("воспоминания", text)
        self.assertIn("remembrance", text)
        self.assertIn("remember", text)

    def test_archive_text_has_real_path_and_stats(self):
        frozen = self.freeze()
        memory.add("Любит кофе")
        memory.snapshot()
        text = self.make_kara()._archive_text()
        self.assertIn(str(self.arch), text)
        self.assertIn("1 копия", text)
        self.assertIn(frozen.day, text)

    def test_archive_text_does_not_leak_facts(self):
        memory.add("Марина ходит в бассейн")
        memory.snapshot(force=True)
        text = self.make_kara()._archive_text()
        self.assertNotIn("бассейн", text, "содержимое копий читает инструмент")

    def test_prompt_includes_archive_block(self):
        memory.add("Любит кофе")
        memory.snapshot(force=True)
        prompt = self.make_llm_with_archive()._system_prompt()
        self.assertIn("воспоминания", prompt)
        self.assertIn("remembrance", prompt)

    def test_prompt_without_archive_provider_has_no_block(self):
        from core import llm as llm_mod

        prompt = llm_mod.Llm.__new__(llm_mod.Llm)._system_prompt()
        self.assertNotIn("воспоминания", prompt)


if __name__ == "__main__":
    unittest.main()
