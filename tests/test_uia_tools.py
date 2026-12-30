"""Чтение интерфейсов окон: ui_tree, ui_wait, ui_focus (UIA, поэтапно).

Поручение владельца 16.11.2026: «берём только семантику» Windows-MCP — свои
ui_* на UI Automation самой Windows, с галочкой в настройках (uia_mode),
мгновенным «стоп» и честным фолбэком на координаты, когда окно не отдаёт
дерево. Настоящие окна в тестах не трогаются: драйвер — двойник.
"""

import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import config as config_mod  # noqa: E402
from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import uia_tree  # noqa: E402
from core.tools import REGISTRY  # noqa: E402
from core.tools import uia as uia_tools  # noqa: E402
from core.tools.dispatch import ToolContext  # noqa: E402
from core.tools.registry import MODE_READ, ToolError  # noqa: E402


def make_tree():
    button = uia_tree.FakeNode("Button", "Сохранить", (10, 40, 90, 64))
    edit = uia_tree.FakeNode("Edit", "Имя файла", (10, 10, 200, 34))
    dialog = uia_tree.FakeNode("Pane", "Диалог", (0, 0, 300, 200), [edit, button])
    root = uia_tree.FakeNode("Window", "Блокнот — report.txt", (0, 0, 800, 600), [dialog])
    return root, dialog, edit, button


def make_ctx(stopped=False):
    return ToolContext(
        workdir=Path("."),
        mode=MODE_READ,
        cancelled=lambda: stopped,
    )


