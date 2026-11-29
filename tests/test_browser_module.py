"""Тесты core/browser.py (Edge по CDP). Только stdlib unittest, без реального Edge.

Герметичность: поднимается локальный фейковый CDP-сервер на
`websockets.sync.server` (WebSocket + HTTP /json/version на том же порту через
process_request). Настоящий msedge.exe НЕ запускается: subprocess, edge_path,
edge_running и user_data_dir подменены.

Проверяется: запуск/подключение, open/text/html/click/type_text/screenshot/
print_to_pdf/tabs/close, таймауты, запрет опасных схем, отсутствие произвольного
JS в публичном API, отсутствие содержимого страниц в логах и сборка флагов
командной строки.
"""

import base64
import inspect
import json
import os
import socket
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from websockets.datastructures import Headers
from websockets.http11 import Response
from websockets.sync.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (уводит KARA_DATA_DIR до импорта core)

from core import browser  # noqa: E402

FAKE_TEXT = "Видимый текст страницы: привет"
FAKE_HTML = "<html><body><h1>Привет</h1></body></html>"
FAKE_TITLE = "Фейковая страница"
FAKE_URL = "https://example.com/"
SECRET = "ПАРОЛЬ-123"

# 1x1 PNG и минимальный валидный по сигнатуре PDF.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"

QUAD = [10, 20, 110, 20, 110, 60, 10, 60]
ALLOWED_EXPRESSIONS = (
    browser._JS_TEXT,
    browser._JS_HTML,
    browser._JS_READY,
    browser._JS_TITLE,
    browser._JS_LOCATION,
    browser._JS_PAGE_STATE,
)


