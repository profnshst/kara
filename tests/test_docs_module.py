# -*- coding: utf-8 -*-
"""Тесты core/docs.py: docx, pdf, xlsx без Office.

Герметично: ни сети, ни Office, ни Edge. PDF для проверок собирается вручную
(минимальный валидный файл), «браузер» — фейк, который пишет заранее
подготовленный PDF ровно как обещает контракт Browser.print_to_pdf(html, path).
"""

import hashlib
import logging
import os
import subprocess
import sys
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

# Каталог tests/ в sys.path: без этого `python -m unittest tests.test_docs_module...`
# падает с ModuleNotFoundError на `_kara_testbase` (discover кладёт его сам).
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from docx import Document
from pypdf import PdfReader, PdfWriter

from core import docs

# pypdf пишет в лог «invalid pdf header» на проверках битых файлов — в тестах
# это ожидаемый шум, а не ошибка.
logging.getLogger("pypdf").setLevel(logging.CRITICAL)


# --- страховка герметичности ------------------------------------------------
#
# Модуль core/browser.py существует, и его Browser поднимает настоящий Edge.
# Тесты docs обязаны этого не делать: загрузчик docs._load_browser подменяется
# в каждом тесте, а здесь на всё время прогона модуля настоящий Browser
# подменяется «миной», чтобы забытая подмена падала быстро, а не тянула Edge.
_GUARD = None


def setUpModule():
    global _GUARD
    try:
        from core import browser as browser_module
    except Exception:  # модуля нет — и хорошо, подменять нечего
        return

    def explosion(*args, **kwargs):
        raise AssertionError(
            "тест docs попытался создать настоящий Browser: подмените docs._load_browser"
        )

    _GUARD = mock.patch.object(browser_module, "Browser", explosion)
    _GUARD.start()


def tearDownModule():
    global _GUARD
    if _GUARD is not None:
        _GUARD.stop()
        _GUARD = None


# --- сборка валидного PDF без внешних библиотек -----------------------------


def _escape_pdf(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def build_pdf(pages) -> bytes:
    """pages: [(width, height, text)] → байты минимального валидного PDF."""
    count_pages = len(pages)
    font_num = 3 + 2 * count_pages
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}

    def add(num, body):
        offsets[num] = len(out)
        out.extend(b"%d 0 obj\n" % num)
        out.extend(body)
        out.extend(b"\nendobj\n")

    kids = b" ".join(b"%d 0 R" % (3 + 2 * i) for i in range(count_pages))
    add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add(2, b"<< /Type /Pages /Count %d /Kids [%s] >>" % (count_pages, kids))
    for i, (width, height, text) in enumerate(pages):
        page_num = 3 + 2 * i
        content_num = page_num + 1
        add(page_num, (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
            b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (width, height, font_num, content_num)
        ))
        stream = ("BT /F1 24 Tf 72 %d Td (%s) Tj ET" % (height - 100, _escape_pdf(text))).encode("latin-1")
        add(content_num, b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    add(font_num, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    xref_pos = len(out)
    total = font_num + 1
    out.extend(b"xref\n0 %d\n" % total)
    out.extend(b"0000000000 65535 f \n")
    for num in range(1, total):
        out.extend(b"%010d 00000 n \n" % offsets[num])
    out.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (total, xref_pos))
    return bytes(out)


class FakeBrowser:
    """Дак-тип Browser: print_to_pdf(html, path)."""

    def __init__(self, pages=("Page one",), write=True, payload=None, error=None):
        self.pages = list(pages)
        self.write = write
        self.payload = payload
        self.error = error
        self.calls = []

    def print_to_pdf(self, html, path):
        self.calls.append((html, path))
        if self.error is not None:
            raise self.error
        if self.write:
            with open(path, "wb") as fh:
                fh.write(self.payload if self.payload is not None
                         else build_pdf([(612, 792, t) for t in self.pages]))
        return path


class DocsTestCase(KaraTestCase):
    def pdf_file(self, name="doc.pdf", pages=("Page one",), as_bytes=False):
        path = self.tmp / name
        data = build_pdf([(612, 792, t) for t in pages]) if not as_bytes else pages
        path.write_bytes(data)
        return path

    def write_bytes(self, name, data):
        path = self.tmp / name
        path.write_bytes(data)
        return path

    def sha(self, path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def temps(self):
        return [p.name for p in self.tmp.rglob("*.kara-tmp")]


# --- константы и базовые контракты ------------------------------------------


class ConstantsTests(DocsTestCase, unittest.TestCase):
    def test_text_limit_is_frozen(self):
        self.assertEqual(docs.MAX_TEXT_CHARS, 60000)

    def test_file_size_limit_is_frozen(self):
        # Владелец поднял порог до 600 МБ (04.11.2026): большие сканы и выгрузки
        # встречаются часто, а отказ «файл слишком большой» мешает сильнее, чем
        # время на разбор.
        self.assertEqual(docs.MAX_FILE_BYTES, 600 * 1024 * 1024)

    def test_doc_error_is_runtime_error(self):
        self.assertTrue(issubclass(docs.DocError, RuntimeError))

    def test_public_interface_is_present(self):
        for name in ("read_document", "create_docx", "edit_docx", "pdf_merge",
                     "pdf_extract", "pdf_rotate", "pdf_add_watermark", "xlsx_read",
                     "xlsx_write", "docx_to_pdf", "pdf_from_html"):
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(docs, name)))

    def test_extension_sets(self):
        self.assertIn(".docx", docs.DOCX_EXTS)
        self.assertIn(".pdf", docs.PDF_EXTS)
        self.assertIn(".xlsx", docs.XLSX_EXTS)
        self.assertIn(".txt", docs.TEXT_EXTS)
        self.assertNotIn(".doc", docs.DOCX_EXTS)
        self.assertNotIn(".xls", docs.XLSX_EXTS)


# --- чтение -----------------------------------------------------------------


