"""Тесты core/bridge.py: токен, Origin, close 1008, reply/send, файл токена."""

import asyncio
import json
import logging
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import websockets
from websockets.asyncio.client import connect
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from core import bridge as bridge_mod

TOKEN = "test-token-0123456789"


def _headers(pairs):
    return Headers(list(pairs))


class AuthorizedUnitTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        with mock.patch.dict(os.environ, {bridge_mod.TOKEN_ENV: TOKEN}):
            self.b = bridge_mod.Bridge("127.0.0.1", 0)
        self.assertEqual(self.b._token, TOKEN)

    def test_missing_token_rejected(self):
        self.assertFalse(self.b._authorized(_headers([("Host", "127.0.0.1")])))

    def test_none_headers_rejected(self):
        self.assertFalse(self.b._authorized(None))

    def test_wrong_token_rejected(self):
        self.assertFalse(self.b._authorized(_headers([(bridge_mod.TOKEN_HEADER, "nope")])))

    def test_empty_token_rejected(self):
        self.assertFalse(self.b._authorized(_headers([(bridge_mod.TOKEN_HEADER, "")])))

    def test_correct_token_accepted(self):
        self.assertTrue(self.b._authorized(_headers([(bridge_mod.TOKEN_HEADER, TOKEN)])))

    def test_header_name_is_case_insensitive(self):
        self.assertTrue(self.b._authorized(_headers([("x-kara-token", TOKEN)])))
        self.assertTrue(self.b._authorized(_headers([("X-KARA-TOKEN", TOKEN)])))

    def test_origin_rejected_even_with_valid_token(self):
        self.assertFalse(self.b._authorized(
            _headers([(bridge_mod.TOKEN_HEADER, TOKEN), ("Origin", "http://evil.example")])
        ))

    def test_origin_null_rejected(self):
        self.assertFalse(self.b._authorized(
            _headers([(bridge_mod.TOKEN_HEADER, TOKEN), ("Origin", "null")])
        ))

    def test_empty_origin_header_is_not_a_bypass(self):
        # Пустой Origin не считается браузерным, но токен всё равно обязателен.
        self.assertFalse(self.b._authorized(_headers([("Origin", "")])))
        self.assertTrue(self.b._authorized(
            _headers([("Origin", ""), (bridge_mod.TOKEN_HEADER, TOKEN)])
        ))

    def test_token_with_whitespace_rejected(self):
        self.assertFalse(self.b._authorized(
            _headers([(bridge_mod.TOKEN_HEADER, " " + TOKEN + " ")])
        ))

    def test_broken_headers_object_does_not_crash(self):
        class Bad:
            def get(self, name):
                raise RuntimeError("boom")

        self.assertFalse(self.b._authorized(Bad()))

    def test_headers_of_ws_without_request(self):
        self.assertIsNone(bridge_mod.Bridge._headers_of(SimpleNamespace()))

    def test_headers_of_ws_with_request(self):
        headers = _headers([(bridge_mod.TOKEN_HEADER, TOKEN)])
        ws = SimpleNamespace(request=SimpleNamespace(headers=headers))
        self.assertIs(bridge_mod.Bridge._headers_of(ws), headers)