def _allowed_expression(expression):
    """Внутреннее ли выражение: константа или шаблон с подставленным аргументом.

    Шаблоны _JS_FIELD_VALUE и _JS_CLICK_TEXT подставляются с данными, поэтому
    точного равенства константе нет — сверяем начало и конец (аргумент внутри).
    """
    if expression in ALLOWED_EXPRESSIONS:
        return True
    prefix, suffix = browser._JS_FIELD_VALUE.split("__SELECTOR__")
    if expression.startswith(prefix) and expression.endswith(suffix):
        return True
    prefix, suffix = browser._JS_CLICK_TEXT.split("__TEXT__")
    return expression.startswith(prefix) and expression.endswith(suffix)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class FakeCDP:
    """Мини-сервер CDP: HTTP /json/version и WebSocket с нужными методами."""

    def __init__(self, hang=(), fail=(), fail_once=()):
        self.port = free_port()
        self.calls = []
        self.hang = set(hang)
        self.fail = set(fail)
        self.fail_once = set(fail_once)
        self.handshakes = 0
        self.closed_targets = []
        self.browser_closed = threading.Event()
        self.html_value = FAKE_HTML
        self.unknown_expressions = []
        #: Состояние страницы и значение поля — их читает проверка результата
        #: действия (core/browser.py: _page_state/_field_value).
        self.page_state = [FAKE_URL, FAKE_TITLE, FAKE_TEXT]
        self.field_value = ""
        #: Куда «найдётся» элемент при клике по тексту и признак «не нашла».
        self.click_text_point = {"x": 30, "y": 20, "t": "заказы"}
        self.click_text_missing = False
        #: Хук: что делает страница в ответ на действие (клик, ввод). None —
        #: страница не реагирует, и проверка обязана честно сказать «не изменилась».
        self.on_action = None
        self._targets = {}
        self._counter = 0
        self._session_counter = 0
        self._lock = threading.Lock()
        self._server = serve(
            self._handler,
            "127.0.0.1",
            self.port,
            process_request=self._http,
            max_size=None,
        )
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-cdp", daemon=True)

    # --- жизненный цикл -----------------------------------------------------

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        try:
            self._server.shutdown()
        except Exception:
            pass
        self._thread.join(3.0)

    # --- HTTP на том же порту ----------------------------------------------

    def _http(self, connection, request):
        if request.path.startswith("/devtools/"):
            # Считаем рукопожатие здесь: к моменту возврата connect() оно уже было.
            self.handshakes += 1
            return None
        if request.path.startswith("/json/version"):
            body = json.dumps(
                {
                    "Browser": "Edg/156.0.0.0",
                    "webSocketDebuggerUrl": "ws://127.0.0.1:%d/devtools/browser/FAKE" % self.port,
                }
            ).encode("utf-8")
            return Response(
                200,
                "OK",
                Headers({"Content-Type": "application/json", "Content-Length": str(len(body))}),
                body,
            )
        if request.path.startswith("/json/list"):
            body = json.dumps(self._target_list()).encode("utf-8")
            return Response(
                200,
                "OK",
                Headers({"Content-Type": "application/json", "Content-Length": str(len(body))}),
                body,
            )
        return None

    def _target_list(self):
        with self._lock:
            return [
                {
                    "id": target_id,
                    "type": "page",
                    "title": info["title"],
                    "url": info["url"],
                }
                for target_id, info in self._targets.items()
            ]

    # --- WebSocket ----------------------------------------------------------

    def _handler(self, connection):
        try:
            for raw in connection:
                message = json.loads(raw)
                method = message.get("method")
                params = message.get("params") or {}
                session = message.get("sessionId")
                self.calls.append((method, params, session))
                if method in self.hang:
                    continue  # молчим: клиент обязан выйти по таймауту
                if method in self.fail or method in self.fail_once:
                    self.fail_once.discard(method)
                    connection.send(
                        json.dumps(
                            {
                                "id": message.get("id"),
                                "error": {"code": -32000, "message": "фейковая ошибка CDP"},
                            }
                        )
                    )
                    continue
                reply = {"id": message.get("id"), "result": self._result(method, params)}
                if session:
                    reply["sessionId"] = session
                connection.send(json.dumps(reply))
        except Exception:
            pass

    def _result(self, method, params):
        if method == "Target.createTarget":
            with self._lock:
                self._counter += 1
                target_id = "T%d" % self._counter
                self._targets[target_id] = {
                    "title": "Новая вкладка",
                    "url": params.get("url") or "about:blank",
                }
            return {"targetId": target_id}
        if method == "Target.attachToTarget":
            self._session_counter += 1
            return {"sessionId": "session-%d" % self._session_counter}
        if method == "Target.getTargets":
            return {"targetInfos": [
                {
                    "targetId": info["id"],
                    "type": "page",
                    "title": info["title"],
                    "url": info["url"],
                }
                for info in self._target_list()
            ]}
        if method == "Target.closeTarget":
            target_id = params.get("targetId")
            self.closed_targets.append(target_id)
            with self._lock:
                self._targets.pop(target_id, None)
            return {"success": True}
        if method == "Browser.close":
            self.browser_closed.set()
            return {}
        if method in (
            "Page.enable",
            "DOM.enable",
            "Runtime.enable",
            "DOM.scrollIntoViewIfNeeded",
            "DOM.focus",
            "Page.setDocumentContent",
        ):
            return {}
        if method in (
            "Input.insertText",
            "Input.dispatchKeyEvent",
            "Input.dispatchMouseEvent",
        ):
            # Действие доходит до страницы: у проверок есть шанс заметить отклик.
            if self.on_action is not None:
                self.on_action()
            return {}
        if method == "Page.navigate":
            with self._lock:
                for info in self._targets.values():
                    info["url"] = params.get("url") or info["url"]
                    info["title"] = FAKE_TITLE
            return {"frameId": "F1"}
        if method == "Runtime.evaluate":
            return {"result": {"type": "string", "value": self._value(params.get("expression"))}}
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        if method == "DOM.querySelector":
            return {"nodeId": 0 if params.get("selector") == "#missing" else 5}
        if method == "DOM.getContentQuads":
            return {"quads": [QUAD]}
        if method == "DOM.getBoxModel":
            return {"model": {"content": QUAD}}
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(PNG_BYTES).decode("ascii")}
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "F1"}}}
        if method == "Page.printToPDF":
            return {"data": base64.b64encode(PDF_BYTES).decode("ascii")}
        return {}

    def _value(self, expression):
        if expression == browser._JS_TEXT:
            return FAKE_TEXT
        if expression == browser._JS_HTML:
            return self.html_value
        if expression == browser._JS_READY:
            return "complete"
        if expression == browser._JS_TITLE:
            return FAKE_TITLE
        if expression == browser._JS_LOCATION:
            return FAKE_URL
        if expression == browser._JS_PAGE_STATE:
            return json.dumps(
                {
                    "u": self.page_state[0],
                    "t": self.page_state[1],
                    "x": self.page_state[2],
                },
                ensure_ascii=False,
            )
        prefix, suffix = browser._JS_CLICK_TEXT.split("__TEXT__")
        if expression.startswith(prefix) and expression.endswith(suffix):
            if self.click_text_missing:
                return ""
            return json.dumps(self.click_text_point, ensure_ascii=False)
        if _allowed_expression(expression):
            # Шаблон значения поля: селектор уже подставлен вызывающим.
            return json.dumps(self.field_value, ensure_ascii=False)
        self.unknown_expressions.append(expression)
        return ""
    # --- удобства для проверок ---------------------------------------------

    def methods(self):
        return [method for method, _params, _session in list(self.calls)]

    def calls_of(self, method):
        return [
            (params, session)
            for called, params, session in list(self.calls)
            if called == method
        ]

    def last(self, method):
        found = self.calls_of(method)
        return found[-1] if found else None


