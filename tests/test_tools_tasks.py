"""Инструмент фоновых задач (этап 2): постановка работы в фон и отчёты.

Проверяем то, ради чего инструмент существует:

* работу в фоне модель ставит, но НЕ ждёт её — ответ приходит сразу;
* фоновая работа идёт через диспетчер, то есть через те же границы, что и
  обычная (guard, подтверждения, журнал): это главное требование владельца —
  «фон» не должен становиться лазейкой в обход песочницы;
* у фоновой задачи свой контекст: диспетчер подменяет у контекста поля процесса
  и отмены, поэтому общий контекст с диалогом затёр бы аварийный стоп;
* отчёт о завершении приходит колбэком (его ядро отправляет в окно и голосом).
"""

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core.tools import background  # noqa: E402
from core.tools import tasks as tasks_module  # noqa: E402
from core.tools.dispatch import ToolContext  # noqa: E402
from core.tools.registry import MODE_SANDBOX, REGISTRY  # noqa: E402


class TaskToolTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # В приложении встроенные инструменты регистрирует старт ядра; в тестах
        # это надо сделать самим, иначе фоновой задаче нечего запускать.
        from core.tools import register_builtin

        register_builtin()
        self.notified = []
        self.runner = background.Runner(notify=lambda text, state: self.notified.append((text, state)))
        self.factory_calls = []

        def factory(cancel_event=None):
            self.factory_calls.append(cancel_event)
            return ToolContext(
                workdir=Path(self.tmp),
                mode=MODE_SANDBOX,
                confirm=lambda text, kind: True,
                cancelled=lambda: False,
                extra={},
            )

        tasks_module.set_runner(self.runner)
        tasks_module.set_context_factory(factory)
        self.addCleanup(tasks_module.set_runner, None)
        self.addCleanup(tasks_module.set_context_factory, None)

    # --- постановка задачи -------------------------------------------------

    def test_run_answers_immediately_and_task_finishes(self):
        answer = tasks_module.background_task(
            {"action": "run", "tool": "read_file", "args": {"path": "нет.txt"}, "title": "проверка"},
            None,
        )
        self.assertIn("Взяла в фон", answer)
        self.assertIn("проверка", answer)
        # Работа короткая, но должна реально завершиться.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            items = self.runner.list()
            if items and items[0].state != background.STATE_RUNNING:
                break
            time.sleep(0.02)
        items = self.runner.list()
        self.assertTrue(items)
        self.assertNotEqual(items[0].state, background.STATE_RUNNING)
        states = [state for _text, state in self.notified]
        self.assertIn(background.STATE_RUNNING, states, "не было отчёта о старте")
        self.assertTrue(
            any(state in (background.STATE_DONE, background.STATE_ERROR) for state in states),
            "не было отчёта о завершении: %r" % (states,),
        )

    def test_run_goes_through_dispatcher_guard(self):
        """Фон не должен обходить границы: запись в системное место отклоняется и в фоне."""
        answer = tasks_module.background_task(
            {
                "action": "run",
                "tool": "write_file",
                "args": {"path": r"C:\Windows\kara.txt", "content": "x"},
                "title": "запретная запись",
            },
            None,
        )
        self.assertIn("Взяла в фон", answer)
        deadline = time.monotonic() + 5
        task = None
        while time.monotonic() < deadline:
            task = self.runner.list()[0]
            if task.state != background.STATE_RUNNING:
                break
            time.sleep(0.02)
        self.assertIsNotNone(task)
        self.assertEqual(task.state, background.STATE_DONE)
        self.assertIn("систем", task.result.lower())

    def test_run_requires_tool(self):
        self.assertIn("tool", tasks_module.background_task({"action": "run"}, None).lower())

    def test_run_unknown_tool(self):
        text = tasks_module.background_task({"action": "run", "tool": "нетакого"}, None)
        self.assertIn("не знаю", text.lower())

    def test_run_refuses_itself(self):
        text = tasks_module.background_task({"action": "run", "tool": "background_task"}, None)
        self.assertIn("саму себя", text)

    def test_run_reports_limit_refusal(self):
        """Потолок одновременных задач — человеческим текстом, а не исключением."""
        import threading

        release = threading.Event()
        limited = background.Runner(limits={"max_tasks": 1, "per_window": 10})
        limited.submit("долгая задача", lambda: (release.wait(5), "готово")[1])
        tasks_module.set_runner(limited)
        try:
            text = tasks_module.background_task(
                {"action": "run", "tool": "list_dir", "args": {}}, None
            )
        finally:
            release.set()
        self.assertIn("не могу взять", text.lower())

    def test_without_engine_answers_honestly(self):
        tasks_module.set_runner(None)
        text = tasks_module.background_task({"action": "run", "tool": "read_file"}, None)
        self.assertIn("недоступны", text.lower())

    # --- отчёты и состояния ------------------------------------------------

    def test_list_and_status(self):
        self.assertEqual(tasks_module.background_task({"action": "list"}, None), "Фоновых задач нет.")
        text = tasks_module.background_task({"action": "status"}, None)
        self.assertIn("всего", text.lower())

        tasks_module.background_task(
            {"action": "run", "tool": "read_file", "args": {"path": "нет.txt"}, "title": "лист"},
            None,
        )
        listing = tasks_module.background_task({"action": "list"}, None)
        self.assertIn("лист", listing)
        task_id = self.runner.list()[0].id
        detail = tasks_module.background_task({"action": "status", "task_id": task_id}, None)
        self.assertIn("лист", detail)

    def test_status_unknown_task(self):
        self.assertIn("не помню", tasks_module.background_task({"action": "status", "task_id": "zzz"}, None))

    def test_cancel_without_id(self):
        self.assertIn("какую", tasks_module.background_task({"action": "cancel"}, None).lower())

    def test_cancel_unknown_task(self):
        self.assertIn("нет", tasks_module.background_task({"action": "cancel", "task_id": "zzz"}, None).lower())

    def test_unknown_action(self):
        self.assertIn("не понимаю", tasks_module.background_task({"action": "прыгнуть"}, None).lower())

    def test_broken_args_are_ignored(self):
        text = tasks_module.background_task(
            {"action": "run", "tool": "list_dir", "args": "не словарь"}, None
        )
        self.assertIn("Взяла в фон", text)

    # --- контекст ----------------------------------------------------------

    def test_context_factory_gets_cancel_event(self):
        text = tasks_module.background_task(
            {"action": "run", "tool": "list_dir", "args": {}}, None
        )
        self.assertIn("Взяла в фон", text)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self.factory_calls:
            time.sleep(0.02)
        self.assertTrue(self.factory_calls, "фабрика контекста не вызывалась")
        self.assertTrue(hasattr(self.factory_calls[0], "is_set"), "фабрика не получила флаг отмены")

    def test_factory_without_flag_is_supported(self):
        """Ядро может не принимать флаг — работа всё равно должна ставиться."""
        tasks_module.set_context_factory(
            lambda: ToolContext(workdir=Path(self.tmp), mode=MODE_SANDBOX, extra={})
        )
        text = tasks_module.background_task({"action": "run", "tool": "list_dir", "args": {}}, None)
        self.assertIn("Взяла в фон", text)


