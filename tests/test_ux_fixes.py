"""Правки по итогам работы владельца с Карой: согласие просьбой, совместные
документы, журнал проблем, современный формат docx, отклик на вложение.

Каждый пункт появился из конкретной жалобы: спрашивали разрешение там, где
пользователь сам попросил; правки уходили в копию, и работать над одним файлом
вместе не получалось; Word показывал «Режим совместимости»; приложенный файл
мог «потеряться» молча; Кара просила журнал отказов, который можно пересказать
позже.
"""

import asyncio
import json
import os
import sys
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import docs  # noqa: E402
from core import main as main_mod  # noqa: E402


class FakeDocs:
    def __init__(self):
        self.calls = []

    def edit_docx(self, src, dst, edits, overwrite=False):
        self.calls.append(("edit_docx", src, dst, edits))
        Path(dst).write_text("правка", encoding="utf-8")
        return dst


class ConsentTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.bridge = types.SimpleNamespace(has_clients=lambda: False)
        kara._loop = None
        kara._confirm_waiters = {}
        kara._user_asked = False
        return kara

    def test_user_request_is_consent_for_writes(self):
        kara = self.make_kara()
        kara._user_asked = True
        for kind in ("file_write", "form_submit"):
            self.assertTrue(kara.request_confirm("Записать файл?", kind), kind)

    def test_self_initiated_action_still_asks(self):
        kara = self.make_kara()
        kara._user_asked = False
        # Окна нет — значит отказано, но попытка спросить была (иначе теряется
        # сама защита: без окна действие выполнять нельзя).
        self.assertFalse(kara.request_confirm("Записать файл?", "file_write"))

    def test_browser_restart_asks_even_on_request(self):
        """Перезапуск Edge закрывает чужие вкладки — об этом стоит спросить."""
        kara = self.make_kara()
        kara._user_asked = True
        self.assertFalse(kara.request_confirm("Перезапустить Edge?", "browser_restart"))


class JointDocumentTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_kara(self, confirm=True):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = types.SimpleNamespace(tool_images=[])
        kara.bridge = types.SimpleNamespace(has_clients=lambda: False)
        kara._loop = None
        kara._user_asked = True
        kara._docs = FakeDocs()
        kara._docs_module = lambda: kara._docs
        kara._notes = []
        kara._note_to_gui = lambda text: kara._notes.append(text)
        kara.request_confirm = lambda text, kind="action", timeout=None: confirm
        from importlib import import_module

        kara._save_dir = lambda: self.tempdir
        kara._search_dirs = lambda: [self.tempdir]
        return kara

    def test_edit_in_place_updates_file_and_keeps_backup(self):
        src = self.tempdir / "Совместная работа.docx"
        src.write_text("исходный текст", encoding="utf-8")
        kara = self.make_kara()
        result = kara.run_tool("edit_document", {"name": str(src), "append": "новая строка"})
        self.assertIn("обновлён на месте", result)
        self.assertEqual(src.read_text(encoding="utf-8"), "правка", "по умолчанию правим тот же файл")
        backups = list(self.tempdir.glob("* (бэкап).docx"))
        self.assertEqual(len(backups), 1, "рядом должна лежать копия для отката")
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "исходный текст")

    def test_edit_with_as_copy_writes_copy(self):
        src = self.tempdir / "Отчёт.docx"
        src.write_text("исходный текст", encoding="utf-8")
        kara = self.make_kara()
        result = kara.run_tool("edit_document", {"name": str(src), "append": "строка", "as_copy": True})
        self.assertIn("в копии", result)
        self.assertEqual(src.read_text(encoding="utf-8"), "исходный текст", "исходник не меняем")
        self.assertTrue(list(self.tempdir.glob("* (Кара).docx")))

    def test_clear_is_passed_to_module(self):
        src = self.tempdir / "Отчёт.docx"
        src.write_text("x", encoding="utf-8")
        kara = self.make_kara()
        kara.run_tool("edit_document", {"name": str(src), "clear": "all", "append": "заново"})
        edits = kara._docs.calls[0][3]
        self.assertEqual(edits[0].get("op"), "clear", "очистка тела документа не передана")
        self.assertEqual(edits[1].get("op"), "append_paragraph")

    def test_edit_without_instructions(self):
        src = self.tempdir / "Отчёт.docx"
        src.write_text("x", encoding="utf-8")
        kara = self.make_kara()
        self.assertIn("что очистить", kara.run_tool("edit_document", {"name": str(src)}))


class TitleDedupTests(unittest.TestCase):
    def test_duplicate_heading_removed(self):
        self.assertEqual(
            main_mod._drop_duplicate_title("# Отчёт\nТело документа", "Отчёт"),
            "Тело документа",
        )
        self.assertEqual(
            main_mod._drop_duplicate_title("Отчёт\nТело", "отчёт"),
            "Тело",
        )

    def test_other_first_line_kept(self):
        text = "Кратко о главном\n# Отчёт\nТело"
        self.assertEqual(main_mod._drop_duplicate_title(text, "Отчёт"), text)

    def test_empty_title_keeps_everything(self):
        self.assertEqual(main_mod._drop_duplicate_title("# Отчёт\nТело", ""), "# Отчёт\nТело")


class ModernDocxTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def _xml(self, path, name):
        with zipfile.ZipFile(path) as z:
            return z.read(name).decode("utf-8")

    def test_created_docx_is_word_2013(self):
        target = self.tempdir / "Современный.docx"
        docs.create_docx(str(target), "Отчёт", [{"type": "paragraph", "text": "тело"}])
        settings = self._xml(target, "word/settings.xml")
        self.assertIn('w:val="15"', settings, "документ остался в режиме совместимости")
        self.assertNotIn('w:val="14"', settings)
        self.assertIn("16.0000", self._xml(target, "docProps/app.xml"))

    def test_edited_docx_is_word_2013(self):
        src = self.tempdir / "Источник.docx"
        docs.create_docx(str(src), "Отчёт", [{"type": "paragraph", "text": "тело"}])
        dst = self.tempdir / "Копия.docx"
        docs.edit_docx(str(src), str(dst), [{"op": "append_paragraph", "text": "добавлено"}])
        self.assertIn('w:val="15"', self._xml(dst, "word/settings.xml"))

    def test_table_has_word_styling(self):
        """Владелец: «таблицы делает по своему усмотрению, пусть пользуется Word»."""
        target = self.tempdir / "Таблица.docx"
        docs.create_docx(
            str(target),
            "Отчёт",
            [{"type": "table", "rows": [["Товар", "Цена"], ["Мышь", 1500]]}],
        )
        xml = self._xml(target, "word/document.xml")
        self.assertIn("<w:tbl>", xml, "таблица не объект Word")
        self.assertIn("w:tblStyle", xml, "у таблицы нет стиля Word")
        self.assertIn("<w:b/>", xml, "строка заголовка не выделена полужирным")
        self.assertIn("tblHeader", xml, "заголовок не повторяется на новых страницах")

    def test_inline_bold_and_italic(self):
        """Word умеет rich-текст: «**важно**» становится полужирным, «*курсив*» — курсивом."""
        target = self.tempdir / "Разметка.docx"
        docs.create_docx(
            str(target),
            "Отчёт",
            [{"type": "paragraph", "text": "Это **важно**, а это *курсив* и счёт 2*3."}],
        )
        xml = self._xml(target, "word/document.xml")
        self.assertIn("<w:b/>", xml, "жирный не применился")
        self.assertIn("<w:i/>", xml, "курсив не применился")
        self.assertNotIn("**", xml, "звёздочки попали в текст")
        text = docs.read_document(str(target))
        self.assertIn("важно", text)
        self.assertIn("курсив", text)
        self.assertIn("2*3", text, "обычная звёздочка не должна съедаться")
        self.assertNotIn("*", text.replace("2*3", ""), "пометки разметки попали в текст")

    def test_clear_text_keeps_tables(self):
        """Владелец просил: очистить текст, таблицы сохранить."""
        src = self.tempdir / "Отчёт с таблицей.docx"
        docs.create_docx(
            str(src),
            "Отчёт",
            [
                {"type": "paragraph", "text": "Старый текст"},
                {"type": "table", "rows": [["Товар", "Цена"], ["Мышь", 1500]]},
            ],
        )
        dst = self.tempdir / "Переписано.docx"
        docs.edit_docx(
            str(src),
            str(dst),
            [{"op": "clear", "what": "text"}, {"op": "append_paragraph", "text": "Новый текст"}],
        )
        xml = self._xml(dst, "word/document.xml")
        self.assertIn("<w:tbl>", xml, "таблица пропала")
        self.assertNotIn("Старый текст", xml, "старый текст остался")
        self.assertIn("Новый текст", xml)

    def test_clear_all_removes_tables_too(self):
        src = self.tempdir / "Отчёт2.docx"
        docs.create_docx(
            str(src),
            "Отчёт",
            [{"type": "table", "rows": [["A", "B"], ["1", "2"]]}],
        )
        dst = self.tempdir / "Пусто.docx"
        docs.edit_docx(str(src), str(dst), [{"op": "clear", "what": "all"}])
        self.assertNotIn("<w:tbl>", self._xml(dst, "word/document.xml"))

    def test_file_limit_is_600_mb(self):
        self.assertEqual(docs.MAX_FILE_BYTES, 600 * 1024 * 1024)

    def test_clear_removes_body(self):
        src = self.tempdir / "Чистка.docx"
        docs.create_docx(str(src), "Старое", [{"type": "paragraph", "text": "первый"}, {"type": "paragraph", "text": "второй"}])
        dst = self.tempdir / "Чистка (новая).docx"
        docs.edit_docx(str(src), str(dst), [{"op": "clear"}, {"op": "append_paragraph", "text": "Заново"}])
        text = docs.read_document(str(dst))
        self.assertIn("Заново", text)
        self.assertNotIn("первый", text, "тело документа не очистилось")


class AttachmentFeedbackTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_attachment_note_is_sent(self):
        bridge = types.SimpleNamespace(sent=[], has_clients=lambda: True)

        async def send(payload):
            bridge.sent.append(payload)

        bridge.send = send
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.bridge = bridge
        kara.llm = types.SimpleNamespace()
        kara._user_asked = False
        kara._known_urls = set()
        kara._shown_urls = set()
        kara._browser = None
        kara._idle = lambda *args, **kwargs: asyncio.sleep(0)

        async def fake_ask(*args, **kwargs):
            return "ответ"

        kara.ask_llm = fake_ask
        doc = self.tempdir / "Вложение.docx"
        doc.write_bytes(b"x" * 2048)

        with mock.patch.object(main_mod, "build_attachments", lambda files: (["текст файла"], [], [])):
            asyncio.run(kara.do_chat({"text": "что в файле?", "files": [str(doc)], "voice": False}))

        notes = [p["text"] for p in bridge.sent if p.get("type") == "chat_note"]
        self.assertTrue(
            any("Приняла вложение" in n and "Вложение.docx" in n for n in notes),
            "нет заметки о принятом вложении: %s" % notes,
        )
        self.assertTrue(any("2 КБ" in n for n in notes), "размер вложения не показан: %s" % notes)


class ProblemJournalTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_failure_is_recorded_in_journal(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.run_tool("browser", {"action": "летать"})  # не должно падать
        from core import paths

        path = paths.resolve("problems.md")
        self.assertTrue(path.exists(), "журнал проблем не создан")
        body = path.read_text(encoding="utf-8")
        self.assertIn("Журнал проблем Кары", body)
        self.assertIn("не сработал", body)

    def test_journal_appends_without_header_duplication(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.note_problem("первый сбой")
        kara.note_problem("второй сбой")
        from core import paths

        body = paths.resolve("problems.md").read_text(encoding="utf-8")
        self.assertEqual(body.count("# Журнал проблем Кары"), 1, "заголовок продублирован")
        self.assertIn("первый сбой", body)
        self.assertIn("второй сбой", body)


class BrowserSessionTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Инструмент browser не должен падать из-за незаведённой переменной.

    В 1.3.2/1.3.3 забыли `self._browser_restart_ok = None` в __init__, и browser
    падал с AttributeError ещё до действия — даже список вкладок получить было
    нельзя. Здесь проверяется и то, что поля есть после __init__, и сам путь
    запуска (перезапуск Edge), и запоминание ответа пользователя.
    """

    class FakeBrowserError(RuntimeError):
        pass

    def setUp(self):
        super().setUp()
        # _rise_own_window() пишет KARA_EDGE_USER_DATA_DIR в os.environ (так и
        # задумано: своё окно Edge работает в профиле Кары). В проверках это
        # утекает наружу: следующий тест видит «явный каталог профиля» и
        # поднимает второй экземпляр вместо честного отказа. Возвращаем как было.
        saved = os.environ.get("KARA_EDGE_USER_DATA_DIR")

        def restore():
            if saved is None:
                os.environ.pop("KARA_EDGE_USER_DATA_DIR", None)
            else:
                os.environ["KARA_EDGE_USER_DATA_DIR"] = saved

        self.addCleanup(restore)

    def make_kara(self):
        """Настоящий __init__, но без звука, моста и модели."""
        with mock.patch.object(main_mod, "Bridge"), mock.patch.object(
            main_mod, "Tts"
        ), mock.patch.object(main_mod, "Llm") as llm_cls, mock.patch.object(
            main_mod, "Mic"
        ):
            llm_cls.return_value = types.SimpleNamespace()
            return main_mod.Kara()

    def test_state_fields_exist_after_init(self):
        kara = self.make_kara()
        for field in ("_browser", "_browser_restart_ok", "_user_asked", "_told_about_fallback"):
            self.assertTrue(hasattr(kara, field), "нет поля %s после __init__" % field)
        self.assertIsNone(kara._browser_restart_ok, "разрешение ещё не спрашивали")

    def test_own_window_is_raised_without_asking(self):
        """Edge занят, CDP недоступен — сразу своё окно, без вопроса (task-88)."""
        kara = self.make_kara()
        tries = []
        asked = []

        class Browser:
            def __init__(self, **kw):
                pass

            def start(self, restart=False):
                tries.append(restart)
                if not restart and len(tries) == 1:
                    raise BrowserSessionTests.FakeBrowserError(
                        "Edge уже запущен, но его CDP-порт недоступен. Нужен перезапуск (restart=True)"
                    )

        kara._browser_classes = lambda: (Browser, self.FakeBrowserError)
        kara.request_confirm = (
            lambda text, kind="action", timeout=None: asked.append(kind) or False
        )
        kara._note_to_gui = lambda text: None

        browser, err = kara._browser_session()
        self.assertIsNotNone(browser, err)
        self.assertEqual(asked, [], "вопрос про перезапуск задавать не нужно")
        self.assertEqual(tries, [False, False], "его Edge не перезапускаем — поднимаем своё окно")
        self.assertIsNone(kara._browser_restart_ok, "не спрашивали — ответ не выдумываем")

    def test_restart_declined_falls_back_to_own_window(self):
        """Явная опция включена, человек отказал — работаем в своём окне, а не падаем."""
        kara = self.make_kara()
        kara.settings["browser_attach_user_edge"] = "on"
        tries = []

        class Browser:
            def __init__(self, **kw):
                pass

            def start(self, restart=False):
                tries.append(restart)
                if not restart and len(tries) == 1:
                    raise BrowserSessionTests.FakeBrowserError(
                        "Edge уже запущен, но его CDP-порт недоступен. Нужен перезапуск (restart=True)"
                    )

        kara._browser_classes = lambda: (Browser, self.FakeBrowserError)
        kara.request_confirm = lambda text, kind="action", timeout=None: False
        kara._note_to_gui = lambda text: None

        browser, err = kara._browser_session()
        self.assertIsNotNone(browser, err)
        self.assertIs(kara._browser_restart_ok, False, "ответ пользователя не запомнен")
        self.assertEqual(tries, [False, False], "перезапуск не делаем, поднимаем своё окно")

    def test_restart_asked_only_once_per_session(self):
        """Опция включена: про перезапуск спрашивают один раз за сессию."""
        kara = self.make_kara()
        kara.settings["browser_attach_user_edge"] = "on"
        asks = []

        class Browser:
            def __init__(self, **kw):
                pass

            def start(self, restart=False):
                if not restart:
                    raise BrowserSessionTests.FakeBrowserError("нужен перезапуск (restart=True)")

        kara._browser_classes = lambda: (Browser, self.FakeBrowserError)
        kara.request_confirm = lambda text, kind="action", timeout=None: asks.append(kind) or True
        kara._note_to_gui = lambda text: None

        browser, err = kara._browser_session()
        self.assertIsNotNone(browser, err)
        self.assertEqual(asks, ["browser_restart"])
        # Второй вызов: ответ уже помнится — вопроса быть не должно.
        kara._browser = None
        kara._browser_session()
        self.assertEqual(asks, ["browser_restart"], "перезапуск спрашивается один раз за сессию")

    def test_browser_failure_is_not_a_crash(self):
        """Любая ошибка модуля браузера превращается в текст, а не в AttributeError."""
        kara = self.make_kara()
        kara._browser_classes = lambda: (_ for _ in ()).throw(ImportError("нет модуля"))
        browser, err = kara._browser_session()
        self.assertIsNone(browser)
        self.assertIn("недоступен", err)


class AgentChannelTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Сообщение агента (другого клиента моста) должно появляться в окне Кары."""

    def make_kara(self, echoed: list):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = types.SimpleNamespace()

        async def send(payload):
            echoed.append(("all", payload))

        async def send_except_current(payload):
            echoed.append(("except", payload))

        async def noop(*args, **kwargs):
            return None

        kara.bridge = types.SimpleNamespace(
            send=send, send_except_current=send_except_current, has_clients=lambda: True
        )
        kara._seen_turn = None
        kara._known_urls = set()
        kara._shown_urls = set()
        kara._idle = lambda *args, **kwargs: asyncio.sleep(0)
        kara.notify_user = noop
        kara._auto_show_answer_links = lambda text: None
        kara.speak = noop
        kara._send = send

        async def fake_ask(*args, **kwargs):
            return "ответ"

        kara.ask_llm = fake_ask
        return kara

    def test_agent_message_is_echoed_without_duplicating_for_sender(self):
        echoed = []
        kara = self.make_kara(echoed)
        with mock.patch.object(main_mod, "build_attachments", lambda files: ([], [], [])):
            asyncio.run(kara.do_chat({"text": "привет от агента", "source": "agent", "voice": False}))
        kinds = [p for where, p in echoed if where == "except"]
        self.assertTrue(kinds, "сообщение агента не показано в окне")
        self.assertEqual(kinds[0]["type"], "chat_user_echo")
        self.assertEqual(kinds[0]["source"], "agent")
        self.assertEqual(kinds[0]["text"], "привет от агента")

    def test_window_message_is_not_echoed(self):
        echoed = []
        kara = self.make_kara(echoed)
        with mock.patch.object(main_mod, "build_attachments", lambda files: ([], [], [])):
            asyncio.run(kara.do_chat({"text": "обычное сообщение", "voice": False}))
        self.assertEqual([p for where, p in echoed if where == "except"], [], "лишний дубль в окне")


class EdgeProcessTests(unittest.TestCase):
    """Edge определяется по своему процессу, а не по WebView2.

    msedgewebview2.exe (виджеты Windows, Teams, Office) висит на машине всегда и
    начинается с «msedge». Из-за него Кара считала, что Edge запущен, требовала
    перезапуск, не могла его закрыть и в итоге отказывалась работать — живая
    проверка 04.11.2026.
    """

    def setUp(self):
        from core import browser

        self.browser = browser

    def _running(self, names):
        with mock.patch.object(self.browser, "_process_names", lambda: set(names)):
            return self.browser.edge_running()

    def test_webview2_is_not_edge(self):
        self.assertFalse(self._running({"msedgewebview2.exe"}))
        self.assertFalse(self._running({"msedgewebview2.exe", "widgets.exe", "explorer.exe"}))

    def test_real_edge_is_edge(self):
        self.assertTrue(self._running({"msedge.exe"}))
        self.assertTrue(self._running({"msedge.exe", "msedgewebview2.exe"}))

    def test_helpers_are_not_edge(self):
        self.assertFalse(self._running({"msedge_proxy.exe"}))
        self.assertFalse(self._running({"microsoftedgeupdate.exe", "msedgeupdate.exe"}))

    def test_other_browsers_are_not_edge(self):
        self.assertFalse(self._running({"chrome.exe", "firefox.exe"}))

    def test_live_machine_state(self):
        """На этой машине проверяем только отсутствие ложного «запущен» из-за WebView2."""
        from core.browser import _process_names

        try:
            names = {n.lower() for n in _process_names()}
        except Exception:
            self.skipTest("не удалось получить список процессов")
        if not any(n.startswith("msedge") and "webview" not in n for n in names):
            self.assertFalse(self.browser.edge_running(), "WebView2 принят за Edge")


class EdgeLaunchTests(unittest.TestCase):
    """Ключи Edge передаются командной строкой БЕЗ кавычек вокруг значения.

    Chromium не снимает кавычки со значения ключа: `--user-data-dir="C:\\...\\User
    Data"` он понимает как путь с кавычками внутри, откатывается на профиль по
    умолчанию, а там отладочный порт (CDP) выключен. Живая проверка 04.11.2026:
    со списком аргументов порт не открывался ни разу, со строкой — за 0.6 с.
    """

    def setUp(self):
        from core import browser

        self.browser = browser

    def test_cmdline_keeps_switch_values_unquoted(self):
        line = self.browser._cmdline(
            [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"--user-data-dir=C:\Users\x\AppData\Local\Microsoft\Edge\User Data",
                "--no-first-run",
            ]
        )
        self.assertTrue(line.startswith('"C:\\Program Files'), line)
        self.assertIn(r"--user-data-dir=C:\Users\x\AppData\Local\Microsoft\Edge\User Data", line)
        self.assertNotIn('"--user-data-dir=', line, "кавычки вокруг значения ломают путь для Chromium")
        self.assertIn("--no-first-run", line)

    def test_empty_args(self):
        self.assertEqual(self.browser._cmdline([]), "")

    def test_launch_passes_string_to_popen(self):
        b = self.browser.Browser(profile="Default", visible=False)
        seen = {}

        class FakeProc:
            def poll(self):
                return None

            def terminate(self):
                pass

        def fake_popen(args, **kwargs):
            seen["args"] = args
            return FakeProc()

        with mock.patch.object(self.browser.subprocess, "Popen", fake_popen), mock.patch.object(
            b, "_wait_port", lambda: True
        ):
            b._launch(self.browser.edge_path() or "msedge.exe")

        self.assertIsInstance(seen["args"], str, "Popen обязан получать строку, а не список")
        self.assertIn("--user-data-dir=", seen["args"])
        self.assertNotIn('"--user-data-dir=', seen["args"])
        self.assertIn("--remote-debugging-port=", seen["args"])


    def test_cdp_connection_disables_keepalive_pings(self):
        """CDP не отвечает на пинги websockets — иначе связь рвётся через 20 с.

        Живая проверка 04.11.2026: Кара поднимала Edge, потом думала над ответом
        дольше 20 с, и соединение умирало с «keepalive ping timeout, no close
        frame received» ещё до первой команды.
        """
        from core import browser

        seen = {}

        class FakeWs:
            def close(self):
                pass

        def fake_connect(url, **kwargs):
            seen["kwargs"] = kwargs
            return FakeWs()

        b = browser.Browser(profile="Default", visible=True)
        with mock.patch.object(browser, "_ws_connect", fake_connect):
            b._open_ws("ws://127.0.0.1:1234/devtools/browser/abc")
        self.assertIn("ping_interval", seen["kwargs"], "пинги не отключены")
        self.assertIsNone(seen["kwargs"]["ping_interval"])
        self.assertIsNone(seen["kwargs"]["max_size"])


class EmptyAnswerTests(unittest.TestCase):
    """Пустой ответ модели не должен превращаться в молчание Кары.

    Живая проверка 04.11.2026: после работы с браузером модель дважды вернула
    ответ в 0 символов, и Кара не сказала ничего — ни в окне, ни вслух.
    """

    def _llm(self):
        from core import llm as llm_mod

        return llm_mod.Llm.__new__(llm_mod.Llm)

    def test_fallback_repeats_last_tool_result(self):
        llm = self._llm()
        draft = [
            {"role": "assistant", "content": None},
            {"role": "tool", "tool_call_id": "1", "content": "Открыла Яндекс: заголовок «Яндекс»"},
        ]
        text = llm._fallback_answer(draft)
        self.assertTrue(text.startswith("Готово"))
        self.assertIn("Яндекс", text)

    def test_fallback_without_tool_results(self):
        llm = self._llm()
        self.assertEqual(llm._fallback_answer([]), "Готово.")
        self.assertEqual(llm._fallback_answer([{"role": "assistant", "content": None}]), "Готово.")

    def test_fallback_truncates_long_result(self):
        llm = self._llm()
        long_text = "слово " * 200
        text = llm._fallback_answer([{"role": "tool", "content": long_text}])
        self.assertLessEqual(len(text), 300, "длинный результат не обрезан")
        self.assertTrue(text.endswith("…"))


class BrowserActionTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Действия браузера без CSS-селекторов: поиск и нажатие по тексту.

    Живая проверка 04.11.2026: Кара не угадала селектор поисковой строки Яндекса
    («поля не нашла»), а для «Заказов» на живом сайте селектор знать невозможно.
    """

    class FakeBrowser:
        def __init__(self):
            self.calls = []
            #: Что вернёт проверка результата: True/False/None (см. _describe_action_change).
            self.changed = None
            self.blank = False

        def open(self, url):
            self.calls.append(("open", url))
            return {"url": url, "title": "Страница", "blank": self.blank}

        def click(self, selector, verify=True):
            self.calls.append(("click", selector))
            if selector == "#missing":
                return {"ok": False, "reason": "Селектор не найден"}
            return {"ok": True, "reason": "Клик выполнен", "changed": self.changed, "where": "страница"}

        def type_text(self, selector, text, submit=False, verify=True):
            self.calls.append(("type", selector, text, submit))
            return {
                "ok": True,
                "reason": "Текст введён",
                "changed": self.changed,
                "where": "страница" if submit else "поле",
            }

        def click_text(self, label, verify=True):
            self.calls.append(("click_text", label))
            if label == "нет такого":
                return {"ok": False, "reason": "не нашла на странице «нет такого»"}
            return {
                "ok": True,
                "reason": "нажала «%s»" % label,
                "changed": self.changed,
                "where": "страница",
            }

        def search(self, query, submit=True, url=""):
            self.calls.append(("search", query, submit, url))
            return {"ok": True, "reason": "запрос «%s» введён (input#text)" % query}

    def make_kara(self, fake):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._browser_session = lambda: (fake, "")
        kara._note_to_gui = lambda text: None
        return kara

    def test_click_text_action(self):
        fake = self.FakeBrowser()
        kara = self.make_kara(fake)
        result = kara.run_tool("browser", {"action": "click_text", "text": "Заказы"})
        self.assertIn("Нажала", result)
        self.assertEqual(fake.calls[0], ("click_text", "Заказы"))

    def test_click_text_not_found_is_explained(self):
        kara = self.make_kara(self.FakeBrowser())
        result = kara.run_tool("browser", {"action": "click_text", "text": "нет такого"})
        self.assertIn("Не получилось нажать", result)

    def test_click_reports_verified_change(self):
        fake = self.FakeBrowser()
        fake.changed = True
        kara = self.make_kara(fake)
        result = kara.run_tool("browser", {"action": "click", "selector": "#send"})
        self.assertIn("страница изменилась", result)

    def test_click_reports_no_change_honestly(self):
        """Поручение владельца 25.11.2026: «нажала» без проверки — больше не успех."""
        fake = self.FakeBrowser()
        fake.changed = False
        kara = self.make_kara(fake)
        result = kara.run_tool("browser", {"action": "click", "selector": "#send"})
        self.assertIn("не сработало", result)
        self.assertIn("look_screen", result)

    def test_click_reports_unknown_verification(self):
        fake = self.FakeBrowser()
        fake.changed = None
        kara = self.make_kara(fake)
        result = kara.run_tool("browser", {"action": "click", "selector": "#send"})
        self.assertIn("Проверить, сработало ли, не удалось", result)

    def test_type_reports_field_change(self):
        fake = self.FakeBrowser()
        fake.changed = True
        kara = self.make_kara(fake)
        result = kara.run_tool(
            "browser", {"action": "type", "selector": "#q", "text": "привет"}
        )
        self.assertIn("поле изменилось", result)

    def test_type_reports_field_unchanged(self):
        fake = self.FakeBrowser()
        fake.changed = False
        kara = self.make_kara(fake)
        result = kara.run_tool(
            "browser", {"action": "type", "selector": "#q", "text": "привет"}
        )
        self.assertIn("поле не изменилось", result)

    def test_open_reports_blank_page(self):
        fake = self.FakeBrowser()
        fake.blank = True
        kara = self.make_kara(fake)
        result = kara.run_tool("browser", {"action": "open", "url": "https://example.com"})
        self.assertIn("осталась пустой", result)

    def test_open_reports_loaded_page(self):
        fake = self.FakeBrowser()
        kara = self.make_kara(fake)
        result = kara.run_tool("browser", {"action": "open", "url": "https://example.com"})
        self.assertIn("Открыла", result)
        self.assertNotIn("пустой", result)

    def test_click_text_without_label(self):
        kara = self.make_kara(self.FakeBrowser())
        self.assertIn("по какому тексту", kara.run_tool("browser", {"action": "click_text"}))

    def test_search_action(self):
        fake = self.FakeBrowser()
        kara = self.make_kara(fake)
        result = kara.run_tool("browser", {"action": "search", "query": "погода Тверь"})
        self.assertIn("Поиск", result)
        self.assertEqual(fake.calls[0], ("search", "погода Тверь", True, ""))

    def test_search_action_passes_url(self):
        fake = self.FakeBrowser()
        kara = self.make_kara(fake)
        kara.run_tool(
            "browser", {"action": "search", "query": "погода", "url": "https://ya.ru"}
        )
        self.assertEqual(fake.calls[0], ("search", "погода", True, "https://ya.ru"))

    def test_search_verifies_page_changed_and_retries(self):
        """Живой прогон 04.11.2026: страница оставалась на месте — поиск не ушёл."""
        from core import browser as browser_mod

        b = browser_mod.Browser(profile="Default", visible=True)
        typed = []

        def fake_find(selector, session):
            return object() if selector in ("input#text", "textarea#text") else None

        def fake_type(selector, text, submit=False, verify=True):
            typed.append(selector)
            return {"ok": True, "reason": "ок"}

        state = {"n": 0}

        def fake_changed(session, before):
            state["n"] += 1
            return state["n"] > 1  # первый селектор не сработал, второй — да

        with mock.patch.object(b, "_ensure_session", lambda: "s"), mock.patch.object(
            b, "_eval_string", lambda expr, session: "https://ya.ru/"
        ), mock.patch.object(b, "_find_node", fake_find), mock.patch.object(
            b, "type_text", fake_type
        ), mock.patch.object(b, "_page_changed", fake_changed):
            result = b.search("погода")
        self.assertTrue(result["ok"], result)
        self.assertEqual(typed, ["input#text", "textarea#text"], "не перебрал селекторы")

    def test_search_without_query(self):
        kara = self.make_kara(self.FakeBrowser())
        self.assertIn("что искать", kara.run_tool("browser", {"action": "search"}))

    def test_module_search_tries_common_selectors(self):
        from core import browser as browser_mod

        b = browser_mod.Browser(profile="Default", visible=True)
        tried = []

        def fake_find(selector, session):
            tried.append(selector)
            return object() if selector == 'input[name="q"]' else None

        typed = {}

        def fake_type(selector, text, submit=False, verify=True):
            typed.update(selector=selector, text=text, submit=submit)
            return {"ok": True, "reason": "ок"}

        with mock.patch.object(b, "_ensure_session", lambda: "s"), mock.patch.object(
            b, "_eval_string", lambda expr, session: "https://x/"
        ), mock.patch.object(b, "_page_changed", lambda session, before: True), mock.patch.object(
            b, "_find_node", fake_find
        ), mock.patch.object(b, "type_text", fake_type):
            result = b.search("погода", submit=True)
        self.assertTrue(result["ok"])
        self.assertEqual(typed["selector"], 'input[name="q"]')
        self.assertEqual(typed["text"], "погода")
        self.assertIn("input#text", tried, "типовые селекторы должны проверяться")

    def test_module_click_text_uses_real_mouse_event(self):
        from core import browser as browser_mod

        b = browser_mod.Browser(profile="Default", visible=True)
        clicks = []
        with mock.patch.object(b, "_ensure_session", lambda: "s"), mock.patch.object(
            b, "_eval_string", lambda expr, session: '{"x": 100, "y": 200, "t": "заказы"}'
        ), mock.patch.object(b, "_dispatch_click", lambda x, y, session: clicks.append((x, y))):
            result = b.click_text("Заказы")
        self.assertTrue(result["ok"])
        self.assertEqual(clicks, [(100, 200)], "клик должен быть настоящим событием мыши")

    def test_module_click_text_reports_missing(self):
        from core import browser as browser_mod

        b = browser_mod.Browser(profile="Default", visible=True)
        with mock.patch.object(b, "_ensure_session", lambda: "s"), mock.patch.object(
            b, "_eval_string", lambda expr, session: ""
        ):
            result = b.click_text("Заказы")
        self.assertFalse(result["ok"])
        self.assertIn("не нашла", result["reason"])


class ToolMarkupLeakTests(unittest.TestCase):
    """Разметка вызова инструмента не должна попадать в ответ пользователю.

    Живая проверка 04.11.2026: Кара «ответила» текстом
    `<invoke name="browser"><parameter name="action">click_text</parameter>…`,
    то есть модель прислала вызов инструмента прямо в content.
    """

    def _llm(self):
        from core import llm as llm_mod

        return llm_mod.Llm.__new__(llm_mod.Llm)

    def test_markup_is_detected(self):
        llm = self._llm()
        for text in (
            '<|DSML|invoke name="browser">',
            '<invoke name="browser">',
            "</invoke>",
            'antml:invoke',
        ):
            self.assertTrue(llm.looks_like_tool_markup(text), text)

    def test_normal_answer_is_not_markup(self):
        llm = self._llm()
        for text in ("", "Я нажала «Заказы».", "Погода в Твери: −3 °C.", "Готово: открыла Яндекс."):
            self.assertFalse(llm.looks_like_tool_markup(text), text)

    def test_markup_stripped_leaves_words(self):
        llm = self._llm()
        cleaned = llm.strip_tool_markup('<|DSML|invoke name="browser"> Готово: открыла Яндекс.')
        self.assertNotIn("DSML", cleaned)
        self.assertIn("открыла Яндекс", cleaned)


class MarkupGuardTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Разметка вызова не должна дойти до пользователя ни при каком пути."""

    MARKUP = '<\n<invoke name="browser">\n<parameter name="action">get_text</parameter>\n</invoke>\n</calls>'

    def _llm_with_answers(self, contents):
        from core import llm as llm_mod

        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        queue = list(contents)

        class FakeMessage:
            def __init__(self, text):
                self.content = text
                self.tool_calls = None

        class FakeClient:
            class chat:  # noqa: N801 — повторяем форму клиента openai
                class completions:  # noqa: N801
                    @staticmethod
                    def create(**kwargs):
                        text = queue.pop(0) if queue else "пусто"
                        return types.SimpleNamespace(
                            choices=[types.SimpleNamespace(message=FakeMessage(text))]
                        )

        llm._client = FakeClient()
        llm._history = [{"role": "system", "content": "промпт"}]
        llm.memory_provider = None
        llm.tool_handler = None
        llm.tool_images = []
        return llm

    def _llm_recording(self, contents):
        """Тот же двойник, но запоминает параметры каждого запроса к модели."""
        from core import llm as llm_mod

        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        queue = list(contents)
        seen = []

        class FakeMessage:
            def __init__(self, text):
                self.content = text
                self.tool_calls = None

        class FakeClient:
            class chat:  # noqa: N801
                class completions:  # noqa: N801
                    @staticmethod
                    def create(**kwargs):
                        seen.append(kwargs)
                        text = queue.pop(0) if queue else "пусто"
                        return types.SimpleNamespace(
                            choices=[types.SimpleNamespace(message=FakeMessage(text))]
                        )

        llm._client = FakeClient()
        llm._history = [{"role": "system", "content": "промпт"}]
        llm.memory_provider = None
        llm.tool_handler = None
        llm.tool_images = []
        return llm, seen

    def test_reask_goes_without_tool_schemas(self):
        """Переспрос идёт БЕЗ схем инструментов.

        Живой случай 28.11.2026: владелец говорил Каре «Кара» и слышал только
        «Готово. Подробности в окне.» — модель дважды отвечала разметкой вызова
        текстом, а переспрос снова шёл со схемами, и она повторяла разметку.
        """
        llm, seen = self._llm_recording([self.MARKUP, "Слышу тебя."])
        answer = llm.ask("Кара")
        self.assertEqual(answer, "Слышу тебя.")
        self.assertIn("tools", seen[0], "первый запрос идёт со схемами инструментов")
        self.assertNotIn("tools", seen[1], "переспрос должен идти без инструментов")

    def test_reask_text_asks_for_words_not_for_a_tool(self):
        """Просьба при переспросе не противоречит запросу без схем."""
        llm, seen = self._llm_recording([self.MARKUP, "Слышу тебя."])
        llm.ask("Кара")
        request = seen[1]["messages"]
        asked = " ".join(str(item.get("content") or "") for item in request)
        self.assertIn("обычным текстом", asked)
        self.assertNotIn("вызови инструмент штатно", asked)

    def test_loop_asks_again_and_falls_back(self):
        """Модель дважды отдала разметку — пользователь увидит осмысленный ответ."""
        llm = self._llm_with_answers([self.MARKUP, self.MARKUP])
        answer = llm.ask("покажи страницу")
        self.assertFalse(llm.looks_like_tool_markup(answer), answer)
        self.assertTrue(answer.strip())

    def test_loop_passes_normal_answer_through(self):
        llm = self._llm_with_answers(["Погода в Твери: −3 °C."])
        self.assertEqual(llm.ask("погода?"), "Погода в Твери: −3 °C.")

    def test_reask_does_not_eat_the_last_turn(self):
        """Переспрос — отдельный запрос, а не пустота.

        Живой случай 17.11.2026: 62 пустых ответа, 60 из них — через 3 мс
        после «переспрашиваю». Переспрос занимал последний виток, цикл
        заканчивался, и ответ оставался пустым.
        """
        from core import llm as llm_mod

        llm = self._llm_with_answers([self.MARKUP, "Слышу тебя, вот ответ."])
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            answer = llm.ask("как дела?")
        self.assertEqual(answer, "Слышу тебя, вот ответ.")
        self.assertTrue(answer.strip(), "переспрос не должен оставлять Кару без ответа")

    def test_last_turn_without_answer_is_not_silence(self):
        """Даже пустой ответ модели не превращается в тишину."""
        llm = self._llm_with_answers(["", ""])
        answer = llm.ask("что там?")
        self.assertTrue(answer.strip(), "пустота не должна уходить пользователю")

    def test_answer_guard_never_returns_empty(self):
        """Пустой ответ ядро отдаёт честной фразой, а не молчанием."""
        from core import llm as llm_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = llm_mod.Llm.__new__(llm_mod.Llm)
        kara._problems = []
        kara.note_problem = lambda what, detail="": kara._problems.append(what)
        for empty in ("", "   ", None):
            with self.subTest(empty=empty):
                cleaned = kara._clean_answer(empty)
                self.assertTrue(cleaned.strip(), "пустота не должна уходить пользователю")
        self.assertTrue(kara._problems, "случай должен быть виден в журнале проблем")

    def test_answer_guard_in_core(self):
        """Защита на выходе ядра: даже если что-то просочилось — не покажем."""
        from core import llm as llm_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = llm_mod.Llm.__new__(llm_mod.Llm)
        kara._problems = []
        kara.note_problem = lambda what, detail="": kara._problems.append(what)
        cleaned = kara._clean_answer(self.MARKUP)
        self.assertFalse(llm_mod.Llm.looks_like_tool_markup(kara.llm, cleaned), cleaned)
        self.assertTrue(cleaned.strip(), "нельзя отдать пустоту вместо ответа")
        self.assertTrue(kara._problems, "сбой не попал в журнал проблем")

    def test_answer_guard_keeps_normal_text(self):
        from core import llm as llm_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = llm_mod.Llm.__new__(llm_mod.Llm)
        kara.note_problem = lambda what, detail="": None
        self.assertEqual(kara._clean_answer("Готово: открыла Яндекс."), "Готово: открыла Яндекс.")


    def test_module_search_opens_url_first(self):
        """«Поищи в Яндексе» — сначала открыть Яндекс, потом искать поле."""
        from core import browser as browser_mod

        b = browser_mod.Browser(profile="Default", visible=True)
        opened = []

        def fake_open(url):
            opened.append(url)
            return {"url": url, "title": "Яндекс"}

        with mock.patch.object(b, "open", fake_open), mock.patch.object(
            b, "_ensure_session", lambda: "s"
        ), mock.patch.object(b, "_eval_string", lambda expr, session: "https://ya.ru/"), mock.patch.object(
            b, "_page_changed", lambda session, before: True
        ), mock.patch.object(b, "_find_node", lambda sel, s: object()), mock.patch.object(
            b, "type_text", lambda sel, text, submit=False, verify=True: {"ok": True, "reason": "ок"}
        ):
            result = b.search("погода Тверь", url="https://ya.ru")
        self.assertTrue(result["ok"])
        self.assertEqual(opened, ["https://ya.ru"], "адрес не открыт перед поиском")

    def test_module_search_opens_yandex_results_on_blank_page(self):
        """Жалоба 22.11.2026: окно Кары поднимается с about:blank, поиск уходил в пустоту.

        Открываем сразу ВЫДАЧУ, а не стартовую страницу: на живом Edge 22.11.2026
        поле поиска на стартовой Яндекса не нашлось (подсказки в отдельном фрейме),
        и поиск снова уходил в никуда.
        """
        from core import browser as browser_mod

        opened = []
        locations = ["about:blank"]

        def fake_open(address):
            opened.append(address)
            return {"url": address, "title": "Погода в Твери — Яндекс"}

        def fake_eval(expression, session=None):
            return locations.pop(0) if locations else "about:blank"

        b = browser_mod.Browser(profile="Default", visible=True)
        with mock.patch.object(b, "open", fake_open), mock.patch.object(
            b, "_ensure_session", lambda: "s"
        ), mock.patch.object(b, "_eval_string", fake_eval):
            result = b.search("погода Тверь")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(opened), 1, "выдача не открыта")
        self.assertIn("yandex.ru/search", opened[0], "открыт не Яндекс")
        self.assertIn("%D0%BF%D0%BE%D0%B3%D0%BE%D0%B4%D0%B0", opened[0], "запрос не попал в адрес выдачи")
        self.assertIn("открыт", result["reason"])

    def test_search_url_encodes_query(self):
        from core import browser as browser_mod

        address = browser_mod._search_url("погода Тверь")
        self.assertIn("yandex.ru/search", address)
        self.assertIn("%D0%BF%D0%BE%D0%B3%D0%BE%D0%B4%D0%B0", address)
        self.assertNotIn(" ", address, "пробел должен быть закодирован")

    def test_captcha_page_recognised(self):
        """Проверка «не робот» вместо выдачи — окно не пустое, но искать негде."""
        from core import browser as browser_mod

        self.assertTrue(
            browser_mod._captcha_page(
                {"url": "https://yandex.ru/showcaptcha?cc=1", "title": "Вы не робот?"}
            )
        )
        self.assertTrue(
            browser_mod._captcha_page({"url": "https://yandex.ru/checkcaptcha", "title": ""})
        )
        self.assertFalse(
            browser_mod._captcha_page(
                {"url": "https://yandex.ru/search/?text=x", "title": "Погода в Твери"}
            )
        )

    def test_module_search_reports_captcha_instead_of_empty_page(self):
        """Капча: поиск честно не выдаёт себя за результат и зовёт web_search."""
        from core import browser as browser_mod

        b = browser_mod.Browser(profile="Default", visible=True)
        with mock.patch.object(
            b,
            "open",
            lambda address: {"url": "https://yandex.ru/showcaptcha?cc=1", "title": "Вы не робот?"},
        ), mock.patch.object(b, "_ensure_session", lambda: "s"), mock.patch.object(
            b, "_eval_string", lambda expr, session=None: "about:blank"
        ):
            result = b.search("погода Тверь")
        self.assertFalse(result["ok"], "капчу нельзя выдавать за успешный поиск")
        self.assertIn("web_search", result["reason"], "модель не знает, чем искать")

    def test_search_on_yandex_start_page_opens_results(self):
        """Модель передала url=ya.ru — поля там нет, открываем сразу выдачу."""
        from core import browser as browser_mod

        opened = []

        def fake_open(address):
            opened.append(address)
            return {"url": address, "title": "Выдача"}

        b = browser_mod.Browser(profile="Default", visible=True)
        with mock.patch.object(b, "open", fake_open), mock.patch.object(
            b, "_ensure_session", lambda: "s"
        ), mock.patch.object(
            b, "_eval_string", lambda expr, session=None: "https://ya.ru/"
        ), mock.patch.object(b, "_find_node", lambda sel, s: None):
            result = b.search("погода Тверь", url="https://ya.ru/")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(opened), 2, "должны открыть сайт и затем выдачу")
        self.assertIn("yandex.ru/search", opened[1], "выдача не открыта")

    def test_module_search_keeps_open_page(self):
        """На реальной странице поиск идёт на ней, а не уводит в Яндекс."""
        from core import browser as browser_mod

        opened = []
        b = browser_mod.Browser(profile="Default", visible=True)
        with mock.patch.object(b, "open", lambda address: opened.append(address)), mock.patch.object(
            b, "_ensure_session", lambda: "s"
        ), mock.patch.object(
            b, "_eval_string", lambda expr, session=None: "https://avito.ru/"
        ), mock.patch.object(
            b, "_page_changed", lambda session, before: True
        ), mock.patch.object(b, "_find_node", lambda sel, s: object()), mock.patch.object(
            b, "type_text", lambda sel, text, submit=False, verify=True: {"ok": True, "reason": "ок"}
        ):
            result = b.search("погода")
        self.assertTrue(result["ok"], result)
        self.assertEqual(opened, [], "нельзя уводить со страницы владельца")

    def test_blank_page_helper(self):
        from core import browser as browser_mod

        self.assertTrue(browser_mod._blank_page(""))
        self.assertTrue(browser_mod._blank_page("about:blank"))
        self.assertTrue(browser_mod._blank_page("edge://newtab"))
        self.assertFalse(browser_mod._blank_page("https://ya.ru/"))
        self.assertFalse(browser_mod._blank_page("https://avito.ru/"))

    def test_module_search_reports_which_page_it_looked_at(self):
        from core import browser as browser_mod

        b = browser_mod.Browser(profile="Default", visible=True)
        with mock.patch.object(b, "_ensure_session", lambda: "s"), mock.patch.object(
            b, "_eval_string", lambda expr, session: "https://avtodok.ru/"
        ), mock.patch.object(
            b, "_find_node", lambda sel, s: None
        ), mock.patch.object(b, "_page_hint", lambda s: "Автодок"), mock.patch.object(
            b, "_page_url", lambda s: "https://avtodok.ru/"
        ):
            result = b.search("погода")
        self.assertFalse(result["ok"])
        self.assertIn("Автодок", result["reason"], "не ясно, на какой странице искали")


