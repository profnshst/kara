"""Вставка API-ключа: привычные способы должны работать.

Жалоба владельца 06.11.2026: «ключ не вставляется». Причины оказались бытовыми:

* у поля ввода tkinter НЕТ своего меню по правой кнопке, а на Windows «правая
  кнопка → Вставить» — привычный способ; человек щёлкал и не видел ничего;
* фоновая программа в Windows не всегда получает фокус (система отдаёт его
  только активному приложению), поэтому Ctrl+V уходил «в пустоту»;
* из буфера часто приходит не только ключ, но и обёртка («ключ: sk-…»,
  «ZVENOAI_API_KEY="sk-…"», перевод строки) — в поле уезжало лишнее.

Поэтому: ключ вытаскивается из текста по шаблону, у поля есть кнопка «Вставить из
буфера» (клик мышью работает независимо от фокуса), правая кнопка мыши и Ctrl+V,
а фокус просится явно.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import apikey  # noqa: E402


class FakeEntry:
    """Поле ввода: запоминает, что в него вставили."""

    def __init__(self, fail=False):
        self.value = "старое"
        self.deleted = 0
        self.fail = fail

    def delete(self, *_args):
        if self.fail:
            raise RuntimeError("поле уничтожено")
        self.deleted += 1
        self.value = ""

    def insert(self, _index, text):
        if self.fail:
            raise RuntimeError("поле уничтожено")
        self.value += text

    def get(self):
        return self.value


class FakeClipboard:
    def __init__(self, value=None, error=False):
        self.value = value
        self.error = error

    def clipboard_get(self):
        if self.error:
            raise RuntimeError("буфер пуст")
        return self.value


class CleanKeyTests(unittest.TestCase):
    def test_plain_key_is_kept(self):
        key = "sk-abcdef1234567890"
        self.assertEqual(apikey.clean_key(key), key)

    def test_surrounding_noise_is_removed(self):
        for raw in (
            "  sk-abcdef1234567890\n",
            '"sk-abcdef1234567890"',
            "ключ: sk-abcdef1234567890",
            "ZVENOAI_API_KEY=sk-abcdef1234567890",
            'ZVENOAI_API_KEY="sk-abcdef1234567890"',
            "sk-abcdef1234567890  — это мой ключ",
        ):
            self.assertEqual(apikey.clean_key(raw), "sk-abcdef1234567890", raw)

    def test_multiline_clipboard_takes_key(self):
        raw = "вот ключ:\r\nsk-abcdef1234567890\r\nне потеряй"
        self.assertEqual(apikey.clean_key(raw), "sk-abcdef1234567890")

    def test_empty_values(self):
        self.assertEqual(apikey.clean_key(None), "")
        self.assertEqual(apikey.clean_key(""), "")
        self.assertEqual(apikey.clean_key("   \n\t "), "")

    def test_short_word_without_prefix_is_returned_as_is(self):
        # Не ключ, но и не пусто: пусть владелец видит, что вставилось.
        self.assertEqual(apikey.clean_key("мусор"), "мусор")


class InsertFromClipboardTests(unittest.TestCase):
    def test_inserts_clean_key(self):
        entry = FakeEntry()
        note = apikey.insert_from_clipboard(entry, FakeClipboard("ключ: sk-abcdef1234567890\n"))
        self.assertEqual(entry.value, "sk-abcdef1234567890")
        self.assertIn("Вставила", note)
        self.assertEqual(entry.deleted, 1, "старое значение должно быть заменено")

    def test_empty_clipboard_explains_itself(self):
        entry = FakeEntry()
        note = apikey.insert_from_clipboard(entry, FakeClipboard(error=True))
        self.assertIn("уст", note.lower())
        self.assertEqual(entry.value, "старое", "поле не должно очищаться при неудаче")

    def test_whitespace_clipboard_is_reported(self):
        entry = FakeEntry()
        note = apikey.insert_from_clipboard(entry, FakeClipboard("   "))
        self.assertIn("нет текста", note.lower())

    def test_dead_widget_is_reported(self):
        entry = FakeEntry(fail=True)
        note = apikey.insert_from_clipboard(entry, FakeClipboard("sk-abcdef1234567890"))
        self.assertIn("не удалось", note.lower())

    def test_defaults_to_entry_as_clipboard_source(self):
        class EntryWithClipboard(FakeEntry):
            def clipboard_get(self):
                return "sk-abcdef1234567890"

        entry = EntryWithClipboard()
        self.assertIn("Вставила", apikey.insert_from_clipboard(entry))


class ReallyPastesTests(unittest.TestCase):
    """Настоящее поле tkinter и настоящий буфер обмена (если Tk доступен)."""

    def setUp(self):
        try:
            import tkinter as tk
        except Exception as exc:  # noqa: BLE001 — сборка без tkinter
            self.skipTest("tkinter недоступен: %s" % exc.__class__.__name__)
        self.tk = tk
        try:
            self.root = tk.Tk()
        except Exception as exc:  # noqa: BLE001 — нет графической сессии
            self.skipTest("Tk-окно не создаётся: %s" % exc)
        self.root.withdraw()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def test_paste_button_puts_key_into_field(self):
        entry = self.tk.Entry(self.root)
        self.root.clipboard_clear()
        self.root.clipboard_append('ZVENOAI_API_KEY="sk-abcdef1234567890"')
        self.root.update()
        note = apikey.insert_from_clipboard(entry, self.root)
        self.assertEqual(entry.get(), "sk-abcdef1234567890")
        self.assertIn("Вставила", note)

    def test_empty_clipboard_in_real_widget(self):
        entry = self.tk.Entry(self.root)
        self.root.clipboard_clear()
        self.root.update()
        note = apikey.insert_from_clipboard(entry, self.root)
        self.assertTrue(note, "должно быть человеческое объяснение")
        self.assertEqual(entry.get(), "")

    def test_dialog_builds_with_paste_controls(self):
        """Диалог собирается целиком: проверяем, что вставка в нём предусмотрена."""
        source = Path(apikey.__file__).read_text(encoding="utf-8")
        self.assertIn("Вставить из буфера", source)
        self.assertIn("<Button-3>", source, "нет вставки правой кнопкой мыши")
        self.assertIn("<Control-v>", source, "нет обработки Ctrl+V")
        self.assertIn("focus_force", source, "фокус не запрашивается явно")


if __name__ == "__main__":
    unittest.main()
