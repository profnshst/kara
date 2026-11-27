# -*- coding: utf-8 -*-
"""Тесты core/webread.py: разбор HTML и честность обрезки.

Герметично: urlopen подменяется фейком, сети нет.

Что проверяем (находки аудита 27.11.2026):
* экранированная разметка в тексте страницы НЕ вырезается (снятие тегов идёт
  до раскрытия сущностей — иначе пример кода «&lt;div&gt;» пропадал);
* обрезка текста всегда помечена словами «текст страницы обрезан», и ответ
  остаётся в пределах MAX_CHARS (пометка входит в лимит);
* страница, у которой сервер объявил Content-Length больше прочитанного,
  помечается как прочитанная частично.
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

# Каталог tests/ в sys.path: тогда модуль работает и через discover, и
# одиночным запуском `python -m unittest tests.test_webread`.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402,F401
from _kara_testbase import KaraTestCase  # noqa: E402

from core import webread  # noqa: E402


class FakeResp:
    """Дак-тип ответа urlopen: тело, Content-Type и (необязательно) Length."""

    def __init__(self, raw, ctype="text/html; charset=utf-8", length=None):
        self.raw = raw
        self.headers = {"Content-Type": ctype}
        if length is not None:
            self.headers["Content-Length"] = str(length)
        self.read_sizes = []

    def read(self, n=-1):
        self.read_sizes.append(n)
        return self.raw[:n] if n and n > 0 else self.raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class WebreadTestCase(KaraTestCase):
    def fetch(self, raw, ctype="text/html; charset=utf-8", length=None, certifi=None):
        holder = {}

        def fake_urlopen(req, timeout=None, **kw):
            holder["resp"] = FakeResp(raw, ctype, length)
            return holder["resp"]

        with mock.patch.object(webread, "certifi", certifi), \
                mock.patch.object(webread.urllib.request, "urlopen", fake_urlopen):
            out = webread.fetch_text("http://example.test/")
        return out, holder.get("resp")


class EscapedMarkupTests(WebreadTestCase, unittest.TestCase):
    def test_escaped_tags_stay_in_text(self):
        """Пример кода со страницы должен дойти целиком, а не потерять теги."""
        raw = (
            '<html><body><p>Пример кода: &lt;div class="x"&gt;важное&lt;/div&gt; конец.</p>'
            "</body></html>"
        ).encode("utf-8")
        out, _ = self.fetch(raw)
        self.assertIn('<div class="x">', out)
        self.assertIn("важное", out)
        self.assertIn("конец.", out)

    def test_real_tags_are_still_stripped(self):
        raw = (
            "<html><body><h1>Заголовок</h1><p>Текст</p>"
            "<script>var secret = 1;</script><style>.a{color:red}</style></body></html>"
        ).encode("utf-8")
        out, _ = self.fetch(raw)
        self.assertIn("Заголовок", out)
        self.assertIn("Текст", out)
        self.assertNotIn("<h1>", out)
        self.assertNotIn("var secret", out)
        self.assertNotIn("color:red", out)

    def test_entities_are_still_decoded(self):
        raw = "<html><body><p>Первый &amp; второй, «кавычки» &quot;тоже&quot;</p></body></html>".encode("utf-8")
        out, _ = self.fetch(raw)
        self.assertIn("Первый & второй", out)
        self.assertIn('"тоже"', out)

    def test_double_escaped_markup_is_not_eaten(self):
        """&amp;lt; — это литерал «&lt;», а не тег: он тоже должен выжить."""
        raw = "<html><body><p>Формула: a &amp;lt; b</p></body></html>".encode("utf-8")
        out, _ = self.fetch(raw)
        self.assertIn("a &lt; b", out)


class TruncationTests(WebreadTestCase, unittest.TestCase):
    def test_long_page_is_marked_and_within_limit(self):
        # 12k+ символов текста — больше лимита
        raw = ("<html><body>" + "".join("<p>строка номер %d</p>" % i for i in range(1200)) + "</body></html>").encode("utf-8")
        self.assertGreater(len(raw), webread.MAX_CHARS)
        out, _ = self.fetch(raw)
        self.assertLessEqual(len(out), webread.MAX_CHARS, "ответ длиннее лимита")
        self.assertIn("текст страницы обрезан", out)

    def test_exact_limit_is_not_marked(self):
        raw = b"y" * webread.MAX_CHARS
        out, _ = self.fetch(raw, ctype="text/plain; charset=utf-8")
        self.assertEqual(len(out), webread.MAX_CHARS)
        self.assertNotIn("обрезан", out)

    def test_short_page_has_no_note(self):
        raw = "<html><body><p>коротко</p></body></html>".encode("utf-8")
        out, _ = self.fetch(raw)
        self.assertIn("коротко", out)
        self.assertNotIn("обрезан", out)

    def test_range_is_still_capped_by_max_bytes(self):
        _, resp = self.fetch(b"<html><body>ok</body></html>")
        self.assertEqual(resp.read_sizes, [webread.MAX_BYTES])

    def test_declared_length_marks_partial_read(self):
        """Сервер сказал Content-Length больше прочитанного — честно помечаем."""
        raw = "<html><body><p>начало страницы</p></body></html>".encode("utf-8")
        out, _ = self.fetch(raw, length=webread.MAX_BYTES * 4)
        self.assertIn("начало страницы", out)
        self.assertIn("текст страницы обрезан", out)
        self.assertIn("КБ", out)

    def test_declared_length_equal_is_not_partial(self):
        raw = "<html><body><p>целиком</p></body></html>".encode("utf-8")
        out, _ = self.fetch(raw, length=len(raw))
        self.assertIn("целиком", out)
        self.assertNotIn("обрезан", out)

    def test_garbage_content_length_does_not_break(self):
        raw = "<html><body><p>текст</p></body></html>".encode("utf-8")
        out, _ = self.fetch(raw, length=None)
        self.assertIn("текст", out)
        self.assertNotIn("обрезан", out)


class HelpersTests(KaraTestCase, unittest.TestCase):
    def test_declared_length_reads_header(self):
        resp = FakeResp(b"x", length="1234")
        self.assertEqual(webread._declared_length(resp), 1234)

    def test_declared_length_missing_and_broken(self):
        self.assertEqual(webread._declared_length(FakeResp(b"x")), 0)
        broken = FakeResp(b"x")
        broken.headers["Content-Length"] = "не число"
        self.assertEqual(webread._declared_length(broken), 0)
        no_headers = type("R", (), {"headers": None})()
        self.assertEqual(webread._declared_length(no_headers), 0)

    def test_cut_text_keeps_total_within_limit(self):
        text = "я" * (webread.MAX_CHARS * 2)
        out = webread._cut_text(text)
        self.assertEqual(len(out), webread.MAX_CHARS)
        self.assertIn("текст страницы обрезан", out)

    def test_cut_text_marks_bytes_only_cut_without_touching_text(self):
        text = "короткий текст"
        out = webread._cut_text(text, bytes_cut=True)
        self.assertTrue(out.startswith(text))
        self.assertIn("текст страницы обрезан", out)
        self.assertLessEqual(len(out), webread.MAX_CHARS)


if __name__ == "__main__":
    unittest.main()
