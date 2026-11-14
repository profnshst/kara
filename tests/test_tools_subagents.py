"""Субагенты (этап 3): отдельный короткий агент для длинной задачи.

Проверяем то, ради чего этап делался и что легко сломать:

* субагент работает своей историей и своим бюджетом шагов, а его отчёт
  возвращается родителю;
* его инструменты идут через ТОТ ЖЕ диспетчер, что у Кары: песочница и стоп-лист
  действуют (системный путь отклоняется);
* разрушительные команды субагенту недоступны — он не спрашивает пользователя,
  поэтому такие вызовы просто отклоняются, а не превращаются в диалог;
* вложенности нет: инструмент субагента не может быть субагентом;
* потолки соблюдаются: 2 одновременно, 8 шагов, время, 20 за сессию;
* аварийный стоп останавливает субагентов (у них свои диспетчеры).

Клиент модели поддельный: тесты герметичны и в сеть не ходят.
"""

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core.tools import register_builtin, subagents  # noqa: E402
from core.tools.dispatch import ToolContext  # noqa: E402
from core.tools.registry import MODE_SANDBOX  # noqa: E402


class FakeCall:
    def __init__(self, name, args=None, call_id="call-1"):
        self.id = call_id
        self.function = SimpleNamespace(name=name, arguments=json.dumps(args or {}))


class FakeMessage:
    def __init__(self, content="", calls=None):
        self.content = content
        self.tool_calls = calls or []


class FakeClient:
    """Клиент модели: отдаёт заранее заданные ответы и помнит запросы."""

    def __init__(self, script, gate=None):
        self.requests = []
        self._script = list(script)
        self._gate = gate
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        if self._gate is not None:
            self._gate.wait(5.0)
        message = self._script.pop(0) if self._script else FakeMessage("готово")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class SubagentTestCase(_kara_testbase.KaraTestCase):
    def setUp(self):
        super().setUp()
        register_builtin()
        subagents.set_runner(None)
        self.addCleanup(subagents.set_runner, None)
        self.notices = []
        #: Клиенты, созданные фабрикой: у каждого субагента СВОЙ, иначе они
        #: разберут один сценарий ответов на двоих (это ломало тесты отмены).
        self.clients = []

    def make_runner(self, script, *, limits=None, gate=None, **kwargs):
        def client_factory():
            client = FakeClient(list(script), gate=gate)
            self.clients.append(client)
            return client

        def factory(cancel_event=None):
            return ToolContext(
                workdir=Path(self.tmp),
                mode=MODE_SANDBOX,
                # Ядро обычно даёт сюда настоящий запрос подтверждения; движок
                # субагентов обязан перекрыть его отказом (проверяем отдельно).
                confirm=lambda text, kind: True,
                cancelled=(lambda: cancel_event.is_set()) if cancel_event is not None else (lambda: False),
                extra={},
            )

        return subagents.Runner(
            client_factory=client_factory,
            context_factory=factory,
            notify=lambda text, state: self.notices.append((text, state)),
            limits=limits,
            **kwargs,
        )

    def tool_messages(self, index: int = 0) -> list:
        """Сообщения с результатами инструментов, ушедшие модели."""
        if index >= len(self.clients):
            return []
        return [
            item
            for request in self.clients[index].requests
            for item in request["messages"]
            if item.get("role") == "tool"
        ]


