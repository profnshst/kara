# -*- coding: utf-8 -*-
"""Тесты ГОСТ-шаблона (task-56): core/gost_template.py.

Герметично: без Word и COM, только python-docx и разбор XML.
"""

import os
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from docx import Document
from docx.oxml.ns import qn

from core import docs, gost_template


def read_part(path, name):
    with zipfile.ZipFile(path) as archive:
        return archive.read(name).decode("utf-8")


class TemplateBuildTests(KaraTestCase, unittest.TestCase):
    def test_build_returns_document(self):
        doc = gost_template.build_gost_template()
        self.assertIsNotNone(doc)
        self.assertTrue(doc.paragraphs, "у шаблона должен быть титульный лист")

    def test_page_is_a4(self):
        section = gost_template.build_gost_template().sections[0]
        self.assertAlmostEqual(section.page_width.cm, 21.0, places=1)
        self.assertAlmostEqual(section.page_height.cm, 29.7, places=1)

    def test_margins_are_gost(self):
        section = gost_template.build_gost_template().sections[0]
        self.assertAlmostEqual(section.top_margin.cm, 3.0, places=1)
        self.assertAlmostEqual(section.right_margin.cm, 1.5, places=1)
        self.assertAlmostEqual(section.bottom_margin.cm, 2.0, places=1)
        self.assertAlmostEqual(section.left_margin.cm, 2.0, places=1)

    def test_normal_style_font_and_size(self):
        normal = gost_template.build_gost_template().styles["Normal"]
        self.assertEqual(normal.font.name, "Times New Roman")
        self.assertEqual(normal.font.size.pt, 14)

    def test_normal_style_paragraph(self):
        fmt = gost_template.build_gost_template().styles["Normal"].paragraph_format
        self.assertEqual(fmt.line_spacing, 1.5)
        self.assertAlmostEqual(fmt.first_line_indent.cm, 1.25, places=1)
        self.assertEqual(int(fmt.alignment), int(docs._api().WD_ALIGN_PARAGRAPH.JUSTIFY))
        self.assertEqual(fmt.space_before.pt, 0)
        self.assertEqual(fmt.space_after.pt, 0)

    def test_headings_have_own_formatting(self):
        doc = gost_template.build_gost_template()
        for level in (1, 2, 3):
            with self.subTest(level=level):
                style = doc.styles["Heading %d" % level]
                self.assertEqual(style.font.name, "Times New Roman")
                self.assertEqual(style.font.size.pt, 14)
                self.assertTrue(style.font.bold)
                self.assertAlmostEqual(style.paragraph_format.first_line_indent.cm, 0.0, places=2)

    def test_headings_are_numbered(self):
        doc = gost_template.build_gost_template()
        num_ids = []
        for level in (1, 2, 3):
            with self.subTest(level=level):
                style = doc.styles["Heading %d" % level]
                numpr = style.element.pPr.find(qn("w:numPr"))
                self.assertIsNotNone(numpr, "у заголовка нет w:numPr")
                ilvl = numpr.find(qn("w:ilvl"))
                self.assertEqual(ilvl.get(qn("w:val")), str(level - 1))
                num_ids.append(numpr.find(qn("w:numId")).get(qn("w:val")))
        self.assertEqual(len(set(num_ids)), 1, "уровни должны ссылаться на один список")

    def test_numbering_xml_has_multilevel_list(self):
        doc = gost_template.build_gost_template()
        numbering = docs._numbering_root(doc, docs._api())
        patterns = []
        formats = set()
        for abstract in numbering.findall(qn("w:abstractNum")):
            for lvl in abstract.findall(qn("w:lvl")):
                text = lvl.find(qn("w:lvlText"))
                fmt = lvl.find(qn("w:numFmt"))
                if text is not None:
                    patterns.append(text.get(qn("w:val")))
                if fmt is not None:
                    formats.add(fmt.get(qn("w:val")))
        self.assertIn("%1.", patterns)
        self.assertIn("%1.%2.", patterns)
        self.assertIn("%1.%2.%3.", patterns)
        self.assertIn("decimal", formats)

    def test_footer_has_page_field(self):
        doc = gost_template.build_gost_template()
        footer_xml = doc.sections[0].footer.paragraphs[0]._p.xml
        self.assertIn("instrText", footer_xml)
        self.assertIn("PAGE", footer_xml)
        self.assertIn("fldChar", footer_xml)

    def test_title_page_has_no_page_number(self):
        section = gost_template.build_gost_template().sections[0]
        self.assertTrue(section.different_first_page_header_footer)
        self.assertEqual(section.first_page_footer.paragraphs[0].text.strip(), "")

    def test_title_page_has_placeholders_and_page_break(self):
        doc = gost_template.build_gost_template()
        text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
        self.assertIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", text)
        self.assertIn("ТЕМА ДОКУМЕНТА", text)
        body = doc.element.body.xml
        self.assertIn('w:type="page"', body)

    def test_update_fields_is_enabled(self):
        doc = gost_template.build_gost_template()
        self.assertIsNotNone(doc.settings.element.find(qn("w:updateFields")))

    def test_build_twice_is_stable(self):
        first = gost_template.build_gost_template()
        second = gost_template.build_gost_template()
        self.assertEqual(len(first.paragraphs), len(second.paragraphs))