class BridgeSanitizerTests(unittest.TestCase):
    """Мост — последний рубеж: разметка вызова не уходит клиенту ни при каком пути."""

    def setUp(self):
        from core import bridge

        self.bridge = bridge

    def test_markup_replaced_in_answer(self):
        payload = {"type": "chat_assistant", "text": "<invoke name=browser><parameter name=action>x</parameter></invoke>"}
        self.assertEqual(self.bridge._clean_outgoing(payload)["text"], "Готово.")

    def test_normal_answer_untouched(self):
        payload = {"type": "chat_assistant", "text": "Готово: открыла Яндекс."}
        self.assertIs(self.bridge._clean_outgoing(payload), payload)

    def test_other_types_untouched(self):
        payload = {"type": "chat_note", "text": "<invoke name=browser>"}
        self.assertIs(self.bridge._clean_outgoing(payload), payload)

    def test_non_dict_untouched(self):
        self.assertEqual(self.bridge._clean_outgoing("строка"), "строка")


class FileSearchTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """read_document: полный путь и вложенные папки.

    Живая проверка 04.11.2026: файл «Документы\\Личное\\Иванова_ТН_Портфолио_на_1л.docx»
    по имени не находился — поиск смотрел только корень известных папок.
    """

    def make_kara(self, root):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._search_dirs = lambda: [root]
        return kara

    def test_finds_file_in_nested_folder(self):
        deep = self.tempdir / "Личное"
        deep.mkdir()
        target = deep / "Иванова_ТН_Портфолио_на_1л.docx"
        target.write_text("x", encoding="utf-8")
        kara = self.make_kara(self.tempdir)
        path, err = kara._resolve_file("Иванова_ТН_Портфолио_на_1л.docx", {".docx"})
        self.assertIsNotNone(path, err)
        self.assertEqual(Path(path).name, target.name)

    def test_full_path_works(self):
        target = self.tempdir / "Отчёт.docx"
        target.write_text("x", encoding="utf-8")
        kara = self.make_kara(self.tempdir)
        path, err = kara._resolve_file(str(target), {".docx"})
        self.assertIsNotNone(path, err)

    def test_russian_folder_name_is_understood(self):
        """Кара: «полный путь с «Документы» не сработал — папка называется иначе»."""
        docs = self.tempdir / "Documents" / "Личное"
        docs.mkdir(parents=True)
        target = docs / "файл.docx"
        target.write_text("x", encoding="utf-8")
        kara = self.make_kara(self.tempdir)
        with mock.patch.object(main_mod.Path, "home", staticmethod(lambda: self.tempdir)):
            path, err = kara._resolve_file("Документы\\Личное\\файл.docx", {".docx"})
        self.assertIsNotNone(path, err)
        self.assertEqual(Path(path).name, "файл.docx")

    def test_unknown_russian_folder_falls_back_to_name_search(self):
        # «Загрузки» — русское название, реальная папка Downloads: путь должен
        # превратиться в неё, а не искаться как файл с таким именем.
        target = self.tempdir / "Downloads" / "отчёт.pdf"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"%PDF-1.4")
        kara = self.make_kara(self.tempdir)
        with mock.patch.object(main_mod.Path, "home", staticmethod(lambda: self.tempdir)):
            path, err = kara._resolve_file("Загрузки\\отчёт.pdf", {".pdf"})
        self.assertIsNotNone(path, err)
        self.assertEqual(Path(path).name, "отчёт.pdf")

    def test_not_found_asks_for_full_path(self):
        kara = self.make_kara(self.tempdir)
        path, err = kara._resolve_file("нет_такого_файла.docx", {".docx"})
        self.assertIsNone(path)
        self.assertIn("полный путь", err, err)
        self.assertIn("вложенные", err, err)

    def test_depth_is_bounded(self):
        """Глубже SEARCH_DEPTH не заглядываем: поиск должен быть предсказуемым."""
        deep = self.tempdir
        for i in range(main_mod.Kara.SEARCH_DEPTH + 2):
            deep = deep / ("d%d" % i)
        deep.mkdir(parents=True)
        (deep / "уже_слишком_глубоко.docx").write_text("x", encoding="utf-8")
        kara = self.make_kara(self.tempdir)
        path, _ = kara._resolve_file("уже_слишком_глубоко.docx", {".docx"})
        self.assertIsNone(path, "поиск ушёл глубже разрешённого")


