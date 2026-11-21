"""Тесты глобального хука мыши (core/mousehook.py). Только stdlib unittest.

Тесты ГЕРМЕТИЧНЫ: настоящий WH_MOUSE_LL не ставится ни разу. Весь Win32
подменяется объектом FakeWin32 (``mousehook._win``), который ведёт себя как
Windows: хранит дескриптор хука, отдаёт колбэк из «потока хука», копит вызовы
CallNextHookEx/UnhookWindowsHookEx/PostThreadMessageW.

Проверяется ровно то, от чего зависит подключение в core/main.py: интерфейс,
события press/release, отсутствие перехвата чужих кнопок, снятие хука,
идемпотентность stop(), поведение на не-Windows и завершение потока.
"""

import ctypes
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (уводит KARA_DATA_DIR до импорта core)

from core import mousehook  # noqa: E402


class FakeWin32:
    """Фейковый Win32: ни одного настоящего вызова user32/kernel32."""

    NEXT_RETURN = 7  # «магическое» значение, чтобы поймать возврат CallNextHookEx

    def __init__(self):
        self.loaded = True
        self.hook_id = None
        self.hook_proc = None
        self.hook_handle = 0x1234
        self.hook_calls = 0
        self.unhooked = []
        self.quit_threads = []
        self.next_calls = []
        self.message_calls = 0
        self.queue_created = 0
        self.translated = 0
        self.dispatched = 0
        self.thread_id = 0xABCD
        self._pending = []
        self._quit = threading.Event()
        self._cond = threading.Condition()

    # --- то, что вызывает core/mousehook.py -------------------------------

    def set_hook(self, hook_id, proc):
        self.hook_calls += 1
        self.hook_id = hook_id
        self.hook_proc = proc
        with self._cond:
            self._pending = []
            self._quit.clear()
        return self.hook_handle

    def unhook(self, handle):
        self.unhooked.append(handle)
        return True

    def call_next(self, handle, code, w_param, l_param):
        self.next_calls.append((handle, code, w_param, l_param))
        return self.NEXT_RETURN

    def get_message(self, msg):
        """Как Windows: колбэк хука вызывается внутри цикла сообщений.

        Значит, в тестах колбэк приходит ИЗ ПОТОКА ХУКА, а не из MainThread.
        """
        self.message_calls += 1
        with self._cond:
            deadline = time.monotonic() + 5.0
            while not self._pending and not self._quit.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return 1  # пусто, но очередь жива — цикл продолжается
                self._cond.wait(remaining)
            if self._quit.is_set() and not self._pending:
                return 0  # WM_QUIT
            code, message, address, _info = self._pending.pop(0)
        proc = self.hook_proc
        if proc is not None:
            # Windows отдаёт в колбэк адрес структуры (c_void_p), а не объект.
            proc(code, message, address)
        return 1

    def ensure_queue(self):
        self.queue_created += 1
        return True

    def translate_message(self, msg):
        self.translated += 1
        return True

    def dispatch_message(self, msg):
        self.dispatched += 1
        return 0

    def post_quit(self, thread_id):
        self.quit_threads.append(thread_id)
        with self._cond:
            self._quit.set()
            self._cond.notify_all()
        return True

    def release(self):
        """Отпускает поток хука, даже если WM_QUIT до него не дошёл (для тестов)."""
        with self._cond:
            self._quit.set()
            self._cond.notify_all()

    def current_thread_id(self):
        return self.thread_id

    def last_error(self):
        return 0

    # --- помощники тестов --------------------------------------------------

    def push(self, message, xbutton, code=mousehook.HC_ACTION):
        """Кладёт событие мыши в очередь — «пользователь нажал кнопку»."""
        self.push_raw(message, (xbutton & 0xFFFF) << 16, code)

    def push_raw(self, message, mouse_data, code=mousehook.HC_ACTION):
        """То же, но с точным mouseData (для проверки разбора HIWORD)."""
        info = mousehook.MSLLHOOKSTRUCT()
        info.mouseData = mouse_data
        with self._cond:
            # Структуру держим рядом с адресом: иначе ctypes освободит память.
            self._pending.append((code, message, ctypes.addressof(info), info))
            self._cond.notify_all()

    def fire(self, message, xbutton, code=mousehook.HC_ACTION):
        """Прямой вызов колбэка хука (как это делает Windows)."""
        info = mousehook.MSLLHOOKSTRUCT()
        info.mouseData = (xbutton & 0xFFFF) << 16
        address = ctypes.addressof(info)
        result = self.hook_proc(code, message, address)
        return result, address


