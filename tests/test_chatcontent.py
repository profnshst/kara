"""Тесты core/chatcontent.py: denylist секретов, чтение текста/картинок."""

import base64
import io
import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from PIL import Image

from core import chatcontent

SECRET_VALUE = "TOTALLY-SECRET-VALUE-42"


class SecretDenylistTests(KaraTestCase, unittest.TestCase):
    def test_env_is_not_a_text_extension(self):
        self.assertNotIn(".env", chatcontent.TEXT_EXTS)
        self.assertNotIn(".env.example", chatcontent.TEXT_EXTS)

    def test_every_secret_pattern_is_blocked(self):
        samples = {
            ".env*": [".env", ".env.local", ".env.production", ".env.bak"],
            "*.env": ["prod.env", "secrets.env"],
            "id_rsa*": ["id_rsa", "id_rsa.pub"],
            "id_ed25519*": ["id_ed25519", "id_ed25519.pub"],
            "*.pem": ["server.pem"],
            "*.key": ["private.key"],
            "*.pfx": ["cert.pfx"],
            "*.p12": ["cert.p12"],
            "credentials*": ["credentials", "credentials.json"],
            "*token*": ["bridge.token", "my_token.txt"],
            "*secret*": ["secret_notes.txt", "app.secrets.json"],
        }
        self.assertEqual(set(samples), set(chatcontent.SECRET_PATTERNS),
                         "набор шаблонов изменился — обнови тест")
        folder = self.tmp / "files"
        folder.mkdir()
        for pattern, names in samples.items():
            for name in names:
                with self.subTest(pattern=pattern, name=name):
                    path = folder / name
                    path.write_text(SECRET_VALUE, encoding="utf-8")
                    self.assertTrue(chatcontent.looks_secret(path))
                    texts, images, notes = chatcontent.build_attachments([path])
                    self.assertEqual(texts, [], "секрет ушёл в текст: %s" % name)
                    self.assertEqual(images, [])
                    self.assertEqual(len(notes), 1)
                    self.assertIn("секрет", notes[0])
                    self.assertNotIn(SECRET_VALUE, " ".join(texts + notes))

    def test_secret_file_content_is_never_read(self):
        secret_file = self.tmp / ".env"
        secret_file.write_text(SECRET_VALUE, encoding="utf-8")
        normal = self.tmp / "notes.txt"
        normal.write_text("обычный текст", encoding="utf-8")
        original = Path.read_bytes
        read = []

        def spy(self):
            read.append(str(self))
            return original(self)

        with mock.patch.object(Path, "read_bytes", spy):
            texts, _, notes = chatcontent.build_attachments([secret_file, normal])
        self.assertNotIn(str(secret_file), read, "содержимое секрета всё же прочитано")
        self.assertIn(str(normal), read)
        self.assertIn("обычный текст", " ".join(texts))
        self.assertEqual(len(notes), 1)

    def test_uppercase_and_path_tricks_still_blocked(self):
        folder = self.tmp / "sub"
        folder.mkdir()
        for name in (".ENV", ".Env.Local", "ID_RSA", "My_Secret.TXT", "API_TOKEN.json"):
            with self.subTest(name=name):
                path = folder / name
                path.write_text(SECRET_VALUE, encoding="utf-8")
                self.assertTrue(chatcontent.looks_secret(path), name)
                texts, _, _ = chatcontent.build_attachments([path])
                self.assertEqual(texts, [])

    def test_trailing_space_in_name_still_blocked(self):
        path = self.tmp / ".env "
        try:
            path.write_text(SECRET_VALUE, encoding="utf-8")
        except OSError:
            self.skipTest("Windows не позволяет имя с пробелом на конце")
        self.assertTrue(chatcontent.looks_secret(path))

    def test_normal_files_are_not_treated_as_secret(self):
        for name in ("readme.md", "main.py", "photo.png", "notes.txt"):
            with self.subTest(name=name):
                self.assertFalse(chatcontent.looks_secret(self.tmp / name))


