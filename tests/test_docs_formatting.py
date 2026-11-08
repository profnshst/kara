# -*- coding: utf-8 -*-
"""Тесты форматирования DOCX (task-56): format, блоки, правки, сноски.

Герметично: без Word и COM. Проверяем и объектную модель python-docx, и XML
внутри .docx (w:numPr, поле PAGE/TOC, w:br, footnotes.xml).
"""

import unittest
import zipfile
from pathlib import Path

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from docx import Document
from docx.oxml.ns import qn
from PIL import Image

from core import docs

EXPECTED_FORMAT_KEYS = {
    "style", "font", "size", "color", "align", "line_spacing", "first_line_indent",
    "spacing_before", "spacing_after", "margins", "page_size", "orientation",
    "page_numbers", "heading_numbering", "chapter_page_break", "toc", "toc_depth",
}


def part(path, name):
    with zipfile.ZipFile(path) as archive:
        return archive.read(name).decode("utf-8")


class FormatSpecTests(KaraTestCase, unittest.TestCase):
    def test_contract_keys(self):
        self.assertEqual(set(docs.FORMAT_SPEC), EXPECTED_FORMAT_KEYS)

    def test_none_and_empty(self):
        self.assertEqual(docs.normalize_format(None), {})
        self.assertEqual(docs.normalize_format({}), {})

    def test_unknown_key_lists_allowed(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.normalize_format({"hacked": 1})
        message = str(ctx.exception)
        self.assertIn("hacked", message)
        self.assertIn("font", message)
        self.assertIn("margins", message)

    def test_not_a_dict(self):
        for bad in ("A4", 5, [1]):
            with self.subTest(bad=bad):
                with self.assertRaises(docs.DocError):
                    docs.normalize_format(bad)

    def test_size_validation(self):
        self.assertEqual(docs.normalize_format({"size": 14})["size"], 14.0)
        self.assertEqual(docs.normalize_format({"size": "12"})["size"], 12.0)
        for bad in (0, 500, "большой", None, True):
            with self.subTest(bad=bad):
                with self.assertRaises(docs.DocError):
                    docs.normalize_format({"size": bad})

    def test_color_validation(self):
        self.assertEqual(docs.normalize_format({"color": "ff0000"})["color"], "FF0000")
        self.assertEqual(docs.normalize_format({"color": "#00FF00"})["color"], "00FF00")
        self.assertEqual(docs.normalize_format({"color": "auto"})["color"], "")
        self.assertEqual(docs.normalize_format({"color": "F00"})["color"], "FF0000")
        for bad in ("красный", "12345", 42):
            with self.subTest(bad=bad):
                with self.assertRaises(docs.DocError):
                    docs.normalize_format({"color": bad})

    def test_align_validation_and_aliases(self):
        for value, expected in (("left", "left"), ("center", "center"),
                                ("justify", "justify"), ("both", "justify"),
                                ("по ширине", "justify"), ("ПО ЦЕНТРУ", "center")):
            with self.subTest(value=value):
                self.assertEqual(docs.normalize_format({"align": value})["align"], expected)
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"align": "по диагонали"})

    def test_orientation_aliases(self):
        self.assertEqual(docs.normalize_format({"orientation": "landscape"})["orientation"], "landscape")
        self.assertEqual(docs.normalize_format({"orientation": "альбомная"})["orientation"], "landscape")
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"orientation": "вверх"})

    def test_page_size(self):
        self.assertEqual(docs.normalize_format({"page_size": "a4"})["page_size"], "a4")
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"page_size": "A0"})

    def test_margins(self):
        self.assertEqual(docs.normalize_format({"margins": {"top": 3}}), {"margins": {"top": 3.0}})
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"margins": {"up": 1}})
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"margins": {"top": 99}})
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"margins": {}})

    def test_page_numbers_dict(self):
        result = docs.normalize_format({"page_numbers": {"align": "right", "start": 3}})
        self.assertEqual(result["page_numbers"], {"align": "right", "start": 3})
        self.assertIs(docs.normalize_format({"page_numbers": False})["page_numbers"], False)
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"page_numbers": {"align": "top"}})

    def test_toc_forms(self):
        self.assertEqual(docs.normalize_format({"toc": True}),
                         {"toc": {"depth": 3, "title": "Содержание"}})
        self.assertEqual(docs.normalize_format({"toc": {"depth": 2, "title": "Оглавление"}}),
                         {"toc": {"depth": 2, "title": "Оглавление"}})
        self.assertIs(docs.normalize_format({"toc": False})["toc"], False)
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"toc_depth": 12})

    def test_heading_numbering_forms(self):
        self.assertIs(docs.normalize_format({"heading_numbering": True})["heading_numbering"], True)
        self.assertEqual(docs.normalize_format({"heading_numbering": {"levels": 2}}),
                         {"heading_numbering": {"levels": 2}})
        with self.assertRaises(docs.DocError):
            docs.normalize_format({"heading_numbering": {"levels": 0}})

    def test_unknown_style_raises(self):
        doc = Document()
        with self.assertRaises(docs.DocError) as ctx:
            docs.apply_docx_format(doc, {"style": "НетТакого"})
        self.assertIn("НетТакого", str(ctx.exception))


