# -*- coding: utf-8 -*-
"""Тесты слоя инструментов оформления (task-58).

Проверяется: схемы инструментов и промпт (llm.py), маршрутизация вызова
(main.py), что format доходит до core.docs, подтверждение записи, бэкап,
обновление полей через Word (заглушка) и понятные тексты без Word.

Герметично: настоящий Word не запускается, docs.py подменён заглушкой.
"""

import shutil
import types
import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase
from PIL import Image

from core import capabilities
from core import llm as llm_mod
from core import main as main_mod


def tool_schema(name):
    for item in llm_mod.TOOLS:
        if item["function"]["name"] == name:
            return item["function"]
    return None


class FakeDocs:
    """Заглушка core.docs: записывает вызовы и создаёт файлы."""

    def __init__(self):
        self.calls = []
        self.format_error = None
        self.create_error = None

    def normalize_format(self, spec):
        self.calls.append(("normalize_format", spec))
        if not isinstance(spec, dict):
            raise ValueError("format должен быть словарём")
        return dict(spec)

    def normalize_title_page(self, value):
        """Повторяет контракт core.docs.normalize_title_page для заглушки."""
        self.calls.append(("normalize_title_page", value))
        if value is None:
            return None
        if value is False:
            return "none"
        if value is True:
            return "placeholders"
        if isinstance(value, dict):
            mode = str(value.get("mode", "")).strip().lower()
            if mode in ("none", "empty", "placeholders"):
                return mode
            unknown = sorted(set(value) - {
                "organization", "kind", "topic", "author", "city", "year",
            })
            if unknown:
                raise ValueError("Неизвестные поля титульного листа: %s" % ", ".join(unknown))
            fields = {
                key: str(item).strip() for key, item in value.items() if str(item or "").strip()
            }
            if not fields:
                raise ValueError("нужен хотя бы один пункт титульного листа")
            return fields
        return str(value).strip().lower()

    def format_docx(self, path, spec):
        self.calls.append(("format_docx", str(path), spec))
        if self.format_error is not None:
            raise self.format_error
        return str(path)

    def create_docx(self, path, title, blocks, **kwargs):
        self.calls.append(("create_docx", str(path), title, blocks, kwargs))
        if self.create_error is not None:
            raise self.create_error
        Path(path).write_bytes(b"docx")
        return str(path)

    def edit_docx(self, src, dst, edits):
        self.calls.append(("edit_docx", str(src), str(dst), edits))
        shutil.copy2(src, dst)
        return str(dst)

    def pdf_from_html(self, html, dst):
        self.calls.append(("pdf_from_html", html, str(dst)))
        Path(dst).write_bytes(b"pdf")
        return str(dst)

    def xlsx_write(self, path, sheet, cells, format=None):
        self.calls.append(("xlsx_write", str(path), sheet, cells, format))
        Path(path).write_bytes(b"xlsx")
        return str(path)

    def xlsx_read(self, path, sheet=None, cell_range=None):
        self.calls.append(("xlsx_read", str(path)))
        return "Лист: данные"

    def names(self):
        return [call[0] for call in self.calls]

    def last(self, name):
        for call in reversed(self.calls):
            if call[0] == name:
                return call
        return None


class FakeWord:
    """Заглушка core.word_com."""

    def __init__(self, available=True, error=None):
        self.is_available = available
        self.error = error
        self.calls = []

    def available(self):
        return self.is_available

    def update_fields(self, path):
        self.calls.append(str(path))
        if self.error is not None:
            raise self.error
        return "поля обновлены"


class DocsToolsTestCase(KaraTestCase):
    def setUp(self):
        super().setUp()
        self.docs = FakeDocs()
        self.word = FakeWord()
        self.confirm_answers = []
        self.notes = []
        self.confirmed = True
        self.kara = self.make_kara()
        self.doc = self.tmp / "отчёт.docx"
        self.doc.write_bytes(b"original-docx-bytes")

    def make_kara(self):
        with mock.patch.object(main_mod, "Bridge"), mock.patch.object(
            main_mod, "Tts"
        ), mock.patch.object(main_mod, "Llm") as llm_cls, mock.patch.object(main_mod, "Mic"):
            llm_cls.return_value = types.SimpleNamespace(tool_images=[])
            kara = main_mod.Kara()
        kara._docs_module = lambda: self.docs
        kara._word_com = lambda: self.word
        kara._save_dir = lambda: self.tmp
        kara._note_to_gui = lambda text: self.notes.append(text)
        kara.request_confirm = lambda text, kind="action", timeout=None: self.ask(text, kind)
        return kara

    def ask(self, text, kind):
        self.confirm_answers.append((text, kind))
        return self.confirmed


