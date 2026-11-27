"""След источников: память о том, откуда Кара взяла сказанное.

Проверяем ровно то, на что опирается ядро: запись хода, чтение последнего хода,
потолки хранения (число и срок), устойчивость к битому файлу и приватность
(файл лежит в каталоге данных, а не в проекте).
"""

import datetime
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import config, paths, sources  # noqa: E402


def _stamp(days_ago: float = 0.0) -> str:
    moment = datetime.datetime.now().astimezone() - datetime.timedelta(days=days_ago)
    return moment.replace(microsecond=0).isoformat()


class SourcesStoreTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(sources.reset_buffer)

    # --- запись и чтение --------------------------------------------------

    def test_empty_store(self):
        self.assertEqual(sources.last_turn(), [])
        self.assertEqual(sources.recent(), [])

    def test_commit_writes_one_record_and_last_turn_reads_it(self):
        sources.add("search", query="погода Тверь", urls=["https://a.example/1"],
                    title="Погода", excerpt="около +3 градуса")
        record = sources.commit()
        self.assertIsNotNone(record)
        self.assertEqual(len(sources.recent()), 1)

        entries = sources.last_turn()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "search")
        self.assertEqual(entries[0]["query"], "погода Тверь")
        self.assertEqual(entries[0]["urls"], ["https://a.example/1"])
        self.assertTrue(entries[0]["ts"], "в записи нет даты — человек не увидит «когда»")

    def test_buffer_is_not_persisted_before_commit(self):
        sources.add("browser", urls=["https://b.example/page"])
        self.assertEqual(sources.recent(), [], "источник записан на диск до конца хода")
        sources.commit()
        self.assertEqual(len(sources.recent()), 1)

    def test_empty_commit_writes_nothing(self):
        self.assertIsNone(sources.commit())
        self.assertFalse(sources.store_path().exists())

    def test_keep_empty_marks_a_turn_without_sources(self):
        """Пустой ход тоже отмечается — иначе «где это написано?» показал бы прошлый.

        Нашла независимая проверка 23.11.2026: если ход без источников ничего не
        пишет, `last_turn()` возвращает запись ПРЕДЫДУЩЕГО хода, и человек
        получает устаревший источник вместо честного «не искала».
        """
        record = sources.commit(keep_empty=True)
        self.assertIsNotNone(record)
        self.assertEqual(record["entries"], [])
        self.assertEqual(sources.last_turn(), [], "пустой ход должен читаться как пустой")
        sources.add("search", query="потом был поиск")
        sources.commit(keep_empty=True)
        self.assertEqual(sources.last_turn()[0]["query"], "потом был поиск")

    def test_keep_empty_is_quiet_when_disabled(self):
        self._write_settings(sources_enabled=False)
        self.assertIsNone(sources.commit(keep_empty=True))
        self.assertFalse(sources.store_path().exists())

    def test_two_turns_are_two_records(self):
        sources.add("search", query="первый")
        sources.commit()
        sources.add("page", urls=["https://c.example/"])
        sources.commit()
        self.assertEqual(len(sources.recent()), 2)
        self.assertEqual(sources.last_turn()[0]["kind"], "page", "читается не последний ход")

    # --- чистка записей ---------------------------------------------------

    def test_urls_deduped_and_limited(self):
        many = ["https://x.example/%d" % index for index in range(20)]
        sources.add("search", urls=["https://x.example/1", "https://x.example/1"] + many)
        sources.commit()
        urls = sources.last_turn()[0]["urls"]
        self.assertEqual(len(urls), sources.URLS_LIMIT)
        self.assertEqual(len(set(urls)), len(urls), "адреса повторяются")

    def test_excerpt_and_title_truncated(self):
        sources.add("page", title="т" * 500, excerpt="в" * 1000)
        sources.commit()
        entry = sources.last_turn()[0]
        self.assertEqual(len(entry["title"]), sources.TITLE_LIMIT)
        self.assertEqual(len(entry["excerpt"]), sources.EXCERPT_LIMIT)

    def test_duplicate_entries_dropped(self):
        for _ in range(3):
            sources.add("search", query="одно и то же", urls=["https://d.example/"])
        sources.commit()
        self.assertEqual(len(sources.last_turn()), 1)

    def test_whitespace_collapsed(self):
        sources.add("page", title="  Заголовок\n\n страницы  ", excerpt="текст\t\tстраницы")
        sources.commit()
        entry = sources.last_turn()[0]
        self.assertEqual(entry["title"], "Заголовок страницы")
        self.assertEqual(entry["excerpt"], "текст страницы")

    # --- настройки и потолки ---------------------------------------------

    def _write_settings(self, **values):
        payload = dict(values)
        paths.resolve("settings.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def test_disabled_setting_blocks_write(self):
        self._write_settings(sources_enabled=False)
        sources.add("search", query="не должен записаться")
        self.assertIsNone(sources.commit(), "выключенный след всё равно записал ход")
        self.assertFalse(sources.store_path().exists())

    def test_disabled_setting_clears_buffer(self):
        self._write_settings(sources_enabled=False)
        sources.add("search", query="мусор")
        sources.commit()
        self._write_settings(sources_enabled=True)
        self.assertIsNone(sources.commit(), "буфер не очистился при выключенном следе")

    def test_prune_keeps_last_records_only(self):
        self._write_raw([{"ts": _stamp(), "entries": [{"kind": "search", "query": str(i)}]}
                         for i in range(sources.MAX_RECORDS + 5)])
        removed = sources.prune()
        self.assertEqual(removed, 5)
        self.assertEqual(len(sources.recent(limit=10_000)), sources.MAX_RECORDS)

    def test_prune_drops_old_records(self):
        self._write_raw([
            {"ts": _stamp(days_ago=40), "entries": [{"kind": "search", "query": "старое"}]},
            {"ts": _stamp(days_ago=1), "entries": [{"kind": "search", "query": "свежее"}]},
        ])
        removed = sources.prune(keep_days=30)
        self.assertEqual(removed, 1)
        self.assertEqual(sources.recent()[0]["entries"][0]["query"], "свежее")

    def test_prune_takes_keep_days_from_settings(self):
        self._write_settings(sources_keep_days=1)
        self._write_raw([
            {"ts": _stamp(days_ago=10), "entries": [{"kind": "search", "query": "старое"}]},
            {"ts": _stamp(days_ago=0.1), "entries": [{"kind": "search", "query": "новое"}]},
        ])
        self.assertEqual(sources.prune(), 1)
        self.assertEqual(len(sources.recent()), 1)

    def test_prune_without_store_is_quiet(self):
        self.assertEqual(sources.prune(), 0)

    def test_commit_prunes_over_the_cap(self):
        """Потолок по числу записей держится, но уборка идёт по счётчику.

        С 27.11.2026 prune зовётся не на каждом ходу, а раз в PRUNE_EVERY
        записей: иначе каждый ход читал бы и разбирал весь файл (находка аудита).
        """
        self._write_raw([{"ts": _stamp(), "entries": [{"kind": "search", "query": str(i)}]}
                         for i in range(sources.MAX_RECORDS)])
        sources._COMMITS_SINCE_PRUNE = 0
        for _ in range(sources.PRUNE_EVERY):
            sources.add("search", query="новый ход")
            sources.commit()
        self.assertLessEqual(len(sources.recent(limit=10_000)), sources.MAX_RECORDS)

    def _write_raw(self, records):
        target = sources.store_path()
        target.write_text(
            "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
            encoding="utf-8",
        )

    # --- устойчивость и приватность --------------------------------------

    def test_broken_lines_skipped(self):
        target = sources.store_path()
        target.write_text(
            "не json\n"
            + json.dumps({"ts": _stamp(), "entries": [{"kind": "search", "query": "живое"}]},
                         ensure_ascii=False) + "\n"
            + json.dumps({"ts": _stamp()}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(len(sources.recent()), 1, "битые строки должны пропускаться")
        self.assertEqual(sources.last_turn()[0]["query"], "живое")

    def test_store_lives_in_data_dir(self):
        self.assertTrue(
            str(sources.store_path()).startswith(str(paths.DATA_DIR)),
            "след источников пишется вне каталога данных",
        )

    def test_clear_removes_everything(self):
        sources.add("search", query="стираем")
        sources.commit()
        sources.clear()
        self.assertFalse(sources.store_path().exists())
        self.assertEqual(sources.last_turn(), [])

    def test_reset_buffer_drops_pending(self):
        sources.add("search", query="недошедшее")
        sources.reset_buffer()
        self.assertIsNone(sources.commit())


class SourcesSettingsTests(KaraTestCase, unittest.TestCase):
    """Настройки следа: имена, умолчания и проверка мусора."""

    def test_defaults(self):
        merged, errors = config.apply_settings({})
        self.assertEqual(errors, {})
        self.assertIs(merged["sources_enabled"], True)
        self.assertEqual(merged["sources_depth"], 3)
        self.assertEqual(merged["sources_keep_days"], 30)
        self.assertIs(merged["sources_show_unverified"], False, "пометка по умолчанию не навязывается")

    def test_junk_is_refused_and_previous_kept(self):
        merged, errors = config.apply_settings({
            "sources_depth": 99,
            "sources_keep_days": "много",
            "sources_enabled": "может быть",
        })
        for field in ("sources_depth", "sources_keep_days", "sources_enabled"):
            self.assertIn(field, errors, "мусор в %s принят молча" % field)
        self.assertEqual(merged["sources_depth"], 3)
        self.assertEqual(merged["sources_keep_days"], 30)
        self.assertIs(merged["sources_enabled"], True)

    def test_valid_values_are_kept(self):
        merged, errors = config.apply_settings({
            "sources_enabled": "нет",
            "sources_depth": 5,
            "sources_keep_days": 7,
            "sources_show_unverified": "да",
        })
        self.assertEqual(errors, {})
        self.assertIs(merged["sources_enabled"], False)
        self.assertEqual(merged["sources_depth"], 5)
        self.assertEqual(merged["sources_keep_days"], 7)
        self.assertIs(merged["sources_show_unverified"], True)


if __name__ == "__main__":
    unittest.main()
