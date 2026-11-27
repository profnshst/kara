"""Тесты core/tools/journal.py: журнал действий, ротация, копии для отката.

Герметично: каталог данных — временный (tests/_kara_testbase.py), сети и звука
нет, в реальный %LOCALAPPDATA%\\Kara ничего не пишется.
"""

import json
import re
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core.tools import journal  # noqa: E402
from core.tools import limits  # noqa: E402

#: Строка-заголовок записи: «05.11.2026 18:40:12 · run_command · режим: sandbox · …».
HEADER_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2} · \S+ · режим: ", re.MULTILINE)


class JournalTestCase(_kara_testbase.KaraTestCase):
    def setUp(self):
        super().setUp()
        # Счётчик записей — состояние модуля, между тестами его надо сбрасывать.
        journal._reset_cache()

    # --- помощники -------------------------------------------------------

    def write(self, tool="run_command", args=None, result="готово", **kwargs):
        kwargs.setdefault("mode", "sandbox")
        journal.record(tool, args if args is not None else {"action": "run"}, result, **kwargs)

    def text(self) -> str:
        return journal.journal_path().read_text(encoding="utf-8")

    def blocks(self) -> list:
        return journal._blocks(self.text())

    def records(self) -> str:
        """Журнал после одного вызова — как его увидит человек."""
        self.write()
        return self.text()


class JournalFileTests(JournalTestCase, unittest.TestCase):
    def test_journal_path_is_in_data_dir(self):
        path = journal.journal_path()
        self.assertEqual(path.name, "journal.log")
        self.assertUnder(path, self.data)

    def test_record_is_written_and_readable(self):
        body = self.records()
        self.assertRegex(body, HEADER_RE)
        self.assertIn("run_command", body)
        self.assertIn("режим: sandbox", body)
        self.assertIn("  аргументы: ", body)
        self.assertIn("  результат: готово", body)

    def test_record_is_not_jsonl(self):
        line = self.records().splitlines()[0]
        # Заголовок начинается с ДАТЫ и времени (core/tools/journal.py: _header).
        # Раньше здесь проверялось «начинается с 0 или 1» — то есть с часа, и тест
        # проходил только с 1-го по 19-е число, а с 20-го падал (найдено 20.11.2026).
        self.assertRegex(
            line,
            r"^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2} · ",
            "заголовок должен начинаться с даты и времени",
        )
        self.assertNotIn("{", line, "заголовок должен читаться человеком, а не быть JSON")

    def test_record_has_confirmation_and_seconds(self):
        self.write(confirmed="пользователь", seconds=0.75)
        body = self.text()
        self.assertIn("подтвердил: пользователь", body)
        self.assertIn("0.8 с", body)

    def test_seconds_zero_is_not_shown(self):
        body = self.records()
        self.assertNotIn("0.0 с", body)

    def test_confirmation_is_omitted_when_empty(self):
        body = self.records()
        self.assertNotIn("подтвердил:", body)

    def test_failure_is_marked(self):
        body = self.records()
        header = body.splitlines()[0]
        self.assertNotIn("ошибка", header)
        journal.clear()
        journal._reset_cache()
        self.write(ok=False)
        self.assertIn("ошибка", journal.journal_path().read_text(encoding="utf-8").splitlines()[0])

    def test_args_are_compact_json_with_sorted_keys(self):
        self.write(args={"b": 2, "a": 1})
        line = [ln for ln in self.text().splitlines() if "аргументы:" in ln][0]
        payload = line.split("аргументы: ", 1)[1]
        self.assertEqual(json.loads(payload), {"a": 1, "b": 2})

    def test_result_newlines_are_collapsed_and_truncated(self):
        long_result = ("первая строка\nвторая строка " + "я" * 900)
        self.write(result=long_result)
        record = self.blocks()[0]
        self.assertEqual(len(record.splitlines()), 3, "запись должна быть в три строки")
        result_line = record.splitlines()[2]
        self.assertTrue(result_line.endswith("…"))
        self.assertLessEqual(len(result_line), journal.TRUNCATE + len("  результат: ") + 1)
        self.assertNotIn("\n", result_line)

    def test_cyrillic_is_written_in_utf8(self):
        self.write(tool="файл", args={"путь": "Документы/отчёт.docx"}, result="Записала файл")
        raw = journal.journal_path().read_bytes()
        self.assertIn("Записала файл", raw.decode("utf-8"))
        self.assertNotIn(b"\xef\xbb\xbf", raw[:3], "BOM не нужен")


