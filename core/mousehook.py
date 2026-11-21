"""Глобальный хук мыши: микрофон по боковой кнопке 4/5 (XBUTTON1/XBUTTON2).

Зачем: микрофон Kara включается удержанием F9 через keyboard.hook, но боковые
кнопки мыши («назад»/«вперёд») удобнее — рука уже на мыши. Модуль даёт такой же
источник событий «press»/«release», как клавиатурный хук в core/main.py.

Только ctypes и stdlib: сторонняя библиотека `mouse` не нужна.

ВАЖНО ПРО КОЛБЭКИ
-----------------
``on_press``/``on_release`` вызываются ИЗ ПОТОКА ХУКА, а не из потока
вызывающего. Поток хука держит очередь сообщений Windows: пока колбэк не
вернул управление, следующее событие мыши не обрабатывается, а слишком долгий
колбэк система может наказать, выбросив хук целиком (LowLevelHooksTimeout).
Поэтому колбэки обязаны быть мгновенными и только передавать событие дальше,
например::

    loop.call_soon_threadsafe(events.put_nowait, "press")

Никакой блокирующей работы (сеть, звук, диск, ожидания, sleep) в колбэках быть
не должно. Если колбэк бросит исключение — в том числе BaseException, — оно
будет залогировано внутри колбэка, хук уцелеет и мышь продолжит работать:
исключение, покинувшее колбэк низкоуровневого хука, возвращается в Windows уже
мимо Python и может унести процесс.

ПОЧЕМУ В ХУКЕ НЕТ PYTHON-ОБЪЕКТОВ НА КАЖДОЕ СОБЫТИЕ
---------------------------------------------------
Движения мыши система отдаёт сотнями в секунду, поэтому любая аллокация в
горячем пути приближает сборку мусора, а GC внутри низкоуровневого хука — то
место, где ядро реально падало (task-111, ``faults.log``: кадр
``mousehook.py: call_next`` + пометка «Garbage-collecting», код 0x80000003).
Поэтому:
* третий аргумент колбэка — адрес структуры (``c_void_p``), а не объект;
* ``MSLLHOOKSTRUCT`` читается только для XBUTTON (кнопки 4/5), то есть на
  нажатия, а не на каждое движение мыши;
* ``CallNextHookEx`` получает обычные числа, без ``ctypes.cast``.

МЫШЬ У ДРУГИХ ПРИЛОЖЕНИЙ НЕ ОТБИРАЕТСЯ
-------------------------------------
Обработчик хука всегда возвращает результат ``CallNextHookEx``. Для WH_MOUSE_LL
возвращаемое значение системой не используется, чтобы «съесть» событие, поэтому
кнопки 1-3 и всё остальное работает как обычно.

ИСПОЛЬЗОВАНИЕ
-------------
::

    ptt = MousePtt(on_press=..., on_release=...)
    ptt.start()               # активирует экземпляр
    ptt.set_button(BUTTON_BACK)   # или 0 — выключить, 5 — «вперёд»
    ...
    ptt.stop()                # снимает хук и завершает поток

``start()``/``stop()``/``set_button()`` рассчитаны на вызов из одного потока
(поток ядра/asyncio), а не из разных.
"""

import ctypes
import logging
import sys
import threading

from . import log

_log = log.get("kara.mousehook")

BUTTON_OFF = 0
BUTTON_BACK = 4      # XBUTTON1 — боковая кнопка «назад»
BUTTON_FORWARD = 5   # XBUTTON2 — боковая кнопка «вперёд»
SUPPORTED_BUTTONS = (BUTTON_OFF, BUTTON_BACK, BUTTON_FORWARD)

IS_WINDOWS = sys.platform == "win32"

WH_MOUSE_LL = 14
HC_ACTION = 0
WM_QUIT = 0x0012
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
XBUTTON1 = 1
XBUTTON2 = 2
PM_NOREMOVE = 0x0000

THREAD_NAME = "kara-mousehook"
_INSTALL_TIMEOUT = 2.0
_JOIN_TIMEOUT = 2.0

