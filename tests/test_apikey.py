"""Тесты core/apikey.py: приоритет источников ключа, перенос из .env.

.env и key.bin подменяются на временные — реальные файлы пользователя не
затрагиваются.
"""

import os
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from core import apikey, secret

DPAPI_KEY = "sk-from-dpapi-000"
ENV_KEY = "sk-from-env-111"
LEGACY_KEY = "sk-from-dotenv-222"


class ApiKeyTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.env_file = self.tmp / ".env"
        self.env_file.write_text(
            "# комментарий\nZVENOAI_BASE_URL=https://example.invalid/v1\n"
            "ZVENOAI_API_KEY=%s\n" % LEGACY_KEY,
            encoding="utf-8",
        )
        patch = mock.patch.object(apikey, "ENV_PATH", self.env_file)
        patch.start()
        self.addCleanup(patch.stop)
        clean_env = {k: v for k, v in os.environ.items() if k != apikey.KEY_NAME}
        env_patch = mock.patch.dict(os.environ, clean_env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_dpapi_wins_over_all(self):
        secret.store_key(DPAPI_KEY)
        with mock.patch.dict(os.environ, {apikey.KEY_NAME: ENV_KEY}):
            self.assertEqual(apikey.read_key(), DPAPI_KEY)

    def test_env_wins_over_legacy_dotenv(self):
        with mock.patch.dict(os.environ, {apikey.KEY_NAME: ENV_KEY}):
            self.assertEqual(apikey.read_key(), ENV_KEY)

    def test_legacy_dotenv_used_as_last_resort(self):
        self.assertEqual(apikey.read_key(), LEGACY_KEY)

    def test_read_key_empty_when_nothing_present(self):
        self.env_file.write_text("OTHER=1\n", encoding="utf-8")
        self.assertEqual(apikey.read_key(), "")

    def test_legacy_parser_skips_comments_and_strips_plain_value(self):
        self.env_file.write_text(
            '# ZVENOAI_API_KEY=sk-commented\nZVENOAI_API_KEY = "sk-plain"\n',
            encoding="utf-8",
        )
        self.assertEqual(apikey.read_key(), "sk-plain")

    def test_legacy_parser_strips_spaces_inside_quotes(self):
        """D3: legacy-значение в кавычках тоже дочищается.

        `ZVENOAI_API_KEY = "  sk-spaced  "` раньше возвращалось как
        '  sk-spaced  ' — такой ключ уехал бы в DPAPI и был бы отвергнут
        сервером. Теперь _clean_value снимает пробелы и кавычки, как это уже
        делали env-ветка read_key и save_key.
        """
        self.env_file.write_text(
            'ZVENOAI_API_KEY = "  sk-spaced  "\n', encoding="utf-8"
        )
        self.assertEqual(apikey.read_key(), "sk-spaced")

    def test_legacy_parser_handles_single_quotes_bare_and_empty(self):
        for raw, expected in (
            ("ZVENOAI_API_KEY='sk-single'", "sk-single"),
            ("ZVENOAI_API_KEY=sk-bare", "sk-bare"),
            ('ZVENOAI_API_KEY="sk-double"   ', "sk-double"),
            ("ZVENOAI_API_KEY=", ""),
        ):
            with self.subTest(raw=raw):
                self.env_file.write_text(raw + "\n", encoding="utf-8")
                self.assertEqual(apikey.read_key(), expected)

    def test_save_key_uses_dpapi_only(self):
        before = self.env_file.read_text(encoding="utf-8")
        apikey.save_key("  sk-saved-333  ")
        self.assertEqual(secret.load_key(), "sk-saved-333")
        self.assertEqual(self.env_file.read_text(encoding="utf-8"), before,
                         "save_key не должен менять .env")
        self.assertNotIn("sk-saved-333", self.env_file.read_text(encoding="utf-8"))

    def test_migrate_env_key_moves_to_dpapi_and_blanks_env(self):
        self.assertTrue(apikey.migrate_env_key())
        self.assertEqual(secret.load_key(), LEGACY_KEY)
        text = self.env_file.read_text(encoding="utf-8")
        self.assertNotIn(LEGACY_KEY, text)
        self.assertIn("ZVENOAI_API_KEY=", text)
        self.assertIn("DPAPI", text)

    def test_migrate_env_key_is_noop_when_dpapi_filled(self):
        secret.store_key(DPAPI_KEY)
        self.assertFalse(apikey.migrate_env_key())
        self.assertEqual(secret.load_key(), DPAPI_KEY)
        self.assertIn(LEGACY_KEY, self.env_file.read_text(encoding="utf-8"))

    def test_migrate_env_key_noop_without_legacy_key(self):
        self.env_file.write_text("OTHER=1\n", encoding="utf-8")
        self.assertFalse(apikey.migrate_env_key())
        self.assertEqual(secret.load_key(), "")

    def test_migrate_env_key_leaves_no_tmp_file(self):
        apikey.migrate_env_key()
        self.assertFalse((self.tmp / ".env.tmp").exists())


class KeyHintTests(KaraTestCase, unittest.TestCase):
    """Разные сообщения для «ключа нет» и «файл ключа повреждён» (task-131)."""

    def setUp(self):
        super().setUp()
        self.env_file = self.tmp / "no-key.env"
        self.env_file.write_text("# ключа нет\n", encoding="utf-8")
        patch = mock.patch.object(apikey, "ENV_PATH", self.env_file)
        patch.start()
        self.addCleanup(patch.stop)
        clean_env = {k: v for k, v in os.environ.items() if k != apikey.KEY_NAME}
        env_patch = mock.patch.dict(os.environ, clean_env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_missing_key_hint(self):
        self.assertEqual(apikey.read_key(), "")
        self.assertEqual(apikey.key_hint(), apikey.NO_KEY_HINT)
        self.assertEqual(apikey.dialog_prompt(), apikey.PROMPT_MISSING)

    def test_broken_key_hint_differs_from_missing(self):
        secret.key_path().write_bytes(b"not-a-dpapi-blob")
        self.assertEqual(apikey.read_key(), "")
        self.assertEqual(apikey.key_hint(), apikey.BROKEN_KEY_HINT)
        self.assertNotEqual(apikey.key_hint(), apikey.NO_KEY_HINT)
        self.assertEqual(apikey.dialog_prompt(), apikey.PROMPT_BROKEN)

    def test_key_present_means_no_hint(self):
        secret.store_key(DPAPI_KEY)
        self.assertEqual(apikey.read_key(), DPAPI_KEY)
        self.assertEqual(apikey.key_hint(), "")
        self.assertEqual(apikey.dialog_prompt(), apikey.DIALOG_PROMPT)

    def test_cancelled_dialog_warns_about_broken_file(self):
        secret.key_path().write_bytes(b"broken")
        with mock.patch.object(apikey, "_dialog", return_value=""), mock.patch.object(
            apikey, "_alert"
        ) as alert:
            apikey.prompt_and_apply(mock.Mock(), None)
        alert.assert_called_once()
        self.assertIn("повреждён", alert.call_args[0][0])

    def test_cancelled_dialog_is_silent_when_key_was_never_set(self):
        with mock.patch.object(apikey, "_dialog", return_value=""), mock.patch.object(
            apikey, "_alert"
        ) as alert:
            apikey.prompt_and_apply(mock.Mock(), None)
        alert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
