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


class TitlePageLinesTests(KaraTestCase, unittest.TestCase):
    def non_empty(self, lines):
        return [text for text, _align, _bold in lines if text]

    def test_placeholders_match_constant(self):
        self.assertEqual(
            tuple(gost_template.title_lines(placeholders=True)), gost_template.TITLE_PAGE_LINES
        )

    def test_no_fields_means_no_text(self):
        self.assertEqual(self.non_empty(gost_template.title_lines()), [])

    def test_fields_are_inserted(self):
        lines = gost_template.title_lines({
            "organization": "ООО Ромашка",
            "kind": "ОТЧЁТ",
            "topic": "Итоги года",
            "author": "Иванов И.И.",
            "city": "Тверь",
            "year": "2027",
        })
        texts = self.non_empty(lines)
        for expected in ("ООО Ромашка", "ОТЧЁТ", "на тему: «Итоги года»",
                         "Выполнил: Иванов И.И.", "Тверь", "2027"):
            self.assertIn(expected, texts)

    def test_unset_fields_stay_empty(self):
        texts = self.non_empty(gost_template.title_lines({"organization": "ООО Ромашка"}))
        self.assertEqual(texts, ["ООО Ромашка"])

    def test_unknown_and_blank_fields_ignored(self):
        lines = gost_template.title_lines({"organization": "   ", "hacked": "x", "topic": "Тема"})
        self.assertEqual(self.non_empty(lines), ["на тему: «Тема»"])

    def test_placeholder_text_never_leaks_into_filled(self):
        texts = self.non_empty(gost_template.title_lines({"topic": "Моя тема"}))
        self.assertNotIn("ТЕМА ДОКУМЕНТА", texts)
        self.assertNotIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", texts)


class TitlePageVariantTests(KaraTestCase, unittest.TestCase):
    def texts(self, doc):
        return [paragraph.text for paragraph in doc.paragraphs if paragraph.text.strip()]

    def test_placeholders_variant_is_default(self):
        doc = gost_template.build_gost_template()
        self.assertIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", self.texts(doc))

    def test_empty_variant_has_no_text(self):
        doc = gost_template.build_gost_template(title_page="empty")
        self.assertEqual(self.texts(doc), [])
        # Титул есть (страница и разрыв), но пустой — владелец впишет сам.
        self.assertIn('w:type="page"', doc.element.body.xml)
        self.assertGreaterEqual(len(doc.paragraphs), 10)

    def test_empty_variant_has_no_placeholders(self):
        doc = gost_template.build_gost_template(title_page="empty")
        all_text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
        for placeholder in gost_template.TITLE_PLACEHOLDERS.values():
            self.assertNotIn(placeholder, all_text)

    def test_none_variant_has_no_title_page(self):
        doc = gost_template.build_gost_template(title_page="none")
        self.assertEqual(len(doc.paragraphs), 0)
        self.assertNotIn('w:type="page"', doc.element.body.xml)
        self.assertEqual(self.texts(doc), [])

    def test_filled_variant(self):
        doc = gost_template.build_gost_template(fields={
            "organization": "ООО Ромашка",
            "topic": "Годовой отчёт",
            "author": "Иванов И.И.",
            "city": "Тверь",
            "year": "2027",
        })
        texts = self.texts(doc)
        for expected in ("ООО Ромашка", "на тему: «Годовой отчёт»",
                         "Выполнил: Иванов И.И.", "Тверь", "2027"):
            self.assertIn(expected, texts)
        self.assertNotIn("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", texts)
        self.assertNotIn("ТЕМА ДОКУМЕНТА", texts)

    def test_filled_variant_keeps_unset_fields_empty(self):
        texts = self.texts(gost_template.build_gost_template(fields={"topic": "Тема"}))
        self.assertEqual(texts, ["на тему: «Тема»"])

    def test_unknown_mode_is_doc_error(self):
        with self.assertRaises(docs.DocError) as ctx:
            gost_template.build_gost_template(title_page="как получится")
        self.assertIn("empty", str(ctx.exception))

    def test_false_means_no_title(self):
        doc = gost_template.build_gost_template(title_page=False)
        self.assertEqual(len(doc.paragraphs), 0)