class SecretTests(JournalTestCase, unittest.TestCase):
    KEY = "sk-super-secret-key-0123456789"

    def test_secret_values_are_masked(self):
        self.write(
            args={
                "api_key": self.KEY,
                "token": "abcdef123456",
                "password": "hunter2",
                "пароль": "qwerty",
                "note": "обычное значение",
            }
        )
        body = self.text()
        for secret in (self.KEY, "abcdef123456", "hunter2", "qwerty"):
            self.assertNotIn(secret, body, secret)
        self.assertIn("***", body)
        self.assertIn("обычное значение", body, "не секретные поля должны остаться")

    def test_secret_inside_nested_args_is_masked(self):
        self.write(args={"request": {"headers": {"Authorization": "Bearer " + self.KEY}}})
        body = self.text()
        self.assertNotIn(self.KEY, body)
        self.assertNotIn("Bearer sk-", body)

    def test_secret_inside_command_string_is_masked(self):
        self.write(args={"cmd": "curl -H 'token=%s' https://api.example.com" % self.KEY})
        self.assertNotIn(self.KEY, self.text())

    def test_secret_inside_result_is_masked(self):
        self.write(result="Сохранила ключ %s в конфиг" % self.KEY)
        body = self.text()
        self.assertNotIn(self.KEY, body)
        self.assertIn("sk-***", body)

    def test_option_with_password_is_masked(self):
        self.write(args={"cmd": "smbclient //host -U user --password hunter2"})
        self.assertNotIn("hunter2", self.text())

    def test_key_word_with_plain_value_stays(self):
        # «key» бывает и клавишей, а не секретом: короткое значение не маскируем.
        self.write(args={"key": "ctrl+c"})
        self.assertIn("ctrl+c", self.text())

    def test_id_like_value_is_kept(self):
        self.write(args={"device": "B9781F2A", "path": "C:/work/report.docx"})
        body = self.text()
        self.assertIn("B9781F2A", body)
        self.assertIn("C:/work/report.docx", body)

    def test_error_warning_in_app_log_has_no_secret(self):
        with mock.patch.object(journal, "_append", side_effect=OSError("диск")):
            with self.assertLogs("kara.tools.journal", level="INFO") as logs:
                self.write(args={"api_key": self.KEY})
        messages = " ".join(record.getMessage() for record in logs.records)
        self.assertNotIn(self.KEY, messages)
        self.assertIn("не удалась", messages)


class RotationTests(JournalTestCase, unittest.TestCase):
    def test_rotation_is_not_called_for_small_journal(self):
        with mock.patch.object(journal, "_rotate") as rotate:
            for _ in range(5):
                self.write()
        rotate.assert_not_called()

    def test_rotation_by_entries_keeps_newest(self):
        with mock.patch.object(journal, "MAX_ENTRIES", 5):
            for index in range(12):
                self.write(tool="tool%d" % index)
        blocks = self.blocks()
        self.assertLessEqual(len(blocks), 5)
        body = self.text()
        self.assertIn("tool11", body, "свежая запись должна остаться")
        self.assertNotIn("tool0 ·", body, "старые записи должны быть обрезаны")

    def test_rotation_by_bytes_keeps_file_small(self):
        with mock.patch.object(journal, "MAX_BYTES", 2000):
            for index in range(30):
                self.write(tool="tool%d" % index, result="я" * 200)
        self.assertLessEqual(journal.journal_path().stat().st_size, 2000)
        self.assertIn("tool29", self.text())

    def test_rotation_happens_on_write_when_threshold_crossed(self):
        with mock.patch.object(journal, "MAX_ENTRIES", 3):
            with mock.patch.object(journal, "_rotate", wraps=journal._rotate) as rotate:
                for _ in range(6):
                    self.write()
        rotate.assert_called()
        self.assertLessEqual(len(self.blocks()), 3)

    def test_rotation_leaves_no_temp_files(self):
        with mock.patch.object(journal, "MAX_ENTRIES", 2):
            for _ in range(6):
                self.write()
        self.assertEqual(list(self.data.glob("*.tmp")), [])

    def test_no_temp_files_after_plain_writes(self):
        for _ in range(3):
            self.write()
        self.assertEqual(list(self.data.glob("*.tmp")), [])


