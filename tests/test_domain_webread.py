# -*- coding: utf-8 -*-
"""Домен «чтение ссылок и мост» (task-8): core/webread.py + core/bridge.py.

Сеть подменяется фейковым urlopen; мост поднимается на живом сокете
127.0.0.1:0 (это loopback, внешней сети нет). Реальные страницы
(https://example.com, cp1251-сайт, несуществующий домен, медленный адрес)
проверяются отдельным сценарием в отчёте задачи.
"""

import asyncio
import codecs
import json
import logging
import os
import socket
import ssl
import unittest
import urllib.error
from unittest import mock

import websockets
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from core import bridge as bridge_mod
from core import webread

TOKEN = "domain-token-0123456789"
CP1251_TEXT = "Привет, мир! Это страница в cp1251."


class FakeResp:
    def __init__(self, raw, ctype):
        self.raw = raw
        self.headers = {"Content-Type": ctype}
        self.read_sizes = []

    def read(self, n=-1):
        self.read_sizes.append(n)
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def cp1251_html(text=CP1251_TEXT, meta='<meta charset="windows-1251">'):
    return (
        "<html><head>%s</head><body><p>%s</p></body></html>" % (meta, text)
    ).encode("cp1251")


class WebreadFetchTests(KaraTestCase, unittest.TestCase):
    def _fetch(self, raw=b"", ctype="text/html; charset=utf-8", exc=None,
               url="http://example.test/", certifi=None):
        calls = []
        holder = {}

        def fake_urlopen(req, timeout=None, **kw):
            calls.append({"url": req.full_url, "timeout": timeout,
                          "headers": {k.lower(): v for k, v in req.header_items()},
                          "kw": kw})
            if exc is not None:
                raise exc
            holder["resp"] = FakeResp(raw, ctype)
            return holder["resp"]

        with mock.patch.object(webread, "certifi", certifi), \
                mock.patch.object(webread.urllib.request, "urlopen", fake_urlopen):
            out = webread.fetch_text(url)
        return out, calls, holder.get("resp")

    # --- разбор HTML ------------------------------------------------------
    def test_html_is_stripped_to_readable_text(self):
        raw = (
            "<html><body><h1>Заголовок</h1><p>Первый &amp; второй</p>"
            "<script>var secret = 1;</script><style>.a{color:red}</style>"
            "<div>Хвост</div></body></html>"
        ).encode("utf-8")
        out, _, _ = self._fetch(raw)
        self.assertIn("Заголовок", out)
        self.assertIn("Первый & второй", out)
        self.assertIn("Хвост", out)
        self.assertNotIn("var secret", out)
        self.assertNotIn("color:red", out)
        self.assertNotIn("<h1>", out)

    def test_plain_text_is_not_stripped(self):
        out, _, _ = self._fetch(b"a<b>c & d", ctype="text/plain; charset=utf-8")
        self.assertEqual(out, "a<b>c & d")

    def test_max_chars_is_respected(self):
        out, _, _ = self._fetch(b"x" * (webread.MAX_CHARS * 3))
        self.assertEqual(len(out), webread.MAX_CHARS)

    def test_exactly_max_chars_is_not_truncated(self):
        out, _, _ = self._fetch(b"y" * webread.MAX_CHARS)
        self.assertEqual(len(out), webread.MAX_CHARS)

    def test_short_page_is_returned_whole(self):
        out, _, _ = self._fetch("<html><body><p>коротко</p></body></html>".encode("utf-8"))
        self.assertIn("коротко", out)

    def test_read_is_capped(self):
        _, _, resp = self._fetch(b"<html><body>ok</body></html>")
        self.assertEqual(resp.read_sizes, [600_000])

    def test_empty_page_message(self):
        out, _, _ = self._fetch(b"<html><body>   \n  </body></html>")
        self.assertEqual(out, "Страница пустая или не содержит текста.")

    def test_binary_garbage_does_not_crash(self):
        out, _, _ = self._fetch(bytes(range(256)) * 20, ctype="application/octet-stream")
        self.assertIsInstance(out, str)

    # --- кодировки --------------------------------------------------------
    def test_charset_only_in_meta_cp1251_is_readable(self):
        """D-W1: без разбора <meta> страница в cp1251 превращалась в мусор."""
        out, _, _ = self._fetch(cp1251_html(), ctype="text/html")
        self.assertIn(CP1251_TEXT, out)
        self.assertNotIn("\ufffd", out)

    def test_http_equiv_meta_charset_is_readable(self):
        meta = ('<meta http-equiv="Content-Type" '
                'content="text/html; charset=windows-1251">')
        out, _, _ = self._fetch(cp1251_html(meta=meta), ctype="text/html")
        self.assertIn(CP1251_TEXT, out)
        self.assertNotIn("\ufffd", out)

    def test_header_charset_wins_over_meta(self):
        body = "<html><head><meta charset=\"windows-1251\"></head><body>Живой текст</body></html>".encode("utf-8")
        out, _, _ = self._fetch(body, ctype="text/html; charset=utf-8")
        self.assertIn("Живой текст", out)
        self.assertNotIn("\ufffd", out)

    def test_header_charset_cp1251_is_readable(self):
        out, _, _ = self._fetch(cp1251_html(meta=""), ctype="text/html; charset=windows-1251")
        self.assertIn(CP1251_TEXT, out)

    def test_utf8_bom_is_stripped(self):
        raw = codecs.BOM_UTF8 + "<html><body>Текст</body></html>".encode("utf-8")
        out, _, _ = self._fetch(raw, ctype="text/html")
        self.assertNotIn("\ufeff", out)
        self.assertIn("Текст", out)

    def test_unknown_charset_does_not_raise(self):
        out, _, _ = self._fetch(b"<html><body>ok</body></html>",
                                ctype="text/html; charset=x-нет-такого")
        self.assertIn("ok", out)

    def test_quoted_charset_in_header(self):
        out, _, _ = self._fetch(cp1251_html(meta=""), ctype='text/html; charset="windows-1251"')
        self.assertIn(CP1251_TEXT, out)

    # --- ошибки -----------------------------------------------------------
    def test_dns_error_is_returned_not_raised(self):
        err = urllib.error.URLError(socket.gaierror(11001, "нет такого хоста"))
        out, _, _ = self._fetch(exc=err)
        self.assertTrue(out.startswith("Не удалось открыть страницу: URLError"))
        self.assertIn("URLError", out)

    def test_timeout_is_returned_not_raised(self):
        out, _, _ = self._fetch(exc=TimeoutError("timed out"))
        self.assertEqual(out, "Не удалось открыть страницу: TimeoutError.")

    def test_http_error_is_returned_not_raised(self):
        err = urllib.error.HTTPError("http://example.test/", 404, "Not Found", {}, None)
        out, _, _ = self._fetch(exc=err)
        self.assertTrue(out.startswith("Не удалось открыть страницу: HTTPError"))

    def test_ssl_error_is_returned_not_raised(self):
        out, _, _ = self._fetch(exc=ssl.SSLError("bad cert"))
        self.assertIn("SSLError", out)

    # --- запрос -----------------------------------------------------------
    def test_timeout_is_twelve_seconds(self):
        _, calls, _ = self._fetch(b"<html><body>ok</body></html>")
        self.assertEqual(calls[0]["timeout"], 12)

    def test_user_agent_is_kara(self):
        _, calls, _ = self._fetch(b"<html><body>ok</body></html>")
        self.assertIn("Kara", calls[0]["headers"]["user-agent"])

    def test_certifi_context_is_passed_when_available(self):
        fake = mock.Mock()
        fake.where.return_value = "cafile.pem"
        with mock.patch.object(webread.ssl, "create_default_context") as ctx:
            _, calls, _ = self._fetch(b"<html><body>ok</body></html>", certifi=fake)
        ctx.assert_called_once_with(cafile="cafile.pem")
        self.assertIn("context", calls[0]["kw"])

    def test_context_is_absent_without_certifi(self):
        _, calls, _ = self._fetch(b"<html><body>ok</body></html>", certifi=None)
        self.assertNotIn("context", calls[0]["kw"])

    # --- кириллица в URL --------------------------------------------------
    def test_cyrillic_url_is_percent_encoded_before_request(self):
        """D-W3: urllib падал в UnicodeEncodeError и страница не открывалась."""
        out, calls, _ = self._fetch(
            "<html><body>Википедия</body></html>".encode("utf-8"),
            url="https://ru.wikipedia.org/wiki/Привет",
        )
        self.assertIn("Википедия", out)
        self.assertNotIn("UnicodeEncodeError", out)
        requested = calls[0]["url"]
        requested.encode("ascii")  # не должно бросить
        self.assertIn("/wiki/%D0%9F%D1%80%D0%B8%D0%B2%D0%B5%D1%82", requested)

    def test_cyrillic_query_is_encoded(self):
        _, calls, _ = self._fetch(b"<html><body>ok</body></html>",
                                  url="https://example.com/поиск?q=привет&page=1")
        self.assertEqual(calls[0]["url"],
                         "https://example.com/%D0%BF%D0%BE%D0%B8%D1%81%D0%BA"
                         "?q=%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82&page=1")

    def test_ascii_url_is_not_touched(self):
        _, calls, _ = self._fetch(b"<html><body>ok</body></html>",
                                  url="https://example.com/a%20b?q=1#f")
        self.assertEqual(calls[0]["url"], "https://example.com/a%20b?q=1#f")