class FakeProcess:
    def __init__(self, args):
        self.args = list(args)
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = 0


def _as_args(call):
    """Аргументы вызова Popen: строкой (так мы запускаем Edge) или списком.

    Edge запускается КОМАНДНОЙ СТРОКОЙ, а не списком: Chromium не снимает кавычки
    со значения ключа, и `--user-data-dir="C:\\...\\User Data"` ломает путь, из-за
    чего отладочный порт не открывается (живая проверка 04.11.2026).
    """
    if isinstance(call, str):
        return [part.strip('"') for part in call.split()]
    return list(call)


class FakeSubprocess:
    """Замена модуля subprocess: ни один процесс не запускается."""

    def __init__(self):
        self.DEVNULL = -3
        self.SubprocessError = subprocess.SubprocessError
        self.popen_calls = []
        self.run_calls = []
        self.processes = []

    def Popen(self, args, **kwargs):
        process = FakeProcess(args)
        self.popen_calls.append(_as_args(args))
        self.processes.append(process)
        return process

    def run(self, args, **kwargs):
        self.run_calls.append(list(args))
        return types.SimpleNamespace(returncode=0)


class BrowserTestBase(_kara_testbase.KaraTestCase):
    """Фейковый CDP + подменённый запуск Edge. Настоящий Edge не трогается."""

    timeout = 3.0

    def setUp(self):
        super().setUp()
        self.fake = FakeCDP().start()
        self.addCleanup(self.fake.stop)
        self.subprocess = FakeSubprocess()
        self.profile_root = self.tmp / "edge-user-data"
        for target, value in (
            ("edge_path", lambda: r"C:\fake\msedge.exe"),
            ("edge_running", lambda: False),
            ("user_data_dir", lambda: str(self.profile_root)),
            ("_free_port", lambda: self.fake.port),
            ("subprocess", self.subprocess),
        ):
            patcher = mock.patch.object(browser, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.browser = browser.Browser(port=self.fake.port, timeout=self.timeout)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.browser.close()
        except Exception:
            pass

    def start(self):
        self.browser.start()
        return self.browser


class StartAndCloseTests(BrowserTestBase, unittest.TestCase):
    def test_start_launches_edge_and_opens_cdp(self):
        self.start()
        self.assertEqual(len(self.subprocess.popen_calls), 1)
        args = self.subprocess.popen_calls[0]
        self.assertEqual(args[0], r"C:\fake\msedge.exe")
        self.assertIn("--remote-debugging-port=%d" % self.fake.port, args)
        self.assertIn("--user-data-dir=%s" % self.profile_root, args)
        self.assertIn("--profile-directory=Default", args)
        self.assertIn("--no-first-run", args)
        self.assertIn("--no-default-browser-check", args)
        self.assertNotIn("--headless=new", args, "видимое окно не должно быть headless")
        self.assertEqual(self.fake.handshakes, 1)
        self.assertTrue(self.browser._started_by_us)

    def test_second_start_is_noop(self):
        self.start()
        self.browser.start()
        self.assertEqual(len(self.subprocess.popen_calls), 1)
        self.assertEqual(self.fake.handshakes, 1)

    def test_start_raises_when_edge_is_not_installed(self):
        with mock.patch.object(browser, "edge_path", lambda: None):
            with self.assertRaises(browser.BrowserError):
                browser.Browser(port=self.fake.port, timeout=1.0).start()
        self.assertEqual(self.subprocess.popen_calls, [])

    def test_start_does_not_touch_running_edge_without_restart(self):
        # Порт, на котором никто не отвечает: Edge пользователя уже запущен,
        # но CDP у него нет — модуль обязан отказаться, а не убивать окна.
        quiet = browser.Browser(port=free_port(), timeout=1.0)
        with mock.patch.object(browser, "edge_running", lambda: True):
            with self.assertRaises(browser.BrowserError) as caught:
                quiet.start()
        self.assertIn("restart=True", str(caught.exception))
        self.assertEqual(self.subprocess.popen_calls, [])
        # Опрос процессов (Get-CimInstance) — только ЧТЕНИЕ: он ищет порт нашего
        # окна по каталогу профиля. Запрещено другое — убивать чужие окна.
        kills = [
            call
            for call in self.subprocess.run_calls
            if "taskkill" in " ".join(str(part) for part in call)
        ]
        self.assertEqual(kills, [], "посторонние процессы не убиваем")

    def test_start_attaches_to_running_cdp_without_killing(self):
        with mock.patch.object(browser, "edge_running", lambda: True):
            self.start()
        self.assertEqual(self.subprocess.popen_calls, [], "не запускаем второй Edge")
        self.assertFalse(self.browser._started_by_us)
        self.assertEqual(self.browser.open(FAKE_URL)["title"], FAKE_TITLE)

    def test_headless_launches_isolated_instance_beside_running_edge(self):
        headless_dir = str(self.tmp / "headless-profile")
        with mock.patch.object(browser, "headless_data_dir", lambda: headless_dir), \
                mock.patch.object(browser, "edge_running", lambda: True), \
                mock.patch.object(browser, "_free_port", lambda: self.fake.port):
            quiet = browser.Browser(port=0, visible=False, timeout=self.timeout)
            self.addCleanup(quiet.close)
            quiet.start()
        args = self.subprocess.popen_calls[-1]
        self.assertIn("--headless=new", args)
        self.assertIn("--user-data-dir=%s" % headless_dir, args)
        self.assertNotIn(
            "--user-data-dir=%s" % self.profile_root,
            args,
            "headless-экземпляр залез в профиль владельца",
        )
        self.assertTrue(quiet._started_by_us)
        self.assertEqual(quiet.open(FAKE_URL)["title"], FAKE_TITLE)

    def test_explicit_profile_allows_own_instance_beside_running_edge(self):
        explicit = str(self.tmp / "explicit-profile")
        with mock.patch.object(browser, "edge_running", lambda: True), \
                mock.patch.object(browser, "user_data_dir", lambda: explicit), \
                mock.patch.object(browser, "_free_port", lambda: self.fake.port), \
                mock.patch.dict(os.environ, {"KARA_EDGE_USER_DATA_DIR": explicit}):
            own = browser.Browser(port=0, visible=True, timeout=self.timeout)
            self.addCleanup(own.close)
            own.start()
        args = self.subprocess.popen_calls[-1]
        self.assertIn("--user-data-dir=%s" % explicit, args)
        self.assertNotIn("--headless=new", args)
        self.assertEqual(own.open(FAKE_URL)["title"], FAKE_TITLE)

    def test_start_restart_closes_running_edge_then_launches(self):
        state = {"running": True}
        fake_runs = self.subprocess.run_calls

        def run(args, **kwargs):
            fake_runs.append(list(args))
            state["running"] = False  # Edge закрылся после первого taskkill
            return types.SimpleNamespace(returncode=0)

        self.subprocess.run = run
        with mock.patch.object(browser, "edge_running", lambda: state["running"]):
            self.browser.start(restart=True)
        self.assertTrue(fake_runs, "taskkill не вызван")
        self.assertEqual(fake_runs[0][:3], ["taskkill", "/IM", "msedge.exe"])
        self.assertEqual(len(self.subprocess.popen_calls), 1)

    def test_start_reports_when_port_never_opens(self):
        with mock.patch.object(browser.Browser, "_http_json", lambda *a, **k: None):
            with self.assertRaises(browser.BrowserError) as caught:
                browser.Browser(port=self.fake.port, timeout=0.3).start()
        self.assertIn("CDP-порт", str(caught.exception))
        self.assertTrue(self.subprocess.processes[0].terminated, "процесс не погашен")

    def test_close_of_our_own_instance_uses_browser_close(self):
        self.start()
        self.browser.close()
        self.assertTrue(self.fake.browser_closed.is_set(), "свой Edge не закрыт")

    def test_close_of_attached_browser_closes_only_our_tabs(self):
        self.start()
        target_id = self.browser._ensure_session() and self.browser._target_id
        self.browser._started_by_us = False
        self.browser.close()
        self.assertFalse(self.fake.browser_closed.is_set(), "убили чужой браузер")
        self.assertIn(target_id, self.fake.closed_targets)

    def test_close_is_idempotent(self):
        self.start()
        self.browser.close()
        self.browser.close()
        self.assertIsNone(self.browser._ws)


class PageActionTests(BrowserTestBase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.start()

    def test_open_returns_url_and_title(self):
        result = self.browser.open("https://example.com/page")
        self.assertEqual(result["title"], FAKE_TITLE)
        self.assertEqual(result["url"], FAKE_URL)
        params, session = self.fake.last("Page.navigate")
        self.assertEqual(params["url"], "https://example.com/page")
        self.assertTrue(session, "навигация ушла без sessionId")

    def test_open_reuses_our_tab(self):
        self.browser.open("https://example.com/one")
        self.browser.open("https://example.com/two")
        self.assertEqual(len(self.fake.calls_of("Target.createTarget")), 1)

    def test_text_returns_visible_text_and_truncates(self):
        self.browser.open(FAKE_URL)
        self.assertEqual(self.browser.text(), FAKE_TEXT)
        self.assertEqual(self.browser.text(max_chars=6), FAKE_TEXT[:6])

    def test_html_is_truncated_to_200k(self):
        self.fake.html_value = "<html>" + "x" * 250000 + "</html>"
        self.browser.open(FAKE_URL)
        self.assertEqual(len(self.browser.html()), browser.MAX_HTML_CHARS)

    def test_click_dispatches_mouse_events_at_element_center(self):
        result = self.browser.click("#send")
        self.assertTrue(result["ok"], result)
        selector_params, _ = self.fake.last("DOM.querySelector")
        self.assertEqual(selector_params["selector"], "#send")
        pressed, _ = self.fake.last("Input.dispatchMouseEvent")
        self.assertEqual(pressed["type"], "mouseReleased")
        events = [params["type"] for params, _s in self.fake.calls_of("Input.dispatchMouseEvent")]
        self.assertEqual(events, ["mouseMoved", "mousePressed", "mouseReleased"])
        for params, _session in self.fake.calls_of("Input.dispatchMouseEvent"):
            self.assertEqual((params["x"], params["y"]), (60.0, 40.0))

    def test_click_returns_not_ok_for_missing_selector(self):
        result = self.browser.click("#missing")
        self.assertFalse(result["ok"])
        self.assertIn("не найден", result["reason"])
        self.assertEqual(self.fake.calls_of("Input.dispatchMouseEvent"), [])

    def test_click_falls_back_to_box_model(self):
        self.fake.fail_once.add("DOM.getContentQuads")
        result = self.browser.click("#send")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.fake.calls_of("DOM.getBoxModel")), 1)

    def test_type_text_inserts_and_submits(self):
        result = self.browser.type_text("#field", SECRET, submit=True)
        self.assertTrue(result["ok"], result)
        params, _ = self.fake.last("Input.insertText")
        self.assertEqual(params["text"], SECRET)
        keys = [p["type"] for p, _s in self.fake.calls_of("Input.dispatchKeyEvent")]
        self.assertEqual(keys, ["keyDown", "keyUp"])
        for params, _session in self.fake.calls_of("Input.dispatchKeyEvent"):
            self.assertEqual(params["key"], "Enter")
            self.assertEqual(params["windowsVirtualKeyCode"], 13)

    def test_type_text_without_submit_sends_no_enter(self):
        result = self.browser.type_text("#field", "привет")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.fake.calls_of("Input.dispatchKeyEvent"), [])

    def test_type_text_focuses_field_via_click_when_focus_fails(self):
        self.fake.fail_once.add("DOM.focus")
        result = self.browser.type_text("#field", "привет")
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.fake.calls_of("Input.dispatchMouseEvent"), "нет клика по полю")

    def test_type_text_returns_not_ok_for_missing_selector(self):
        result = self.browser.type_text("#missing", "привет")
        self.assertFalse(result["ok"])
        self.assertEqual(self.fake.calls_of("Input.insertText"), [])

    def test_screenshot_returns_png_bytes(self):
        data = self.browser.screenshot()
        self.assertTrue(data.startswith(b"\x89PNG"), "это не PNG")
        self.assertEqual(data, PNG_BYTES)

    def test_print_to_pdf_writes_file_and_closes_temp_tab(self):
        self.browser.open(FAKE_URL)
        main_target = self.browser._target_id
        path = str(self.tmp / "out" / "doc.pdf")
        returned = self.browser.print_to_pdf("<h1>Отчёт</h1>", path)
        self.assertEqual(returned, os.path.abspath(path))
        self.assertTrue(os.path.isfile(path))
        with open(path, "rb") as handle:
            self.assertTrue(handle.read().startswith(b"%PDF"))
        params, _session = self.fake.last("Page.setDocumentContent")
        self.assertEqual(params["html"], "<h1>Отчёт</h1>")
        self.assertTrue(self.fake.closed_targets, "временная вкладка не закрыта")
        self.assertNotIn(main_target, self.fake.closed_targets, "закрыли нашу основную вкладку")

    def test_print_to_pdf_does_not_disturb_current_page(self):
        self.browser.open(FAKE_URL)
        session_before = self.browser._session_id
        self.browser.print_to_pdf("<p>печать</p>", str(self.tmp / "doc.pdf"))
        self.assertEqual(self.browser.text(), FAKE_TEXT, "страница подменилась печатью")
        self.assertNotEqual(self.browser._session_id, session_before)
        self.assertIsNotNone(self.browser._session_id)

    def test_tabs_lists_pages(self):
        self.browser.open(FAKE_URL)
        tabs = self.browser.tabs()
        self.assertTrue(tabs)
        self.assertEqual(
            sorted(tabs[0].keys()), ["id", "title", "url"]
        )
        self.assertEqual(tabs[0]["title"], FAKE_TITLE)
        self.assertEqual(tabs[0]["url"], FAKE_URL)


