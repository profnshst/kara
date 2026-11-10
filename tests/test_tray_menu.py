# -*- coding: utf-8 -*-
"""Сторож меню трея: пока меню открыто, окно отпускает «поверх всех».

Живая жалоба владельца 10.11.2026: «когда открываю трей, он проваливается за
Кару». Причина — наша же правка 1.8.3: окно аватара теперь всегда «поверх всех»,
а меню трея рисуется обычным всплывающим окном Windows (класс «#32768») и
оказывается под аватаром.
"""

import unittest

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


if __name__ == "__main__":
    unittest.main()
