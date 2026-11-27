"""Управление курсором мыши: движение, клики, прокрутка (Windows).

Поручение владельца (15.11.2026, этап про курсор): move/click/scroll без
пошаговых подтверждений, с показом позиции перед нажатием и мгновенным
«стоп» (двойной Esc). Технический слой здесь чисто механический: он не знает
ни про настройки, ни про подтверждения — их решает Kara.cursor_tool. Весь
ctypes-слой собран в Driver: в тестах его подменяют двойником, поэтому
настоящая мышь из проверок не двигается никогда.
"""

import ctypes
import ctypes.wintypes
import time

from . import log

_log = log.get("kara.cursor")

#: Пауза после наведения курсора перед нажатием: владелец успевает увидеть
#: позицию и убрать руку с мыши (показ позиции до клика).
CURSOR_CLICK_PAUSE_S = 0.35
#: Пауза после нажатия: страница/приложение успевают отреагировать, прежде
#: чем снимать кадр для честного «экран изменился / не изменился».
CURSOR_SETTLE_S = 0.6
#: Один шаг колеса мыши в «тиках» Windows.
WHEEL_STEP = 120

INPUT_MOUSE = 0
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
SM_CXSCREEN = 0
SM_CYSCREEN = 1
#: Границы ВИРТУАЛЬНОГО рабочего стола (все мониторы вместе).
#: Раньше брались SM_CXSCREEN/SM_CYSCREEN (только первый экран), и координаты
#: на втором мониторе зажимались в первый — на нескольких экранах Каре было
#: не попасть ни на один из них, кроме основного.
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class CursorError(RuntimeError):
    """Курсорное действие не прошло (нет Windows, отказ API, чужой сеанс)."""


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        # ULONG_PTR: размер указателя платформы — size_t ровно это и даёт.
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT)]

    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


_BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


class Driver:
    """Настоящий драйвер поверх user32. Создаётся лениво и только на Windows."""

    def __init__(self):
        if not hasattr(ctypes, "windll"):
            raise CursorError("управление курсором доступно только на Windows")
        self.user32 = ctypes.windll.user32

    def screen_size(self) -> tuple:
        """Размер виртуального рабочего стола (все мониторы), а не первого."""
        return (
            int(self.user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)),
            int(self.user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)),
        )

    def screen_rect(self) -> tuple:
        """Границы виртуального рабочего стола: (left, top, right, bottom).

        Нужны, чтобы правильно зажимать координаты: у монитора слева или сверху
        от основного начало координат отрицательное, и «0..ширина» его отрезает.
        """
        left = int(self.user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        top = int(self.user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        width = int(self.user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        height = int(self.user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        return left, top, left + width, top + height

    def position(self) -> tuple:
        pt = ctypes.wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(pt)):
            raise CursorError("GetCursorPos не сработал")
        return int(pt.x), int(pt.y)

    def move(self, x: int, y: int) -> None:
        if not self.user32.SetCursorPos(int(x), int(y)):
            raise CursorError("SetCursorPos не сработал")

    def _send(self, inp: _INPUT) -> None:
        sent = self.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        if sent != 1:
            raise CursorError("SendInput не принял событие мыши")

    def click(self, button: str = "left") -> None:
        flags = _BUTTON_FLAGS.get(str(button).strip().lower())
        if flags is None:
            raise CursorError("неизвестная кнопка мыши: %s" % button)
        down_flag, up_flag = flags
        self._send(_INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=down_flag)))
        time.sleep(0.02)
        self._send(_INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=up_flag)))

    def scroll(self, steps: int) -> None:
        steps = int(steps)
        if steps == 0:
            return
        data = WHEEL_STEP if steps > 0 else -WHEEL_STEP
        for _ in range(min(abs(steps), 30)):
            self._send(
                _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_WHEEL, mouseData=data))
            )
            time.sleep(0.02)


class FakeDriver:
    """Двойник для тестов: запоминает действия, мышь системы не трогает."""

    def __init__(self, screen=(1920, 1080), pos=(0, 0), origin=(0, 0)):
        self.screen = screen
        self.origin = tuple(origin)
        self.pos = pos
        self.calls = []

    def screen_size(self) -> tuple:
        return tuple(self.screen)

    def screen_rect(self) -> tuple:
        """Границы экрана: начало координат + размер (как у виртуального стола)."""
        left, top = int(self.origin[0]), int(self.origin[1])
        return left, top, left + int(self.screen[0]), top + int(self.screen[1])

    def position(self) -> tuple:
        return tuple(self.pos)

    def move(self, x: int, y: int) -> None:
        self.pos = (int(x), int(y))
        self.calls.append(("move", int(x), int(y)))

    def click(self, button: str = "left") -> None:
        self.calls.append(("click", str(button)))

    def scroll(self, steps: int) -> None:
        self.calls.append(("scroll", int(steps)))
