"""Тесты Word через COM (task-57).

Word на машине владельца установлен, поэтому «живые» тесты реально открывают его
на временном документе: проверяются обновление полей и содержания, число страниц,
экспорт PDF и оформление. Там, где Word нет, — skip, а не падение.

Отдельно проверяется отбор процессов для аварийного убийства: чужой Word
владельца (интерактивный, с его документом в командной строке) не должен
попадать под `taskkill` ни при каких условиях.
"""

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

import docx  # noqa: E402
from docx.oxml import OxmlElement  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402

from core import word_com  # noqa: E402
from core.docs import DocError  # noqa: E402

WORD_INSTALLED = word_com.available()
SKIP_WORD = "Word не установлен на этой машине"


def _make_docx(path: Path, pages: int = 2) -> Path:
    """Временный документ: заголовки, поле содержания (TOC), разрыв страницы."""
    doc = docx.Document()
    doc.add_heading("Глава 1", level=1)
    for index in range(8):
        doc.add_paragraph(
            "Абзац %d. " % index + "Текст для проверки обновления полей и страниц. " * 5
        )
    # Поле автосодержания: python-docx его не умеет, поэтому вставляем XML.
    paragraph = OxmlElement("w:p")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), r'TOC \o "1-3" \h \z \u')
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "Содержание"
    run.append(text)
    field.append(run)
    paragraph.append(field)
    doc.element.body.append(paragraph)
    for number in range(2, pages + 1):
        doc.add_page_break()
        doc.add_heading("Глава %d" % number, level=1)
        doc.add_paragraph("Страница %d" % number)
    doc.save(str(path))
    return path


class _TaskkillSpy:
    """Следит за taskkill: какие pid мы реально просим убить."""

    def __init__(self):
        self.pids = []
        self._real = word_com.subprocess.run

    def spy(self, args, *rest, **kwargs):
        try:
            if isinstance(args, (list, tuple)) and args and "taskkill" in str(args[0]):
                if "/PID" in args:
                    self.pids.append(int(args[args.index("/PID") + 1]))
        except (ValueError, TypeError):
            pass
        return self._real(args, *rest, **kwargs)


def _taskkill_spy() -> _TaskkillSpy:
    return _TaskkillSpy()


def _foreign_pids(entries, our_doc) -> set:
    """Чужие процессы Word: интерактивные (без /Automation) и не наш документ.

    Определение намеренно простое и не зависит от `_word_pids_to_kill`, чтобы
    проверка «чужой Word жив» не была проверкой самой себя.
    """
    ours_path = str(our_doc).replace("/", "\\").lower()
    found = set()
    for item in entries:
        cmdline = str(item.get("cmdline") or "")
        low = cmdline.replace("/", "\\").lower()
        if "/automation" in low:
            continue
        if ours_path and ours_path in low:
            continue
        found.add(item["pid"])
    return found


class AvailabilityTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_available_returns_bool(self):
        self.assertIsInstance(word_com.available(), bool)

    def test_without_word_raises_clear_error(self):
        with mock.patch.object(word_com, "_registry_has_word", lambda: False):
            self.assertFalse(word_com.available())
            with self.assertRaises(DocError) as ctx:
                word_com._require_word()
        self.assertIn("Word не установлен", str(ctx.exception))
        self.assertIn("F9", str(ctx.exception), "подсказка про ручное обновление")

    def test_every_action_checks_word(self):
        """Без Word ни одно действие не запускает PowerShell и не падает трейсбеком."""
        with mock.patch.object(word_com, "_registry_has_word", lambda: False):
            for call in (
                lambda: word_com.update_fields("нет.docx"),
                lambda: word_com.page_count("нет.docx"),
                lambda: word_com.export_pdf("нет.docx"),
                lambda: word_com.apply_format("нет.docx", {"font": "Arial"}),
            ):
                with self.subTest(call=call):
                    with self.assertRaises(DocError) as ctx:
                        call()
                    self.assertIn("Word не установлен", str(ctx.exception))

    def test_missing_file_and_wrong_extension(self):
        with mock.patch.object(word_com, "_registry_has_word", lambda: True):
            with self.assertRaises(DocError) as ctx:
                word_com.page_count(str(self.tempdir / "нет-такого.docx"))
            self.assertIn("Не нашла документ", str(ctx.exception))
            other = self.tempdir / "заметки.txt"
            other.write_text("не документ", encoding="utf-8")
            with self.assertRaises(DocError) as ctx:
                word_com._require_docx(str(other))
            self.assertIn("не документ Word", str(ctx.exception))


class ProcessSelectionTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Отбор процессов: чужой Word владельца не должен убиваться никогда."""

    OUR = r"C:\Temp\kara\Доклад.docx"
    OWNER = (
        '"C:\\Program Files\\Microsoft Office\\Root\\Office16\\WINWORD.EXE" '
        '/n "C:\\Users\\user\\Documents\\Кара\\Реферат.docx"'
    )
    AUTOMATION = (
        '"C:\\Program Files\\Microsoft Office\\Root\\Office16\\WINWORD.EXE" /Automation -Embedding'
    )

    def setUp(self):
        super().setUp()
        self.now = time.time()

    def test_owner_word_is_never_killed(self):
        entries = [{"pid": 13684, "cmdline": self.OWNER, "started": self.now - 3600}]
        self.assertEqual(word_com._word_pids_to_kill(entries, self.OUR, self.now), [])

    def test_our_document_in_command_line_is_killed(self):
        cmdline = '"WINWORD.EXE" "%s"' % self.OUR
        entries = [{"pid": 100, "cmdline": cmdline, "started": self.now - 3600}]
        self.assertEqual(word_com._word_pids_to_kill(entries, self.OUR, self.now), [100])

    def test_fresh_automation_is_killed(self):
        """Word через COM идёт как «/Automation» и создаётся во время нашего запуска."""
        entries = [{"pid": 200, "cmdline": self.AUTOMATION, "started": self.now - 1}]
        self.assertEqual(word_com._word_pids_to_kill(entries, self.OUR, self.now), [200])

    def test_old_automation_is_not_killed(self):
        """Старый экземпляр автоматизации не трогаем: он мог быть не наш."""
        entries = [{"pid": 300, "cmdline": self.AUTOMATION, "started": self.now - 7200}]
        self.assertEqual(word_com._word_pids_to_kill(entries, self.OUR, self.now), [])

    def test_mixed_list_selects_only_ours(self):
        entries = [
            {"pid": 1, "cmdline": self.OWNER, "started": self.now - 3600},
            {"pid": 2, "cmdline": self.AUTOMATION, "started": self.now - 2},
            {"pid": 3, "cmdline": '"WINWORD.EXE" "%s"' % self.OUR, "started": self.now - 3600},
            {"pid": 4, "cmdline": self.OWNER.replace("Реферат", "Отчёт"), "started": self.now - 10},
        ]
        self.assertEqual(word_com._word_pids_to_kill(entries, self.OUR, self.now), [2, 3])

    def test_garbage_entries_do_not_break(self):
        entries = [
            {"pid": "не число", "cmdline": self.OWNER},
            {"pid": None},
            {},
            {"pid": 0, "cmdline": self.OUR},
            {"pid": 5, "cmdline": None, "started": None},
        ]
        self.assertEqual(word_com._word_pids_to_kill(entries, self.OUR, self.now), [])
        self.assertEqual(word_com._word_pids_to_kill(None, self.OUR, self.now), [])

    def test_path_matching_ignores_case_and_slashes(self):
        entries = [
            {"pid": 7, "cmdline": '"WINWORD.EXE" "c:/temp/KARA/доклад.DOCX"', "started": 0},
        ]
        self.assertEqual(word_com._word_pids_to_kill(entries, self.OUR, self.now), [7])

    def test_empty_doc_path_keeps_owner_safe(self):
        entries = [{"pid": 1, "cmdline": self.OWNER, "started": self.now - 3600}]
        self.assertEqual(word_com._word_pids_to_kill(entries, "", self.now), [])

    def test_pids_alive_before_our_run_are_never_killed(self):
        """Снимок PID до запуска — главная защита открытого у владельца Word.

        Даже если процесс выглядит как автоматизация, но жил до нас, он чужой.
        """
        entries = [
            {"pid": 13684, "cmdline": self.OWNER, "started": self.now - 3600},
            {"pid": 555, "cmdline": self.AUTOMATION, "started": self.now - 3600},
        ]
        self.assertEqual(
            word_com._word_pids_to_kill(entries, self.OUR, self.now, before_pids=[13684, 555]),
            [],
        )

    def test_new_automation_after_snapshot_is_killed(self):
        entries = [
            {"pid": 13684, "cmdline": self.OWNER, "started": self.now - 3600},
            {"pid": 777, "cmdline": self.AUTOMATION, "started": self.now - 1},
        ]
        self.assertEqual(
            word_com._word_pids_to_kill(entries, self.OUR, self.now, before_pids=[13684]),
            [777],
        )

    def test_new_interactive_word_is_never_killed(self):
        """Человек открыл документ двойным щелчком во время нашей работы — не трогаем."""
        entries = [
            {
                "pid": 888,
                "cmdline": '"WINWORD.EXE" /n "C:\\Users\\user\\Documents\\Отчёт.docx"',
                "started": self.now - 1,
            },
        ]
        self.assertEqual(
            word_com._word_pids_to_kill(entries, self.OUR, self.now, before_pids=[13684]), []
        )

    def test_our_path_wins_over_snapshot(self):
        """Если в командной строке именно наш документ — это наш процесс."""
        entries = [{"pid": 9, "cmdline": '"WINWORD.EXE" "%s"' % self.OUR, "started": 0}]
        self.assertEqual(
            word_com._word_pids_to_kill(entries, self.OUR, self.now, before_pids=[9]), [9]
        )


class BusyDocumentTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Документ, открытый в Word, даёт понятный отказ — без трейсбека и зависаний."""

    def _docx(self, name="Доклад.docx") -> Path:
        path = self.tempdir / name
        _make_docx(path)
        return path

    def lock_of(self, path: Path) -> Path:
        # Word создаёт рядом «~$клад.docx» (первые два символа имени заменяются).
        lock = path.with_name("~$" + path.name[2:])
        lock.write_bytes(b"x")
        return lock

    def test_lock_with_live_word_means_busy(self):
        path = self._docx()
        self.assertFalse(word_com._document_busy(path))
        self.lock_of(path)
        with mock.patch.object(word_com, "_word_pids_fast", lambda: [4242]):
            self.assertTrue(word_com._document_busy(path))

    def test_stale_lock_does_not_block_and_is_cleaned(self):
        """Word не запущен, а «~$»-файл остался: он не должен блокировать.

        Так бывает после аварийного `taskkill /F` (его делает сам модуль на
        таймауте) и после падения Word — владелец закрывать Word уже не может.
        """
        path = self._docx()
        lock = self.lock_of(path)
        with mock.patch.object(word_com, "_word_pids_fast", lambda: []), \
                mock.patch.object(word_com, "_run_word", return_value="PAGES=3") as runner:
            pages = word_com.page_count(str(path))
        self.assertEqual(pages, 3, "устаревший lock не должен мешать работе")
        self.assertTrue(runner.called, "после уборки lock работа продолжается")
        self.assertFalse(lock.exists(), "устаревший служебный файл не убран")

    def test_read_only_document_says_about_rights_not_word(self):
        """Файл «только для чтения» — это про права, а не про открытый Word."""
        path = self._docx("ТолькоЧтение.docx")
        os.chmod(str(path), 0o444)
        self.addCleanup(os.chmod, str(path), 0o666)
        problem = word_com._document_problem(path)
        self.assertIn("только чтение", problem)
        self.assertNotIn("Word", problem)
        with self.assertRaises(DocError) as ctx:
            word_com._require_free(path)
        self.assertIn("только чтение", str(ctx.exception))

    def test_read_only_stops_before_running_word(self):
        path = self._docx("ТолькоЧтение2.docx")
        os.chmod(str(path), 0o444)
        self.addCleanup(os.chmod, str(path), 0o666)
        with mock.patch.object(word_com, "_require_word"), \
                mock.patch.object(word_com, "_run_word") as runner:
            with self.assertRaises(DocError) as ctx:
                word_com.update_fields(str(path))
        self.assertIn("только чтение", str(ctx.exception))
        runner.assert_not_called()

    def test_file_held_by_another_program_is_reported_as_busy(self):
        path = self._docx("Занят.docx")
        # Настоящая Windows-ошибка «файл занят» приходит как WinError 32:
        # winerror у OSError, собранного вручную, выставляем сами.
        busy = PermissionError(13, "Файл занят другой программой")
        busy.winerror = 32
        with mock.patch.object(word_com, "_word_pids_fast", lambda: []), \
                mock.patch("builtins.open", side_effect=busy):
            problem = word_com._document_problem(path)
        self.assertIn("занят другой программой", problem)

    def test_busy_document_refuses_with_clear_text(self):
        path = self._docx()
        self.lock_of(path)
        for call in (
            lambda: word_com.update_fields(str(path)),
            lambda: word_com.page_count(str(path)),
            lambda: word_com.export_pdf(str(path)),
            lambda: word_com.apply_format(str(path), {"font": "Arial"}),
        ):
            with self.subTest(call=call):
                with mock.patch.object(word_com, "_word_pids_fast", lambda: [4242]):
                    with self.assertRaises(DocError) as ctx:
                        call()
                self.assertIn("открыт в Word", str(ctx.exception))
                self.assertIn("закрой", str(ctx.exception))
                self.assertNotIn("Traceback", str(ctx.exception))

    def test_busy_check_does_not_start_word(self):
        """Проверка занятости — до запуска Word: PowerShell не вызывается вовсе."""
        path = self._docx()
        self.lock_of(path)
        with mock.patch.object(word_com, "_word_pids_fast", lambda: [4242]), \
                mock.patch.object(word_com, "_run_word") as runner:
            with self.assertRaises(DocError):
                word_com.page_count(str(path))
        runner.assert_not_called()

    def test_com_error_about_busy_is_translated(self):
        raw = "System.Runtime.InteropServices.COMException (0x800A1520): " \
              "The file is locked for editing by 'user'."
        text = word_com._friendly_error(raw, "Доклад.docx")
        self.assertIn("открыт в Word", text)
        self.assertIn("Доклад.docx", text)

    def test_other_com_error_stays_short(self):
        text = word_com._friendly_error("что-то совсем другое", None)
        self.assertEqual(text, "что-то совсем другое")


class RunWordTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Запуск PowerShell-обвязки: stdout, ошибки, жёсткий таймаут."""

    def test_stdout_is_returned(self):
        out = word_com._run_word('Write-Output "HELLO-FROM-WORD"', timeout=30.0)
        self.assertIn("HELLO-FROM-WORD", out)

    def test_nonzero_exit_becomes_docerror_without_traceback(self):
        with self.assertRaises(DocError) as ctx:
            word_com._run_word('$ErrorActionPreference="Stop"; throw "беда-тест"', timeout=30.0)
        text = str(ctx.exception)
        self.assertIn("Word не справился", text)
        self.assertNotIn("Traceback", text)
        self.assertLess(len(text), 400, "текст ошибки должен быть коротким")

    def test_word_never_runs_inside_our_process(self):
        """Word поднимается ТОЛЬКО отдельным процессом — это наша защита.

        Владелец 20.11.2026: падал Word COM (`mso30win32client.dll`) — но в своём
        процессе, а Кара осталась жива (в watchdog.log в 19:49 нет ни одной
        записи о смерти ядра). Инвариант: в ядре нет in-process COM к Office.
        Если однажды кто-то заменит PowerShell на win32com.Dispatch, падение
        Office утащит и Кару — этот тест держит границу.
        """
        source = Path(word_com.__file__).read_text(encoding="utf-8")
        for forbidden in ("win32com", "comtypes", "Dispatch(", "EnsureDispatch", "pythoncom"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(
                    forbidden, source, "Office COM обязан жить в отдельном процессе"
                )
        self.assertIn("subprocess.Popen", source, "Word запускается отдельным процессом")

    def test_launch_failure_is_human_error(self):
        """Не удалось запустить PowerShell — человеческий текст, а не OSError."""
        with mock.patch.object(word_com, "_powershell_exe", lambda: "powershell.exe"), \
                mock.patch.object(
                    word_com.subprocess, "Popen", side_effect=OSError(2, "нет доступа")
                ):
            with self.assertRaises(DocError) as ctx:
                word_com._run_word("Write-Output 1", timeout=5.0)
        text = str(ctx.exception)
        self.assertIn("Не смогла запустить Word", text)
        self.assertNotIn("Traceback", text)

    def test_zero_timeout_is_rejected(self):
        with self.assertRaises(DocError) as ctx:
            word_com._run_word("exit 0", timeout=0)
        self.assertIn("Таймаут", str(ctx.exception))

    def test_timeout_kills_and_raises(self):
        started = time.time()
        with self.assertRaises(DocError) as ctx:
            word_com._run_word("Start-Sleep -Seconds 5", timeout=1.0)
        elapsed = time.time() - started
        self.assertIn("не ответил за 1 с", str(ctx.exception))
        self.assertLess(elapsed, 4.5, "таймаут должен срабатывать, а не ждать скрипт")

    def test_timeout_does_not_touch_owner_word(self):
        """При таймауте чужой Word (интерактивный) НЕ убивается.

        Проверяем не «процесс жив» (владелец мог закрыть его сам), а отбор:
        следим за taskkill и убеждаемся, что чужих pid среди убитых нет.
        """
        if not WORD_INSTALLED:
            self.skipTest(SKIP_WORD)
        before = word_com._word_processes()
        foreign = _foreign_pids(before, self.tempdir / "наш.docx")
        if not foreign:
            self.skipTest("чужого Word сейчас нет — отбор проверяется логикой")
        killed = _taskkill_spy()
        with mock.patch.object(word_com.subprocess, "run", killed.spy):
            with self.assertRaises(DocError):
                word_com._run_word(
                    "Start-Sleep -Seconds 5", timeout=1.0, doc_path=self.tempdir / "наш.docx"
                )
        for pid in foreign:
            self.assertNotIn(pid, killed.pids, "убьют чужой Word: %s" % pid)

    def test_word_processes_parsed(self):
        entries = word_com._word_processes()
        self.assertIsInstance(entries, list)
        for item in entries:
            self.assertIsInstance(item["pid"], int)
            self.assertIn("cmdline", item)


class ProcessEnumerationCacheTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Перечисление процессов Word кэшируется: это 5,5 с на операцию.

    Замер 19.11.2026: внутри одной операции перечисление зовётся трижды, каждый
    вызов — tasklist (0,1–0,3 с) плюс CIM (1,2–1,6 с). Кэш убирает два из трёх.
    """

    def setUp(self):
        super().setUp()
        word_com._WORD_PROCESSES_CACHE.update(at=0.0, entries=[])

    def test_second_call_uses_cache_and_fresh_bypasses(self):
        calls = []

        def uncached():
            calls.append(1)
            return [{"pid": 4242, "cmdline": "", "started": 0.0}]

        with mock.patch.object(word_com, "_word_processes_uncached", uncached):
            first = word_com._word_processes()
            second = word_com._word_processes()
            fresh = word_com._word_processes(fresh=True)
        self.assertEqual(first, second)
        self.assertEqual(fresh, first)
        self.assertEqual(len(calls), 2, "второй вызов обязан брать кэш, а fresh — нет")

    def test_kill_clears_the_cache(self):
        """После убийства кэш списка процессов больше не правда."""
        word_com._WORD_PROCESSES_CACHE.update(at=time.monotonic(), entries=[{"pid": 1}])

        class FakeProcess:
            pid = 4242

        with mock.patch.object(word_com.subprocess, "run", lambda *a, **k: None), \
                mock.patch.object(
                    word_com, "_word_pids_to_kill",
                    lambda entries, path, started, before=None: ([7], []),
                ), mock.patch.object(word_com, "_word_processes", lambda fresh=False: []):
            word_com._kill_word_tree(FakeProcess(), "", time.time(), [])
        self.assertEqual(
            word_com._WORD_PROCESSES_CACHE["entries"], [], "кэш обязан очиститься"
        )


