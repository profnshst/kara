"""Адверсариальные пробы: обход токена/Origin, утечка секретов, Unicode.

Здесь намеренно предпринимаются попытки сломать защиту, а не только
проверить happy path.
"""

import asyncio
import io
import json
import logging
import os
import sys
import unittest
from unittest import mock

import websockets
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from core import bridge as bridge_mod
from core import chatcontent, log

TOKEN = "adv-token-abcdefghijklmnop"
SECRET_VALUE = "sk-ADVERSARIAL-SECRET-VALUE-777"
SENTINEL_KEY = "sk-LEAKCHECK-abcdef1234567890"


class BridgeBypassTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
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

    async def _assert_closed_1008(self, url=None, **kwargs):
        async with connect(url or self.uri, open_timeout=5, **kwargs) as ws:
            with self.assertRaises(ConnectionClosed) as ctx:
                await asyncio.wait_for(ws.recv(), 5)
        self.assertEqual(ctx.exception.rcvd.code, 1008)
        await asyncio.sleep(0.15)
        self.assertEqual(self.b._clients, set(), "отклонённый клиент попал в _clients")

    async def test_bypass_via_subprotocol_rejected(self):
        await self._assert_closed_1008(subprotocols=["kara", TOKEN])

    async def test_bypass_via_query_string_rejected(self):
        await self._assert_closed_1008(url=self.uri + "?token=" + TOKEN)

    async def test_bypass_via_cookie_header_rejected(self):
        await self._assert_closed_1008(additional_headers={"Cookie": "kara_token=" + TOKEN})

    async def test_token_padding_cannot_even_be_sent(self):
        """HTTP срезает пробелы вокруг значения заголовка, поэтому ' token ' == token.

        Это не дыра (сравнение всё равно строгое), но и не способ обойти
        проверку: клиент физически не может передать padding. Строгая
        серверная проверка закрыта юнит-тестом
        test_token_with_whitespace_rejected в test_bridge.
        """
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: " " + TOKEN + " "}) as ws:
            await ws.send(json.dumps({"x": 1}))
            await asyncio.sleep(0.2)
            self.assertEqual(len(self.b._clients), 1)

    async def test_prefix_and_suffix_token_rejected(self):
        for bad in (TOKEN[:-1], TOKEN + "x", TOKEN.upper(), "", " "):
            with self.subTest(bad=bad):
                await self._assert_closed_1008(
                    additional_headers={bridge_mod.TOKEN_HEADER: bad}
                )

    async def test_browser_origin_with_valid_token_rejected(self):
        await self._assert_closed_1008(
            additional_headers={bridge_mod.TOKEN_HEADER: TOKEN},
            origin="http://127.0.0.1:9876",
        )

    async def test_origin_header_variants_rejected(self):
        for origin in ("null", "file://", "https://evil.example", "http://localhost"):
            with self.subTest(origin=origin):
                await self._assert_closed_1008(
                    additional_headers={bridge_mod.TOKEN_HEADER: TOKEN},
                    origin=origin,
                )

    async def test_valid_token_without_origin_is_the_only_way_in(self):
        async with connect(self.uri, open_timeout=5,
                           additional_headers={bridge_mod.TOKEN_HEADER: TOKEN}) as ws:
            await ws.send(json.dumps({"type": "hello"}))
            for _ in range(250):
                if self.b._clients:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(len(self.b._clients), 1)