class SchemaTests(DocsToolsTestCase, unittest.TestCase):
    def test_format_document_tool_exists(self):
        function = tool_schema("format_document")
        self.assertIsNotNone(function, "нет инструмента format_document")
        self.assertEqual(function["parameters"]["required"], ["name", "format"])
        properties = function["parameters"]["properties"]
        for key in ("name", "format", "via", "update_fields"):
            self.assertIn(key, properties, "нет аргумента %s" % key)
        self.assertEqual(properties["via"]["enum"], ["auto", "python", "word"])
        self.assertEqual(properties["update_fields"]["type"], "boolean")
        self.assertEqual(properties["format"]["type"], "object")

    def test_format_document_is_delegated(self):
        self.assertIn("format_document", llm_mod.DELEGATED_TOOLS)

    def test_create_document_has_format_and_template(self):
        properties = tool_schema("create_document")["parameters"]["properties"]
        self.assertEqual(properties["format"]["type"], "object")
        self.assertEqual(properties["template"]["type"], "string")
        self.assertIn("gost", tool_schema("create_document")["description"])

    def test_edit_document_has_format_and_update_fields(self):
        properties = tool_schema("edit_document")["parameters"]["properties"]
        self.assertEqual(properties["format"]["type"], "object")
        self.assertEqual(properties["update_fields"]["type"], "boolean")

    def test_excel_has_format(self):
        properties = tool_schema("excel")["parameters"]["properties"]
        self.assertEqual(properties["format"]["type"], "object")
        self.assertIn("cells", properties["format"]["description"])

    def test_all_schemas_have_object_parameters(self):
        for item in llm_mod.TOOLS:
            function = item["function"]
            with self.subTest(name=function["name"]):
                self.assertEqual(function["parameters"]["type"], "object")
                self.assertIsInstance(function["parameters"]["properties"], dict)

    def test_prompt_mentions_formatting(self):
        prompt = llm_mod.SYSTEM_PROMPT
        self.assertIn("format_document", prompt)
        self.assertIn("format", prompt)
        self.assertIn("gost", prompt.lower())
        self.assertIn("оформлен", prompt.lower())

    def test_prompt_says_details_go_to_window(self):
        prompt = llm_mod.SYSTEM_PROMPT
        self.assertIn("show_in_chat", prompt)
        self.assertIn("не пересказывай", prompt.lower())

    def test_prompt_marks_content_markup(self):
        prompt = llm_mod.SYSTEM_PROMPT
        for marker in ("[page_break]", "[toc]"):
            self.assertIn(marker, prompt)

    def test_capabilities_describe_formatting(self):
        item = [entry for entry in capabilities.CAPABILITIES if entry["id"] == "docs_format"]
        self.assertEqual(len(item), 1, "нет возможности docs_format")
        self.assertEqual(item[0]["tools"], ["format_document"])
        self.assertIn("оформ", item[0]["title"].lower() + item[0]["summary"].lower())
        summary = capabilities.summary()
        self.assertIn(item[0]["summary"], summary)
        self.assertLess(len(summary), 6000, "выжимка раздула промпт")

    def test_capabilities_mention_format_in_tools(self):
        self.assertIn("format_document", capabilities.tool_names())
        self.assertIn("оформлен", capabilities.describe("оформление").lower())
        self.assertIn("гост", capabilities.describe("гост").lower())