@unittest.skipUnless(WORD_INSTALLED, SKIP_WORD)
class WordLiveTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Настоящий Word: поля, содержание, страницы, PDF и оформление."""

    def setUp(self):
        super().setUp()
        self.doc = _make_docx(self.tempdir / "Проверка Word.docx")
        self.documents = [self.doc]

    def call(self, func, *args, **kwargs):
        """Вызов Word с одной повторной попыткой.

        Автоматизация Word под нагрузкой (весь набор тестов идёт параллельно)
        иногда не отвечает за отведённое время — это не дефект Кары, а свойство
        COM. Настоящая поломка провалится и со второй попытки.
        """
        try:
            return func(*args, **kwargs)
        except DocError as first:
            time.sleep(0.5)
            try:
                return func(*args, **kwargs)
            except DocError:
                raise first

    def test_update_fields_changes_file_and_reports_pages(self):
        before = self.doc.stat().st_mtime_ns
        size_before = self.doc.stat().st_size
        result = self.call(word_com.update_fields, str(self.doc))
        self.assertIn(self.doc.name, result)
        self.assertIn("Содержание и поля обновлены", result)
        after = self.doc.stat()
        self.assertTrue(
            after.st_mtime_ns != before or after.st_size != size_before,
            "Word должен перезаписать документ после обновления полей",
        )
        # Документ остался читаемым для python-docx.
        reopened = docx.Document(str(self.doc))
        self.assertTrue(len(reopened.paragraphs) > 0)

    def test_page_count_at_least_one(self):
        pages = self.call(word_com.page_count, str(self.doc))
        self.assertIsInstance(pages, int)
        self.assertGreaterEqual(pages, 1)

    def test_export_pdf_creates_real_pdf(self):
        pdf = self.tempdir / "Проверка Word.pdf"
        result = self.call(word_com.export_pdf, str(self.doc), str(pdf))
        self.assertIn("PDF сохранён", result)
        self.assertTrue(pdf.exists(), "Word не создал PDF")
        self.assertGreater(pdf.stat().st_size, 1024, "PDF должен быть больше 1 КБ")
        self.assertEqual(pdf.read_bytes()[:4], b"%PDF", "это действительно PDF")

    def test_default_pdf_path_is_next_to_document(self):
        result = self.call(word_com.export_pdf, str(self.doc))
        expected = self.doc.with_suffix(".pdf")
        self.assertTrue(expected.exists(), result)
        self.assertIn(expected.name, result)

    def test_apply_format_changes_font_margins_and_orientation(self):
        result = self.call(
            word_com.apply_format,
            str(self.doc),
            {
                "font": "Times New Roman",
                "size": 14,
                "line_spacing": 1.5,
                "margins_cm": {"left": 3, "right": 1.5, "top": 2, "bottom": 2},
                "orientation": "landscape",
                "heading_numbers": True,
            },
        )
        self.assertIn("Times New Roman", result)
        xml = docx.Document(str(self.doc)).element.xml
        self.assertIn("Times New Roman", xml, "шрифт не применён")
        self.assertIn("landscape", xml, "ориентация не применена")
        self.assertIn('w:left="1701"', xml, "левое поле 3 см не применено (1701 твип)")

    def test_apply_format_without_any_option_is_rejected(self):
        with self.assertRaises(DocError) as ctx:
            word_com.apply_format(str(self.doc), {})
        self.assertIn("оформлени", str(ctx.exception))

    def test_timeout_kills_our_hung_word_and_keeps_others(self):
        """Скрипт открывает наш документ и «зависает»: наш Word гасится, чужой — нет."""
        script = word_com._OPEN + "  Start-Sleep -Seconds 30;" + word_com._CLOSE
        before = word_com._word_processes()
        foreign = _foreign_pids(before, self.doc)
        spy = _taskkill_spy()
        with mock.patch.object(word_com.subprocess, "run", spy.spy):
            with self.assertRaises(DocError) as ctx:
                word_com._run_word(script, timeout=15.0, doc_path=self.doc)
        self.assertIn("не ответил за 15 с", str(ctx.exception))
        for pid in foreign:
            self.assertNotIn(pid, spy.pids, "чужой Word попал под taskkill: %s" % pid)
        # Наш зависший экземпляр должен быть остановлен (иначе файл останется занят).
        after_entries = word_com._word_processes()
        ours = word_com._word_pids_to_kill(after_entries, self.doc, time.time(), before_pids=[])
        if ours:
            self.assertTrue(
                set(ours) <= set(spy.pids),
                "наш зависший Word не был остановлен: %s" % ours,
            )

    def test_owner_word_survives_our_work(self):
        """Наша работа не убивает чужие (интерактивные) процессы Word."""
        foreign = _foreign_pids(word_com._word_processes(), self.doc)
        if not foreign:
            self.skipTest("чужого Word сейчас нет — отбор проверяется логикой")
        spy = _taskkill_spy()
        with mock.patch.object(word_com.subprocess, "run", spy.spy):
            word_com.page_count(str(self.doc))
        for pid in foreign:
            self.assertNotIn(pid, spy.pids, "наши действия убили чужой Word: %s" % pid)


class TimeoutCostTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Аварийный путь должен быть быстрым: он спасает от зависшего Word.

    Найдено 19.11.2026: тест `test_timeout_kills_and_raises` падал не из-за самого
    таймаута, а из-за цены пути. Три перечисления процессов Word стоили ~5,5 с
    (каждое — проверка «есть ли PowerShell» плюс CIM-запрос), и «отмена» приходила
    через 12 с вместо 4,5. Для владельца это значит: Кара молчит лишние восемь
    секунд там, где Word уже завис.
    """

    def test_powershell_lookup_is_cached(self):
        """Проверка «есть ли PowerShell» стоит запуска процесса — её кэшируем."""
        real_run = word_com.subprocess.run
        calls = []

        def counting(args, **kwargs):
            calls.append(args[0] if args else "")
            return real_run(args, **kwargs)

        saved = word_com._POWERSHELL_CACHED
        word_com._POWERSHELL_CACHED = None
        try:
            with mock.patch.object(word_com.subprocess, "run", counting):
                first = word_com._powershell_exe()
                second = word_com._powershell_exe()
        finally:
            word_com._POWERSHELL_CACHED = saved
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1, "повторный поиск PowerShell недопустим: %s" % calls)

    def test_no_word_means_no_cim_query(self):
        """Нет WINWORD — не поднимаем CIM: это и самый частый, и самый долгий путь."""

        def forbidden():
            raise AssertionError("CIM-запрос подняли, хотя Word не запущен")

        # Кэш процессов чистим и просим свежий ответ: у владельца Word может быть
        # открыт, и запись из кэша выдавала бы «Word есть», хотя проверяем ровно
        # обратное (живой случай 03.12.2026: тест падал, пока у владельца был
        # открыт Word).
        with mock.patch.object(word_com, "_word_pids_fast", lambda: []), mock.patch.object(
            word_com, "_powershell_exe", forbidden
        ), mock.patch.dict(word_com._WORD_PROCESSES_CACHE, {"at": 0.0, "entries": []}):
            self.assertEqual(word_com._word_processes(fresh=True), [])

    def test_word_present_still_reads_details(self):
        """Если Word есть — pid читаем как раньше, только без CIM."""
        fake = subprocess.CompletedProcess(
            [], 0, '"WINWORD.EXE","4242","Console","1","100 КБ"\r\n'.encode("cp866"), b""
        )
        with mock.patch.object(word_com.subprocess, "run", lambda *a, **k: fake):
            pids = word_com._word_pids_fast()
        self.assertEqual(pids, [4242])


if __name__ == "__main__":
    unittest.main()
