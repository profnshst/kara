"""Инструменты модели: документы, Excel и браузер.

Проверяем то, что нельзя проверять «на глаз»: подтверждения обязательны,
исходные файлы не меняются, копии создаются с понятными именами, а опасные
действия (отправка формы) без разрешения не выполняются вовсе.
"""

import io
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402


def tiny_png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 100, 50)).save(buf, "PNG")
    return buf.getvalue()


class FakeBridge:
    def has_clients(self) -> bool:
        return False

    async def send(self, payload: dict) -> None:
        return None


class FakeDocs:
    def __init__(self, text: str = "Содержимое документа"):
        self.calls: list = []
        self.text = text

    def read_document(self, path: str) -> str:
        self.calls.append(("read", path))
        return self.text

    def create_docx(self, path, title, blocks, overwrite=False):
        self.calls.append(("create_docx", path, title, blocks))
        Path(path).write_text("docx", encoding="utf-8")
        return path

    def pdf_from_html(self, html, path, browser=None, overwrite=False):
        self.calls.append(("pdf_from_html", html, path))
        Path(path).write_text("%PDF-1.4", encoding="utf-8")
        return path

    def edit_docx(self, src, dst, edits, overwrite=False):
        self.calls.append(("edit_docx", src, dst, edits))
        Path(dst).write_text("copy", encoding="utf-8")
        return dst

    def xlsx_read(self, path, sheet=None, cell_range=None):
        self.calls.append(("xlsx_read", path, sheet, cell_range))
        return "A1=1"

    def xlsx_write(self, path, sheet, cells):
        self.calls.append(("xlsx_write", path, sheet, cells))
        Path(path).write_text("xlsx", encoding="utf-8")
        return path


class FakeBrowser:
    def __init__(self, *args, **kwargs):
        self.calls: list = []

    def start(self, restart=False):
        self.calls.append(("start", restart))

    def open(self, url):
        self.calls.append(("open", url))
        return {"url": url, "title": "Тестовая страница"}

    def text(self, max_chars=9000):
        self.calls.append(("text", max_chars))
        return "текст страницы"

    def click(self, selector):
        self.calls.append(("click", selector))
        return {"ok": True, "reason": ""}

    def type_text(self, selector, text, submit=False):
        self.calls.append(("type", selector, text, submit))
        return {"ok": True, "reason": ""}

    def screenshot(self):
        self.calls.append(("screenshot",))
        return tiny_png()

    def tabs(self):
        self.calls.append(("tabs",))
        return [{"title": "Пример", "url": "https://example.com"}]