class FormatDocumentTests(DocsToolsTestCase, unittest.TestCase):
    def run_format(self, **args):
        payload = {"name": str(self.doc), "format": {"font": "Times New Roman", "size": 14}}
        payload.update(args)
        return self.kara.run_tool("format_document", payload)

    def test_dispatch_calls_tool(self):
        with mock.patch.object(
            main_mod.Kara, "_tool_format_document", return_value="ok"
        ) as method:
            self.assertEqual(self.kara.run_tool("format_document", {"name": "x"}), "ok")
        method.assert_called_once()

    def test_format_reaches_docs(self):
        result = self.run_format()
        call = self.docs.last("format_docx")
        self.assertIsNotNone(call, "format_docx не вызван")
        self.assertEqual(Path(call[1]), self.doc)
        self.assertEqual(call[2]["font"], "Times New Roman")
        self.assertEqual(call[2]["size"], 14)
        self.assertIn("Готово", result)
        self.assertIn("Times New Roman", result)
        self.assertIn("14", result)

    def test_confirmation_is_requested(self):
        self.run_format()
        self.assertEqual(len(self.confirm_answers), 1)
        text, kind = self.confirm_answers[0]
        self.assertEqual(kind, "file_write")
        self.assertIn(self.doc.name, text)

    def test_declined_keeps_file(self):
        self.confirmed = False
        before = self.doc.read_bytes()
        result = self.run_format()
        self.assertIn("не разрешил", result)
        self.assertEqual(self.doc.read_bytes(), before)
        self.assertIsNone(self.docs.last("format_docx"), "формат применён без разрешения")

    def test_backup_is_created(self):
        self.run_format()
        backups = [p for p in self.tmp.iterdir() if "бэкап" in p.name]
        self.assertEqual(len(backups), 1, "копия для отката не создана")
        self.assertEqual(backups[0].read_bytes(), b"original-docx-bytes")

    def test_backup_mentioned_in_answer(self):
        result = self.run_format()
        self.assertIn("бэкап", result.lower())

    def test_word_not_used_by_default(self):
        self.run_format()
        self.assertEqual(self.word.calls, [], "Word не должен запускаться без просьбы")

    def test_via_word_updates_fields(self):
        result = self.run_format(via="word")
        self.assertEqual(self.word.calls, [str(self.doc)])
        self.assertIn("через Word", result)

    def test_update_fields_flag_updates(self):
        self.run_format(update_fields=True)
        self.assertEqual(self.word.calls, [str(self.doc)])

    def test_via_python_does_not_touch_word(self):
        self.run_format(via="python", update_fields=False)
        self.assertEqual(self.word.calls, [])

    def test_no_word_gives_clear_text(self):
        self.word.is_available = False
        result = self.run_format(via="word")
        self.assertIn("Word", result)
        self.assertIn("F9", result)
        self.assertIn("Готово", result, "оформление всё равно должно примениться")
        self.assertIsNotNone(self.docs.last("format_docx"))

    def test_word_failure_is_reported_without_traceback(self):
        self.word.error = RuntimeError("Word не ответил (таймаут)")
        result = self.run_format(update_fields=True)
        self.assertIn("F9", result)
        self.assertNotIn("Traceback", result)
        self.assertIn("таймаут", result)

    def test_bad_via(self):
        result = self.run_format(via="телепатия")
        self.assertIn("via", result)
        self.assertIsNone(self.docs.last("format_docx"))

    def test_missing_format(self):
        result = self.kara.run_tool("format_document", {"name": str(self.doc)})
        self.assertIn("Скажи, как оформить", result)
        self.assertEqual(self.confirm_answers, [])

    def test_empty_format(self):
        result = self.kara.run_tool("format_document", {"name": str(self.doc), "format": {}})
        self.assertIn("format", result)

    def test_invalid_format_is_refused_before_confirmation(self):
        self.docs.normalize_format = lambda spec: (_ for _ in ()).throw(
            ValueError("Неизвестные поля format: hacked")
        )
        result = self.kara.run_tool(
            "format_document", {"name": str(self.doc), "format": {"hacked": 1}}
        )
        self.assertIn("Оформление не принято", result)
        self.assertEqual(self.confirm_answers, [], "незачем спрашивать при плохом формате")
        self.assertIsNone(self.docs.last("format_docx"))

    def test_missing_file(self):
        result = self.kara.run_tool(
            "format_document", {"name": str(self.tmp / "нет.docx"), "format": {"font": "Arial"}}
        )
        self.assertIn("не найден", result.lower())

    def test_wrong_file_type(self):
        other = self.tmp / "таблица.xlsx"
        other.write_bytes(b"x")
        result = self.kara.run_tool(
            "format_document", {"name": str(other), "format": {"font": "Arial"}}
        )
        self.assertIn("тип файла", result.lower())

    def test_docs_failure_is_reported(self):
        self.docs.format_error = RuntimeError("не смогла открыть документ")
        result = self.run_format()
        self.assertIn("Не смогла оформить", result)
        self.assertNotIn("Traceback", result)

    def test_note_to_gui(self):
        self.run_format()
        self.assertTrue(any("оформлен" in note.lower() for note in self.notes))