class AsciiUrlTests(KaraTestCase, unittest.TestCase):
    def test_ascii_url_unchanged(self):
        for url in ("https://example.com/", "http://a.io:8080/x?y=1#z",
                    "https://example.com/%D0%9F"):
            self.assertEqual(webread._ascii_url(url), url)

    def test_cyrillic_path_is_encoded(self):
        encoded = webread._ascii_url("https://ru.wikipedia.org/wiki/Привет")
        self.assertEqual(encoded, "https://ru.wikipedia.org/wiki/%D0%9F%D1%80%D0%B8%D0%B2%D0%B5%D1%82")

    def test_cyrillic_host_becomes_idna(self):
        self.assertEqual(webread._ascii_url("https://пример.рф/путь"),
                         "https://xn--e1afmkfd.xn--p1ai/%D0%BF%D1%83%D1%82%D1%8C")

    def test_host_with_port_and_userinfo(self):
        encoded = webread._ascii_url("https://user:pass@пример.рф:8443/п")
        self.assertTrue(encoded.startswith("https://user:pass@xn--e1afmkfd.xn--p1ai:8443/"))
        encoded.encode("ascii")

    def test_spaces_are_encoded(self):
        self.assertEqual(webread._ascii_url("https://example.com/a b"),
                         "https://example.com/a%20b")

    def test_fragment_is_encoded(self):
        self.assertEqual(webread._ascii_url("https://example.com/x#якорь"),
                         "https://example.com/x#%D1%8F%D0%BA%D0%BE%D1%80%D1%8C")

    def test_result_is_always_ascii(self):
        for url in ("https://ru.wikipedia.org/wiki/Привет",
                    "https://example.com/поиск?q=привет&x=1#я",
                    "https://пример.рф/",
                    "https://example.com/plain"):
            with self.subTest(url=url):
                webread._ascii_url(url).encode("ascii")


