# -*- coding: utf-8 -*-
"""Домен «зрение, буфер обмена, вложения» (task-8): core/vision.py + core/chatcontent.py.

Все тесты герметичные: ни экрана, ни буфера, ни сети — Win32 и ImageGrab
подменяются фейками. Реальные снимок/буфер проверяются отдельным сценарием
в отчёте задачи.
"""

import base64
import ctypes
import io
import time
import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from PIL import Image

from core import chatcontent, vision

# --- фейки Win32 ------------------------------------------------------------


class FakeUser32:
    """Мини-User32: только то, что зовёт vision._foreground_box/clipboard_text."""

    def __init__(self, hwnd=4242, title="Блокнот", rect=(100, 120, 900, 720),
                 getrect_ok=True, clipboard_ready=0, has_text=True, handle=5):
        self.hwnd = hwnd
        self.title = title
        self.rect = rect
        self.getrect_ok = getrect_ok
        self.clipboard_ready = clipboard_ready
        self.has_text = has_text
        self.handle = handle
        self.calls = []
        self.opened = 0
        self.closed = 0

    def GetForegroundWindow(self):
        self.calls.append("GetForegroundWindow")
        return self.hwnd

    def GetWindowTextLengthW(self, hwnd):
        return len(self.title)

    def GetWindowTextW(self, hwnd, buf, size):
        buf.value = self.title
        return len(self.title)

    def GetWindowRect(self, hwnd, ref):
        self.calls.append("GetWindowRect")
        if self.getrect_ok:
            rect = ref._obj
            rect.left, rect.top, rect.right, rect.bottom = self.rect
        return bool(self.getrect_ok)

    # --- буфер обмена -----------------------------------------------------
    def OpenClipboard(self, owner):
        self.opened += 1
        return 1 if self.clipboard_ready else 0

    def CloseClipboard(self):
        self.closed += 1
        return 1

    def IsClipboardFormatAvailable(self, fmt):
        return bool(self.has_text)

    def GetClipboardData(self, fmt):
        return self.handle


class FakeDwm:
    def __init__(self, res=0, rect=None):
        self.res = res
        self.rect = rect

    def DwmGetWindowAttribute(self, hwnd, attr, ref, size):
        if self.res == 0 and self.rect is not None:
            rect = ref._obj
            rect.left, rect.top, rect.right, rect.bottom = self.rect
        return self.res