class CreateDocumentFormatTests(DocsToolsTestCase, unittest.TestCase):
    def create(self, **args):
        payload = {
            "file_name": "док.docx",
            "content": "# Заголовок\nТекст",
            "title": "Заголовок",
        }
        payload.update(args)
        return self.kara.run_tool("create_document", payload)

    def test_format_reaches_create_docx(self):
        result = self.create(format={"font": "Arial", "size": 12})
        call = self.docs.last("create_docx")
        self.assertIsNotNone(call)
        self.assertEqual(call[4]["format"]["font"], "Arial")
        self.assertIsNone(call[4]["template"])
        self.assertIn("Оформление", result)

    def test_gost_template(self):
        result = self.create(template="gost")
        call = self.docs.last("create_docx")
        self.assertEqual(call[4]["template"], "gost")
        self.assertIn("ГОСТ", result)

    def test_missing_template(self):
        result = self.create(template=str(self.tmp / "нет.docx"))
        self.assertIn("Шаблон", result)
        self.assertIsNone(self.docs.last("create_docx"))

    def test_custom_template_path(self):
        template = self.tmp / "мой шаблон.docx"
        template.write_bytes(b"docx-template")
        self.create(template=str(template))
        self.assertEqual(self.docs.last("create_docx")[4]["template"], str(template))

    def test_markup_reaches_blocks(self):
        image = self.tmp / "pic.png"
        Image.new("RGB", (10, 10), (0, 0, 0)).save(image)
        self.create(content="# Глава\nТекст\n[page_break]\n[toc]\n![Схема](%s)" % image)
        blocks = self.docs.last("create_docx")[3]
        kinds = [block["type"] for block in blocks]
        self.assertIn("page_break", kinds)
        self.assertIn("toc", kinds)
        self.assertIn("image", kinds)
        image_block = [block for block in blocks if block["type"] == "image"][0]
        self.assertEqual(image_block["path"], str(image))
        self.assertEqual(image_block["caption"], "Схема")

    def test_pdf_ignores_format_with_note(self):
        result = self.create(file_name="док.pdf", format={"font": "Arial"})
        self.assertIsNotNone(self.docs.last("pdf_from_html"))
        self.assertIn("только для .docx", result)

    def test_bad_format_does_not_ask_confirmation(self):
        result = self.create(format="жирный")
        self.assertIn("format", result)
        self.assertEqual(self.confirm_answers, [])

    def test_confirmation_required(self):
        self.confirmed = False
        result = self.create()
        self.assertIn("не разрешил", result)
        self.assertIsNone(self.docs.last("create_docx"))


class EditDocumentFormatTests(DocsToolsTestCase, unittest.TestCase):
    def test_edit_with_format(self):
        result = self.kara.run_tool(
            "edit_document",
            {"name": str(self.doc), "append": "Дописанный абзац", "format": {"font": "Arial"}},
        )
        edit_call = self.docs.last("edit_docx")
        self.assertIsNotNone(edit_call)
        self.assertEqual(edit_call[3][0]["op"], "append_paragraph")
        format_call = self.docs.last("format_docx")
        self.assertIsNotNone(format_call, "формат после правки не применён")
        self.assertEqual(format_call[2]["font"], "Arial")
        self.assertIn("Готово", result)

    def test_format_only_is_allowed(self):
        result = self.kara.run_tool(
            "edit_document", {"name": str(self.doc), "format": {"size": 12}}
        )
        self.assertNotIn("Скажи, что изменить", result)
        self.assertIsNotNone(self.docs.last("format_docx"))

    def test_nothing_to_do_message_mentions_format(self):
        result = self.kara.run_tool("edit_document", {"name": str(self.doc)})
        self.assertIn("оформить", result)

    def test_bad_format_refused(self):
        self.docs.normalize_format = lambda spec: (_ for _ in ()).throw(ValueError("плохой ключ"))
        result = self.kara.run_tool(
            "edit_document", {"name": str(self.doc), "append": "текст", "format": {"x": 1}}
        )
        self.assertIn("Оформление не принято", result)
        self.assertIsNone(self.docs.last("edit_docx"))

    def test_update_fields_after_edit(self):
        self.kara.run_tool(
            "edit_document",
            {"name": str(self.doc), "append": "текст", "format": {"size": 12},
             "update_fields": True},
        )
        self.assertEqual(self.word.calls, [str(self.doc)])

    def test_update_fields_without_word(self):
        self.word.is_available = False
        result = self.kara.run_tool(
            "edit_document", {"name": str(self.doc), "append": "текст", "update_fields": True}
        )
        self.assertIn("F9", result)

    def test_as_copy_with_format(self):
        result = self.kara.run_tool(
            "edit_document",
            {"name": str(self.doc), "as_copy": True, "append": "текст", "format": {"size": 12}},
        )
        format_call = self.docs.last("format_docx")
        self.assertNotEqual(Path(format_call[1]), self.doc, "формат применён к исходнику")
        self.assertIn("копии", result)