class DecodePageTests(KaraTestCase, unittest.TestCase):
    def test_meta_only_cp1251(self):
        text = webread.decode_page(cp1251_html(), "")
        self.assertIn(CP1251_TEXT, text)

    def test_meta_without_quotes(self):
        raw = "<meta charset=windows-1251>Привет".encode("cp1251")
        text = webread.decode_page(raw, "")
        self.assertIn("Привет", text)
        self.assertNotIn("\ufffd", text)

    def test_meta_case_insensitive(self):
        raw = '<META CHARSET="Windows-1251">Привет'.encode("cp1251")
        text = webread.decode_page(raw, "")
        self.assertIn("Привет", text)
        self.assertNotIn("\ufffd", text)

    def test_meta_beyond_sniff_window_is_ignored(self):
        raw = b"<html><body>" + b"x" * webread.SNIFF_BYTES + b'<meta charset="windows-1251">'
        self.assertNotIn("\ufffd", webread.decode_page(raw, "utf-8"))

    def test_bom_beats_meta(self):
        raw = codecs.BOM_UTF16_LE + "Текст".encode("utf-16-le")
        self.assertEqual(webread.decode_page(raw, ""), "Текст")

    def test_declared_wins_over_bom(self):
        raw = codecs.BOM_UTF8 + "Привет".encode("cp1251")
        self.assertIn("Привет", webread.decode_page(raw, "cp1251"))

    def test_empty_body(self):
        self.assertEqual(webread.decode_page(b"", ""), "")

    def test_default_is_utf8(self):
        self.assertEqual(webread.decode_page("Привет".encode("utf-8"), ""), "Привет")

    def test_unknown_declared_falls_back_to_utf8(self):
        self.assertEqual(webread.decode_page("Привет".encode("utf-8"), "не-кодировка"), "Привет")

    def test_invalid_bytes_are_replaced_not_raised(self):
        self.assertIn("\ufffd", webread.decode_page(b"\xff\xfe\xfa", "utf-8"))

    def test_charset_aliases(self):
        self.assertEqual(webread._known_charset("UTF8"), "utf-8")
        self.assertEqual(webread._known_charset(" windows-1251 "), "cp1251")
        self.assertEqual(webread._known_charset("koi8-r"), "koi8-r")
        self.assertEqual(webread._known_charset("нет"), "")
        self.assertEqual(webread._known_charset(None), "")


