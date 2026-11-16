# -*- coding: utf-8 -*-
"""Размер экрана и пересчёт координат «картинка → экран» (task-85).

Герметично: GetSystemMetrics подменяется, ImageGrab — двойник, настоящая мышь
не двигается.
"""

import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase
from PIL import Image

from core import screen_scale, vision


class ScreenSizeTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        screen_scale.forget()
        self.addCleanup(screen_scale.forget)

    def test_asks_once_and_remembers(self):
        query = mock.Mock(return_value=(2560, 1440))
        with mock.patch.object(screen_scale, "_query", query):
            self.assertEqual(screen_scale.screen_size(), (2560, 1440))
            self.assertEqual(screen_scale.screen_size(), (2560, 1440))
            self.assertEqual(screen_scale.screen_size(), (2560, 1440))
        self.assertEqual(query.call_count, 1, "размер экрана спрашивают один раз")

    def test_refresh_asks_again(self):
        query = mock.Mock(return_value=(2560, 1440))
        with mock.patch.object(screen_scale, "_query", query):
            screen_scale.screen_size()
            screen_scale.refresh()
        self.assertEqual(query.call_count, 2)

    def test_refresh_updates_after_change(self):
        with mock.patch.object(screen_scale, "_query", return_value=(2560, 1440)):
            self.assertEqual(screen_scale.screen_size(), (2560, 1440))
        with mock.patch.object(screen_scale, "_query", return_value=(1920, 1080)):
            self.assertEqual(screen_scale.refresh(), (1920, 1080))
            self.assertEqual(screen_scale.screen_size(), (1920, 1080))

    def test_note_observed_refreshes_only_on_change(self):
        with mock.patch.object(screen_scale, "_query", return_value=(2560, 1440)):
            screen_scale.screen_size()
            query = mock.Mock(return_value=(3840, 2160))
            with mock.patch.object(screen_scale, "_query", query):
                # Тот же размер кадра — спрашивать нечего.
                self.assertEqual(screen_scale.note_observed(2560, 1440), (2560, 1440))
                query.assert_not_called()
                # Кадр другого размера — значит разрешение сменилось: спрашиваем.
                self.assertEqual(screen_scale.note_observed(3840, 2160), (3840, 2160))
                query.assert_called_once()
                # Дальше размер уже в кэше: новых запросов нет.
                self.assertEqual(screen_scale.note_observed(3840, 2160), (3840, 2160))
                query.assert_called_once()

    def test_note_observed_ignores_garbage(self):
        with mock.patch.object(screen_scale, "_query", return_value=(2560, 1440)):
            screen_scale.screen_size()
        with mock.patch.object(screen_scale, "_query", return_value=(2560, 1440)) as query:
            self.assertEqual(screen_scale.note_observed(0, 0), (2560, 1440))
            self.assertEqual(screen_scale.note_observed("мусор", None), (2560, 1440))
            query.assert_not_called()

    def test_garbage_size_is_ignored(self):
        with mock.patch.object(screen_scale, "_query", return_value=(0, 0)):
            self.assertEqual(screen_scale.screen_size(), (0, 0))
        with mock.patch.object(screen_scale, "_query", side_effect=OSError("нет")) as bad:
            self.assertEqual(screen_scale.refresh(), (0, 0))
        bad.assert_called_once()

    def test_forget_clears_cache(self):
        with mock.patch.object(screen_scale, "_query", return_value=(1600, 900)):
            self.assertEqual(screen_scale.screen_size(), (1600, 900))
        screen_scale.forget()
        with mock.patch.object(screen_scale, "_query", return_value=(1024, 768)) as query:
            self.assertEqual(screen_scale.screen_size(), (1024, 768))
        query.assert_called_once()

    def test_constants_are_win32_metrics(self):
        self.assertEqual(screen_scale.SM_CXSCREEN, 0)
        self.assertEqual(screen_scale.SM_CYSCREEN, 1)


