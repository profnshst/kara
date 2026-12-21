# -*- coding: utf-8 -*-
"""Тесты этапа 2 (task-22): движок фоновых задач и загрузчик плагинов.

Герметично: ни сети, ни записи в настоящий %LOCALAPPDATA%\\Kara (KaraTestCase
уводит DATA_DIR во временный каталог), ни правок основного реестра — тесты
плагинов работают со своим экземпляром Registry.
"""

import dataclasses
import inspect
import logging
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase

from core import paths
from core.tools import background as bg
from core.tools import plugins
from core.tools import registry as registry_module
from core.tools.registry import REGISTRY, Registry, ToolError, ToolSpec, register

# Логи движка в тестах не должны сорить в вывод; точечные проверки — assertLogs.
logging.getLogger("kara.tools.background").setLevel(logging.CRITICAL)
logging.getLogger("kara.tools.plugins").setLevel(logging.CRITICAL)


def _wait_until(condition, timeout=3.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(interval)
    return bool(condition())


def _simple_spec(name, handler=None, **kwargs):
    return ToolSpec(
        name=name,
        description="Тестовый инструмент.",
        parameters={"type": "object", "properties": {}},
        handler=handler or (lambda args, ctx: "ок"),
        **kwargs,
    )


# --- константы и форма интерфейса -------------------------------------------


class ContractTests(KaraTestCase, unittest.TestCase):
    def test_background_constants_are_frozen(self):
        self.assertEqual(bg.MAX_TASKS, 3)
        self.assertEqual(bg.MAX_PER_10MIN, 10)
        self.assertEqual(bg.MAX_LIFETIME, 20 * 3600)
        self.assertEqual(bg.TASK_TIMEOUT, 1800.0)

    def test_plugin_dir_name_is_frozen(self):
        self.assertEqual(plugins.PLUGIN_DIR_NAME, "plugins")

    def test_background_error_is_runtime_error(self):
        self.assertTrue(issubclass(bg.BackgroundError, RuntimeError))

    def test_task_is_dataclass_with_frozen_fields(self):
        self.assertTrue(dataclasses.is_dataclass(bg.Task))
        self.assertEqual(
            [item.name for item in dataclasses.fields(bg.Task)],
            ["id", "title", "state", "started", "finished", "result", "error"],
        )

    def test_states_are_distinct(self):
        states = {bg.STATE_RUNNING, bg.STATE_DONE, bg.STATE_ERROR,
                  bg.STATE_CANCELLED, bg.STATE_TIMEOUT}
        self.assertEqual(len(states), 5)

    def test_runner_public_interface(self):
        for name in ("submit", "get", "list", "cancel", "cancel_all", "stats", "wait"):
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(bg.Runner, name)))

    def test_runner_does_not_take_core(self):
        """Поток не держит ссылку на ядро: в движок передаётся только notify."""
        parameters = list(inspect.signature(bg.Runner.__init__).parameters)
        self.assertEqual(parameters, ["self", "notify", "limits", "clock"])

    def test_background_module_has_no_process_or_network_code(self):
        source = Path(bg.__file__).read_text(encoding="utf-8")
        for banned in ("subprocess", "urllib", "socket", "requests", "asyncio",
                       "core.bridge", "core.llm", "core.main"):
            with self.subTest(banned=banned):
                self.assertNotIn(banned, source)

    def test_plugins_module_has_no_network_code(self):
        source = Path(plugins.__file__).read_text(encoding="utf-8")
        for banned in ("urllib", "requests", "http.client", "socket", "subprocess"):
            with self.subTest(banned=banned):
                self.assertNotIn(banned, source)


class LimitsTests(KaraTestCase, unittest.TestCase):
    def test_defaults(self):
        limits = bg.normalize_limits(None)
        self.assertEqual(limits.max_tasks, bg.MAX_TASKS)
        self.assertEqual(limits.per_window, bg.MAX_PER_10MIN)
        self.assertEqual(limits.window, bg.WINDOW_SECONDS)
        self.assertEqual(limits.task_timeout, bg.TASK_TIMEOUT)
        self.assertEqual(limits.max_lifetime, bg.MAX_LIFETIME)

    def test_partial_dict_keeps_defaults(self):
        limits = bg.normalize_limits({"max_tasks": 1})
        self.assertEqual(limits.max_tasks, 1)
        self.assertEqual(limits.per_window, bg.MAX_PER_10MIN)

    def test_limits_instance_passes_through(self):
        custom = bg.Limits(max_tasks=1, per_window=2, window=5.0,
                           task_timeout=1.0, max_lifetime=10.0)
        self.assertIs(bg.normalize_limits(custom), custom)

    def test_unknown_field_refused(self):
        with self.assertRaises(bg.BackgroundError) as ctx:
            bg.normalize_limits({"max_tasks": 1, "hacked": 5})
        self.assertIn("hacked", str(ctx.exception))

    def test_bad_values_refused(self):
        for bad in ({"max_tasks": 0}, {"max_tasks": -1}, {"max_tasks": "3"},
                    {"max_tasks": True}, {"per_window": 0}, {"window": 0},
                    {"task_timeout": 0}, {"max_lifetime": -5}, {"window": "10"}):
            with self.subTest(bad=bad):
                with self.assertRaises(bg.BackgroundError):
                    bg.normalize_limits(bad)

    def test_wrong_type_refused(self):
        with self.assertRaises(bg.BackgroundError):
            bg.normalize_limits(42)

    def test_runner_exposes_limits(self):
        runner = bg.Runner(limits={"max_tasks": 2})
        self.assertEqual(runner.limits.max_tasks, 2)


