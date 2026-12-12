"""Семантический поиск по памяти: индекс, гибрид и деградация к словам.

Модель в тестах НЕ грузится: подменяем ``embed`` простым «мешком слов», чтобы
проверять ранжирование, порог и фильтр по виду. Настоящая модель проверяется
живьём — в тестах ей делать нечего (116 МБ и сеть).
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import memory  # noqa: E402
from core import memory_index  # noqa: E402

VOCAB = ("отпуск", "сочи", "май", "процессор", "рыбалка", "суббота", "марина", "врач")


def fake_embed(texts):
    """Двойник эмбеддера: вектор по словам из крошечного словаря."""
    import numpy as np

    result = []
    for text in texts:
        low = str(text or "").lower()
        vector = np.array([1.0 if word in low else 0.0 for word in VOCAB], dtype="float32")
        norm = float(np.linalg.norm(vector)) or 1.0
        result.append(vector / norm)
    return result


class MemoryIndexTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        memory_index.reset()
        self.addCleanup(memory_index.reset)
        patcher = mock.patch.object(memory_index, "embed", fake_embed)
        patcher.start()
        self.addCleanup(patcher.stop)
        memory.add("В мае ездили в отпуск в Сочи")
        memory.add("Купил новый процессор")
        memory.add("Марине назначили приём у врача")

    def _build(self):
        self.assertTrue(memory_index.build(force=True), "индекс не собрался")

    def test_search_ranks_by_meaning(self):
        self._build()
        found = memory_index.search("что там про отпуск в мае", limit=3)
        self.assertTrue(found, "ничего не нашлось")
        self.assertIn("Сочи", found[0][1], "первым должен идти факт про отпуск")
        self.assertGreater(found[0][0], memory_index.MIN_SCORE)

    def test_unrelated_facts_are_dropped(self):
        self._build()
        found = memory_index.search("отпуск сочи май", limit=5)
        for _score, text in found:
            self.assertNotIn("процессор", text, "порог не отсекает лишнее")

    def test_search_filters_by_kind(self):
        self._build()
        self.assertTrue(memory_index.search("отпуск в сочи", kind="memory"))
        self.assertEqual(
            memory_index.search("отпуск в сочи", kind="archive"), [],
            "в архиве этого факта нет — искать там нечего",
        )

    def test_without_model_there_are_no_hits(self):
        """Нет модели — нет семантики, и это НЕ ошибка: слова работают."""
        self._build()
        with mock.patch.object(memory_index, "embed", lambda texts: []):
            self.assertEqual(memory_index.search("отпуск"), [])

    def test_index_is_saved_and_reused(self):
        self._build()
        path = memory_index._index_file()
        self.assertTrue(path.is_file(), "индекс не сохранён")
        self.assertEqual(memory_index.stats()["items"], len(memory.facts()))
        memory_index.reset()
        ids, kinds, vectors = memory_index._load_index()
        self.assertIsNotNone(ids, "готовый индекс обязан читаться с диска")
        self.assertEqual(len(ids), len(memory.facts()))
        self.assertEqual(set(kinds), {"memory"})
        self.assertEqual(len(vectors), len(ids))

    def test_memory_change_makes_index_stale(self):
        self._build()
        memory.add("Ещё один факт про рыбалку в субботу")
        ids, _kinds, _vectors = memory_index._load_index()
        self.assertIsNone(ids, "изменилась память — индекс обязан устареть")

    def test_missing_index_is_built_in_background(self):
        """Первый запрос не ждёт сборку: он идёт по словам, индекс готовится в фоне."""
        memory_index.reset()
        with mock.patch.object(memory_index, "warm") as warm:
            self.assertEqual(memory_index.search("отпуск"), [])
        warm.assert_called_once()

    def test_broken_index_file_does_not_break_search(self):
        self._build()
        memory_index._index_file().write_bytes("это не npz".encode("utf-8"))
        memory_index.reset()
        self.assertEqual(memory_index.search("отпуск"), [], "битый индекс не должен падать")


class MemorySemanticIntegrationTests(KaraTestCase, unittest.TestCase):
    """Семантика встроена в выборку для промпта и в «вспомнить»."""

    def setUp(self):
        super().setUp()
        memory.add("В мае ездили в отпуск в Сочи")
        memory.add("Купил новый процессор")

    def test_select_adds_semantic_facts(self):
        with mock.patch.object(
            memory, "_semantic_hits", lambda query, limit, kind="memory": [(0.9, "В мае ездили в отпуск в Сочи")]
        ):
            chosen = memory.select("какие у меня планы на лето")
        self.assertIn("Сочи", chosen, "факт по смыслу не попал в выборку")

    def test_select_keeps_working_without_semantics(self):
        with mock.patch.object(memory, "_semantic_hits", lambda *a, **k: []):
            chosen = memory.select("процессор")
        self.assertIn("процессор", chosen, "словесный поиск обязан работать как раньше")

    def test_recall_shows_semantic_section(self):
        with mock.patch.object(
            memory, "_semantic_hits", lambda query, limit, kind="memory": [(0.8, "В мае ездили в отпуск в Сочи")]
        ):
            text = memory.recall("что там с планами")
        self.assertIn("Похоже по смыслу", text)
        self.assertIn("Сочи", text)

    def test_semantic_failure_does_not_break_memory(self):
        def boom(*_args, **_kwargs):
            raise RuntimeError("модель упала")

        with mock.patch.object(memory_index, "search", boom):
            chosen = memory.select("процессор")
        self.assertIn("процессор", chosen, "сбой семантики не должен ломать память")


if __name__ == "__main__":
    unittest.main()
