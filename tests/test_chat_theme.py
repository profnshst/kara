"""Контракт темы окна чата (светлая/тёмная) в preview.gd.

Проверяем исходник окна без Godot:
* обе темы в CHAT_THEMES с полным набором ролей;
* старые зашитые цвета исчезли из строк лога — только _chat_hex;
* тема читается из settings.cfg с валидацией ключа и пишется обратно;
* кнопка «Тема» переключает, применяет и сохраняет;
* светлый режим подписывает на окно отдельную Theme (читаемость текста).
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT

PREVIEW = PROJECT_ROOT / "preview" / "preview.gd"

#: Роли палитры: каждая обязана быть в ОБЕИХ темах.
ROLES = (
    "panel_bg", "input_bg", "text", "control",
    "accent", "assistant", "agent", "muted", "title", "stop", "error",
)

#: Хексы, зашитые в строки лога до появления тем: их быть больше не должно.
OLD_HEXES = (
    "#8b93a2", "#ff9ed2", "#ffd350", "#c9a0ff",
    "#ff9e4a", "#ff7a7a", "#7ab0ff",
)


def read_src() -> str:
    return PREVIEW.read_text(encoding="utf-8")


def themes_block(src: str) -> str:
    start = src.index("const CHAT_THEMES :=")
    end = src.index("const CHAT_MAX_FILES", start)
    return src[start:end]


def body_without_block(src: str) -> str:
    block = themes_block(src)
    return src.replace(block, "")


class ThemeContractTests(unittest.TestCase):
    def test_both_palettes_have_every_role(self):
        block = themes_block(read_src())
        for theme in ("dark", "light"):
            self.assertIn('"%s": {' % theme, block, "нет темы %s" % theme)
        for role in ROLES:
            self.assertEqual(
                block.count('"%s":' % role), 2,
                "роль %s должна быть ровно в двух темах" % role,
            )

    def test_no_hardcoded_chat_colors_left(self):
        body = body_without_block(read_src())
        left = [hex_ for hex_ in OLD_HEXES if hex_ in body]
        self.assertEqual(
            left, [], "зашитые цвета вернулись в строки лога: %s" % left,
        )

    def test_colors_routed_through_helper(self):
        body = body_without_block(read_src())
        for role in ("accent", "assistant", "agent", "muted", "title", "stop", "error"):
            self.assertIn(
                '_chat_hex("%s")' % role, body, "роль %s не через _chat_hex" % role,
            )

    def test_settings_roundtrip(self):
        src = read_src()
        self.assertIn('cfg.get_value("view", "chat_theme"', src)
        self.assertIn('cfg.set_value("view", "chat_theme", chat_theme)', src)
        # Читаем только известные ключи: мусор из cfg не ломает окно.
        self.assertRegex(src, r"if CHAT_THEMES\.has\(th\):\n\t\tchat_theme = th")

    def test_toggle_applies_and_saves(self):
        src = read_src()
        match = re.search(
            r"func _chat_theme_toggle\(\) -> void:\n((?:\t[^\n]*\n)+)", src
        )
        self.assertIsNotNone(match, "нет _chat_theme_toggle")
        fn = match.group(1)
        self.assertIn('chat_theme = "light" if chat_theme != "light" else "dark"', fn)
        self.assertIn("_apply_chat_theme()", fn)
        self.assertIn("_save_settings()", fn)

    def test_button_wired_to_toggle(self):
        self.assertIn(
            "chat_theme_btn.pressed.connect(_chat_theme_toggle)", read_src()
        )

    def test_light_mode_attaches_theme_resource(self):
        src = read_src()
        self.assertIn("func _build_light_theme", src)
        self.assertIn("chat_win.theme = chat_light_theme", src)
        self.assertIn("chat_win.theme = null", src)

    def test_theme_button_exists_in_toolbar(self):
        src = read_src()
        self.assertIn('chat_theme_btn.text = "Тема"', src)
        # Кнопка — в одной строке с A−/A+, окно не растёт по высоте.
        minus_pos = src.index("chat_font_minus = Button.new()")
        btn_pos = src.index("chat_theme_btn = Button.new()")
        self.assertLess(btn_pos, minus_pos, "кнопка «Тема» должна стоять до A−")


if __name__ == "__main__":
    unittest.main()