# --- движок: обычная работа -------------------------------------------------


class RunnerCoreTests(KaraTestCase, unittest.TestCase):
    def test_submit_runs_work_and_stores_result(self):
        runner = bg.Runner()
        task_id = runner.submit("Проверить обновления", lambda: "Обновлений нет")
        self.assertIsInstance(task_id, str)
        task = runner.wait(task_id, 3)
        self.assertIsNotNone(task)
        self.assertEqual(task.state, bg.STATE_DONE)
        self.assertEqual(task.result, "Обновлений нет")
        self.assertEqual(task.error, "")
        self.assertGreater(task.finished, 0)
        self.assertGreaterEqual(task.seconds, 0)

    def test_notify_gets_start_and_finish_in_order(self):
        events = []
        runner = bg.Runner(notify=lambda text, state: events.append((text, state)))
        task_id = runner.submit("Собрать отчёт", lambda: "готово")
        runner.wait(task_id, 3)
        self.assertEqual([state for _, state in events], [bg.STATE_RUNNING, bg.STATE_DONE])
        self.assertIn("запущена", events[0][0])
        self.assertIn("Собрать отчёт", events[0][0])
        self.assertIn("готова", events[1][0])
        self.assertIn("готово", events[1][0])

    def test_error_inside_work_is_stored_not_raised(self):
        events = []
        runner = bg.Runner(notify=lambda text, state: events.append((text, state)))

        def boom():
            raise ValueError("файл занят")

        task_id = runner.submit("Сломать", boom)  # не бросает
        task = runner.wait(task_id, 3)
        self.assertEqual(task.state, bg.STATE_ERROR)
        self.assertIn("ValueError", task.error)
        self.assertIn("файл занят", task.error)
        self.assertEqual(task.result, "")
        self.assertIn("не удалась", events[-1][0])
        self.assertIn("файл занят", events[-1][0])

    def test_non_string_result_is_converted(self):
        runner = bg.Runner()
        self.assertEqual(runner.wait(runner.submit("Число", lambda: 42), 3).result, "42")
        self.assertEqual(runner.wait(runner.submit("None", lambda: None), 3).result, "")

    def test_empty_result_notice(self):
        events = []
        runner = bg.Runner(notify=lambda text, state: events.append(text))
        runner.wait(runner.submit("Пусто", lambda: ""), 3)
        self.assertIn("готова.", events[-1])

    def test_work_with_cancel_flag(self):
        runner = bg.Runner()
        seen = {}

        def work(cancel_event):
            seen["event"] = cancel_event
            return "с флагом"

        task_id = runner.submit("С флагом", work)
        task = runner.wait(task_id, 3)
        self.assertEqual(task.result, "с флагом")
        self.assertIsInstance(seen["event"], threading.Event)

    def test_work_without_arguments(self):
        runner = bg.Runner()
        task = runner.wait(runner.submit("Без аргументов", lambda: "ок"), 3)
        self.assertEqual(task.result, "ок")

    def test_work_with_varargs(self):
        runner = bg.Runner()
        task = runner.wait(runner.submit("Varargs", lambda *args: "получено %d" % len(args)), 3)
        self.assertEqual(task.result, "получено 1")

    def test_work_with_optional_argument(self):
        runner = bg.Runner()

        def work(cancel_event=None):
            return "флаг есть" if cancel_event is not None else "флага нет"

        self.assertEqual(runner.wait(runner.submit("Опция", work), 3).result, "флаг есть")

    def test_closure_with_default_argument_is_not_given_event(self):
        """Лямбда с параметром по умолчанию — это замыкание, а не флаг отмены."""
        runner = bg.Runner()
        for index in (3, 7):
            task = runner.wait(
                runner.submit("Замыкание %d" % index, lambda i=index: "число %d" % i), 3
            )
            self.assertEqual(task.state, bg.STATE_DONE)
            self.assertEqual(task.result, "число %d" % index)

    def test_single_required_parameter_gets_event(self):
        runner = bg.Runner()
        received = {}

        def work(value):
            received["type"] = type(value).__name__
            return "ок"

        self.assertEqual(runner.wait(runner.submit("Один параметр", work), 3).result, "ок")
        self.assertEqual(received["type"], "Event")

    def test_empty_title_refused(self):
        runner = bg.Runner()
        for bad in ("", "   ", None):
            with self.subTest(bad=bad):
                with self.assertRaises(bg.BackgroundError):
                    runner.submit(bad, lambda: "x")

    def test_long_title_is_clipped(self):
        runner = bg.Runner()
        task_id = runner.submit("Ж" * 500, lambda: "ок")
        task = runner.wait(task_id, 3)
        self.assertEqual(len(task.title), bg.MAX_TITLE_CHARS)

    def test_title_whitespace_is_squeezed(self):
        runner = bg.Runner()
        task = runner.wait(runner.submit("  Проверить \n обновления  ", lambda: "ок"), 3)
        self.assertEqual(task.title, "Проверить обновления")

    def test_work_must_be_callable(self):
        runner = bg.Runner()
        for bad in (None, "не функция", 42):
            with self.subTest(bad=bad):
                with self.assertRaises(bg.BackgroundError):
                    runner.submit("Задача", bad)

    def test_ids_are_unique(self):
        runner = bg.Runner()
        first = runner.submit("Первая", lambda: "1")
        second = runner.submit("Вторая", lambda: "2")
        self.assertNotEqual(first, second)
        runner.wait(first, 3)
        runner.wait(second, 3)

    def test_get_returns_copy(self):
        runner = bg.Runner()
        task_id = runner.submit("Копия", lambda: "итог")
        runner.wait(task_id, 3)
        first = runner.get(task_id)
        first.result = "подменили снаружи"
        self.assertEqual(runner.get(task_id).result, "итог")

    def test_get_unknown_is_none(self):
        self.assertIsNone(bg.Runner().get("нет-такой"))

    def test_get_accepts_str_only(self):
        runner = bg.Runner()
        self.assertIsNone(runner.get(None))
        self.assertIsNone(runner.get(42))

    def test_worker_threads_are_daemon(self):
        runner = bg.Runner()
        hold = threading.Event()
        task_id = runner.submit("Держу поток", lambda: (hold.wait(3), "ок")[1])
        try:
            self.assertTrue(_wait_until(
                lambda: any(t.name.startswith("kara-bg-") and t.daemon
                            for t in threading.enumerate())
            ))
            names = [t.name for t in threading.enumerate()]
            self.assertTrue(any(name.startswith("kara-bg-") for name in names))
        finally:
            hold.set()
        runner.wait(task_id, 3)

    def test_monitor_thread_appears_and_goes_away(self):
        runner = bg.Runner()
        hold = threading.Event()
        task_id = runner.submit("Сторож", lambda: (hold.wait(3), "ок")[1])
        try:
            self.assertTrue(_wait_until(lambda: runner._monitor is not None))
            self.assertTrue(runner._monitor.daemon)
        finally:
            hold.set()
        runner.wait(task_id, 3)
        self.assertTrue(_wait_until(lambda: runner._monitor is None))

    def test_seconds_counts_time(self):
        runner = bg.Runner()
        task = runner.wait(runner.submit("Медленная", lambda: time.sleep(0.05) or "ок"), 3)
        self.assertGreaterEqual(task.seconds, 0.04)