class ExcelFormatTests(DocsToolsTestCase, unittest.TestCase):
    def test_format_reaches_xlsx_write(self):
        result = self.kara.run_tool(
            "excel",
            {
                "action": "write",
                "name": str(self.tmp / "таблица.xlsx"),
                "sheet": "Лист",
                "cells": {"A1": "Товар"},
                "format": {"cells": {"A1": {"bold": True}}},
            },
        )
        call = self.docs.last("xlsx_write")
        self.assertIsNotNone(call)
        self.assertEqual(call[4], {"cells": {"A1": {"bold": True}}})
        self.assertIn("Записала", result)

    def test_no_format_passes_none(self):
        self.kara.run_tool(
            "excel",
            {"action": "write", "name": str(self.tmp / "т.xlsx"), "sheet": "Лист",
             "cells": {"A1": 1}},
        )
        self.assertIsNone(self.docs.last("xlsx_write")[4])

    def test_bad_format_type(self):
        result = self.kara.run_tool(
            "excel",
            {"action": "write", "name": str(self.tmp / "т.xlsx"), "sheet": "Лист",
             "cells": {"A1": 1}, "format": "жирный"},
        )
        self.assertIn("format", result)
        self.assertIsNone(self.docs.last("xlsx_write"))

    def test_write_error_is_reported(self):
        def boom(*args, **kwargs):
            raise ValueError("Неизвестные поля format таблицы: hacked")

        self.docs.xlsx_write = boom
        self.confirmed = True
        result = self.kara.run_tool(
            "excel",
            {"action": "write", "name": str(self.tmp / "т.xlsx"), "sheet": "Лист",
             "cells": {"A1": 1}, "format": {"hacked": 1}},
        )
        self.assertIn("не записана", result.lower())


class MarkupTests(DocsToolsTestCase, unittest.TestCase):
    def test_page_break_variants(self):
        for marker in ("[page_break]", "[pagebreak]", "[разрыв страницы]"):
            with self.subTest(marker=marker):
                blocks = main_mod.markup_to_blocks(marker)
                self.assertEqual(blocks, [{"type": "page_break"}])

    def test_toc_variants(self):
        for marker in ("[toc]", "[оглавление]", "[содержание]"):
            with self.subTest(marker=marker):
                self.assertEqual(main_mod.markup_to_blocks(marker), [{"type": "toc"}])

    def test_image_with_and_without_caption(self):
        with_caption = main_mod.markup_to_blocks("![Схема](C:/tmp/pic.png)")
        self.assertEqual(with_caption, [
            {"type": "image", "path": "C:/tmp/pic.png", "caption": "Схема"}
        ])
        without = main_mod.markup_to_blocks("![](./pic.jpg)")
        self.assertEqual(without, [{"type": "image", "path": "./pic.jpg"}])

    def test_special_blocks_flush_lists_and_tables(self):
        blocks = main_mod.markup_to_blocks("- пункт\n[page_break]\n| a | b |")
        self.assertEqual(
            [block["type"] for block in blocks], ["list", "page_break", "table"]
        )

    def test_ordinary_text_is_unchanged(self):
        blocks = main_mod.markup_to_blocks("# Заголовок\nАбзац\n- пункт\n| a | b |")
        self.assertEqual(
            [block["type"] for block in blocks], ["heading", "paragraph", "list", "table"]
        )

    def test_html_page_break_and_toc(self):
        html = main_mod.markup_to_html("Текст\n[page_break]\n[toc]\nЕщё")
        self.assertIn("page-break-after", html)
        self.assertNotIn("[toc]", html)
        self.assertNotIn("[page_break]", html)
        self.assertIn("Ещё", html)

    def test_html_image_existing_and_missing(self):
        image = self.tmp / "pic.png"
        Image.new("RGB", (10, 10), (255, 0, 0)).save(image)
        html = main_mod.markup_to_html("![Схема](%s)\n![Нет](%s)" % (image, self.tmp / "нет.png"))
        self.assertIn("<img", html)
        self.assertIn("Схема", html)
        self.assertIn("[картинка: Нет]", html)