class SecretScrapingTests(KaraTestCase, unittest.TestCase):
    def test_secret_named_files_never_reach_chat(self):
        attempts = [
            ".env", ".env.local", "prod.env", "id_rsa", "id_rsa.pub",
            "server.pem", "private.key", "cert.pfx", "cert.p12",
            "credentials.json", "bridge.token", "app_secrets.yaml",
        ]
        for name in attempts:
            with self.subTest(name=name):
                path = self.tmp / name
                path.write_text(SECRET_VALUE, encoding="utf-8")
                texts, images, notes = chatcontent.build_attachments([path])
                self.assertEqual(texts, [])
                self.assertEqual(images, [])
                self.assertTrue(notes)
                self.assertNotIn(SECRET_VALUE, " ".join(notes))

    def test_secret_hidden_behind_safe_extension_is_not_read_as_image(self):
        path = self.tmp / "photo.png"
        path.write_text(SECRET_VALUE, encoding="utf-8")
        texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [])
        self.assertEqual(images, [])
        self.assertEqual(len(notes), 1)

    def test_hardlink_to_env_is_caught_by_content_scan(self):
        """D4: denylist по имени обходится жёсткой ссылкой — спасает скан содержимого.

        Жёсткая ссылка notes.txt → .env имела безопасное имя и раньше читалась
        как обычный текст, унося настоящий ключ в чат. Теперь содержимое
        проверяется на sk-… и файл не отправляется.
        """
        env_file = self.tmp / ".env"
        env_file.write_text(SECRET_VALUE, encoding="utf-8")
        link = self.tmp / "notes.txt"
        try:
            os.link(env_file, link)
        except OSError:
            self.skipTest("жёсткие ссылки недоступны")
        texts, images, notes = chatcontent.build_attachments([link])
        self.assertEqual(texts, [], "секрет ушёл в чат")
        self.assertEqual(images, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("ключ API", notes[0])
        self.assertNotIn(SECRET_VALUE, " ".join(notes))

    def test_key_inside_plain_txt_is_not_sent(self):
        """D4: ключ внутри обычной заметки не уходит в чат (content-скан sk-…)."""
        path = self.tmp / "notes.txt"
        path.write_text("мой ключ: " + SECRET_VALUE, encoding="utf-8")
        texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [])
        self.assertEqual(images, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("ключ API", notes[0])
        self.assertNotIn(SECRET_VALUE, " ".join(notes))


class ContentKeyScanTests(KaraTestCase, unittest.TestCase):
    """Пробы на скан содержимого KEY_PATTERN (sk-… внутри текстовых файлов)."""

    def _build(self, content, name="notes.txt"):
        path = self.tmp / name
        path.write_text(content, encoding="utf-8")
        return path, chatcontent.build_attachments([path])

    def test_key_at_minimum_length_is_blocked(self):
        key = "sk-" + "a" * 16
        _, (texts, images, notes) = self._build("ключ=" + key)
        self.assertEqual(texts, [])
        self.assertEqual(images, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("ключ API", notes[0])
        self.assertNotIn(key, notes[0], "ключ попал в заметку")

    def test_realistic_key_in_json_is_blocked(self):
        key = "sk-live-abcdefghijklmnopqrstuvwxyz012345"
        _, (texts, _, notes) = self._build('{"api_key": "%s"}' % key, name="config.json")
        self.assertEqual(texts, [])
        self.assertEqual(len(notes), 1)

    def test_short_fragment_is_not_flagged_limitation(self):
        """ОГРАНИЧЕНИЕ: значение короче 16 символов после 'sk-' не ловится.

        Реальные ключи длиннее, но усечённый/поддельный фрагмент пройдёт.
        """
        _, (texts, _, notes) = self._build("sk-" + "a" * 15)
        self.assertEqual(notes, [])
        self.assertEqual(len(texts), 1)

    def test_uppercase_prefix_is_not_flagged_limitation(self):
        """ОГРАНИЧЕНИЕ: 'SK-' не ловится — шаблон регистрозависимый."""
        _, (texts, _, notes) = self._build("SK-" + "A" * 24)
        self.assertEqual(notes, [])
        self.assertEqual(len(texts), 1)

    def test_key_split_across_lines_is_not_flagged_limitation(self):
        """ОГРАНИЧЕНИЕ: перенос строки внутри ключа обходит шаблон."""
        _, (texts, _, notes) = self._build("sk-abcdefghij\n0123456789abcdef")
        self.assertEqual(notes, [])
        self.assertEqual(len(texts), 1)

    def test_defect_false_positive_sk_inside_ordinary_words(self):
        """ДЕФЕКТ D5 (внесён правкой D4): 'sk-' ищется внутри любого слова.

        'risk-management-frameworks-and-tools' содержит подстроку
        'sk-management-frameworks' (>=16 символов класса), поэтому обычный
        текст/заметка молча НЕ отправляется, хотя ключа в ней нет.
        Ожидается: текст отправляется; ключ ищется на границе слова —
        например re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\\-]{16,}").
        """
        _, (texts, images, notes) = self._build(
            "Наш подход к risk-management-frameworks-and-tools описан ниже."
        )
        self.assertEqual(notes, [], "обычный текст ошибочно заблокирован: %r" % (notes,))
        self.assertEqual(images, [])
        self.assertEqual(len(texts), 1)

    def test_plain_text_without_key_is_sent(self):
        _, (texts, _, notes) = self._build("Обычная заметка про задачи и дедлайны.")
        self.assertEqual(notes, [])
        self.assertEqual(len(texts), 1)


class ExoticOutputTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._root = logging.getLogger()
        self._saved = list(self._root.handlers)
        self._configured = log._CONFIGURED
        self._verbose = log.VERBOSE
        log._CONFIGURED = False
        log.VERBOSE = False
        self.addCleanup(self._restore)

    def _restore(self):
        for handler in list(self._root.handlers):
            if handler not in self._saved:
                self._root.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
        log._CONFIGURED = self._configured
        log.VERBOSE = self._verbose

    def test_cp1251_stream_is_really_sensitive(self):
        # Доказательство, что проба ниже имеет смысл: без фикса будет крах.
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1251", errors="strict")
        with self.assertRaises(UnicodeEncodeError):
            stream.write("×")

    def test_print_of_exotic_answer_does_not_raise(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1251", errors="strict")
        with mock.patch.object(sys, "stdout", stream):
            log.setup(verbose=False)
            print("Ответ: × кириллица — тире…")
            stream.flush()
        self.assertIn("Ответ: × кириллица", raw.getvalue().decode("utf-8"))

    def test_logging_of_exotic_text_does_not_raise(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1251", errors="strict")
        with mock.patch.object(sys, "stdout", stream):
            log.setup(verbose=False)
            log.get("kara.adv").info("× №1 — «ёлка» 😀")
            stream.flush()
        self.assertIn("× №1", raw.getvalue().decode("utf-8"))


class KeyLeakTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._root = logging.getLogger()
        self._saved = list(self._root.handlers)
        self._configured = log._CONFIGURED
        self._verbose = log.VERBOSE
        log._CONFIGURED = False
        log.VERBOSE = False
        self.addCleanup(self._restore)

    def _restore(self):
        for handler in list(self._root.handlers):
            if handler not in self._saved:
                self._root.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
        log._CONFIGURED = self._configured
        log.VERBOSE = self._verbose

    def _flush(self):
        for handler in logging.getLogger().handlers:
            try:
                handler.flush()
            except Exception:
                pass

    def test_key_is_not_revealed_without_verbose(self):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), \
                mock.patch.dict(os.environ, {"ZVENOAI_API_KEY": SENTINEL_KEY}):
            log.setup(verbose=False)
            logger = log.get("kara.adv")
            logger.info("ключ: %s", log.content(os.environ["ZVENOAI_API_KEY"]))
            logger.debug("ключ: %s", log.content(SENTINEL_KEY))
        self._flush()
        self.assertNotIn(SENTINEL_KEY, out.getvalue())
        file_log = (self.logdir / "core.log").read_text(encoding="utf-8")
        self.assertNotIn(SENTINEL_KEY, file_log)
        self.assertNotIn("sk-", file_log)

    def test_default_mode_is_not_verbose(self):
        with mock.patch.object(sys, "stdout", None):
            log.setup()
        self.assertFalse(log.VERBOSE)

    def test_verbose_mode_is_opt_in_only(self):
        log.VERBOSE = False
        hidden = log.content(SENTINEL_KEY)
        self.assertNotIn("sk-", hidden)
        log.VERBOSE = True
        self.assertIn("sk-", log.content(SENTINEL_KEY))

    def test_config_module_does_not_expose_key_on_import(self):
        # Импорт config не должен печатать ключ в stdout/stderr.
        import subprocess
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["KARA_DATA_DIR"] = str(self.data)
        env["ZVENOAI_API_KEY"] = SENTINEL_KEY
        proc = subprocess.run(
            [sys.executable, "-c", "import core.config, core.apikey, core.bridge, core.log"],
            cwd=str(_kara_testbase.PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(SENTINEL_KEY, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