# --- движок: отмена ---------------------------------------------------------


class RunnerCancelTests(KaraTestCase, unittest.TestCase):
    def _blocked_runner(self, notify=None):
        runner = bg.Runner(notify=notify)
        hold = threading.Event()
        task_id = runner.submit("Долгая", lambda: (hold.wait(5), "дошла до конца")[1])
        self.assertTrue(_wait_until(lambda: runner.stats()["running"] == 1))
        return runner, task_id, hold

    def test_cancel_running_sets_flag_and_state(self):
        events = []
        runner, task_id, hold = self._blocked_runner(lambda text, state: events.append((text, state)))
        try:
            text = runner.cancel(task_id)
            self.assertIn("Отменяю", text)
            task = runner.get(task_id)
            self.assertEqual(task.state, bg.STATE_CANCELLED)
            self.assertGreater(task.finished, 0)
            self.assertTrue(events[-1][0].endswith("отменена."))
            self.assertEqual(events[-1][1], bg.STATE_CANCELLED)
            self.assertEqual(runner.stats()["running"], 0)
        finally:
            hold.set()
        self.assertTrue(_wait_until(lambda: runner._running == set()))

    def test_cancelled_work_ignoring_flag_keeps_cancelled_state(self):
        runner = bg.Runner()
        hold = threading.Event()
        task_id = runner.submit("Упрямая", lambda: (hold.wait(5), "всё равно работала")[1])
        try:
            self.assertTrue(_wait_until(lambda: runner.stats()["running"] == 1))
            runner.cancel(task_id)
        finally:
            hold.set()
        time.sleep(0.1)
        task = runner.get(task_id)
        self.assertEqual(task.state, bg.STATE_CANCELLED)
        self.assertEqual(task.result, "")

    def test_cancel_finished_task(self):
        runner = bg.Runner()
        task_id = runner.submit("Быстрая", lambda: "ок")
        runner.wait(task_id, 3)
        text = runner.cancel(task_id)
        self.assertIn("уже готова", text)
        self.assertEqual(runner.get(task_id).state, bg.STATE_DONE)

    def test_cancel_unknown_task(self):
        text = bg.Runner().cancel("нет-такой")
        self.assertIn("такой задачи нет", text.lower())

    def test_cancel_all(self):
        runner = bg.Runner()
        hold = threading.Event()
        ids = [runner.submit("Поток %d" % i, lambda: (hold.wait(5), "ок")[1]) for i in range(2)]
        try:
            self.assertTrue(_wait_until(lambda: runner.stats()["running"] == 2))
            self.assertEqual(runner.cancel_all(), 2)
            self.assertEqual(runner.stats()["running"], 0)
            for task_id in ids:
                self.assertEqual(runner.get(task_id).state, bg.STATE_CANCELLED)
            self.assertEqual(runner.cancel_all(), 0)
        finally:
            hold.set()

    def test_cancel_all_without_tasks(self):
        self.assertEqual(bg.Runner().cancel_all(), 0)