class ActionVerificationTests(BrowserTestBase, unittest.TestCase):
    """Проверка результата действия: Кара не выдаёт «нажала» за успех.

    Поручение владельца 25.11.2026. Действие возвращает changed: True — отклик
    есть, False — отклика нет, None — проверить не удалось.
    """

    def setUp(self):
        super().setUp()
        self.start()

    def _change_page(self):
        self.fake.page_state = [FAKE_URL, "Выдача", "результаты поиска"]

    def test_click_reports_change_when_page_reacts(self):
        self.fake.on_action = self._change_page
        result = self.browser.click("#send")
        self.assertTrue(result["ok"], result)
        self.assertIs(result["changed"], True)
        self.assertEqual(result["where"], "страница")

    def test_click_reports_no_change_when_page_stays(self):
        result = self.browser.click("#send")
        self.assertTrue(result["ok"], result)
        self.assertIs(result["changed"], False)

    def test_click_reports_unknown_when_state_unreadable(self):
        # Страница не отдаёт отпечаток — честное «не знаю», а не «сработало».
        self.browser._page_state = lambda session_id: None
        result = self.browser.click("#send")
        self.assertTrue(result["ok"], result)
        self.assertIsNone(result["changed"])

    def test_click_verification_can_be_skipped(self):
        result = self.browser.click("#send", verify=False)
        self.assertTrue(result["ok"], result)
        self.assertIsNone(result["changed"])
        for params, _session in self.fake.calls_of("Runtime.evaluate"):
            self.assertNotEqual(
                params["expression"], browser._JS_PAGE_STATE, "отпечаток снят зря"
            )

    def test_click_text_reports_change(self):
        self.fake.on_action = self._change_page
        result = self.browser.click_text("Заказы")
        self.assertTrue(result["ok"], result)
        self.assertIs(result["changed"], True)

    def test_click_text_reports_missing_text(self):
        self.fake.click_text_missing = True
        result = self.browser.click_text("Заказы")
        self.assertFalse(result["ok"], result)
        self.assertIsNone(result["changed"])

    def test_type_text_reports_field_change(self):
        self.fake.on_action = lambda: setattr(self.fake, "field_value", "привет")
        result = self.browser.type_text("#field", "привет")
        self.assertTrue(result["ok"], result)
        self.assertIs(result["changed"], True)
        self.assertEqual(result["where"], "поле")

    def test_type_text_reports_field_unchanged(self):
        result = self.browser.type_text("#field", "привет")
        self.assertTrue(result["ok"], result)
        self.assertIs(result["changed"], False)
        self.assertEqual(result["where"], "поле")

    def test_type_text_submit_reports_page_change(self):
        self.fake.on_action = self._change_page
        result = self.browser.type_text("#field", "привет", submit=True)
        self.assertTrue(result["ok"], result)
        self.assertIs(result["changed"], True)
        self.assertEqual(result["where"], "страница")

    def test_type_text_submit_reports_no_page_change(self):
        result = self.browser.type_text("#field", "привет", submit=True)
        self.assertTrue(result["ok"], result)
        self.assertIs(result["changed"], False)
        self.assertEqual(result["where"], "страница")

    def test_open_reports_loaded_page(self):
        info = self.browser.open(FAKE_URL)
        self.assertFalse(info["blank"], info)
        self.assertEqual(info["title"], FAKE_TITLE)


