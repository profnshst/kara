"""Курсор (этап 1 внедрения) и локальный наблюдатель кадров.

Поручение владельца 15.11.2026: move/click/scroll без пошаговых
подтверждений, но с включением ТОЛЬКО владельцем, показом позиции перед
нажатием, честным «экран изменился/не изменился» и мгновенным «стоп».
Настоящая мышь в тестах не двигается: драйвер — двойник.
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import config as config_mod  # noqa: E402
from core import cursor as cursor_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import screen_watch  # noqa: E402


def make_kara(mode="on", stopped=False):
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.settings = dict(config_mod.DEFAULTS)
    kara.settings["cursor_mode"] = mode
    kara._tools_stopped = stopped
    kara.notes = []
    kara._note_to_gui = lambda text: kara.notes.append(text)
    kara._cursor_driver_obj = cursor_mod.FakeDriver()
    kara._screen_watcher_obj = FakeWatcher()
    return kara


class FakeWatcher:
    """Двойник наблюдателя: долю изменений задаёт тест."""

    def __init__(self, share=0.5):
        self.share = share
        self.grabs = 0

    def grab_frame(self):
        self.grabs += 1
        return [0.0] * screen_watch.GRID[0] * screen_watch.GRID[1]

    def changed_share(self, before, after):
        return self.share


def patched_sleep():
    """Курсорные паузы — в ноль: тест не должен ждать."""
    return (
        mock.patch.object(cursor_mod, "CURSOR_CLICK_PAUSE_S", 0.0),
        mock.patch.object(cursor_mod, "CURSOR_SETTLE_S", 0.0),
    )


class CursorModeTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_default_is_off(self):
        self.assertEqual(config_mod.DEFAULTS["cursor_mode"], "off")

    def test_mode_validation(self):
        merged, errors = config_mod.apply_settings({"cursor_mode": "on"})
        self.assertEqual(merged["cursor_mode"], "on")
        self.assertEqual(errors, {})
        merged, errors = config_mod.apply_settings({"cursor_mode": "давай"})
        self.assertEqual(errors.get("cursor_mode"), "Управление курсором: выкл или вкл")
        merged, errors = config_mod.apply_settings({"cursor_mode": True})
        self.assertTrue(errors.get("cursor_mode"))

    def test_off_mode_refuses(self):
        kara = make_kara(mode="off")
        answer = kara.cursor_tool({"action": "click", "x": 10, "y": 10})
        self.assertIn("выключено", answer.lower())
        self.assertIn("владелец", answer.lower())
        self.assertEqual(kara._cursor_driver_obj.calls, [])

    def test_emergency_stop_refuses(self):
        kara = make_kara(stopped=True)
        answer = kara.cursor_tool({"action": "move", "x": 5, "y": 5})
        self.assertIn("стоп", answer.lower())
        self.assertEqual(kara._cursor_driver_obj.calls, [])


class CursorActionTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_move_clamps_and_notifies(self):
        kara = make_kara()
        kara._cursor_driver_obj.screen = (100, 80)
        with patched_sleep()[0]:
            answer = kara.cursor_tool({"action": "move", "x": 5000, "y": -3})
        self.assertIn("навела на (99, 0)", answer)
        self.assertEqual(kara._cursor_driver_obj.pos, (99, 0))
        self.assertTrue(any("Курсор: (99, 0)" in n for n in kara.notes))

    def test_move_requires_coords(self):
        kara = make_kara()
        answer = kara.cursor_tool({"action": "move"})
        self.assertIn("x и y", answer)

    def test_click_reports_change(self):
        kara = make_kara()
        kara._screen_watcher_obj = FakeWatcher(share=0.4)
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "click", "x": 120, "y": 60})
        self.assertIn("экран изменился", answer)
        self.assertIn("(120, 60)", answer)
        self.assertIn(("click", "left"), kara._cursor_driver_obj.calls)
        self.assertIn(("move", 120, 60), kara._cursor_driver_obj.calls)
        self.assertTrue(any("нажимаю" in n.lower() for n in kara.notes), kara.notes)

    def test_click_without_change_is_honest(self):
        kara = make_kara()
        kara._screen_watcher_obj = FakeWatcher(share=0.0)
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "click", "x": 10, "y": 10})
        self.assertIn("не изменился", answer)
        self.assertIn("не повторяй", answer.lower())

    def test_right_and_double_use_right_button(self):
        kara = make_kara()
        kara._screen_watcher_obj = FakeWatcher(share=0.2)
        p1, p2 = patched_sleep()
        with p1, p2:
            kara.cursor_tool({"action": "right", "x": 1, "y": 1})
            answer = kara.cursor_tool({"action": "double", "x": 1, "y": 1})
        self.assertIn(("click", "right"), kara._cursor_driver_obj.calls)
        self.assertEqual(
            [c for c in kara._cursor_driver_obj.calls if c[0] == "click" and c[1] == "left"],
            [("click", "left"), ("click", "left")],
        )
        self.assertIn("дважды", answer)

    def test_click_at_current_position(self):
        kara = make_kara()
        kara._cursor_driver_obj.pos = (33, 44)
        kara._screen_watcher_obj = FakeWatcher(share=0.1)
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "click"})
        self.assertIn("(33, 44)", answer)

    def test_scroll_reports_direction(self):
        kara = make_kara()
        kara._screen_watcher_obj = FakeWatcher(share=0.3)
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "scroll", "steps": -3})
        self.assertIn("вниз", answer)
        self.assertIn(("scroll", -3), kara._cursor_driver_obj.calls)

    def test_scroll_needs_steps(self):
        kara = make_kara()
        answer = kara.cursor_tool({"action": "scroll"})
        self.assertIn("steps", answer)

    def test_unknown_action(self):
        kara = make_kara()
        answer = kara.cursor_tool({"action": "телепорт"})
        self.assertIn("Не поняла действие курсора", answer)

    def test_driver_error_is_honest(self):
        kara = make_kara()
        kara._cursor_driver_obj = cursor_mod.FakeDriver()
        kara._cursor_driver_obj.move = mock.Mock(
            side_effect=cursor_mod.CursorError("SendInput не принял событие мыши")
        )
        answer = kara.cursor_tool({"action": "move", "x": 1, "y": 1})
        self.assertIn("не удалось", answer)


class ScreenWatchTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def _frame(self, base: float, bump_cells=()):
        cells = [base] * (screen_watch.GRID[0] * screen_watch.GRID[1])
        for i in bump_cells:
            cells[i] = base + 60.0
        return cells

    def test_identical_frames_share_zero(self):
        frame = self._frame(100.0)
        self.assertEqual(screen_watch.changed_share(frame, list(frame)), 0.0)

    def test_small_noise_ignored(self):
        frame = self._frame(100.0)
        noisy = [v + 2.0 for v in frame]
        self.assertEqual(screen_watch.changed_share(frame, noisy), 0.0)

    def test_changed_cells_counted(self):
        before = self._frame(100.0)
        after = self._frame(100.0, bump_cells=(0, 5, 7))
        share = screen_watch.changed_share(before, after)
        total = screen_watch.GRID[0] * screen_watch.GRID[1]
        self.assertAlmostEqual(share, 3 / total)

    def test_garbage_frames_share_zero(self):
        self.assertEqual(screen_watch.changed_share([], [1.0]), 0.0)
        self.assertEqual(screen_watch.changed_share([1.0], [1.0, 2.0]), 0.0)

    def test_grab_frame_uses_injected_grabber(self):
        from PIL import Image

        img = Image.new("L", (320, 180), 200)
        frame = screen_watch.grab_frame(lambda: img)
        self.assertEqual(len(frame), screen_watch.GRID[0] * screen_watch.GRID[1])
        self.assertTrue(all(abs(v - 200.0) < 1e-6 for v in frame))


class CursorWiringTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_delegated_and_schema(self):
        from core import llm as llm_mod

        self.assertIn("cursor", llm_mod.DELEGATED_TOOLS)
        names = {item["function"]["name"] for item in llm_mod.TOOLS}
        self.assertIn("cursor", names)
        schema = next(i for i in llm_mod.TOOLS if i["function"]["name"] == "cursor")
        self.assertEqual(schema["function"]["parameters"]["required"], ["action"])

    def test_run_tool_routes_cursor(self):
        kara = make_kara()
        with mock.patch.object(main_mod.Kara, "cursor_tool", return_value="ок"):
            self.assertEqual(kara.run_tool("cursor", {"action": "move", "x": 1, "y": 1}), "ок")

    def test_prompt_rules(self):
        from core import llm as llm_mod

        prompt = llm_mod.SYSTEM_PROMPT
        self.assertIn("cursor — движение и нажатия курсором", prompt)
        self.assertIn("владелец включил курсор в настройках", prompt)
        self.assertIn("двойной Esc", prompt)

    def test_settings_ui_has_cursor_checkbox(self):
        source = (Path(main_mod.__file__).resolve().parent / "settings_ui.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('save_setting(kara, "cursor_mode"', source)
        self.assertIn("cursor_mode", config_mod.DEFAULTS)


if __name__ == "__main__":
    unittest.main()
