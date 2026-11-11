# -*- coding: utf-8 -*-
"""Сторож верхнего окна: пока верх нужен оболочке, окно отпускает «поверх всех».

Живые жалобы владельца:
* 10.11.2026 — «когда открываю трей, он проваливается за Кару»: окно аватара
  всегда «поверх всех» (1.8.3), а меню рисуется обычным всплывающим окном
  Windows (класс «#32768»);
* 11.11.2026 — «время, за которое Кара выскакивает поверх окошка трея, ~1 с;
  список программ в трее проваливается за Кару, не успеваю открыть меню».
  Причина второго: сторож следил ТОЛЬКО за меню самой Кары, а «список программ
  в трее» — окно проводника (панель скрытых значков).
"""

import unittest
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase

from core import tray


class MenuWatchTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._interval = tray.MENU_WATCH_INTERVAL
        tray.MENU_WATCH_INTERVAL = 0.0  # проверки не должны ждать
        self.addCleanup(setattr, tray, "MENU_WATCH_INTERVAL", self._interval)

    def run_watch(self, states):
        """Прогоняет сторож по заданной последовательности состояний меню."""
        sent = []
        queue = list(states)

        def should_stop():
            return not queue

        def is_open():
            return queue.pop(0)

        tray.watch_menu(should_stop, sent.append, is_open=is_open)
        return sent

    def test_pause_on_open_and_resume_on_close(self):
        self.assertEqual(
            self.run_watch([False, True, True, False]),
            ["topmost_pause", "topmost_resume"],
        )

    def test_no_menu_no_commands(self):
        self.assertEqual(self.run_watch([False, False, False]), [])

    def test_open_menu_sends_pause_once(self):
        self.assertEqual(self.run_watch([True, True, True, True]), ["topmost_pause"])

    def test_second_menu_gets_its_own_pause(self):
        self.assertEqual(
            self.run_watch([True, False, True, False]),
            ["topmost_pause", "topmost_resume", "topmost_pause", "topmost_resume"],
        )

    def test_broken_checker_does_not_break_the_watch(self):
        sent = []
        calls = {"n": 0}

        def is_open():
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("окно исчезло")
            return False

        tray.watch_menu(lambda: calls["n"] >= 3, sent.append, is_open=is_open)
        self.assertEqual(sent, [], "ошибка проверки не должна слать команды")

    def test_menu_class_constant(self):
        self.assertEqual(tray.MENU_WINDOW_CLASS, "#32768")

    def test_menu_is_open_returns_bool(self):
        value = tray.menu_is_open()
        self.assertIsInstance(value, bool)


class ShellPopupTests(KaraTestCase, unittest.TestCase):
    """Когда окно Кары обязано уступить верх оболочке Windows."""

    def check(self, windows, cursor=None):
        with mock.patch.object(tray, "_visible_shell_windows", return_value=windows), \
                mock.patch.object(tray, "_cursor_position", return_value=cursor), \
                mock.patch.object(tray, "_screen_size", return_value=(2560, 1440)):
            return tray.shell_popup_is_open()

    def test_nothing_open(self):
        self.assertFalse(self.check([]))
        self.assertFalse(self.check([("Chrome_WidgetWin_1", (0, 0, 800, 600))]))

    def test_any_menu_counts(self):
        self.assertTrue(self.check([("#32768", (100, 100, 300, 300))]))

    def test_tray_overflow_panel_counts(self):
        self.assertTrue(self.check([("NotifyIconOverflowWindow", (2200, 1000, 2560, 1380))]))

    def test_windows11_overflow_panel_counts(self):
        self.assertTrue(
            self.check([("TopLevelWindowForOverflowXamlIsland", (2200, 1000, 2560, 1380))])
        )

    def test_system_flyouts_count(self):
        for cls in ("Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow",
                    "Shell_InputSwitchTopLevelWindow"):
            with self.subTest(cls=cls):
                self.assertTrue(self.check([(cls, (0, 0, 400, 400))]))

    def test_taskbar_alone_does_not_count(self):
        taskbar = [("Shell_TrayWnd", (0, 1379, 2560, 1440))]
        self.assertFalse(self.check(taskbar, cursor=(1200, 400)))

    def test_taskbar_under_cursor_counts(self):
        taskbar = [("Shell_TrayWnd", (0, 1379, 2560, 1440))]
        self.assertTrue(self.check(taskbar, cursor=(2300, 1400)))

    def test_taskbar_margin_is_small(self):
        taskbar = [("Shell_TrayWnd", (0, 1379, 2560, 1440))]
        self.assertTrue(self.check(taskbar, cursor=(2300, 1379 - 4)))
        self.assertFalse(self.check(taskbar, cursor=(2300, 1379 - 40)))

    def test_secondary_taskbar_counts(self):
        second = [("Shell_SecondaryTrayWnd", (2560, 0, 2600, 1440))]
        self.assertTrue(self.check(second, cursor=(2580, 700)))

    def test_fullscreen_uwp_surface_does_not_count(self):
        """Полноэкранная UWP-поверхность видна всегда — верх уступать нельзя.

        Живая проверка 11.11.2026: `Windows.UI.Core.CoreWindow` размером
        2560x1440 заставляла сторожа уступать верх постоянно.
        """
        self.assertFalse(self.check([("Windows.UI.Core.CoreWindow", (0, 0, 2560, 1440))]))
        self.assertTrue(self.check([("Windows.UI.Core.CoreWindow", (1100, 300, 1460, 800))]))

    def test_watch_uses_shell_check_by_default(self):
        """Сторож по умолчанию смотрит на оболочку, а не только на меню Кары."""
        import inspect

        signature = inspect.signature(tray.watch_menu)
        default = signature.parameters["is_open"].default
        self.assertIs(default, tray.shell_popup_is_open)


if __name__ == "__main__":
    unittest.main()