class FindUrlsTests(KaraTestCase, unittest.TestCase):
    def test_trailing_punctuation_is_stripped(self):
        self.assertEqual(
            webread.find_urls("См. https://example.com/a, потом https://ya.ru/b."),
            ["https://example.com/a", "https://ya.ru/b"],
        )

    def test_parentheses_around_url_are_stripped(self):
        self.assertEqual(webread.find_urls("(https://ya.ru/x)"), ["https://ya.ru/x"])

    def test_balanced_parentheses_inside_url_are_kept(self):
        self.assertEqual(
            webread.find_urls("https://en.wikipedia.org/wiki/Foo_(bar)"),
            ["https://en.wikipedia.org/wiki/Foo_(bar)"],
        )

    def test_unbalanced_closing_parenthesis_is_stripped(self):
        self.assertEqual(webread.find_urls("https://example.com/x)"),
                         ["https://example.com/x"])

    def test_quotes_and_brackets_are_not_part_of_url(self):
        self.assertEqual(
            webread.find_urls('"https://a.io/x" [https://a.io/y]'),
            ["https://a.io/x", "https://a.io/y"],
        )

    def test_guillemet_and_ellipsis_are_stripped(self):
        self.assertEqual(webread.find_urls("https://a.io/x» https://a.io/y…"),
                         ["https://a.io/x", "https://a.io/y"])

    def test_duplicates_are_removed_in_order(self):
        self.assertEqual(
            webread.find_urls("https://a.io/x https://b.io/y https://a.io/x"),
            ["https://a.io/x", "https://b.io/y"],
        )

    def test_duplicates_after_punctuation_cleanup_collapse(self):
        self.assertEqual(webread.find_urls("https://a.io/x, https://a.io/x."),
                         ["https://a.io/x"])

    def test_no_urls(self):
        self.assertEqual(webread.find_urls("просто текст без ссылок"), [])
        self.assertEqual(webread.find_urls(""), [])
        self.assertEqual(webread.find_urls(None), [])

    def test_ftp_and_bare_hosts_are_not_urls(self):
        self.assertEqual(webread.find_urls("ftp://a.io/x и example.com"), [])

    def test_multiple_urls_in_html_attributes(self):
        text = '<a href="https://a.io/x">раз</a> и <a href="https://b.io/y">два</a>'
        self.assertEqual(webread.find_urls(text), ["https://a.io/x", "https://b.io/y"])

    def test_url_with_port_and_query_kept(self):
        self.assertEqual(
            webread.find_urls("https://a.io:8443/x?y=1&z=2#frag"),
            ["https://a.io:8443/x?y=1&z=2#frag"],
        )


class BridgeBehaviorTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._env = mock.patch.dict(os.environ, {bridge_mod.TOKEN_ENV: TOKEN})
        self._env.start()
        self.b = bridge_mod.Bridge("127.0.0.1", 0)
        self.server = await websockets.serve(self.b._handler, "127.0.0.1", 0)
        self.uri = "ws://127.0.0.1:%d" % self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        self._env.stop()

    def _connect(self):
        return connect(self.uri, open_timeout=5,
                       additional_headers={bridge_mod.TOKEN_HEADER: TOKEN})

    async def _wait_until(self, cond, timeout=5.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if cond():
                return True
            await asyncio.sleep(0.02)
        return cond()

    # --- reply() при одновременных клиентах ------------------------------
    async def test_reply_reaches_its_own_sender_under_concurrency(self):
        """D-B1: общий _current уводил ответ одного окна другому (или терял)."""
        seen = {}

        async def on_message(payload):
            who = payload["who"]
            if who == "A":
                await asyncio.sleep(0.3)  # B успевает начать обработку
            seen[who] = self.b._current
            await self.b.reply({"echo": who})

        self.b.on_message = on_message
        async with self._connect() as a, self._connect() as other:
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 2))
            await a.send(json.dumps({"who": "A"}))
            await asyncio.sleep(0.1)
            await other.send(json.dumps({"who": "B"}))
            got_a = json.loads(await asyncio.wait_for(a.recv(), 3))
            got_b = json.loads(await asyncio.wait_for(other.recv(), 3))
        self.assertEqual(got_a["echo"], "A", "ответ ушёл не инициатору")
        self.assertEqual(got_b["echo"], "B")
        self.assertIsNot(seen["A"], seen["B"], "клиент текущего сообщения общий")

    async def test_reply_after_other_client_left_still_reaches_its_sender(self):
        order = []

        async def on_message(payload):
            order.append(payload["who"])
            if payload["who"] == "A":
                await asyncio.sleep(0.2)
            await self.b.reply({"echo": payload["who"]})

        self.b.on_message = on_message
        async with self._connect() as a:
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 1))
            await a.send(json.dumps({"who": "A"}))
            async with self._connect() as b:
                self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 2))
                await b.send(json.dumps({"who": "B"}))
                got_b = json.loads(await asyncio.wait_for(b.recv(), 3))
            got_a = json.loads(await asyncio.wait_for(a.recv(), 3))
        self.assertEqual(got_b["echo"], "B")
        self.assertEqual(got_a["echo"], "A")

    async def test_current_is_none_outside_the_handler(self):
        self.assertIsNone(self.b._current)
        async with self._connect():
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 1))
            self.assertIsNone(self.b._current)

    async def test_two_clients_do_not_see_each_others_current(self):
        seen = []

        async def on_message(payload):
            seen.append((payload["who"], self.b._current))
            await asyncio.sleep(0.1)
            seen.append((payload["who"], self.b._current))

        self.b.on_message = on_message
        async with self._connect() as a, self._connect() as b:
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 2))
            await asyncio.gather(a.send(json.dumps({"who": "A"})),
                                 b.send(json.dumps({"who": "B"})))
            self.assertTrue(await self._wait_until(lambda: len(seen) == 4))
        for who, client in seen:
            self.assertIsNotNone(client)
        pairs = {}
        for who, client in seen:
            pairs.setdefault(who, []).append(client)
        self.assertIs(pairs["A"][0], pairs["A"][1])
        self.assertIs(pairs["B"][0], pairs["B"][1])
        self.assertIsNot(pairs["A"][0], pairs["B"][0])

    # --- сообщения без обработчика ---------------------------------------
    async def test_message_without_handler_is_not_lost_with_error(self):
        self.assertIsNone(self.b.on_message)
        delivered = []

        async def on_message(payload):
            delivered.append(payload)

        async with self._connect() as ws:
            await ws.send(json.dumps({"type": "chat_user", "text": "пока нет обработчика"}))
            await asyncio.sleep(0.3)
            self.assertIsNone(ws.close_code, "соединение закрылось из-за пропуска")
            self.assertTrue(self.b._clients)
            self.b.on_message = on_message
            await ws.send(json.dumps({"type": "chat_user", "text": "теперь есть"}))
            self.assertTrue(await self._wait_until(lambda: len(delivered) == 1))
        self.assertEqual(delivered[0]["text"], "теперь есть")

    # --- битый JSON -------------------------------------------------------
    async def test_non_object_json_is_ignored_and_connection_survives(self):
        delivered = []

        async def on_message(payload):
            delivered.append(payload)

        self.b.on_message = on_message
        async with self._connect() as ws:
            for raw in ("не json", "[1,2,3]", "42", '"строка"', "null", "true", ""):
                await ws.send(raw)
            await ws.send(json.dumps({"type": "chat_user", "text": "после мусора"}))
            self.assertTrue(await self._wait_until(lambda: len(delivered) == 1))
            self.assertIsNone(ws.close_code)
        self.assertEqual(delivered[0]["text"], "после мусора")

    # --- обрыв клиента ----------------------------------------------------
    async def test_abrupt_disconnect_leaves_no_traceback(self):
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record)
        logger = logging.getLogger("kara.bridge")
        old_level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        try:
            ws = await self._connect()
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 1))
            ws.transport.abort()
            self.assertTrue(await self._wait_until(lambda: not self.b._clients))
            await asyncio.sleep(0.1)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
        text = "\n".join(
            "%s %s" % (r.getMessage(), r.exc_text or "") for r in records
        )
        self.assertNotIn("Traceback", text)
        self.assertNotIn("ConnectionClosed", text)
        self.assertEqual([r for r in records if r.levelno >= logging.ERROR], [])
        self.assertIsNone(self.b._current)

    async def test_normal_close_is_not_an_error(self):
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record)
        logger = logging.getLogger("kara.bridge")
        old_level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        try:
            async with self._connect():
                self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 1))
            self.assertTrue(await self._wait_until(lambda: not self.b._clients))
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
        self.assertEqual([r for r in records if r.levelno >= logging.ERROR], [])

    # --- доступ -----------------------------------------------------------
    async def test_rejected_client_never_reaches_handler(self):
        calls = []

        async def on_message(payload):
            calls.append(payload)

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN},
                           origin="http://evil.example") as ws:
            with self.assertRaises(ConnectionClosed):
                await asyncio.wait_for(ws.recv(), 5)
        await asyncio.sleep(0.2)
        self.assertEqual(calls, [])
        self.assertEqual(self.b._clients, set())

    async def test_wrong_token_does_not_reach_handler(self):
        calls = []

        async def on_message(payload):
            calls.append(payload)

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: "wrong-token"}) as ws:
            with self.assertRaises(ConnectionClosed):
                await asyncio.wait_for(ws.recv(), 5)
        await asyncio.sleep(0.2)
        self.assertEqual(calls, [])

    # --- wait_client / битые клиенты -------------------------------------
    async def test_wait_client_times_out_without_clients(self):
        self.assertFalse(await self.b.wait_client(0.3))

    async def test_wait_client_returns_true_with_client(self):
        async with self._connect():
            self.assertTrue(await self.b.wait_client(2.0))

    async def test_send_survives_broken_client(self):
        class Broken:
            async def send(self, data):
                raise RuntimeError("канал закрыт")

        self.b._clients.add(Broken())
        await self.b.send({"type": "state"})  # не должно бросить

    async def test_send_to_broken_client_is_silent(self):
        class Broken:
            async def send(self, data):
                raise RuntimeError("канал закрыт")

        await self.b.send_to(Broken(), {"type": "x"})

    async def test_send_to_none_is_noop(self):
        await self.b.send_to(None, {"type": "x"})

    async def test_reply_outside_handler_is_noop(self):
        await self.b.reply({"type": "x"})


if __name__ == "__main__":
    unittest.main()