class TimeoutAndErrorTests(BrowserTestBase, unittest.TestCase):
    def test_hanging_cdp_raises_browser_error_instead_of_hanging(self):
        self.browser.timeout = 0.5
        self.fake.hang.add("Page.navigate")
        self.start()
        started = time.monotonic()
        with self.assertRaises(browser.BrowserError) as caught:
            self.browser.open(FAKE_URL)
        elapsed = time.monotonic() - started
        self.assertIn("не ответил", str(caught.exception))
        self.assertLess(elapsed, 3.0, "вызов завис вместо таймаута")

    def test_cdp_error_becomes_browser_error(self):
        self.start()
        self.fake.fail.add("Target.getTargets")
        with self.assertRaises(browser.BrowserError) as caught:
            self.browser.text()
        self.assertIn("фейковая ошибка CDP", str(caught.exception))

    def test_call_without_start_raises(self):
        self.assertEqual(self.browser._ws, None)
        with self.assertRaises(browser.BrowserError):
            self.browser.text()

    def test_broken_connection_does_not_hang(self):
        self.start()
        self.browser._ws.close()
        with self.assertRaises(browser.BrowserError):
            self.browser.text()

    def test_click_never_raises_on_cdp_error(self):
        self.start()
        self.fake.fail.add("DOM.getDocument")
        result = self.browser.click("#send")
        self.assertFalse(result["ok"])
        self.assertIn("фейковая ошибка CDP", result["reason"])

    def test_type_text_never_raises_on_cdp_error(self):
        self.start()
        self.fake.fail.add("DOM.getDocument")
        result = self.browser.type_text("#field", "привет")
        self.assertFalse(result["ok"])