def noise_image(width, height):
    """Детерминированный «шум»: на нём качество JPEG видно, в отличие от заливки."""
    data = bytes((i * 37 + i // 7) % 256 for i in range(width * height))
    return Image.frombytes("L", (width, height), data).convert("RGB")


def _rect(size, color=(20, 200, 40)):
    return Image.new("RGB", size, color)


def _snapshot_image(snap):
    raw = base64.b64decode(snap.b64)
    return raw, Image.open(io.BytesIO(raw))


# --- _foreground_box --------------------------------------------------------


class ForegroundBoxTests(KaraTestCase, unittest.TestCase):
    def _box(self, user32, dwm):
        with mock.patch.object(vision, "user32", user32), \
                mock.patch.object(vision, "dwmapi", dwm):
            return vision._foreground_box()

    def test_named_window_gives_its_box_and_title(self):
        box, title = self._box(FakeUser32(rect=(10, 20, 810, 620)),
                               FakeDwm(res=0, rect=(10, 20, 810, 620)))
        self.assertEqual(box, (10, 20, 810, 620))
        self.assertEqual(title, "Блокнот")

    def test_kara_window_captures_whole_screen(self):
        """Активно окно Kara — снимаем экран, и заголовок это честно называет."""
        for name in ("kara", "Kara", "KARA", " kara "):
            with self.subTest(name=name):
                box, title = self._box(FakeUser32(title=name), FakeDwm())
                self.assertIsNone(box, "окно Kara не должно сниматься как окно")
                self.assertEqual(title, "экран")

    def test_no_foreground_window_is_screen(self):
        box, title = self._box(FakeUser32(hwnd=0), FakeDwm())
        self.assertIsNone(box)
        self.assertEqual(title, "экран")

    def test_tiny_window_is_discarded(self):
        for rect in ((0, 0, 79, 500), (0, 0, 500, 79), (0, 0, 40, 30)):
            with self.subTest(rect=rect):
                box, title = self._box(FakeUser32(rect=rect),
                                       FakeDwm(res=0, rect=rect))
                self.assertIsNone(box)
                self.assertEqual(title, "экран")

    def test_minimum_viable_window_is_kept(self):
        box, _ = self._box(FakeUser32(rect=(0, 0, 80, 80)), FakeDwm(res=0, rect=(0, 0, 80, 80)))
        self.assertEqual(box, (0, 0, 80, 80))

    def test_dwm_failure_falls_back_to_window_rect(self):
        box, title = self._box(FakeUser32(rect=(5, 5, 405, 305)), FakeDwm(res=1))
        self.assertEqual(box, (5, 5, 405, 305))
        self.assertEqual(title, "Блокнот")

    def test_both_apis_fail_is_screen(self):
        box, title = self._box(FakeUser32(getrect_ok=False), FakeDwm(res=1))
        self.assertIsNone(box)
        self.assertEqual(title, "экран")

    def test_negative_coordinates_of_second_monitor_are_kept(self):
        rect = (-1600, 100, -100, 900)
        box, _ = self._box(FakeUser32(rect=rect), FakeDwm(res=0, rect=rect))
        self.assertEqual(box, rect)


# --- capture ----------------------------------------------------------------


class CaptureTests(KaraTestCase, unittest.TestCase):
    def _capture(self, image, max_width, quality, box=(0, 0, 400, 300), title="Блокнот"):
        grab = mock.Mock(return_value=image)
        with mock.patch.object(vision, "_foreground_box", return_value=(box, title)), \
                mock.patch.object(vision.ImageGrab, "grab", grab):
            snap = vision.capture(max_width, quality)
        return snap, grab

    def test_window_snapshot_uses_bbox_and_all_screens(self):
        snap, grab = self._capture(_rect((400, 300)), 1024, 72)
        grab.assert_called_once_with(bbox=(0, 0, 400, 300), all_screens=True)
        self.assertEqual(snap.title, "Блокнот")
        self.assertEqual((snap.width, snap.height), (400, 300))

    def test_full_screen_snapshot_has_no_bbox(self):
        snap, grab = self._capture(_rect((800, 600)), 1024, 72, box=None, title="экран")
        grab.assert_called_once_with()
        self.assertEqual((snap.width, snap.height), (800, 600))
        self.assertEqual(snap.title, "экран")

    def test_width_is_clamped_and_aspect_kept(self):
        snap, _ = self._capture(_rect((2400, 1200)), 1024, 72)
        self.assertEqual(snap.width, 1024)
        self.assertEqual(snap.height, round(1200 * 1024 / 2400))
        self.assertLessEqual(snap.width, 1024)

    def test_narrow_image_is_not_upscaled(self):
        snap, _ = self._capture(_rect((300, 200)), 1024, 72)
        self.assertEqual((snap.width, snap.height), (300, 200))

    def test_zero_max_width_means_no_limit_instead_of_crash(self):
        snap, _ = self._capture(_rect((500, 250)), 0, 72)
        self.assertEqual((snap.width, snap.height), (500, 250))

    def test_negative_max_width_does_not_crash(self):
        snap, _ = self._capture(_rect((500, 250)), -10, 72)
        self.assertEqual((snap.width, snap.height), (500, 250))

    def test_base64_decodes_to_valid_jpeg(self):
        snap, _ = self._capture(_rect((640, 480)), 1024, 72)
        raw, img = _snapshot_image(snap)
        self.assertTrue(raw.startswith(b"\xff\xd8\xff"), "не JPEG")
        self.assertTrue(raw.endswith(b"\xff\xd9"), "JPEG обрезан")
        self.assertEqual(img.format, "JPEG")
        self.assertEqual(img.size, (snap.width, snap.height))

    def test_size_field_matches_encoded_bytes(self):
        snap, _ = self._capture(noise_image(800, 600), 1024, 80)
        self.assertEqual(snap.size, len(base64.b64decode(snap.b64)))

    def test_created_field_is_filled(self):
        before = time.monotonic()
        snap, _ = self._capture(_rect((320, 240)), 1024, 72)
        after = time.monotonic()
        self.assertIsInstance(snap.created, float)
        self.assertLessEqual(before, snap.created)
        self.assertLessEqual(snap.created, after)

    def test_quality_affects_jpeg_size(self):
        image = noise_image(600, 400)
        low, _ = self._capture(image.copy(), 1024, 10)
        high, _ = self._capture(image.copy(), 1024, 95)
        self.assertLess(low.size, high.size,
                        "качество не доходит до кодировщика: %d vs %d" % (low.size, high.size))

    def test_snapshot_is_not_scaled_twice_for_odd_ratios(self):
        snap, _ = self._capture(_rect((1000, 333)), 300, 72)
        self.assertEqual(snap.width, 300)
        self.assertEqual(snap.height, round(333 * 300 / 1000))


class ImageToB64Tests(KaraTestCase, unittest.TestCase):
    def test_returns_jpeg_base64(self):
        b64 = vision.image_to_b64(_rect((200, 100)), 1024, 72)
        raw = base64.b64decode(b64)
        self.assertTrue(raw.startswith(b"\xff\xd8\xff"))
        with Image.open(io.BytesIO(raw)) as img:
            self.assertEqual(img.size, (200, 100))

    def test_non_positive_max_width_means_no_limit(self):
        b64 = vision.image_to_b64(_rect((4000, 10)), 0, 72)
        with Image.open(io.BytesIO(base64.b64decode(b64))) as img:
            self.assertEqual(img.size, (4000, 10))


# --- буфер обмена -----------------------------------------------------------


class FakeKernel32:
    def __init__(self, buffer=None, lock_ok=True):
        self.buffer = buffer
        self.lock_ok = lock_ok
        self.locked = []
        self.unlocked = []

    def GlobalLock(self, handle):
        self.locked.append(handle)
        if not self.lock_ok:
            return 0
        return ctypes.addressof(self.buffer) if self.buffer is not None else 0

    def GlobalUnlock(self, handle):
        self.unlocked.append(handle)
        return 1


class ClipboardTextTests(KaraTestCase, unittest.TestCase):
    def _read(self, user32, kernel32):
        with mock.patch.object(vision, "user32", user32), \
                mock.patch.object(vision, "kernel32", kernel32):
            return vision.clipboard_text()

    def test_empty_clipboard_is_empty_string(self):
        u = FakeUser32(clipboard_ready=1, has_text=False)
        self.assertEqual(self._read(u, FakeKernel32()), "")
        self.assertEqual(u.closed, 1)

    def test_busy_clipboard_returns_empty_string(self):
        u = FakeUser32(clipboard_ready=0)
        with mock.patch.object(vision.time, "sleep") as sleeper:
            text = self._read(u, FakeKernel32())
        self.assertEqual(text, "")
        self.assertEqual(u.opened, 3, "захват буфера не повторялся")
        self.assertGreaterEqual(sleeper.call_count, 1)
        self.assertEqual(u.closed, 0, "незахваченный буфер закрывать нельзя")

    def test_busy_clipboard_is_retried_then_succeeds(self):
        u = FakeUser32(clipboard_ready=0)
        state = {"n": 0}

        def open_clipboard(owner):
            state["n"] += 1
            return 1 if state["n"] >= 3 else 0

        u.OpenClipboard = open_clipboard
        u.GetClipboardData = lambda fmt: 777
        buf = ctypes.create_unicode_buffer("привет из буфера ×")
        with mock.patch.object(vision.time, "sleep") as sleeper:
            text = self._read(u, FakeKernel32(buffer=buf))
        self.assertEqual(text, "привет из буфера ×")
        self.assertEqual(state["n"], 3)
        self.assertEqual(sleeper.call_count, 2)
        self.assertEqual(u.closed, 1)

    def test_zero_handle_returns_empty(self):
        u = FakeUser32(clipboard_ready=1, handle=0)
        self.assertEqual(self._read(u, FakeKernel32()), "")
        self.assertEqual(u.closed, 1)

    def test_lock_failure_returns_empty_and_does_not_unlock(self):
        u = FakeUser32(clipboard_ready=1)
        k = FakeKernel32(lock_ok=False)
        self.assertEqual(self._read(u, k), "")
        self.assertEqual(k.unlocked, [])
        self.assertEqual(u.closed, 1)

    def test_text_is_read_and_clipboard_closed(self):
        u = FakeUser32(clipboard_ready=1)
        buf = ctypes.create_unicode_buffer("строка")
        k = FakeKernel32(buffer=buf)
        self.assertEqual(self._read(u, k), "строка")
        self.assertEqual(len(k.locked), 1)
        self.assertEqual(len(k.unlocked), 1)
        self.assertEqual(u.closed, 1)


class GrabClipboardTests(KaraTestCase, unittest.TestCase):
    def _grab(self, value):
        with mock.patch.object(vision.ImageGrab, "grabclipboard", return_value=value):
            return vision.grab_clipboard(1024, 72)

    def test_image_from_clipboard(self):
        snap = self._grab(noise_image(2000, 1000))
        self.assertEqual(snap.title, "буфер обмена")
        self.assertEqual(snap.width, 1024)
        raw, img = _snapshot_image(snap)
        self.assertTrue(raw.startswith(b"\xff\xd8\xff"))
        self.assertEqual(img.size, (1024, round(1000 * 1024 / 2000)))

    def test_no_image_returns_none(self):
        self.assertIsNone(self._grab(None))

    def test_text_clipboard_returns_none(self):
        self.assertIsNone(self._grab("просто текст"))

    def test_file_list_with_image(self):
        path = self.tmp / "pic.jpg"
        Image.new("RGB", (300, 150), (1, 2, 3)).save(path, "JPEG")
        snap = self._grab([str(self.tmp / "нет.bmp"), str(path)])
        self.assertEqual(snap.title, "картинка из буфера")
        self.assertEqual((snap.width, snap.height), (300, 150))

    def test_file_list_without_images_returns_none(self):
        broken = self.tmp / "broken.png"
        broken.write_bytes("нет".encode("utf-8"))
        self.assertIsNone(self._grab([str(broken)]))

    def test_empty_file_list_returns_none(self):
        self.assertIsNone(self._grab([]))

    def test_broken_clipboard_does_not_raise(self):
        with mock.patch.object(vision.ImageGrab, "grabclipboard",
                               side_effect=OSError("буфер занят")):
            self.assertIsNone(vision.grab_clipboard(1024, 72))


# --- вложения ---------------------------------------------------------------


class AttachmentKeyScanTests(KaraTestCase, unittest.TestCase):
    def test_api_key_inside_text_file_blocks_the_file(self):
        path = self.tmp / "notes.txt"
        key = "sk-" + "A1b2C3d4E5f6G7h8I9j0"
        path.write_text("мои заметки\nключ: %s\n" % key, encoding="utf-8")
        texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [])
        self.assertEqual(images, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("ключ", notes[0])
        self.assertNotIn(key, notes[0])

    def test_key_scan_is_case_sensitive_like_the_pattern(self):
        path = self.tmp / "notes.txt"
        path.write_text("SK-" + "A1b2C3d4E5f6G7h8I9j0", encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path])
        self.assertEqual(len(texts), 1)

    def test_word_with_sk_prefix_is_not_a_key(self):
        """«sk-» внутри слова не должно блокировать обычный текст."""
        path = self.tmp / "risk.md"
        path.write_text("risk-management-frameworks-and-tools", encoding="utf-8")
        texts, _, notes = chatcontent.build_attachments([path])
        self.assertEqual(len(texts), 1)
        self.assertEqual(notes, [])

    def test_short_lookalike_is_not_a_key(self):
        path = self.tmp / "notes.txt"
        path.write_text("sk-короткий", encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path])
        self.assertEqual(len(texts), 1)


