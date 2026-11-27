"""Пункт 4: живой смоук ядра `python -m core.main --console`.

Поднимает настоящее ядро (со своим KARA_DATA_DIR, своим свободным портом и
своим токеном), проверяет по WebSocket отказ без токена, получение настроек и
ответ pong на ping, затем штатный выход по пустой строке.

Процесс изолирован: реальные %LOCALAPPDATA%\\Kara и F:\\Кара\\.env не
затрагиваются, ключ API в дочернее окружение не передаётся.
"""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

import _kara_testbase  # noqa: F401

#: Живые прогоны (поднимают настоящее ядро) идут только по флагу:
#: без него набор герметичен и быстрее (проверка 27.11.2026, task-137).
LIVE = bool(os.environ.get("KARA_LIVE"))
from _kara_testbase import PROJECT_ROOT

TOKEN = "live-smoke-token-0123456789abcdef"


def _free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


@unittest.skipUnless(LIVE, "живой прогон: поднимает настоящее ядро — нужен KARA_LIVE=1")
class LiveCoreSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="kara_live_"))
        cls.data = cls.tmp / "data"
        cls.port = _free_port()
        cls.out_path = cls.tmp / "stdout.txt"
        cls.err_path = cls.tmp / "stderr.txt"

        env = dict(os.environ)
        for name in list(env):
            if name.startswith("ZVENOAI_") or name.startswith("OPENAI_"):
                env.pop(name, None)
        env.update(
            KARA_DATA_DIR=str(cls.data),
            KARA_LOG_DIR=str(cls.tmp / "logs"),
            KARA_TEMP_DIR=str(cls.tmp / "temp"),
            KARA_BRIDGE_TOKEN=TOKEN,
            # ДЕФЕКТ D6: ядро читает BRIDGE_HOST/BRIDGE_PORT, окно —
            # KARA_BRIDGE_HOST/KARA_BRIDGE_PORT. Ставим оба имени, чтобы
            # смоук не зависел от этой рассинхронизации.
            KARA_BRIDGE_HOST="127.0.0.1",
            KARA_BRIDGE_PORT=str(cls.port),
            BRIDGE_HOST="127.0.0.1",
            BRIDGE_PORT=str(cls.port),
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONIOENCODING="utf-8",
        )
        cls._out = open(cls.out_path, "w", encoding="utf-8")
        cls._err = open(cls.err_path, "w", encoding="utf-8")
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "core.main", "--console"],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=cls._out,
            stderr=cls._err,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        cls.token_file = cls.data / "bridge.token"
        deadline = time.time() + 60
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                break
            if cls.token_file.exists():
                # Дать ядру завершить serve() до подключений.
                time.sleep(0.5)
                break
            time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        if cls.proc.poll() is None:
            try:
                cls.proc.kill()
            except OSError:
                pass
            cls.proc.wait(timeout=30)
        cls._out.close()
        cls._err.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _output(self) -> str:
        self._out.flush()
        self._err.flush()
        out = self.out_path.read_text(encoding="utf-8", errors="replace")
        err = self.err_path.read_text(encoding="utf-8", errors="replace")
        return out + err

    # --- helpers ----------------------------------------------------------
    async def _recv_type(self, ws, want, timeout=25.0):
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("не дождались сообщения %r" % want)
            payload = json.loads(await asyncio.wait_for(ws.recv(), left))
            if payload.get("type") == want:
                return payload

    async def _protocol(self):
        uri = "ws://127.0.0.1:%d" % self.port

        # 1. Без токена ядро обязано закрыть соединение кодом 1008.
        async with connect(uri, open_timeout=20) as ws:
            with self.assertRaises(ConnectionClosed) as ctx:
                await asyncio.wait_for(ws.recv(), 20)
        self.assertIsNotNone(ctx.exception.rcvd, "сервер не прислал close-код")
        self.assertEqual(ctx.exception.rcvd.code, 1008)

        # 2. С верным токеном: настройки и heartbeat.
        async with connect(
            uri, open_timeout=20,
            additional_headers={"X-Kara-Token": TOKEN},
        ) as ws:
            await ws.send(json.dumps({"type": "get_settings"}))
            settings = await self._recv_type(ws, "settings")
            for field in ("ptt_key", "see_hotkey", "clip_hotkey", "chat_key", "tts_volume"):
                self.assertIn(field, settings["settings"])
            self.assertNotIn(TOKEN, json.dumps(settings, ensure_ascii=False))

            await ws.send(json.dumps({"type": "ping"}))
            pong = await self._recv_type(ws, "pong")
            self.assertIn("ts", pong)
            self.assertIsInstance(pong["ts"], (int, float))

    # --- тест -------------------------------------------------------------
    def test_live_console_smoke_and_protocol(self):
        self.assertIsNone(
            self.proc.poll(),
            "ядро упало на старте:\n%s" % self._output(),
        )
        self.assertTrue(self.token_file.exists(), "bridge.token не создан")
        self.assertEqual(self.token_file.read_text(encoding="utf-8"), TOKEN)

        asyncio.run(self._protocol())

        # Штатный выход по пустой строке.
        self.proc.stdin.write("\n")
        self.proc.stdin.flush()
        try:
            returncode = self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.fail("ядро не завершилось по пустой строке:\n%s" % self._output())

        output = self._output()
        self.assertEqual(returncode, 0, "нештатный код выхода:\n%s" % output)
        self.assertNotIn("Traceback", output)
        self.assertNotIn("Критическая ошибка ядра", output)
        self.assertIn("Кара остановлена", output)
        # Токен, ключ и пользовательские данные не утекают в stdout/stderr.
        self.assertNotIn(TOKEN, output)
        self.assertNotIn("sk-", output)
        self.assertLess(len(output), 20000, "подозрительно большой вывод ядра")

        # Логи: в каталоге данных, без токена и ключа.
        log_file = self.tmp / "logs" / "core.log"
        self.assertTrue(log_file.exists(), "core.log не создан в KARA_LOG_DIR")
        log_text = log_file.read_text(encoding="utf-8", errors="replace")
        self.assertNotIn(TOKEN, log_text)
        self.assertNotIn("sk-", log_text)
        # В проект ничего не писалось.
        self.assertFalse((PROJECT_ROOT / "bridge.token").exists())
        self.assertFalse((PROJECT_ROOT / "core.log.tmp").exists())


if __name__ == "__main__":
    unittest.main()