class UrlSafetyTests(BrowserTestBase, unittest.TestCase):
    def test_dangerous_schemes_are_rejected(self):
        for url in (
            "file:///C:/Windows/System32/drivers/etc/hosts",
            "javascript:alert(1)",
            "JavaScript:alert(1)",
            "data:text/html,<h1>x</h1>",
            "ftp://example.com/file",
            "about:blank",
            "/local/path",
            "",
        ):
            with self.subTest(url=url):
                with self.assertRaises(browser.BrowserError):
                    self.browser.open(url)
        self.assertEqual(self.fake.calls_of("Page.navigate"), [], "опасный адрес дошёл до CDP")

    def test_http_and_https_pass_validation(self):
        self.assertEqual(browser._validate_url("https://example.com"), "https://example.com")
        self.assertEqual(browser._validate_url("http://example.com"), "http://example.com")


class SecurityTests(BrowserTestBase, unittest.TestCase):
    def test_public_api_has_no_arbitrary_js(self):
        for name, member in inspect.getmembers(browser.Browser, inspect.isfunction):
            if name.startswith("_"):
                continue
            parameters = set(inspect.signature(member).parameters)
            for forbidden in ("expression", "script", "js", "code", "eval"):
                self.assertNotIn(
                    forbidden, parameters, "в %s есть параметр %s" % (name, forbidden)
                )

    def test_only_internal_expressions_reach_runtime_evaluate(self):
        self.start()
        self.browser.open(FAKE_URL)
        self.browser.text()
        self.browser.html()
        self.browser.click("#send")
        self.browser.type_text("#field", SECRET, submit=True)
        self.browser.screenshot()
        self.browser.print_to_pdf("<p>печать</p>", str(self.tmp / "doc.pdf"))
        self.assertEqual(self.fake.unknown_expressions, [], "утекло постороннее выражение")
        for params, _session in self.fake.calls_of("Runtime.evaluate"):
            self.assertTrue(
                _allowed_expression(params["expression"]),
                "в Runtime.evaluate ушло выражение: %s" % params["expression"],
            )

    def test_page_content_and_typed_text_are_not_logged(self):
        with mock.patch.object(browser.log, "VERBOSE", False):
            with self.assertLogs("kara.browser", level="DEBUG") as captured:
                self.start()
                self.browser.open(FAKE_URL)
                self.browser.text()
                self.browser.html()
                self.browser.type_text("#field", SECRET, submit=True)
        records = "\n".join(captured.output)
        self.assertNotIn(FAKE_TEXT, records, "текст страницы попал в лог")
        self.assertNotIn("Привет", records, "HTML попал в лог")
        self.assertNotIn(SECRET, records, "введённый текст попал в лог")


