"""Тесты служебного ping/pong моста (task-6).

Интеграционно: живой Bridge на свободном порту, авторизованный клиент,
ping в простое получает pong от того же сервера, а on_message не вызывается.
Отдельный файл — чтобы не пересекаться по записи с tests/test_bridge.py.
"""

import asyncio
import json
import logging
import os
import unittest
from unittest import mock

import websockets
from websockets.asyncio.client import connect

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from core import bridge as bridge_mod

TOKEN = "ping-token-0123456789"


class PingPongTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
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

    def _connect(self):
        return connect(
            self.uri,
            open_timeout=5,
            additional_headers={bridge_mod.TOKEN_HEADER: TOKEN},
        )

    async def _wait_until(self, cond, timeout=5.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if cond():
                return True
            await asyncio.sleep(0.02)
        return cond()

    async def test_ping_gets_pong(self):
        async with await self._connect() as ws:
            await ws.send(json.dumps({"type": "ping"}))
            payload = json.loads(await asyncio.wait_for(ws.recv(), 5))
        self.assertEqual(payload["type"], "pong")
        self.assertIsInstance(payload.get("ts"), float)

    async def test_ping_does_not_call_on_message(self):
        calls = []

        async def on_message(payload):
            calls.append(payload)

        self.b.on_message = on_message
        async with await self._connect() as ws:
            await ws.send(json.dumps({"type": "ping"}))
            await asyncio.wait_for(ws.recv(), 5)
            await ws.send(json.dumps({"type": "state"}))
            self.assertTrue(await self._wait_until(lambda: calls))
            await asyncio.sleep(0.1)
        self.assertEqual(calls, [{"type": "state"}])

    async def test_ping_works_without_on_message_handler(self):
        self.assertIsNone(self.b.on_message)
        async with await self._connect() as ws:
            await ws.send(json.dumps({"type": "ping"}))
            payload = json.loads(await asyncio.wait_for(ws.recv(), 5))
        self.assertEqual(payload["type"], "pong")

    async def test_pong_goes_only_to_sender(self):
        async with await self._connect() as a, await self._connect() as b:
            self.assertTrue(await self._wait_until(lambda: len(self.b._clients) == 2))
            await a.send(json.dumps({"type": "ping"}))
            got = json.loads(await asyncio.wait_for(a.recv(), 5))
            self.assertEqual(got["type"], "pong")
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(b.recv(), 1)

    async def test_ping_content_is_not_logged(self):
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            async with await self._connect() as ws:
                await ws.send(json.dumps({"type": "ping", "secret": "PING-SECRET-42"}))
                await asyncio.wait_for(ws.recv(), 5)
        finally:
            root.removeHandler(handler)
        self.assertNotIn("PING-SECRET-42", "\n".join(records))

    async def test_repeated_ping_keeps_connection_alive(self):
        async with await self._connect() as ws:
            for _ in range(3):
                await ws.send(json.dumps({"type": "ping"}))
                payload = json.loads(await asyncio.wait_for(ws.recv(), 5))
                self.assertEqual(payload["type"], "pong")
            self.assertIsNone(ws.close_code)


if __name__ == "__main__":
    unittest.main()
