# -*- coding: utf-8 -*-
"""Окно чата Кары: оформление — шрифты, статус с пульс-точкой/таймером,
акцентные кнопки «Отправить» / «Очистить» / «Добавить файл».

История: 1.12.128 (20.12.2026) — по мотивам окна диалога Dewiar/Лира сделали
пузыри-подложки, шрифты, статус и акцентную «Отправить». Владелец посмотрел:
подложки-прямоугольники за текстом не нужны (вышли неровными), а «Очистить» и
«Добавить файл» попросил оформить как «Отправить». 1.12.129 — подложки убраны,
три кнопки в одном акцентном стиле; шрифты и статус остались.

Проверяем исходник preview.gd (без запуска Godot).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT, KaraTestCase  # noqa: E402

PREVIEW = PROJECT_ROOT / "preview" / "preview.gd"
FONTS = PROJECT_ROOT / "preview" / "fonts"
OLD_LAYER = PROJECT_ROOT / "preview" / "chat_bubble_layer.gd"


class ChatStyleContractTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.src = PREVIEW.read_text(encoding="utf-8")

    # --- подложек-пузырей больше нет --------------------------------------
    def test_no_bubble_underlays_left(self):
        for gone in ("chat_bubble", "CHAT_BUBBLE", "bubble_user", "bubble_assistant",
                     "_chat_kind_of", "_chat_shift_marks", "[right]", "chat_area"):
            self.assertNotIn(gone, self.src, "в окне чата остался след пузырей: %s" % gone)
        self.assertFalse(OLD_LAYER.exists(), "файл слоя пузырей должен быть удалён")

    def test_user_message_plain_again(self):
        self.assertIn('[b][color=#%s]Ты:[/color][/b]', self.src)
        self.assertNotIn("[/right]", self.src)

    def test_chat_log_is_direct_child_again(self):
        self.assertIn("vbox.add_child(chat_log)", self.src)

    # --- статус: пульс-точка и таймер ------------------------------------
    def test_status_row_exists(self):
        self.assertIn("chat_status_row = HBoxContainer.new()", self.src)
        self.assertIn("chat_status_row.visible = false", self.src)
        self.assertIn("chat_status_dot = ChatPulseDot.new()", self.src)
        self.assertIn("chat_status_label = Label.new()", self.src)
        self.assertIn("class ChatPulseDot extends Control:", self.src)
        self.assertIn("draw_circle", self.src)

    def test_status_timed_and_hidden(self):
        self.assertIn("func _chat_status_tick()", self.src)
        self.assertIn("Кара думает… %d с", self.src)
        self.assertIn("Time.get_ticks_msec() - chat_status_since", self.src)
        self.assertIn("chat_status_since = Time.get_ticks_msec()", self.src)
        self.assertIn("func _chat_status_hide()", self.src)
        unlock = self.src[self.src.index("func _chat_unlock() -> void:"):][:260]
        self.assertIn("_chat_status_hide()", unlock)
        # тик идёт и на скрытом окне аватара (ранний выход в _process)
        proc = self.src[self.src.index("func _process(delta: float) -> void:"):][:1800]
        self.assertIn("_chat_status_tick()", proc)

    # --- шрифты ----------------------------------------------------------
    def test_font_files_and_licences(self):
        for name in ("unbounded-var.ttf", "manrope-var.ttf", "OFL-Unbounded.txt", "OFL-Manrope.txt"):
            p = FONTS / name
            self.assertTrue(p.is_file(), "нет %s" % name)
            self.assertGreater(p.stat().st_size, 1000, "пустой %s" % name)
        for name in ("unbounded-var.ttf.import", "manrope-var.ttf.import"):
            self.assertTrue((FONTS / name).is_file(), "шрифт не импортирован: %s" % name)

    def test_fonts_wired_to_chat(self):
        self.assertIn('CHAT_FONT_DISPLAY_PATH := "res://preview/fonts/unbounded-var.ttf"', self.src)
        self.assertIn('CHAT_FONT_TEXT_PATH := "res://preview/fonts/manrope-var.ttf"', self.src)
        self.assertIn("func _chat_font_variation(path: String, weight: int)", self.src)
        self.assertIn("variation_opentype", self.src)
        self.assertIn("func _ensure_chat_fonts()", self.src)
        self.assertIn('chat_log.add_theme_font_override("normal_font", chat_font_text)', self.src)
        self.assertIn('chat_log.add_theme_font_override("bold_font", chat_font_display)', self.src)
        self.assertIn('chat_input.add_theme_font_override("font", chat_font_text)', self.src)

    # --- размер окна помнится (просьба владельца 20.12.2026) ---------------
    def test_window_size_persisted(self):
        # Дефолт 432×560; выбранный размер — view/chat_size в settings.cfg.
        self.assertIn("var chat_size := Vector2i(432, 560)", self.src)
        self.assertIn('cfg.get_value("view", "chat_size", chat_size)', self.src)
        self.assertIn('cfg.set_value("view", "chat_size", chat_size)', self.src)
        self.assertIn("chat_win.size = chat_size", self.src)
        self.assertIn("chat_win.size_changed.connect(_chat_size_changed)", self.src)
        self.assertIn("func _chat_size_changed() -> void:", self.src)
        self.assertIn("func _chat_size_save_tick() -> void:", self.src)
        self.assertIn("chat_size_guard", self.src)
        self.assertIn("chat_size = next", self.src)
        # Сохранение — отложенное (рамку тянут десятки раз), но при закрытии — сразу.
        self.assertIn("chat_size_save_at = Time.get_ticks_msec() + 400", self.src)
        self.assertIn("_chat_size_save_tick()", self.src)
        hide = self.src[self.src.index("func _chat_hide() -> void:"):][:420]
        self.assertIn("chat_size_save_at = 0", hide)
        self.assertIn("_save_settings()", hide)
        # Подгонка под маленький экран не должна затирать выбор владельца.
        block = self.src[self.src.index("func _place_chat_window()"):]
        block = block[:block.index("func _chat_hide()")]
        self.assertIn("chat_size_guard = true", block)
        self.assertIn("chat_size_guard = false", block)

    # --- акцентные кнопки: «Отправить», «Очистить», «Добавить файл» -------
    def test_three_accent_buttons(self):
        self.assertIn("func _chat_style_accent_button(btn: Button)", self.src)
        self.assertIn("func _chat_style_accent_buttons()", self.src)
        block = self.src[self.src.index("func _chat_style_accent_buttons() -> void:"):][:420]
        for name in ("chat_send_btn", "chat_clear_btn", "chat_file_btn"):
            self.assertIn("_chat_style_accent_button(%s)" % name, block,
                          "%s не в акцентном стиле" % name)
        self.assertIn("_chat_style_accent_buttons()", self.src[:self.src.index("func _apply_chat_theme")])

    def test_clear_button_is_accent_not_flat(self):
        self.assertIn("var chat_clear_btn: Button", self.src)
        self.assertIn("chat_clear_btn = Button.new()", self.src)
        self.assertIn('chat_clear_btn.text = "Очистить"', self.src)
        self.assertIn("chat_clear_btn.pressed.connect(_chat_clear)", self.src)
        block = self.src[self.src.index("chat_clear_btn = Button.new()"):][:320]
        self.assertNotIn("flat = true", block, "плоская кнопка не покажет акцентную заливку")

    def test_accent_style_colors(self):
        block = self.src[self.src.index("func _chat_style_accent_button(btn: Button)"):]
        block = block[:block.index("func _chat_style_accent_buttons()")]
        self.assertIn("StyleBoxFlat.new()", block)
        self.assertIn("sb.bg_color = accent", block)
        self.assertIn("set_corner_radius_all(9)", block)
        for st in ('"normal"', '"hover"', '"pressed"', '"disabled"'):
            self.assertIn(st, block)
        self.assertIn("Color(1, 1, 1)", block)
        self.assertIn("accent.lightened(0.12)", block)
        self.assertIn("accent.darkened(0.12)", block)


if __name__ == "__main__":
    unittest.main()