# --- движок: лимиты ---------------------------------------------------------


class RunnerLimitTests(KaraTestCase, unittest.TestCase):
    def test_concurrent_limit(self):
        runner = bg.Runner(limits={"max_tasks": 1})
        hold = threading.Event()
        first = runner.submit("Первая", lambda: (hold.wait(5), "ок")[1])
        try:
            self.assertTrue(_wait_until(lambda: runner.stats()["running"] == 1))
            with self.assertRaises(bg.BackgroundError) as ctx:
                runner.submit("Вторая", lambda: "ок")
            message = str(ctx.exception)
            self.assertIn("уже выполняется 1 из 1", message)
            self.assertIn("Дождись", message)
        finally:
            hold.set()
        runner.wait(first, 3)
        self.assertTrue(_wait_until(lambda: runner.stats()["running"] == 0))
        late = runner.submit("После освобождения", lambda: "ок")
        self.assertEqual(runner.wait(late, 3).state, bg.STATE_DONE)

    def test_window_limit(self):
        runner = bg.Runner(limits={"per_window": 2, "window": 600})
        for index in range(2):
            runner.wait(runner.submit("Задача %d" % index, lambda: "ок"), 3)
        with self.assertRaises(bg.BackgroundError) as ctx:
            runner.submit("Третья", lambda: "ок")
        message = str(ctx.exception)
        self.assertIn("потолок", message)
        self.assertIn("2 задач", message)
        self.assertIn("10 мин", message)

    def test_window_releases_after_time(self):
        now = [1000.0]
        runner = bg.Runner(limits={"per_window": 2, "window": 600}, clock=lambda: now[0])
        for index in range(2):
            runner.wait(runner.submit("Задача %d" % index, lambda: "ок"), 3)
        with self.assertRaises(bg.BackgroundError):
            runner.submit("Третья", lambda: "ок")
        now[0] += 601
        late = runner.submit("После окна", lambda: "ок")
        self.assertEqual(runner.wait(late, 3).state, bg.STATE_DONE)

    def test_limits_are_independent_per_runner(self):
        first = bg.Runner(limits={"max_tasks": 1})
        second = bg.Runner(limits={"max_tasks": 1})
        hold = threading.Event()
        try:
            first.submit("Первая", lambda: (hold.wait(5), "ок")[1])
            self.assertTrue(_wait_until(lambda: first.stats()["running"] == 1))
            self.assertEqual(second.stats()["running"], 0)
            task_id = second.submit("Чужая", lambda: "ок")
            self.assertEqual(second.wait(task_id, 3).state, bg.STATE_DONE)
        finally:
            hold.set()


# --- движок: таймаут и срок жизни -------------------------------------------


class RunnerLifecycleTests(KaraTestCase, unittest.TestCase):
    def test_task_timeout_marks_and_notifies(self):
        events = []
        runner = bg.Runner(limits={"task_timeout": 0.15},
                           notify=lambda text, state: events.append((text, state)))
        task_id = runner.submit("Слишком долгая", lambda: time.sleep(0.6) or "поздно")
        self.assertTrue(_wait_until(lambda: runner.get(task_id).state == bg.STATE_TIMEOUT))
        task = runner.get(task_id)
        self.assertEqual(task.state, bg.STATE_TIMEOUT)
        self.assertIn("не уложилась", task.error)
        self.assertGreater(task.finished, 0)
        self.assertEqual(runner.stats()["running"], 0)
        self.assertTrue(any(state == bg.STATE_TIMEOUT and "не уложилась" in text
                            for text, state in events))
        # Поздний результат не перетирает решение движка.
        time.sleep(0.7)
        self.assertEqual(runner.get(task_id).state, bg.STATE_TIMEOUT)
        self.assertEqual(runner.get(task_id).result, "")
        self.assertFalse(any(state == bg.STATE_DONE for _, state in events))

    def test_timeout_requests_cancellation(self):
        runner = bg.Runner(limits={"task_timeout": 0.1})
        seen = threading.Event()

        def work(cancel_event):
            for _ in range(100):
                if cancel_event.is_set():
                    seen.set()
                    return "остановилась"
                time.sleep(0.01)
            return "не заметила"

        runner.submit("Проверяет флаг", work)
        self.assertTrue(seen.wait(3), "флаг отмены не выставлен по таймауту")

    def test_records_are_forgotten_after_lifetime(self):
        runner = bg.Runner(limits={"max_lifetime": 0.05})
        task_id = runner.submit("Короткая жизнь", lambda: "ок")
        self.assertEqual(runner.wait(task_id, 3).state, bg.STATE_DONE)
        self.assertTrue(_wait_until(lambda: runner.get(task_id) is None))
        self.assertEqual(runner.stats()["tasks"], 0)
        self.assertEqual(runner.list(), [])

    def test_lifetime_keeps_recent_records(self):
        runner = bg.Runner()
        task_id = runner.submit("Живёт долго", lambda: "ок")
        runner.wait(task_id, 3)
        self.assertIsNotNone(runner.get(task_id))