class MouseHookTestMixin(_kara_testbase.KaraTestCase):
    """Общая обвязка: фейковый Win32 + запись событий из колбэков."""

    def setUp(self):
        super().setUp()
        self.fake = FakeWin32()
        patcher = mock.patch.object(mousehook, "_win", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        failed = mock.patch.object(mousehook, "_install_failed", False)
        failed.start()
        self.addCleanup(failed.stop)
        self.presses = []
        self.releases = []
        self.ptt = mousehook.MousePtt(self._on_press, self._on_release)
        self.addCleanup(self._cleanup)

    def _on_press(self):
        self.presses.append(threading.current_thread().name)

    def _on_release(self):
        self.releases.append(threading.current_thread().name)

    def _cleanup(self):
        try:
            self.ptt.stop()
        except Exception:
            pass
        lingering = [t for t in threading.enumerate() if t.name == mousehook.THREAD_NAME]
        for thread in lingering:
            thread.join(2.0)
        alive = [t for t in lingering if t.is_alive()]
        if alive:
            self.fail("после stop() остался поток %s" % alive)

    # --- удобства ----------------------------------------------------------

    def arm(self, button=mousehook.BUTTON_BACK):
        """Настраивает кнопку и активирует экземпляр (как это делает main.py)."""
        self.ptt.set_button(button)
        self.ptt.start()
        self.assertIsNotNone(self.fake.hook_proc, "хук не поставлен")

    def wait_presses(self, count=1, timeout=3.0):
        deadline = time.monotonic() + timeout
        while len(self.presses) < count and time.monotonic() < deadline:
            time.sleep(0.01)

    def wait_no_hook_thread(self, timeout=2.0):
        """Ждёт, пока поток хука завершится сам (без вызова stop())."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and mousehook.THREAD_NAME in self.hook_thread_names():
            time.sleep(0.01)

    def hook_thread_names(self):
        return [t.name for t in threading.enumerate()]


class InterfaceTests(MouseHookTestMixin, unittest.TestCase):
    def test_button_constants_are_frozen(self):
        self.assertEqual(mousehook.BUTTON_OFF, 0)
        self.assertEqual(mousehook.BUTTON_BACK, 4)
        self.assertEqual(mousehook.BUTTON_FORWARD, 5)
        self.assertEqual(mousehook.SUPPORTED_BUTTONS, (0, 4, 5))
        self.assertEqual(mousehook.WH_MOUSE_LL, 14)
        self.assertEqual(mousehook.WM_XBUTTONDOWN, 0x020B)
        self.assertEqual(mousehook.WM_XBUTTONUP, 0x020C)

    def test_initial_state_is_off(self):
        self.assertEqual(self.ptt.button, mousehook.BUTTON_OFF)
        self.assertEqual(self.fake.hook_calls, 0)

    def test_struct_layout_matches_win32(self):
        # mouseData лежит сразу после POINT (8 байт) — из него берётся XBUTTON.
        self.assertEqual(mousehook.MSLLHOOKSTRUCT.mouseData.offset, 8)
        align = ctypes.alignment(ctypes.c_void_p)
        end_of_dwords = 8 + 3 * 4
        expected = (end_of_dwords + align - 1) // align * align
        self.assertEqual(mousehook.MSLLHOOKSTRUCT.dwExtraInfo.offset, expected)
        self.assertEqual(ctypes.sizeof(mousehook.MSLLHOOKSTRUCT), expected + align)
        # MSG тоже должна совпадать с Win32 (48 байт на x64, 28 на x86).
        self.assertEqual(ctypes.sizeof(mousehook.MSG), 48 if align == 8 else 28)


class HookInstallTests(MouseHookTestMixin, unittest.TestCase):
    def test_hook_is_installed_with_wh_mouse_ll_and_callback(self):
        self.arm(mousehook.BUTTON_BACK)
        self.assertEqual(self.fake.hook_id, mousehook.WH_MOUSE_LL)
        self.assertIsInstance(self.fake.hook_proc, mousehook.HOOKPROC)
        self.assertEqual(self.fake.hook_calls, 1)
        # Очередь сообщений создана до установки хука: иначе WM_QUIT потеряется.
        self.assertEqual(self.fake.queue_created, 1)
        self.assertIn(mousehook.THREAD_NAME, self.hook_thread_names())
        self.assertTrue(mousehook.MousePtt.available())

    def test_start_without_button_does_not_install_hook(self):
        self.ptt.start()
        self.assertEqual(self.fake.hook_calls, 0)
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())
        # Включение кнопки на ходу (настройка в трее) поднимает хук само.
        self.ptt.set_button(mousehook.BUTTON_BACK)
        self.assertEqual(self.fake.hook_calls, 1)
        self.assertIn(mousehook.THREAD_NAME, self.hook_thread_names())

    def test_repeated_start_is_harmless(self):
        self.arm(mousehook.BUTTON_BACK)
        self.ptt.start()
        self.ptt.start()
        self.assertEqual(self.fake.hook_calls, 1, "хук переустановлен повторным start()")
        names = self.hook_thread_names()
        self.assertEqual(names.count(mousehook.THREAD_NAME), 1, "поток хука размножился")

    def test_start_after_stop_reinstalls_hook(self):
        self.arm(mousehook.BUTTON_BACK)
        first = self.fake.hook_handle
        self.ptt.stop()
        self.assertEqual(self.fake.unhooked, [first])
        self.ptt.start()
        self.assertEqual(self.fake.hook_calls, 2)
        self.assertIn(mousehook.THREAD_NAME, self.hook_thread_names())
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        self.wait_presses()
        self.assertEqual(len(self.presses), 1, "после перезапуска хука событие потерялось")

    def test_hooks_do_not_leak_across_cycles(self):
        for _ in range(3):
            self.arm(mousehook.BUTTON_BACK)
            self.ptt.stop()
        self.assertEqual(self.fake.unhooked, [self.fake.hook_handle] * 3)
        self.assertEqual(self.ptt.button, mousehook.BUTTON_BACK)


class EventDeliveryTests(MouseHookTestMixin, unittest.TestCase):
    def test_xbutton1_press_arrives_from_hook_thread(self):
        self.arm(mousehook.BUTTON_BACK)
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        self.wait_presses()
        self.assertEqual(self.presses, [mousehook.THREAD_NAME])
        self.assertEqual(self.releases, [])

    def test_xbutton2_press_when_forward_selected(self):
        self.arm(mousehook.BUTTON_FORWARD)
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON2)
        self.wait_presses()
        self.assertEqual(self.presses, [mousehook.THREAD_NAME])

    def test_xbuttonup_gives_release(self):
        self.arm(mousehook.BUTTON_BACK)
        self.fake.push(mousehook.WM_XBUTTONUP, mousehook.XBUTTON1)
        deadline = time.monotonic() + 3.0
        while not self.releases and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.releases, [mousehook.THREAD_NAME])
        self.assertEqual(self.presses, [])

    def test_other_xbutton_is_ignored(self):
        self.arm(mousehook.BUTTON_BACK)
        # Настроена кнопка 4, а нажали кнопку 5 — колбэков быть не должно.
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON2)
        time.sleep(0.2)
        self.assertEqual(self.presses, [])
        self.assertEqual(self.releases, [])

    def test_buttons_1_to_3_are_not_intercepted(self):
        self.arm(mousehook.BUTTON_BACK)
        for message in (0x0201, 0x0204, 0x0207):  # L/R/MBUTTONDOWN
            self.fake.fire(message, 0)
        self.fake.fire(mousehook.WM_XBUTTONDOWN, 0)  # XBUTTON без номера
        self.fake.fire(mousehook.WM_XBUTTONDOWN, 3)  # несуществующий XBUTTON
        self.assertEqual(self.presses, [])
        self.assertEqual(self.releases, [])

    def test_mouse_data_low_word_does_not_confuse_button(self):
        self.arm(mousehook.BUTTON_FORWARD)
        # HIWORD = 2 (кнопка 5), LOWORD — мусор от устройства.
        self.fake.push_raw(
            mousehook.WM_XBUTTONDOWN, (mousehook.XBUTTON2 << 16) | 0xFFFF
        )
        self.wait_presses()
        self.assertEqual(self.presses, [mousehook.THREAD_NAME])

    def test_press_and_release_seen_as_pair(self):
        self.arm(mousehook.BUTTON_BACK)
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        self.fake.push(mousehook.WM_XBUTTONUP, mousehook.XBUTTON1)
        deadline = time.monotonic() + 3.0
        while not self.releases and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.presses, [mousehook.THREAD_NAME])
        self.assertEqual(self.releases, [mousehook.THREAD_NAME])

    def test_callback_exception_does_not_break_hook(self):
        self.ptt = mousehook.MousePtt(self._boom, self._on_release)
        self.arm(mousehook.BUTTON_BACK)
        with self.assertLogs("kara.mousehook", level="ERROR"):
            result, _ = self.fake.fire(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        # Хук обязан вернуть CallNextHookEx, даже если колбэк упал.
        self.assertEqual(result, FakeWin32.NEXT_RETURN)
        self.assertEqual(self.fake.next_calls[-1][1], mousehook.HC_ACTION)
        self.assertIn(mousehook.THREAD_NAME, self.hook_thread_names())

    def _boom(self):
        raise RuntimeError("колбэк сломался")


class CallNextHookExTests(MouseHookTestMixin, unittest.TestCase):
    def test_return_value_is_call_next_hook_ex(self):
        self.arm(mousehook.BUTTON_BACK)
        result, address = self.fake.fire(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        self.assertEqual(result, FakeWin32.NEXT_RETURN)
        handle, code, w_param, l_param = self.fake.next_calls[-1]
        self.assertEqual(handle, self.fake.hook_handle)
        self.assertEqual(code, mousehook.HC_ACTION)
        self.assertEqual(w_param, mousehook.WM_XBUTTONDOWN)
        self.assertEqual(l_param, address, "адрес структуры до CallNextHookEx дожил без изменений")

    def test_hot_path_passes_through_without_ctypes_objects(self):
        """Движения мыши (основная масса событий) не должны создавать объекты.

        `ctypes.cast` в горячем пути приближал сборку мусора внутри
        низкоуровневого хука — именно там падало ядро (task-111). Проверяем
        подменой: если cast всё-таки вызовут, тест упадёт.
        """
        self.arm(mousehook.BUTTON_BACK)

        def forbidden_cast(*args, **kwargs):
            raise AssertionError("ctypes.cast в горячем пути хука")

        with mock.patch.object(mousehook.ctypes, "cast", forbidden_cast):
            result = self.fake.hook_proc(mousehook.HC_ACTION, 0x0200, 0)  # WM_MOUSEMOVE
        self.assertEqual(result, FakeWin32.NEXT_RETURN)
        self.assertEqual(self.presses, [])
        self.assertEqual(len(self.fake.next_calls), 1)

    def test_base_exception_from_callback_does_not_escape(self):
        """Даже SystemExit/KeyboardInterrupt не должны покидать колбэк хука."""
        def raiser(error):
            def callback():
                raise error

            return callback

        for error in (SystemExit("выход"), KeyboardInterrupt(), BaseException("корень")):
            with self.subTest(error=type(error).__name__):
                ptt = mousehook.MousePtt(raiser(error), None)
                self.addCleanup(ptt.stop)
                ptt.set_button(mousehook.BUTTON_BACK)
                ptt.start()
                with self.assertLogs("kara.mousehook", level="ERROR"):
                    result, _ = self.fake.fire(
                        mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1
                    )
                self.assertEqual(result, FakeWin32.NEXT_RETURN)
                ptt.stop()

    def test_logging_failure_does_not_escape_the_hook(self):
        """Если само логирование падает, хук всё равно возвращает управление."""
        class BrokenLog:
            def log(self, *args, **kwargs):
                raise RuntimeError("лог сломан")

            def exception(self, *args, **kwargs):
                raise RuntimeError("лог сломан")

        def boom():
            raise RuntimeError("колбэк сломался")

        self.ptt = mousehook.MousePtt(boom, self._on_release)
        self.arm(mousehook.BUTTON_BACK)
        with mock.patch.object(mousehook, "_log", BrokenLog()):
            result, address = self.fake.fire(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        self.assertEqual(result, FakeWin32.NEXT_RETURN)
        self.assertEqual(self.fake.next_calls[-1][3], address)

    def test_failing_call_next_does_not_escape_and_returns_zero(self):
        self.arm(mousehook.BUTTON_BACK)

        def broken(*args, **kwargs):
            raise OSError("CallNextHookEx сломался")

        self.fake.call_next = broken
        with self.assertLogs("kara.mousehook", level="WARNING"):
            result, _ = self.fake.fire(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        self.assertEqual(result, 0)
        self.assertEqual(len(self.presses), 1, "колбэк всё равно должен был сработать")

    def test_call_next_hook_ex_called_for_ignored_events_too(self):
        self.arm(mousehook.BUTTON_BACK)
        self.fake.fire(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON2)
        self.fake.fire(0x0201, 0)
        self.assertEqual(len(self.fake.next_calls), 2, "чужое событие не пропущено дальше")

    def test_negative_code_is_passed_through(self):
        self.arm(mousehook.BUTTON_BACK)
        result, _ = self.fake.fire(
            mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1, code=-1
        )
        self.assertEqual(result, FakeWin32.NEXT_RETURN)
        self.assertEqual(self.presses, [], "событие обработано при nCode < 0")


class ButtonSelectionTests(MouseHookTestMixin, unittest.TestCase):
    def test_set_button_off_removes_hook(self):
        self.arm(mousehook.BUTTON_BACK)
        self.ptt.set_button(mousehook.BUTTON_OFF)
        self.assertEqual(self.ptt.button, mousehook.BUTTON_OFF)
        self.assertEqual(self.fake.unhooked, [self.fake.hook_handle], "хук не снят")
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())
        self.assertEqual(self.fake.quit_threads, [self.fake.thread_id], "нет WM_QUIT")

    def test_set_button_while_running_switches_without_reinstall(self):
        self.arm(mousehook.BUTTON_BACK)
        self.ptt.set_button(mousehook.BUTTON_FORWARD)
        self.assertEqual(self.ptt.button, mousehook.BUTTON_FORWARD)
        self.assertEqual(self.fake.hook_calls, 1, "хук переустановлен при смене кнопки")
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON2)
        self.wait_presses()
        self.assertEqual(self.presses, [mousehook.THREAD_NAME])
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON1)
        time.sleep(0.2)
        self.assertEqual(len(self.presses), 1, "старая кнопка всё ещё перехватывается")

    def test_off_then_on_again_restores_hook(self):
        self.arm(mousehook.BUTTON_BACK)
        self.ptt.set_button(0)
        self.ptt.set_button(mousehook.BUTTON_FORWARD)
        self.assertEqual(self.fake.hook_calls, 2, "хук не поднялся после кнопки 0")
        self.fake.push(mousehook.WM_XBUTTONDOWN, mousehook.XBUTTON2)
        self.wait_presses()
        self.assertEqual(self.presses, [mousehook.THREAD_NAME])

    def test_invalid_buttons_are_ignored_with_warning(self):
        for bad in (1, 2, 3, 6, "abc", "", None, True, 4.0, 2.5, object()):
            with self.subTest(bad=bad):
                with self.assertLogs("kara.mousehook", level="WARNING") as captured:
                    self.ptt.set_button(bad)
                self.assertEqual(self.ptt.button, mousehook.BUTTON_OFF)
                self.assertTrue(
                    any("не поддерживается" in line for line in captured.output),
                    "предупреждение про кнопку не записано: %s" % captured.output,
                )
        self.assertEqual(self.fake.hook_calls, 0)

    def test_invalid_button_keeps_previous_setting(self):
        self.arm(mousehook.BUTTON_BACK)
        with self.assertLogs("kara.mousehook", level="WARNING"):
            self.ptt.set_button(6)
        self.assertEqual(self.ptt.button, mousehook.BUTTON_BACK)
        self.assertEqual(self.fake.hook_calls, 1)

    def test_numeric_strings_are_accepted(self):
        for text, expected in (("4", 4), (" 5 ", 5), ("0", 0)):
            with self.subTest(text=text):
                self.ptt.set_button(text)
                self.assertEqual(self.ptt.button, expected)

    def test_set_button_before_start_only_configures(self):
        self.ptt.set_button(mousehook.BUTTON_FORWARD)
        self.assertEqual(self.ptt.button, mousehook.BUTTON_FORWARD)
        self.assertEqual(self.fake.hook_calls, 0, "хук поставлен без start()")
        self.ptt.start()
        self.assertEqual(self.fake.hook_calls, 1)


class LifecycleTests(MouseHookTestMixin, unittest.TestCase):
    def test_stop_is_idempotent_and_leaves_nothing(self):
        self.arm(mousehook.BUTTON_BACK)
        self.ptt.stop()
        self.ptt.stop()
        self.ptt.stop()
        self.assertEqual(self.fake.unhooked, [self.fake.hook_handle])
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())
        self.assertEqual(self.fake.quit_threads, [self.fake.thread_id])

    def test_stop_without_start_is_safe(self):
        self.ptt.stop()
        self.assertEqual(self.fake.unhooked, [])
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())

    def test_stop_clears_and_thread_ends(self):
        self.arm(mousehook.BUTTON_BACK)
        thread = [t for t in threading.enumerate() if t.name == mousehook.THREAD_NAME][0]
        self.ptt.stop()
        self.assertFalse(thread.is_alive(), "поток хука остался жить")
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())

    def test_failed_install_does_not_leave_thread_or_hook(self):
        self.fake.hook_handle = 0  # SetWindowsHookExW вернул NULL
        self.ptt.set_button(mousehook.BUTTON_BACK)
        with self.assertLogs("kara.mousehook", level="WARNING"):
            self.ptt.start()
        self.assertEqual(self.fake.unhooked, [], "снимали несуществующий хук")
        self.assertFalse(mousehook.MousePtt.available())
        self.wait_no_hook_thread()
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())
        self.ptt.stop()  # и после этого stop() безвреден

    def test_unhook_handle_is_the_one_installed(self):
        self.fake.hook_handle = 0x7777
        self.arm(mousehook.BUTTON_BACK)
        self.ptt.stop()
        self.assertEqual(self.fake.unhooked, [0x7777])

    def test_stop_retries_wm_quit_when_first_post_fails(self):
        """Первый WM_QUIT мог уйти до создания очереди — stop() повторяет."""
        self.arm(mousehook.BUTTON_BACK)
        real_post = self.fake.post_quit
        calls = {"n": 0}

        def flaky(thread_id):
            calls["n"] += 1
            if calls["n"] == 1:
                return False  # очередь ещё не готова
            return real_post(thread_id)

        self.fake.post_quit = flaky
        with mock.patch.object(mousehook, "_JOIN_TIMEOUT", 0.05):
            self.ptt.stop()
        self.assertGreaterEqual(calls["n"], 2, "повтора WM_QUIT не было")
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())
        self.assertEqual(self.fake.unhooked, [self.fake.hook_handle])

    def test_stop_force_unhooks_when_thread_does_not_exit(self):
        """Если поток не проснулся, хук всё равно снимаем и пишем ошибку."""
        self.arm(mousehook.BUTTON_BACK)
        thread = [t for t in threading.enumerate() if t.name == mousehook.THREAD_NAME][0]
        self.fake.post_quit = lambda thread_id: False  # WM_QUIT не доходит
        try:
            with mock.patch.object(mousehook, "_JOIN_TIMEOUT", 0.05):
                with self.assertLogs("kara.mousehook", level="ERROR"):
                    self.ptt.stop()
            self.assertEqual(self.fake.unhooked, [self.fake.hook_handle], "хук не снят")
            self.assertIsNone(self.ptt._thread, "осталась ссылка на поток")
        finally:
            self.fake.release()  # отпускаем поток, чтобы тест не оставлял его
            thread.join(2.0)
        self.assertFalse(thread.is_alive())


class PlatformTests(MouseHookTestMixin, unittest.TestCase):
    def test_non_windows_available_false_and_start_does_not_raise(self):
        self.fake.loaded = False
        with mock.patch.object(mousehook, "IS_WINDOWS", False):
            self.assertFalse(mousehook.MousePtt.available())
            self.ptt.set_button(mousehook.BUTTON_BACK)
            with self.assertLogs("kara.mousehook", level="WARNING"):
                self.ptt.start()
                self.ptt.start()  # повторно — тоже без падения
            self.ptt.set_button(mousehook.BUTTON_OFF)
            self.ptt.stop()
        self.assertEqual(self.fake.hook_calls, 0, "хук поставлен без Win32")
        self.assertNotIn(mousehook.THREAD_NAME, self.hook_thread_names())

    def test_available_true_only_when_loaded(self):
        self.assertTrue(mousehook.MousePtt.available())
        self.fake.loaded = False
        self.assertFalse(mousehook.MousePtt.available())


if __name__ == "__main__":
    unittest.main()