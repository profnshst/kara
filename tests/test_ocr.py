"""Локальный OCR (Windows.Media.Ocr): текст со скана вместо картинок.

Просьба владельца 18.11.2026: «добавить локальный Windows.Media.Ocr», при этом
«Кара должна работать из коробки». Поэтому OCR идёт через Windows PowerShell 5.1
(есть в каждой Windows) и не тянет ни одной новой зависимости; результат скрипт
пишет ФАЙЛОМ в UTF-8, чтобы кириллица не зависела от кодовой страницы консоли.

Проверки делятся на две части: логика разбора ответа (на подставном PowerShell) и
живое распознавание — оно выполняется только там, где OCR на машине есть.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import chatcontent, docs, ocr  # noqa: E402


class FakeRun:
    """Подставной subprocess.run: пишет заданный ответ и запоминает вызов."""

    def __init__(self, payload, returncode=0, write=True):
        self.payload = payload
        self.returncode = returncode
        self.write = write
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if self.write:
            # Скрипт получает путь вывода аргументом -Out.
            index = list(args).index("-Out")
            target = Path(args[index + 1])
            if self.payload is not None:
                target.write_text(self.payload, encoding="utf-8")
        return subprocess.CompletedProcess(args, self.returncode, b"", b"")


class ScriptTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_script_is_pure_ascii(self):
        """Кириллица внутри .ps1 ломается на cp1251 — её там быть не должно."""
        self.assertTrue(ocr.OCR_SCRIPT.isascii(),
                        "в OCR-скрипте появилась не-ASCII кириллица")
        ocr.OCR_SCRIPT.encode("ascii")  # и кодируется без исключения

    def test_powershell_path_is_under_system32(self):
        path = ocr.powershell().lower()
        self.assertIn("windows", path)
        self.assertIn("windowspowershell", path)

    def test_powershell_exists_on_this_machine(self):
        self.assertTrue(Path(ocr.powershell()).is_file(), ocr.powershell())


class ParseTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_missing_files_list_is_empty(self):
        self.assertEqual(ocr.recognize_many([]), [])
        self.assertEqual(ocr.recognize_many(None), [])

    def test_json_list_is_parsed(self):
        run = FakeRun(json.dumps(["первая", "вторая"]))
        with mock.patch.object(ocr.subprocess, "run", run):
            texts = ocr.recognize_many(["a.png", "b.png"])
        self.assertEqual(texts, ["первая", "вторая"])

    def test_single_page_comes_as_a_bare_string(self):
        """ConvertTo-Json отдаёт строку, а не массив, если страница одна."""
        run = FakeRun(json.dumps("единственная"))
        with mock.patch.object(ocr.subprocess, "run", run):
            self.assertEqual(ocr.recognize_many(["a.png"]), ["единственная"])

    def test_no_engine_is_not_an_error(self):
        run = FakeRun(json.dumps({"error": "no-engine"}), returncode=3)
        with mock.patch.object(ocr.subprocess, "run", run):
            self.assertEqual(ocr.recognize_many(["a.png"]), [])

    def test_broken_json_is_not_an_error(self):
        run = FakeRun("не json")
        with mock.patch.object(ocr.subprocess, "run", run):
            self.assertEqual(ocr.recognize_many(["a.png"]), [])

    def test_missing_output_file_is_not_an_error(self):
        run = FakeRun(None, write=False)
        with mock.patch.object(ocr.subprocess, "run", run):
            self.assertEqual(ocr.recognize_many(["a.png"]), [])

    def test_timeout_is_not_an_error(self):
        with mock.patch.object(
            ocr.subprocess, "run", side_effect=subprocess.TimeoutExpired("ps", 1)
        ):
            self.assertEqual(ocr.recognize_many(["a.png"]), [])

    def test_broken_powershell_is_not_an_error(self):
        with mock.patch.object(ocr.subprocess, "run", side_effect=OSError("нет powershell")):
            self.assertEqual(ocr.recognize_many(["a.png"]), [])

    def test_temp_files_are_cleaned(self):
        run = FakeRun(json.dumps(["текст"]))
        with mock.patch.object(ocr.subprocess, "run", run):
            ocr.recognize_many(["a.png"])
        leftovers = [p.name for p in Path(self.data).rglob("kara_ocr_*")]
        self.assertEqual(leftovers, [], leftovers)

    def test_language_is_passed_to_the_script(self):
        run = FakeRun(json.dumps(["x"]))
        with mock.patch.object(ocr.subprocess, "run", run):
            ocr.recognize_many(["a.png"], language="en-US")
        args = list(run.calls[0][0])
        self.assertIn("-Lang", args)
        self.assertEqual(args[args.index("-Lang") + 1], "en-US")

    def test_recognize_returns_first_page(self):
        run = FakeRun(json.dumps(["первый", "второй"]))
        with mock.patch.object(ocr.subprocess, "run", run):
            self.assertEqual(ocr.recognize("a.png"), "первый")


class ScanTextTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Связка со сканами: OCR первым, зрение — запасной путь."""

    def scan(self, pages: int = 1) -> Path:
        from PIL import Image, ImageDraw, ImageFont

        target = self.data / "scan.pdf"
        images = []
        for index in range(pages):
            img = Image.new("RGB", (800, 400), "white")
            draw = ImageDraw.Draw(img)
            try:
                font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 28)
            except Exception:  # noqa: BLE001
                font = ImageFont.load_default()
            draw.text((30, 40 + index * 40), "строка номер %d" % (index + 1), fill="black", font=font)
            images.append(img)
        images[0].save(target, "PDF", resolution=150, save_all=True, append_images=images[1:])
        return target

    def test_no_ocr_means_empty_text(self):
        pdf = self.scan()
        with mock.patch.object(ocr, "available", lambda: False):
            self.assertEqual(docs.pdf_scan_text(str(pdf)), "")

    def test_ocr_text_is_returned(self):
        pdf = self.scan()
        with mock.patch.object(ocr, "available", lambda: True), mock.patch.object(
            ocr, "recognize_many", lambda images, language="ru": ["распознанный текст"]
        ):
            self.assertIn("распознанный текст", docs.pdf_scan_text(str(pdf)))

    def test_page_limit_is_reported_honestly(self):
        pdf = self.scan(pages=3)
        with mock.patch.object(ocr, "available", lambda: True), mock.patch.object(
            ocr, "recognize_many", lambda images, language="ru": ["стр"]
        ):
            text = docs.pdf_scan_text(str(pdf), max_pages=1)
        self.assertIn("первые 1 страниц", text)

    def test_empty_recognition_means_fallback(self):
        pdf = self.scan()
        with mock.patch.object(ocr, "available", lambda: True), mock.patch.object(
            ocr, "recognize_many", lambda images, language="ru": [""]
        ):
            self.assertEqual(docs.pdf_scan_text(str(pdf)), "")

    def test_temp_images_are_cleaned(self):
        pdf = self.scan()
        with mock.patch.object(ocr, "available", lambda: True), mock.patch.object(
            ocr, "recognize_many", lambda images, language="ru": ["текст"]
        ):
            docs.pdf_scan_text(str(pdf))
        leftovers = [p.name for p in Path(self.data).rglob("kara_scan_*")]
        self.assertEqual(leftovers, [], leftovers)


class AttachmentChoiceTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def scan(self) -> Path:
        from PIL import Image

        target = self.data / "scan.pdf"
        Image.new("RGB", (700, 300), "white").save(target, "PDF", resolution=150)
        return target

    def test_ocr_text_goes_instead_of_images(self):
        pdf = self.scan()
        with mock.patch.object(docs, "pdf_scan_text", lambda path: "распознанный скан"):
            texts, images, notes = chatcontent.build_attachments([str(pdf)])
        self.assertEqual(images, [], "при удачном OCR картинки не нужны")
        self.assertEqual(len(texts), 1)
        self.assertIn("распознанный скан", texts[0])
        self.assertTrue(any("OCR" in note for note in notes), notes)

    def test_vision_is_used_when_ocr_fails(self):
        pdf = self.scan()
        with mock.patch.object(docs, "pdf_scan_text", lambda path: ""):
            texts, images, notes = chatcontent.build_attachments([str(pdf)])
        self.assertEqual(texts, [])
        self.assertEqual(len(images), 1, "без OCR скан обязан уйти зрению")
        self.assertTrue(any("глазами" in note for note in notes), notes)

    def test_secret_in_recognized_text_is_not_sent(self):
        pdf = self.scan()
        with mock.patch.object(
            docs, "pdf_scan_text", lambda path: "ключ sk-abcdefghijklmnopqrstuvwxyz012345"
        ):
            texts, images, notes = chatcontent.build_attachments([str(pdf)])
        self.assertEqual(texts, [])
        self.assertEqual(images, [])
        self.assertTrue(any("ключ API" in note for note in notes), notes)


class CapabilityTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_capability_line_mentions_local_ocr(self):
        from core import capabilities

        text = " ".join(capabilities.LIMITS).lower()
        self.assertIn("ocr", text)
        self.assertNotIn("скан pdf без текстового слоя не читаю", text)


class NormalizeTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Знак номера OCR читает как «NQ» — Кара это заметила сама."""

    def test_number_sign_is_restored(self):
        for broken in ("NQ 214", "NQ214", "No 214", "N° 214", "Nq 7"):
            with self.subTest(broken=broken):
                fixed = ocr.normalize("Акт %s от 30.11" % broken)
                self.assertIn("№ ", fixed, fixed)
                self.assertNotIn("NQ", fixed)
                self.assertIn("214" if "214" in broken else "7", fixed)

    def test_english_no_is_untouched(self):
        for text in ("No thanks, I am fine", "NQ is a chemical", "note about 5 items"):
            with self.subTest(text=text):
                self.assertEqual(ocr.normalize(text), text)

    def test_empty_and_none_are_safe(self):
        self.assertEqual(ocr.normalize(""), "")
        self.assertEqual(ocr.normalize(None), "")

    def test_normalization_applies_to_recognition(self):
        run = FakeRun(json.dumps(["Акт NQ 214"]))
        with mock.patch.object(ocr.subprocess, "run", run):
            self.assertEqual(ocr.recognize_many(["a.png"]), ["Акт № 214"])


@unittest.skipUnless(ocr.available(), "на машине нет OCR — живая проверка пропущена")
class LiveOcrTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Живое распознавание: только там, где движок и язык есть."""

    def test_russian_text_is_recognized(self):
        from PIL import Image, ImageDraw, ImageFont

        image = self.data / "text.png"
        img = Image.new("RGB", (900, 200), "white")
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 34)
        except Exception:  # noqa: BLE001
            font = ImageFont.load_default()
        draw.text((30, 40), "Проверка распознавания текста", fill="black", font=font)
        draw.text((30, 110), "Лицевой счёт 77-44-1290", fill="black", font=font)
        img.save(image)
        text = ocr.recognize(str(image)).lower()
        self.assertIn("распознавания", text)
        self.assertIn("77-44-1290", text)

    def test_languages_include_russian(self):
        self.assertIn("ru", [tag.lower() for tag in ocr.languages()])


if __name__ == "__main__":
    unittest.main()
