"""Тесты core/secret.py: DPAPI round-trip, шифротекст, атомарность."""

import os
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from core import paths, secret

SENTINEL = "sk-test-НЕ-настоящий-ключ-0123456789"


@unittest.skipUnless(os.name == "nt", "DPAPI только в Windows")
class SecretTests(KaraTestCase, unittest.TestCase):
    def test_store_load_roundtrip(self):
        secret.store_key(SENTINEL)
        self.assertEqual(secret.load_key(), SENTINEL)

    def test_key_file_lives_in_data_dir(self):
        secret.store_key(SENTINEL)
        self.assertEqual(secret.key_path(), self.data / "key.bin")
        self.assertTrue((self.data / "key.bin").exists())
        self.assertFalse((self.project / "key.bin").exists())

    def test_ciphertext_has_no_plaintext(self):
        secret.store_key(SENTINEL)
        raw = (self.data / "key.bin").read_bytes()
        self.assertNotIn(SENTINEL.encode("utf-8"), raw)
        self.assertNotIn(b"sk-test", raw)
        self.assertGreater(len(raw), 16, "похоже, ключ не зашифрован")

    def test_no_tmp_left_after_store(self):
        secret.store_key(SENTINEL)
        leftovers = sorted(p.name for p in self.data.iterdir() if p.name.endswith(".tmp"))
        self.assertEqual(leftovers, [])

    def test_store_overwrites_previous_key(self):
        secret.store_key("sk-first-111")
        secret.store_key("sk-second-222")
        self.assertEqual(secret.load_key(), "sk-second-222")

    def test_load_without_file_is_empty(self):
        self.assertEqual(secret.load_key(), "")

    def test_load_garbage_returns_empty_not_raise(self):
        (self.data / "key.bin").write_bytes(b"not-a-dpapi-blob")
        self.assertEqual(secret.load_key(), "")

    def test_load_empty_file_returns_empty(self):
        (self.data / "key.bin").write_bytes(b"")
        self.assertEqual(secret.load_key(), "")

    def test_clear_key_removes_file(self):
        secret.store_key(SENTINEL)
        secret.clear_key()
        self.assertFalse((self.data / "key.bin").exists())
        self.assertEqual(secret.load_key(), "")

    def test_clear_key_is_idempotent(self):
        secret.clear_key()
        secret.clear_key()  # не должно бросить

    def test_unicode_key_roundtrip(self):
        secret.store_key("ключ-×-№1")
        self.assertEqual(secret.load_key(), "ключ-×-№1")

    def test_key_path_uses_current_data_dir(self):
        self.assertEqual(secret.key_path(), paths.DATA_DIR / "key.bin")


class SecretEntropyTests(KaraTestCase, unittest.TestCase):
    """Энтропия Кары, старый файл владельца, состояния и кэш (task-131)."""

    def test_roundtrip_with_entropy_and_not_without(self):
        secret.store_key(SENTINEL)
        self.assertEqual(secret.load_key(), SENTINEL)
        raw = secret.key_path().read_bytes()
        self.assertEqual(secret._crypt(raw, False, secret.ENTROPY).decode("utf-8"), SENTINEL)
        with self.assertRaises(OSError):
            secret._crypt(raw, False, None)

    def test_old_file_without_entropy_is_read_and_migrated(self):
        # Фикстура: так выглядел key.bin владельца до 1.12.44 (без энтропии).
        legacy = secret._crypt(SENTINEL.encode("utf-8"), True, None)
        secret.key_path().write_bytes(legacy)
        self.assertEqual(secret.load_key(), SENTINEL, "старый ключ обязан читаться")
        migrated = secret.key_path().read_bytes()
        self.assertEqual(
            secret._crypt(migrated, False, secret.ENTROPY).decode("utf-8"), SENTINEL
        )
        with self.assertRaises(OSError):
            secret._crypt(migrated, False, None)  # файл перешифрован с энтропией

    def test_states_missing_broken_and_ok(self):
        self.assertEqual(secret.load_key_info(), ("", secret.STATE_MISSING))
        secret.key_path().write_bytes(b"not-a-dpapi-blob")
        self.assertEqual(secret.load_key_info(), ("", secret.STATE_BROKEN))
        secret.store_key(SENTINEL)
        self.assertEqual(secret.load_key_info(), (SENTINEL, secret.STATE_OK))

    def test_cache_does_not_call_dpapi_twice(self):
        secret.store_key(SENTINEL)
        with mock.patch.object(secret, "_crypt", side_effect=secret._crypt) as spy:
            secret.load_key()
            secret.load_key()
            secret.load_key()
        self.assertEqual(spy.call_count, 0, "кэш не работает: DPAPI вызван %d раз" % spy.call_count)

    def test_cache_is_dropped_after_save_and_external_change(self):
        secret.store_key("sk-first-111")
        self.assertEqual(secret.load_key(), "sk-first-111")
        secret.store_key("sk-second-222")
        self.assertEqual(secret.load_key(), "sk-second-222", "кэш отдал старое значение")
        secret.key_path().write_bytes(b"garbage")  # правка файла мимо API
        self.assertEqual(secret.load_key(), "", "кэш не заметил внешнюю правку")

    def test_clear_key_forgets_cache(self):
        secret.store_key(SENTINEL)
        self.assertEqual(secret.load_key(), SENTINEL)
        secret.clear_key()
        self.assertEqual(secret.load_key(), "")
        secret.store_key("sk-new-333")
        self.assertEqual(secret.load_key(), "sk-new-333")


if __name__ == "__main__":
    unittest.main()
