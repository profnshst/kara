"""Тесты core/paths.py: resolve/read_text/migrate_legacy/temp_file/cleanup_temp."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase
from core import paths


class PathsTests(KaraTestCase, unittest.TestCase):
    def test_resolve_points_into_data_dir_and_creates_it(self):
        target = paths.resolve("history.json")
        self.assertEqual(target, self.data / "history.json")
        self.assertTrue(self.data.is_dir())
        self.assertTrue(self.logdir.is_dir())
        self.assertTrue(self.tempdir.is_dir())

    def test_resolve_not_in_project_root(self):
        target = paths.resolve("settings.json")
        self.assertNotEqual(target.resolve(), (self.project / "settings.json").resolve())

    def test_read_text_prefers_data_dir(self):
        (self.data / "a.txt").write_text("данные", encoding="utf-8")
        (self.project / "a.txt").write_text("legacy", encoding="utf-8")
        self.assertEqual(paths.read_text("a.txt"), "данные")

    def test_read_text_falls_back_to_legacy(self):
        (self.project / "a.txt").write_text("legacy", encoding="utf-8")
        self.assertEqual(paths.read_text("a.txt"), "legacy")

    def test_read_text_missing_returns_none(self):
        self.assertIsNone(paths.read_text("nope.txt"))

    def test_read_text_does_not_touch_real_project_files(self):
        # history.json/settings.json/.welcomed реально лежат в F:\Кара — обвязка
        # подменяет PROJECT_ROOT, значит тест видит только temp-проекцию.
        for name in paths.LEGACY_FILES:
            self.assertIsNone(paths.read_text(name), "%s прочитан из реального проекта" % name)

    def test_migrate_legacy_copies_files(self):
        for name in paths.LEGACY_FILES:
            (self.project / name).write_text("содержимое " + name, encoding="utf-8")
        moved = paths.migrate_legacy()
        self.assertEqual(sorted(moved), sorted(paths.LEGACY_FILES))
        for name in paths.LEGACY_FILES:
            self.assertEqual(
                (self.data / name).read_text(encoding="utf-8"),
                "содержимое " + name,
                "файл %s не скопирован" % name,
            )

    def test_migrate_legacy_keeps_original(self):
        (self.project / "settings.json").write_text("{}", encoding="utf-8")
        paths.migrate_legacy()
        self.assertTrue((self.project / "settings.json").exists())

    def test_migrate_legacy_does_not_overwrite_existing_data_dir_file(self):
        (self.project / "settings.json").write_text("legacy", encoding="utf-8")
        (self.data / "settings.json").write_text("new", encoding="utf-8")
        moved = paths.migrate_legacy()
        self.assertNotIn("settings.json", moved)
        self.assertEqual((self.data / "settings.json").read_text(encoding="utf-8"), "new")

    def test_migrate_legacy_ignores_unknown_files(self):
        (self.project / "core.log").write_text("x", encoding="utf-8")
        (self.project / ".env").write_text("ZVENOAI_API_KEY=sk-nope", encoding="utf-8")
        moved = paths.migrate_legacy()
        self.assertEqual(moved, [])
        self.assertFalse((self.data / ".env").exists(), ".env не должен мигрировать")
        self.assertFalse((self.data / "core.log").exists())

    def test_temp_file_is_inside_temp_dir_and_unique(self):
        first = paths.temp_file("kara_", ".tmp")
        second = paths.temp_file("kara_", ".tmp")
        self.assertUnder(first, self.tempdir)
        self.assertUnder(second, self.tempdir)
        self.assertNotEqual(first, second)
        self.assertTrue(first.exists())

    def test_cleanup_temp_removes_old_keeps_fresh(self):
        old = self.tempdir / "kara_old.mp3"
        fresh = self.tempdir / "kara_fresh.mp3"
        other = self.tempdir / "не_наше.txt"
        for f in (old, fresh, other):
            f.write_bytes(b"x")
        stale = time.time() - 7200
        os.utime(old, (stale, stale))
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            removed = paths.cleanup_temp(max_age_seconds=3600)
        self.assertEqual(removed, 1)
        self.assertFalse(old.exists(), "старый kara_*.mp3 не удалён")
        self.assertTrue(fresh.exists(), "свежий файл удалён зря")
        self.assertTrue(other.exists(), "чужой файл удалён зря")

    def test_cleanup_temp_cleans_legacy_kara_paste_folder(self):
        paste = self.tempdir / "kara_paste"
        paste.mkdir()
        stale_file = paste / "kara_ptt_1.wav"
        stale_file.write_bytes(b"x")
        stale = time.time() - 7200
        os.utime(stale_file, (stale, stale))
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            removed = paths.cleanup_temp(max_age_seconds=3600)
        self.assertEqual(removed, 1)
        self.assertFalse(stale_file.exists())

    def test_cleanup_temp_zero_age_removes_everything_matching(self):
        # max_age<=0 == «удалить всё подходящее»: на Windows mtime имеет
        # гранулярность ~15 мс, поэтому сравнение «моложе 0 секунд» ложно.
        f = self.tempdir / "kara_now.tmp"
        f.write_bytes(b"x")
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            removed = paths.cleanup_temp(max_age_seconds=0)
        self.assertEqual(removed, 1)
        self.assertFalse(f.exists())

    def test_cleanup_temp_zero_age_is_repeatable_and_counts_once(self):
        files = [self.tempdir / ("kara_%d.tmp" % i) for i in range(3)]
        for item in files:
            item.write_bytes(b"x")
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            first = paths.cleanup_temp(max_age_seconds=0)
            second = paths.cleanup_temp(max_age_seconds=0)
        # TEMP_DIR и gettempdir() указывают на один каталог: файл не должен
        # посчитаться дважды (защита через seen).
        self.assertEqual(first, 3)
        self.assertEqual(second, 0)
        self.assertFalse(any(item.exists() for item in files))

    def test_cleanup_temp_negative_age_removes_fresh(self):
        f = self.tempdir / "kara_neg.tmp"
        f.write_bytes(b"x")
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            removed = paths.cleanup_temp(max_age_seconds=-5)
        self.assertEqual(removed, 1)

    def test_cleanup_temp_default_age_keeps_fresh_files(self):
        f = self.tempdir / "kara_fresh2.tmp"
        f.write_bytes(b"x")
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            removed = paths.cleanup_temp()
        self.assertEqual(removed, 0)
        self.assertTrue(f.exists())


    #: Имена, которые Кара реально создаёт через temp_file (по вызовам в core/).
    OUR_TEMP_NAMES = (
        "kara_1a2b3c.mp3",           # tts.py — озвучка
        "kara_1a2b3c.tmp",           # temp_file по умолчанию
        "kara_ptt_1a2b3c.wav",       # mic.py — запись с микрофона
        "kara_sapi_1a2b3c.wav",      # tts.py — SAPI
        "kara_local_1a2b3c.wav",     # tts.py — локальный голос
        "kara_paste_1a2b3c.jpg",     # main.py — картинка из буфера
        "kara_page_1a2b3c.png",      # main.py — кадр для зрения
        "kara_scan_1a2b3c.png",      # docs.py — страница скана PDF
        "kara_ocr_1a2b3c.ps1",       # ocr.py — скрипт
        "kara_ocr_langs_1a2b3c.ps1",  # ocr.py — список языков
        "kara_ocr_1a2b3c.lst",       # ocr.py — список файлов
        "kara_ocr_1a2b3c.json",      # ocr.py — вывод OCR
    )

    def test_cleanup_temp_removes_every_kind_we_create(self):
        """Все виды наших временных файлов должны убираться (было 4 из 9)."""
        for name in self.OUR_TEMP_NAMES:
            (self.tempdir / name).write_bytes(b"x")
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            removed = paths.cleanup_temp(max_age_seconds=0)
        self.assertEqual(removed, len(self.OUR_TEMP_NAMES))
        self.assertEqual(sorted(p.name for p in self.tempdir.iterdir()), [])

    def test_cleanup_temp_leaves_foreign_files_alone(self):
        """Чужое имя в том же каталоге не трогаем, даже с «kara_» в начале."""
        ours = self.tempdir / "kara_page_1a2b3c.png"
        ours.write_bytes(b"x")
        foreign = (
            "report.png",             # обычное чужое имя
            "screenshot_1a2b3c.png",  # чужое имя с нашим расширением
            "kara_notes.json",        # «kara_», но не наш вывод (нет kara_ocr_)
            "kara_video.png",         # «kara_», но не наш кадр
            "kara_report.docx",       # «kara_», но расширения нет в списке
            "kara_1a2b3c.txt",
        )
        for name in foreign:
            (self.tempdir / name).write_bytes(b"x")
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            removed = paths.cleanup_temp(max_age_seconds=0)
        self.assertEqual(removed, 1)
        self.assertFalse(ours.exists())
        for name in foreign:
            self.assertTrue((self.tempdir / name).exists(), "%s удалён зря" % name)

    def test_cleanup_temp_does_not_remove_directories(self):
        folder = self.tempdir / "kara_scan_1a2b3c.png"  # каталог, не файл
        folder.mkdir()
        (folder / "inside.txt").write_bytes(b"x")
        with mock.patch("tempfile.gettempdir", return_value=str(self.tempdir)):
            paths.cleanup_temp(max_age_seconds=0)
        self.assertTrue(folder.is_dir(), "каталог не должен удаляться")
        self.assertTrue((folder / "inside.txt").exists())

    def test_temp_patterns_cover_all_temp_file_calls(self):
        """Страховка от того же дефекта: новый temp_file должен убираться.

        Читаем исходники core/ и собираем пары prefix/suffix из вызовов
        temp_file(); каждое получившееся имя обязано подойти под TEMP_PATTERNS.
        Литеральный prefix обязателен: если его задают переменной, вызов
        пропускаем (tts.py передаёт свой prefix — для mp3 шаблон общий).
        """
        import fnmatch
        import re

        core = Path(paths.__file__).resolve().parent
        call_re = re.compile(
            r'temp_file\(\s*prefix=("([^"]*)"|([A-Za-z_][\w.]*))\s*,\s*suffix="([^"]*)"'
        )
        checked = 0
        for source in sorted(list(core.glob("*.py")) + list(core.glob("tools/*.py"))):
            text = source.read_text(encoding="utf-8")
            for match in call_re.finditer(text):
                literal_prefix, suffix = match.group(2), match.group(4)
                if literal_prefix is None:
                    continue  # prefix-переменная: имя проверяем отдельно
                sample = literal_prefix + "1a2b3c" + suffix
                self.assertTrue(
                    any(fnmatch.fnmatch(sample, pat) for pat in paths.TEMP_PATTERNS),
                    "%s: %s не покрыт TEMP_PATTERNS" % (source.name, sample),
                )
                checked += 1
        self.assertGreaterEqual(checked, 10, "вызовы temp_file не найдены — проверь шаблон поиска")

    def test_our_names_match_and_foreign_do_not(self):
        import fnmatch

        for name in self.OUR_TEMP_NAMES:
            with self.subTest(name=name):
                self.assertTrue(
                    any(fnmatch.fnmatch(name, pat) for pat in paths.TEMP_PATTERNS),
                    "%s не подходит ни под один шаблон" % name,
                )
        for name in ("report.png", "kara_video.png", "kara_notes.json", "kara_report.docx"):
            with self.subTest(name=name):
                self.assertFalse(
                    any(fnmatch.fnmatch(name, pat) for pat in paths.TEMP_PATTERNS),
                    "%s попал под шаблон уборки" % name,
                )


if __name__ == "__main__":
    unittest.main()