class DescribeAndClearTests(JournalTestCase, unittest.TestCase):
    def test_describe_on_empty_journal(self):
        self.assertEqual(journal.describe(), "Пока ничего не делала.")

    def test_describe_has_header_and_records(self):
        self.write(tool="run_command")
        self.write(tool="write_file")
        text = journal.describe()
        self.assertIn("Журнал действий Кары", text)
        self.assertIn("run_command", text)
        self.assertIn("write_file", text)

    def test_describe_limits_to_last_records(self):
        for index in range(6):
            self.write(tool="tool%d" % index)
        text = journal.describe(limit=2)
        self.assertIn("tool5", text)
        self.assertIn("tool4", text)
        self.assertNotIn("tool0", text)

    def test_describe_survives_absurd_limit(self):
        self.write()
        self.assertIn("run_command", journal.describe(limit=-5))
        self.assertIn("run_command", journal.describe(limit="мусор"))

    def test_clear_empties_journal(self):
        self.write()
        journal.clear()
        journal._reset_cache()
        self.assertEqual(journal.describe(), "Пока ничего не делала.")
        self.assertEqual(journal.journal_path().read_text(encoding="utf-8"), "")
        self.write(tool="после очистки")
        self.assertIn("после очистки", journal.describe())
        self.assertNotIn("run_command", journal.describe())

    def test_write_error_does_not_raise_and_is_quiet(self):
        blocker = self.data / "блокиратор"
        blocker.write_text("я файл, а не каталог", encoding="utf-8")
        with mock.patch.object(journal, "journal_path", return_value=blocker / "journal.log"):
            journal.record("run_command", {"a": 1}, "готово", mode="sandbox")  # не бросает

    def test_write_error_is_reported_in_app_log(self):
        with mock.patch.object(journal, "_append", side_effect=OSError("нет места")):
            with self.assertLogs("kara.tools.journal", level="WARNING") as logs:
                journal.record("run_command", {}, "готово", mode="sandbox")
        self.assertIn("Журнал: запись не удалась", logs.records[0].getMessage())

    def test_thread_safety_keeps_all_records_intact(self):
        def worker(worker_id: int) -> None:
            for index in range(10):
                journal.record(
                    "worker%d" % worker_id,
                    {"i": index},
                    "готово",
                    mode="sandbox",
                )

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        blocks = self.blocks()
        self.assertEqual(len(blocks), 50, "часть записей потерялась или склеилась")
        for block in blocks:
            self.assertEqual(len(block.splitlines()), 3, "запись разорвана: %r" % block)


