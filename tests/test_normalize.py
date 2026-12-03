# -*- coding: utf-8 -*-
"""Нормализация текста перед локальным синтезом (компонент voice-local).

Живые жалобы владельца 03.12.2026: «Кара иногда тараторит, когда ответ длинный»
и «липсинк сбивается, на числительных особенно заметно». Причина оказалась
грубой: **любое дробное число** («12,7 %», «325,40 ₽», «+3,5 °C») валило
нормализацию IndexError — у форм дробной части было две формы вместо трёх,
а `plural_form` требует три. Текст уходил в синтез с цифрами, F5 читал их плохо,
и звук не совпадал ни с метками липсинка, ни с ожидаемым темпом.

Здесь же проверяем тысячи: «1 250» — одно число, а не «1» и «250».
"""

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
VOICE = ROOT / "voice-local"
sys.path.insert(0, str(VOICE))

import normalize  # noqa: E402


class NormalizeNumbersTests(unittest.TestCase):
    def norm(self, text: str) -> str:
        return normalize.normalize_text(text)

    def test_decimals_do_not_break_normalization(self):
        """Главное: дробное число больше не роняет нормализацию целиком."""
        for text in (
            "Скидка 12,7 % на всё.",
            "Цена 325,40 ₽ за штуку.",
            "Температура +3,5 °C.",
            "Курс 91,25 доллара.",
            "Доля 0,5 процента.",
            "Число 3.14 в тексте.",
        ):
            with self.subTest(text=text):
                out = self.norm(text)
                self.assertFalse(
                    any(ch.isdigit() for ch in out), "цифры не развёрнуты: %r" % out
                )

    def test_decimals_read_as_words(self):
        self.assertIn("двенадцать целых семь десятых", self.norm("12,7"))
        self.assertIn("ноль целых пять десятых", self.norm("0,5"))
        self.assertIn("одна целая пять десятых", self.norm("1,5"))
        self.assertIn("две целых двадцать пять сотых", self.norm("2,25"))

    def test_thousands_are_one_number(self):
        """«1 250» — это тысяча двести пятьдесят, а не «один» и «двести пятьдесят»."""
        self.assertIn("одна тысяча двести пятьдесят", self.norm("1 250 рублей"))
        self.assertIn("один миллион двести пятьдесят тысяч", self.norm("1 250 000 рублей"))

    def test_units_agree_with_number(self):
        self.assertIn("четыре метра в секунду", self.norm("ветер 4 м/с"))
        self.assertIn("двадцать километров в час", self.norm("скорость 20 км/ч"))
        self.assertIn("пять километров", self.norm("путь 5 км"))
        self.assertNotIn("в час", self.norm("путь 5 км"), "«км» — не «км/ч»")
        self.assertIn("три целых пять десятых градуса", self.norm("+3,5 °C"))
        self.assertIn("двенадцать целых семь десятых процентов", self.norm("12,7 %"))
        self.assertIn("триста двадцать пять целых сорок сотых рублей", self.norm("325,40 ₽"))

    def test_plain_text_is_untouched(self):
        for text in ("Просто текст без чисел.", "Сегодня вторник.", "Я проверила обновления."):
            self.assertEqual(self.norm(text), text)

    def test_broken_input_does_not_raise(self):
        for text in ("", "   ", "%%", "1,", ",5", "..", "1 2 3"):
            with self.subTest(text=text):
                self.norm(text)  # не должно бросать


class PluralFormTests(unittest.TestCase):
    def test_three_forms_required(self):
        """`plural_form` ждёт ТРИ формы — на двух падал IndexError."""
        self.assertEqual(normalize.plural_form(1, ("десятая", "десятых", "десятых")), "десятая")
        self.assertEqual(normalize.plural_form(2, ("десятая", "десятых", "десятых")), "десятых")
        self.assertEqual(normalize.plural_form(5, ("десятая", "десятых", "десятых")), "десятых")
        self.assertEqual(normalize.plural_form(11, ("десятая", "десятых", "десятых")), "десятых")

    def test_two_forms_are_a_mistake(self):
        with self.assertRaises(IndexError):
            normalize.plural_form(5, ("десятая", "десятых"))


if __name__ == "__main__":
    unittest.main()