class TokenFileTests(KaraTestCase, unittest.TestCase):
    def test_save_token_writes_without_newline(self):
        with mock.patch.dict(os.environ, {bridge_mod.TOKEN_ENV: TOKEN}):
            b = bridge_mod.Bridge("127.0.0.1", 0)
        target = self.data / bridge_mod.TOKEN_FILE
        self.assertTrue(target.exists())
        raw = target.read_bytes()
        self.assertEqual(raw, TOKEN.encode("utf-8"))
        self.assertNotIn(b"\n", raw)
        self.assertNotIn(b"\r", raw)
        self.assertEqual(b._token, TOKEN)

    def test_no_tmp_left_after_token_write(self):
        bridge_mod.Bridge("127.0.0.1", 0)
        self.assertFalse((self.data / (bridge_mod.TOKEN_FILE + ".tmp")).exists())

    def test_token_generated_when_env_missing(self):
        env = {k: v for k, v in os.environ.items() if k != bridge_mod.TOKEN_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            first = bridge_mod.Bridge("127.0.0.1", 0)
            second = bridge_mod.Bridge("127.0.0.1", 0)
        self.assertTrue(first._token)
        self.assertNotEqual(first._token, second._token)
        self.assertGreaterEqual(len(first._token), 32)

    def test_token_file_not_in_project(self):
        bridge_mod.Bridge("127.0.0.1", 0)
        self.assertFalse((self.project / bridge_mod.TOKEN_FILE).exists())

    def test_token_value_is_not_logged(self):
        stream = logging.StreamHandler()
        records = []
        stream.emit = lambda record: records.append(record.getMessage())
        root = logging.getLogger()
        root.addHandler(stream)
        try:
            with mock.patch.dict(os.environ, {bridge_mod.TOKEN_ENV: TOKEN}):
                bridge_mod.Bridge("127.0.0.1", 0)
        finally:
            root.removeHandler(stream)
        self.assertNotIn(TOKEN, "\n".join(records))

    def test_load_token_prefers_env_and_strips(self):
        with mock.patch.dict(os.environ, {bridge_mod.TOKEN_ENV: "  abc  "}):
            self.assertEqual(bridge_mod.load_token(), "abc")

    def test_save_token_write_failure_is_not_fatal(self):
        # Каталог только для чтения: ядро не должно падать из-за токена.
        with mock.patch("pathlib.Path.write_text", side_effect=OSError("нет места")):
            b = bridge_mod.Bridge("127.0.0.1", 0)
        self.assertTrue(b._token)
        self.assertFalse((self.data / bridge_mod.TOKEN_FILE).exists())


class BridgeServerTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._env = mock.patch.dict(os.environ, {bridge_mod.TOKEN_ENV: TOKEN})
        self._env.start()
        self.b = bridge_mod.Bridge("127.0.0.1", 0)
        self.server = await websockets.serve(self.b._handler, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.uri = "ws://127.0.0.1:%d" % self.port

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        self._env.stop()

    async def _wait_until(self, cond, timeout=5.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if cond():
                return True
            await asyncio.sleep(0.02)
        return cond()

    async def _expect_close_1008(self, **kwargs):
        async with connect(self.uri, open_timeout=5, **kwargs) as ws:
            with self.assertRaises(ConnectionClosed) as ctx:
                await asyncio.wait_for(ws.recv(), 5)
        exc = ctx.exception
        self.assertIsNotNone(exc.rcvd, "сервер не прислал close-фрейм")
        self.assertEqual(exc.rcvd.code, 1008)
        return ws

    async def test_client_without_token_gets_1008(self):
        await self._expect_close_1008()

    async def test_client_with_wrong_token_gets_1008(self):
        await self._expect_close_1008(additional_headers={bridge_mod.TOKEN_HEADER: "wrong"})

    async def test_client_with_origin_gets_1008_even_with_right_token(self):
        await self._expect_close_1008(
            additional_headers={bridge_mod.TOKEN_HEADER: TOKEN},
            origin="http://evil.example",
        )

    async def test_rejected_client_is_not_registered(self):
        await self._expect_close_1008(additional_headers={bridge_mod.TOKEN_HEADER: "wrong"})
        await asyncio.sleep(0.2)
        self.assertEqual(self.b._clients, set())
        self.assertIsNone(self.b._current)

    async def test_token_in_query_is_not_enough(self):
        async with connect(self.uri + "?token=" + TOKEN, open_timeout=5) as ws:
            with self.assertRaises(ConnectionClosed) as ctx:
                await asyncio.wait_for(ws.recv(), 5)
        self.assertEqual(ctx.exception.rcvd.code, 1008)

    async def test_lowercase_header_accepted(self):
        async with connect(self.uri, open_timeout=5,
                           additional_headers={"x-kara-token": TOKEN}) as ws:
            await ws.send(json.dumps({"text": "hi"}))
            await asyncio.sleep(0.2)
            self.assertEqual(len(self.b._clients), 1)

    async def test_authorized_client_registers_and_unregisters(self):
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}):
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 1))
        self.assertTrue(await self._wait_until(lambda: not self.b._clients))
        self.assertIsNone(self.b._current)

    async def test_reply_goes_to_sender(self):
        seen = []

        async def on_message(payload):
            seen.append(payload)
            await self.b.reply({"type": "reply", "echo": payload.get("text")})

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send(json.dumps({"text": "привет ×"}, ensure_ascii=False))
            raw = await asyncio.wait_for(ws.recv(), 5)
        self.assertEqual(json.loads(raw)["echo"], "привет ×")
        self.assertEqual(seen[0]["text"], "привет ×")

    async def test_reply_is_not_broadcast_to_other_client(self):
        async def on_message(payload):
            await self.b.reply({"echo": payload.get("text")})

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as a, \
                connect(self.uri, open_timeout=5,
                        additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as b:
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 2))
            await a.send(json.dumps({"text": "A"}))
            self.assertEqual(json.loads(await asyncio.wait_for(a.recv(), 5))["echo"], "A")
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(b.recv(), 1)

    async def test_send_broadcasts_to_all_authorized_clients(self):
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as a, \
                connect(self.uri, open_timeout=5,
                        additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as b:
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 2))
            await self.b.send({"type": "welcome", "text": "×"})
            first = json.loads(await asyncio.wait_for(a.recv(), 5))
            second = json.loads(await asyncio.wait_for(b.recv(), 5))
        self.assertEqual(first, second)
        self.assertEqual(first["text"], "×")

    async def test_send_without_clients_is_noop(self):
        await self.b.send({"type": "x"})

    async def test_garbage_json_does_not_break_connection(self):
        calls = []

        async def on_message(payload):
            calls.append(payload)

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send("не json")
            await ws.send("[1,2,3]")
            await ws.send(json.dumps({"ok": True}))
            self.assertTrue(await self._wait_until(lambda: len(calls) == 1))
            self.assertEqual(calls[0], {"ok": True})

    async def test_on_message_exception_keeps_connection_alive(self):
        async def on_message(payload):
            raise RuntimeError("сломалось")

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send(json.dumps({"a": 1}))
            await ws.send(json.dumps({"a": 2}))
            await asyncio.sleep(0.3)
            self.assertIsNone(ws.close_code, "соединение закрыто ошибкой обработчика")

    async def test_reply_without_current_client_is_noop(self):
        await self.b.reply({"x": 1})

    # --- heartbeat окна Godot: {"type":"ping"} -> {"type":"pong"} ----------
    async def test_ping_gets_pong_without_handler(self):
        # Окну нужен любой входящий пакет как признак жизни, даже если
        # on_message ещё не назначен (мост отвечает сам, минуя обработчик).
        self.assertIsNone(self.b.on_message)
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send(json.dumps({"type": "ping"}))
            pong = json.loads(await asyncio.wait_for(ws.recv(), 5))
        self.assertEqual(pong["type"], "pong")
        self.assertIn("ts", pong)
        self.assertIsInstance(pong["ts"], (int, float))

    async def test_ping_does_not_reach_on_message(self):
        calls = []

        async def on_message(payload):
            calls.append(payload)

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send(json.dumps({"type": "ping"}))
            pong = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.assertEqual(pong["type"], "pong")
            await ws.send(json.dumps({"type": "chat_user", "text": "привет"}))
            self.assertTrue(await self._wait_until(lambda: len(calls) == 1))
        self.assertEqual(calls[0]["type"], "chat_user")

    async def test_pong_is_not_broadcast(self):
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as a, \
                connect(self.uri, open_timeout=5,
                        additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as b:
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 2))
            await a.send(json.dumps({"type": "ping"}))
            pong = json.loads(await asyncio.wait_for(a.recv(), 5))
            self.assertEqual(pong["type"], "pong")
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(b.recv(), 1)

    async def test_repeated_pings_keep_connection_alive(self):
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            for i in range(3):
                with self.subTest(i=i):
                    await ws.send(json.dumps({"type": "ping"}))
                    pong = json.loads(await asyncio.wait_for(ws.recv(), 5))
                    self.assertEqual(pong["type"], "pong")
            self.assertIsNone(ws.close_code)

    async def test_ping_field_type_extra_data_is_tolerated(self):
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send(json.dumps({"type": "ping", "seq": 7, "extra": {"a": 1}}))
            pong = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.assertEqual(pong["type"], "pong")

    async def test_ping_does_not_replace_current_client(self):
        seen = {}

        async def on_message(payload):
            seen["current"] = self.b._current is not None
            await self.b.reply({"type": "echo"})

        self.b.on_message = on_message
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send(json.dumps({"type": "ping"}))
            await asyncio.wait_for(ws.recv(), 5)
            self.assertIsNone(self.b._current, "ping не должен выставлять _current")
            await ws.send(json.dumps({"type": "chat_user"}))
            await asyncio.wait_for(ws.recv(), 5)
        self.assertTrue(seen.get("current"))


if __name__ == "__main__":
    unittest.main()