# --- движок: отчёты ---------------------------------------------------------


class RunnerReportTests(KaraTestCase, unittest.TestCase):
    def test_list_and_stats_agree(self):
        runner = bg.Runner()
        ok = runner.submit("Хорошая", lambda: "ок")

        def bad():
            raise RuntimeError("не вышло")

        failed = runner.submit("Плохая", bad)
        runner.wait(ok, 3)
        runner.wait(failed, 3)
        tasks = runner.list()
        stats = runner.stats()
        self.assertEqual(stats["tasks"], len(tasks))
        self.assertEqual(stats["running"], len([t for t in tasks if t.state == bg.STATE_RUNNING]))
        self.assertEqual(stats["done"], len([t for t in tasks if t.state == bg.STATE_DONE]))
        self.assertEqual(stats["failed"], len([t for t in tasks if t.state == bg.STATE_ERROR]))
        self.assertEqual(stats["limit_tasks"], bg.MAX_TASKS)
        self.assertEqual(stats["limit_per_window"], bg.MAX_PER_10MIN)
        self.assertEqual(stats["window_used"], 2)

    def test_list_puts_running_first(self):
        runner = bg.Runner()
        done = runner.submit("Готовая", lambda: "ок")
        runner.wait(done, 3)
        hold = threading.Event()
        try:
            running = runner.submit("Идущая", lambda: (hold.wait(5), "ок")[1])
            self.assertTrue(_wait_until(lambda: runner.stats()["running"] == 1))
            tasks = runner.list()
            self.assertEqual(tasks[0].id, running)
            self.assertEqual(tasks[0].state, bg.STATE_RUNNING)
        finally:
            hold.set()

    def test_wait_returns_running_task_when_timeout(self):
        runner = bg.Runner()
        hold = threading.Event()
        task_id = runner.submit("Долгая", lambda: (hold.wait(5), "ок")[1])
        try:
            task = runner.wait(task_id, 0.05)
            self.assertIsNotNone(task)
            self.assertEqual(task.state, bg.STATE_RUNNING)
        finally:
            hold.set()

    def test_wait_unknown_is_none(self):
        self.assertIsNone(bg.Runner().wait("нет", 0.1))

    def test_wait_zero_timeout_returns_immediately(self):
        runner = bg.Runner()
        hold = threading.Event()
        task_id = runner.submit("Долгая", lambda: (hold.wait(5), "ок")[1])
        try:
            started = time.monotonic()
            runner.wait(task_id, 0)
            # Задача держит поток 5 с: половина этого срока ловит «ждали задачу»,
            # но не мигает на загруженной машине (прежде была жёсткая секунда).
            self.assertLess(time.monotonic() - started, 2.5)
        finally:
            hold.set()

    def test_stats_after_cancel_and_timeout(self):
        runner = bg.Runner(limits={"task_timeout": 0.1})
        hold = threading.Event()
        cancelled = runner.submit("Отменяемая", lambda: (hold.wait(5), "ок")[1])
        try:
            self.assertTrue(_wait_until(lambda: runner.stats()["running"] == 1))
            runner.cancel(cancelled)
        finally:
            hold.set()
        timed = runner.submit("Долгая", lambda: time.sleep(0.4) or "поздно")
        self.assertTrue(_wait_until(lambda: runner.get(timed).state == bg.STATE_TIMEOUT))
        stats = runner.stats()
        self.assertEqual(stats["cancelled"], 1)
        self.assertEqual(stats["timed_out"], 1)


# --- движок: устойчивость ---------------------------------------------------


class RunnerRobustnessTests(KaraTestCase, unittest.TestCase):
    def test_notify_exception_does_not_break_engine(self):
        def bad_notify(text, state):
            raise RuntimeError("окно закрыто")

        runner = bg.Runner(notify=bad_notify)
        task_id = runner.submit("С плохим notify", lambda: "ок")
        task = runner.wait(task_id, 3)
        self.assertEqual(task.state, bg.STATE_DONE)

    def test_runner_without_notify(self):
        runner = bg.Runner()
        self.assertEqual(runner.wait(runner.submit("Без окна", lambda: "ок"), 3).state,
                         bg.STATE_DONE)

    def test_long_result_is_clipped(self):
        runner = bg.Runner()
        task = runner.wait(runner.submit("Длинный", lambda: "я" * (bg.MAX_RESULT_CHARS + 500)), 3)
        self.assertLessEqual(len(task.result), bg.MAX_RESULT_CHARS)
        self.assertTrue(task.result.endswith("…"))

    def test_notification_text_is_short(self):
        events = []
        runner = bg.Runner(notify=lambda text, state: events.append(text))
        runner.wait(runner.submit("Длинный", lambda: "я" * (bg.MAX_RESULT_CHARS + 500)), 3)
        self.assertLess(len(events[-1]), bg.MAX_NOTIFY_CHARS + 100)

    def test_many_short_tasks_in_sequence(self):
        runner = bg.Runner(limits={"per_window": 50, "window": 600})
        for index in range(10):
            task = runner.wait(runner.submit("Задача %d" % index, lambda i=index: "итог %d" % i), 3)
            self.assertEqual(task.state, bg.STATE_DONE)
            self.assertEqual(task.result, "итог %d" % index)