# Номер кнопки в HIWORD(mouseData) -> публичный номер кнопки.
_XBUTTON_TO_BUTTON = {XBUTTON1: BUTTON_BACK, XBUTTON2: BUTTON_FORWARD}
_X_BUTTON_MESSAGES = (WM_XBUTTONDOWN, WM_XBUTTONUP)


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    """Структура, которую Windows отдаёт в WH_MOUSE_LL.

    ``mouseData`` для WM_XBUTTONDOWN/WM_XBUTTONUP: старшее слово — номер
    XBUTTON (1 = кнопка 4, 2 = кнопка 5).
    """

    _fields_ = [
        ("pt", _Point),
        ("mouseData", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSG(ctypes.Structure):
    """Минимальный аналог Win32 MSG для цикла сообщений потока хука."""

    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint32),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", _Point),
    ]


# WINFUNCTYPE есть только на Windows; на остальных платформах модуль всё равно
# обязан импортироваться (см. требование про available() == False).
#
# Третий аргумент — АДРЕС структуры (c_void_p), а не POINTER(MSLLHOOKSTRUCT):
# тогда ctypes отдаёт в колбэк обычное число и не создаёт Python-объект на
# КАЖДОЕ событие мыши (движения мыши система отдаёт сотнями в секунду). Это не
# микрооптимизация: объекты в колбэке приближают сборку мусора, а GC внутри
# низкоуровневого хука — то место, где падало ядро (разбор — task-111,
# faults.log: `mousehook.py:196 call_next` + «Garbage-collecting»). Структуру
# читаем только для XBUTTON, где она действительно нужна.
_CALLBACK_FACTORY = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
HOOKPROC = _CALLBACK_FACTORY(
    ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p
)


class _Win32Api:
    """Тонкая обёртка над user32/kernel32.

    Вынесена в отдельный объект, чтобы тесты подменяли Win32 целиком
    (``mousehook._win = FakeWin32()``) и не ставили настоящий глобальный хук.
    """

    def __init__(self):
        self.loaded = False
        self.user32 = None
        self.kernel32 = None
        if not IS_WINDOWS:
            return
        try:
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._declare()
        except (OSError, AttributeError) as e:
            _log.warning("Хук мыши недоступен: %s", e)
            self.user32 = None
            self.kernel32 = None
            return
        self.loaded = True

    def _declare(self) -> None:
        u = self.user32
        u.SetWindowsHookExW.restype = ctypes.c_void_p
        u.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            HOOKPROC,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        u.UnhookWindowsHookEx.restype = ctypes.c_int
        u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        u.CallNextHookEx.restype = ctypes.c_ssize_t
        u.CallNextHookEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_void_p,  # адрес MSLLHOOKSTRUCT как число: без объектов в хуке
        ]
        u.GetMessageW.restype = ctypes.c_int
        u.GetMessageW.argtypes = [
            ctypes.POINTER(MSG),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        u.PeekMessageW.restype = ctypes.c_int
        u.PeekMessageW.argtypes = [
            ctypes.POINTER(MSG),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        u.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        u.PostThreadMessageW.restype = ctypes.c_int
        u.PostThreadMessageW.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        self.kernel32.GetCurrentThreadId.restype = ctypes.c_uint32
        self.kernel32.GetCurrentThreadId.argtypes = []

    # --- вызовы Win32, используемые потоком хука -------------------------

    def set_hook(self, hook_id: int, proc) -> int:
        return self.user32.SetWindowsHookExW(hook_id, proc, None, 0) or 0

    def unhook(self, handle: int) -> bool:
        return bool(self.user32.UnhookWindowsHookEx(handle))

    def call_next(self, handle: int, code: int, w_param: int, l_param: int) -> int:
        return self.user32.CallNextHookEx(handle, code, w_param, l_param)

    def get_message(self, msg) -> int:
        return self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)

    def ensure_queue(self) -> bool:
        """Создаёт очередь сообщений потока.

        Без очереди ``PostThreadMessageW(WM_QUIT)`` не сработает, поэтому её
        надо создать до того, как stop() узнает id потока.
        """
        msg = MSG()
        return bool(self.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE))

    def translate_message(self, msg) -> bool:
        return bool(self.user32.TranslateMessage(ctypes.byref(msg)))

    def dispatch_message(self, msg) -> int:
        return self.user32.DispatchMessageW(ctypes.byref(msg))

    def post_quit(self, thread_id: int) -> bool:
        return bool(self.user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0))

    def current_thread_id(self) -> int:
        return int(self.kernel32.GetCurrentThreadId())

    def last_error(self) -> int:
        try:
            return int(ctypes.get_last_error())
        except Exception:
            return 0