class ApplyFormatTests(KaraTestCase, unittest.TestCase):
    def make_doc(self, paragraphs=("Текст документа",)):
        doc = Document()
        for text in paragraphs:
            doc.add_paragraph(text)
        return doc

    def test_font_size_color(self):
        doc = docs.apply_docx_format(self.make_doc(), {
            "font": "Arial", "size": 12, "color": "1F3864",
        })
        normal = doc.styles["Normal"]
        self.assertEqual(normal.font.name, "Arial")
        self.assertEqual(normal.font.size.pt, 12)
        self.assertEqual(str(normal.font.color.rgb), "1F3864")
        rfonts = normal.element.get_or_add_rPr().find(qn("w:rFonts"))
        for attribute in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            self.assertEqual(rfonts.get(qn(attribute)), "Arial")

    def test_paragraph_properties(self):
        doc = docs.apply_docx_format(self.make_doc(), {
            "align": "justify", "line_spacing": 1.5, "first_line_indent": 1.25,
            "spacing_before": 6, "spacing_after": 12,
        })
        fmt = doc.styles["Normal"].paragraph_format
        self.assertEqual(fmt.line_spacing, 1.5)
        self.assertAlmostEqual(fmt.first_line_indent.cm, 1.25, places=1)
        self.assertEqual(fmt.space_before.pt, 6)
        self.assertEqual(fmt.space_after.pt, 12)

    def test_exact_line_spacing_in_points(self):
        doc = docs.apply_docx_format(self.make_doc(), {"line_spacing": 18})
        self.assertEqual(doc.styles["Normal"].paragraph_format.line_spacing.pt, 18)

    def test_page_size_and_orientation(self):
        doc = docs.apply_docx_format(self.make_doc(), {
            "page_size": "A4", "orientation": "landscape",
        })
        section = doc.sections[0]
        self.assertAlmostEqual(section.page_width.cm, 29.7, places=1)
        self.assertAlmostEqual(section.page_height.cm, 21.0, places=1)

    def test_portrait_after_landscape(self):
        doc = docs.apply_docx_format(self.make_doc(), {"page_size": "A4", "orientation": "landscape"})
        docs.apply_docx_format(doc, {"orientation": "portrait"})
        section = doc.sections[0]
        self.assertAlmostEqual(section.page_width.cm, 21.0, places=1)
        self.assertAlmostEqual(section.page_height.cm, 29.7, places=1)

    def test_margins(self):
        doc = docs.apply_docx_format(self.make_doc(), {"margins": {"top": 3, "left": 2.5}})
        section = doc.sections[0]
        self.assertAlmostEqual(section.top_margin.cm, 3.0, places=1)
        self.assertAlmostEqual(section.left_margin.cm, 2.5, places=1)

    def test_page_numbers_in_footer(self):
        doc = docs.apply_docx_format(self.make_doc(), {"page_numbers": True})
        footer = doc.sections[0].footer.paragraphs[0]
        self.assertIn("PAGE", footer._p.xml)
        self.assertIn("fldChar", footer._p.xml)

    def test_page_numbers_start_and_align(self):
        doc = docs.apply_docx_format(self.make_doc(), {
            "page_numbers": {"align": "right", "start": 5},
        })
        self.assertIn('w:start="5"', doc.sections[0]._sectPr.xml)
        self.assertEqual(int(doc.sections[0].footer.paragraphs[0].alignment), int(docs._api().WD_ALIGN_PARAGRAPH.RIGHT))

    def test_page_numbers_off_clears_footer(self):
        doc = docs.apply_docx_format(self.make_doc(), {"page_numbers": True})
        docs.apply_docx_format(doc, {"page_numbers": False})
        self.assertNotIn("PAGE", doc.sections[0].footer.paragraphs[0]._p.xml)

    def test_heading_numbering(self):
        doc = docs.apply_docx_format(self.make_doc(), {"heading_numbering": True})
        for level in (1, 2, 3):
            with self.subTest(level=level):
                style = doc.styles["Heading %d" % level]
                self.assertIsNotNone(style.element.pPr.find(qn("w:numPr")))
        patterns = [
            lvl.find(qn("w:lvlText")).get(qn("w:val"))
            for abstract in docs._numbering_root(doc, docs._api()).findall(qn("w:abstractNum"))
            for lvl in abstract.findall(qn("w:lvl"))
        ]
        self.assertIn("%1.%2.%3.", patterns)

    def test_heading_numbering_is_idempotent(self):
        doc = self.make_doc()
        numbering = docs._numbering_root(doc, docs._api())
        before = len(numbering.findall(qn("w:abstractNum")))
        first = docs.ensure_heading_numbering(doc, 3)
        second = docs.ensure_heading_numbering(doc, 3)
        self.assertEqual(first, second)
        after = len(numbering.findall(qn("w:abstractNum")))
        self.assertEqual(after, before + 1, "второй список нумерации не нужен")

    def test_chapter_page_break(self):
        doc = docs.apply_docx_format(self.make_doc(), {"chapter_page_break": True})
        self.assertTrue(doc.styles["Heading 1"].paragraph_format.page_break_before)

    def test_toc_field_and_update_fields(self):
        doc = Document()
        doc.add_heading("Первая глава", level=1)
        docs.apply_docx_format(doc, {"toc": True})
        body = doc.element.body.xml
        self.assertIn("TOC", body)
        self.assertIn("fldChar", body)
        self.assertIsNotNone(doc.settings.element.find(qn("w:updateFields")))

    def test_toc_goes_before_first_heading(self):
        doc = Document()
        doc.add_paragraph("Вступление без заголовка")
        doc.add_heading("Первый заголовок", level=1)
        docs.insert_toc(doc, depth=2, title="Оглавление")
        texts = [paragraph.text for paragraph in doc.paragraphs]
        self.assertIn("Оглавление", texts)
        self.assertLess(texts.index("Оглавление"), texts.index("Первый заголовок"))

    def test_toc_on_document_without_headings(self):
        doc = self.make_doc()
        docs.insert_toc(doc, depth=1, title="Содержание")
        self.assertEqual(doc.paragraphs[0].text, "Содержание")

    def test_empty_format_is_noop(self):
        doc = self.make_doc()
        before = doc.styles["Normal"].font.name
        docs.apply_docx_format(doc, {})
        self.assertEqual(doc.styles["Normal"].font.name, before)

    def test_title_style_gets_font_too(self):
        doc = docs.apply_docx_format(self.make_doc(), {"font": "Arial", "size": 12})
        title = doc.styles["Title"]
        self.assertEqual(title.font.name, "Arial")
        self.assertEqual(title.font.size.pt, 12)


