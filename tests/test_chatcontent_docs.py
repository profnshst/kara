"""Вложения-документы в чате: docx, pdf, xlsx.

Проверяем стык core/chatcontent.py с core/docs.py, не завися от реализации
последнего: подставляем подставной модуль. Отдельно проверяем главное правило
безопасности — ключ API, найденный ВНУТРИ документа, тоже блокирует отправку.
"""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import chatcontent  # noqa: E402


class DocAttachmentsTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_file(self, name: str, data: bytes = b"PK\x03\x04 stub") -> str:
        path = self.tempdir / name
        path.write_bytes(data)
        return str(path)

    def fake_docs(self, text: str = "Текст документа"):
        module = types.ModuleType("core.docs")

        def read_document(path: str) -> str:
            if path.endswith(".pdf"):
                raise RuntimeError("битый pdf")
            return text

        module.read_document = read_document
        return module

    def test_docx_text_goes_to_model(self):
        path = self.make_file("отчёт.docx")
        with mock.patch.object(chatcontent, "_load_docs", lambda: self.fake_docs("Привет из документа")):
            texts, images, notes = chatcontent.build_attachments([path])
        self.assertEqual(notes, [])
        self.assertEqual(len(texts), 1)
        self.assertIn("отчёт.docx", texts[0])
        self.assertIn("Привет из документа", texts[0])
        self.assertEqual(images, [])

    def test_pdf_and_xlsx_use_same_path(self):
        docx = self.make_file("a.docx")
        xlsx = self.make_file("таблица.xlsx")
        with mock.patch.object(chatcontent, "_load_docs", lambda: self.fake_docs("данные")):
            texts, _images, notes = chatcontent.build_attachments([docx, xlsx])
        self.assertEqual(notes, [])
        self.assertEqual(len(texts), 2)

    def test_unreadable_document_gives_note_not_crash(self):
        pdf = self.make_file("битый.pdf")
        with mock.patch.object(chatcontent, "_load_docs", lambda: self.fake_docs()):
            texts, _images, notes = chatcontent.build_attachments([pdf])
        self.assertEqual(texts, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("битый.pdf", notes[0])

    def test_empty_document_is_reported(self):
        path = self.make_file("пусто.docx")
        with mock.patch.object(chatcontent, "_load_docs", lambda: self.fake_docs("   ")):
            texts, _images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [])
        self.assertIn("нет текста", notes[0])

    def test_api_key_inside_document_blocks_sending(self):
        path = self.make_file("заметки.docx")
        secret = "sk-" + "A" * 24
        loader = lambda: self.fake_docs("ключ: %s" % secret)  # noqa: E731
        with mock.patch.object(chatcontent, "_load_docs", loader):
            texts, _images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [], "ключ внутри документа не должен уходить в модель")
        self.assertIn("ключ API", notes[0])

    def test_missing_docs_module_degrades_gracefully(self):
        path = self.make_file("док.docx")
        # Модуля нет (или библиотеки не поставились): вложение не читается,
        # но чат продолжает работать и честно говорит об этом.
        with mock.patch.object(chatcontent, "_load_docs", side_effect=ImportError("нет модуля")):
            texts, _images, notes = chatcontent.build_attachments([path])
        self.assertEqual(texts, [])
        self.assertIn("пока не читаю", notes[0])

    def test_document_extensions_listed(self):
        for ext in (".pdf", ".docx", ".xlsx", ".xlsm"):
            self.assertIn(ext, chatcontent.DOC_EXTS, ext)
        # Изображения и текст не должны попасть в список документов.
        self.assertNotIn(".png", chatcontent.DOC_EXTS)
        self.assertNotIn(".txt", chatcontent.DOC_EXTS)


if __name__ == "__main__":
    unittest.main()