class TaskToolRegistration(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            REGISTRY.unregister("background_task")
        except Exception:  # noqa: BLE001 — реестр мог быть заморожен
            pass

    def test_registers_and_exposes_schema(self):
        self._cleanup()
        tasks_module.register_task_tool()
        self.assertIsNotNone(REGISTRY.get("background_task"))
        names = [item["function"]["name"] for item in REGISTRY.schemas()]
        self.assertIn("background_task", names)
        self.assertIn("background_task", REGISTRY.summary() or "")

    def test_second_registration_is_harmless(self):
        self._cleanup()
        tasks_module.register_task_tool()
        spec = REGISTRY.get("background_task")
        tasks_module.register_task_tool()
        self.assertIs(REGISTRY.get("background_task"), spec)


class KaraBackgroundHelpers(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Швы ядра: отчёт в окно/голос и текст для трея."""

    def _kara(self):
        from core import main as main_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._loop = None
        kara._background = None
        return kara

    def test_stats_without_engine(self):
        self.assertIn("недоступны", self._kara().background_stats_text().lower())

    def test_stats_with_engine(self):
        kara = self._kara()
        engine = background.Runner(notify=lambda text, state: None)
        kara._background = engine
        self.assertIn("Пока ничего", kara.background_stats_text())
        engine.submit("проверка обновлений", lambda: "готово")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and engine.list()[0].state == background.STATE_RUNNING:
            time.sleep(0.02)
        text = kara.background_stats_text()
        self.assertIn("проверка обновлений", text)

    def test_notify_without_loop_does_not_raise(self):
        kara = self._kara()
        # Цикла нет — уведомление не отправляется и не бросает.
        self.assertIsNone(kara._background_notify("текст", background.STATE_DONE))

    def test_context_is_separate_and_carries_cancel(self):
        kara = self._kara()
        kara._tools_stopped = False
        kara.settings = {"allow_outside_paths": False}
        kara._workdir = lambda: Path(self.tmp)
        kara._access_mode = lambda: MODE_SANDBOX

        class Event:
            def __init__(self, value):
                self.value = value

            def is_set(self):
                return self.value

        ctx = kara._background_context(Event(True))
        self.assertTrue(ctx.cancelled(), "флаг отмены задачи не учтён")
        ctx2 = kara._background_context(Event(False))
        self.assertFalse(ctx2.cancelled())
        kara._tools_stopped = True
        self.assertTrue(ctx2.cancelled(), "аварийный стоп не учтён в фоне")
        self.assertFalse(ctx.user_asked, "фон не должен считаться просьбой пользователя")


if __name__ == "__main__":
    unittest.main()