class LoopTests(SubagentTestCase, unittest.TestCase):
    def test_text_answer_becomes_report(self):
        runner = self.make_runner([FakeMessage("Проверила: расхождений нет.")])
        report = runner.wait(runner.submit("проверь файлы", "проверка"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_DONE)
        self.assertIn("расхождений нет", report.result)
        self.assertEqual(report.steps, 1)
        states = [state for _text, state in self.notices]
        self.assertIn(subagents.STATE_RUNNING, states, "нет уведомления о старте")
        self.assertIn(subagents.STATE_DONE, states, "нет уведомления о финише")

    def test_tool_result_goes_back_to_model(self):
        target = Path(self.tmp) / "данные.txt"
        target.write_text("строка-маркер", encoding="utf-8")
        runner = self.make_runner(
            [
                FakeMessage(calls=[FakeCall("read_file", {"path": str(target)})]),
                FakeMessage("В файле одна строка."),
            ]
        )
        report = runner.wait(runner.submit("прочитай файл", "чтение"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_DONE)
        self.assertEqual(report.steps, 2)
        tool_messages = self.tool_messages()
        self.assertTrue(tool_messages, "результат инструмента не вернулся модели")
        self.assertIn("строка-маркер", tool_messages[0]["content"])

    def test_guard_still_applies_to_subagent(self):
        """Читать субагент может и системный файл, а разрушать систему — нет."""
        runner = self.make_runner(
            [
                FakeMessage(calls=[FakeCall("read_file", {"path": r"C:\Windows\win.ini"})]),
                FakeMessage(
                    calls=[
                        FakeCall(
                            "run_command",
                            {"command": r'del /q "C:\Windows\win.ini"'},
                        )
                    ]
                ),
                FakeMessage("Готово."),
            ]
        )
        runner.wait(runner.submit("проверь границы"), timeout=5)
        tool_messages = self.tool_messages()
        self.assertTrue(tool_messages)
        self.assertNotIn("вне рабочей", tool_messages[0]["content"].lower(),
                         "чтение свободно везде: %r" % tool_messages[0]["content"][:160])
        refusal = tool_messages[-1]["content"].lower()
        self.assertTrue(
            any(word in refusal for word in
                ("систем", "опасн", "читающие", "не выполняю", "запрещ", "нельзя")),
            "разрушение системы не отклонено: %r" % tool_messages[-1]["content"][:160],
        )

    def test_destructive_command_is_refused_without_asking_user(self):
        victim = Path(self.tmp) / "важное.txt"
        victim.write_text("не трогать", encoding="utf-8")
        runner = self.make_runner(
            [
                FakeMessage(calls=[FakeCall("run_command", {"command": "del %s" % victim})]),
                FakeMessage("Команда недоступна."),
            ]
        )
        runner.wait(runner.submit("удали файл"), timeout=5)
        tool_messages = self.tool_messages()
        self.assertTrue(tool_messages)
        self.assertIn("недоступн", tool_messages[0]["content"].lower())
        self.assertTrue(victim.exists(), "разрушительная команда всё-таки выполнилась")

    def test_user_confirmation_never_reaches_subagent(self):
        """Даже если ядро даёт «разрешающий» confirm, субагент его не использует."""
        runner = self.make_runner(
            [
                FakeMessage(calls=[FakeCall("run_command", {"command": "echo привет > файл.txt"})]),
                FakeMessage("готово"),
            ]
        )
        runner.wait(runner.submit("запиши файл"), timeout=5)
        self.assertFalse(
            (Path(self.tmp) / "файл.txt").exists(),
            "запись через редирект (разрушительное) не должна выполняться субагентом",
        )

    def test_unknown_tool_is_explained(self):
        runner = self.make_runner(
            [
                FakeMessage(calls=[FakeCall("browser", {"action": "open"})]),
                FakeMessage("Браузера у меня нет."),
            ]
        )
        runner.wait(runner.submit("открой сайт"), timeout=5)
        tool_messages = self.tool_messages()
        self.assertIn("недоступен", tool_messages[0]["content"].lower())
        self.assertIn("read_file", tool_messages[0]["content"])

    def test_subagent_cannot_spawn_subagent(self):
        self.assertNotIn("subagent_task", subagents.TOOLS_WHITELIST)
        runner = self.make_runner(
            [
                FakeMessage(calls=[FakeCall("subagent_task", {"action": "run", "task": "ещё"})]),
                FakeMessage("Вложенность недоступна."),
            ]
        )
        runner.wait(runner.submit("запусти субагента"), timeout=5)
        tool_messages = self.tool_messages()
        self.assertIn("недоступен", tool_messages[0]["content"].lower())

    def test_step_limit_is_reported(self):
        script = [
            FakeMessage(calls=[FakeCall("list_dir", {}, call_id="c%d" % index)])
            for index in range(subagents.MAX_STEPS + 3)
        ]
        runner = self.make_runner(script, limits=subagents.Limits(steps=2))
        report = runner.wait(runner.submit("работай вечно"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_TIMEOUT)
        self.assertIn("шаг", report.error)

    def test_time_limit_is_reported(self):
        # Лимит заведомо просрочен (отрицательный): проверяем саму ветку
        # «не уложился», не завися от разрешения системных часов.
        runner = self.make_runner([FakeMessage("поздно")], limits=subagents.Limits(seconds=-1.0))
        report = runner.wait(runner.submit("долгая задача"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_TIMEOUT)
        self.assertIn("не уложился", report.error)

    def test_empty_answer_is_an_error(self):
        runner = self.make_runner([FakeMessage("")])
        report = runner.wait(runner.submit("молчи"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_ERROR)
        self.assertIn("пустой", report.error)

    def test_client_failure_is_human(self):
        def broken():
            raise subagents.SubagentError("Нет ключа API — субагент не может работать.")

        runner = subagents.Runner(
            client_factory=broken,
            context_factory=lambda event=None: ToolContext(workdir=Path(self.tmp), mode=MODE_SANDBOX),
        )
        report = runner.wait(runner.submit("что-нибудь"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_ERROR)
        self.assertIn("ключ", report.error.lower())

    def test_broken_arguments_do_not_break_loop(self):
        call = FakeCall("read_file")
        call.function.arguments = "{это не json"
        runner = self.make_runner([FakeMessage(calls=[call]), FakeMessage("готово")])
        report = runner.wait(runner.submit("сломанные аргументы"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_DONE)

    def test_context_factory_without_event_is_supported(self):
        client = FakeClient([FakeMessage("готово")])
        runner = subagents.Runner(
            client_factory=lambda: client,
            context_factory=lambda: ToolContext(workdir=Path(self.tmp), mode=MODE_SANDBOX),
        )
        report = runner.wait(runner.submit("проверка"), timeout=5)
        self.assertEqual(report.state, subagents.STATE_DONE)


class LimitTests(SubagentTestCase, unittest.TestCase):
    def test_running_limit(self):
        gate = threading.Event()
        runner = self.make_runner([FakeMessage("готово")], limits=subagents.Limits(running=1), gate=gate)
        first = runner.submit("первая")
        with self.assertRaises(subagents.SubagentError) as ctx:
            runner.submit("вторая")
        self.assertIn("уже работают", str(ctx.exception).lower())
        gate.set()
        runner.wait(first, timeout=5)

    def test_session_limit(self):
        runner = self.make_runner(
            [FakeMessage("раз"), FakeMessage("два")], limits=subagents.Limits(per_session=1)
        )
        runner.wait(runner.submit("первая"), timeout=5)
        with self.assertRaises(subagents.SubagentError) as ctx:
            runner.submit("вторая")
        self.assertIn("потолок", str(ctx.exception).lower())

    def test_empty_task_is_refused(self):
        runner = self.make_runner([])
        with self.assertRaises(subagents.SubagentError):
            runner.submit("   ")

    def test_cancel_stops_the_loop(self):
        gate = threading.Event()
        runner = self.make_runner(
            [FakeMessage(calls=[FakeCall("list_dir", {})]), FakeMessage("поздно")], gate=gate
        )
        subagent_id = runner.submit("долгая работа")
        runner.cancel(subagent_id)
        gate.set()
        report = runner.wait(subagent_id, timeout=5)
        self.assertEqual(report.state, subagents.STATE_CANCELLED)

    def test_cancel_all_stops_everyone(self):
        gate = threading.Event()
        runner = self.make_runner(
            [FakeMessage(calls=[FakeCall("list_dir", {})]), FakeMessage("поздно")], gate=gate
        )
        first = runner.submit("первая")
        second = runner.submit("вторая")
        self.assertEqual(runner.cancel_all(), 2)
        gate.set()
        states = {runner.wait(first, timeout=5).state, runner.wait(second, timeout=5).state}
        self.assertEqual(states, {subagents.STATE_CANCELLED})

    def test_cancel_unknown_and_finished(self):
        runner = self.make_runner([FakeMessage("готово")])
        self.assertIn("нет", runner.cancel("нет-такого").lower())
        subagent_id = runner.submit("быстрая")
        runner.wait(subagent_id, timeout=5)
        self.assertIn("уже", runner.cancel(subagent_id).lower())

    def test_stats_and_list(self):
        runner = self.make_runner([FakeMessage("готово")])
        subagent_id = runner.submit("одна", "проверка")
        runner.wait(subagent_id, timeout=5)
        stats = runner.stats()
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["done"], 1)
        self.assertEqual(stats["running"], 0)
        items = runner.list()
        self.assertEqual(items[0].title, "проверка")
        self.assertEqual(runner.get(subagent_id).result, "готово")
        self.assertIsNone(runner.get("нет-такого"))


class ToolTests(SubagentTestCase, unittest.TestCase):
    def _runner(self, script=None):
        runner = self.make_runner(script or [FakeMessage("отчёт от субагента")])
        subagents.set_runner(runner)
        return runner

    def test_run_waits_and_returns_report(self):
        self._runner()
        text = subagents.subagent_task({"action": "run", "task": "проверь папку", "title": "проверка"})
        self.assertIn("отчёт от субагента", text)
        self.assertIn("проверка", text)

    def test_run_without_wait_returns_immediately(self):
        gate = threading.Event()
        runner = self.make_runner([FakeMessage("поздно")], gate=gate)
        subagents.set_runner(runner)
        text = subagents.subagent_task({"action": "run", "task": "долгая", "wait": False})
        self.assertIn("Отчёт придёт сам", text)
        gate.set()

    def test_run_without_task(self):
        self._runner()
        self.assertIn("поручить", subagents.subagent_task({"action": "run"}).lower())

    def test_run_hits_limit_with_human_text(self):
        gate = threading.Event()
        runner = self.make_runner([FakeMessage("готово")], limits=subagents.Limits(running=1), gate=gate)
        subagents.set_runner(runner)
        subagents.subagent_task({"action": "run", "task": "первая", "wait": False})
        text = subagents.subagent_task({"action": "run", "task": "вторая", "wait": False})
        self.assertIn("уже работают", text.lower())
        gate.set()

    def test_list_status_cancel(self):
        runner = self._runner()
        self.assertIn("не запускала", subagents.subagent_task({"action": "list"}))
        self.assertIn("всего", subagents.subagent_task({"action": "status"}))
        subagent_id = runner.submit("одна", "проверка")
        runner.wait(subagent_id, timeout=5)
        listing = subagents.subagent_task({"action": "list"})
        self.assertIn("проверка", listing)
        self.assertIn("отчёт", subagents.subagent_task({"action": "status", "task_id": subagent_id}).lower())
        self.assertIn("не помню", subagents.subagent_task({"action": "status", "task_id": "нет"}))
        self.assertIn("нет", subagents.subagent_task({"action": "cancel", "task_id": "нет"}).lower())
        self.assertIn("какого", subagents.subagent_task({"action": "cancel"}).lower())

    def test_unknown_action_and_broken_args(self):
        self._runner()
        self.assertIn("не понимаю", subagents.subagent_task({"action": "спеть"}).lower())
        for args in (None, [], "строка", 42):
            self.assertTrue(subagents.subagent_task(args))

    def test_without_runner(self):
        subagents.set_runner(None)
        self.assertIn("недоступны", subagents.subagent_task({"action": "run", "task": "x"}).lower())

    def test_registration_is_idempotent(self):
        subagents.register_tool()
        first = subagents.REGISTRY.get("subagent_task")
        subagents.register_tool()
        self.assertIs(subagents.REGISTRY.get("subagent_task"), first)
        self.assertEqual(first.mode, "read")
        self.assertEqual(first.category, "system")

    def test_schemas_are_limited_to_whitelist(self):
        names = [item["function"]["name"] for item in subagents.tool_schemas()]
        self.assertTrue(names)
        for name in names:
            self.assertIn(name, subagents.TOOLS_WHITELIST)

    def test_system_prompt_forbids_questions_and_mentions_tools(self):
        prompt = subagents.SYSTEM_PROMPT
        self.assertIn("read_file", prompt)
        self.assertIn("Не задавай вопросов", prompt)
        self.assertIn(str(subagents.MAX_STEPS), prompt.format(steps=subagents.MAX_STEPS))


class KaraWiringTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Швы ядра: текст для трея и остановка субагентов аварийным стопом."""

    def _kara(self):
        from core import main as main_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._subagents = None
        kara._background = None
        kara._tools_stopped = False
        kara._dispatcher = None
        kara._tool_process = None
        kara.settings = {}
        kara.note_problem = lambda *args, **kwargs: None
        return kara

    def test_stats_without_engine(self):
        self.assertIn("недоступны", self._kara().subagent_stats_text().lower())

    def test_stats_with_engine(self):
        kara = self._kara()
        engine = subagents.Runner(
            client_factory=lambda: FakeClient([FakeMessage("готово")]),
            context_factory=lambda event=None: ToolContext(workdir=Path(self.tmp), mode=MODE_SANDBOX),
        )
        kara._subagents = engine
        self.assertIn("Пока никого", kara.subagent_stats_text())
        subagent_id = engine.submit("проверка папки", "проверка папки")
        engine.wait(subagent_id, timeout=5)
        self.assertIn("проверка папки", kara.subagent_stats_text())

    def test_emergency_stop_cancels_subagents(self):
        kara = self._kara()
        engine = subagents.Runner(
            client_factory=lambda: FakeClient([FakeMessage("готово")]),
            context_factory=lambda event=None: ToolContext(workdir=Path(self.tmp), mode=MODE_SANDBOX),
        )
        kara._subagents = engine
        gate = threading.Event()
        engine._client_factory = lambda: FakeClient(
            [FakeMessage(calls=[FakeCall("list_dir", {})]), FakeMessage("поздно")], gate=gate
        )
        subagent_id = engine.submit("долгая")
        kara.emergency_stop("тест")
        gate.set()
        report = engine.wait(subagent_id, timeout=5)
        self.assertEqual(report.state, subagents.STATE_CANCELLED)

    def test_tray_item_present(self):
        import asyncio

        import pystray

        from core import tray

        captured = {}

        class FakeIcon:
            def __init__(self, name, image, title, menu):
                captured["menu"] = menu

            def run(self, setup=None):
                return None

        class ImmediateThread(threading.Thread):
            def start(self):
                return None

        kara = self._kara()
        kara.bridge = SimpleNamespace(sent=[], notes=lambda: [])
        kara.settings = {"ptt_key": "f9", "see_hotkey": "f10", "clip_hotkey": "f8",
                         "chat_key": "v", "tts_volume": 0.8, "ptt_mouse": 0}
        kara._events = asyncio.Queue()
        kara.llm = SimpleNamespace(cleared=0)
        import shutil

        icon_dir = self.project / "assets" / "icon"
        icon_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            _kara_testbase.PROJECT_ROOT / "assets" / "icon" / "tray_icon.png",
            icon_dir / "tray_icon.png",
        )
        loop = asyncio.new_event_loop()
        try:
            with mock.patch.object(pystray, "Icon", FakeIcon), mock.patch(
                "threading.Thread", ImmediateThread
            ):
                tray.start_tray(kara, loop)
        finally:
            loop.close()
        labels = {str(item.text) for item in captured["menu"]}
        # Субагенты переехали из трея в окно «Настройки…» (вкладка «Задачи и плагины»).
        self.assertNotIn("Субагенты…", labels, "пункт должен был переехать в настройки")
        from core import settings_ui

        self.assertIn("Задачи и плагины", [title for title, _ in settings_ui.TABS])
        self.assertTrue(callable(settings_ui.do_show_subagents))


if __name__ == "__main__":
    unittest.main()