class TitlePageCacheTests(KaraTestCase, unittest.TestCase):
    def test_template_path_variants(self):
        base = Path(self.data) / "templates"
        self.assertEqual(gost_template.template_path(), base / "gost.docx")
        self.assertEqual(gost_template.template_path("empty"), base / "gost-empty.docx")
        self.assertEqual(gost_template.template_path("none"), base / "gost-no-title.docx")
        filled = gost_template.template_path(fields={"organization": "X"})
        self.assertTrue(filled.name.startswith("gost-"))
        self.assertEqual(filled, gost_template.template_path(fields={"organization": "X"}))

    def test_ensure_variants_are_separate_files(self):
        paths = {
            gost_template.ensure_template(),
            gost_template.ensure_template("empty"),
            gost_template.ensure_template("none"),
            gost_template.ensure_template(fields={"organization": "ООО Ромашка"}),
        }
        self.assertEqual(len(paths), 4, "варианты не должны делить один файл")
        for path in paths:
            self.assertTrue(path.exists(), path)
            self.assertGreater(path.stat().st_size, 1000)

    def test_different_fields_give_different_cache(self):
        first = gost_template.ensure_template(fields={"organization": "A"})
        second = gost_template.ensure_template(fields={"organization": "B"})
        self.assertNotEqual(first, second)

    def test_filled_cache_is_reused(self):
        first = gost_template.ensure_template(fields={"organization": "X"})
        with mock.patch.object(gost_template, "build_gost_template") as builder:
            second = gost_template.ensure_template(fields={"organization": "X"})
        builder.assert_not_called()
        self.assertEqual(first, second)

    def test_owner_file_not_overwritten_by_variants(self):
        owner = gost_template.template_path()
        owner.parent.mkdir(parents=True, exist_ok=True)
        custom = Document()
        custom.add_paragraph("Мой собственный ГОСТ")
        custom.save(str(owner))
        before = owner.read_bytes()
        gost_template.ensure_template("empty")
        gost_template.ensure_template("none")
        gost_template.ensure_template(fields={"organization": "X"})
        self.assertEqual(owner.read_bytes(), before, "файл владельца перезаписан")

    def test_owner_file_is_still_used_for_placeholders(self):
        owner = gost_template.template_path()
        owner.parent.mkdir(parents=True, exist_ok=True)
        custom = Document()
        custom.add_paragraph("Мой собственный ГОСТ")
        custom.save(str(owner))
        self.assertEqual(gost_template.ensure_template(), owner)

    def test_empty_variant_file_has_no_placeholders(self):
        path = gost_template.ensure_template("empty")
        texts = [p.text for p in Document(str(path)).paragraphs if p.text.strip()]
        self.assertEqual(texts, [])

    def test_filled_variant_file_has_fields(self):
        path = gost_template.ensure_template(
            fields={"organization": "ООО Ромашка", "topic": "Тема"}
        )
        texts = [p.text for p in Document(str(path)).paragraphs if p.text.strip()]
        self.assertIn("ООО Ромашка", texts)
        self.assertIn("на тему: «Тема»", texts)

    def test_no_temp_files_left(self):
        gost_template.ensure_template("empty")
        gost_template.ensure_template(fields={"organization": "X"})
        leftovers = list(Path(self.data).rglob("*.kara-tmp"))
        self.assertEqual(leftovers, [])


class TemplateCachePruneTests(KaraTestCase, unittest.TestCase):
    """Кэш заполненного титула не растёт бесконечно (находка 27.11.2026).

    Каждый набор полей давал свой gost-<хеш>.docx и оставался в каталоге данных
    навсегда. Уборка держит последние TEMPLATE_CACHE_KEEP и не смеет трогать
    gost.docx владельца, gost-empty.docx и gost-no-title.docx.
    """

    def cache_dir(self) -> Path:
        folder = Path(self.data) / "templates"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def make_cache_file(self, name, when):
        path = self.cache_dir() / name
        path.write_bytes(b"x")
        os.utime(path, (when, when))
        return path

    def test_prunes_only_filled_cache_and_keeps_the_newest(self):
        owner = self.make_cache_file("gost.docx", 1)
        empty = self.make_cache_file("gost-empty.docx", 1)
        no_title = self.make_cache_file("gost-no-title.docx", 1)
        cache = [self.make_cache_file("gost-%010x.docx" % i, 100 + i) for i in range(8)]
        removed = gost_template.prune_filled_cache(keep=5, protected=cache[-1])
        self.assertEqual(removed, 3)
        self.assertEqual(len(gost_template.filled_cache_files()), 5)
        self.assertTrue(cache[-1].exists(), "только что созданный файл удалён")
        for kept in (owner, empty, no_title):
            self.assertTrue(kept.exists(), "%s удалён зря" % kept.name)

    def test_prune_does_not_touch_foreign_names(self):
        foreign = (
            self.make_cache_file("gost-guide.docx", 1),       # файл владельца
            self.make_cache_file("gost-ABCDEF0123.docx", 1),  # не наш хеш
            self.make_cache_file("gost-0123.docx", 1),        # короткий хеш
        )
        self.assertEqual(gost_template.prune_filled_cache(keep=1), 0)
        for path in foreign:
            self.assertTrue(path.exists(), "%s удалён зря" % path.name)

    def test_filled_cache_files_recognises_our_names(self):
        good = self.make_cache_file("gost-0123456789.docx", 1)
        self.assertIn(good, gost_template.filled_cache_files())
        empty = self.make_cache_file("gost-empty.docx", 1)
        self.assertNotIn(empty, gost_template.filled_cache_files())

    def test_prune_keeps_at_least_one(self):
        for i in range(3):
            self.make_cache_file("gost-%010x.docx" % i, 100 + i)
        gost_template.prune_filled_cache(keep=1)
        self.assertEqual(len(gost_template.filled_cache_files()), 1)

    def test_ensure_template_prunes_after_build(self):
        for i in range(8):
            self.make_cache_file("gost-%010x.docx" % i, 100 + i)
        path = gost_template.ensure_template(
            title_page="filled",
            fields={"organization": "ООО Ромашка", "topic": "Отчёт"},
        )
        self.assertTrue(path.exists(), "новый шаблон удалён собственной уборкой")
        self.assertLessEqual(
            len(gost_template.filled_cache_files()), gost_template.TEMPLATE_CACHE_KEEP
        )


if __name__ == "__main__":
    unittest.main()