class FormatFileTests(KaraTestCase, unittest.TestCase):
    def test_format_docx_in_place(self):
        path = Path(self.tmp) / "doc.docx"
        docs.create_docx(str(path), "Заголовок", [{"type": "paragraph", "text": "Текст"}])
        before = path.stat().st_mtime_ns
        result = docs.format_docx(str(path), {"font": "Georgia", "size": 11, "margins": {"top": 2}})
        self.assertEqual(result, str(path))
        doc = Document(str(path))
        self.assertEqual(doc.styles["Normal"].font.name, "Georgia")
        self.assertEqual(doc.styles["Normal"].font.size.pt, 11)
        self.assertAlmostEqual(doc.sections[0].top_margin.cm, 2.0, places=1)
        self.assertGreaterEqual(path.stat().st_mtime_ns, before)

    def test_format_docx_missing_file(self):
        with self.assertRaises(docs.DocError):
            docs.format_docx(str(Path(self.tmp) / "нет.docx"), {"font": "Arial"})

    def test_format_docx_not_docx(self):
        other = Path(self.tmp) / "файл.txt"
        other.write_text("x", encoding="utf-8")
        with self.assertRaises(docs.DocError):
            docs.format_docx(str(other), {"font": "Arial"})


class CreateWithFormatTests(KaraTestCase, unittest.TestCase):
    def test_format_applied_on_create(self):
        path = Path(self.tmp) / "styled.docx"
        docs.create_docx(str(path), "Документ", [{"type": "paragraph", "text": "Текст"}], format={
            "font": "Times New Roman", "size": 14, "align": "justify",
            "line_spacing": 1.5, "margins": {"top": 3, "left": 2},
            "page_numbers": True, "heading_numbering": True,
        })
        doc = Document(str(path))
        self.assertEqual(doc.styles["Normal"].font.name, "Times New Roman")
        self.assertEqual(doc.styles["Normal"].font.size.pt, 14)
        self.assertAlmostEqual(doc.sections[0].top_margin.cm, 3.0, places=1)
        self.assertIn("PAGE", doc.sections[0].footer.paragraphs[0]._p.xml)
        self.assertIsNotNone(doc.styles["Heading 1"].element.pPr.find(qn("w:numPr")))

    def test_negative_control_without_format(self):
        path = Path(self.tmp) / "plain.docx"
        docs.create_docx(str(path), "Документ", [{"type": "paragraph", "text": "Текст"}])
        doc = Document(str(path))
        self.assertIsNone(doc.styles["Normal"].font.name, "без format шрифт не задан")
        self.assertAlmostEqual(doc.sections[0].top_margin.cm, 2.54, places=1)  # Letter
        self.assertIsNone(doc.styles["Heading 1"].element.pPr.find(qn("w:numPr")))
        self.assertNotIn("PAGE", doc.sections[0].footer.paragraphs[0]._p.xml)

    def test_create_from_gost_template(self):
        path = Path(self.tmp) / "gost.docx"
        docs.create_docx(str(path), "Отчёт", [
            {"type": "heading", "text": "Введение", "level": 1},
            {"type": "paragraph", "text": "Текст."},
        ], template="gost")
        doc = Document(str(path))
        self.assertEqual(doc.styles["Normal"].font.name, "Times New Roman")
        self.assertEqual(doc.styles["Normal"].font.size.pt, 14)
        self.assertAlmostEqual(doc.sections[0].top_margin.cm, 3.0, places=1)
        texts = "\n".join(paragraph.text for paragraph in doc.paragraphs)
        self.assertIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", texts)
        self.assertIn("Введение", texts)

    def test_custom_template_path(self):
        template = Path(self.tmp) / "свой шаблон.docx"
        source = Document()
        source.add_paragraph("Мой шаблон")
        source.save(str(template))
        path = Path(self.tmp) / "из шаблона.docx"
        docs.create_docx(str(path), "", [{"type": "paragraph", "text": "Текст"}],
                         template=str(template))
        self.assertIn("Мой шаблон", "\n".join(p.text for p in Document(str(path)).paragraphs))

    def test_missing_template(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(Path(self.tmp) / "x.docx"), "T", [],
                             template=str(Path(self.tmp) / "нет.docx"))

    def test_template_and_format_together(self):
        path = Path(self.tmp) / "gost_custom.docx"
        docs.create_docx(str(path), "Отчёт", [], template="gost",
                         format={"font": "Arial", "size": 12})
        doc = Document(str(path))
        self.assertEqual(doc.styles["Normal"].font.name, "Arial")
        self.assertEqual(doc.styles["Normal"].font.size.pt, 12)