class GeometryTests(KaraTestCase, unittest.TestCase):
    """Числа из поручения владельца: коэффициент и origin."""

    def make_shot(self, title="Блокнот", width=400, height=300,
                  origin=(100, 50), screen_width=800, screen_height=600):
        return vision.Snapshot("b64", title, width, height, 10,
                               origin=origin, screen_width=screen_width,
                               screen_height=screen_height)

    def test_scale_is_screen_over_image(self):
        shot = self.make_shot(width=1280, height=720, origin=(0, 0),
                              screen_width=2560, screen_height=1440)
        self.assertAlmostEqual(shot.scale_x, 2.0)
        self.assertAlmostEqual(shot.scale_y, 2.0)

    def test_full_hd_is_scale_one(self):
        shot = self.make_shot(width=1920, height=1080, origin=(0, 0),
                              screen_width=1920, screen_height=1080)
        self.assertAlmostEqual(shot.scale_x, 1.0)
        self.assertEqual(vision.image_to_screen(shot, 500, 300), (500, 300))

    def test_window_origin_is_added(self):
        """Окно в (100, 50), клик по картинке (10, 10) → (120, 70)."""
        shot = self.make_shot()
        self.assertEqual(vision.image_to_screen(shot, 10, 10), (120, 70))

    def test_window_with_scale(self):
        """То же окно, но картинка вдвое меньше области: (10, 10) → (120, 70)."""
        shot = self.make_shot(width=400, height=300, origin=(100, 50),
                              screen_width=800, screen_height=600)
        self.assertAlmostEqual(shot.scale_x, 2.0)
        self.assertEqual(vision.image_to_screen(shot, 10, 10), (120, 70))

    def test_half_screen_image(self):
        shot = self.make_shot(width=1280, height=720, origin=(0, 0),
                              screen_width=2560, screen_height=1440)
        self.assertEqual(vision.image_to_screen(shot, 640, 360), (1280, 720))

    def test_upscaled_fragment_is_divided(self):
        """Фрагмент 300×80 от (1000, 700) с zoom=2: картинка 600×160, (300, 80) → (1150, 740)."""
        shot = self.make_shot(title=vision.FRAGMENT_TITLE, width=600, height=160,
                              origin=(1000, 700), screen_width=300, screen_height=80)
        self.assertAlmostEqual(shot.zoom, 2.0)
        self.assertAlmostEqual(shot.scale_x, 0.5)
        self.assertEqual(vision.image_to_screen(shot, 300, 80), (1150, 740))

    def test_snapshot_without_geometry_behaves_as_screen(self):
        shot = vision.Snapshot("b64", "экран", 800, 600, 10)
        self.assertEqual(shot.origin, (0, 0))
        self.assertAlmostEqual(shot.scale_x, 1.0)
        self.assertEqual(vision.image_to_screen(shot, 5, 6), (5, 6))

    def test_to_screen_method_matches_function(self):
        shot = self.make_shot()
        self.assertEqual(shot.to_screen(3, 4), vision.image_to_screen(shot, 3, 4))

    def test_scale_recalculated_for_another_image(self):
        first = self.make_shot(width=1280, height=720, origin=(0, 0),
                               screen_width=2560, screen_height=1440)
        second = self.make_shot(width=640, height=360, origin=(0, 0),
                                screen_width=2560, screen_height=1440)
        self.assertEqual(vision.image_to_screen(first, 100, 100), (200, 200))
        self.assertEqual(vision.image_to_screen(second, 100, 100), (400, 400))


class CaptureGeometryTests(KaraTestCase, unittest.TestCase):
    def test_full_screen_capture_has_origin_zero(self):
        image = Image.new("RGB", (2560, 1440), (10, 10, 10))
        with mock.patch.object(vision, "_foreground_box", return_value=(None, vision.SCREEN_TITLE)), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image) as grab, \
                mock.patch.object(screen_scale, "note_observed") as note:
            shot = vision.capture(1280, 70)
        grab.assert_called_once_with()
        self.assertEqual(shot.origin, (0, 0))
        self.assertEqual((shot.screen_width, shot.screen_height), (2560, 1440))
        self.assertEqual((shot.width, shot.height), (1280, 720))
        self.assertAlmostEqual(shot.scale_x, 2.0)
        note.assert_called_once_with(2560, 1440)

    def test_window_capture_has_window_origin(self):
        image = Image.new("RGB", (800, 600), (10, 10, 10))
        with mock.patch.object(vision, "_foreground_box", return_value=((100, 50, 900, 650), "Блокнот")), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image) as grab, \
                mock.patch.object(screen_scale, "note_observed") as note:
            shot = vision.capture(1280, 70)
        grab.assert_called_once_with(bbox=(100, 50, 900, 650), all_screens=True)
        self.assertEqual(shot.origin, (100, 50))
        self.assertEqual((shot.screen_width, shot.screen_height), (800, 600))
        self.assertAlmostEqual(shot.scale_x, 1.0)
        note.assert_not_called()


