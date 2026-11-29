# -*- coding: utf-8 -*-
"""Мёртвая CDP-сессия: переподключение вместо вечной ошибки (task-87).

Живая жалоба владельца 16.11.2026: «Кара не может открыть свой браузер».
В problems.md одна и та же строка «CDP: не удалось отправить
Target.getTargets: no close frame received or sent» повторялась 15 раз: кеш
сессии отдавался вслепую, и Кара билась в мёртвый сокет до перезапуска.

Проверяем: признак «связь порвана» (BrowserGone), метод alive(), тихое
закрытие мёртвой сессии, переподключение с ОДНИМ повтором операции, честный
текст при второй неудаче, сохранение ответа человека про перезапуск Edge и
одну запись в журнал проблем на серию.

Герметично: настоящий Edge не запускается, мышь не двигается. Для проверок
самого модуля берётся фейковый CDP из tests/test_browser_module.py.
"""

import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import browser  # noqa: E402
from core import config  # noqa: E402
from core import main as main_mod  # noqa: E402
from test_browser_module import BrowserTestBase  # noqa: E402


class ClosedSocket:
    """Двойник закрытого WebSocket: состояние видно без обращения к сети."""

    def __init__(self, state="CLOSED", close_code=1006):
        self.state = types.SimpleNamespace(name=state)
        self.close_code = close_code

    def send(self, payload):
        raise RuntimeError("no close frame received or sent")

    def recv(self, timeout=None):
        raise RuntimeError("no close frame received or sent")

    def close(self):
        pass


class DeadTextTests(KaraTestCase, unittest.TestCase):
    def test_known_markers(self):
        for text in (
            "no close frame received or sent",
            "keepalive ping timeout",
            "received 1011 (INTERNAL ERROR)",
            "ConnectionClosedError",
        ):
            with self.subTest(text=text):
                self.assertTrue(browser._dead_text(Exception(text)), text)

    def test_foreign_errors_are_not_dead(self):
        for text in ("CDP ответил ошибкой", "Edge не найден", "лимит текста", ""):
            with self.subTest(text=text):
                self.assertFalse(browser._dead_text(Exception(text)), text)

    def test_class_name_counts(self):
        class ConnectionClosedOK(Exception):
            pass

        self.assertTrue(browser._dead_text(ConnectionClosedOK("received 1000")))

    def test_gone_is_a_browser_error(self):
        self.assertTrue(issubclass(browser.BrowserGone, browser.BrowserError))

    def test_ws_closed_detection(self):
        self.assertTrue(browser._ws_closed(None))
        self.assertTrue(browser._ws_closed(ClosedSocket()))
        self.assertTrue(browser._ws_closed(ClosedSocket(state="OPEN", close_code=1006)))
        self.assertFalse(browser._ws_closed(ClosedSocket(state="OPEN", close_code=None)))


class AliveTests(BrowserTestBase, unittest.TestCase):
    def test_alive_on_live_connection(self):
        self.start()
        self.assertTrue(self.browser.alive(timeout=1.0))

    def test_alive_without_connection(self):
        self.assertFalse(self.browser.alive())

    def test_closed_socket_is_seen_without_probe(self):
        self.start()
        self.browser._ws = ClosedSocket()
        calls = []
        with mock.patch.object(self.browser, "_call", side_effect=lambda *a, **k: calls.append(a)):
            self.assertFalse(self.browser.alive())
        self.assertEqual(calls, [], "закрытый сокет виден сразу, опрашивать нечего")

    def test_alive_false_when_server_gone(self):
        self.start()
        self.fake.stop()
        self.assertFalse(self.browser.alive(timeout=0.4))
        self.assertIsNone(self.browser._ws, "мёртвая сессия не должна оставаться в кеше")

    def test_protocol_error_means_connection_is_alive(self):
        """CDP ответил отказом — связь есть, переподключаться незачем."""
        self.fake.fail.add("Target.getTargets")
        self.start()
        self.assertTrue(self.browser.alive(timeout=1.0))

    def test_timeout_means_gone(self):
        self.fake.hang.add("Target.getTargets")
        self.start()
        self.assertFalse(self.browser.alive(timeout=0.4))
        self.assertIsNone(self.browser._ws)