class ToolCase(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_kara(self, confirm: bool = True, docs=None, browser=None, save_dir=None):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = types.SimpleNamespace(tool_images=[])
        kara.bridge = FakeBridge()
        kara._loop = None
        kara._browser = None
        kara._confirm_waiters = {}
        kara._confirm_log: list = []
        kara._docs = docs if docs is not None else FakeDocs()
        kara._browser_obj = browser

        def confirm_it(text, kind="action", timeout=None):
            kara._confirm_log.append((kind, text))
            return confirm

        kara.request_confirm = confirm_it
        kara._docs_module = lambda: kara._docs
        if browser is not None:
            kara._browser_classes = lambda: (lambda *a, **k: kara._browser_obj, RuntimeError)
        kara._save_dir = lambda: (save_dir or self.tempdir)
        kara._search_dirs = lambda: [save_dir or self.tempdir]
        return kara


class MarkupTests(ToolCase):
    def test_blocks_from_markup(self):
        md = "# Заголовок\nАбзац.\n- раз\n- два\n| A | B |\n|---|---|\n| 1 | 2 |\n"
        blocks = main_mod.markup_to_blocks(md)
        kinds = [b["type"] for b in blocks]
        self.assertEqual(kinds, ["heading", "paragraph", "list", "table"])
        self.assertEqual(blocks[0]["text"], "Заголовок")
        self.assertEqual(blocks[2]["items"], ["раз", "два"])
        self.assertEqual(blocks[3]["rows"], [["A", "B"], ["1", "2"]], "разделитель таблицы не должен попадать")

    def test_html_escapes_and_closes(self):
        html = main_mod.markup_to_html("# <b>не тег</b>\n## Подраздел\nтекст & знак", "Заголовок <h1>")
        self.assertIn("&lt;b&gt;не тег&lt;/b&gt;", html)
        self.assertIn("&amp;", html)
        self.assertIn("<h2>Подраздел</h2>", html, "два «#» — заголовок второго уровня")
        self.assertIn("<h1>Заголовок &lt;h1&gt;</h1>", html, "заголовок документа экранирован")
        self.assertTrue(html.startswith("<!DOCTYPE html>"))
        self.assertIn("</body></html>", html)


class ReadDocumentTests(ToolCase):
    def test_reads_absolute_path(self):
        path = self.tempdir / "отчёт.docx"
        path.write_text("x", encoding="utf-8")
        kara = self.make_kara()
        result = kara.run_tool("read_document", {"name": str(path)})
        self.assertIn("Содержимое документа", result)
        self.assertEqual(kara._docs.calls[0][0], "read")

    def test_missing_file_explains_where_looked(self):
        kara = self.make_kara()
        result = kara.run_tool("read_document", {"name": "нет.docx"})
        self.assertIn("не найден", result)

    def test_wrong_extension_is_refused(self):
        path = self.tempdir / "картинка.png"
        path.write_bytes(b"\x89PNG")
        kara = self.make_kara()
        result = kara.run_tool("read_document", {"name": str(path)})
        self.assertIn("не тот тип файла", result)
        self.assertEqual(kara._docs.calls, [])

    def test_two_files_with_same_name_ask_for_clarity(self):
        first = self.tempdir / "a"
        second = self.tempdir / "b"
        first.mkdir()
        second.mkdir()
        (first / "план.docx").write_text("1", encoding="utf-8")
        (second / "план.docx").write_text("2", encoding="utf-8")
        kara = self.make_kara()
        kara._search_dirs = lambda: [first, second]
        result = kara.run_tool("read_document", {"name": "план.docx"})
        self.assertIn("несколько файлов", result)
        self.assertEqual(kara._docs.calls, [])


class CreateDocumentTests(ToolCase):
    def test_docx_created_after_permission(self):
        kara = self.make_kara(confirm=True)
        result = kara.run_tool("create_document", {"file_name": "план.docx", "content": "# План\n- шаг"})
        self.assertIn("Файл создан", result)
        kind, path = kara._docs.calls[0][0], kara._docs.calls[0][1]
        self.assertEqual(kind, "create_docx")
        self.assertTrue(str(path).endswith("план.docx"))
        self.assertEqual(len(kara._confirm_log), 1, "запись обязана спрашивать разрешение")

    def test_without_permission_nothing_is_written(self):
        kara = self.make_kara(confirm=False)
        result = kara.run_tool("create_document", {"file_name": "план.docx", "content": "текст"})
        self.assertIn("не разрешил", result)
        self.assertEqual(kara._docs.calls, [], "без разрешения файл не создаётся")

    def test_existing_name_gets_number(self):
        (self.tempdir / "отчёт.docx").write_text("старый", encoding="utf-8")
        kara = self.make_kara()
        kara.run_tool("create_document", {"file_name": "отчёт.docx", "content": "новый"})
        created = kara._docs.calls[0][1]
        self.assertTrue(str(created).endswith("отчёт (2).docx"), created)

    def test_pdf_goes_through_html(self):
        kara = self.make_kara()
        kara.run_tool("create_document", {"file_name": "справка.pdf", "content": "Текст", "title": "Справка"})
        kind, html, path = kara._docs.calls[0]
        self.assertEqual(kind, "pdf_from_html")
        self.assertIn("<h1>Справка</h1>", html)
        self.assertTrue(str(path).endswith("справка.pdf"))

    def test_bad_format_and_empty_content(self):
        kara = self.make_kara()
        self.assertIn("только .docx и .pdf", kara.run_tool("create_document", {"file_name": "a.txt", "content": "x"}))
        self.assertIn("Нужны имя файла и текст", kara.run_tool("create_document", {"file_name": "a.docx", "content": " "}))
        self.assertEqual(kara._docs.calls, [])


class EditDocumentTests(ToolCase):
    def test_edit_as_copy_keeps_source_untouched(self):
        src = self.tempdir / "отчёт.docx"
        src.write_text("исходный", encoding="utf-8")
        before = src.read_bytes()
        kara = self.make_kara(confirm=True)
        result = kara.run_tool(
            "edit_document", {"name": str(src), "find": "12%", "replace": "15%", "as_copy": True}
        )
        self.assertIn("копии", result)
        self.assertEqual(src.read_bytes(), before, "исходный файл не должен меняться")
        kind, path_src, dst, edits = kara._docs.calls[0]
        self.assertEqual(kind, "edit_docx")
        self.assertTrue(str(dst).endswith("отчёт (Кара).docx"), dst)
        self.assertEqual(edits[0]["find"], "12%")

    def test_edit_without_permission_does_nothing(self):
        src = self.tempdir / "отчёт.docx"
        src.write_text("x", encoding="utf-8")
        kara = self.make_kara(confirm=False)
        self.assertIn("не разрешил", kara.run_tool("edit_document", {"name": str(src), "append": "текст"}))
        self.assertEqual(kara._docs.calls, [])

    def test_edit_without_instructions(self):
        src = self.tempdir / "отчёт.docx"
        src.write_text("x", encoding="utf-8")
        kara = self.make_kara()
        self.assertIn("что изменить", kara.run_tool("edit_document", {"name": str(src)}))


class ExcelToolTests(ToolCase):
    def test_read_does_not_ask_permission(self):
        path = self.tempdir / "таблица.xlsx"
        path.write_text("x", encoding="utf-8")
        kara = self.make_kara()
        result = kara.run_tool("excel", {"action": "read", "name": str(path)})
        self.assertIn("A1=1", result)
        self.assertEqual(kara._confirm_log, [], "чтение не требует разрешения")

    def test_write_with_as_copy_copies_file_and_asks_permission(self):
        path = self.tempdir / "таблица.xlsx"
        path.write_text("старое", encoding="utf-8")
        kara = self.make_kara(confirm=True)
        result = kara.run_tool(
            "excel",
            {
                "action": "write",
                "name": str(path),
                "sheet": "Лист1",
                "cells": {"A1": 5},
                "as_copy": True,
            },
        )
        self.assertIn("Записала", result)
        self.assertEqual(len(kara._confirm_log), 1)
        kind, written, sheet, cells = kara._docs.calls[0]
        self.assertEqual(kind, "xlsx_write")
        self.assertNotEqual(Path(written), path, "просили копию — правим копию")
        self.assertIn("(Кара)", Path(written).name)
        self.assertEqual(path.read_text(encoding="utf-8"), "старое", "исходник цел")

    def test_write_defaults_to_same_file_with_backup(self):
        """Решение владельца: пишем в тот же файл, рядом копия для отката."""
        path = self.tempdir / "таблица2.xlsx"
        path.write_text("старое", encoding="utf-8")
        kara = self.make_kara(confirm=True)
        result = kara.run_tool(
            "excel",
            {"action": "write", "name": str(path), "sheet": "Лист1", "cells": {"A1": 5}},
        )
        self.assertIn("отката", result)
        kind, written, sheet, cells = kara._docs.calls[0]
        self.assertEqual(Path(written), path, "по умолчанию пишем тот же файл")
        self.assertTrue(list(self.tempdir.glob("* (бэкап).xlsx")), "нет копии для отката")
        self.assertEqual(cells, {"A1": 5})

    def test_write_without_sheet_for_existing_file_asks_sheet(self):
        path = self.tempdir / "таблица.xlsx"
        path.write_text("x", encoding="utf-8")
        kara = self.make_kara()
        result = kara.run_tool("excel", {"action": "write", "name": str(path), "cells": {"A1": 1}})
        self.assertIn("Уточни имя листа", result)
        self.assertEqual([c[0] for c in kara._docs.calls], ["xlsx_read"])

    def test_write_new_file_creates_in_save_dir(self):
        kara = self.make_kara()
        result = kara.run_tool("excel", {"action": "write", "name": "новая.xlsx", "cells": {"A1": "Товар"}})
        self.assertIn("Записала", result)
        kind, written, sheet, _cells = kara._docs.calls[0]
        self.assertEqual(kind, "xlsx_write")
        self.assertEqual(Path(written).parent, self.tempdir)
        self.assertEqual(sheet, "Sheet1")

    def test_write_without_permission_and_without_cells(self):
        path = self.tempdir / "таблица.xlsx"
        path.write_text("x", encoding="utf-8")
        kara = self.make_kara(confirm=False)
        self.assertIn("не разрешил", kara.run_tool(
            "excel", {"action": "write", "name": str(path), "sheet": "Л", "cells": {"A1": 1}}
        ))
        self.assertEqual(kara._docs.calls, [])
        kara2 = self.make_kara()
        self.assertIn("нужен объект cells", kara2.run_tool("excel", {"action": "write", "name": str(path), "sheet": "Л"}))


class BrowserToolTests(ToolCase):
    def make_browser_kara(self, confirm: bool = True):
        browser = FakeBrowser()
        kara = self.make_kara(confirm=confirm, browser=browser)
        return kara, browser

    def test_open_and_text(self):
        kara, browser = self.make_browser_kara()
        self.assertIn("Открыла", kara.run_tool("browser", {"action": "open", "url": "https://example.com"}))
        self.assertIn("текст страницы", kara.run_tool("browser", {"action": "text"}))
        self.assertEqual(browser.calls[0], ("start", False))
        self.assertEqual(browser.calls[1][0], "open")

    def test_type_without_submit_needs_no_permission(self):
        kara, browser = self.make_browser_kara()
        kara.run_tool("browser", {"action": "type", "selector": "#q", "text": "погода"})
        self.assertEqual(kara._confirm_log, [])
        self.assertEqual(browser.calls[-1], ("type", "#q", "погода", False))

    def test_submit_requires_permission(self):
        kara, browser = self.make_browser_kara(confirm=False)
        result = kara.run_tool("browser", {"action": "submit", "selector": "#go", "text": "x"})
        self.assertIn("не разрешил отправку", result)
        self.assertEqual([c for c in browser.calls if c[0] == "type"], [], "форма не должна отправляться")
        kara2, browser2 = self.make_browser_kara(confirm=True)
        kara2.run_tool("browser", {"action": "submit", "selector": "#go", "text": "x"})
        self.assertEqual(browser2.calls[-1], ("type", "#go", "x", True))
        self.assertEqual(kara2._confirm_log[0][0], "form_submit")

    def test_click_not_found_is_reported(self):
        kara, browser = self.make_browser_kara()
        browser.click = lambda sel: {"ok": False, "reason": "не найдено"}
        self.assertIn("Не нашла элемент", kara.run_tool("browser", {"action": "click", "selector": "#нет"}))

    def test_screenshot_goes_to_model_and_window_note(self):
        kara, browser = self.make_browser_kara()
        result = kara.run_tool("browser", {"action": "screenshot"})
        self.assertIn("Скриншот", result)
        self.assertEqual(len(kara.llm.tool_images), 1, "скриншот должен уйти модели")
        self.assertTrue(kara.llm.tool_images[0], "картинка не пустая")

    def test_tabs_and_unknown_action(self):
        kara, _browser = self.make_browser_kara()
        self.assertIn("example.com", kara.run_tool("browser", {"action": "tabs"}))
        self.assertIn("Не поняла действие", kara.run_tool("browser", {"action": "летать"}))

    def test_missing_selector(self):
        kara, _browser = self.make_browser_kara()
        self.assertIn("Нужен CSS-селектор", kara.run_tool("browser", {"action": "click"}))
        self.assertIn("Нужен адрес", kara.run_tool("browser", {"action": "open"}))

    def test_browser_is_closed_on_shutdown(self):
        """Иначе после выхода Кары остаётся висеть окно Edge с её вкладками."""
        kara, browser = self.make_browser_kara()
        closed = []
        browser.close = lambda: closed.append(True)
        kara._browser = browser
        kara._stop_browser()
        self.assertEqual(closed, [True], "браузер не закрыт")
        self.assertIsNone(kara._browser, "ссылка на браузер не очищена")

    def test_browser_close_error_does_not_break_shutdown(self):
        kara, browser = self.make_browser_kara()

        def boom():
            raise RuntimeError("браузер уже закрыт")

        browser.close = boom
        kara._browser = browser
        kara._stop_browser()  # не должно бросить
        self.assertIsNone(kara._browser)


class LlmToolContractTests(ToolCase):
    def test_new_tools_declared(self):
        names = {t["function"]["name"] for t in llm_mod.TOOLS}
        for expected in ("read_document", "create_document", "edit_document", "excel", "browser"):
            self.assertIn(expected, names, expected)
            self.assertIn(expected, llm_mod.DELEGATED_TOOLS)
        browser = next(t for t in llm_mod.TOOLS if t["function"]["name"] == "browser")
        params = browser["function"]["parameters"]
        self.assertIn("action", params["properties"])
        self.assertEqual(params["required"], ["action"])

    def _call(self, name: str, args: dict):
        return types.SimpleNamespace(
            id="call-1",
            function=types.SimpleNamespace(name=name, arguments=json.dumps(args)),
        )

    def test_delegated_tool_goes_to_handler(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        seen = []
        llm.tool_handler = lambda name, args: seen.append((name, args)) or "готово"
        result = llm._exec_tool(self._call("create_document", {"file_name": "a.docx"}))
        self.assertEqual(result, "готово")
        self.assertEqual(seen[0][0], "create_document")

    def test_without_handler_says_unavailable(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.tool_handler = None
        self.assertIn("недоступна", llm._exec_tool(self._call("browser", {"action": "text"})))

    def test_prompt_mentions_new_tools_and_permissions(self):
        prompt = llm_mod.SYSTEM_PROMPT
        for name in ("read_document", "create_document", "edit_document", "excel", "browser"):
            self.assertIn(name, prompt, name)
        self.assertIn("разрешен", prompt.lower(), "в промпте должно быть про разрешение")

    def test_screenshot_attached_as_message(self):
        """Инструмент просит показать модели картинку — она уходит отдельным сообщением."""
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm._history = [{"role": "system", "content": "s"}]
        llm.tool_images = ["AAAA"]
        llm.memory_provider = None
        llm._save_history = lambda: None
        captured = {}

        class Completions:
            def create(self, **kwargs):
                captured.setdefault("drafts", []).append(kwargs["messages"])
                if len(captured["drafts"]) == 1:
                    call = types.SimpleNamespace(
                        id="c1",
                        function=types.SimpleNamespace(name="browser", arguments='{"action":"screenshot"}'),
                    )
                    message = types.SimpleNamespace(content="", tool_calls=[call])
                else:
                    message = types.SimpleNamespace(content="ответ", tool_calls=[])
                return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])

        llm._client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Completions()))
        llm.tool_handler = lambda name, args: "скриншот сделан"
        answer = llm.ask("покажи страницу")
        self.assertEqual(answer, "ответ")
        second = captured["drafts"][1]
        image_msg = [m for m in second if isinstance(m.get("content"), list)]
        self.assertTrue(image_msg, "картинка должна уйти отдельным сообщением")
        self.assertEqual(image_msg[0]["content"][1]["type"], "image_url")
        self.assertEqual(llm.tool_images, [], "после отправки список очищается")


if __name__ == "__main__":
    unittest.main()