class TitlePageToolTests(DocsToolsTestCase, unittest.TestCase):
    def create(self, **args):
        payload = {
            "file_name": "док.docx",
            "content": "# Заголовок\nТекст",
            "title": "Заголовок",
            "template": "gost",
        }
        payload.update(args)
        return self.kara.run_tool("create_document", payload)

    def test_schema_has_title_page(self):
        properties = tool_schema("create_document")["parameters"]["properties"]
        self.assertIn("title_page", properties)
        self.assertEqual(properties["title_page"]["type"], "object")
        self.assertIn("empty", properties["title_page"]["description"])
        self.assertIn("none", properties["title_page"]["description"])

    def test_gost_without_title_page_gets_empty(self):
        result = self.create()
        call = self.docs.last("create_docx")
        self.assertIsNotNone(call)
        self.assertEqual(call[4]["template"], "gost")
        self.assertEqual(call[4]["title_page"], "empty", "по умолчанию должен быть пустой титул")
        self.assertIn("пустой", result)

    def test_explicit_none(self):
        result = self.create(title_page={"mode": "none"})
        self.assertEqual(self.docs.last("create_docx")[4]["title_page"], "none")
        self.assertIn("Титульного листа нет", result)

    def test_filled_fields_reach_docs(self):
        result = self.create(title_page={
            "organization": "ООО Ромашка", "topic": "Итоги", "author": "Иванов И.И.",
        })
        title_page = self.docs.last("create_docx")[4]["title_page"]
        self.assertEqual(title_page["organization"], "ООО Ромашка")
        self.assertEqual(title_page["topic"], "Итоги")
        self.assertEqual(title_page["author"], "Иванов И.И.")
        self.assertIn("заполнен", result)

    def test_placeholders_can_be_requested_explicitly(self):
        self.create(title_page="placeholders")
        self.assertEqual(self.docs.last("create_docx")[4]["title_page"], "placeholders")

    def test_title_page_without_gost_is_refused(self):
        result = self.kara.run_tool("create_document", {
            "file_name": "x.docx", "content": "Текст", "title_page": {"mode": "empty"},
        })
        self.assertIn("только у ГОСТ", result)
        self.assertIsNone(self.docs.last("create_docx"))

    def test_gost_style_in_format_defaults_to_empty_title(self):
        result = self.create(template=None, format={"style": "gost", "size": 14})
        call = self.docs.last("create_docx")
        self.assertEqual(call[4]["title_page"], "empty")
        self.assertIn("ГОСТ", result)

    def test_bad_title_page_reported(self):
        result = self.create(title_page={"hacked": 1})
        self.assertIn("Титульный лист не принят", result)
        self.assertIsNone(self.docs.last("create_docx"))

    def test_prompt_requires_asking_about_title_page(self):
        prompt = llm_mod.SYSTEM_PROMPT.lower()
        self.assertIn("титульный лист", prompt)
        self.assertIn("заполнить", prompt)
        self.assertIn("пустым", prompt)
        self.assertIn("спроси", prompt)
        self.assertIn("заглуш", prompt)


class FormatDocumentKeepsTitleTests(DocsToolsTestCase, unittest.TestCase):
    def test_format_document_does_not_touch_title(self):
        result = self.kara.run_tool("format_document", {
            "name": str(self.doc), "format": {"font": "Arial"},
        })
        self.assertIn("Готово", result)
        call = self.docs.last("format_docx")
        self.assertNotIn("title_page", call[2], "оформление не должно трогать титул")


if __name__ == "__main__":
    unittest.main()