class UiaTestCase(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        uia_tools.set_core(None)
        uia_tools.set_driver(None)
        uia_tools.set_cursor(None)
        self.addCleanup(uia_tools.set_core, None)
        self.addCleanup(uia_tools.set_driver, None)
        self.addCleanup(uia_tools.set_cursor, None)

    def core_with(self, mode="on"):
        core = SimpleNamespace(settings=dict(config_mod.DEFAULTS))
        core.settings["uia_mode"] = mode
        uia_tools.set_core(core)
        return core


class UiaConfigTests(UiaTestCase):
    def test_default_is_off(self):
        self.assertEqual(config_mod.DEFAULTS["uia_mode"], "off")

    def test_mode_validation(self):
        merged, errors = config_mod.apply_settings({"uia_mode": "on"})
        self.assertEqual(merged["uia_mode"], "on")
        self.assertEqual(errors, {})
        merged, errors = config_mod.apply_settings({"uia_mode": "давай"})
        self.assertEqual(errors.get("uia_mode"), "Чтение интерфейсов окон: выкл или вкл")
        merged, errors = config_mod.apply_settings({"uia_mode": True})
        self.assertTrue(errors.get("uia_mode"))


class UiaGateTests(UiaTestCase):
    def test_off_mode_refuses(self):
        self.core_with(mode="off")
        uia_tools.set_driver(uia_tree.FakeDriver())
        answer = uia_tools.ui_tree({}, make_ctx())
        self.assertIn("выключено", answer.lower())
        self.assertIn("владелец", answer.lower())

    def test_emergency_stop_refuses(self):
        self.core_with(mode="on")
        uia_tools.set_driver(uia_tree.FakeDriver())
        ctx = make_ctx(stopped=True)
        for handler in (uia_tools.ui_tree, uia_tools.ui_wait, uia_tools.ui_focus):
            self.assertIn("стоп", handler({}, ctx).lower())

    def test_wait_cancel_raises(self):
        self.core_with(mode="on")
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        # Гейт должен пропустить (стоп ещё не действует), а отмена срабатывает
        # уже внутри прохода по дереву — так проверяем именно мгновенный стоп.
        calls = {"n": 0}

        def cancelled():
            calls["n"] += 1
            return calls["n"] > 1

        ctx = ToolContext(workdir=Path("."), mode=MODE_READ, cancelled=cancelled)
        with mock.patch.object(uia_tree, "UIA_WAIT_POLL_S", 0.05):
            with self.assertRaises(ToolError):
                uia_tools.ui_wait({"text": "нет такого", "timeout": 2}, ctx)


class UiTreeTests(UiaTestCase):
    def test_tree_lists_elements_with_rects(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, edit, button = make_tree()
        drv.windows = [("Блокнот — report.txt", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({"window": "блокнот"}, make_ctx())
        self.assertIn("Окно «Блокнот — report.txt»", answer)
        self.assertIn("[Button] «Сохранить» (10,40 80x24)", answer)
        self.assertIn("[Edit] «Имя файла» (10,10 190x24)", answer)
        self.assertIn("[Window] «Блокнот — report.txt»", answer)

    def test_window_match_is_partial_and_caseless(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Калькулятор", uia_tree.FakeNode("Window", "Калькулятор")), ("Блокнот", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({"window": "БЛОКНОТ"}, make_ctx())
        self.assertIn("Блокнот — report.txt", answer)

    def test_unknown_window_lists_candidates(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root), ("Калькулятор", None)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({"window": "терминал"}, make_ctx())
        self.assertIn("не нашла", answer)
        self.assertIn("«Блокнот»", answer)
        self.assertIn("«Калькулятор»", answer)

    def test_empty_tree_is_honest_fallback(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        bare = uia_tree.FakeNode("Window", "Игрушка", (0, 0, 500, 400))
        drv.windows = [("Игрушка", bare)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({"window": "игрушка"}, make_ctx())
        self.assertIn("не отдаёт дерево", answer)
        self.assertIn("look_screen", answer)

    def test_depth_one_shows_root_only_without_fallback(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({"window": "блокнот", "depth": 1}, make_ctx())
        self.assertNotIn("не отдаёт дерево", answer)
        self.assertEqual(len(answer.strip().splitlines()), 2)  # заголовок + корень

    def test_walk_truncates_at_limit(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        kids = [uia_tree.FakeNode("Button", "кнопка %d" % i) for i in range(300)]
        root = uia_tree.FakeNode("Window", "Много кнопок", (0, 0, 100, 100), kids)
        drv.windows = [("Много кнопок", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({"window": "много"}, make_ctx())
        self.assertIn("(показала первые %d" % uia_tree.UIA_WALK_MAX_ITEMS, answer)

    def test_active_window_when_no_name(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.active = root
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({}, make_ctx())
        self.assertIn("Блокнот — report.txt", answer)


class UiWaitTests(UiaTestCase):
    def test_text_found_first_pass(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_wait({"text": "сохранить", "window": "блокнот"}, make_ctx())
        self.assertIn("Нашла «сохранить»", answer)
        self.assertIn("попыток: 1", answer)
        self.assertIn("Блокнот", answer)

    def test_text_requires_text(self):
        self.core_with()
        uia_tools.set_driver(uia_tree.FakeDriver())
        answer = uia_tools.ui_wait({}, make_ctx())
        self.assertIn("text", answer)

    def test_condition_is_checked(self):
        self.core_with()
        uia_tools.set_driver(uia_tree.FakeDriver())
        answer = uia_tools.ui_wait({"text": "x", "condition": "когда-нибудь"}, make_ctx())
        self.assertIn("exists", answer)
        self.assertIn("gone", answer)

    def test_gone_when_text_absent(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_wait(
            {"text": "готово", "window": "блокнот", "condition": "gone"}, make_ctx()
        )
        self.assertIn("Текста «готово»", answer)
        self.assertIn("нет", answer)

    def test_timeout_is_honest(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        with mock.patch.object(uia_tree, "UIA_WAIT_POLL_S", 0.1):
            answer = uia_tools.ui_wait(
                {"text": "нет такого", "window": "блокнот", "timeout": 1}, make_ctx()
            )
        self.assertIn("Не дождалась", answer)
        self.assertIn("нет такого", answer)
        self.assertIn("попыток", answer)
        self.assertIn("look_screen", answer)

    def test_window_never_appears(self):
        self.core_with()
        uia_tools.set_driver(uia_tree.FakeDriver())
        with mock.patch.object(uia_tree, "UIA_WAIT_POLL_S", 0.1):
            answer = uia_tools.ui_wait(
                {"text": "готово", "window": "загрузка", "timeout": 1}, make_ctx()
            )
        self.assertIn("так и не появилось", answer)

    def test_unknown_window_without_candidates_is_found_text(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        # Окно найдено, текст отсутствует: обычный честный «не дождалась».
        with mock.patch.object(uia_tree, "UIA_WAIT_POLL_S", 0.1):
            answer = uia_tools.ui_wait(
                {"text": "нет такого", "window": "блокнот", "timeout": 1}, make_ctx()
            )
        self.assertNotIn("так и не появилось", answer)
        self.assertIn("Не дождалась", answer)


class UiFocusTests(UiaTestCase):
    def test_focus_success_confirms_foreground(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root), ("Калькулятор", None)]
        uia_tools.set_driver(drv)
        with mock.patch.object(uia_tree, "UIA_FOCUS_SETTLE_S", 0.0):
            answer = uia_tools.ui_focus({"window": "блокнот"}, make_ctx())
        self.assertIn("подняла на передний план", answer)
        self.assertEqual(drv.focused, ["Блокнот — report.txt"])

    def test_focus_without_window_name(self):
        self.core_with()
        uia_tools.set_driver(uia_tree.FakeDriver())
        answer = uia_tools.ui_focus({}, make_ctx())
        self.assertIn("часть названия", answer)

    def test_focus_unknown_lists_windows(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root), ("Калькулятор", None)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_focus({"window": "терминал"}, make_ctx())
        self.assertIn("не нашла", answer)
        self.assertIn("«Блокнот»", answer)
        self.assertIn("«Калькулятор»", answer)

    def test_focus_failure_is_honest(self):
        self.core_with()
        drv = uia_tree.FakeDriver(raise_focus=True)
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_focus({"window": "блокнот"}, make_ctx())
        self.assertIn("не подняла", answer)

    def test_focus_without_foreground_is_honest(self):
        self.core_with()
        drv = uia_tree.FakeDriver(focus_changes_foreground=False, foreground="Другое окно")
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        with mock.patch.object(uia_tree, "UIA_FOCUS_SETTLE_S", 0.0):
            answer = uia_tools.ui_focus({"window": "блокнот"}, make_ctx())
        self.assertIn("передний план у «Другое окно»", answer)


class UiaWiringTests(UiaTestCase):
    def test_registered_tools(self):
        uia_tools.register_uia()
        uia_tools.register_uia_actions()
        for name in ("ui_tree", "ui_wait", "ui_focus", "ui_click", "ui_text", "ui_scroll"):
            self.assertIsNotNone(REGISTRY.get(name), name)

    def test_registration_is_idempotent(self):
        uia_tools.register_uia()
        uia_tools.register_uia_actions()
        uia_tools.register_uia()
        uia_tools.register_uia_actions()
        self.assertEqual(
            [name for name in REGISTRY.names() if name.startswith("ui_")],
            ["ui_click", "ui_focus", "ui_scroll", "ui_text", "ui_tree", "ui_type", "ui_wait"],
        )

    def test_not_delegated_and_in_registry_schemas(self):
        uia_tools.register_uia()
        self.assertFalse({"ui_tree", "ui_wait", "ui_focus"} & set(llm_mod.DELEGATED_TOOLS))
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        names = {item["function"]["name"] for item in llm._tool_schemas()}
        for name in ("ui_tree", "ui_wait", "ui_focus"):
            self.assertIn(name, names)

    def test_prompt_rules(self):
        prompt = llm_mod.SYSTEM_PROMPT
        self.assertIn("ui_tree, ui_wait, ui_focus", prompt)
        self.assertIn("чтение интерфейсов", prompt)
        self.assertIn("не отдаёт дерево", prompt)

    def test_settings_ui_has_uia_checkbox(self):
        source = (Path(main_mod.__file__).resolve().parent / "settings_ui.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('save_setting(kara, "uia_mode"', source)
        self.assertIn("uia_mode", config_mod.DEFAULTS)

    def test_main_wires_uia_tools(self):
        source = (Path(main_mod.__file__).resolve().parent / "main.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("uia_tools.set_core(self)", source)
        self.assertIn("uia_tools.register_uia()", source)


class FakeCursor:
    """Двойник курсора: настоящая мышь в тестах не двигается."""

    def __init__(self):
        self.calls = []
        self.moves = []
        self.clicks = []
        self.scrolls = []

    def move(self, x, y):
        self.calls.append(("move", x, y))
        self.moves.append((x, y))

    def click(self, button="left"):
        self.calls.append(("click", button))
        self.clicks.append(button)

    def scroll(self, steps):
        self.calls.append(("scroll", steps))
        self.scrolls.append(steps)


class UiaActionTests(UiaTestCase):
    """Действия в окне: ui_click, ui_text, ui_scroll (task-88)."""

    def setUp(self):
        super().setUp()
        self.root, self.dialog, self.edit, self.button = make_tree()
        self.drv = uia_tree.FakeDriver(
            windows=[("Блокнот — report.txt", self.root)], active=self.root
        )
        uia_tools.set_driver(self.drv)
        self.cursor = FakeCursor()
        uia_tools.set_cursor(self.cursor)
        self.core_with("on")
        self.ctx = make_ctx()

    # --- ui_click --------------------------------------------------------

    def test_click_by_name_uses_invoke_and_no_mouse(self):
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("Нажала «Сохранить»", answer)
        self.assertIn("паттерном Invoke", answer)
        self.assertEqual(self.cursor.calls, [], "курсор трогать нельзя, если паттерн сработал")
        self.assertEqual(self.drv.invoked, [("Invoke", "Сохранить")])

    def test_click_reports_window_change(self):
        def add_child(_control):
            self.root.children.append(uia_tree.FakeNode("Text", "Готово"))

        self.drv.on_invoke = add_child
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("Окно отреагировало", answer)

    def test_click_reports_no_visible_change(self):
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("видимых изменений", answer)
        self.assertIn("look_screen", answer)

    def test_click_falls_back_to_cursor_center(self):
        self.button.invoke_via = ""  # ни одного UIA-паттерна нет
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        # Кнопка (10, 40, 90, 64): центр (50, 52) в экранных координатах.
        self.assertEqual(self.cursor.moves, [(50, 52)])
        self.assertEqual(self.cursor.clicks, ["left"])
        self.assertIn("курсором в (50, 52)", answer)

    def test_cursor_fallback_can_double_click(self):
        self.button.invoke_via = ""
        uia_tools.ui_click({"name": "Сохранить", "double": True}, self.ctx)
        self.assertEqual(self.cursor.clicks, ["left", "left"])

    def test_no_element_lists_similar_and_does_not_click(self):
        answer = uia_tools.ui_click({"name": "Сохранити"}, self.ctx)
        self.assertIn("не нашла", answer)
        self.assertIn("нажатия не было", answer)
        self.assertIn("Сохранить", answer, "похожее название должно быть в подсказке")
        self.assertEqual(self.drv.invoked, [])
        self.assertEqual(self.cursor.calls, [])

    def test_click_by_automation_id(self):
        self.button.automation_id = "btnSave"
        answer = uia_tools.ui_click({"automation_id": "btnSave"}, self.ctx)
        self.assertIn("Нажала «Сохранить»", answer)

    def test_click_by_role_only(self):
        answer = uia_tools.ui_click({"role": "Edit", "window": "Блокнот"}, self.ctx)
        self.assertIn("«Имя файла»", answer)

    def test_click_needs_a_target(self):
        answer = uia_tools.ui_click({}, self.ctx)
        self.assertIn("что нажимать", answer)
        self.assertEqual(self.drv.invoked, [])

    def test_click_unknown_window_is_honest(self):
        answer = uia_tools.ui_click({"name": "Сохранить", "window": "Калькулятор"}, self.ctx)
        self.assertIn("не нашла", answer)
        self.assertIn("Блокнот", answer, "показать открытые окна")

    def test_click_without_coordinates_is_honest(self):
        self.button.invoke_via = ""
        self.button.rect = None
        self.drv.props = lambda control: {
            "type": getattr(control, "type", ""),
            "name": getattr(control, "name", ""),
            "rect": None,
            "automation_id": "",
        }
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("координат у элемента нет", answer)
        self.assertEqual(self.cursor.calls, [])

    # --- ui_text ---------------------------------------------------------

    def test_text_reads_window(self):
        self.root.text = "Заказ 123 готов к выдаче"
        answer = uia_tools.ui_text({"window": "Блокнот"}, self.ctx)
        self.assertIn("Заказ 123 готов к выдаче", answer)

    def test_text_of_element_by_name(self):
        self.edit.text = "имя файла"
        answer = uia_tools.ui_text({"window": "Блокнот", "name": "Имя файла"}, self.ctx)
        self.assertIn("имя файла", answer)

    def test_text_is_cut_with_honest_note(self):
        self.root.text = "я" * 3000
        answer = uia_tools.ui_text({"window": "Блокнот"}, self.ctx)
        self.assertIn("текст окна обрезан", answer)
        self.assertLessEqual(len(answer), uia_tools.TEXT_MAX_CHARS + 100)

    def test_text_limit_respects_hard_ceiling(self):
        self.assertEqual(uia_tools.text_limit(None), 2000)
        self.assertEqual(uia_tools.text_limit(500), 500)
        self.assertEqual(uia_tools.text_limit(10 ** 9), 2000)

    def test_text_empty_is_honest(self):
        self.root.text = "   "
        self.root.name = ""
        answer = uia_tools.ui_text({"window": "Блокнот"}, self.ctx)
        self.assertIn("текста не видно", answer)
        self.assertIn("look_screen", answer)

    def test_text_error_is_honest(self):
        self.drv.text_error = True
        answer = uia_tools.ui_text({"window": "Блокнот"}, self.ctx)
        self.assertIn("прочитать не вышло", answer)

    # --- ui_scroll -------------------------------------------------------

    def test_scroll_uses_pattern(self):
        answer = uia_tools.ui_scroll({"window": "Блокнот", "direction": "down"}, self.ctx)
        self.assertIn("Прокрутила окно", answer)
        self.assertEqual(self.drv.scrolled, [(1, 0)])
        self.assertEqual(self.cursor.scrolls, [], "колесо не нужно, если есть паттерн")

    def test_scroll_falls_back_to_wheel(self):
        self.root.no_scroll = True
        answer = uia_tools.ui_scroll({"window": "Блокнот", "direction": "down",
                                      "pages": 2}, self.ctx)
        self.assertIn("колесом", answer)
        self.assertEqual(self.cursor.scrolls, [-240])

    def test_scroll_up_uses_positive_wheel(self):
        self.root.no_scroll = True
        uia_tools.ui_scroll({"window": "Блокнот", "direction": "up"}, self.ctx)
        self.assertEqual(self.cursor.scrolls, [120])

    def test_scroll_sideways_without_pattern_is_honest(self):
        self.root.no_scroll = True
        answer = uia_tools.ui_scroll({"window": "Блокнот", "direction": "left"}, self.ctx)
        self.assertIn("влево/вправо", answer)
        self.assertEqual(self.cursor.scrolls, [])

    def test_scroll_bad_direction(self):
        answer = uia_tools.ui_scroll({"direction": "вбок"}, self.ctx)
        self.assertIn("direction", answer)

    # --- галочка и «стоп» ------------------------------------------------

    def test_actions_refuse_when_mode_is_off(self):
        self.core_with("off")
        for handler, args in (
            (uia_tools.ui_click, {"name": "Сохранить"}),
            (uia_tools.ui_text, {"window": "Блокнот"}),
            (uia_tools.ui_scroll, {"window": "Блокнот"}),
        ):
            with self.subTest(handler=handler.__name__):
                answer = handler(args, self.ctx)
                self.assertIn("выключено", answer)
        self.assertEqual(self.drv.invoked, [])
        self.assertEqual(self.drv.scrolled, [])
        self.assertEqual(self.cursor.calls, [])

    def test_actions_refuse_on_emergency_stop(self):
        stopped = make_ctx(stopped=True)
        answer = uia_tools.ui_click({"name": "Сохранить"}, stopped)
        self.assertIn("стоп", answer.lower())
        self.assertEqual(self.drv.invoked, [])
        self.assertEqual(self.cursor.calls, [])


class UiaActionsWiringTests(UiaTestCase):
    def test_tools_are_registered(self):
        uia_tools.register_uia()
        uia_tools.register_uia_actions()
        names = {spec["function"]["name"] for spec in REGISTRY.schemas()}
        for name in ("ui_click", "ui_text", "ui_scroll"):
            self.assertIn(name, names, "инструмент не попал в список для модели")
        for name in ("ui_click", "ui_text", "ui_scroll"):
            spec = REGISTRY.get(name)
            self.assertEqual(spec.mode, MODE_READ)
            self.assertEqual(spec.category, "windows")

    def test_registration_is_idempotent(self):
        uia_tools.register_uia()
        uia_tools.register_uia_actions()
        before = len(REGISTRY.schemas())
        uia_tools.register_uia()
        uia_tools.register_uia_actions()
        self.assertEqual(len(REGISTRY.schemas()), before)

    def test_prompt_teaches_uia_path(self):
        prompt = llm_mod.SYSTEM_PROMPT.lower()
        self.assertIn("ui_click", prompt)
        self.assertIn("ui_text", prompt)
        self.assertIn("cdp", prompt)
        self.assertIn("не проси перезапускать", prompt)
        self.assertIn('units="image"', prompt)

    def test_registry_schemas_reach_the_model(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        names = {item["function"]["name"] for item in llm._tool_schemas()}
        self.assertIn("ui_click", names)


class UiaTimeoutTests(UiaTestCase):
    """Таймауты UIA: зависшее окно не держит поток (task-135, находки 2 и 3)."""

    def test_watchdog_gives_up_in_bounded_time(self):
        started = time.monotonic()
        with self.assertRaises(uia_tree.UiaError) as caught:
            uia_tree.run_with_timeout(lambda: time.sleep(1.0), timeout=0.15)
        self.assertLess(time.monotonic() - started, 1.0, "таймаут не сработал вовремя")
        self.assertIn("не отвечает", str(caught.exception))

    def test_watchdog_works_again_after_timeout(self):
        # Одно зависшее окно не должно отключать чтение интерфейсов навсегда.
        with self.assertRaises(uia_tree.UiaError):
            uia_tree.run_with_timeout(lambda: time.sleep(0.5), timeout=0.1)
        self.assertEqual(uia_tree.run_with_timeout(lambda: "жив", timeout=2.0), "жив")

    def test_contains_text_has_deadline(self):
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.props_delay = 0.3  # «медленное окно»: каждый элемент отвечает 0.3 с
        with mock.patch.object(uia_tree, "UIA_WALK_BUDGET_S", 0.15):
            started = time.monotonic()
            with self.assertRaises(uia_tree.UiaError) as caught:
                uia_tools._contains_text(drv, root, "нет такого", lambda: False)
            self.assertLess(time.monotonic() - started, 2.0, "поиск текста не ограничен временем")
        self.assertIn("медленно", str(caught.exception))
        self.assertIn("look_screen", str(caught.exception))

    def test_wait_reports_unresponsive_window(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        drv.props_delay = 0.3
        uia_tools.set_driver(drv)
        with mock.patch.object(uia_tree, "UIA_WALK_BUDGET_S", 0.15), \
                mock.patch.object(uia_tree, "UIA_WAIT_POLL_S", 0.1):
            started = time.monotonic()
            answer = uia_tools.ui_wait(
                {"text": "готово", "window": "блокнот", "timeout": 1}, make_ctx()
            )
            self.assertLess(time.monotonic() - started, 5.0, "ожидание зависло")
        self.assertIn("медленно", answer)
        self.assertIn("look_screen", answer)

    def test_wait_enumerates_windows_once(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        with mock.patch.object(uia_tree, "UIA_WAIT_POLL_S", 0.2):
            uia_tools.ui_wait(
                {"text": "нет такого", "window": "блокнот", "timeout": 1}, make_ctx()
            )
        windows = [call for call in drv.calls if call[0] == "top_windows"]
        probes = [call for call in drv.calls if call[0] == "props"]
        self.assertEqual(len(windows), 1, "рабочий стол перечислялся на каждом проходе")
        self.assertGreater(len(probes), 4, "проходов было меньше двух — проверка слабая")

    def test_tree_reports_slow_window_honestly(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        drv.props_delay = 0.3
        uia_tools.set_driver(drv)
        with mock.patch.object(uia_tree, "UIA_WALK_BUDGET_S", 0.15):
            answer = uia_tools.ui_tree({"window": "блокнот"}, make_ctx())
        self.assertIn("отвечает медленно", answer)
        self.assertNotIn("показала первые", answer, "причина обрезки названа неверно")

    def test_unknown_window_is_enumerated_once(self):
        self.core_with()
        drv = uia_tree.FakeDriver()
        root, _dialog, _edit, _button = make_tree()
        drv.windows = [("Блокнот", root)]
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_tree({"window": "терминал"}, make_ctx())
        self.assertIn("«Блокнот»", answer)
        self.assertEqual(
            len([call for call in drv.calls if call[0] == "top_windows"]), 1,
            "окна перечислялись дважды",
        )


class UiaThreadComTests(unittest.TestCase):
    """COM инициализируется в потоке UIA (находка 27.11.2026).

    Библиотека uiautomation — обёртка над COM, а COM инициализируется в каждом
    потоке отдельно. comtypes делает это при импорте, а импорт случается в
    главном потоке (создание Driver), поэтому рабочий поток UIA оставался без
    инициализации и все инструменты окон отвечали «UI Automation не отвечает».
    """

    def setUp(self):
        self._original = uia_tree._init_thread_com
        self.calls = []
        uia_tree._init_thread_com = lambda: self.calls.append(
            threading.current_thread().name
        )

    def tearDown(self):
        uia_tree._init_thread_com = self._original

    def test_worker_initializes_com_before_first_call(self):
        worker = uia_tree._CallWorker()
        self.assertEqual(worker.call(lambda: "готово", (), 2.0), "готово")
        self.assertEqual(self.calls, ["kara-uia"], "COM не инициализирован в потоке UIA")

    def test_new_worker_after_timeout_initializes_com_again(self):
        with self.assertRaises(uia_tree.UiaError):
            uia_tree.run_with_timeout(lambda: time.sleep(0.5), timeout=0.1)
        self.assertEqual(uia_tree.run_with_timeout(lambda: "жив", timeout=2.0), "жив")
        self.assertGreaterEqual(
            len(self.calls), 1, "новый поток UIA не инициализировал COM"
        )

    def test_failed_initialization_does_not_break_worker(self):
        # Библиотеки может не быть (не Windows): вызов должен просто упасть сам.
        uia_tree._init_thread_com = lambda: None
        self.assertEqual(uia_tree.run_with_timeout(lambda: "работает", timeout=2.0), "работает")


@unittest.skipUnless(sys.platform == "win32", "UI Automation есть только на Windows")
class UiaRealThreadTests(unittest.TestCase):
    """Живая проверка: настоящий поток UIA читает рабочий стол.

    Тот самый дефект 27.11.2026 ловится здесь: без инициализации COM в потоке
    первый же вызов падает с «Не был произведён вызов CoInitialize».
    """

    def test_real_worker_reads_desktop(self):
        try:
            import uiautomation  # noqa: F401
        except Exception as e:  # noqa: BLE001 — библиотеки нет, проверять нечего
            self.skipTest("библиотека uiautomation недоступна: %s" % e.__class__.__name__)
        drv = uia_tree.Driver()
        windows = drv.top_windows()
        self.assertIsInstance(windows, list)


class UiaActionSafetyTests(UiaTestCase):
    """Стоп/таймаут, видимость элемента и курсорный запасной путь (task-135)."""

    def setUp(self):
        super().setUp()
        self.root, self.dialog, self.edit, self.button = make_tree()
        self.drv = uia_tree.FakeDriver(
            windows=[("Блокнот — report.txt", self.root)], active=self.root
        )
        uia_tools.set_driver(self.drv)
        self.cursor = FakeCursor()
        uia_tools.set_cursor(self.cursor)
        self.core_with("on")
        self.ctx = make_ctx()

    def test_click_does_not_act_when_tool_was_cancelled(self):
        # Так диспетчер помечает инструмент, снятый по таймауту (dispatch.py).
        self.ctx.extra["cancel"] = True
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertEqual(answer, uia_tools.STOPPED_BEFORE_TEXT)
        self.assertEqual(self.drv.invoked, [], "нажатие случилось после снятия инструмента")
        self.assertEqual(self.cursor.calls, [])

    def test_scroll_does_not_act_when_tool_was_cancelled(self):
        self.ctx.extra["cancel"] = True
        answer = uia_tools.ui_scroll({"window": "Блокнот", "direction": "down"}, self.ctx)
        self.assertEqual(answer, uia_tools.STOPPED_BEFORE_TEXT)
        self.assertEqual(self.drv.scrolled, [])
        self.assertEqual(self.cursor.calls, [])

    def test_click_stopped_after_action_admits_it(self):
        # Таймаут пришёл ровно во время нажатия: врать про «остановлена» нельзя.
        self.drv.on_invoke = lambda _control: self.ctx.extra.update(cancel=True)
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("проверить отклик не успела", answer)
        self.assertIn("look_screen", answer)

    def test_offscreen_element_is_refused(self):
        self.button.invoke_via = ""  # пойдёт курсорный путь
        self.button.offscreen = True
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("вне экрана", answer)
        self.assertEqual(self.cursor.calls, [], "клик по невидимому элементу всё же случился")

    def test_visible_center_is_clipped_to_window(self):
        # Кнопка вылезла за окно: точку берём по видимой части, а не по центру rect.
        point = uia_tools._visible_center(self.drv, self.root, (700, 500, 900, 700))
        self.assertEqual(point, (750, 550))

    def test_visible_center_none_when_fully_outside(self):
        self.assertIsNone(uia_tools._visible_center(self.drv, self.root, (900, 700, 1000, 800)))

    def test_cursor_click_refuses_without_foreground(self):
        self.button.invoke_via = ""
        drv = uia_tree.FakeDriver(
            windows=[("Блокнот — report.txt", self.root)], active=self.root,
            foreground="Другое окно", focus_changes_foreground=False,
        )
        uia_tools.set_driver(drv)
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("передний план у «Другое окно»", answer)
        self.assertEqual(self.cursor.calls, [], "клик ушёл в чужое окно")

    def test_scroll_wheel_points_cursor_at_element(self):
        self.button.no_scroll = True  # у самой кнопки паттерна прокрутки нет
        uia_tools.ui_scroll(
            {"window": "Блокнот", "name": "Сохранить", "direction": "down"}, self.ctx
        )
        # Кнопка (10, 40, 90, 64) → центр (50, 52): колесо должно уйти под курсором в ней.
        self.assertEqual(self.cursor.moves, [(50, 52)])
        self.assertEqual(self.cursor.scrolls, [-120])

    def test_find_elements_gives_signature_for_free(self):
        matches, _names, signature, timed_out = uia_tools._find_elements(
            self.drv, self.root, "Сохранить", "", "", lambda: False
        )
        self.assertTrue(matches)
        self.assertFalse(timed_out)
        self.assertEqual(signature, uia_tools._signature(self.drv, self.root, lambda: False))

    def test_click_without_change_check_does_one_walk(self):
        answer = uia_tools.ui_click({"name": "Сохранить", "check_change": False}, self.ctx)
        self.assertIn("Отклик не проверяла", answer)
        without_check = len([call for call in self.drv.calls if call[0] == "props"])
        # С проверкой отклика добавляется ровно ОДИН мелкий обход (корень и его
        # дети), а не два полных, как было до task-135.
        self.drv.calls.clear()
        self.drv.invoked.clear()
        uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        with_check = len([call for call in self.drv.calls if call[0] == "props"])
        self.assertEqual(
            with_check - without_check, 2, "проверка отклика обошла больше, чем нужно"
        )

    def test_click_with_change_check_still_detects_change(self):
        self.drv.on_invoke = lambda _control: self.root.children.append(
            uia_tree.FakeNode("Text", "Готово")
        )
        answer = uia_tools.ui_click({"name": "Сохранить"}, self.ctx)
        self.assertIn("Окно отреагировало", answer)


if __name__ == "__main__":
    unittest.main()