class RegionTests(KaraTestCase, unittest.TestCase):
    def test_wide_region_is_not_resized(self):
        """Область шире 400 px: ни увеличения, ни уменьшения — как сняли."""
        image = Image.new("RGB", (800, 300), (200, 30, 30))
        with mock.patch.object(screen_scale, "virtual_screen", return_value=(0, 0, 2560, 1440)), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image) as grab, \
                mock.patch.object(vision, "_shrink") as shrink:
            shot = vision.capture_region({"x": 1000, "y": 700, "w": 800, "h": 300}, 80)
        grab.assert_called_once_with(bbox=(1000, 700, 1800, 1000), all_screens=True)
        shrink.assert_not_called()
        self.assertEqual((shot.width, shot.height), (800, 300), "фрагмент не должен меняться")
        self.assertAlmostEqual(shot.zoom, 1.0)
        self.assertEqual(shot.origin, (1000, 700))
        self.assertEqual(vision.image_to_screen(shot, 10, 10), (1010, 710))

    def test_narrow_region_is_upscaled_automatically(self):
        """Мелкий участок (уже 400 px) увеличивается сам, ×2 — иначе текст не читается."""
        image = Image.new("RGB", (300, 80), (200, 30, 30))
        with mock.patch.object(screen_scale, "virtual_screen", return_value=(0, 0, 2560, 1440)), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image):
            shot = vision.capture_region({"x": 1000, "y": 700, "w": 300, "h": 80}, 80)
        self.assertEqual((shot.width, shot.height), (600, 160))
        self.assertAlmostEqual(shot.zoom, 2.0)
        self.assertAlmostEqual(shot.scale_x, 0.5)
        self.assertEqual(vision.image_to_screen(shot, 300, 80), (1150, 740))

    def test_auto_zoom_boundary(self):
        """Ровно 400 px — уже не мелкий; 399 px — ещё мелкий."""
        for width, expected_zoom in ((400, 1.0), (399, 2.0)):
            with self.subTest(width=width):
                image = Image.new("RGB", (width, 100), (0, 0, 0))
                with mock.patch.object(screen_scale, "virtual_screen", return_value=(0, 0, 2560, 1440)), \
                        mock.patch.object(vision.ImageGrab, "grab", return_value=image):
                    shot = vision.capture_region({"x": 0, "y": 0, "w": width, "h": 100}, 80)
                self.assertAlmostEqual(shot.zoom, expected_zoom)
                self.assertEqual(shot.width, int(width * expected_zoom))

    def test_explicit_zoom_overrides_autozoom(self):
        image = Image.new("RGB", (300, 80), (200, 30, 30))
        with mock.patch.object(screen_scale, "virtual_screen", return_value=(0, 0, 2560, 1440)), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image):
            flat = vision.capture_region({"x": 1000, "y": 700, "w": 300, "h": 80, "zoom": 1}, 80)
            triple = vision.capture_region({"x": 1000, "y": 700, "w": 300, "h": 80, "zoom": 3}, 80)
        self.assertEqual((flat.width, flat.height), (300, 80), "zoom=1 отменяет автоувеличение")
        self.assertAlmostEqual(flat.zoom, 1.0)
        self.assertEqual(vision.image_to_screen(flat, 10, 10), (1010, 710))
        self.assertEqual((triple.width, triple.height), (900, 240))
        self.assertAlmostEqual(triple.zoom, 3.0)

    def test_wide_region_with_explicit_zoom_is_capped(self):
        image = Image.new("RGB", (800, 300), (0, 0, 0))
        with mock.patch.object(screen_scale, "virtual_screen", return_value=(0, 0, 2560, 1440)), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image):
            shot = vision.capture_region({"x": 100, "y": 100, "w": 800, "h": 300, "zoom": 2},
                                         80, max_width=1280)
        self.assertEqual(shot.width, 1280)
        self.assertEqual(shot.screen_width, 800)
        self.assertEqual(vision.image_to_screen(shot, 640, 240), (500, 250))

    def test_region_list_form(self):
        image = Image.new("RGB", (500, 200), (0, 0, 0))
        with mock.patch.object(screen_scale, "virtual_screen", return_value=(0, 0, 2560, 1440)), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image):
            shot = vision.capture_region([100, 100, 500, 200], 80)
        self.assertEqual(shot.origin, (100, 100))
        self.assertEqual((shot.width, shot.height), (500, 200))
        self.assertAlmostEqual(shot.zoom, 1.0)

    def test_big_region_is_capped_to_max_width(self):
        image = Image.new("RGB", (2000, 1000), (0, 0, 0))
        with mock.patch.object(screen_scale, "virtual_screen", return_value=(0, 0, 2560, 1440)), \
                mock.patch.object(vision.ImageGrab, "grab", return_value=image):
            shot = vision.capture_region({"x": 0, "y": 0, "w": 2000, "h": 1000}, 80, max_width=1280)
        self.assertEqual(shot.width, 1280)
        self.assertEqual(shot.screen_width, 2000)
        self.assertEqual(shot.screen_height, 1000)
        # Коэффициент считается от фактических размеров картинки (1280×640).
        self.assertEqual(vision.image_to_screen(shot, 640, 640), (1000, 1000))
        self.assertEqual(vision.image_to_screen(shot, 640, 500), (1000, 781))

    def test_bad_regions_are_refused(self):
        bad = [
            {"x": 0, "y": 0, "w": 0, "h": 100},
            {"x": 0, "y": 0, "w": 4, "h": 4},
            {"x": "тут", "y": 0, "w": 100, "h": 100},
            {"x": 0, "y": 0, "w": 100, "h": 100, "zoom": 9},
            {"x": 0, "y": 0, "w": 100, "h": 100, "zoom": "два"},
            "мусор",
            {"x": 0, "y": 0},
        ]
        for region in bad:
            with self.subTest(region=region):
                with self.assertRaises(vision.RegionError):
                    vision._normalize_region(region, screen=(0, 0, 2560, 1440))

    def test_region_is_clamped_to_screen(self):
        x, y, w, h, zoom = vision._normalize_region({"x": 2500, "y": 1400, "w": 300, "h": 200},
                                                    screen=(0, 0, 2560, 1440))
        self.assertEqual(x, 2500)
        self.assertEqual(w, 60)
        self.assertGreaterEqual(y, 0)
        self.assertEqual(h, 40)

    def test_region_without_screen_keeps_numbers(self):
        x, y, w, h, zoom = vision._normalize_region({"x": 10, "y": 20, "w": 100, "h": 50}, screen=(0, 0, 0, 0))
        self.assertEqual((x, y, w, h), (10, 20, 100, 50))
        self.assertIsNone(zoom, "без явного zoom решение об увеличении — за capture_region")

    def test_explicit_zoom_survives_normalization(self):
        for value in (1, 2, 3):
            with self.subTest(zoom=value):
                _x, _y, _w, _h, zoom = vision._normalize_region(
                    {"x": 0, "y": 0, "w": 100, "h": 50, "zoom": value}, screen=(0, 0, 0, 0)
                )
                self.assertEqual(zoom, value)

    def test_region_on_second_monitor_is_not_moved(self):
        """Монитор слева: координаты отрицательные — прижимать их к нулю нельзя."""
        bounds = (-1920, 0, 4480, 1440)  # 1920 слева + 2560 главный
        x, y, w, h, zoom = vision._normalize_region(
            {"x": -1500, "y": 300, "w": 400, "h": 200}, screen=bounds
        )
        self.assertEqual((x, y, w, h), (-1500, 300, 400, 200))

    def test_region_outside_all_monitors_is_refused(self):
        with self.assertRaises(vision.RegionError):
            vision._normalize_region({"x": 9000, "y": 9000, "w": 300, "h": 200},
                                     screen=(0, 0, 2560, 1440))

    def test_virtual_screen_from_metrics(self):
        screen_scale.forget()
        self.addCleanup(screen_scale.forget)
        with mock.patch.object(screen_scale, "_query", return_value=(2560, 1440)), \
                mock.patch.object(screen_scale, "_query_virtual",
                                  return_value=(-1920, 0, 4480, 1440)) as virt:
            self.assertEqual(screen_scale.virtual_screen(), (-1920, 0, 4480, 1440))
            self.assertEqual(screen_scale.virtual_screen(), (-1920, 0, 4480, 1440))
        virt.assert_called_once()

    def test_virtual_screen_falls_back_to_primary(self):
        screen_scale.forget()
        self.addCleanup(screen_scale.forget)
        with mock.patch.object(screen_scale, "_query", return_value=(2560, 1440)), \
                mock.patch.object(screen_scale, "_query_virtual", return_value=(0, 0, 0, 0)):
            self.assertEqual(screen_scale.virtual_screen(), (0, 0, 2560, 1440))

    def test_virtual_metrics_constants(self):
        self.assertEqual(screen_scale.SM_CXVIRTUALSCREEN, 78)
        self.assertEqual(screen_scale.SM_CYVIRTUALSCREEN, 79)


if __name__ == "__main__":
    unittest.main()