class GoneTests(BrowserTestBase, unittest.TestCase):
    def test_call_on_dead_socket_raises_gone(self):
        self.start()
        self.fake.stop()
        with self.assertRaises(browser.BrowserGone) as ctx:
            self.browser.tabs()
        self.assertIsInstance(ctx.exception, browser.BrowserError)

    def test_call_without_connection_raises_gone(self):
        with self.assertRaises(browser.BrowserGone):
            self.browser.tabs()

    def test_timeout_raises_gone_not_plain_error(self):
        self.fake.hang.add("Target.getTargets")
        self.start()
        with self.assertRaises(browser.BrowserGone):
            self.browser.tabs()

    def test_protocol_error_is_not_gone(self):
        self.fake.fail.add("Target.getTargets")
        self.start()
        with self.assertRaises(browser.BrowserError) as ctx:
            self.browser.tabs()
        self.assertNotIsInstance(ctx.exception, browser.BrowserGone)

    def test_close_is_quiet_on_dead_connection(self):
        self.start()
        self.fake.stop()
        self.browser.close()  # не должно бросить
        self.assertIsNone(self.browser._ws)
        self.assertIsNone(self.browser._session_id)
        self.assertIsNone(self.browser._target_id)

    def test_close_twice_is_quiet(self):
        self.start()
        self.browser.close()
        self.browser.close()
        self.assertIsNone(self.browser._ws)

    def test_start_reconnects_after_dead_socket(self):
        self.start()
        self.assertEqual(self.fake.handshakes, 1)
        self.browser._ws = ClosedSocket()
        self.browser.start()
        self.assertEqual(self.fake.handshakes, 2, "закрытый канал должен подниматься заново")
        self.assertTrue(self.browser.alive(timeout=1.0))

    def test_second_start_on_live_connection_is_noop(self):
        self.start()
        self.browser.start()
        self.assertEqual(self.fake.handshakes, 1)


# --- уровень инструмента: переподключение, честный текст, журнал ------------


class FakeSession:
    """Двойник сессии браузера: живость, поведение операций, история вызовов."""

    def __init__(self, name="s", alive=True, script=None, start_error=None):
        self.name = name
        self._alive = alive
        self.script = list(script or [])
        self.start_error = start_error
        self.closed = 0
        self.starts = []
        self.actions = []

    def alive(self, *args, **kwargs):
        return self._alive

    def close(self):
        self.closed += 1

    def start(self, restart=False):
        self.starts.append(bool(restart))
        if self.start_error is not None:
            error, self.start_error = self.start_error, None
            raise error

    def _next(self, name, default):
        self.actions.append(name)
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return default

    def open(self, url):
        return self._next("open", {"url": url, "title": "Страница"})

    def text(self, max_chars=0):
        return self._next("text", "текст страницы")

    def tabs(self):
        return self._next("tabs", [{"id": "T1", "title": "Вкладка", "url": "https://x"}])


def browser_class(sessions, created):
    """Класс-двойник Browser: каждая сессия берётся из очереди."""

    class FakeBrowser:
        def __init__(self, profile="Default", visible=True):
            self.session = sessions.pop(0)
            created.append(self.session)

        def start(self, restart=False):
            self.session.start(restart=restart)

        def __getattr__(self, item):
            return getattr(self.session, item)

    return FakeBrowser


def make_kara(sessions, confirm=True):
    """Кара без тяжёлого __init__ и с подменёнными классами браузера."""
    created = []
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara._browser = None
    kara._browser_restart_ok = None
    kara._browser_problem_noted = False
    kara.problems = []
    kara.notes = []
    kara.confirms = []
    kara.note_problem = lambda what, detail="": kara.problems.append(what)
    kara._note_to_gui = lambda text: kara.notes.append(text)

    def ask(text, kind="action", timeout=None):
        kara.confirms.append(kind)
        return confirm

    kara.request_confirm = ask
    kara._browser_classes = lambda: (browser_class(sessions, created), browser.BrowserError)
    return kara, created


def open_args(url="https://example.com"):
    return {"action": "open", "url": url}