# --- плагины ----------------------------------------------------------------


class PluginTestCase(KaraTestCase):
    """Изолированный реестр и чистый каталог плагинов на каждый тест."""

    def setUp(self):
        super().setUp()
        self.registry = Registry()
        for patcher in (
            mock.patch.object(registry_module, "REGISTRY", self.registry),
            mock.patch.object(plugins, "_LOADED", []),
            mock.patch.object(plugins, "_LOADED_PATHS", set()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.folder = self.tmp / "plugins"
        self.folder.mkdir()

    def write_plugin(self, name, source, folder=None):
        target = (folder or self.folder) / name
        target.write_text(source, encoding="utf-8")
        return target

    def good_plugin(self, tool="plugin_tool", name="good.py", text="ок", folder=None):
        return self.write_plugin(name, (
            "from core.tools.registry import ToolSpec, register, MODE_READ\n"
            "def handler(args, ctx):\n"
            "    return %r\n"
            "register(ToolSpec(\n"
            "    name=%r,\n"
            "    description='Инструмент из плагина.',\n"
            "    parameters={'type': 'object', 'properties': {'x': {'type': 'string'}}},\n"
            "    handler=handler, mode=MODE_READ, category='plugins'))\n"
        ) % (text, tool), folder=folder)


class PluginLoadTests(PluginTestCase, unittest.TestCase):
    def test_working_plugin_registers_tool(self):
        self.good_plugin(tool="plugin_weather")
        connected = plugins.load_plugins(str(self.folder))
        self.assertEqual(connected, ["good"])
        spec = self.registry.get("plugin_weather")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.category, "plugins")
        self.assertEqual(spec.handler({}, None), "ок")
        names = [item["function"]["name"] for item in self.registry.schemas()]
        self.assertIn("plugin_weather", names)
        schema = [item for item in self.registry.schemas()
                  if item["function"]["name"] == "plugin_weather"][0]
        self.assertEqual(schema["type"], "function")
        self.assertIn("x", schema["function"]["parameters"]["properties"])
        self.assertIn("plugin_weather", self.registry.summary())

    def test_two_plugins_load_in_name_order(self):
        self.good_plugin(tool="plugin_a", name="alpha.py")
        self.good_plugin(tool="plugin_b", name="beta.py")
        connected = plugins.load_plugins(str(self.folder))
        self.assertEqual(connected, ["alpha", "beta"])
        self.assertEqual(self.registry.has("plugin_a") and self.registry.has("plugin_b"), True)

    def test_tool_decorator_plugin(self):
        self.write_plugin("decorated.py", (
            "from core.tools.registry import tool\n"
            "@tool('plugin_decorated', description='Через декоратор.',\n"
            "      parameters={'type': 'object', 'properties': {}})\n"
            "def handler(args, ctx):\n"
            "    return 'декоратор'\n"
        ))
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["decorated"])
        self.assertEqual(self.registry.get("plugin_decorated").handler({}, None), "декоратор")

    def test_plugin_without_tools_is_loaded_with_warning(self):
        self.write_plugin("empty.py", "VALUE = 1\n")
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["empty"])
        self.assertIn("без инструментов", plugins.describe())

    def test_default_directory_is_data_dir_plugins(self):
        data_plugins = Path(paths.DATA_DIR) / plugins.PLUGIN_DIR_NAME
        data_plugins.mkdir(parents=True, exist_ok=True)
        (data_plugins / "from_data.py").write_text(
            "from core.tools.registry import ToolSpec, register\n"
            "register(ToolSpec(name='plugin_from_data', description='Из DATA_DIR.',\n"
            "                  parameters={'type': 'object', 'properties': {}},\n"
            "                  handler=lambda args, ctx: 'ок'))\n",
            encoding="utf-8",
        )
        self.assertEqual(plugins.load_plugins(), ["from_data"])
        self.assertTrue(self.registry.has("plugin_from_data"))

    def test_second_load_does_not_duplicate(self):
        self.good_plugin(tool="plugin_once")
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["good"])
        self.assertEqual(plugins.load_plugins(str(self.folder)), [])
        self.assertEqual(self.registry.names(), ["plugin_once"])

    def test_reload_after_registry_replacement(self):
        """Тот же каталог и новый реестр — инструмент регистрируется заново."""
        self.good_plugin(tool="plugin_again")
        first = Registry()
        with mock.patch.object(registry_module, "REGISTRY", first), \
                mock.patch.object(plugins, "_LOADED", []), \
                mock.patch.object(plugins, "_LOADED_PATHS", set()):
            self.assertEqual(plugins.load_plugins(str(self.folder)), ["good"])
            self.assertTrue(first.has("plugin_again"))
        second = Registry()
        with mock.patch.object(registry_module, "REGISTRY", second), \
                mock.patch.object(plugins, "_LOADED", []), \
                mock.patch.object(plugins, "_LOADED_PATHS", set()):
            self.assertEqual(plugins.load_plugins(str(self.folder)), ["good"])
            self.assertTrue(second.has("plugin_again"))