_win = None
_win_lock = threading.Lock()

#: Последняя РЕАЛЬНАЯ попытка поставить хук провалилась. Нужна только для
#: честного available(): «Windows + рабочая установка хука».
_install_failed = False


def _win_api() -> _Win32Api:
    global _win
    if _win is None:
        with _win_lock:
            if _win is None:
                _win = _Win32Api()
    return _win


def _coerce_button(button):
    """Приводит значение к 0/4/5. Всё остальное — None (неверная кнопка)."""
    if isinstance(button, bool):
        return None
    if isinstance(button, int):
        return button if button in SUPPORTED_BUTTONS else None
    if isinstance(button, str):
        text = button.strip()
        for value in SUPPORTED_BUTTONS:
            if text == str(value):
                return value
    return None


def _safe_log(level: int, message: str, *args) -> None:
    """Логирование из потока хука.

    Ошибка самого логирования (закрытый поток при выходе процесса, сбой
    форматирования) не имеет права покинуть колбэк хука: исключение из
    низкоуровневого колбэка Windows — это уже не наш `try`, а падение процесса.
    """
    try:
        _log.log(level, message, *args)
    except BaseException:
        pass


def _safe_exception(message: str) -> None:
    """`_safe_log`, но с трейсбеком — только для ошибок внутри хука."""
    try:
        _log.exception(message)
    except BaseException:
        pass


def _mouse_info(l_param):
    """MSLLHOOKSTRUCT по адресу из хука. None, если адреса нет.

    Вызывается ТОЛЬКО для XBUTTON-сообщений: для остальных событий (а это
    основная масса — движения мыши) объект не создаётся вовсе.
    """
    if not l_param:
        return None
    return ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents


class MousePtt:
    """Глобальный хук мыши, превращающий кнопки 4/5 в press/release.

    Интерфейс заморожен: от него зависит подключение в core/main.py.

    * ``button`` — выбранная кнопка (0 = выключено);
    * ``set_button(0)`` на ходу снимает хук, ``set_button(4|5)`` меняет
      захватываемую кнопку без переустановки хука;
    * ``start()`` активирует экземпляр и ставит хук, если кнопка выбрана;
    * ``stop()`` гарантированно завершает поток хука и снимает хук;
    * ``available()`` — False на не-Windows и когда Win32-хук недоступен.
    """

    def __init__(self, on_press, on_release):
        #: Вызывается из потока хука; обязан вернуться мгновенно.
        self._on_press = on_press
        #: Вызывается из потока хука; обязан вернуться мгновенно.
        self._on_release = on_release
        self._button = BUTTON_OFF
        self._active = False
        self._lock = threading.RLock()
        self._thread = None
        self._thread_id = 0
        self._hook = 0
        self._proc = None
        self._ready = None
        self._stop_requested = False
        self._running = False

    # --- состояние --------------------------------------------------------

    @property
    def button(self) -> int:
        """Выбранная кнопка: 0 = выключено, 4 = «назад», 5 = «вперёд»."""
        return self._button

    @staticmethod
    def available() -> bool:
        """True, если платформа Windows и хук там рабочая установка.

        False на не-Windows, если user32/kernel32 не загрузились, и если
        последняя реальная попытка ``start()`` не смогла поставить хук.
        """
        return bool(_win_api().loaded) and not _install_failed

    # --- управление -------------------------------------------------------

    def set_button(self, button: int) -> None:
        """Выбирает кнопку: 0 — выключить хук, 4/5 — «назад»/«вперёд».

        Неверные значения (1, 2, 3, 6, 'abc') игнорируются с предупреждением:
        текущая настройка не меняется. Если экземпляр активирован ``start()``,
        кнопка 0 снимает хук, а 4/5 ставят его (если он ещё не стоит).
        """
        value = _coerce_button(button)
        if value is None:
            allowed = ", ".join(str(b) for b in SUPPORTED_BUTTONS)
            _log.warning(
                "Кнопка мыши %r не поддерживается (допустимо: %s); оставляю %d",
                button,
                allowed,
                self._button,
            )
            return
        with self._lock:
            previous = self._button
            self._button = value
            active = self._active
            running = self._thread is not None and self._thread.is_alive()
        if value == BUTTON_OFF:
            if running:
                _log.info("Микрофон по кнопке мыши выключен — снимаю хук")
                self._stop_hook()
        elif active and not running:
            _log.info("Микрофон по кнопке мыши включён — ставлю хук (кнопка %d)", value)
            self._start_hook()
        elif previous != value:
            _log.info("Кнопка микрофона мыши изменена на %d", value)

    def start(self) -> None:
        """Активирует экземпляр и ставит хук, если выбрана кнопка 4/5.

        Повторный вызов безвреден: работающий поток хука не пересоздаётся.
        На не-Windows и при недоступном Win32 ничего не делает (не падает).
        """
        with self._lock:
            self._active = True
            button = self._button
        if button == BUTTON_OFF:
            _log.debug("Кнопка микрофона мыши не выбрана — хук не ставлю")
            return
        self._start_hook()

    def stop(self) -> None:
        """Снимает хук и завершает поток хука. Идемпотентна.

        После ``stop()`` поток ``kara-mousehook`` не остаётся, дескриптор хука
        не течёт: ``PostThreadMessageW(WM_QUIT)`` + ``join``, а если поток всё
        же не завершился — принудительный ``UnhookWindowsHookEx``.
        """
        with self._lock:
            self._active = False
        self._stop_hook()

    # --- внутреннее -------------------------------------------------------

    def _start_hook(self) -> None:
        win = _win_api()
        if not win.loaded:
            _log.warning(
                "Глобальный хук мыши недоступен (%s)",
                "не Windows" if not IS_WINDOWS else "нет Win32-функций user32",
            )
            return
        with self._lock:
            if self._button == BUTTON_OFF:
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_requested = False
            self._ready = threading.Event()
            self._hook = 0
            self._thread_id = 0
            thread = threading.Thread(
                target=self._thread_main, name=THREAD_NAME, daemon=True
            )
            self._thread = thread
            ready = self._ready
        thread.start()
        if ready is not None:
            # Ждём установки хука: так start() предсказуем для вызывающего, а
            # stop() сразу после start() не гонится с ещё не созданным потоком.
            ready.wait(_INSTALL_TIMEOUT)

    def _stop_hook(self) -> None:
        with self._lock:
            self._stop_requested = True
            thread = self._thread
            ready = self._ready
        if thread is None:
            self._force_unhook()
            with self._lock:
                self._running = False
            return
        if ready is not None:
            ready.wait(_INSTALL_TIMEOUT)
        # WM_QUIT будит GetMessageW. Очередь создаётся в потоке хука заранее
        # (ensure_queue), но поток мог не успеть — поэтому пробуем дважды, а
        # между попытками снимаем хук, чтобы события не шли в остановленный цикл.
        for _attempt in range(2):
            if self._post_quit() and thread.is_alive():
                thread.join(_JOIN_TIMEOUT)
            if not thread.is_alive():
                break
            self._force_unhook()
            if thread.is_alive():
                thread.join(_JOIN_TIMEOUT)
        if thread.is_alive():
            _log.error(
                "Поток хука мыши не завершился за %.1f с; хук снят принудительно, "
                "поток-демон доживёт до выхода процесса",
                _JOIN_TIMEOUT * 2,
            )
        self._force_unhook()
        with self._lock:
            self._thread = None
            self._thread_id = 0
            self._running = False
            self._ready = None
            self._proc = None

    def _post_quit(self) -> bool:
        """Просит поток хука выйти из цикла сообщений. Никогда не бросает."""
        thread_id = self._thread_id
        if not thread_id:
            return False
        try:
            return bool(_win_api().post_quit(thread_id))
        except BaseException as e:  # noqa: BLE001
            _log.warning("Не удалось послать WM_QUIT потоку хука мыши: %s", e)
            return False

    def _force_unhook(self) -> None:
        hook = self._hook
        if not hook:
            return
        self._hook = 0
        try:
            _win_api().unhook(hook)
        except Exception as e:
            _log.warning("Не удалось снять хук мыши: %s", e)

    def _thread_main(self) -> None:
        global _install_failed
        win = _win_api()
        thread_id = 0
        hook = 0
        try:
            # Ссылку на HOOKPROC держим в self._proc: сборщик мусора не должен
            # забрать колбэк, пока жив хук.
            self._proc = HOOKPROC(self._hook_proc)
        except Exception as e:
            _log.warning("Не удалось создать колбэк хука мыши: %s", e)
        try:
            win.ensure_queue()
        except Exception as e:
            _log.debug("Не удалось создать очередь сообщений потока хука: %s", e)
        try:
            thread_id = win.current_thread_id()
            hook = win.set_hook(WH_MOUSE_LL, self._proc)
        except Exception as e:
            _log.warning("Не удалось поставить хук мыши: %s", e)
            hook = 0
        self._hook = hook
        self._thread_id = thread_id
        if hook:
            _install_failed = False
            self._running = True
            _log.info("Хук мыши поставлен (кнопка %d, поток %d)", self._button, thread_id)
        else:
            _install_failed = True
            self._running = False
            _log.warning("Хук мыши не установлен: кнопка %d работать не будет", self._button)
        if self._ready is not None:
            self._ready.set()
        if not hook:
            return
        try:
            if self._stop_requested:
                return
            msg = MSG()
            while True:
                result = win.get_message(msg)
                if result == 0:
                    break  # WM_QUIT
                if result < 0:
                    _log.warning("GetMessageW в потоке хука мыши вернул %d", result)
                    break
                win.translate_message(msg)
                win.dispatch_message(msg)
        except Exception as e:
            _log.warning("Цикл сообщений хука мыши прерван: %s", e)
        finally:
            self._running = False
            if self._hook:
                handle = self._hook
                self._hook = 0
                try:
                    win.unhook(handle)
                except Exception as e:
                    _log.warning("Не удалось снять хук мыши: %s", e)

    def _hook_proc(self, n_code, w_param, l_param):
        """Обработчик WH_MOUSE_LL. Вызывается Windows из нашего потока хука.

        Тело обязано быть безобидным для процесса: любое исключение внутри
        колбэка низкоуровневого хука — включая BaseException — ловится здесь, а
        CallNextHookEx вызывается ВСЕГДА (иначе мышь «залипнет» у чужих
        приложений). Горячий путь (движения мыши) не создаёт Python-объектов:
        структура читается только для XBUTTON.
        """
        try:
            if n_code == HC_ACTION:
                message = w_param if type(w_param) is int else int(w_param)
                target = self._button
                if message in _X_BUTTON_MESSAGES and target:
                    info = _mouse_info(l_param)
                    if info is not None:
                        xbutton = (info.mouseData >> 16) & 0xFFFF
                        if _XBUTTON_TO_BUTTON.get(xbutton) == target:
                            callback = (
                                self._on_press
                                if message == WM_XBUTTONDOWN
                                else self._on_release
                            )
                            if callback is not None:
                                callback()
        except BaseException:  # noqa: BLE001 — хук не имеет права бросать
            _safe_exception("Ошибка в колбэке хука мыши (хук продолжает работать)")
        try:
            return self._call_next(n_code, w_param, l_param)
        except BaseException:  # noqa: BLE001 — последний рубеж перед Windows
            return 0

    def _call_next(self, n_code, w_param, l_param) -> int:
        """CallNextHookEx, который не умеет бросать исключения наружу."""
        try:
            return int(
                _win_api().call_next(
                    self._hook,
                    n_code if type(n_code) is int else int(n_code),
                    w_param if type(w_param) is int else int(w_param),
                    l_param or 0,
                )
            )
        except BaseException as e:  # noqa: BLE001 — в том числе KeyboardInterrupt
            _safe_log(logging.WARNING, "CallNextHookEx недоступен: %s", e)
            return 0