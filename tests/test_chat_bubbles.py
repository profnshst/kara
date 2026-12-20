# -*- coding: utf-8 -*-
"""Окно чата Кары: пузыри, строка статуса с пульс-точкой/таймером, шрифты.

Сделано по мотивам окна диалога Dewiar/Лира (20.12.2026): скруглённые плашки
за сообщениями, «Ты» справа / «Кара» слева, акцентная кнопка «Отправить»,
пульсирующая точка и таймер «Кара думает… N с», шрифты Manrope + Unbounded.

Контракт: текст/выделение/ссылки/прокрутка остаются за RichTextLabel (chat_log),
а «пузыри» рисует отдельный слой-подложка preview/chat_bubble_layer.gd.
Проверяем исходники (как test_chat_theme.py) — без запуска Godot.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT, KaraTestCase  # noqa: E402

PREVIEW = PROJECT_ROOT / "preview" / "preview.gd"
LAYER = PROJECT_ROOT / "preview" / "chat_bubble_layer.gd"
FONTS = PROJECT_ROOT / "preview" / "fonts"


class ChatBubbleContractTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.src = PREVIEW.read_text(encoding="utf-8")
        self.layer = LAYER.read_text(encoding="utf-8")

    # --- пузыри ----------------------------------------------------------
    def test_layer_file_exists_and_draws_rounded_boxes(self):
        self.assertTrue(LAYER.is_file(), "нет preview/chat_bubble_layer.gd")
        self.assertIn("extends Control", self.layer)
        self.assertIn("StyleBoxFlat", self.layer)
        self.assertIn("corner_radius", self.layer)
        self.assertIn("draw_style_box", self.layer)

    def test_layer_geometry_from_richtextlabel(self):
        for needle in ("get_paragraph_offset", "get_line_offset", "get_line_range",
                       "get_v_scroll_bar", "get_parsed_text"):
            self.assertIn(needle, self.layer, "слой пузырей не использует %s" % needle)
        self.assertIn("paragraph", self.layer)

    def test_preview_has_bubble_layer(self):
        self.assertIn("const CHAT_BUBBLE_LAYER := preload", self.src)
        self.assertIn("chat_bubbles = CHAT_BUBBLE_LAYER.new()", self.src)
        self.assertIn("chat_area.add_child(chat_bubbles)", self.src)
        self.assertIn("chat_area.add_child(chat_log)", self.src)
        self.assertIn("chat_area.clip_contents = true", self.src)

    def test_bubble_marks_are_recorded_and_shifted(self):
        self.assertIn("chat_bubble_marks.append(", self.src)
        self.assertIn("func _chat_shift_marks(extra: int)", self.src)
        self.assertIn("_chat_shift_marks(extra)", self.src)
        self.assertIn("func _chat_kind_of(line: String)", self.src)
        # «Ты:» → user, «Кара:» → assistant, остальное — note.
        self.assertIn(']Ты:[/color][/b]', self.src)
        self.assertIn(']Кара:[/color][/b]', self.src)

    def test_user_message_right_aligned(self):
        self.assertIn('[right][b][color=#%s]Ты:[/color][/b]', self.src)
        self.assertIn("+ \"[/right]\", \"user\")", self.src)

    def test_bubble_colors_in_both_themes(self):
        block = self.src[self.src.index("const CHAT_THEMES :="):self.src.index("const CHAT_MAX_FILES")]
        for role in ("bubble_user", "bubble_assistant", "bubble_note"):
            self.assertEqual(block.count('"%s":' % role), 2, "роль %s не в обеих темах" % role)
        self.assertIn('"user": t["bubble_user"]', self.src)
        self.assertIn('"assistant": t["bubble_assistant"]', self.src)

    def test_chat_clear_resets_bubbles(self):
        self.assertIn("func _chat_clear()", self.src)
        self.assertIn("chat_bubble_marks.clear()", self.src)
        self.assertIn("clear_btn.pressed.connect(_chat_clear)", self.src)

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

    def test_accent_send_button(self):
        self.assertIn("func _chat_style_send_button()", self.src)
        self.assertIn("_chat_style_send_button()", self.src)
        self.assertIn('chat_send_btn.add_theme_stylebox_override("normal", sb)', self.src)
        self.assertIn("accent.lightened(0.12)", self.src)


if __name__ == "__main__":
    unittest.main()
