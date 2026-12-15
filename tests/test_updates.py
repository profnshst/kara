# -*- coding: utf-8 -*-
"""Автообновление с GitHub: проверка версии, ассета, SHA256 и помощника.

Владелец 15.12.2026: «важно, чтобы новая версия Кары могла обновляться
самостоятельно с репозитория GitHub при наличии свежей версии».
"""

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import config, updates  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]

RELEASE = {
    "tag_name": "v1.12.116",
    "body": "Что нового.\n\nSHA256: `abc123`",
    "assets": [
        {"name": "notes.txt", "browser_download_url": "https://example.invalid/notes.txt", "size": 10},
        {"name": "KaraSetup-1.12.116.exe", "browser_download_url": "https://example.invalid/setup.exe", "size": 300000000},
    ],
}


class VersionTests(KaraTestCase, unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(updates.parse_version("1.12.115"), (1, 12, 115))
        self.assertEqual(updates.parse_version("v1.12.116"), (1, 12, 116))
        self.assertEqual(updates.parse_version("1.12"), (1, 12))
        self.assertEqual(updates.parse_version(""), ())

    def test_newer_only(self):
        self.assertTrue(updates.is_newer("v1.12.116", "1.12.115"))
        self.assertFalse(updates.is_newer("v1.12.115", "1.12.115"))
        self.assertFalse(updates.is_newer("v1.12.114", "1.12.115"))

    def test_extract_sha256(self):
        self.assertEqual(updates.extract_sha256("SHA256: `" + "A" * 64 + "`"), "a" * 64)
        self.assertEqual(updates.extract_sha256("нет"), "")


class ReleaseTests(KaraTestCase, unittest.TestCase):
    def test_release_info(self):
        info = updates.release_info(RELEASE)
        self.assertEqual(info["tag"], "v1.12.116")
        self.assertTrue(info["asset"].endswith(".exe"))
        self.assertEqual(info["url"], "https://example.invalid/setup.exe")

    def test_available_only_when_newer(self):
        self.assertEqual(updates.available("1.12.115", RELEASE)["tag"], "v1.12.116")
        self.assertEqual(updates.available("1.12.116", RELEASE), {})
        self.assertEqual(updates.available("1.12.117", RELEASE), {})

    def test_release_without_installer_is_not_an_update(self):
        empty = {"tag_name": "v1.12.116", "body": "", "assets": []}
        self.assertEqual(updates.release_info(empty), {})
        self.assertEqual(updates.available("1.12.115", empty), {})


class UpdateSettingsTests(KaraTestCase, unittest.TestCase):
    def test_auto_update_is_on_by_default(self):
        self.assertTrue(config.DEFAULTS.get("auto_update"), "обновления должны быть включены")

    def test_auto_update_can_be_switched_off(self):
        merged, errors = config.apply_settings({"auto_update": False}, {})
        self.assertEqual(errors, {})
        self.assertFalse(merged["auto_update"])

    def test_reasoning_effort_setting_is_validated(self):
        merged, errors = config.apply_settings({"reasoning_effort": "high"}, {})
        self.assertEqual(merged["reasoning_effort"], "high")
        merged2, _ = config.apply_settings({"reasoning_effort": "выдумка"}, {})
        self.assertEqual(merged2["reasoning_effort"], "")


class ApplyScriptTests(KaraTestCase, unittest.TestCase):
    def test_helper_script_stops_and_starts_kara(self):
        from core import updates as u

        folder = tempfile.mkdtemp(prefix="kara_upd_")
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        script = u.write_apply_script("C:/x/KaraSetup.exe", "C:/app", folder)
        text = pathlib.Path(script).read_text(encoding="utf-8-sig")
        self.assertIn("stop_kara.ps1", text, "помощник не гасит Кару перед установкой")
        self.assertIn("/VERYSILENT", text, "установщик запускается не молча")
        self.assertIn("start_kara.ps1", text, "помощник не поднимает Кару после установки")
        self.assertIn("apply_update.ps1", script)

    def test_download_refuses_without_sha(self):
        with self.assertRaises(updates.UpdateError):
            updates.download({"url": "https://example.invalid/x.exe", "asset": "x.exe", "sha256": ""})

    def test_download_refuses_without_asset(self):
        with self.assertRaises(updates.UpdateError):
            updates.download({})

    def test_helper_script_has_bom_and_crlf(self):
        folder = tempfile.mkdtemp(prefix="kara_upd2_")
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        script = updates.write_apply_script("C:/x/KaraSetup.exe", "C:/app", folder)
        data = pathlib.Path(script).read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"), "PS 5.1 читает кириллицу только с BOM")
        self.assertIn(b"\r\n", data, "переводы строк CRLF")


if __name__ == "__main__":
    unittest.main()