class AttachmentReadLimitsTests(KaraTestCase, unittest.TestCase):
    def test_large_file_is_not_read_into_memory_whole(self):
        """D-C1: 32 МиБ лог раньше читался целиком ради 60 КБ среза."""
        path = self.tmp / "big.log"
        path.write_bytes(b"x" * (32 * 1024 * 1024))
        real = Path.read_bytes

        def spy(self):
            if self == path:
                raise AssertionError("файл прочитан целиком: %s" % self)
            return real(self)

        with mock.patch.object(Path, "read_bytes", spy):
            texts, _, notes = chatcontent.build_attachments([path])
        self.assertEqual(notes, [])
        body = texts[0].split("\n", 1)[1]
        self.assertEqual(len(body), chatcontent.MAX_TEXT_BYTES)

    def test_small_file_still_uses_single_read(self):
        path = self.tmp / "small.txt"
        path.write_text("данные", encoding="utf-8")
        real = Path.read_bytes
        seen = []

        def spy(self):
            seen.append(self)
            return real(self)

        with mock.patch.object(Path, "read_bytes", spy):
            chatcontent.build_attachments([path])
        self.assertEqual(seen, [path])

    def test_exactly_max_bytes_file_is_read_without_streaming(self):
        path = self.tmp / "edge.txt"
        path.write_bytes(b"a" * chatcontent.MAX_TEXT_BYTES)
        real = Path.read_bytes
        seen = []

        def spy(self):
            seen.append(self)
            return real(self)

        with mock.patch.object(Path, "read_bytes", spy):
            texts, _, notes = chatcontent.build_attachments([path])
        self.assertEqual(notes, [])
        self.assertEqual(seen, [path])
        self.assertEqual(len(texts[0].split("\n", 1)[1]), chatcontent.MAX_TEXT_BYTES)

    def test_cp1251_big_file_is_still_cp1251_and_bounded(self):
        filler = b"x" * (chatcontent.MAX_TEXT_BYTES - 1000)
        data = b"a" * 1000 + "привет, мир".encode("cp1251") + filler
        path = self.tmp / "big_cp1251.log"
        path.write_bytes(data + b"tail")
        texts, _, notes = chatcontent.build_attachments([path])
        self.assertEqual(notes, [])
        body = texts[0].split("\n", 1)[1]
        self.assertIn("привет, мир", body)
        self.assertNotIn("\ufffd", body)
        # Читается ровно MAX_TEXT_BYTES байт исходника; в UTF-8 кириллица
        # занимает два байта, поэтому длина символов не превышает лимит.
        self.assertLessEqual(len(body), chatcontent.MAX_TEXT_BYTES)

    def test_streamed_utf8_truncation_keeps_text_readable(self):
        path = self.tmp / "big_cyr.txt"
        path.write_text("б" * (chatcontent.MAX_TEXT_BYTES), encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path])
        body = texts[0].split("\n", 1)[1]
        self.assertGreater(body.count("б"), 29000)
        self.assertLessEqual(len(body.encode("utf-8")), chatcontent.MAX_TEXT_BYTES)

    def test_stat_failure_gets_note_not_crash(self):
        path = self.tmp / "no-access.txt"
        path.write_text("x", encoding="utf-8")
        with mock.patch.object(Path, "stat", side_effect=OSError("нет доступа")):
            texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual((texts, images), ([], []))
        self.assertEqual(len(notes), 1)
        self.assertIn("no-access.txt", notes[0])

    def test_read_failure_gets_note_not_crash(self):
        path = self.tmp / "locked.txt"
        path.write_text("x", encoding="utf-8")
        with mock.patch.object(chatcontent, "read_text_head", side_effect=OSError("нет доступа")):
            texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual((texts, images), ([], []))
        self.assertEqual(len(notes), 1)
        self.assertIn("прочитать", notes[0])