def broken(name="оборвалась"):
    """Сессия, у которой первая же операция падает как «связь порвана»."""
    return FakeSession(name, script=[browser.BrowserGone("no close frame received or sent")])


class SessionReuseTests(KaraTestCase, unittest.TestCase):
    def test_live_cached_session_is_reused(self):
        session = FakeSession("живая")
        kara, created = make_kara([session])
        first, err = kara._browser_session()
        second, err2 = kara._browser_session()
        self.assertEqual(err, "")
        self.assertEqual(err2, "")
        self.assertIs(first, second)
        self.assertEqual(len(created), 1, "живую сессию перезапускать нельзя")
        self.assertEqual(session.starts, [False])

    def test_dead_cached_session_is_recreated(self):
        dead, fresh = FakeSession("мёртвая"), FakeSession("новая")
        kara, created = make_kara([dead, fresh])
        self.assertIn("Открыла", kara._tool_browser(open_args()))
        dead._alive = False  # владелец закрыл Edge
        answer = kara._tool_browser(open_args("https://second.example"))
        self.assertIn("Открыла", answer)
        self.assertEqual(dead.closed, 1, "мёртвую сессию надо тихо закрыть")
        self.assertEqual(len(created), 2, "должна подняться новая сессия")
        self.assertEqual(dead.actions, ["open"], "мёртвую сессию больше не трогаем")
        self.assertEqual(fresh.actions, ["open"])

    def test_fresh_session_is_not_probed(self):
        """Только что поднятую сессию не опрашиваем: лишний круг к CDP ни к чему."""
        session = FakeSession("новая", alive=False)
        kara, created = make_kara([session])
        self.assertIn("Открыла", kara._tool_browser(open_args()))
        self.assertEqual(session.closed, 0)
        self.assertEqual(len(created), 1)


class ReconnectRetryTests(KaraTestCase, unittest.TestCase):
    def test_gone_once_is_reconnected_and_retried(self):
        broken_session, fresh = broken(), FakeSession("новая")
        kara, created = make_kara([broken_session, fresh])
        answer = kara._tool_browser(open_args())
        self.assertIn("Открыла", answer)
        self.assertEqual(broken_session.actions, ["open"])
        self.assertEqual(fresh.actions, ["open"], "операцию надо повторить один раз")
        self.assertEqual(broken_session.closed, 1)
        self.assertEqual(len(created), 2)

    def test_gone_twice_gives_honest_text(self):
        first, second = broken("оборвалась"), broken("тоже")
        kara, created = make_kara([first, second])
        answer = kara._tool_browser(open_args())
        self.assertIn("переподключиться не удалось", answer)
        self.assertIn("Скажи человеку", answer)
        self.assertNotIn("Открыла", answer, "врать про «открыла» нельзя")
        self.assertEqual(len(created), 2, "третьей попытки быть не должно")
        self.assertEqual(second.actions, ["open"])
        self.assertEqual(second.closed, 1)

    def test_other_errors_are_not_retried(self):
        """Обычная ошибка CDP — не повод переподключаться."""
        session = FakeSession("живая", script=[browser.BrowserError("селектор не найден")])
        kara, created = make_kara([session])
        with self.assertRaises(browser.BrowserError):
            kara._tool_browser(open_args())
        self.assertEqual(len(created), 1)
        self.assertEqual(session.closed, 0)

    def test_text_action_also_recovers(self):
        first = broken()
        fresh = FakeSession("новая", script=["Текст после переподключения"])
        kara, created = make_kara([first, fresh])
        answer = kara._tool_browser({"action": "text"})
        self.assertIn("Текст после переподключения", answer)