class BuildAttachmentsTests(KaraTestCase, unittest.TestCase):
    def test_text_file_is_read(self):
        path = self.tmp / "заметки.txt"
        path.write_text("привет, Кара ×", encoding="utf-8")
        texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(notes, [])
        self.assertEqual(images, [])
        self.assertEqual(len(texts), 1)
        self.assertIn("привет, Кара ×", texts[0])
        self.assertIn("заметки.txt", texts[0])

    def test_cp1251_text_decoded(self):
        path = self.tmp / "old.txt"
        path.write_bytes("привет".encode("cp1251"))
        texts, _, notes = chatcontent.build_attachments([path])
        self.assertIn("привет", texts[0])

    def test_unknown_extension_gets_note(self):
        path = self.tmp / "data.zzz"
        path.write_bytes(b"\x00\x01")
        texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [])
        self.assertEqual(images, [])
        self.assertIn("формат", notes[0])

    def test_missing_file_gets_note(self):
        texts, images, notes = chatcontent.build_attachments([self.tmp / "нет.txt"])
        self.assertEqual((texts, images), ([], []))
        self.assertIn("не найден", notes[0].lower())

    def test_directory_gets_note_not_crash(self):
        folder = self.tmp / "dir.txt"
        folder.mkdir()
        texts, _, notes = chatcontent.build_attachments([folder])
        self.assertEqual(texts, [])
        self.assertEqual(len(notes), 1)

    def test_duplicates_are_read_once(self):
        path = self.tmp / "a.txt"
        path.write_text("x", encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path, path, str(path).upper()])
        self.assertEqual(len(texts), 1)

    def test_max_files_limit(self):
        paths = []
        for i in range(chatcontent.MAX_FILES + 1):
            p = self.tmp / ("f%d.txt" % i)
            p.write_text("t%d" % i, encoding="utf-8")
            paths.append(p)
        texts, _, _ = chatcontent.build_attachments(paths)
        self.assertEqual(len(texts), chatcontent.MAX_FILES)

    def test_text_truncated_to_max_bytes(self):
        path = self.tmp / "big.txt"
        path.write_text("a" * (chatcontent.MAX_TEXT_BYTES + 5000), encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path])
        body = texts[0].split("\n", 1)[1]
        self.assertEqual(len(body), chatcontent.MAX_TEXT_BYTES)

    def test_utf8_truncation_mid_character_keeps_text_readable(self):
        """D1: срез по байтам не должен превращать весь UTF-8 текст в cp1251-мусор.

        1 ASCII-байт + кириллица: срез ровно по MAX_TEXT_BYTES попадает в
        середину двухбайтового символа. Раньше decode('utf-8') падал, и ВЕСЬ
        текст перекодировался как cp1251 — на выходе мусор вместо русского
        текста. Теперь теряется только обрезанный хвост.
        """
        path = self.tmp / "cyr.txt"
        path.write_text("a" + "б" * (chatcontent.MAX_TEXT_BYTES // 2 + 1), encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path])
        body = texts[0].split("\n", 1)[1]
        readable = body.count("б")
        self.assertGreater(
            readable, 1000,
            "текст превратился в мусор cp1251: читаемых 'б' всего %d" % readable,
        )
        self.assertLessEqual(len(body.encode("utf-8")), chatcontent.MAX_TEXT_BYTES)

    def test_truncation_at_any_character_boundary_offset(self):
        # Префикс 0..3 байт сдвигает точку среза по-разному: 60000 % 2 == 0,
        # поэтому часть вариантов рвёт символ, часть — нет. Все должны читаться.
        for prefix in range(4):
            with self.subTest(prefix=prefix):
                path = self.tmp / ("cyr_%d.txt" % prefix)
                path.write_text(
                    "a" * prefix + "б" * (chatcontent.MAX_TEXT_BYTES // 2 + 2),
                    encoding="utf-8",
                )
                texts, _, notes = chatcontent.build_attachments([path])
                self.assertEqual(notes, [])
                self.assertEqual(len(texts), 1)
                body = texts[0].split("\n", 1)[1]
                self.assertGreater(body.count("б"), 29000)
                self.assertLessEqual(len(body.encode("utf-8")), chatcontent.MAX_TEXT_BYTES)

    def test_large_cp1251_file_is_still_decoded_as_cp1251(self):
        # Настоящая cp1251-кодировка (первый плохой байт в начале файла) не
        # должна приниматься за обрезанный UTF-8-хвост.
        filler = b"x" * (chatcontent.MAX_TEXT_BYTES - 1011)
        data = b"a" * 1000 + "привет, мир".encode("cp1251") + filler
        self.assertEqual(len(data), chatcontent.MAX_TEXT_BYTES)
        path = self.tmp / "big_cp1251.txt"
        path.write_bytes(data)
        texts, _, _ = chatcontent.build_attachments([path])
        self.assertEqual(len(texts), 1)
        self.assertIn("привет, мир", texts[0])

    def test_small_cp1251_file_is_still_decoded_as_cp1251(self):
        path = self.tmp / "small_cp1251.txt"
        path.write_bytes("привет, мир".encode("cp1251"))
        texts, _, _ = chatcontent.build_attachments([path])
        self.assertIn("привет, мир", texts[0])

    def test_cyrillic_text_under_limit_is_fine(self):
        path = self.tmp / "cyr_ok.txt"
        path.write_text("б" * 100, encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path])
        self.assertIn("б" * 100, texts[0])


class ImageTests(KaraTestCase, unittest.TestCase):
    def _png(self, name="pic.png", size=(40, 30), color=(255, 0, 0)):
        path = self.tmp / name
        Image.new("RGB", size, color).save(path)
        return path

    def test_image_is_converted_to_jpeg_base64(self):
        path = self._png()
        texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [])
        self.assertEqual(notes, [])
        self.assertEqual(len(images), 1)
        raw = base64.b64decode(images[0])
        self.assertTrue(raw.startswith(b"\xff\xd8\xff"), "не JPEG")

    def test_image_is_downscaled_to_max_width(self):
        path = self._png("wide.png", size=(chatcontent.VISION_MAX_WIDTH * 2, 40))
        _, images, _ = chatcontent.build_attachments([path])
        with Image.open(io.BytesIO(base64.b64decode(images[0]))) as img:
            self.assertLessEqual(img.width, chatcontent.VISION_MAX_WIDTH)

    def test_broken_image_gets_note(self):
        path = self.tmp / "broken.png"
        path.write_bytes(b"not really a png")
        texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual((texts, images), ([], []))
        self.assertEqual(len(notes), 1)

    def test_max_images_limit(self):
        paths = [self._png("p%d.png" % i) for i in range(chatcontent.MAX_IMAGES + 1)]
        _, images, notes = chatcontent.build_attachments(paths)
        self.assertEqual(len(images), chatcontent.MAX_IMAGES)
        self.assertEqual(len(notes), 1)


if __name__ == "__main__":
    unittest.main()