class AttachmentMiscTests(KaraTestCase, unittest.TestCase):
    def test_empty_input(self):
        self.assertEqual(chatcontent.build_attachments([]), ([], [], []))

    def test_generator_input_is_accepted(self):
        path = self.tmp / "g.txt"
        path.write_text("данные", encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments(p for p in [path])
        self.assertEqual(len(texts), 1)

    def test_text_payload_has_file_name_prefix(self):
        path = self.tmp / "имя файла.txt"
        path.write_text("тело", encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([path])
        self.assertTrue(texts[0].startswith("Файл имя файла.txt:\n"))

    def test_image_keeps_aspect_ratio_when_shrunk(self):
        path = self.tmp / "wide.png"
        Image.new("RGB", (chatcontent.VISION_MAX_WIDTH * 2, 500), (9, 9, 9)).save(path)
        _, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(notes, [])
        with Image.open(io.BytesIO(base64.b64decode(images[0]))) as img:
            self.assertEqual(img.width, chatcontent.VISION_MAX_WIDTH)
            self.assertEqual(img.height, round(500 * chatcontent.VISION_MAX_WIDTH
                                                / (chatcontent.VISION_MAX_WIDTH * 2)))

    def test_image_smaller_than_limit_is_not_upscaled(self):
        path = self.tmp / "small.png"
        Image.new("RGB", (10, 10), (0, 0, 0)).save(path)
        _, images, _ = chatcontent.build_attachments([path])
        with Image.open(io.BytesIO(base64.b64decode(images[0]))) as img:
            self.assertEqual((img.width, img.height), (10, 10))

    def test_mixed_batch_keeps_secrets_and_missing_out(self):
        good = self.tmp / "ok.txt"
        good.write_text("полезное", encoding="utf-8")
        secret = self.tmp / ".env"
        secret.write_text("SECRET=1", encoding="utf-8")
        texts, images, notes = chatcontent.build_attachments(
            [good, secret, self.tmp / "нет.txt", self.tmp / "data.zzz"]
        )
        self.assertEqual(len(texts), 1)
        self.assertEqual(images, [])
        self.assertEqual(len(notes), 3)
        self.assertNotIn("SECRET=1", " ".join(texts + notes))

    def test_max_files_caps_input_entries_not_attachments(self):
        """MAX_FILES считается по входному списку: хвост списка не читается.

        Это зафиксированное поведение (не дефект): окно передаёт список
        файлов одним drop-ом, и лимит защищает от сотни путей за раз.
        """
        missing = [self.tmp / ("нет%d.txt" % i) for i in range(chatcontent.MAX_FILES)]
        good = self.tmp / "good.txt"
        good.write_text("данные", encoding="utf-8")
        texts, _, notes = chatcontent.build_attachments(missing + [good])
        self.assertEqual(texts, [])
        self.assertEqual(len(notes), chatcontent.MAX_FILES)

    def test_note_about_too_many_images(self):
        paths = [self.tmp / ("p%d.png" % i) for i in range(chatcontent.MAX_IMAGES + 2)]
        for path in paths:
            Image.new("RGB", (5, 5), (1, 1, 1)).save(path)
        _, images, notes = chatcontent.build_attachments(paths)
        self.assertEqual(len(images), chatcontent.MAX_IMAGES)
        self.assertTrue(any("Картинок больше" in n for n in notes))


class SnapshotContractTests(KaraTestCase, unittest.TestCase):
    def test_snapshot_fields(self):
        snap = vision.Snapshot("abc", "окно", 10, 20, 3)
        self.assertEqual((snap.b64, snap.title, snap.width, snap.height, snap.size),
                         ("abc", "окно", 10, 20, 3))
        self.assertIsInstance(snap.created, float)


if __name__ == "__main__":
    unittest.main()