class ProblemJournalTests(KaraTestCase, unittest.TestCase):
    def test_problem_written_once_per_broken_series(self):
        """Три вызова в мёртвом состоянии — одна запись, а не три."""
        sessions = []
        for index in range(6):  # каждая попытка поднимает по две сессии
            sessions.append(broken("обрыв %d" % index))
        kara, created = make_kara(sessions)
        for _ in range(3):
            answer = kara._tool_browser(open_args())
            self.assertIn("переподключиться не удалось", answer)
        self.assertEqual(len(kara.problems), 1, "на серию обрывов — одна запись")
        self.assertIn("оборвалось", kara.problems[0])

    def test_new_break_after_recovery_is_noted_again(self):
        dead, fresh = FakeSession("мёртвая"), FakeSession("новая")
        kara, created = make_kara([dead, fresh, FakeSession("третья", alive=False)])
        kara._tool_browser(open_args())            # рабочая сессия
        dead._alive = False
        kara._tool_browser(open_args())            # обрыв №1: запись, переподключение удалось
        self.assertEqual(len(kara.problems), 1)
        fresh._alive = False
        kara._tool_browser(open_args("https://third.example"))  # обрыв №2: снова запись
        self.assertEqual(len(kara.problems), 2)

    def test_dispatch_does_not_add_the_old_noise(self):
        """Раньше диспетчер писал «Инструмент browser не сработал» на каждый вызов."""
        dead = FakeSession("мёртвая", alive=False)
        kara, created = make_kara([FakeSession("новая"), FakeSession("ещё одна")])
        kara._tool_browser(open_args())            # поднимаем сессию
        kara._browser.session._alive = False
        answer = kara.run_tool("browser", open_args("https://again.example"))
        self.assertIn("Открыла", answer)
        for problem in kara.problems:
            self.assertNotIn("Инструмент browser не сработал", problem)

    def test_failed_recovery_is_noted_once_even_via_dispatch(self):
        kara, created = make_kara([broken("раз"), broken("два"), broken("три"), broken("четыре")])
        for url in ("https://a.example", "https://b.example"):
            answer = kara.run_tool("browser", open_args(url))
            self.assertIn("переподключиться не удалось", answer)
        self.assertEqual(len(kara.problems), 1)


class RestartAnswerTests(KaraTestCase, unittest.TestCase):
    def test_answer_survives_reconnect(self):
        kara, created = make_kara([broken(), FakeSession("новая")])
        kara._browser_restart_ok = True
        kara._tool_browser(open_args())
        self.assertIs(kara._browser_restart_ok, True, "ответ человека не сбрасывается")

    def test_answer_false_survives_reconnect(self):
        kara, created = make_kara([broken(), FakeSession("новая")])
        kara._browser_restart_ok = False
        kara._tool_browser(open_args())
        self.assertIs(kara._browser_restart_ok, False)

    def test_restart_is_not_asked_again(self):
        """Опция включена и ответ уже дан: переспрашивать нельзя."""
        session = FakeSession(
            "нужен перезапуск",
            start_error=browser.BrowserError("Edge уже запущен, нужен restart=True"),
        )
        restarted = FakeSession("его Edge после перезапуска")
        kara, created = make_kara([session, restarted])
        kara.settings = dict(config.DEFAULTS)
        kara.settings["browser_attach_user_edge"] = "on"
        kara._browser_restart_ok = True
        browser_obj, err = kara._browser_session()
        self.assertEqual(err, "")
        self.assertEqual(kara.confirms, [], "ответ уже дан — переспрашивать нельзя")
        self.assertEqual(session.starts, [False])
        self.assertEqual(restarted.starts, [True], "ответ помнится: перезапуск без вопроса")

    def test_restart_is_asked_once_when_unknown(self):
        session = FakeSession(
            "нужен перезапуск",
            start_error=browser.BrowserError("Edge уже запущен, нужен restart=True"),
        )
        restarted = FakeSession("его Edge после перезапуска")
        kara, created = make_kara([session, restarted], confirm=True)
        kara.settings = dict(config.DEFAULTS)
        kara.settings["browser_attach_user_edge"] = "on"
        browser_obj, err = kara._browser_session()
        self.assertEqual(err, "")
        self.assertEqual(kara.confirms, ["browser_restart"])
        self.assertEqual(session.starts, [False])
        self.assertEqual(restarted.starts, [True])

    def test_isolated_window_is_raised_again(self):
        """Своё окно edge-profile: закрыли — поднимаем заново, а не молчим."""
        dead = FakeSession("мёртвое окно", alive=False)
        fresh = FakeSession("новое окно")
        kara, created = make_kara([FakeSession("старое окно"), fresh])
        kara._tool_browser(open_args())            # поднимаем «своё» окно
        kara._browser.session._alive = False
        with mock.patch.dict("os.environ", {"KARA_EDGE_USER_DATA_DIR": str(self.tmp / "edge-profile")}):
            answer = kara._tool_browser(open_args("https://third.example"))
        self.assertIn("Открыла", answer)
        self.assertEqual(fresh.starts, [False], "окно поднимается обычным start()")
        self.assertEqual(kara._browser.session, fresh)


