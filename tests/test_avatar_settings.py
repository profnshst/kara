# -*- coding: utf-8 -*-
"""Оформление аватара из «Настроек…»: вкладка «Аватар» (просьба 18.12.2026).

Владелец: «вывести в окно настроек вкладку „Аватар“ и там масштаб, яркость и
прочее», потому что горячие клавиши -/= и [/] работали только при фокусе на
окне аватара и казались «не работающими».

Контракт: значения живут в settings.json (avatar_brightness / avatar_pale /
avatar_scale / avatar_android), вкладка сохраняет их через ядро, окно получает
сообщение settings и применяет на лету; клавиши окна теперь сообщают ядру
(avatar_view), чтобы настройки и вкладка не расходились.
"""

import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import config, main as main_mod, settings_ui  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
PREVIEW = (ROOT / "preview" / "preview.gd").read_text(encoding="utf-8")


class AvatarConfigTests(KaraTestCase, unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(config.DEFAULTS["avatar_brightness"], 0.49)
        self.assertEqual(config.DEFAULTS["avatar_pale"], 0.0)
        self.assertEqual(config.DEFAULTS["avatar_scale"], 1.0)
        self.assertIs(config.DEFAULTS["avatar_android"], True)

    def test_field_names(self):
        for field in ("avatar_brightness", "avatar_pale", "avatar_scale", "avatar_android"):
            self.assertIn(field, config.FIELD_NAMES, field)

    def test_valid_patch(self):
        merged, errors = config.apply_settings(
            {"avatar_brightness": 0.8, "avatar_pale": 0.3, "avatar_scale": 1.2,
             "avatar_android": False}
        )
        self.assertEqual(errors, {})
        self.assertEqual(merged["avatar_brightness"], 0.8)
        self.assertEqual(merged["avatar_pale"], 0.3)
        self.assertEqual(merged["avatar_scale"], 1.2)
        self.assertIs(merged["avatar_android"], False)

    def test_limits_and_garbage(self):
        base = dict(config.DEFAULTS)
        for field, bad in (("avatar_brightness", 5.0), ("avatar_pale", -1.0),
                           ("avatar_scale", 0.1), ("avatar_brightness", "ярко")):
            with self.subTest(field=field, bad=bad):
                merged, errors = config.apply_settings({field: bad}, base)
                self.assertIn(field, errors, "мусор должен попасть в ошибки")
                self.assertEqual(merged[field], base[field], "значение не должно меняться")

    def test_bool_understood(self):
        merged, errors = config.apply_settings({"avatar_android": "off"})
        self.assertEqual(errors, {})
        self.assertIs(merged["avatar_android"], False)


class NoteAvatarViewTests(KaraTestCase, unittest.TestCase):
    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        return kara

    def test_window_view_is_stored(self):
        kara = self.make_kara()
        kara.note_avatar_view(
            {"view": {"brightness": 0.73, "pale": 0.25, "scale": 1.3, "android": False}}
        )
        self.assertEqual(kara.settings["avatar_brightness"], 0.73)
        self.assertEqual(kara.settings["avatar_pale"], 0.25)
        self.assertEqual(kara.settings["avatar_scale"], 1.3)
        self.assertIs(kara.settings["avatar_android"], False)

    def test_garbage_is_ignored(self):
        kara = self.make_kara()
        with self.assertLogs("kara.main", level="WARNING"):
            kara.note_avatar_view({"view": {"brightness": 9.9, "pale": "синий"}})
        self.assertEqual(kara.settings["avatar_brightness"], 0.49)
        self.assertEqual(kara.settings["avatar_pale"], 0.0)

    def test_short_form_is_accepted(self):
        """Окно может прислать и просто dict без обёртки view."""
        kara = self.make_kara()
        kara.note_avatar_view({"brightness": 0.6, "android": False})
        self.assertEqual(kara.settings["avatar_brightness"], 0.6)
        self.assertIs(kara.settings["avatar_android"], False)


class AvatarViewMessageTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def test_handle_gui_routes_avatar_view(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        await kara.handle_gui(
            {"type": "avatar_view", "view": {"brightness": 0.7, "scale": 1.1}}
        )
        self.assertEqual(kara.settings["avatar_brightness"], 0.7)
        self.assertEqual(kara.settings["avatar_scale"], 1.1)

    async def test_get_settings_gives_avatar_keys(self):
        """Окно при подключении просит settings — аватарные поля обязаны быть."""
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        sent = []

        class Bridge:
            async def send(self, payload):
                sent.append(payload)

        kara.bridge = Bridge()
        await kara.handle_gui({"type": "get_settings"})
        self.assertTrue(sent)
        payload = sent[0]["settings"]
        for field in ("avatar_brightness", "avatar_pale", "avatar_scale", "avatar_android"):
            self.assertIn(field, payload, field)


class AvatarUiContractTests(KaraTestCase, unittest.TestCase):
    def test_tab_is_in_tabs(self):
        titles = [title for title, _ in settings_ui.TABS]
        self.assertIn("Аватар", titles)
        self.assertEqual(titles[0], "Общие", "«Аватар» — рядом с «Общими»")

    def test_colour_and_scale_settings_are_in_save_settings_message(self):
        """Вкладка сохраняет через ядро (save_settings), а не в обход."""
        source = (ROOT / "core" / "settings_ui.py").read_text(encoding="utf-8")
        for needle in ("avatar_brightness", "avatar_pale", "avatar_scale", "avatar_android",
                       '"type": "save_settings"'):
            self.assertIn(needle, source, needle)


class PreviewContractTests(KaraTestCase, unittest.TestCase):
    def test_preview_applies_avatar_from_core(self):
        for needle in ("avatar_brightness", "avatar_pale", "avatar_scale", "avatar_android"):
            self.assertIn(needle, PREVIEW, "окно не читает %s из settings" % needle)
        self.assertIn("func _apply_settings_msg", PREVIEW)
        self.assertIn("window_scale", PREVIEW)

    def test_preview_reports_hotkeys(self):
        self.assertIn("func _handle_view_hotkey", PREVIEW)
        self.assertIn('"type": "avatar_view"', PREVIEW)
        self.assertIn("_push_view_to_core()", PREVIEW)

    def test_hotkeys_work_in_chat_window_too(self):
        """Обработчик зовётся и из окна чата (когда поле ввода не в фокусе)."""
        self.assertIn("_handle_view_hotkey(key_event)", PREVIEW)
        block = PREVIEW.split("func _chat_window_input", 1)[1][:1600]
        self.assertIn("not _chat_input_focused()", block)
        self.assertIn("_handle_view_hotkey(key_event)", block)

    def test_window_scale_is_applied_on_ready(self):
        self.assertIn("func _apply_window_scale", PREVIEW)
        self.assertIn("_apply_window_scale(false)", PREVIEW)
        self.assertIn("600, 900", PREVIEW)

    def test_old_inline_hotkeys_are_gone(self):
        """Ветки -/= и [/] не дублируются в _unhandled_input — только в обработчике."""
        head = PREVIEW.split("func _unhandled_input", 1)[1].split("func _process", 1)[0]
        self.assertNotIn("KEY_BRACKETRIGHT", head, "ветка осталась в _unhandled_input")
        self.assertIn("_handle_view_hotkey(ev)", head)


class AvatarRenderContractTests(KaraTestCase, unittest.TestCase):
    """Свет и шейдеры аватара (18.12.2026: «лампа сзади», «белые блики в волосах»)."""

    def test_neutral_normal_fallback_for_hair(self):
        """У волос нет своих normal/spec-карт — заглушка нормали обязана быть (0.5,0.5,1)."""
        self.assertIn("neutral_normal_tex", PREVIEW)
        self.assertIn("Color(0.5, 0.5, 1.0, 1.0)", PREVIEW)
        self.assertIn("norm_tex if norm_tex != null else neutral_normal_tex", PREVIEW)
        self.assertIn("spec_tex if spec_tex != null else black_tex", PREVIEW,
                      "spec-заглушка должна быть чёрной (spec=0), а не белой")

    def test_hair_shader_is_matte(self):
        alpha = (ROOT / "preview" / "android_skin_alpha.gdshader").read_text(encoding="utf-8")
        self.assertIn("SPECULAR = 0.25", alpha)
        self.assertIn("0.58, 0.9", alpha, "шероховатость волос должна быть высокой")

    def test_rim_is_warm_and_soft(self):
        scene = (ROOT / "preview" / "preview.tscn").read_text(encoding="utf-8")
        self.assertIn("tonemap_mode = 4", scene, "тонмаппинг AgX не включён")
        self.assertNotIn("Color(0.75, 0.85, 1, 1)", scene, "холодный синий контровой вернулся")
        self.assertIn("Color(1, 0.96, 0.9, 1)", scene)

    def test_shader_rim_is_warm_not_blue(self):
        for name in ("android_skin.gdshader", "android_skin_alpha.gdshader"):
            text = (ROOT / "preview" / name).read_text(encoding="utf-8")
            self.assertIn("vec3(1.0, 0.93, 0.85)", text, name)
            self.assertNotIn("pale_color.rgb * (fres * rim_strength", text,
                             "%s: холодный fresnel-ореол вернулся" % name)

    def test_normal_and_spec_are_linear(self):
        for name in ("android_skin.gdshader", "android_skin_alpha.gdshader"):
            text = (ROOT / "preview" / name).read_text(encoding="utf-8")
            self.assertIn("uniform sampler2D normal_tex : hint_normal, filter_linear_mipmap;", text)
            self.assertIn("uniform sampler2D spec_tex : filter_linear_mipmap;", text)
            self.assertNotIn("normal_tex : hint_normal, filter_linear_mipmap, source_color", text)

    def test_mipmaps_for_textures(self):
        self.assertIn("func _mipmapped", PREVIEW)
        self.assertIn("img.generate_mipmaps()", PREVIEW)
        self.assertIn("_mipmapped(tex)", PREVIEW, "albedo должен получать мипы")
        self.assertIn("_mipmapped(loaded)", PREVIEW, "normal/spec — тоже")


class AvatarScaleBadgeCatchlightTests(KaraTestCase, unittest.TestCase):
    """1.12.125: масштаб до 250%, белая подложка бейджа, блики в глазах, поры."""

    def test_scale_max_250(self):
        merged, errors = config.apply_settings({"avatar_scale": 2.2})
        self.assertEqual(errors, {})
        self.assertEqual(merged["avatar_scale"], 2.2)
        merged, errors = config.apply_settings({"avatar_scale": 2.5})
        self.assertEqual(errors, {})
        merged, errors = config.apply_settings({"avatar_scale": 3.0})
        self.assertIn("avatar_scale", errors)
        self.assertEqual(merged["avatar_scale"], 1.0)

    def test_preview_accepts_scale_up_to_250(self):
        self.assertEqual(PREVIEW.count("0.8, 2.5"), 2, "клампы window_scale в обоих местах")
        self.assertNotIn("0.8, 1.5", PREVIEW)

    def test_big_window_aligned_top(self):
        """Окно выше экрана: верх прижимается к верху — лицо в кадре."""
        self.assertIn("target.y > bounds.size.y", PREVIEW)
        self.assertIn("tpos.y = bounds.position.y", PREVIEW)
        self.assertIn("size.y > bounds.size.y", PREVIEW)
        self.assertIn("clamped.y = bounds.position.y", PREVIEW)

    def test_badge_has_white_disc(self):
        """Владелец 18.12.2026: «внутри кольца розовую рубашку закрасить белым»."""
        self.assertIn("led_disc", PREVIEW)
        self.assertIn("CylinderMesh", PREVIEW)
        self.assertIn("Color(0.97, 0.97, 0.97, 1.0)", PREVIEW)
        self.assertIn("led_disc.position = Vector3(0.0, -0.001, 0.0)", PREVIEW)

    def test_badge_ring_visible_in_both_styles_at_attach(self):
        """1.12.121: кольцо в обоих стилях; в _attach_led стоял android_mode."""
        block = PREVIEW.split("func _attach_led", 1)[1][:2600]
        self.assertIn("led_ring.visible = avatar != null", block)
        self.assertNotIn("led_ring.visible = android_mode", block)

    def test_catchlights_exist_and_run_after_setup_face(self):
        self.assertIn("func _attach_catchlights", PREVIEW)
        self.assertIn("func _update_catchlights", PREVIEW)
        self.assertIn("_update_catchlights()", PREVIEW)
        self.assertIn("Bip01 LEye", PREVIEW)
        load = PREVIEW.split("func _load_model", 1)[1][:3000]
        self.assertLess(load.find("_setup_face(avatar)"), load.find("_attach_catchlights(avatar)"),
                        "catchlight вешаются ПОСЛЕ _setup_face (иначе face_sk == null)")
        self.assertIn("blink_time", PREVIEW)
        self.assertIn("0.0058", PREVIEW)

    def test_no_procedural_pores(self):
        """Владелец 18.12.2026: «выглядит неестественно» — процедурные поры убраны.

        Пробовали value-шум (2 октавы) как микрорельеф кожи; после просмотра кадров
        владелец попросил правки по порам убрать. Шейдер снова без шума — только
        нормаль/spec-карты модели.
        """
        skin = (ROOT / "preview" / "android_skin.gdshader").read_text(encoding="utf-8")
        for needle in ("kara_noise21", "kara_hash21", "detail_amount", "pore"):
            self.assertNotIn(needle, skin, "в шейдере остались следы пор: %s" % needle)
        alpha = (ROOT / "preview" / "android_skin_alpha.gdshader").read_text(encoding="utf-8")
        self.assertNotIn("kara_noise21", alpha)


if __name__ == "__main__":
    unittest.main()
