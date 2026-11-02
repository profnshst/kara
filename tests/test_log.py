"""Тесты core/log.py: setup без stdout, content(), UTF-8 и символ ×."""

import io
import logging
import sys
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from core import log


class _WeirdStream:
    """Поток без reconfigure (как у некоторых обёрток pythonw)."""

    def __init__(self):
        self.written = []

    def write(self, text):
        self.written.append(text)

    def flush(self):
        pass


class LogTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._root = logging.getLogger()
        self._saved_handlers = list(self._root.handlers)
        self._saved_level = self._root.level
        self._saved_configured = log._CONFIGURED
        self._saved_verbose = log.VERBOSE
        log._CONFIGURED = False
        log.VERBOSE = False
        self.addCleanup(self._restore_logging)

    def _restore_logging(self):
        for handler in list(self._root.handlers):
            if handler not in self._saved_handlers:
                self._root.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
        self._root.setLevel(self._saved_level)
        log._CONFIGURED = self._saved_configured
        log.VERBOSE = self._saved_verbose

    # --- setup -----------------------------------------------------------
    def test_setup_survives_missing_stdout_and_stderr(self):
        # Эмуляция pythonw: консоли нет вообще.
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            log.setup(verbose=False)
        logger = log.get("kara.test")
        logger.info("× кириллица: проверка")
        for handler in logging.getLogger().handlers:
            handler.flush()
        content = (self.logdir / "core.log").read_text(encoding="utf-8")
        self.assertIn("× кириллица: проверка", content)

    def test_setup_writes_log_to_kara_log_dir_not_project(self):
        with mock.patch.object(sys, "stdout", None):
            log.setup()
        log.get("kara.test").warning("маркер")
        for handler in logging.getLogger().handlers:
            handler.flush()
        self.assertTrue((self.logdir / "core.log").exists())
        self.assertFalse((self.project / "core.log").exists())

    def test_setup_tolerates_stream_without_reconfigure(self):
        weird = _WeirdStream()
        with mock.patch.object(sys, "stdout", weird):
            log.setup()  # не должно бросить
        log.get("kara.test").info("в странный поток")
        self.assertTrue(any("странный поток" in chunk for chunk in weird.written))

    def test_setup_is_idempotent(self):
        with mock.patch.object(sys, "stdout", None):
            log.setup()
            before = len(logging.getLogger().handlers)
            log.setup()
            after = len(logging.getLogger().handlers)
        self.assertEqual(before, after, "повторный setup добавил хендлеры")

    def test_setup_reconfigures_console_to_utf8(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1251", errors="strict")
        with mock.patch.object(sys, "stdout", stream):
            log.setup()
            logger = log.get("kara.test")
            # Без reconfigure этот info упал бы на 'charmap' (символ ×).
            logger.info("× кириллица")
            stream.flush()
        self.assertEqual(stream.encoding.lower().replace("-", ""), "utf8")
        self.assertEqual(stream.errors, "replace")
        data = raw.getvalue().decode("utf-8")
        self.assertIn("× кириллица", data)

    # --- content() -------------------------------------------------------
    def test_content_hides_text_without_verbose(self):
        secret = "sk-очень-секретный-ключ-12345"
        log.VERBOSE = False
        shown = log.content(secret)
        self.assertEqual(shown, "[%d символов]" % len(secret))
        self.assertNotIn("sk-", shown)
        self.assertNotIn("секрет", shown)

    def test_content_none(self):
        self.assertEqual(log.content(None), "-")

    def test_content_reveals_with_verbose(self):
        log.VERBOSE = True
        self.assertEqual(log.content("привет\n  мир"), "привет мир")

    def test_content_truncates_with_ellipsis_in_verbose(self):
        log.VERBOSE = True
        shown = log.content("а" * 300, limit=200)
        self.assertEqual(len(shown), 201)
        self.assertTrue(shown.endswith("…"))

    def test_content_short_text_no_ellipsis(self):
        log.VERBOSE = True
        self.assertEqual(log.content("коротко", limit=200), "коротко")

    def test_content_verbose_does_not_break_on_exotic_text(self):
        log.VERBOSE = True
        self.assertEqual(log.content("×\u00a0тест"), "× тест")


if __name__ == "__main__":
    unittest.main()
