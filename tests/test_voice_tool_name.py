"""Имя голосового профиля: короткое человеческое, а не путь.

Живая проверка в установленной Каре (06.11.2026) дала профиль с именем
«C:\\Users\\user\\Documents\\Кара\\Проверка-Т»: модель положила в параметр name путь
к файлу, а инструмент просто обрезал его до 40 символов. Владелец увидел бы в
списке голосов обрезанный путь вместо имени — и не понял бы, чей это профиль.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import voice_id as vi  # noqa: E402
from core.tools import voice as vt  # noqa: E402


class ProfileNameTests(unittest.TestCase):
    def test_path_becomes_last_component(self):
        for raw in (
            r"C:\Users\user\Documents\Кара\Проверка-Тест",
            r"C:\Users\user\Documents\Кара\Проверка-Тест.wav",
            "C:/Users/user/Documents/Кара/Проверка-Тест",
        ):
            self.assertEqual(vt._clean_name(raw, vi), "Проверка-Тест", raw)

    def test_plain_name_is_kept(self):
        self.assertEqual(vt._clean_name("Хозяин", vi), "Хозяин")
        self.assertEqual(vt._clean_name("  Влади мир  ", vi), "Влади мир")

    def test_empty_name_falls_back(self):
        self.assertEqual(vt._clean_name("", vi), vt.DEFAULT_NAME)
        self.assertEqual(vt._clean_name(None, vi), vt.DEFAULT_NAME)
        self.assertEqual(vt._clean_name("   ", vi), vt.DEFAULT_NAME)

    def test_quotes_are_stripped(self):
        self.assertEqual(vt._clean_name('"Хозяин"', vi), "Хозяин")

    def test_long_name_is_truncated(self):
        name = vt._clean_name("О" * 200, vi)
        self.assertLessEqual(len(name), 40)
        self.assertTrue(name)

    def test_trailing_slash_does_not_break(self):
        self.assertEqual(vt._clean_name(r"C:\Кара\Хозяин" + "\\", vi), "Хозяин")


if __name__ == "__main__":
    unittest.main()
