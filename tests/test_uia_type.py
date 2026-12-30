# -*- coding: utf-8 -*-
"""ui_type — вписать текст в поле окна (ValuePattern.SetValue), 30.12.2026.

Живой экзамен UIA показал: у Кары не было инструмента «напечатать в поле». Она
ткнула Edit через ui_click — «видимых изменений нет» — и сдалась. Теперь есть
ui_type: ValuePattern.SetValue (без клавиатуры), иначе LegacyIAccessible.SetValue;
после записи перечитывает поле и честно говорит, что там теперь.
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import config as config_mod  # noqa: E402
from core import uia_tree  # noqa: E402
from core.tools import REGISTRY  # noqa: E402
from core.tools import uia as uia_tools  # noqa: E402
from core.tools.dispatch import ToolContext  # noqa: E402
from core.tools.registry import MODE_READ  # noqa: E402


def make_ctx():
    return ToolContext(workdir=Path("."), mode=MODE_READ, cancelled=lambda: False)


class UiTypeTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        uia_tools.set_core(None)
        uia_tools.set_driver(None)
        uia_tools.set_cursor(None)
        self.addCleanup(uia_tools.set_core, None)
        self.addCleanup(uia_tools.set_driver, None)
        self.addCleanup(uia_tools.set_cursor, None)

        self.edit = uia_tree.FakeNode("Edit", "Поле для ввода", (10, 10, 200, 34), text="")
        self.button = uia_tree.FakeNode("Button", "Проверить", (10, 40, 90, 64))
        dialog = uia_tree.FakeNode("Pane", "Диалог", (0, 0, 300, 200), [self.edit, self.button])
        self.root = uia_tree.FakeNode("Window", "Кара — экзамен UIA", (0, 0, 800, 600), [dialog])
        self.drv = uia_tree.FakeDriver(windows=[("Кара — экзамен UIA", self.root)],
                                       active=self.root)
        uia_tools.set_driver(self.drv)
        core = SimpleNamespace(settings=dict(config_mod.DEFAULTS))
        core.settings["uia_mode"] = "on"
        uia_tools.set_core(core)
        self.ctx = make_ctx()

    def test_ui_type_writes_text_and_verifies(self):
        answer = uia_tools.ui_type(
            {"text": "Привет, Кара!", "name": "Поле для ввода", "window": "экзамен UIA"},
            self.ctx,
        )
        self.assertIn("Вписала текст в поле", answer)
        self.assertIn("Привет, Кара!", answer)
        self.assertIn("теперь там «Привет, Кара!»", answer)
        self.assertEqual(self.edit.text, "Привет, Кара!")
        self.assertEqual(self.drv.set_values, [("Поле для ввода", "Привет, Кара!")])

    def test_no_value_pattern_is_honest(self):
        self.edit.no_value = True
        answer = uia_tools.ui_type({"text": "x", "name": "Поле для ввода"}, self.ctx)
        self.assertIn("не принимает запись текста", answer)
        self.assertEqual(self.edit.text, "")

    def test_text_argument_is_required(self):
        answer = uia_tools.ui_type({"name": "Поле для ввода"}, self.ctx)
        self.assertIn("text", answer)

    def test_target_is_required(self):
        answer = uia_tools.ui_type({"text": "x"}, self.ctx)
        self.assertIn("в какое поле", answer)

    def test_gate_when_uia_off(self):
        self.core = SimpleNamespace(settings=dict(config_mod.DEFAULTS))
        self.core.settings["uia_mode"] = "off"
        uia_tools.set_core(self.core)
        answer = uia_tools.ui_type({"text": "x", "name": "Поле для ввода"}, self.ctx)
        self.assertNotIn("Вписала", answer)

    def test_missing_field_lists_similar(self):
        answer = uia_tools.ui_type({"text": "x", "name": "Проверь"}, self.ctx)
        self.assertIn("не нашла", answer)
        self.assertIn("Проверить", answer)

    def test_tool_is_registered_read_only(self):
        uia_tools.register_uia_actions()
        spec = REGISTRY.get("ui_type")
        self.assertIsNotNone(spec, "ui_type должен быть в реестре инструментов")
        self.assertEqual(spec.mode, MODE_READ)


if __name__ == "__main__":
    unittest.main()
