# -*- coding: utf-8 -*-
"""«name» оконных инструментов — это название элемента, а не путь (баг 30.12.2026).

Живой экзамен: Кара вызвала ui_click(name="Проверить", window="экзамен UIA") — и
получила «Элемент „C:\\Users\\profn\\Documents\\Кара\\Проверить“ … не нашла.
Похожие: „Проверить“». Диспетчер разворачивал аргумент «name» в путь у ВСЕХ
инструментов. Теперь «name» — путь только у файловых (read_document,
edit_document, format_document, excel, office); у оконных это название элемента,
у find_files — маска, у voice_profile — имя человека.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import tools as T  # noqa: E402
from core.tools.dispatch import Dispatcher, ToolContext  # noqa: E402
from core.tools.registry import ToolSpec  # noqa: E402


def _spec(name: str) -> ToolSpec:
    return ToolSpec(name=name, description="", parameters={}, handler=lambda a, c: "", mode=T.MODE_READ)


class UiaNamePathTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.work = Path(self.tempdir) / "work"
        self.work.mkdir(parents=True, exist_ok=True)
        self.d = Dispatcher(ToolContext(workdir=self.work, mode=T.MODE_READ))

    def test_ui_click_name_is_not_a_path(self):
        prepared = self.d._check_bounds(
            _spec("ui_click"), {"name": "Проверить", "window": "экзамен UIA"}
        )
        self.assertEqual(prepared["name"], "Проверить",
                         "название кнопки нельзя превращать в путь")
        self.assertEqual(prepared["window"], "экзамен UIA")

    def test_ui_text_and_ui_scroll_names_are_not_paths(self):
        for tool in ("ui_text", "ui_scroll"):
            prepared = self.d._check_bounds(_spec(tool), {"name": "Ожидаю действий…"})
            self.assertEqual(prepared["name"], "Ожидаю действий…", tool)

    def test_find_files_mask_and_voice_profile_name_stay(self):
        prepared = self.d._check_bounds(_spec("find_files"), {"name": "*.pdf"})
        self.assertEqual(prepared["name"], "*.pdf")
        prepared = self.d._check_bounds(_spec("voice_profile"), {"name": "Олег"})
        self.assertEqual(prepared["name"], "Олег")

    def test_document_name_is_still_a_path(self):
        prepared = self.d._check_bounds(_spec("read_document"), {"name": "отчёт.docx"})
        self.assertIn("отчёт.docx", prepared["name"])
        self.assertNotEqual(prepared["name"], "отчёт.docx",
                            "у документов name по-прежнему разворачивается в путь")


if __name__ == "__main__":
    unittest.main()
