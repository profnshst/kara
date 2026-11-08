# -*- coding: utf-8 -*-
"""Тесты оформления Excel (task-56): xlsx_write(..., format=...).

Герметично: openpyxl читает сохранённый файл и проверяет реальные свойства.
"""

import unittest
from pathlib import Path

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
import openpyxl

from core import docs

EXPECTED_KEYS = {"cells", "ranges", "widths", "heights", "merge", "freeze", "autofilter"}
EXPECTED_CELL_KEYS = {"bold", "italic", "size", "font", "color", "fill", "align",
                      "wrap", "number_format", "border"}


class XlsxFormatContractTests(KaraTestCase, unittest.TestCase):
    def test_format_keys(self):
        self.assertEqual(set(docs.XLSX_FORMAT_KEYS), EXPECTED_KEYS)

    def test_cell_keys(self):
        self.assertEqual(set(docs.XLSX_CELL_KEYS), EXPECTED_CELL_KEYS)

    def test_unknown_format_key(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.xlsx_write(str(Path(self.tmp) / "x.xlsx"), "Лист", {"A1": 1},
                            format={"hacked": 1})
        self.assertIn("hacked", str(ctx.exception))

    def test_unknown_cell_property(self):
        with self.assertRaises(docs.DocError) as ctx:
            docs.xlsx_write(str(Path(self.tmp) / "x.xlsx"), "Лист", {"A1": 1},
                            format={"cells": {"A1": {"blink": True}}})
        self.assertIn("blink", str(ctx.exception))

    def test_format_not_a_dict(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(Path(self.tmp) / "x.xlsx"), "Лист", {"A1": 1}, format="жирный")


class XlsxCellTests(KaraTestCase, unittest.TestCase):
    def write(self, name, cells=None, fmt=None, sheet="Лист"):
        path = Path(self.tmp) / name
        docs.xlsx_write(str(path), sheet, cells or {"A1": "Товар", "B1": "Цена"}, format=fmt)
        return path

    def test_bold_and_size_and_font(self):
        path = self.write("cell.xlsx", fmt={"cells": {
            "A1": {"bold": True, "size": 14, "font": "Calibri", "italic": True},
        }})
        cell = openpyxl.load_workbook(str(path))["Лист"]["A1"]
        self.assertTrue(cell.font.bold)
        self.assertTrue(cell.font.italic)
        self.assertEqual(cell.font.size, 14)
        self.assertEqual(cell.font.name, "Calibri")

    def test_color_and_fill(self):
        path = self.write("color.xlsx", fmt={"cells": {
            "A1": {"color": "FFFFFF", "fill": "1F3864"},
        }})
        cell = openpyxl.load_workbook(str(path))["Лист"]["A1"]
        self.assertTrue(str(cell.font.color.rgb).endswith("FFFFFF"))
        self.assertTrue(str(cell.fill.start_color.rgb).endswith("1F3864"))
        self.assertEqual(cell.fill.fill_type, "solid")

    def test_align_and_wrap(self):
        path = self.write("align.xlsx", fmt={"cells": {
            "A1": {"align": "center", "wrap": True},
        }})
        cell = openpyxl.load_workbook(str(path))["Лист"]["A1"]
        self.assertEqual(cell.alignment.horizontal, "center")
        self.assertTrue(cell.alignment.wrap_text)

    def test_number_format(self):
        path = self.write("number.xlsx", cells={"B2": 1500},
                          fmt={"cells": {"B2": {"number_format": "#,##0 ₽"}}})
        cell = openpyxl.load_workbook(str(path))["Лист"]["B2"]
        self.assertEqual(cell.number_format, "#,##0 ₽")

    def test_border_true(self):
        path = self.write("border.xlsx", fmt={"cells": {"A1": {"border": True}}})
        cell = openpyxl.load_workbook(str(path))["Лист"]["A1"]
        for side in ("top", "bottom", "left", "right"):
            self.assertEqual(getattr(cell.border, side).style, "thin", side)

    def test_border_style_name(self):
        path = self.write("border2.xlsx", fmt={"cells": {"A1": {"border": "medium"}}})
        cell = openpyxl.load_workbook(str(path))["Лист"]["A1"]
        self.assertEqual(cell.border.top.style, "medium")

    def test_border_per_side_dict(self):
        path = self.write("border3.xlsx", fmt={"cells": {
            "A1": {"border": {"style": "thin", "top": "thick", "bottom": {"style": "double"}}},
        }})
        cell = openpyxl.load_workbook(str(path))["Лист"]["A1"]
        self.assertEqual(cell.border.top.style, "thick")
        self.assertEqual(cell.border.bottom.style, "double")
        self.assertEqual(cell.border.left.style, "thin")

    def test_bad_border_style(self):
        with self.assertRaises(docs.DocError):
            self.write("bad_border.xlsx", fmt={"cells": {"A1": {"border": "zigzag"}}})

    def test_bad_color(self):
        with self.assertRaises(docs.DocError):
            self.write("bad_color.xlsx", fmt={"cells": {"A1": {"fill": "не цвет"}}})

    def test_bad_align(self):
        with self.assertRaises(docs.DocError):
            self.write("bad_align.xlsx", fmt={"cells": {"A1": {"align": "по диагонали"}}})

    def test_bad_number_format(self):
        with self.assertRaises(docs.DocError):
            self.write("bad_nf.xlsx", fmt={"cells": {"A1": {"number_format": "  "}}})

    def test_empty_cell_props(self):
        with self.assertRaises(docs.DocError):
            self.write("empty.xlsx", fmt={"cells": {"A1": {}}})


class XlsxRangeAndSheetTests(KaraTestCase, unittest.TestCase):
    def test_ranges_apply_to_all_cells(self):
        path = Path(self.tmp) / "range.xlsx"
        docs.xlsx_write(str(path), "Лист", {
            "A1": "h1", "B1": "h2", "C1": "h3", "A2": 1,
        }, format={"ranges": {"A1:C1": {"bold": True, "fill": "DDDDDD"}}})
        sheet = openpyxl.load_workbook(str(path))["Лист"]
        for coordinate in ("A1", "B1", "C1"):
            with self.subTest(coordinate=coordinate):
                self.assertTrue(sheet[coordinate].font.bold)
                self.assertTrue(str(sheet[coordinate].fill.start_color.rgb).endswith("DDDDDD"))
        self.assertFalse(sheet["A2"].font.bold)

    def test_column_widths(self):
        path = Path(self.tmp) / "widths.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": 1},
                        format={"widths": {"A": 25, "b": 14}})
        sheet = openpyxl.load_workbook(str(path))["Лист"]
        self.assertAlmostEqual(sheet.column_dimensions["A"].width, 25.0, places=1)
        self.assertAlmostEqual(sheet.column_dimensions["B"].width, 14.0, places=1)

    def test_row_heights(self):
        path = Path(self.tmp) / "heights.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": 1}, format={"heights": {"1": 30}})
        sheet = openpyxl.load_workbook(str(path))["Лист"]
        self.assertAlmostEqual(sheet.row_dimensions[1].height, 30.0, places=1)

    def test_bad_row_number(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(Path(self.tmp) / "x.xlsx"), "Лист", {"A1": 1},
                            format={"heights": {"первая": 20}})

    def test_bad_width(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(Path(self.tmp) / "x.xlsx"), "Лист", {"A1": 1},
                            format={"widths": {"A": "широкая"}})

    def test_merge(self):
        path = Path(self.tmp) / "merge.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "Итого", "B1": 1},
                        format={"merge": ["A1:C1"]})
        sheet = openpyxl.load_workbook(str(path))["Лист"]
        self.assertEqual([str(item) for item in sheet.merged_cells.ranges], ["A1:C1"])
        self.assertEqual(sheet["A1"].value, "Итого")

    def test_bad_merge(self):
        with self.assertRaises(docs.DocError):
            docs.xlsx_write(str(Path(self.tmp) / "x.xlsx"), "Лист", {"A1": 1},
                            format={"merge": ["не диапазон"]})

    def test_freeze(self):
        path = Path(self.tmp) / "freeze.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "h", "A2": 1}, format={"freeze": "A2"})
        self.assertEqual(openpyxl.load_workbook(str(path))["Лист"].freeze_panes, "A2")

    def test_autofilter(self):
        path = Path(self.tmp) / "filter.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "h", "B1": "h2", "A2": 1},
                        format={"autofilter": "A1:B2"})
        self.assertEqual(openpyxl.load_workbook(str(path))["Лист"].auto_filter.ref, "A1:B2")

    def test_all_features_together(self):
        path = Path(self.tmp) / "full.xlsx"
        docs.xlsx_write(str(path), "Отчёт", {
            "A1": "Товар", "B1": "Цена", "A2": "Болт", "B2": 1500,
        }, format={
            "cells": {"A1": {"bold": True, "fill": "1F3864", "color": "FFFFFF"}},
            "ranges": {"B2:B2": {"number_format": "#,##0", "align": "right"}},
            "widths": {"A": 20},
            "heights": {"1": 24},
            "merge": ["A4:C4"],
            "freeze": "A2",
            "autofilter": "A1:B2",
        })
        sheet = openpyxl.load_workbook(str(path))["Отчёт"]
        self.assertTrue(sheet["A1"].font.bold)
        self.assertEqual(sheet["B2"].number_format, "#,##0")
        self.assertEqual(sheet.column_dimensions["A"].width, 20.0)
        self.assertEqual(sheet.freeze_panes, "A2")
        self.assertEqual(sheet.auto_filter.ref, "A1:B2")

    def test_negative_control_without_format(self):
        path = Path(self.tmp) / "plain.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "Товар", "B2": 1500})
        sheet = openpyxl.load_workbook(str(path))["Лист"]
        self.assertFalse(sheet["A1"].font.bold)
        self.assertIsNone(sheet["A1"].fill.fill_type)
        # Ширина колонки осталась стандартной (у openpyxl это 13.0), а не 25.
        self.assertAlmostEqual(sheet.column_dimensions["A"].width, 13.0, places=1)
        self.assertIsNone(sheet.row_dimensions[1].height)
        self.assertIsNone(sheet.freeze_panes)
        self.assertIsNone(sheet.auto_filter.ref)
        self.assertEqual(list(sheet.merged_cells.ranges), [])

    def test_formatting_existing_file_keeps_values(self):
        path = Path(self.tmp) / "existing.xlsx"
        docs.xlsx_write(str(path), "Лист", {"A1": "старое", "A2": 42})
        docs.xlsx_write(str(path), "Лист", {"A1": "новое"},
                        format={"cells": {"A2": {"bold": True}}})
        sheet = openpyxl.load_workbook(str(path))["Лист"]
        self.assertEqual(sheet["A1"].value, "новое")
        self.assertEqual(sheet["A2"].value, 42)
        self.assertTrue(sheet["A2"].font.bold)

    def test_format_with_formulas(self):
        path = Path(self.tmp) / "formula.xlsx"
        docs.xlsx_write(str(path), "Лист", {
            "A1": 10, "A2": 20, "A3": {"formula": "=SUM(A1:A2)"},
        }, format={"cells": {"A3": {"bold": True, "fill": "FFFF00"}}})
        sheet = openpyxl.load_workbook(str(path))["Лист"]
        self.assertEqual(sheet["A3"].value, "=SUM(A1:A2)")
        self.assertTrue(sheet["A3"].font.bold)


if __name__ == "__main__":
    unittest.main()