class PluginIsolationTests(PluginTestCase, unittest.TestCase):
    def test_missing_directory_is_empty(self):
        self.assertEqual(plugins.load_plugins(str(self.tmp / "нет-такого")), [])
        self.assertEqual(plugins.describe(), "Плагинов нет.")

    def test_directory_that_is_a_file(self):
        path = self.tmp / "файл-not-dir"
        path.write_text("x", encoding="utf-8")
        self.assertEqual(plugins.load_plugins(str(path)), [])

    def test_empty_directory(self):
        self.assertEqual(plugins.load_plugins(str(self.folder)), [])

    def test_bad_directory_argument_does_not_raise(self):
        for bad in (42, None, "", "  "):
            with self.subTest(bad=bad):
                self.assertEqual(plugins.load_plugins(bad), [])

    def test_syntax_error_in_one_plugin_does_not_break_others(self):
        self.write_plugin("broken.py", "def broken(:\n")
        self.good_plugin(tool="plugin_survivor", name="survivor.py")
        connected = plugins.load_plugins(str(self.folder))
        self.assertEqual(connected, ["survivor"])
        self.assertTrue(self.registry.has("plugin_survivor"))
        text = plugins.describe()
        self.assertIn("broken", text)
        self.assertIn("ошибка", text)

    def test_import_error_in_plugin(self):
        self.write_plugin("badimport.py", "import nonexistent_module_kara_test\n")
        self.good_plugin(tool="plugin_ok_after_import", name="ok.py")
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["ok"])

    def test_runtime_error_in_plugin(self):
        self.write_plugin("boom.py", "raise RuntimeError('при загрузке')\n")
        self.good_plugin(tool="plugin_ok_after_boom", name="ok.py")
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["ok"])
        self.assertIn("при загрузке", plugins.describe())

    def test_partial_registration_is_rolled_back(self):
        self.write_plugin("half.py", (
            "from core.tools.registry import ToolSpec, register\n"
            "register(ToolSpec(name='plugin_half', description='Первая половина.',\n"
            "                  parameters={'type': 'object', 'properties': {}},\n"
            "                  handler=lambda args, ctx: 'ок'))\n"
            "raise RuntimeError('упал после регистрации')\n"
        ))
        self.good_plugin(tool="plugin_clean", name="clean.py")
        connected = plugins.load_plugins(str(self.folder))
        self.assertEqual(connected, ["clean"])
        self.assertFalse(self.registry.has("plugin_half"), "частичная регистрация не откатилась")
        self.assertTrue(self.registry.has("plugin_clean"))

    def test_cannot_override_existing_tool(self):
        self.registry.register(_simple_spec("taken_tool", handler=lambda args, ctx: "родной"))
        before = self.registry.get("taken_tool")
        self.write_plugin("thief.py", (
            "from core.tools.registry import ToolSpec, register\n"
            "register(ToolSpec(name='taken_tool', description='Подмена.',\n"
            "                  parameters={'type': 'object', 'properties': {}},\n"
            "                  handler=lambda args, ctx: 'подмена'))\n"
        ))
        self.good_plugin(tool="plugin_neighbour", name="neighbour.py")
        connected = plugins.load_plugins(str(self.folder))
        self.assertEqual(connected, ["neighbour"])
        self.assertIs(self.registry.get("taken_tool"), before)
        self.assertEqual(self.registry.get("taken_tool").handler({}, None), "родной")
        self.assertIn("thief", plugins.describe())
        self.assertIn("уже зарегистрирован", plugins.describe())

    def test_invalid_tool_spec_is_refused(self):
        self.write_plugin("badspec.py", (
            "from core.tools.registry import ToolSpec, register\n"
            "register(ToolSpec(name='plugin_bad_mode', description='Плохой режим.',\n"
            "                  parameters={'type': 'object'}, handler=lambda a, c: 'x',\n"
            "                  mode='root'))\n"
        ))
        self.good_plugin(tool="plugin_ok_spec", name="ok.py")
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["ok"])
        self.assertFalse(self.registry.has("plugin_bad_mode"))

    def test_frozen_registry_is_handled(self):
        self.registry.freeze()
        self.good_plugin(tool="plugin_after_freeze")
        self.assertEqual(plugins.load_plugins(str(self.folder)), [])
        self.assertIn("заморожен", plugins.describe())

    def test_oversized_plugin_is_refused(self):
        with mock.patch.object(plugins, "MAX_PLUGIN_BYTES", 500):
            self.write_plugin("big.py", "# filler\n" + "x" * 900 + "\nVALUE = 1\n")
            self.good_plugin(tool="plugin_small", name="small.py")
            connected = plugins.load_plugins(str(self.folder))
        self.assertNotIn("big", connected)
        self.assertIn("small", connected)
        self.assertIn("слишком большой", plugins.describe())