class ClipboardFilesTests(unittest.TestCase):
    """F8 с файлом в буфере: раньше не приходило ничего."""

    def test_parses_file_list(self):
        from core import vision

        with mock.patch.object(vision.subprocess, "run") as run, mock.patch.object(
            vision.os.path, "isfile", lambda p: p.endswith(".docx")
        ):
            run.return_value = types.SimpleNamespace(
                returncode=0, stdout="C:\\Docs\\отчёт.docx\nC:\\Docs\\нет.txt\n"
            )
            files = vision.clipboard_files()
        self.assertEqual(files, ["C:\\Docs\\отчёт.docx"])

    def test_silent_when_nothing_copied(self):
        from core import vision

        with mock.patch.object(vision.subprocess, "run") as run:
            run.return_value = types.SimpleNamespace(returncode=0, stdout="")
            self.assertEqual(vision.clipboard_files(), [])

    def test_powershell_error_is_not_a_crash(self):
        from core import vision

        with mock.patch.object(vision.subprocess, "run") as run:
            run.side_effect = OSError("нет powershell")
            self.assertEqual(vision.clipboard_files(), [])

    def test_limit_is_eight_files(self):
        from core import vision

        lines = "\n".join("C:\\f%d.docx" % i for i in range(20))
        with mock.patch.object(vision.subprocess, "run") as run, mock.patch.object(
            vision.os.path, "isfile", lambda p: True
        ):
            run.return_value = types.SimpleNamespace(returncode=0, stdout=lines)
            self.assertEqual(len(vision.clipboard_files()), 8)


if __name__ == "__main__":
    unittest.main()