class EdgeDiscoveryTests(unittest.TestCase):
    """Поиск Edge и переменные окружения — без подмены самого модуля."""

    def setUp(self):
        self.tmp = Path(_kara_testbase._RUN_ROOT) / ("edge_%d" % id(self))
        self.tmp.mkdir(parents=True, exist_ok=True)

    def _env(self, **values):
        base = {"KARA_EDGE_PATH": "", "KARA_EDGE_USER_DATA_DIR": ""}
        base.update(values)
        return mock.patch.dict(os.environ, base)

    def test_edge_path_found_in_program_files(self):
        root = self.tmp / "pf"
        exe = root / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"fake")
        with self._env(**{"ProgramFiles(x86)": str(root), "ProgramFiles": "", "LOCALAPPDATA": ""}):
            self.assertEqual(browser.edge_path(), str(exe))

    def test_edge_path_returns_none_when_missing(self):
        with self._env(**{"ProgramFiles(x86)": str(self.tmp / "nope"), "ProgramFiles": "", "LOCALAPPDATA": ""}):
            self.assertIsNone(browser.edge_path())

    def test_edge_path_override(self):
        exe = self.tmp / "custom-msedge.exe"
        exe.write_bytes(b"fake")
        with self._env(KARA_EDGE_PATH=str(exe)):
            self.assertEqual(browser.edge_path(), str(exe))

    def test_available_depends_on_edge_path(self):
        with mock.patch.object(browser, "edge_path", lambda: None):
            self.assertFalse(browser.Browser.available())
        with mock.patch.object(browser, "edge_path", lambda: r"C:\fake\msedge.exe"):
            self.assertTrue(browser.Browser.available())

    def test_edge_running_variants(self):
        with mock.patch.object(browser, "_process_names", lambda: set()):
            self.assertFalse(browser.edge_running())
        with mock.patch.object(browser, "_process_names", lambda: {"chrome.exe", "explorer.exe"}):
            self.assertFalse(browser.edge_running())
        with mock.patch.object(browser, "_process_names", lambda: {"msedge.exe", "explorer.exe"}):
            self.assertTrue(browser.edge_running())

    def test_edge_running_does_not_raise_on_failure(self):
        def boom():
            raise OSError("нет доступа к процессам")

        with mock.patch.object(browser, "_process_names", boom):
            self.assertFalse(browser.edge_running())

    def test_edge_running_on_this_machine_does_not_raise(self):
        self.assertIsInstance(browser.edge_running(), bool)

    def test_user_data_dir_override(self):
        with self._env(KARA_EDGE_USER_DATA_DIR=str(self.tmp / "profile")):
            self.assertEqual(browser.user_data_dir(), os.path.abspath(str(self.tmp / "profile")))

    def test_launch_args_visible_and_headless(self):
        visible = browser._launch_args(r"C:\e\msedge.exe", 9222, r"C:\data", "Profile 1", True)
        self.assertEqual(visible[0], r"C:\e\msedge.exe")
        self.assertIn("--remote-debugging-port=9222", visible)
        self.assertIn(r"--user-data-dir=C:\data", visible)
        self.assertIn("--profile-directory=Profile 1", visible)
        self.assertIn("--no-first-run", visible)
        self.assertIn("--no-default-browser-check", visible)
        self.assertNotIn("--headless=new", visible)

        headless = browser._launch_args(r"C:\e\msedge.exe", 9223, r"C:\data", "Default", False)
        self.assertIn("--headless=new", headless)
        self.assertIn("--remote-debugging-port=9223", headless)

    def test_read_active_port(self):
        folder = self.tmp / "profile"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / browser.ACTIVE_PORT_FILE).write_text("9333\n/devtools/browser/abc")
        self.assertEqual(browser._read_active_port(str(folder)), 9333)
        self.assertIsNone(browser._read_active_port(str(self.tmp / "none")))
        (folder / browser.ACTIVE_PORT_FILE).write_text("не число")
        self.assertIsNone(browser._read_active_port(str(folder)))

    def test_free_port_is_bindable(self):
        port = browser._free_port()
        self.assertGreater(port, 0, "свободный порт должен быть настоящим номером")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", port))
            self.assertEqual(sock.getsockname()[1], port, "порт не привязался")


if __name__ == "__main__":
    unittest.main()
