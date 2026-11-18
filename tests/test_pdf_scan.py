"""Сканы PDF без текстового слоя: страница отрисовывается и уходит зрению.

Просьба владельца 18.11.2026: «Кара не распознаёт сканы и картинки без
текстового слоя». Картинки уже читались (зрение), а скан PDF упирался в
`pypdf.extract_text()` — у скана текста нет вовсе, и в модель не уходило ничего.
Отдельный OCR-движок не нужен: страницу отрисовывает pypdfium2, а читает её тот
же путь зрения, что и скриншоты.
"""

import base64
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import chatcontent, docs  # noqa: E402


def make_scan(path: Path, pages: int = 1, text: str = "Выписка из истории болезни") -> Path:
    """PDF-«скан»: картинка с текстом, сохранённая как PDF (текстового слоя нет)."""
    from PIL import Image, ImageDraw, ImageFont

    images = []
    for index in range(pages):
        img = Image.new("RGB", (800, 400), "white")
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 28)
        except Exception:  # noqa: BLE001 — без шрифта тоже сойдёт
            font = ImageFont.load_default()
        draw.text((30, 30 + index * 40), "%s (стр. %d)" % (text, index + 1),
                  fill="black", font=font)
        images.append(img)
    images[0].save(path, "PDF", resolution=150, save_all=True, append_images=images[1:])
    return path


class ScanDetectionTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_scan_has_no_text_layer(self):
        pdf = make_scan(self.data / "scan.pdf")
        self.assertEqual(docs.read_document(str(pdf)), docs.NO_TEXT_LAYER)

    def test_no_text_layer_message_is_a_constant(self):
        """Чат узнаёт скан по этой же строке — она обязана быть одна."""
        self.assertIn("нет текстового слоя", docs.NO_TEXT_LAYER)


class ScanRenderTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_pages_are_rendered_as_jpeg(self):
        pdf = make_scan(self.data / "scan.pdf")
        pages = docs.pdf_scan_pages(str(pdf))
        self.assertEqual(len(pages), 1)
        raw = base64.b64decode(pages[0])
        self.assertTrue(raw.startswith(b"\xff\xd8"), "должен быть JPEG")

    def test_page_limit_is_respected(self):
        pdf = make_scan(self.data / "many.pdf", pages=4)
        pages = docs.pdf_scan_pages(str(pdf), max_pages=2)
        self.assertEqual(len(pages), 2)

    def test_width_is_capped(self):
        from PIL import Image

        pdf = make_scan(self.data / "wide.pdf")
        pages = docs.pdf_scan_pages(str(pdf), max_width=400)
        with Image.open(io.BytesIO(base64.b64decode(pages[0]))) as img:
            self.assertLessEqual(img.width, 400)

    def test_scale_controls_detail(self):
        """Масштаб отрисовки реально влияет на детализацию страницы."""
        from PIL import Image

        pdf = make_scan(self.data / "small.pdf")
        full = docs.pdf_scan_pages(str(pdf), max_width=10_000)
        with Image.open(io.BytesIO(base64.b64decode(full[0]))) as img:
            base_width = img.width
        self.assertGreater(base_width, 400, "страница не должна быть огрызком")
        with mock.patch.object(docs, "SCAN_RENDER_SCALE", 1.0):
            half = docs.pdf_scan_pages(str(pdf), max_width=10_000)
        with Image.open(io.BytesIO(base64.b64decode(half[0]))) as img:
            self.assertLess(img.width, base_width, "меньший масштаб — меньше деталей")

    def test_missing_library_is_a_clear_error(self):
        pdf = make_scan(self.data / "scan.pdf")
        with mock.patch.object(docs, "_require_module") as loader:
            loader.side_effect = docs.DocError("нет модуля pypdfium2")
            with self.assertRaises(docs.DocError) as caught:
                docs.pdf_scan_pages(str(pdf))
        self.assertIn("pypdfium2", str(caught.exception))

    def test_missing_file_is_a_clear_error(self):
        with self.assertRaises(docs.DocError):
            docs.pdf_scan_pages(str(self.data / "нет-такого.pdf"))

    def test_broken_pdf_does_not_crash(self):
        broken = self.data / "broken.pdf"
        broken.write_bytes(b"%PDF-1.4\ngarbage\n")
        with self.assertRaises(docs.DocError):
            docs.pdf_scan_pages(str(broken))


class AttachmentTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Скан обязан попасть в images — иначе зрение его не увидит.

    Здесь OCR намеренно «недоступен»: проверяем ЗАПАСНОЙ путь. Что при живом OCR
    текст предпочитается картинкам — в `test_ocr.AttachmentChoiceTests`.
    """

    def no_ocr(self):
        return mock.patch.object(docs, "pdf_scan_text", lambda path: "")

    def test_scan_goes_to_images_with_an_honest_note(self):
        pdf = make_scan(self.data / "scan.pdf")
        with self.no_ocr():
            texts, images, notes = chatcontent.build_attachments([str(pdf)])
        self.assertEqual(texts, [], "у скана нет текста — в тексты он не идёт")
        self.assertEqual(len(images), 1, "страница скана должна уйти зрению")
        self.assertTrue(any("глазами" in note for note in notes), notes)
        self.assertTrue(any("текстового слоя нет" in note for note in notes), notes)

    def test_scan_pages_fit_the_image_limit(self):
        pdf = make_scan(self.data / "many.pdf", pages=4)
        with self.no_ocr():
            _texts, images, notes = chatcontent.build_attachments([str(pdf)])
        self.assertLessEqual(len(images), chatcontent.MAX_IMAGES)
        self.assertTrue(notes)

    def test_rendering_failure_is_reported_not_hidden(self):
        pdf = make_scan(self.data / "scan.pdf")
        with self.no_ocr(), mock.patch.object(
            docs, "pdf_scan_pages", side_effect=docs.DocError("нет")
        ):
            _texts, images, notes = chatcontent.build_attachments([str(pdf)])
        self.assertEqual(images, [])
        self.assertTrue(any("не удалось показать" in note for note in notes), notes)

    def test_normal_image_still_works(self):
        from PIL import Image

        img = self.data / "photo.png"
        Image.new("RGB", (60, 40), "white").save(img)
        _texts, images, notes = chatcontent.build_attachments([str(img)])
        self.assertEqual(len(images), 1)
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()