class OwnWindowTests(KaraTestCase, unittest.TestCase):
    """Своё окно Edge — основной путь (task-88): без вопроса про перезапуск."""

    def his_edge(self, name="его Edge"):
        """Сессия, на которой start() честно говорит «нужен restart=True»."""
        return FakeSession(
            name, start_error=browser.BrowserError("Edge уже запущен, нужен restart=True")
        )

    def test_own_window_is_raised_without_any_question(self):
        his, own = self.his_edge(), FakeSession("своё окно")
        kara, created = make_kara([his, own])
        with mock.patch.dict("os.environ", {"KARA_EDGE_USER_DATA_DIR": ""}):
            obj, err = kara._browser_session()
        self.assertEqual(err, "")
        self.assertEqual(kara.confirms, [], "вопрос про перезапуск задавать нельзя")
        self.assertEqual(his.starts, [False], "его Edge не перезапускаем")
        self.assertEqual(own.starts, [False], "своё окно поднимается обычным start()")
        self.assertTrue(kara._browser_fell_back)
        self.assertIn("своём окне Edge", kara.notes[0])
        self.assertIs(kara._browser.session, own)

    def test_own_window_uses_its_profile(self):
        from core import paths as paths_mod

        profile = paths_mod.resolve("edge-profile")
        marker = profile / "Login Data"
        profile.mkdir(parents=True, exist_ok=True)
        marker.write_text("входы владельца", encoding="utf-8")
        kara, created = make_kara([self.his_edge(), FakeSession("своё окно")])
        with mock.patch.dict("os.environ", {"KARA_EDGE_USER_DATA_DIR": ""}):
            kara._browser_session()
            self.assertEqual(
                os.environ.get("KARA_EDGE_USER_DATA_DIR"),
                str(profile),
                "своё окно поднимается с профилем Кары",
            )
        self.assertTrue(marker.exists(), "профиль с входами пересоздавать нельзя")
        self.assertEqual(marker.read_text(encoding="utf-8"), "входы владельца")

    def test_note_is_shown_once_per_session(self):
        sessions = [self.his_edge("раз"), FakeSession("окно 1"),
                    self.his_edge("два"), FakeSession("окно 2")]
        kara, created = make_kara(sessions)
        with mock.patch.dict("os.environ", {"KARA_EDGE_USER_DATA_DIR": ""}):
            kara._browser_session()
            kara._browser = None
            kara._browser_session()
        notes = [note for note in kara.notes if "своём окне Edge" in note]
        self.assertEqual(len(notes), 1, "заметка про своё окно — один раз за сессию")

    def test_attach_option_asks_and_restarts_his_edge(self):
        his = self.his_edge()
        restarted = FakeSession("его Edge после перезапуска")
        kara, created = make_kara([his, restarted], confirm=True)
        kara.settings = dict(config.DEFAULTS)
        kara.settings["browser_attach_user_edge"] = "on"
        obj, err = kara._browser_session()
        self.assertEqual(err, "")
        self.assertEqual(kara.confirms, ["browser_restart"])
        self.assertEqual(his.starts, [False], "первая попытка — обычный start")
        self.assertEqual(restarted.starts, [True], "перезапуск идёт отдельной попыткой")
        self.assertFalse(kara._browser_fell_back)

    def test_attach_option_refused_falls_back_to_own_window(self):
        kara, created = make_kara([self.his_edge(), FakeSession("своё окно")], confirm=False)
        kara.settings = dict(config.DEFAULTS)
        kara.settings["browser_attach_user_edge"] = "on"
        with mock.patch.dict("os.environ", {"KARA_EDGE_USER_DATA_DIR": ""}):
            obj, err = kara._browser_session()
        self.assertEqual(err, "")
        self.assertEqual(kara.confirms, ["browser_restart"])
        self.assertTrue(kara._browser_fell_back)
        self.assertIn("своём окне Edge", kara.notes[0])

    def test_default_setting_is_off(self):
        self.assertEqual(config.DEFAULTS["browser_attach_user_edge"], "off")
        merged, errors = config.apply_settings({"browser_attach_user_edge": "on"})
        self.assertEqual(merged["browser_attach_user_edge"], "on")
        self.assertEqual(errors, {})
        merged, errors = config.apply_settings({"browser_attach_user_edge": "может быть"})
        self.assertTrue(errors.get("browser_attach_user_edge"))

    def test_env_switch_also_works(self):
        kara, created = make_kara([FakeSession("своё окно")])
        with mock.patch.dict("os.environ", {"KARA_BROWSER_ATTACH_USER_EDGE": "on"}):
            self.assertTrue(kara._attach_user_edge_wanted())
        kara.settings = dict(config.DEFAULTS)
        self.assertFalse(kara._attach_user_edge_wanted())

    def test_launch_flags_for_own_window(self):
        profile = str(self.tmp / "edge-profile")
        args = browser._launch_args(r"C:\fake\msedge.exe", 9222, profile, "Default", True)
        self.assertIn("--no-first-run", args)
        self.assertIn("--no-default-browser-check", args)
        # Разрешающего флага быть НЕ должно: он снимает защиту Edge и пускает к CDP
        # любую страницу с заголовком Origin (в профиле владельца с его входами).
        # Наш клиент Origin не отправляет, поэтому флаг не нужен — проверено живьём
        # 27.11.2026 на headless Edge с временным профилем.
        self.assertNotIn("--remote-allow-origins=*", args)
        self.assertIn("--remote-debugging-port=9222", args)
        self.assertIn("--user-data-dir=%s" % profile, args)
        self.assertNotIn("--headless=new", args)