class ReadDocumentTests(DocsTestCase, unittest.TestCase):
    def test_utf8_text(self):
        path = self.tmp / "заметки.txt"
        path.write_text("Привет, мир", encoding="utf-8")
        self.assertEqual(docs.read_document(path), "Привет, мир")

    def test_cp1251_text(self):
        path = self.tmp / "старое.txt"
        path.write_bytes("Привет из cp1251".encode("cp1251"))
        self.assertIn("Привет из cp1251", docs.read_document(path))

    def test_markdown_and_csv_are_text(self):
        for name in ("readme.md", "data.csv", "log.log"):
            with self.subTest(name=name):
                path = self.tmp / name
                path.write_text("строка", encoding="utf-8")
                self.assertEqual(docs.read_document(path), "строка")

    def test_docx_structure(self):
        path = self.tmp / "структура.docx"
        docs.create_docx(str(path), "Документ", [
            {"type": "heading", "text": "Раздел", "level": 2},
            {"type": "paragraph", "text": "Обычный абзац"},
            {"type": "list", "items": ["Раз", "Два"]},
            {"type": "table", "rows": [["A", "B"], ["1", "2"]]},
        ])
        text = docs.read_document(path)
        self.assertIn("# Документ", text)
        self.assertIn("## Раздел", text)
        self.assertIn("Обычный абзац", text)
        self.assertIn("- Раз", text)
        self.assertIn("- Два", text)
        self.assertIn("Таблица:", text)
        self.assertIn("A | B", text)
        self.assertIn("1 | 2", text)

    def test_pdf_pages_joined(self):
        path = self.pdf_file("two.pdf", pages=("First", "Second"))
        text = docs.read_document(path)
        self.assertIn("First", text)
        self.assertIn("Second", text)

    def test_pdf_without_text_layer(self):
        path = self.pdf_file("empty.pdf", pages=("",))
        self.assertIn("нет текстового слоя", docs.read_document(path).lower())

    def test_xlsx_via_read_document(self):
        path = self.tmp / "таблица.xlsx"
        docs.xlsx_write(str(path), "Лист1", {"A1": "Товар", "B2": 1500})
        text = docs.read_document(path)
        self.assertIn("Лист: Лист1", text)
        self.assertIn("Товар", text)
        self.assertIn("1500", text)

    def test_missing_file(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.read_document(self.tmp / "нет.txt")
        self.assertIn("не найден", str(ctx.exception).lower())

    def test_directory_is_not_a_document(self):
        folder = self.tmp / "папка.txt"
        folder.mkdir()
        with self.assertRaises(docs.DocError):
            docs.read_document(folder)

    def test_unsupported_extension(self):
        path = self.tmp / "файл.zzz"
        path.write_text("x", encoding="utf-8")
        with self.assertRaises(docs.DocError) as ctx:
            docs.read_document(path)
        self.assertIn(".zzz", str(ctx.exception))

    def test_empty_path(self):
        for bad in ("", "   ", None, 42):
            with self.subTest(bad=bad):
                with self.assertRaises(docs.DocError):
                    docs.read_document(bad)

    def test_oversized_file_refused(self):
        path = self.tmp / "большой.txt"
        path.write_bytes(b"x" * 5000)
        with mock.patch.object(docs, "MAX_FILE_BYTES", 1000):
            with self.assertRaises(docs.DocError) as ctx:
                docs.read_document(path)
        self.assertIn("слишком большой", str(ctx.exception).lower())

    def test_long_text_is_clipped(self):
        path = self.tmp / "длинный.txt"
        path.write_text("я" * 500, encoding="utf-8")
        with mock.patch.object(docs, "MAX_TEXT_CHARS", 100):
            text = docs.read_document(path)
        self.assertEqual(len(text), 100)
        self.assertTrue(text.endswith("]"))

    def test_short_text_is_not_clipped(self):
        path = self.tmp / "короткий.txt"
        path.write_text("ровно сто", encoding="utf-8")
        self.assertEqual(docs.read_document(path), "ровно сто")

    def test_broken_docx(self):
        path = self.write_bytes("битый.docx", b"PK\x03\x04 not a real package")
        with self.assertRaises(docs.DocError):
            docs.read_document(path)

    def test_docx_that_is_not_zip(self):
        path = self.write_bytes("текст.docx", "это просто текст".encode("utf-8"))
        with self.assertRaises(docs.DocError):
            docs.read_document(path)

    def test_broken_pdf(self):
        path = self.write_bytes("битый.pdf", b"not a pdf at all")
        with self.assertRaises(docs.DocError):
            docs.read_document(path)

    def test_broken_xlsx(self):
        path = self.write_bytes("битый.xlsx", b"PK\x03\x04 garbage")
        with self.assertRaises(docs.DocError):
            docs.read_document(path)

    def test_encrypted_pdf(self):
        path = self.tmp / "запароленный.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt("secret")
        with open(path, "wb") as fh:
            writer.write(fh)
        with self.assertRaises(docs.DocError) as ctx:
            docs.read_document(path)
        self.assertIn("зашифрован", str(ctx.exception).lower())

    def test_docx_content_is_not_written_to_log(self):
        path = self.tmp / "секрет.docx"
        docs.create_docx(str(path), "СЕКРЕТНЫЙ ЗАГОЛОВОК", [
            {"type": "paragraph", "text": "пароль-12345"},
        ])
        with self.assertLogs("kara.docs", level="INFO") as captured:
            text = docs.read_document(path)
        self.assertIn("пароль-12345", text)
        self.assertNotIn("пароль-12345", "\n".join(captured.output))
        self.assertNotIn("СЕКРЕТНЫЙ ЗАГОЛОВОК", "\n".join(captured.output))

    def test_log_records_are_real_logging_not_mock(self):
        """Страховка от прежней ошибки: логгер нельзя подменять Mock-объектом."""
        self.assertTrue(isinstance(docs._log, logging.Logger))
        with self.assertLogs("kara.docs", level="DEBUG"):
            docs._log.info("проверка логирования")


# --- создание DOCX ----------------------------------------------------------


class CreateDocxTests(DocsTestCase, unittest.TestCase):
    BLOCKS = [
        {"type": "heading", "text": "Введение", "level": 1},
        {"type": "paragraph", "text": "Первый абзац"},
        {"type": "list", "items": ["Раз", "Два"]},
        {"type": "table", "rows": [["Товар", "Цена"], ["Болт", "1500"]]},
    ]

    def test_creates_valid_docx(self):
        path = self.tmp / "отчёт.docx"
        result = docs.create_docx(str(path), "Отчёт за март", self.BLOCKS)
        self.assertEqual(result, str(path))
        self.assertTrue(path.exists())
        doc = Document(str(path))
        texts = [p.text for p in doc.paragraphs]
        self.assertIn("Отчёт за март", texts)
        self.assertIn("Введение", texts)
        self.assertIn("Первый абзац", texts)
        self.assertIn("Раз", texts)
        self.assertEqual(len(doc.tables), 1)
        table = doc.tables[0]
        self.assertEqual(len(table.rows), 2)
        self.assertEqual(len(table.columns), 2)
        self.assertEqual(table.cell(1, 1).text, "1500")

    def test_title_uses_title_style(self):
        path = self.tmp / "титул.docx"
        docs.create_docx(str(path), "Титул", [])
        doc = Document(str(path))
        self.assertEqual(doc.paragraphs[0].style.style_id, "Title")

    def test_heading_levels(self):
        path = self.tmp / "уровни.docx"
        docs.create_docx(str(path), "", [
            {"type": "heading", "text": "Уровень 3", "level": 3},
        ])
        doc = Document(str(path))
        self.assertEqual(doc.paragraphs[0].style.style_id, "Heading3")

    def test_level_is_clamped(self):
        path = self.tmp / "клэмп.docx"
        docs.create_docx(str(path), "", [
            {"type": "heading", "text": "Ноль", "level": 0},
            {"type": "heading", "text": "Сто", "level": 99},
        ])
        doc = Document(str(path))
        self.assertEqual(doc.paragraphs[0].style.style_id, "Heading1")
        self.assertEqual(doc.paragraphs[1].style.style_id, "Heading9")

    def test_level_default_is_one(self):
        path = self.tmp / "дефолт.docx"
        docs.create_docx(str(path), "", [{"type": "heading", "text": "Без уровня"}])
        self.assertEqual(Document(str(path)).paragraphs[0].style.style_id, "Heading1")

    def test_empty_blocks_and_title(self):
        path = self.tmp / "пустой.docx"
        docs.create_docx(str(path), "", [])
        self.assertTrue(path.exists())
        self.assertEqual(docs.read_document(path), "")

    def test_parent_directory_is_created(self):
        path = self.tmp / "глубоко" / "внутри" / "файл.docx"
        docs.create_docx(str(path), "Заголовок", [])
        self.assertTrue(path.exists())

    def test_existing_dst_is_not_overwritten(self):
        path = self.tmp / "есть.docx"
        docs.create_docx(str(path), "Первый", [])
        before = self.sha(path)
        with self.assertRaises(docs.DocError) as ctx:
            docs.create_docx(str(path), "Второй", [])
        self.assertIn("уже существует", str(ctx.exception).lower())
        self.assertEqual(self.sha(path), before)

    def test_overwrite_true_replaces(self):
        path = self.tmp / "есть.docx"
        docs.create_docx(str(path), "Первый", [])
        docs.create_docx(str(path), "Второй", [], overwrite=True)
        self.assertIn("Второй", docs.read_document(path))

    def test_wrong_extension(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.create_docx(str(self.tmp / "файл.doc"), "T", [])
        self.assertIn(".docx", str(ctx.exception))

    def test_unknown_block_type(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.create_docx(str(self.tmp / "x.docx"), "T", [{"type": "video"}])
        self.assertIn("video", str(ctx.exception))

    def test_blocks_must_be_list(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(self.tmp / "x.docx"), "T", "не список")

    def test_block_must_be_dict(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(self.tmp / "x.docx"), "T", ["строка"])

    def test_paragraph_without_text(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(self.tmp / "x.docx"), "T", [{"type": "paragraph"}])

    def test_bad_level(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(self.tmp / "x.docx"), "T",
                             [{"type": "heading", "text": "Х", "level": "много"}])

    def test_list_items_must_be_list(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(self.tmp / "x.docx"), "T",
                             [{"type": "list", "items": "строка"}])

    def test_numbers_in_list_become_text(self):
        path = self.tmp / "числа.docx"
        docs.create_docx(str(path), "", [{"type": "list", "items": [1, 2.5, True]}])
        text = docs.read_document(path)
        self.assertIn("- 1", text)
        self.assertIn("- 2.5", text)

    def test_table_ragged_rows_refused(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.create_docx(str(self.tmp / "x.docx"), "T",
                             [{"type": "table", "rows": [["a", "b"], ["c"]]}])
        self.assertIn("разной длины", str(ctx.exception))

    def test_table_without_rows(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(self.tmp / "x.docx"), "T", [{"type": "table", "rows": []}])

    def test_table_row_must_be_list(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(self.tmp / "x.docx"), "T",
                             [{"type": "table", "rows": ["строка"]}])

    def test_html_like_text_is_stored_as_text(self):
        path = self.tmp / "теги.docx"
        docs.create_docx(str(path), "<h1>не тег</h1>", [
            {"type": "paragraph", "text": "a < b & c > d"},
        ])
        text = docs.read_document(path)
        self.assertIn("a < b & c > d", text)
        self.assertIn("<h1>не тег</h1>", text)

    def test_control_characters_are_cleaned(self):
        path = self.tmp / "мусор.docx"
        docs.create_docx(str(path), "T", [{"type": "paragraph", "text": "до\x07после"}])
        self.assertIn("до после", docs.read_document(path))

    def test_no_temp_files_left(self):
        docs.create_docx(str(self.tmp / "t.docx"), "T", [])
        self.assertEqual(self.temps(), [])


# --- правка DOCX ------------------------------------------------------------


def zip_stamps(path):
    """Метки времени членов ZIP внутри docx (их штампует сохраняющий)."""
    with zipfile.ZipFile(path) as archive:
        return sorted({item.date_time for item in archive.infolist()})


def freeze_zip_stamps(path, stamp=(2020, 1, 1, 0, 0, 0)):
    """Перезаписывает docx, ставя всем членам ZIP заданную метку времени.

    Так воспроизводится ситуация «исходник создан в другом двухсекундном окне,
    чем сохраняется копия» — именно она делала прежний тест плавающим.
    """
    source = Path(path)
    temp = source.with_name(source.name + ".frozen")
    with zipfile.ZipFile(source) as zin, \
            zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            fresh = zipfile.ZipInfo(item.filename, date_time=stamp)
            fresh.compress_type = item.compress_type
            fresh.external_attr = item.external_attr
            zout.writestr(fresh, data)
    os.replace(temp, source)


class EditDocxTests(DocsTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "источник.docx"
        docs.create_docx(str(self.src), "Отчёт", [
            {"type": "paragraph", "text": "Выручка выросла на 12% за квартал"},
            {"type": "table", "rows": [["Товар", "Цена"], ["Болт", "100"]]},
        ])

    def test_replace_and_source_untouched(self):
        before = self.sha(self.src)
        dst = self.tmp / "копия.docx"
        docs.edit_docx(str(self.src), str(dst), [
            {"op": "replace", "find": "12%", "replace": "15%"},
        ])
        self.assertEqual(self.sha(self.src), before, "исходник изменён")
        self.assertIn("15%", docs.read_document(dst))
        self.assertNotIn("12%", docs.read_document(dst))

    def test_replace_inside_table_cell(self):
        dst = self.tmp / "таблица.docx"
        docs.edit_docx(str(self.src), str(dst), [
            {"op": "replace", "find": "Болт", "replace": "Гайка"},
        ])
        self.assertIn("Гайка", docs.read_document(dst))

    def test_replace_across_runs(self):
        path = self.tmp / "раны.docx"
        doc = Document()
        paragraph = doc.add_paragraph()
        paragraph.add_run("Выручка ")
        paragraph.add_run("12")
        paragraph.add_run("% выросла")
        doc.save(str(path))
        dst = self.tmp / "раны-правка.docx"
        docs.edit_docx(str(path), str(dst), [
            {"op": "replace", "find": "12%", "replace": "15%"},
        ])
        self.assertIn("15%", docs.read_document(dst))

    def test_replace_missing_text_raises(self):
        dst = self.tmp / "нет.docx"
        with self.assertRaises(docs.DocError) as ctx:
            docs.edit_docx(str(self.src), str(dst), [
                {"op": "replace", "find": "нет такого текста", "replace": "x"},
            ])
        self.assertIn("не найден", str(ctx.exception).lower())

    def test_append_paragraph_heading_table(self):
        dst = self.tmp / "хвост.docx"
        docs.edit_docx(str(self.src), str(dst), [
            {"op": "append_paragraph", "text": "Дописанный абзац"},
            {"op": "append_heading", "text": "Приложение", "level": 2},
            {"op": "append_table", "rows": [["A", "B"]]},
        ])
        text = docs.read_document(dst)
        self.assertIn("Дописанный абзац", text)
        self.assertIn("## Приложение", text)
        self.assertIn("A | B", text)

    def test_set_core_property(self):
        dst = self.tmp / "свойства.docx"
        docs.edit_docx(str(self.src), str(dst), [
            {"op": "set_core_property", "name": "title", "value": "Новое имя"},
            {"op": "set_core_property", "name": "author", "value": "Кара"},
        ])
        properties = Document(str(dst)).core_properties
        self.assertEqual(properties.title, "Новое имя")
        self.assertEqual(properties.author, "Кара")

    def test_unknown_core_property(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.edit_docx(str(self.src), str(self.tmp / "x.docx"), [
                {"op": "set_core_property", "name": "hacked", "value": "1"},
            ])
        self.assertIn("hacked", str(ctx.exception))

    def test_empty_edits_make_a_copy(self):
        dst = self.tmp / "копия.docx"
        docs.edit_docx(str(self.src), str(dst), [])
        self.assertTrue(dst.exists())
        self.assertEqual(self.sha(self.src), self.sha(dst))

    def test_copy_is_byte_identical_even_with_old_zip_stamps(self):
        """Регресс плавающего теста (task-45): копия не зависит от времени.

        Прежний edit_docx пересохранял документ через python-docx, а ZIP хранит
        время с гранулярностью 2 секунды: если исходник создан в одном окне, а
        копия сохранялась уже в другом (в полном прогоне под нагрузкой это
        случалось), sha копии отличался от sha исходника — тест падал «изредка».
        Здесь метки исходника принудительно старые: на прежнем коде тест падал
        бы ВСЕГДА, на копировании байт — всегда проходит.
        """
        freeze_zip_stamps(self.src)
        old_stamps = zip_stamps(self.src)
        dst = self.tmp / "копия-старые-метки.docx"
        docs.edit_docx(str(self.src), str(dst), [])
        self.assertEqual(self.sha(self.src), self.sha(dst), "копия не побайтовая")
        self.assertEqual(zip_stamps(dst), old_stamps, "метки ZIP внутри копии другие")
        self.assertIn("Выручка", docs.read_document(dst), "копия не читается как docx")

    def test_empty_edits_respect_existing_dst(self):
        """Копирование без правок не обходит запрет перезаписи."""
        dst = self.tmp / "занято-копией.docx"
        dst.write_bytes(b"\x00\x01\x02")
        with self.assertRaises(docs.DocError):
            docs.edit_docx(str(self.src), str(dst), [])
        self.assertEqual(dst.read_bytes(), b"\x00\x01\x02", "чужой файл перезаписан")
        self.assertEqual(docs.edit_docx(str(self.src), str(dst), [], overwrite=True),
                         str(dst))
        self.assertEqual(self.sha(self.src), self.sha(dst))

    def test_edits_must_be_list(self):
        with self.assertRaises(docs.DocError):
            docs.edit_docx(str(self.src), str(self.tmp / "x.docx"), "replace всё")

    def test_edit_must_be_dict(self):
        with self.assertRaises(docs.DocError):
            docs.edit_docx(str(self.src), str(self.tmp / "x.docx"), ["replace"])

    def test_unknown_op(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.edit_docx(str(self.src), str(self.tmp / "x.docx"), [{"op": "delete_all"}])
        self.assertIn("delete_all", str(ctx.exception))

    def test_replace_without_find(self):
        with self.assertRaises(docs.DocError):
            docs.edit_docx(str(self.src), str(self.tmp / "x.docx"),
                           [{"op": "replace", "replace": "x"}])

    def test_dst_equals_src_is_refused(self):
        before = self.sha(self.src)
        with self.assertRaises(docs.DocError) as ctx:
            docs.edit_docx(str(self.src), str(self.src), [{"op": "append_paragraph", "text": "x"}])
        self.assertIn("нельзя", str(ctx.exception).lower())
        self.assertEqual(self.sha(self.src), before)

    def test_existing_dst_refused(self):
        dst = self.tmp / "занято.docx"
        dst.write_bytes(b"x")
        with self.assertRaises(docs.DocError):
            docs.edit_docx(str(self.src), str(dst), [])

    def test_overwrite_allows_existing_dst(self):
        dst = self.tmp / "занято.docx"
        dst.write_bytes(b"x")
        docs.edit_docx(str(self.src), str(dst), [], overwrite=True)
        self.assertIn("Отчёт", docs.read_document(dst))

    def test_missing_source(self):
        with self.assertRaises(docs.DocError):
            docs.edit_docx(str(self.tmp / "нет.docx"), str(self.tmp / "x.docx"), [])

    def test_source_must_be_docx(self):
        other = self.tmp / "текст.txt"
        other.write_text("x", encoding="utf-8")
        with self.assertRaises(docs.DocError):
            docs.edit_docx(str(other), str(self.tmp / "x.docx"), [])

    def test_unicode_replace(self):
        path = self.tmp / "юникод.docx"
        docs.create_docx(str(path), "T", [{"type": "paragraph", "text": "Ёж и Кара ×"}])
        dst = self.tmp / "юникод-2.docx"
        docs.edit_docx(str(path), str(dst), [
            {"op": "replace", "find": "Ёж", "replace": "Ёжик"},
        ])
        self.assertIn("Ёжик и Кара ×", docs.read_document(dst))

    def test_no_temp_files_left(self):
        docs.edit_docx(str(self.src), str(self.tmp / "к.docx"), [])
        self.assertEqual(self.temps(), [])


# --- XLSX -------------------------------------------------------------------


class XlsxTests(DocsTestCase, unittest.TestCase):
    def test_create_and_read(self):
        path = self.tmp / "смета.xlsx"
        result = docs.xlsx_write(str(path), "Смета", {
            "A1": "Товар", "B2": 1500, "C3": {"formula": "=SUM(B2:B2)*2"},
        })
        self.assertEqual(result, str(path))
        text = docs.xlsx_read(path)
        self.assertIn("Лист: Смета", text)
        self.assertIn("Товар", text)
        self.assertIn("1500", text)
        self.assertIn("=SUM(B2:B2)*2", text)

    def test_file_really_is_xlsx(self):
        path = self.tmp / "файл.xlsx"
        docs.xlsx_write(str(path), "Лист1", {"A1": 1})
        self.assertTrue(path.read_bytes().startswith(b"PK"))
        import openpyxl
        self.assertEqual(openpyxl.load_workbook(str(path))["Лист1"]["A1"].value, 1)

    def test_update_existing_keeps_other_cells(self):
        path = self.tmp / "книга.xlsx"
        docs.xlsx_write(str(path), "Один", {"A1": "старое", "A2": "остаётся"})
        docs.xlsx_write(str(path), "Один", {"A1": "новое"})
        text = docs.xlsx_read(path, "Один")
        self.assertIn("новое", text)
        self.assertIn("остаётся", text)

    def test_new_sheet_added_to_existing_file(self):
        path = self.tmp / "книга.xlsx"
        docs.xlsx_write(str(path), "Первый", {"A1": "раз"})
        docs.xlsx_write(str(path), "Второй", {"A1": "два"})
        text = docs.xlsx_read(path)
        self.assertIn("Лист: Первый", text)
        self.assertIn("Лист: Второй", text)

    def test_sheet_filter(self):
        path = self.tmp / "книга.xlsx"
        docs.xlsx_write(str(path), "Первый", {"A1": "раз"})
        docs.xlsx_write(str(path), "Второй", {"A1": "два"})
        text = docs.xlsx_read(path, "Второй")
        self.assertIn("два", text)
        self.assertNotIn("раз", text)

    def test_missing_sheet_lists_names(self):
        path = self.tmp / "книга.xlsx"
        docs.xlsx_write(str(path), "Есть", {"A1": 1})
        with self.assertRaises(docs.DocError) as ctx:
            docs.xlsx_read(path, "Нет")
        self.assertIn("Есть", str(ctx.exception))

    def test_big_sheet_is_summarised_not_dumped(self):
        """Лист на 500 строк отдаётся СВОДКОЙ, а не простынёй.

        Живая жалоба владельца 30.11.2026: «Кара тупит в Excel». До правки в
        контекст уезжало до 60 000 знаков таблицы, и модель в них тонула.
        """
        path = self.tmp / "большая.xlsx"
        cells = {"A1": "Товар", "B1": "Цена"}
        for row in range(2, 502):
            cells["A%d" % row] = "позиция %d" % row
            cells["B%d" % row] = row * 10
        docs.xlsx_write(str(path), "Лист", cells)
        text = docs.xlsx_read(path)
        self.assertIn("Размер:", text, "нужна строка с размерами листа")
        self.assertIn("Шапка:", text, "нужна шапка с буквами колонок")
        self.assertIn("позиция 2", text, "первые строки должны быть видны")
        self.assertIn("ещё", text, "должна быть пометка, что строк больше")
        self.assertNotIn("позиция 500", text, "хвост листа в сводку не попадает")
        self.assertLessEqual(len(text), docs.XLSX_SUMMARY_CHARS + 1, "сводка обязана быть короткой")

    def test_explicit_range_gives_the_rows_asked(self):
        path = self.tmp / "диапазон2.xlsx"
        cells = {"A1": "шапка"}
        for row in range(2, 100):
            cells["A%d" % row] = "строка %d" % row
        docs.xlsx_write(str(path), "Лист", cells)
        text = docs.xlsx_read(path, "Лист", "A50:A52")
        lines = [line.strip() for line in text.splitlines()]
        self.assertIn("строка 50", lines)
        self.assertIn("строка 52", lines)
        self.assertNotIn("строка 2", lines, "сводка не должна подмешиваться к диапазону")

    def test_cell_range(self):
        path = self.tmp / "диапазон.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "a", "B1": "b", "A2": "c", "B2": "d"})
        text = docs.xlsx_read(path, "Лист", "A1:A1")
        # Сравниваем СТРОКИ, а не подстроки: в подсказке внизу есть слово
        # «cell_range», и проверка «нет буквы c» ловила бы её, а не ячейку C.
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        self.assertIn("a", lines, "значение A1 должно быть отдельной строкой")
        self.assertNotIn("c", lines, "соседняя строка не должна попадать в диапазон")
        self.assertNotIn("b", lines, "соседняя колонка не должна попадать в диапазон")

    def test_multi_cell_range(self):
        path = self.tmp / "диапазон.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "a", "B1": "b", "A2": "c", "B2": "d"})
        text = docs.xlsx_read(path, "Лист", "A1:B2")
        for value in ("a", "b", "c", "d"):
            self.assertIn(value, text)

    def test_bad_range(self):
        path = self.tmp / "диапазон.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": 1})
        with self.assertRaises(docs.DocError):
            docs.xlsx_read(path, "Лист", "не диапазон")

    def test_value_types(self):
        path = self.tmp / "типы.xlsx"
        docs.xlsx_write(str(path), "Лист", {
            "A1": "текст", "A2": 42, "A3": 3.5, "A4": True, "A5": None,
        })
        text = docs.xlsx_read(path)
        self.assertIn("текст", text)
        self.assertIn("42", text)
        self.assertIn("3.5", text)
        self.assertIn("ИСТИНА", text)

    def test_float_without_fraction_is_integer(self):
        path = self.tmp / "число.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": 1500.0})
        self.assertIn("1500", docs.xlsx_read(path))
        self.assertNotIn("1500.0", docs.xlsx_read(path))

    def test_formula_and_value_dicts(self):
        path = self.tmp / "формулы.xlsx"
        docs.xlsx_write(str(path), "Лист", {
            "A1": {"formula": "=1+1"}, "A2": {"value": 7}, "A3": {"text": "строка"},
        })
        text = docs.xlsx_read(path)
        self.assertIn("=1+1", text)
        self.assertIn("7", text)
        self.assertIn("строка", text)

    def test_dict_with_two_keys_refused(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(self.tmp / "x.xlsx"), "Лист",
                            {"A1": {"formula": "=1", "value": 1}})

    def test_formula_without_equals_refused(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(self.tmp / "x.xlsx"), "Лист", {"A1": {"formula": "SUM(A2)"}})

    def test_dict_with_unknown_key_refused(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(self.tmp / "x.xlsx"), "Лист", {"A1": {"colour": "red"}})

    def test_list_value_refused(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(self.tmp / "x.xlsx"), "Лист", {"A1": [1, 2]})

    def test_bad_coordinate(self):
        for coord in ("1A", "A0", "AA", "", "A1:B2"):
            with self.subTest(coord=coord):
                with self.assertRaises(docs.DocError):
                    docs.xlsx_write(str(self.tmp / "x.xlsx"), "Лист", {coord: 1})

    def test_empty_cells_dict(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(self.tmp / "x.xlsx"), "Лист", {})

    def test_cells_must_be_dict(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(self.tmp / "x.xlsx"), "Лист", ["A1"])

    def test_sheet_must_be_name(self):
        for sheet in ("", "   ", None, 5):
            with self.subTest(sheet=sheet):
                with self.assertRaises(docs.DocError):
                    docs.xlsx_write(str(self.tmp / "x.xlsx"), sheet, {"A1": 1})

    def test_wrong_extension(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(self.tmp / "таблица.csv"), "Лист", {"A1": 1})

    def test_missing_file_for_read(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_read(self.tmp / "нет.xlsx")

    def test_update_of_existing_file_is_atomic(self):
        path = self.tmp / "книга.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "важное"})
        before = self.sha(path)
        import openpyxl
        original_save = openpyxl.workbook.workbook.Workbook.save

        def broken_save(self, filename):
            raise OSError("диск занят")

        with mock.patch.object(openpyxl.workbook.workbook.Workbook, "save", broken_save):
            with self.assertRaises(docs.DocError):
                docs.xlsx_write(str(path), "Лист", {"A1": "испорченное"})
        self.assertEqual(self.sha(path), before, "старый файл испорчен")
        self.assertEqual(self.temps(), [])
        self.assertEqual(original_save, openpyxl.workbook.workbook.Workbook.save)

    def test_no_temp_files_left(self):
        docs.xlsx_write(str(self.tmp / "t.xlsx"), "Лист", {"A1": 1})
        self.assertEqual(self.temps(), [])


# --- PDF: создание из HTML --------------------------------------------------


class PdfFromHtmlTests(DocsTestCase, unittest.TestCase):
    def test_writes_pdf_via_browser(self):
        browser = FakeBrowser(pages=("Hello from html",))
        dst = self.tmp / "out.pdf"
        result = docs.pdf_from_html("<html><body>Привет</body></html>", str(dst), browser=browser)
        self.assertEqual(result, str(dst))
        self.assertTrue(dst.read_bytes().startswith(b"%PDF-"))
        self.assertIn("Hello from html", docs.read_document(dst))
        self.assertEqual(len(browser.calls), 1)
        self.assertEqual(browser.calls[0][0], "<html><body>Привет</body></html>")

    def test_empty_html_refused(self):
        for html in ("", "   ", None, 42):
            with self.subTest(html=html):
                with self.assertRaises(docs.DocError):
                    docs.pdf_from_html(html, str(self.tmp / "x.pdf"), browser=FakeBrowser())

    def test_browser_error_becomes_doc_error(self):
        browser = FakeBrowser(error=RuntimeError("Edge упал"))
        with self.assertRaises(docs.DocError) as ctx:
            docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"), browser=browser)
        self.assertIn("Edge упал", str(ctx.exception))

    def test_doc_error_from_browser_is_kept(self):
        browser = FakeBrowser(error=docs.DocError("нет Edge"))
        with self.assertRaises(docs.DocError) as ctx:
            docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"), browser=browser)
        self.assertEqual(str(ctx.exception), "нет Edge")

    def test_browser_without_method(self):
        class NoMethod:
            pass

        with self.assertRaises(docs.DocError) as ctx:
            docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"), browser=NoMethod())
        self.assertIn("print_to_pdf", str(ctx.exception))

    def test_browser_that_writes_nothing(self):
        browser = FakeBrowser(write=False)
        with self.assertRaises(docs.DocError) as ctx:
            docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"), browser=browser)
        self.assertIn("не создал PDF", str(ctx.exception))

    def test_browser_that_writes_garbage(self):
        browser = FakeBrowser(payload=b"not a pdf")
        with self.assertRaises(docs.DocError) as ctx:
            docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"), browser=browser)
        self.assertIn("не PDF", str(ctx.exception))

    def test_existing_dst_refused(self):
        dst = self.tmp / "есть.pdf"
        dst.write_bytes(build_pdf([(100, 100, "old")]))
        with self.assertRaises(docs.DocError):
            docs.pdf_from_html("<html></html>", str(dst), browser=FakeBrowser())

    def test_overwrite_allows(self):
        dst = self.tmp / "есть.pdf"
        dst.write_bytes(build_pdf([(100, 100, "old")]))
        docs.pdf_from_html("<html></html>", str(dst), browser=FakeBrowser(pages=("new",)),
                           overwrite=True)
        self.assertIn("new", docs.read_document(dst))

    def test_wrong_extension(self):
        with self.assertRaises(docs.DocError):
            docs.pdf_from_html("<html></html>", str(self.tmp / "x.docx"), browser=FakeBrowser())

    def test_without_browser_and_without_core_browser(self):
        # core.browser может отсутствовать или быть сломан: нужна понятная
        # ошибка, а не падение и не попытка поднять настоящий Edge.
        with mock.patch.object(docs, "_load_browser", side_effect=ImportError("нет модуля")):
            with self.assertRaises(docs.DocError) as ctx:
                docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"))
        self.assertIn("core.browser", str(ctx.exception))

    def test_browser_module_without_browser_class(self):
        with mock.patch.object(docs, "_load_browser", return_value=types.SimpleNamespace()):
            with self.assertRaises(docs.DocError) as ctx:
                docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"))
        self.assertIn("Browser", str(ctx.exception))

    def test_own_browser_is_started_and_closed(self):
        events = []

        class OwnBrowser:
            def __init__(self, visible=True):
                events.append(("init", visible))

            def start(self):
                events.append("start")

            def print_to_pdf(self, html, path):
                events.append("print")
                with open(path, "wb") as fh:
                    fh.write(build_pdf([(200, 200, "own")]))

            def close(self):
                events.append("close")

        module = types.SimpleNamespace(Browser=OwnBrowser)
        with mock.patch.object(docs, "_load_browser", return_value=module):
            dst = self.tmp / "own.pdf"
            docs.pdf_from_html("<html></html>", str(dst))
        self.assertEqual(events, [("init", False), "start", "print", "close"])
        self.assertIn("own", docs.read_document(dst))

    def test_own_browser_close_error_is_ignored(self):
        class BadClose:
            def __init__(self, visible=True):
                pass

            def start(self):
                pass

            def print_to_pdf(self, html, path):
                with open(path, "wb") as fh:
                    fh.write(build_pdf([(200, 200, "ok")]))

            def close(self):
                raise RuntimeError("не закрылся")

        module = types.SimpleNamespace(Browser=BadClose)
        with mock.patch.object(docs, "_load_browser", return_value=module):
            docs.pdf_from_html("<html></html>", str(self.tmp / "ok.pdf"))

    def test_own_browser_factory_error_is_doc_error(self):
        def factory(visible=True):
            raise RuntimeError("нет Edge")

        module = types.SimpleNamespace(Browser=factory)
        with mock.patch.object(docs, "_load_browser", return_value=module):
            with self.assertRaises(docs.DocError) as ctx:
                docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"))
        self.assertIn("нет Edge", str(ctx.exception))

    def test_tests_never_load_real_core_browser(self):
        """Страховка герметичности: загрузчик браузера обязан быть подменён."""
        calls = []

        def loader():
            calls.append(True)
            raise AssertionError("настоящий core.browser в тестах загружать нельзя")

        with mock.patch.object(docs, "_load_browser", loader):
            with self.assertRaises(docs.DocError) as ctx:
                docs.pdf_from_html("<html></html>", str(self.tmp / "x.pdf"))
        self.assertEqual(calls, [True])
        self.assertIn("настоящий core.browser", str(ctx.exception))

    def test_loader_returns_real_module_when_not_patched(self):
        # Без подмены _load_browser обязан вернуть настоящий core.browser —
        # иначе сломается рабочее создание PDF (Edge здесь не запускается).
        if not (Path(docs.__file__).parent / "browser.py").exists():
            self.skipTest("core/browser.py ещё не написан другим участником")
        module = docs._load_browser()
        self.assertTrue(hasattr(module, "Browser"))

    def test_no_temp_files_left(self):
        docs.pdf_from_html("<html></html>", str(self.tmp / "t.pdf"), browser=FakeBrowser())
        self.assertEqual(self.temps(), [])


# --- PDF: операции ----------------------------------------------------------


class PdfOpsTests(DocsTestCase, unittest.TestCase):
    def test_merge_keeps_order(self):
        first = self.pdf_file("a.pdf", pages=("AAA",))
        second = self.pdf_file("b.pdf", pages=("BBB", "CCC"))
        dst = self.tmp / "merged.pdf"
        docs.pdf_merge([str(first), str(second)], str(dst))
        reader = PdfReader(str(dst))
        self.assertEqual(len(reader.pages), 3)
        self.assertIn("AAA", reader.pages[0].extract_text())
        self.assertIn("BBB", reader.pages[1].extract_text())
        self.assertIn("CCC", reader.pages[2].extract_text())

    def test_merge_sources_untouched(self):
        first = self.pdf_file("a.pdf", pages=("AAA",))
        before = self.sha(first)
        docs.pdf_merge([str(first)], str(self.tmp / "m.pdf"))
        self.assertEqual(self.sha(first), before)

    def test_merge_empty_list(self):
        for bad in ([], None, "a.pdf"):
            with self.subTest(bad=bad):
                with self.assertRaises(docs.DocError):
                    docs.pdf_merge(bad, str(self.tmp / "m.pdf"))

    def test_merge_missing_file(self):
        with self.assertRaises(docs.DocError):
            docs.pdf_merge([str(self.tmp / "нет.pdf")], str(self.tmp / "m.pdf"))

    def test_merge_broken_file(self):
        bad = self.write_bytes("bad.pdf", b"not a pdf")
        with self.assertRaises(docs.DocError):
            docs.pdf_merge([str(bad)], str(self.tmp / "m.pdf"))

    def test_merge_wrong_extension_of_source(self):
        other = self.tmp / "x.txt"
        other.write_text("x", encoding="utf-8")
        with self.assertRaises(docs.DocError):
            docs.pdf_merge([str(other)], str(self.tmp / "m.pdf"))

    def test_extract_one_page(self):
        source = self.pdf_file("three.pdf", pages=("one", "two", "three"))
        dst = self.tmp / "two.pdf"
        docs.pdf_extract(str(source), str(dst), [2])
        reader = PdfReader(str(dst))
        self.assertEqual(len(reader.pages), 1)
        self.assertIn("two", reader.pages[0].extract_text())

    def test_extract_reorders(self):
        source = self.pdf_file("three.pdf", pages=("one", "two", "three"))
        dst = self.tmp / "reordered.pdf"
        docs.pdf_extract(str(source), str(dst), [3, 1])
        reader = PdfReader(str(dst))
        self.assertIn("three", reader.pages[0].extract_text())
        self.assertIn("one", reader.pages[1].extract_text())

    def test_extract_duplicates(self):
        source = self.pdf_file("two.pdf", pages=("one", "two"))
        dst = self.tmp / "dup.pdf"
        docs.pdf_extract(str(source), str(dst), [1, 1])
        self.assertEqual(len(PdfReader(str(dst)).pages), 2)

    def test_extract_bad_pages(self):
        source = self.pdf_file("two.pdf", pages=("one", "two"))
        for pages in ([0], [3], [-1], ["1"], [1.5], [True], [], None, "1"):
            with self.subTest(pages=pages):
                with self.assertRaises(docs.DocError):
                    docs.pdf_extract(str(source), str(self.tmp / "x.pdf"), pages)

    def test_extract_source_untouched(self):
        source = self.pdf_file("two.pdf", pages=("one", "two"))
        before = self.sha(source)
        docs.pdf_extract(str(source), str(self.tmp / "e.pdf"), [1])
        self.assertEqual(self.sha(source), before)

    def test_rotate_all_pages(self):
        source = self.pdf_file("two.pdf", pages=("one", "two"))
        dst = self.tmp / "rot.pdf"
        docs.pdf_rotate(str(source), str(dst), 90)
        reader = PdfReader(str(dst))
        for page in reader.pages:
            self.assertEqual(page.get("/Rotate"), 90)

    def test_rotate_only_selected(self):
        source = self.pdf_file("two.pdf", pages=("one", "two"))
        dst = self.tmp / "rot1.pdf"
        docs.pdf_rotate(str(source), str(dst), 180, [1])
        reader = PdfReader(str(dst))
        self.assertEqual(reader.pages[0].get("/Rotate"), 180)
        self.assertNotEqual(reader.pages[1].get("/Rotate"), 180)

    def test_rotate_negative_angle(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        dst = self.tmp / "rot270.pdf"
        docs.pdf_rotate(str(source), str(dst), -90, [1])
        self.assertEqual(PdfReader(str(dst)).pages[0].get("/Rotate"), 270)

    def test_bad_angle(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        for angle in (45, "90", 90.0, None, True):
            with self.subTest(angle=angle):
                with self.assertRaises(docs.DocError):
                    docs.pdf_rotate(str(source), str(self.tmp / "x.pdf"), angle)

    def test_watermark_keeps_page_count_and_text(self):
        source = self.pdf_file("two.pdf", pages=("Original one", "Original two"))
        dst = self.tmp / "wm.pdf"
        docs.pdf_add_watermark(str(source), str(dst), "DRAFT")
        reader = PdfReader(str(dst))
        self.assertEqual(len(reader.pages), 2)
        text = reader.pages[0].extract_text()
        self.assertIn("Original one", text)
        self.assertIn("DRAFT", text)
        self.assertIn("DRAFT", reader.pages[1].extract_text())

    def test_watermark_source_untouched(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        before = self.sha(source)
        docs.pdf_add_watermark(str(source), str(self.tmp / "wm.pdf"), "DRAFT")
        self.assertEqual(self.sha(source), before)

    def test_watermark_escapes_parentheses(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        dst = self.tmp / "wm2.pdf"
        docs.pdf_add_watermark(str(source), str(dst), "COPY (draft)")
        self.assertIn("COPY (draft)", PdfReader(str(dst)).pages[0].extract_text())

    def test_watermark_empty_text(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        for text in ("", "   ", None):
            with self.subTest(text=text):
                with self.assertRaises(docs.DocError):
                    docs.pdf_add_watermark(str(source), str(self.tmp / "wm.pdf"), text)

    def test_watermark_cyrillic_is_refused_with_explanation(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        with self.assertRaises(docs.DocError) as ctx:
            docs.pdf_add_watermark(str(source), str(self.tmp / "wm.pdf"), "ЧЕРНОВИК")
        self.assertIn("латиниц", str(ctx.exception).lower())

    def test_watermark_broken_pdf(self):
        bad = self.write_bytes("bad.pdf", b"broken")
        with self.assertRaises(docs.DocError):
            docs.pdf_add_watermark(str(bad), str(self.tmp / "wm.pdf"), "DRAFT")

    def test_operations_refuse_existing_dst(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        other = self.pdf_file("two.pdf", pages=("two",))
        dst = self.tmp / "занято.pdf"
        dst.write_bytes(build_pdf([(100, 100, "old")]))
        calls = {
            "merge": lambda: docs.pdf_merge([str(source)], str(dst)),
            "extract": lambda: docs.pdf_extract(str(source), str(dst), [1]),
            "rotate": lambda: docs.pdf_rotate(str(source), str(dst), 90),
            "watermark": lambda: docs.pdf_add_watermark(str(source), str(dst), "D"),
            "from_html": lambda: docs.pdf_from_html("<html></html>", str(dst), browser=FakeBrowser()),
        }
        for name, call in calls.items():
            with self.subTest(op=name):
                with self.assertRaises(docs.DocError):
                    call()
        self.assertIn("old", docs.read_document(other) + docs.read_document(dst))

    def test_no_temp_files_left(self):
        source = self.pdf_file("one.pdf", pages=("one",))
        docs.pdf_merge([str(source)], str(self.tmp / "m.pdf"))
        docs.pdf_extract(str(source), str(self.tmp / "e.pdf"), [1])
        docs.pdf_rotate(str(source), str(self.tmp / "r.pdf"), 90)
        docs.pdf_add_watermark(str(source), str(self.tmp / "w.pdf"), "D")
        self.assertEqual(self.temps(), [])


# --- docx -> html -> pdf ----------------------------------------------------


class DocxToPdfTests(DocsTestCase, unittest.TestCase):
    def make_docx(self, name="исходник.docx"):
        path = self.tmp / name
        docs.create_docx(str(path), "Отчёт <2026>", [
            {"type": "heading", "text": "Раздел & ко", "level": 1},
            {"type": "paragraph", "text": "Текст <b>не тег</b>"},
            {"type": "list", "items": ["Раз", "Два"]},
            {"type": "table", "rows": [["A", "B"], ["1", "2"]]},
        ])
        return path

    def test_docx_to_html_escapes(self):
        html = docs.docx_to_html(str(self.make_docx()))
        self.assertIn("&lt;2026&gt;", html)
        self.assertIn("&amp;", html)
        self.assertIn("&lt;b&gt;не тег&lt;/b&gt;", html)
        self.assertNotIn("<b>не тег</b>", html)
        self.assertIn("<h1>", html)
        self.assertIn("<ul>", html)
        self.assertIn("<li>", html)
        self.assertIn("<table>", html)
        self.assertIn("<td>", html)

    def test_docx_to_pdf_builtin_renderer(self):
        source = self.make_docx()
        before = self.sha(source)
        browser = FakeBrowser(pages=("rendered",))
        dst = self.tmp / "результат.pdf"
        result = docs.docx_to_pdf(str(source), str(dst), browser=browser)
        self.assertEqual(result, str(dst))
        self.assertEqual(self.sha(source), before)
        html = browser.calls[0][0]
        self.assertIn("&lt;b&gt;не тег&lt;/b&gt;", html)
        self.assertIn("Раздел &amp; ко", html)
        self.assertIn("rendered", docs.read_document(dst))

    def test_custom_html_renderer(self):
        source = self.make_docx()
        seen = []

        def renderer(path):
            seen.append(path)
            return "<html><body>свой рендер</body></html>"

        browser = FakeBrowser(pages=("custom",))
        docs.docx_to_pdf(str(source), str(self.tmp / "свой.pdf"),
                         browser=browser, html_renderer=renderer)
        self.assertEqual(seen, [str(source)])
        self.assertIn("свой рендер", browser.calls[0][0])

    def test_renderer_not_callable(self):
        with self.assertRaises(docs.DocError):
            docs.docx_to_pdf(str(self.make_docx()), str(self.tmp / "x.pdf"),
                             browser=FakeBrowser(), html_renderer="строка")

    def test_renderer_raises(self):
        def renderer(path):
            raise ValueError("сломался")

        with self.assertRaises(docs.DocError) as ctx:
            docs.docx_to_pdf(str(self.make_docx()), str(self.tmp / "x.pdf"),
                             browser=FakeBrowser(), html_renderer=renderer)
        self.assertIn("сломался", str(ctx.exception))

    def test_renderer_returns_empty(self):
        with self.assertRaises(docs.DocError):
            docs.docx_to_pdf(str(self.make_docx()), str(self.tmp / "x.pdf"),
                             browser=FakeBrowser(), html_renderer=lambda path: "")

    def test_source_must_be_docx(self):
        other = self.tmp / "x.txt"
        other.write_text("x", encoding="utf-8")
        with self.assertRaises(docs.DocError):
            docs.docx_to_pdf(str(other), str(self.tmp / "x.pdf"), browser=FakeBrowser())

    def test_missing_source(self):
        with self.assertRaises(docs.DocError):
            docs.docx_to_pdf(str(self.tmp / "нет.docx"), str(self.tmp / "x.pdf"),
                             browser=FakeBrowser())

    def test_dst_must_be_pdf(self):
        with self.assertRaises(docs.DocError):
            docs.docx_to_pdf(str(self.make_docx()), str(self.tmp / "x.docx"),
                             browser=FakeBrowser())

    def test_existing_dst_refused(self):
        dst = self.tmp / "занято.pdf"
        dst.write_bytes(build_pdf([(100, 100, "old")]))
        with self.assertRaises(docs.DocError):
            docs.docx_to_pdf(str(self.make_docx()), str(dst), browser=FakeBrowser())

    def test_no_temp_files_left(self):
        docs.docx_to_pdf(str(self.make_docx()), str(self.tmp / "t.pdf"), browser=FakeBrowser())
        self.assertEqual(self.temps(), [])


# --- опциональный Excel COM -------------------------------------------------


class FakeProcess:
    def __init__(self, returncode=0, stderr=b"", timeout=False):
        self.returncode = returncode
        self.pid = 4242
        self._stderr = stderr
        self._timeout = timeout
        self.killed = False

    def communicate(self, timeout=None):
        if self._timeout:
            raise subprocess.TimeoutExpired("powershell", timeout)
        return b"", self._stderr

    def kill(self):
        self.killed = True


class ExcelComTests(DocsTestCase, unittest.TestCase):
    def xlsx(self):
        path = self.tmp / "смета.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": {"formula": "=1+1"}})
        return path

    def test_success_path(self):
        process = FakeProcess()
        with mock.patch.object(docs, "_powershell_exe", return_value="powershell.exe"), \
                mock.patch.object(docs.subprocess, "Popen", return_value=process) as popen:
            result = docs.xlsx_recalc_via_excel(str(self.xlsx()), timeout=5)
        self.assertEqual(result, str(self.xlsx()))
        args, kwargs = popen.call_args
        self.assertIn("KARA_XLSX_PATH", kwargs["env"])
        self.assertEqual(kwargs["env"]["KARA_XLSX_PATH"], str(self.xlsx()))

    def test_timeout_kills_process(self):
        process = FakeProcess(timeout=True)
        with mock.patch.object(docs, "_powershell_exe", return_value="powershell.exe"), \
                mock.patch.object(docs.subprocess, "Popen", return_value=process), \
                mock.patch.object(docs, "_kill_tree") as killer:
            with self.assertRaises(docs.DocError) as ctx:
                docs.xlsx_recalc_via_excel(str(self.xlsx()), timeout=1)
        self.assertIn("не ответил", str(ctx.exception))
        killer.assert_called_once_with(process)

    def test_nonzero_exit(self):
        process = FakeProcess(returncode=1, stderr="Excel не открылся".encode("cp1251"))
        with mock.patch.object(docs, "_powershell_exe", return_value="powershell.exe"), \
                mock.patch.object(docs.subprocess, "Popen", return_value=process):
            with self.assertRaises(docs.DocError) as ctx:
                docs.xlsx_recalc_via_excel(str(self.xlsx()))
        self.assertIn("не удался", str(ctx.exception))

    def test_missing_powershell(self):
        with mock.patch.object(docs, "_powershell_exe", return_value=None):
            with self.assertRaises(docs.DocError) as ctx:
                docs.xlsx_recalc_via_excel(str(self.xlsx()))
        self.assertIn("PowerShell", str(ctx.exception))

    def test_launch_failure(self):
        with mock.patch.object(docs, "_powershell_exe", return_value="powershell.exe"), \
                mock.patch.object(docs.subprocess, "Popen", side_effect=OSError("нет доступа")):
            with self.assertRaises(docs.DocError):
                docs.xlsx_recalc_via_excel(str(self.xlsx()))

    def test_bad_timeout(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_recalc_via_excel(str(self.xlsx()), timeout=0)

    def test_missing_file(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_recalc_via_excel(str(self.tmp / "нет.xlsx"))

    def test_wrong_extension(self):
        path = self.tmp / "файл.txt"
        path.write_text("x", encoding="utf-8")
        with self.assertRaises(docs.DocError):
            docs.xlsx_recalc_via_excel(str(path))

    def test_not_in_basic_path(self):
        """Базовые операции не должны дёргать COM и PowerShell."""
        with mock.patch.object(docs, "_powershell_exe") as exe, \
                mock.patch.object(docs.subprocess, "Popen") as popen:
            path = self.tmp / "t.xlsx"
            docs.xlsx_write(str(path), "Лист", {"A1": 1})
            docs.xlsx_read(path)
            docs.read_document(path)
        exe.assert_not_called()
        popen.assert_not_called()


class PdfScanTempTests(DocsTestCase, unittest.TestCase):
    """Временный PNG страницы скана не остаётся даже при ошибке.

    Дефект 27.11.2026: путь попадал в список очистки только после image.save,
    поэтому при исключении пустой kara_scan_*.png оставался в каталоге
    временных навсегда (уборка это имя не знала).
    """

    class FakeDocument:
        def __len__(self):
            return 1

        def close(self):
            pass

    def fake_pdfium(self):
        document = self.FakeDocument()

        class FakePdfium:
            @staticmethod
            def PdfDocument(path):
                return document

        return FakePdfium

    def test_scan_temp_png_removed_when_save_fails(self):
        from core import ocr, paths

        pdf = self.pdf_file("скан.pdf", pages=b"%PDF-1.4 fake", as_bytes=True)

        class BrokenImage:
            def save(self, target, fmt):
                raise OSError("диск полон")

        with mock.patch.object(docs, "_require_module", return_value=self.fake_pdfium()), \
                mock.patch.object(docs, "_render_page", return_value=BrokenImage()), \
                mock.patch.object(ocr, "available", return_value=True), \
                mock.patch.object(ocr, "recognize_many", return_value=["текст"]):
            with self.assertRaises(OSError):
                docs.pdf_scan_text(str(pdf))
        self.assertEqual(
            list(Path(paths.TEMP_DIR).glob("kara_scan_*.png")), [],
            "временный PNG остался после ошибки сохранения",
        )

    def test_scan_temp_png_removed_on_success(self):
        from core import ocr, paths

        pdf = self.pdf_file("скан2.pdf", pages=b"%PDF-1.4 fake", as_bytes=True)
        saved = []

        class GoodImage:
            def save(self, target, fmt):
                Path(target).write_bytes(b"PNG")
                saved.append(Path(target))

        with mock.patch.object(docs, "_require_module", return_value=self.fake_pdfium()), \
                mock.patch.object(docs, "_render_page", return_value=GoodImage()), \
                mock.patch.object(ocr, "available", return_value=True), \
                mock.patch.object(ocr, "recognize_many", return_value=["распознанный текст"]):
            text = docs.pdf_scan_text(str(pdf))
        self.assertEqual(text, "распознанный текст")
        self.assertEqual(len(saved), 1)
        self.assertFalse(saved[0].exists(), "временный PNG остался после успеха")
        self.assertEqual(list(Path(paths.TEMP_DIR).glob("kara_scan_*.png")), [])


if __name__ == "__main__":
    unittest.main()
