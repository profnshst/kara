"""Исчезновение Кары и бейдж на груди — контракты, которые легко сломать.

Живая находка владельца 29.11.2026: «когда она исчезает, хвост её волос лишний
прорисовывается». Замеры показали, что затухание шло альфа-смешиванием, и там,
где слои накладывались (волосы — много перекрывающихся плоскостей), альфа
складывалась: при общем затухании 0.25 волосы держались до 0.65.

Теперь Кара гаснет «сеткой» (screen-door): пиксели отбрасываются по узору, а не
становятся прозрачными. Замер после правки: закрытие 25.6 % по всему силуэту,
24.9 % в области головы и 25.9 % на теле — то есть ровно как задумано, без
залипания. Эти проверки держат механизм на месте.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT  # noqa: E402

PREVIEW_DIR = PROJECT_ROOT / "preview"
SKIN = (PREVIEW_DIR / "android_skin.gdshader").read_text(encoding="utf-8")
SKIN_ALPHA = (PREVIEW_DIR / "android_skin_alpha.gdshader").read_text(encoding="utf-8")
PREVIEW = (PREVIEW_DIR / "preview.gd").read_text(encoding="utf-8")


class ScreenDoorFadeTests(unittest.TestCase):
    """Затухание обязано идти отбрасыванием, а не накоплением альфы."""

    def test_both_shaders_discard_by_dither(self):
        for name, text in (("android_skin", SKIN), ("android_skin_alpha", SKIN_ALPHA)):
            with self.subTest(shader=name):
                self.assertIn("discard;", text, "нет растворения «сеткой»")
                self.assertIn(
                    "fade_alpha < kara_dither(FRAGCOORD.xy)",
                    text,
                    "затухание не сравнивается с узором",
                )

    def test_alpha_is_not_multiplied_by_fade(self):
        """Ни один шейдер не умножает альфу на fade_alpha.

        Именно это умножение складывалось на перекрывающихся слоях и оставляло
        хвост волос видимым, когда всё остальное уже погасло.
        """
        self.assertNotIn("tex.a * fade_alpha", SKIN_ALPHA)
        self.assertNotIn("ALPHA = fade_alpha", SKIN_ALPHA)
        self.assertNotIn("ALPHA", SKIN, "кожа снова стала прозрачной")

    def test_skin_surface_is_opaque(self):
        """У тела и головы альфы нет вовсе: складываться нечему."""
        self.assertNotIn("ALPHA", SKIN, "кожа снова стала прозрачной")

    def test_hair_keeps_texture_alpha(self):
        """Форма волос и ресниц рисуется текстурной альфой — её не убираем."""
        self.assertIn("ALPHA = tex.a;", SKIN_ALPHA)

    def test_one_dither_pattern_for_the_whole_avatar(self):
        """Узор один и тот же: иначе растворение шло бы разными рисунками."""
        first = SKIN.split("float kara_dither")[1].split("}")[0]
        second = SKIN_ALPHA.split("float kara_dither")[1].split("}")[0]
        self.assertEqual(first, second, "узор растворения разошёлся между шейдерами")


class BadgeTests(unittest.TestCase):
    """Кольцо индикации стало бейджем: буква «К» внутри кольца (как в ярлыке)."""

    def test_badge_letter_is_created_in_the_ring(self):
        self.assertIn('const BADGE_LETTER := "К"', PREVIEW)
        self.assertIn("led_label = Label3D.new()", PREVIEW)
        self.assertIn("led_label.text = BADGE_LETTER", PREVIEW)
        self.assertIn("led_ring.add_child(led_label)", PREVIEW, "буква не в кольце")

    def test_badge_faces_the_camera(self):
        """Буква читается с любого ракурса — иначе она была бы видна только спереди."""
        self.assertIn("led_label.billboard = BaseMaterial3D.BILLBOARD_ENABLED", PREVIEW)

    def test_ring_keeps_state_colour(self):
        """Цвет состояния остаётся у кольца: бейдж — по-прежнему индикатор."""
        self.assertIn("led_mat.albedo_color = c", PREVIEW)
        self.assertIn("led_mat.emission = c", PREVIEW)

    def test_letter_uses_the_ring_colour(self):
        """Буква — того же цвета, что кольцо (просьба владельца 29.11.2026).

        Своего «белого как в ярлыке» цвета у неё быть не должно: иначе бейдж
        перестаёт повторять цвет состояния.
        """
        self.assertIn("led_label.modulate = c", PREVIEW, "буква не берёт цвет кольца")
        self.assertNotIn("BADGE_LETTER_COLOR", PREVIEW)

    def test_badge_is_cleared_with_the_avatar(self):
        """При перезагрузке модели бейдж обнуляется вместе с кольцом."""
        self.assertGreaterEqual(
            PREVIEW.count("led_label = null"), 2, "бейдж не обнуляется при смене модели"
        )


if __name__ == "__main__":
    unittest.main()