class PluginScanTests(PluginTestCase, unittest.TestCase):
    def test_non_python_files_are_ignored(self):
        self.write_plugin("notes.txt", "не плагин")
        self.write_plugin("data.json", "{}")
        self.assertEqual(plugins.load_plugins(str(self.folder)), [])

    def test_private_and_hidden_files_are_ignored(self):
        self.write_plugin("_helper.py", "raise RuntimeError('не должен грузиться')\n")
        self.write_plugin(".hidden.py", "raise RuntimeError('не должен грузиться')\n")
        self.good_plugin(tool="plugin_visible", name="visible.py")
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["visible"])

    def test_plugin_in_subdirectory_is_not_loaded(self):
        sub = self.folder / "sub"
        sub.mkdir()
        self.good_plugin(tool="plugin_nested", name="nested.py", folder=sub)
        self.assertEqual(plugins.load_plugins(str(self.folder)), [])
        self.assertFalse(self.registry.has("plugin_nested"))

    def test_plugin_outside_directory_is_not_touched(self):
        outside = self.tmp / "вне"
        outside.mkdir()
        self.good_plugin(tool="plugin_outside", name="outside.py", folder=outside)
        self.assertEqual(plugins.load_plugins(str(self.folder)), [])
        self.assertFalse(self.registry.has("plugin_outside"))

    def test_symlink_escape_is_refused(self):
        outside = self.tmp / "снаружи.py"
        outside.write_text("VALUE = 1\n", encoding="utf-8")
        link = self.folder / "link.py"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("симлинки недоступны без прав администратора")
        self.assertEqual(plugins.load_plugins(str(self.folder)), [])
        self.assertIn("вне каталога", plugins.describe())

    def test_module_name_does_not_clobber_standard_module(self):
        self.write_plugin("json.py", (
            "from core.tools.registry import ToolSpec, register\n"
            "register(ToolSpec(name='plugin_json_like', description='Как json.',\n"
            "                  parameters={'type': 'object', 'properties': {}},\n"
            "                  handler=lambda args, ctx: 'ок'))\n"
        ))
        import json as real_json
        module_before = real_json.dumps({"a": 1})
        self.assertEqual(plugins.load_plugins(str(self.folder)), ["json"])
        import sys
        self.assertIs(sys.modules["json"], real_json)
        self.assertEqual(real_json.dumps({"a": 1}), module_before)
        self.assertTrue(any(name.startswith(plugins.MODULE_PREFIX) for name in sys.modules))

    def test_describe_after_success_and_failure(self):
        self.good_plugin(tool="plugin_ok", name="ok.py")
        self.write_plugin("bad.py", "def bad(:\n")
        plugins.load_plugins(str(self.folder))
        text = plugins.describe()
        self.assertIn("Плагинов подключено: 1.", text)
        self.assertIn("- ok — инструменты: plugin_ok", text)
        self.assertIn("- bad — ошибка:", text)


# --- реестр: минимальные добавки --------------------------------------------


class RegistryAdditionsTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.name = "test_stage2_temporary"
        self.registry = REGISTRY
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.registry.unregister(self.name)
        except ToolError:
            pass

    def test_has_and_unregister(self):
        self.assertFalse(self.registry.has(self.name))
        self.registry.register(_simple_spec(self.name))
        self.assertTrue(self.registry.has(self.name))
        self.assertTrue(self.registry.unregister(self.name))
        self.assertFalse(self.registry.has(self.name))
        self.assertFalse(self.registry.unregister(self.name))

    def test_unregister_unknown_is_false(self):
        self.assertFalse(self.registry.unregister("нет-такого-инструмента"))

    def test_frozen_registry_refuses_changes(self):
        registry = Registry()
        registry.register(_simple_spec("only_tool"))
        registry.freeze()
        with self.assertRaises(ToolError):
            registry.unregister("only_tool")
        with self.assertRaises(ToolError):
            registry.register(_simple_spec("new_tool"))
        self.assertTrue(registry.has("only_tool"))

    def test_frozen_interface_is_untouched(self):
        registry = Registry()
        registry.register(_simple_spec("alpha"))
        registry.register(_simple_spec("beta"))
        self.assertEqual(registry.names(), ["alpha", "beta"])
        self.assertEqual([item["function"]["name"] for item in registry.schemas()],
                         ["alpha", "beta"])
        self.assertIn("alpha", registry.summary())
        self.assertIsNotNone(registry.get("alpha"))
        self.assertIsNone(registry.get("нет"))


if __name__ == "__main__":
    unittest.main()
