"""Курсор (этап 1 внедрения) и локальный наблюдатель кадров.

Поручение владельца 15.11.2026: move/click/scroll без пошаговых
подтверждений, но с включением ТОЛЬКО владельцем, показом позиции перед
нажатием, честным «экран изменился/не изменился» и мгновенным «стоп».
Настоящая мышь в тестах не двигается: драйвер — двойник.
"""

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import config as config_mod  # noqa: E402
from core import cursor as cursor_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import screen_watch  # noqa: E402
from core import vision  # noqa: E402


def make_kara(mode="on", stopped=False):
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.settings = dict(config_mod.DEFAULTS)
    kara.settings["cursor_mode"] = mode
    kara._tools_stopped = stopped
    kara.notes = []
    kara._note_to_gui = lambda text: kara.notes.append(text)
    kara._cursor_driver_obj = cursor_mod.FakeDriver()
    kara._screen_watcher_obj = FakeWatcher()
    kara._last_shot = None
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
        answer = kara.cursor_tool({"action": "click", "x": 10, "y": 10, "units": "screen"})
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
            answer = kara.cursor_tool({"action": "move", "x": 5000, "y": -3, "units": "screen"})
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
            answer = kara.cursor_tool({"action": "click", "x": 120, "y": 60, "units": "screen"})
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
            answer = kara.cursor_tool({"action": "click", "x": 10, "y": 10, "units": "screen"})
        self.assertIn("не изменился", answer)
        self.assertIn("не повторяй", answer.lower())

    def test_right_and_double_use_right_button(self):
        kara = make_kara()
        kara._screen_watcher_obj = FakeWatcher(share=0.2)
        p1, p2 = patched_sleep()
        with p1, p2:
            kara.cursor_tool({"action": "right", "x": 1, "y": 1, "units": "screen"})
            answer = kara.cursor_tool({"action": "double", "x": 1, "y": 1, "units": "screen"})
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
        answer = kara.cursor_tool({"action": "move", "x": 1, "y": 1, "units": "screen"})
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

    def test_box_resize_matches_slow_path(self):
        """Быстрый путь (resize BOX) даёт те же средние, что и цикл по пикселям."""
        from PIL import Image

        img = Image.new("L", screen_watch.FRAME_SIZE)
        width, height = screen_watch.FRAME_SIZE
        img.putdata([(x * 255) // (width - 1) for _y in range(height) for x in range(width)])
        fast = screen_watch.grab_frame(lambda: img)
        slow = screen_watch._cells_by_loop(img.resize(screen_watch.FRAME_SIZE))
        self.assertEqual(len(fast), len(slow))
        for got, expected in zip(fast, slow):
            self.assertAlmostEqual(got, expected, delta=1.5)


class CursorScreenGeometryTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Экран — виртуальный рабочий стол, а не первый монитор (task-135, находка 9)."""

    def test_driver_uses_virtual_desktop_metrics(self):
        metrics = {
            cursor_mod.SM_XVIRTUALSCREEN: -1920,
            cursor_mod.SM_YVIRTUALSCREEN: 0,
            cursor_mod.SM_CXVIRTUALSCREEN: 4480,
            cursor_mod.SM_CYVIRTUALSCREEN: 1440,
        }
        driver = cursor_mod.Driver.__new__(cursor_mod.Driver)  # без настоящего user32
        driver.user32 = SimpleNamespace(GetSystemMetrics=lambda index: metrics.get(index, 0))
        self.assertEqual(driver.screen_size(), (4480, 1440))
        self.assertEqual(driver.screen_rect(), (-1920, 0, 2560, 1440))

    def test_fake_driver_screen_rect_honours_origin(self):
        drv = cursor_mod.FakeDriver(screen=(100, 80), origin=(-100, 0))
        self.assertEqual(drv.screen_rect(), (-100, 0, 0, 80))
        self.assertEqual(drv.screen_size(), (100, 80))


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


class CursorUnitsTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Пересчёт координат: картинка look_screen → экран (task-85).

    Владелец жаловался, что Кара «мажет» по кнопкам: картинка снимка вдвое
    меньше экрана, а окно ещё и смещено. Здесь проверяются конкретные числа.
    """

    def shot(self, width=1280, height=720, origin=(0, 0),
             screen_width=2560, screen_height=1440, title="экран"):
        return vision.Snapshot("b64", title, width, height, 10,
                               origin=origin, screen_width=screen_width,
                               screen_height=screen_height)

    def test_image_units_use_scale_and_origin(self):
        kara = make_kara()
        kara._last_shot = self.shot()
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "click", "x": 640, "y": 360})
        self.assertIn(("move", 1280, 720), kara._cursor_driver_obj.calls)
        self.assertIn("(1280, 720) — это (640, 360) с картинки", answer)

    def test_window_origin_shift(self):
        """Окно в (100, 50), клик по картинке (10, 10) → (120, 70)."""
        kara = make_kara()
        kara._last_shot = self.shot(width=400, height=300, origin=(100, 50),
                                    screen_width=800, screen_height=600, title="Блокнот")
        p1, p2 = patched_sleep()
        with p1, p2:
            kara.cursor_tool({"action": "click", "x": 10, "y": 10})
        self.assertIn(("move", 120, 70), kara._cursor_driver_obj.calls)

    def test_click_inside_upscaled_fragment(self):
        """Фрагмент 300×80 от (1000, 700), zoom ×2: (300, 80) → (1150, 740)."""
        kara = make_kara()
        kara._last_shot = self.shot(width=600, height=160, origin=(1000, 700),
                                    screen_width=300, screen_height=80,
                                    title=vision.FRAGMENT_TITLE)
        p1, p2 = patched_sleep()
        with p1, p2:
            kara.cursor_tool({"action": "click", "x": 300, "y": 80})
        self.assertIn(("move", 1150, 740), kara._cursor_driver_obj.calls)

    def test_move_is_converted_too(self):
        kara = make_kara()
        kara._last_shot = self.shot()
        with patched_sleep()[0]:
            answer = kara.cursor_tool({"action": "move", "x": 100, "y": 50})
        self.assertIn(("move", 200, 100), kara._cursor_driver_obj.calls)
        self.assertIn("(200, 100) — это (100, 50) с картинки", answer)

    def test_screen_units_are_not_converted(self):
        kara = make_kara()
        kara._last_shot = self.shot()
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "click", "x": 640, "y": 360, "units": "screen"})
        self.assertIn(("move", 640, 360), kara._cursor_driver_obj.calls)
        self.assertNotIn("с картинки", answer)

    def test_units_are_case_insensitive(self):
        kara = make_kara()
        kara._last_shot = self.shot()
        with patched_sleep()[0]:
            kara.cursor_tool({"action": "move", "x": 10, "y": 10, "units": "SCREEN"})
        self.assertIn(("move", 10, 10), kara._cursor_driver_obj.calls)

    def test_bad_units_is_refused(self):
        kara = make_kara()
        answer = kara.cursor_tool({"action": "click", "x": 1, "y": 1, "units": "попугаи"})
        self.assertIn("units", answer)
        self.assertEqual(kara._cursor_driver_obj.calls, [])

    def test_without_shot_image_units_refuse(self):
        kara = make_kara()
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "click", "x": 100, "y": 100})
        self.assertEqual(kara._cursor_driver_obj.calls, [], "нажимать наугад нельзя")
        self.assertIn("снимка", answer)
        self.assertIn("look_screen", answer)
        self.assertIn('units="screen"', answer)

    def test_click_at_current_position_needs_no_shot(self):
        kara = make_kara()
        kara._cursor_driver_obj.pos = (33, 44)
        p1, p2 = patched_sleep()
        with p1, p2:
            answer = kara.cursor_tool({"action": "click"})
        self.assertIn("(33, 44)", answer)
        self.assertIn(("click", "left"), kara._cursor_driver_obj.calls)

    def test_scale_is_recalculated_after_new_shot(self):
        """Размер картинки изменился (другой монитор/масштаб) — коэффициент новый."""
        kara = make_kara()
        p1, p2 = patched_sleep()
        with p1, p2:
            kara._last_shot = self.shot(width=1280, height=720)
            kara.cursor_tool({"action": "move", "x": 100, "y": 100})
            kara._last_shot = self.shot(width=640, height=360)
            answer = kara.cursor_tool({"action": "move", "x": 100, "y": 100})
        self.assertIn(("move", 200, 200), kara._cursor_driver_obj.calls)
        self.assertIn(("move", 400, 400), kara._cursor_driver_obj.calls)
        self.assertIn("(400, 400) — это (100, 100) с картинки", answer)

    def test_shot_age_is_reported(self):
        """Возраст снимка: дешёвая честность — координаты могли устареть."""
        kara = make_kara()
        shot = self.shot()
        shot.created = time.monotonic() - 2.4
        kara._last_shot = shot
        with patched_sleep()[0]:
            answer = kara.cursor_tool({"action": "move", "x": 10, "y": 10})
        self.assertIn("снимок 2,4 с назад", answer)
        self.assertNotIn("снимок старый", answer)

    def test_fresh_shot_says_just_now(self):
        kara = make_kara()
        kara._last_shot = self.shot()
        with patched_sleep()[0]:
            answer = kara.cursor_tool({"action": "move", "x": 10, "y": 10})
        self.assertIn("снимок только что", answer)

    def test_stale_shot_warns_but_does_not_block(self):
        kara = make_kara()
        shot = self.shot()
        shot.created = time.monotonic() - 30.0
        kara._last_shot = shot
        with patched_sleep()[0]:
            answer = kara.cursor_tool({"action": "move", "x": 10, "y": 10})
        self.assertIn("снимок 30,0 с назад", answer)
        self.assertIn("снимок старый", answer)
        self.assertIn("look_screen", answer)
        # Предупреждение не запрещает действие: координаты всё равно пересчитаны.
        self.assertIn(("move", 20, 20), kara._cursor_driver_obj.calls)

    def test_age_is_not_mentioned_for_screen_units(self):
        kara = make_kara()
        kara._last_shot = self.shot()
        with patched_sleep()[0]:
            answer = kara.cursor_tool({"action": "move", "x": 10, "y": 10, "units": "screen"})
        self.assertNotIn("снимок", answer)

    def test_snapshot_is_remembered_by_look_screen(self):
        from core import main as main_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = type("L", (), {"tool_images": []})()
        shot = self.shot()
        with mock.patch.object(main_mod, "capture", create=True, return_value=shot):
            kara.look_screen_tool({})
        self.assertIs(kara._last_shot, shot)


if __name__ == "__main__":
    unittest.main()