class NewBlockTests(KaraTestCase, unittest.TestCase):
    def make_image(self, name="pic.png", size=(200, 100)):
        path = Path(self.tmp) / name
        Image.new("RGB", size, (20, 120, 200)).save(path)
        return path

    def test_page_break_block(self):
        path = Path(self.tmp) / "break.docx"
        docs.create_docx(str(path), "T", [
            {"type": "paragraph", "text": "Раз"},
            {"type": "page_break"},
            {"type": "paragraph", "text": "Два"},
        ])
        self.assertIn('w:type="page"', part(path, "word/document.xml"))

    def test_page_break_block_alone(self):
        path = Path(self.tmp) / "break2.docx"
        docs.create_docx(str(path), "", [{"type": "page_break"}])
        self.assertIn("w:br", part(path, "word/document.xml"))

    def test_image_block_with_width_and_caption(self):
        image = self.make_image()
        path = Path(self.tmp) / "image.docx"
        docs.create_docx(str(path), "T", [
            {"type": "image", "path": str(image), "width": 8, "caption": "Рисунок 1. Схема"},
        ])
        doc = Document(str(path))
        self.assertEqual(len(doc.inline_shapes), 1)
        self.assertAlmostEqual(doc.inline_shapes[0].width.cm, 8.0, places=1)
        self.assertIn("Рисунок 1. Схема", "\n".join(paragraph.text for paragraph in doc.paragraphs))
        with zipfile.ZipFile(path) as archive:
            self.assertTrue(any("media" in name for name in archive.namelist()))

    def test_image_block_without_width(self):
        image = self.make_image()
        path = Path(self.tmp) / "image2.docx"
        docs.create_docx(str(path), "", [{"type": "image", "path": str(image)}])
        self.assertEqual(len(Document(str(path)).inline_shapes), 1)

    def test_image_block_without_path(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.create_docx(str(Path(self.tmp) / "x.docx"), "", [{"type": "image"}])
        self.assertIn("path", str(ctx.exception))

    def test_image_block_missing_file(self):
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(Path(self.tmp) / "x.docx"), "",
                             [{"type": "image", "path": str(Path(self.tmp) / "нет.png")}])

    def test_image_block_not_an_image(self):
        fake = Path(self.tmp) / "не картинка.png"
        fake.write_text("это не png", encoding="utf-8")
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(Path(self.tmp) / "x.docx"), "",
                             [{"type": "image", "path": str(fake)}])

    def test_toc_block(self):
        path = Path(self.tmp) / "toc.docx"
        docs.create_docx(str(path), "T", [
            {"type": "toc", "depth": 2},
            {"type": "heading", "text": "Глава", "level": 1},
        ])
        self.assertIn("TOC", part(path, "word/document.xml"))
        doc = Document(str(path))
        self.assertIn("Содержание", [paragraph.text for paragraph in doc.paragraphs])

    def test_heading_with_numbering(self):
        path = Path(self.tmp) / "numbered.docx"
        docs.create_docx(str(path), "", [
            {"type": "heading", "text": "Глава", "level": 1, "numbering": True},
        ])
        doc = Document(str(path))
        paragraph = doc.paragraphs[0]
        self.assertIsNotNone(paragraph._p.pPr.find(qn("w:numPr")))
        self.assertEqual(paragraph.text, "Глава", "номер не пишется в текст")

    def test_footnote_block(self):
        path = Path(self.tmp) / "footnote.docx"
        docs.create_docx(str(path), "T", [
            {"type": "paragraph", "text": "Текст со сноской.",
             "footnote": "Источник: отчёт за 2026 год."},
        ])
        with zipfile.ZipFile(path) as archive:
            self.assertIn("word/footnotes.xml", archive.namelist())
            footnotes = archive.read("word/footnotes.xml").decode("utf-8")
            body = archive.read("word/document.xml").decode("utf-8")
            content_types = archive.read("[Content_Types].xml").decode("utf-8")
            rels = archive.read("word/_rels/document.xml.rels").decode("utf-8")
        self.assertIn("Источник: отчёт за 2026 год.", footnotes)
        self.assertIn("footnoteReference", body)
        self.assertIn('w:id="-1"', footnotes)
        self.assertIn('w:id="0"', footnotes)
        self.assertIn("footnotes", content_types)
        self.assertIn("footnotes", rels)
        self.assertTrue(Document(str(path)).paragraphs)

    def test_two_footnotes_have_different_ids(self):
        path = Path(self.tmp) / "two_footnotes.docx"
        docs.create_docx(str(path), "", [
            {"type": "paragraph", "text": "Раз", "footnote": "Первая сноска"},
            {"type": "paragraph", "text": "Два", "footnote": "Вторая сноска"},
        ])
        with zipfile.ZipFile(path) as archive:
            body = archive.read("word/document.xml").decode("utf-8")
            footnotes = archive.read("word/footnotes.xml").decode("utf-8")
        self.assertIn('w:id="1"', body)
        self.assertIn('w:id="2"', body)
        self.assertIn("Первая сноска", footnotes)
        self.assertIn("Вторая сноска", footnotes)

    def test_empty_footnote_is_ignored(self):
        path = Path(self.tmp) / "empty_footnote.docx"
        docs.create_docx(str(path), "", [
            {"type": "paragraph", "text": "Текст", "footnote": "   "},
        ])
        with zipfile.ZipFile(path) as archive:
            self.assertNotIn("word/footnotes.xml", archive.namelist())

    def test_footnote_in_document_from_template_with_footnotes(self):
        """Шаблон со сноской: часть сносок приходит «чужой» и должна расшириться."""
        template = Path(self.tmp) / "шаблон со сноской.docx"
        docs.create_docx(str(template), "", [
            {"type": "paragraph", "text": "Шаблонный текст", "footnote": "Сноска шаблона"},
        ])
        path = Path(self.tmp) / "из шаблона со сноской.docx"
        docs.create_docx(str(path), "", [
            {"type": "paragraph", "text": "Новый текст", "footnote": "Новая сноска"},
        ], template=str(template))
        with zipfile.ZipFile(path) as archive:
            footnotes = archive.read("word/footnotes.xml").decode("utf-8")
            body = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("Сноска шаблона", footnotes)
        self.assertIn("Новая сноска", footnotes)
        self.assertIn('w:id="2"', footnotes)
        self.assertTrue(Document(str(path)).paragraphs)

    def test_unknown_block_type_lists_new_types(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.create_docx(str(Path(self.tmp) / "x.docx"), "", [{"type": "video"}])
        message = str(ctx.exception)
        for kind in ("page_break", "image", "toc"):
            self.assertIn(kind, message)


class EditOperationsTests(KaraTestCase, unittest.TestCase):
    def make_source(self):
        path = Path(self.tmp) / "src.docx"
        docs.create_docx(str(path), "Исходник", [
            {"type": "heading", "text": "Глава", "level": 1},
            {"type": "paragraph", "text": "Текст главы."},
        ])
        return path

    def edit(self, edits, name="out.docx"):
        return docs.edit_docx(str(self.make_source()), str(Path(self.tmp) / name), edits)

    def test_format_op(self):
        result = self.edit([{"op": "format", "format": {"font": "Arial", "size": 11}}])
        doc = Document(result)
        self.assertEqual(doc.styles["Normal"].font.name, "Arial")

    def test_page_break_op(self):
        result = self.edit([{"op": "page_break"}, {"op": "append_paragraph", "text": "Дальше"}])
        self.assertIn('w:type="page"', part(Path(result), "word/document.xml"))

    def test_image_op(self):
        image = Path(self.tmp) / "pic.png"
        Image.new("RGB", (100, 50), (0, 0, 0)).save(image)
        result = self.edit([{"op": "image", "path": str(image), "width": 5}])
        doc = Document(result)
        self.assertEqual(len(doc.inline_shapes), 1)
        self.assertAlmostEqual(doc.inline_shapes[0].width.cm, 5.0, places=1)

    def test_toc_op(self):
        result = self.edit([{"op": "toc", "depth": 2, "title": "Оглавление"}])
        body = part(Path(result), "word/document.xml")
        self.assertIn("TOC", body)
        self.assertIn("Оглавление", "\n".join(p.text for p in Document(result).paragraphs))

    def test_set_font_op(self):
        result = self.edit([{"op": "set_font", "name": "Georgia", "size": 13, "color": "FF0000"}])
        normal = Document(result).styles["Normal"]
        self.assertEqual(normal.font.name, "Georgia")
        self.assertEqual(normal.font.size.pt, 13)
        self.assertEqual(str(normal.font.color.rgb), "FF0000")

    def test_set_font_without_values(self):
        with self.assertRaises(docs.DocError):
            self.edit([{"op": "set_font"}])

    def test_set_margins_op(self):
        result = self.edit([{"op": "set_margins", "top": 2.5, "left": 3}])
        section = Document(result).sections[0]
        self.assertAlmostEqual(section.top_margin.cm, 2.5, places=1)
        self.assertAlmostEqual(section.left_margin.cm, 3.0, places=1)

    def test_set_margins_without_values(self):
        with self.assertRaises(docs.DocError):
            self.edit([{"op": "set_margins"}])

    def test_set_page_op(self):
        result = self.edit([{"op": "set_page", "size": "A4", "orientation": "landscape"}])
        section = Document(result).sections[0]
        self.assertAlmostEqual(section.page_width.cm, 29.7, places=1)

    def test_set_page_without_values(self):
        with self.assertRaises(docs.DocError):
            self.edit([{"op": "set_page"}])

    def test_set_spacing_op(self):
        result = self.edit([{"op": "set_spacing", "line_spacing": 2, "before": 3, "after": 6}])
        fmt = Document(result).styles["Normal"].paragraph_format
        self.assertEqual(fmt.line_spacing, 2.0)
        self.assertEqual(fmt.space_before.pt, 3)
        self.assertEqual(fmt.space_after.pt, 6)

    def test_set_spacing_exact_points(self):
        result = self.edit([{"op": "set_spacing", "line_spacing": 20}])
        self.assertEqual(Document(result).styles["Normal"].paragraph_format.line_spacing.pt, 20)

    def test_set_spacing_without_values(self):
        with self.assertRaises(docs.DocError):
            self.edit([{"op": "set_spacing"}])

    def test_set_alignment_op(self):
        result = self.edit([{"op": "set_alignment", "align": "center"}])
        self.assertEqual(int(Document(result).styles["Normal"].paragraph_format.alignment),
                         int(docs._api().WD_ALIGN_PARAGRAPH.CENTER))

    def test_set_alignment_without_value(self):
        with self.assertRaises(docs.DocError):
            self.edit([{"op": "set_alignment"}])

    def test_set_indent_op(self):
        result = self.edit([{"op": "set_indent", "first_line": 2.0}])
        self.assertAlmostEqual(
            Document(result).styles["Normal"].paragraph_format.first_line_indent.cm, 2.0, places=1)

    def test_set_indent_without_value(self):
        with self.assertRaises(docs.DocError):
            self.edit([{"op": "set_indent"}])

    def test_format_op_without_spec(self):
        with self.assertRaises(docs.DocError):
            self.edit([{"op": "format"}])

    def test_unknown_op_lists_new_operations(self):
        with self.assertRaises(docs.DocError) as ctx:
            self.edit([{"op": "delete_all"}])
        message = str(ctx.exception)
        for op in ("format", "page_break", "image", "toc", "set_font", "set_margins",
                   "set_page", "set_spacing", "set_alignment", "set_indent"):
            self.assertIn(op, message)

    def test_source_is_not_modified(self):
        source = self.make_source()
        before = source.read_bytes()
        docs.edit_docx(str(source), str(Path(self.tmp) / "out.docx"),
                       [{"op": "set_font", "name": "Arial"}])
        self.assertEqual(source.read_bytes(), before)


class GostPresetTests(KaraTestCase, unittest.TestCase):
    """style="gost" разворачивается в ГОСТ-набор (1.8.0).

    Раньше «оформить по ГОСТ» для готового документа было недоступно: style
    понимался только как имя стиля Word, и Кара получала «нет стиля 'gost'».
    """

    def make_doc(self):
        doc = Document()
        doc.add_paragraph("Просто текст")
        doc.add_heading("Заголовок", level=1)
        return doc

    def test_style_gost_survives_normalization(self):
        self.assertEqual(docs.normalize_format({"style": "gost"})["style"], "gost")

    def test_preset_is_used_only_for_gost(self):
        self.assertIsNone(docs._gost_preset({"style": "Normal"}))
        self.assertIsNone(docs._gost_preset({}))

    def test_preset_expands_to_gost_values(self):
        preset = docs._gost_preset({"style": "gost"})
        self.assertEqual(preset["style"], "Normal")
        self.assertEqual(preset["font"], "Times New Roman")
        self.assertEqual(preset["size"], 14.0)
        self.assertEqual(preset["align"], "justify")
        self.assertEqual(preset["line_spacing"], 1.5)
        self.assertEqual(preset["first_line_indent"], 1.25)
        self.assertEqual(preset["margins"],
                         {"top": 3.0, "right": 1.5, "bottom": 2.0, "left": 2.0})
        self.assertEqual(preset["page_size"], "a4")
        self.assertTrue(preset["page_numbers"])
        self.assertTrue(preset["heading_numbering"])
        self.assertTrue(preset["chapter_page_break"])

    def test_explicit_fields_override_preset(self):
        preset = docs._gost_preset({"style": "gost", "font": "Georgia", "size": 12})
        self.assertEqual(preset["font"], "Georgia")
        self.assertEqual(preset["size"], 12)

    def test_margins_merge_side_by_side(self):
        preset = docs._gost_preset({"style": "gost", "margins": {"top": 2}})
        self.assertEqual(preset["margins"],
                         {"top": 2.0, "right": 1.5, "bottom": 2.0, "left": 2.0})

    def test_russian_alias(self):
        preset = docs._gost_preset({"style": "ГОСТ"})
        self.assertEqual(preset["font"], "Times New Roman")

    def test_apply_gost_to_existing_document(self):
        doc = docs.apply_docx_format(self.make_doc(), {"style": "gost"})
        normal = doc.styles["Normal"]
        self.assertEqual(normal.font.name, "Times New Roman")
        self.assertEqual(normal.font.size.pt, 14)
        section = doc.sections[0]
        self.assertAlmostEqual(section.top_margin.cm, 3.0, places=1)
        self.assertAlmostEqual(section.right_margin.cm, 1.5, places=1)
        self.assertAlmostEqual(section.bottom_margin.cm, 2.0, places=1)
        self.assertAlmostEqual(section.left_margin.cm, 2.0, places=1)
        self.assertAlmostEqual(section.page_width.cm, 21.0, places=1)
        self.assertIn("numPr", doc.styles["Heading 1"].element.xml)
        self.assertIn("PAGE", section.footer._element.xml)

    def test_format_docx_in_place_with_gost(self):
        path = Path(self.tmp) / "gost.docx"
        docs.create_docx(str(path), "Документ", [{"type": "paragraph", "text": "Текст"}])
        docs.format_docx(str(path), {"style": "gost"})
        doc = Document(str(path))
        self.assertEqual(doc.styles["Normal"].font.name, "Times New Roman")
        self.assertAlmostEqual(doc.sections[0].top_margin.cm, 3.0, places=1)

    def test_without_gost_no_gost_properties(self):
        doc = docs.apply_docx_format(self.make_doc(), {"font": "Arial"})
        self.assertEqual(doc.styles["Normal"].font.name, "Arial")
        self.assertNotAlmostEqual(doc.sections[0].top_margin.cm, 3.0, places=1)


class NormalizeTitlePageTests(KaraTestCase, unittest.TestCase):
    def test_none_means_keep_template(self):
        self.assertIsNone(docs.normalize_title_page(None))

    def test_flags(self):
        self.assertEqual(docs.normalize_title_page(False), "none")
        self.assertEqual(docs.normalize_title_page(True), "placeholders")

    def test_string_modes(self):
        for value, expected in (
            ("empty", "empty"), ("пустой", "empty"), ("none", "none"),
            ("без титула", "none"), ("placeholders", "placeholders"),
        ):
            with self.subTest(value=value):
                self.assertEqual(docs.normalize_title_page(value), expected)

    def test_dict_with_mode(self):
        self.assertEqual(docs.normalize_title_page({"mode": "none"}), "none")
        self.assertEqual(docs.normalize_title_page({"mode": "empty"}), "empty")

    def test_dict_with_fields(self):
        result = docs.normalize_title_page({
            "organization": "ООО Ромашка", "topic": "Тема", "author": "", "kind": "ОТЧЁТ",
        })
        self.assertEqual(result, {"organization": "ООО Ромашка", "topic": "Тема", "kind": "ОТЧЁТ"})

    def test_unknown_field_refused(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.normalize_title_page({"hacked": 1})
        self.assertIn("hacked", str(ctx.exception))

    def test_empty_dict_refused(self):
        with self.assertRaises(docs.DocError):
            docs.normalize_title_page({})

    def test_garbage_refused(self):
        with self.assertRaises(docs.DocError):
            docs.normalize_title_page("как получится")


class TitlePageDocsTests(KaraTestCase, unittest.TestCase):
    def create(self, name, **kwargs):
        path = Path(self.tmp) / name
        docs.create_docx(str(path), "Заголовок", [{"type": "paragraph", "text": "Тело."}],
                         template="gost", **kwargs)
        return path

    def texts(self, path):
        return [paragraph.text for paragraph in Document(str(path)).paragraphs
                if paragraph.text.strip()]

    def test_default_keeps_template_placeholders(self):
        texts = self.texts(self.create("default.docx"))
        self.assertIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", texts)

    def test_empty_title_page(self):
        texts = self.texts(self.create("empty.docx", title_page="empty"))
        self.assertEqual(texts, ["Заголовок", "Тело."])

    def test_no_title_page(self):
        path = self.create("none.docx", title_page="none")
        self.assertEqual(self.texts(path), ["Заголовок", "Тело."])
        self.assertEqual(len(Document(str(path)).paragraphs), 2)
        self.assertNotIn('w:type="page"', Document(str(path)).element.body.xml)

    def test_empty_title_page_still_has_a_page(self):
        path = self.create("empty_page.docx", title_page="empty")
        body = Document(str(path)).element.body.xml
        self.assertIn('w:type="page"', body)

    def test_filled_title_page(self):
        texts = self.texts(self.create("filled.docx", title_page={
            "organization": "ООО Ромашка", "topic": "Итоги года", "author": "Иванов И.И.",
        }))
        for expected in ("ООО Ромашка", "на тему: «Итоги года»", "Выполнил: Иванов И.И."):
            self.assertIn(expected, texts)
        self.assertNotIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", texts)
        self.assertNotIn("ТЕМА ДОКУМЕНТА", texts)

    def test_title_page_without_template_refused(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.create_docx(str(Path(self.tmp) / "x.docx"), "T", [], title_page="empty")
        self.assertIn("gost", str(ctx.exception))

    def test_title_page_with_custom_template_refused(self):
        template = Path(self.tmp) / "свой.docx"
        Document().save(str(template))
        with self.assertRaises(docs.DocError):
            docs.create_docx(str(Path(self.tmp) / "x.docx"), "T", [],
                             template=str(template), title_page="empty")

    def test_gost_style_in_format_uses_template(self):
        path = Path(self.tmp) / "style.docx"
        docs.create_docx(str(path), "T", [{"type": "paragraph", "text": "Тело."}],
                         format={"style": "gost", "font": "Arial"}, title_page="none")
        doc = Document(str(path))
        self.assertEqual(doc.styles["Normal"].font.name, "Arial")
        self.assertEqual(len(doc.paragraphs), 2, "титула быть не должно")

    def test_gost_style_without_title_page_keeps_placeholders(self):
        # create_docx сам по себе не подставляет "empty": это решение слоя
        # инструментов (main.py), здесь проверяем совместимость.
        path = Path(self.tmp) / "style_placeholders.docx"
        docs.create_docx(str(path), "T", [], format={"style": "gost"})
        self.assertIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", self.texts(path))


if __name__ == "__main__":
    unittest.main()