class OwnWindowPortTests(BrowserTestBase, unittest.TestCase):
    """Своё окно Edge переживает смерть Кары — порт обязан находиться.

    Живая находка 29.11.2026: Кару убили (обновление, снятие процесса), её окно
    Edge осталось открытым. Edge НЕ пишет DevToolsActivePort, когда порт задан
    явно, поэтому новый запуск порт не находил, поднимал второе окно (оно
    передавало команду старому и выходило с кодом 0) и трижды падал — браузер не
    работал до закрытия окна руками.
    """

    def test_marker_round_trip(self):
        folder = str(self.profile_root)
        browser._write_port_marker(folder, 45678)
        self.assertEqual(browser._read_port_marker(folder), 45678)
        browser._drop_port_marker(folder)
        self.assertIsNone(browser._read_port_marker(folder), "метка должна сниматься")

    def test_broken_marker_is_ignored(self):
        self.profile_root.mkdir(parents=True, exist_ok=True)
        (self.profile_root / browser.EDGE_PORT_FILE).write_text("мусор\n", encoding="utf-8")
        self.assertIsNone(browser._read_port_marker(str(self.profile_root)))

    def test_marker_port_is_a_candidate(self):
        browser._write_port_marker(str(self.profile_root), 45678)
        self.assertIn(45678, self.browser._candidate_ports())

    def test_launch_writes_the_marker(self):
        self.browser.start()
        self.assertEqual(
            browser._read_port_marker(str(self.profile_root)),
            self.fake.port,
            "после удачного запуска порт должен быть записан",
        )

    def test_close_drops_the_marker_of_our_window(self):
        self.browser.start()
        self.assertIsNotNone(browser._read_port_marker(str(self.profile_root)))
        self.browser.close()
        self.assertIsNone(
            browser._read_port_marker(str(self.profile_root)),
            "своё окно закрыто — метка больше не наша",
        )

    def test_attach_by_marker_does_not_launch_a_second_window(self):
        browser._write_port_marker(str(self.profile_root), self.fake.port)
        fresh = browser.Browser(port=0, timeout=self.timeout)
        self.addCleanup(fresh.close)
        with mock.patch.object(browser, "edge_running", lambda: True), mock.patch.object(
            browser.Browser, "_launch"
        ) as launch:
            fresh.start()
        launch.assert_not_called()
        self.assertEqual(fresh.port, self.fake.port)
        self.assertFalse(fresh._started_by_us, "подключились к чужому запуску")

    def test_attach_falls_back_to_process_scan(self):
        """Окно подняла ПРЕДЫДУЩАЯ версия Кары: метки нет, порт ищем у Windows."""
        asked = []

        def scan(folder):
            asked.append(folder)
            return [self.fake.port]

        fresh = browser.Browser(port=0, timeout=self.timeout)
        self.addCleanup(fresh.close)
        with mock.patch.object(browser, "_ports_from_running_edge", scan):
            self.assertTrue(fresh._attach_running())
        self.assertTrue(asked, "опрос процессов не состоялся")
        self.assertEqual(fresh.port, self.fake.port)

    def test_attach_returns_to_the_same_tab(self):
        """После перезапуска Кары возвращаемся в ТУ САМУЮ вкладку, а не в любую."""
        self.fake._targets["T-mine"] = {"title": "Example", "url": "https://example.com/"}
        browser._write_port_marker(str(self.profile_root), self.fake.port, "T-mine")
        fresh = browser.Browser(port=0, timeout=self.timeout)
        self.addCleanup(fresh.close)
        with mock.patch.dict(
            "os.environ", {"KARA_EDGE_USER_DATA_DIR": str(self.profile_root)}
        ):
            self.assertTrue(fresh._attach_running())
        self.assertEqual(fresh._target_id, "T-mine")
        self.assertIn("T-mine", fresh._owned)

    def test_attach_does_not_grab_a_random_tab(self):
        """Вкладка не записана — не хватаем первую попавшуюся: прочитаем не то.

        Живая проверка 29.11.2026: подхватилась старая выдача поиска из окна Кары.
        """
        self.fake._targets["T-other"] = {"title": "Старая выдача", "url": "https://search.example/"}
        browser._write_port_marker(str(self.profile_root), self.fake.port)
        fresh = browser.Browser(port=0, timeout=self.timeout)
        self.addCleanup(fresh.close)
        with mock.patch.dict(
            "os.environ", {"KARA_EDGE_USER_DATA_DIR": str(self.profile_root)}
        ):
            self.assertTrue(fresh._attach_running())
        self.assertIsNone(fresh._target_id)
        self.assertEqual(fresh._owned, set())

    def test_remember_target_records_the_tab(self):
        """Вкладку запоминаем при действии — иначе возвращаться некуда."""
        self.browser.start()
        self.browser._remember_target("T-42")
        self.assertEqual(browser._read_marker_target(str(self.profile_root)), "T-42")
        self.assertEqual(browser._read_port_marker(str(self.profile_root)), self.fake.port)

    def test_new_port_keeps_the_remembered_tab(self):
        browser._write_port_marker(str(self.profile_root), 1111, "T-7")
        browser._write_port_marker(str(self.profile_root), 2222)
        self.assertEqual(browser._read_port_marker(str(self.profile_root)), 2222)
        self.assertEqual(browser._read_marker_target(str(self.profile_root)), "T-7")

    def test_parse_edge_ports_takes_only_our_profile(self):
        profile = str(self.profile_root)
        lines = [
            '"C:\\fake\\msedge.exe" --remote-debugging-port=49989 --user-data-dir=%s --profile-directory=Default' % profile,
            '"C:\\fake\\msedge.exe" --remote-debugging-port=1234 --user-data-dir=C:\\Other\\profile',
            '"C:\\fake\\msedge.exe" --user-data-dir=%s' % profile,
            "C:\\fake\\msedge.exe --type=gpu-process --user-data-dir=%s" % profile,
        ]
        self.assertEqual(browser._parse_edge_ports(lines, profile), [49989])

    def test_parse_edge_ports_ignores_empty_input(self):
        self.assertEqual(browser._parse_edge_ports([], str(self.profile_root)), [])
        self.assertEqual(browser._parse_edge_ports([""], str(self.profile_root)), [])


if __name__ == "__main__":
    unittest.main()
