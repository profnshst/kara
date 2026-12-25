# -*- coding: utf-8 -*-
"""Снежинка вместо кольца — личный вид LED-индикатора «только для нашей Кары».

Владелец 25.12.2026: «Сделай у Кары LED-индикатор в виде такой снежинки.
Это не для всех, только для нашей Кары» (+ HTML/SVG-макет снежинки).

Что проверяем:
* SVG-ассет снежинки лежит в preview/assets и импортирован Godot; в нём белые
  штрихи (для окраски modulate), тёмный диск и ушки, нет фона/текста;
* окно (preview.gd) умеет оба вида: по умолчанию — прежнее кольцо с «К»,
  со снежинкой — Sprite3D (billboard), цвет/пульс — тот же modulate = c;
* вид включается ключом avatar_led = "snowflake" в settings.json; дефолт в
  config.py — "ring" (снежинка не для всех);
* мусор в avatar_led отклоняется.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT, KaraTestCase  # noqa: E402

PREVIEW = PROJECT_ROOT / "preview" / "preview.gd"
SVG = PROJECT_ROOT / "preview" / "assets" / "led_snowflake.svg"


class SnowflakeAssetTests(KaraTestCase, unittest.TestCase):
    def test_svg_asset_exists_and_imported(self):
        self.assertTrue(SVG.is_file(), "нет preview/assets/led_snowflake.svg")
        self.assertTrue((PROJECT_ROOT / "preview" / "assets" / "led_snowflake.svg.import").is_file(),
                        "SVG не импортирован Godot")
        text = SVG.read_text(encoding="utf-8")
        self.assertIn("<svg", text)
        self.assertIn("#ffffff", text, "штрихи должны быть белыми — их красит modulate")
        self.assertNotIn("#112a42", text, "тёмных заливок нет: ушки и кружок — цветом индикации")
        self.assertIn('<circle r="60" fill="#ffffff"/>', text, "кружок белый — его красит цвет индикации")
        self.assertIn('M6,-58 L34,-96 L43,-47 Z" fill="#ffffff"', text, "ушки тоже красит цвет индикации")
        self.assertIn('M-6,-58 L-34,-96 L-43,-47 Z" fill="#ffffff"', text, "ушки тоже красит цвет индикации")
        self.assertNotIn("<rect width=\"512\"", text, "фон-прямоугольник макета не нужен")
        self.assertNotIn("<text", text, "букву «К» рисует Label3D, а не текстура")

    def test_svg_has_six_big_and_six_small_rays(self):
        text = SVG.read_text(encoding="utf-8")
        for angle in (60, 120, 180, 240, 300):
            self.assertIn("rotate(%d)" % angle, text, "нет луча под %d°" % angle)
        for angle in (30, 90, 150, 210, 270, 330):
            self.assertIn("rotate(%d)" % angle, text, "нет малого луча под %d°" % angle)
        # кошачьи ушки из макета
        self.assertIn("M6,-58 L34,-96 L43,-47 Z", text)
        self.assertIn("M-6,-58 L-34,-96 L-43,-47 Z", text)
        self.assertIn("<circle r=\"60\"", text)


class SnowflakePreviewTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.src = PREVIEW.read_text(encoding="utf-8")

    def test_personal_toggle_defaults_off(self):
        self.assertIn("var led_snowflake := false", self.src,
                      "снежинка должна быть выключена по умолчанию — не для всех")
        self.assertIn('const LED_SNOW_SRC := "res://preview/assets/led_snowflake.svg"', self.src)

    def test_snowflake_sprite_is_billboarded_and_coloured_like_the_ring(self):
        self.assertIn("led_snow = Sprite3D.new()", self.src)
        self.assertIn("led_snow.texture = load(LED_SNOW_SRC)", self.src)
        self.assertIn("led_snow.billboard = BaseMaterial3D.BILLBOARD_ENABLED", self.src)
        self.assertIn("led_snow.pixel_size = LED_SNOW_PIXEL_SIZE", self.src)
        self.assertIn("led_snow.modulate = c", self.src, "снежинка должна брать цвет состояния")
        self.assertIn("led_label.modulate = Color(1.0, 1.0, 1.0, c.a)", self.src,
                      "на цветной заливке кружка буква белая")
        self.assertIn("led_ring.add_child(led_snow)", self.src)

    def test_toggle_switches_between_ring_and_snowflake(self):
        self.assertIn("func _apply_led_look() -> void:", self.src)
        block = self.src[self.src.index("func _apply_led_look() -> void:"):]
        block = block[:block.index("func _bridge_url")]
        self.assertIn("led_ring.mesh = null", block, "торус-кольцо не прячется")
        self.assertIn("led_ring.mesh = led_torus", block, "кольцо не возвращается")
        self.assertIn("led_snow.visible = true", block)
        self.assertIn("led_snow.visible = false", block)
        self.assertIn("led_disc.visible = false", block)
        self.assertIn("_apply_led_look()", self.src[self.src.index("func _attach_led"):][:4000])

    def test_avatar_led_setting_arrives_from_core(self):
        self.assertIn('d.has("avatar_led")', self.src)
        block = self.src[self.src.index('d.has("avatar_led")'):][:260]
        self.assertIn('== "snowflake"', block)
        self.assertIn("_apply_led_look()", block)

    def test_ring_badge_stays_the_default_path(self):
        # Старые контракты бейджа не сломаны: кольцо, белая подложка, «К».
        self.assertIn("led_label = Label3D.new()", self.src)
        self.assertIn("led_ring.add_child(led_label)", self.src)
        self.assertIn("led_ring.mesh = torus", self.src)
        self.assertIn("led_disc.position = Vector3(0.0, -0.001, 0.0)", self.src)


class SnowflakeConfigTests(KaraTestCase, unittest.TestCase):
    def test_default_is_ring_for_everyone(self):
        from core import config

        self.assertEqual(config.DEFAULTS.get("avatar_led"), "ring",
                         "дефолт обязан быть ring — снежинка только у нашей Кары")
        self.assertIn("avatar_led", config.FIELD_NAMES)

    def test_validation_accepts_both_and_rejects_garbage(self):
        from core import config

        s, e = config.apply_settings({"avatar_led": "snowflake"})
        self.assertEqual(s.get("avatar_led"), "snowflake")
        self.assertEqual(e, {})
        s2, e2 = config.apply_settings({"avatar_led": "ring"})
        self.assertEqual(s2.get("avatar_led"), "ring")
        self.assertEqual(e2, {})
        s3, e3 = config.apply_settings({"avatar_led": "moon"})
        self.assertEqual(s3.get("avatar_led"), "ring", "мусор не должен менять вид")
        self.assertIn("avatar_led", e3)


if __name__ == "__main__":
    unittest.main()