class TemplateCacheTests(KaraTestCase, unittest.TestCase):
    def test_path_is_in_data_dir(self):
        expected = Path(self.data) / "templates" / "gost.docx"
        self.assertEqual(gost_template.template_path(), expected)

    def test_ensure_template_creates_file(self):
        path = gost_template.ensure_template()
        self.assertTrue(path.exists())
        self.assertGreater(path.stat().st_size, 1000)
        self.assertEqual(path, gost_template.template_path())

    def test_ensure_template_reuses_existing_file(self):
        path = gost_template.ensure_template()
        text = read_part(path, "word/styles.xml")
        with mock.patch.object(gost_template, "build_gost_template") as builder:
            again = gost_template.ensure_template()
        builder.assert_not_called()
        self.assertEqual(again, path)
        self.assertEqual(read_part(path, "word/styles.xml"), text)

    def test_owner_replaced_template_is_used_as_is(self):
        path = gost_template.template_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        custom = Document()
        custom.add_paragraph("Мой собственный шаблон")
        custom.save(str(path))
        before = path.read_bytes()
        self.assertEqual(gost_template.ensure_template(), path)
        self.assertEqual(path.read_bytes(), before, "шаблон владельца перезаписан")

    def test_empty_file_is_rebuilt(self):
        path = gost_template.template_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        result = gost_template.ensure_template()
        self.assertGreater(result.stat().st_size, 1000)

    def test_saved_template_is_valid_docx(self):
        path = gost_template.ensure_template()
        doc = Document(str(path))
        self.assertTrue(doc.sections)
        with zipfile.ZipFile(path) as archive:
            self.assertIn("word/document.xml", archive.namelist())

    def test_saved_template_has_no_temp_files(self):
        path = gost_template.ensure_template()
        leftovers = list(path.parent.glob("*.kara-tmp")) + list(path.parent.glob("*.kara-zip"))
        self.assertEqual(leftovers, [])

    def test_template_opens_as_document_and_can_be_used(self):
        path = gost_template.ensure_template()
        doc = Document(str(path))
        doc.add_heading("Заголовок", level=1)
        target = Path(self.tmp) / "from_template.docx"
        doc.save(str(target))
        self.assertTrue(target.exists())
        reopened = Document(str(target))
        self.assertEqual(reopened.paragraphs[-1].text, "Заголовок")

    def test_ensure_creates_directory(self):
        path = gost_template.template_path()
        self.assertFalse(path.parent.exists())
        gost_template.ensure_template()
        self.assertTrue(path.parent.is_dir())

    def test_ensure_template_error_is_doc_error(self):
        with mock.patch.object(gost_template, "build_gost_template", side_effect=RuntimeError("бум")):
            with self.assertRaises(Exception) as ctx:
                gost_template.ensure_template()
        self.assertNotIsInstance(ctx.exception, AssertionError)


if __name__ == "__main__":
    unittest.main()