class BackupTests(JournalTestCase, unittest.TestCase):
    def make_file(self, name="отчёт.docx", content="исходный текст") -> Path:
        path = self.tempdir / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_backup_of_missing_file_returns_none(self):
        self.assertIsNone(journal.backup(self.tempdir / "нет-такого.txt"))
        self.assertEqual(list(self.tempdir.iterdir()), [])

    def test_backup_of_directory_returns_none(self):
        folder = self.tempdir / "папка"
        folder.mkdir()
        self.assertIsNone(journal.backup(folder))

    def test_backup_creates_copy_next_to_file(self):
        source = self.make_file()
        copy = journal.backup(source)
        self.assertIsNotNone(copy)
        self.assertEqual(copy.parent, source.parent, "копия должна лежать рядом")
        self.assertIn("бэкап", copy.name)
        self.assertEqual(copy.read_text(encoding="utf-8"), "исходный текст")
        self.assertRegex(copy.name, r"\(бэкап \d{2}\.\d{2} \d{2}-\d{2}\)")

    def test_backup_does_not_overwrite_previous_copy(self):
        source = self.make_file()
        first = journal.backup(source)
        source.write_text("изменённый текст", encoding="utf-8")
        second = journal.backup(source)
        self.assertNotEqual(first, second, "вторая копия перетёрла первую")
        self.assertTrue(first.exists() and second.exists())
        self.assertEqual(first.read_text(encoding="utf-8"), "исходный текст")
        self.assertEqual(second.read_text(encoding="utf-8"), "изменённый текст")

    def test_backup_skips_too_big_file(self):
        source = self.make_file(name="большой.bin", content="x" * 100)
        with mock.patch.object(limits, "WRITE_MAX_BYTES", 10):
            self.assertIsNone(journal.backup(source))
        self.assertEqual(list(self.tempdir.glob("*бэкап*")), [], "копия не должна создаваться")
        body = self.text()
        self.assertIn("копия не сделана: файл большой", body)

    def test_backup_error_does_not_raise_but_is_recorded(self):
        source = self.make_file()
        with mock.patch.object(journal.shutil, "copy2", side_effect=OSError("нет места")):
            self.assertIsNone(journal.backup(source))
        body = self.text()
        self.assertIn("копия не удалась", body)
        header = body.splitlines()[0]
        self.assertIn("ошибка", header, "неудача копирования должна быть видна")

    def test_successful_backup_is_not_spamming_journal(self):
        source = self.make_file()
        journal.backup(source)
        self.assertFalse(journal.journal_path().exists(), "успешная копия не пишется в журнал")


class ConstantsTests(unittest.TestCase):
    def test_limits_are_as_agreed(self):
        self.assertEqual(journal.MAX_ENTRIES, 2000)
        self.assertEqual(journal.MAX_BYTES, 512 * 1024)
        self.assertEqual(journal.TRUNCATE, 500)

    def test_frozen_api_is_present(self):
        for name in ("record", "backup", "describe", "clear", "journal_path"):
            self.assertTrue(callable(getattr(journal, name)), name)


class BareTokenMaskingTests(JournalTestCase, unittest.TestCase):
    """«Голые» длинные токены прячем, а пути и хеши — нет (task-131)."""

    TOKEN = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v"  # 43 символа, как токен моста

    def test_bare_token_is_masked(self):
        self.write(result="Файл bridge.token:\n" + self.TOKEN)
        body = self.text()
        self.assertNotIn(self.TOKEN, body, "токен без метки остался в журнале")
        self.assertIn("***", body)

    def test_bare_token_in_arguments_is_masked(self):
        self.write(args={"note": self.TOKEN})
        self.assertNotIn(self.TOKEN, self.text())

    def test_short_token_is_not_masked(self):
        short = self.TOKEN[:39]
        self.write(result=short)
        self.assertIn(short, self.text())

    def test_sha256_is_not_damaged(self):
        digest = "a1b2c3d4" * 8  # 64 hex-символа
        self.write(args={"hash": digest}, result="sha256: " + digest)
        body = self.text()
        self.assertIn(digest, body, "хеш замаскировали — это ложное срабатывание")
        self.assertNotIn("***", body)

    def test_long_path_is_not_damaged(self):
        folder = "a" * 50
        path = "C:\\" + folder + "\\file.txt"
        name = "b" * 50 + ".txt"
        self.write(args={"path": path, "file": name})
        body = self.text()
        self.assertIn(folder, body, "путь замаскировали")
        self.assertIn(name, body, "длинное имя файла замаскировали")
        self.assertNotIn("***", body)

    def test_labeled_secret_is_still_masked(self):
        self.write(args={"api_key": self.TOKEN}, result="готово")
        self.assertNotIn(self.TOKEN, self.text())


if __name__ == "__main__":
    unittest.main()
