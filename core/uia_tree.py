"""Чтение интерфейсов окон через UI Automation Windows (ui_tree/ui_wait/ui_focus).

Поручение владельца (16.11.2026, после испытания Windows-MCP): «берём только
семантику» — свои инструменты на UI Automation самой Windows, без сторонних
серверов и без Python 3.14. Технический слой здесь чисто механический: он не
знает ни про настройки, ни про журнал, ни про подтверждения — их решает
tools/uia.py. Вся работа с библиотекой uiautomation (ctypes-обёртка над COM
UI Automation) собрана в Driver: в тестах его подменяют двойником, поэтому
настоящие окна из проверок не трогаются никогда.
"""

from . import log

_log = log.get("kara.uia")

#: Глубина обхода дерева по умолчанию и потолок (больше — дольше и шумнее).
UIA_WALK_DEPTH_DEFAULT = 3
UIA_WALK_DEPTH_MAX = 4
#: Сколько элементов показываем в дереве за один вызов.
UIA_WALK_MAX_ITEMS = 150
#: Бюджет времени на один обход дерева (странные окна могут отвечать медленно).
UIA_WALK_BUDGET_S = 10.0
#: Сколько элементов просматриваем за один проход поиска текста.
UIA_SCAN_MAX_ITEMS = 250
#: Ожидание текста в окне: шаг опроса, значение по умолчанию и потолок.
UIA_WAIT_POLL_S = 0.5
UIA_WAIT_DEFAULT_S = 10.0
UIA_WAIT_MAX_S = 30.0
#: Пауза после подъёма окна: система успевает переставить передний план.
UIA_FOCUS_SETTLE_S = 0.4


class UiaError(RuntimeError):
    """UIA-действие не прошло (нет Windows, библиотеки, окно не отвечает)."""


class Driver:
    """Настоящий драйвер поверх библиотеки uiautomation.

    Библиотека импортируется лениво: без неё ядро живёт, а инструменты честно
    отвечают, что слой чтения окон недоступен.
    """

    def __init__(self):
        try:
            import uiautomation as auto
        except Exception as e:
            raise UiaError(
                "библиотека UI Automation недоступна (%s)" % e.__class__.__name__
            ) from e
        self._auto = auto

    def active_window(self):
        """Корневой контрол окна, которое сейчас на переднем плане."""
        control = self._auto.GetFocusedControl()
        if control is None:
            raise UiaError("не вижу активного окна")
        root = control.GetTopLevelControl()
        if root is None:
            raise UiaError("у активного элемента нет окна-родителя")
        return root

    def top_windows(self) -> list:
        """Видимые окна верхнего уровня: [(заголовок, контрол)]."""
        result = []
        try:
            desktop = self._auto.GetRootControl()
        except Exception as e:
            raise UiaError("UI Automation не отвечает") from e
        if desktop is None:
            return result
        for child in desktop.GetChildren():
            try:
                if child.IsOffscreen:
                    continue
            except Exception:
                continue
            try:
                result.append((str(child.Name or ""), child))
            except Exception:
                continue
        return result

    def children(self, control) -> list:
        """Дети элемента; нечитаемый узел — пустой список, обход не падает."""
        try:
            return list(control.GetChildren())
        except Exception:
            return []

    def props(self, control) -> dict:
        """Тип, название и рамка элемента; что нечитаемо — пустое значение."""
        try:
            name = str(control.Name or "")
        except Exception:
            name = ""
        try:
            ctype = str(control.ControlTypeName or "Control")
        except Exception:
            ctype = "Control"
        rect = None
        try:
            raw = control.BoundingRectangle
            rect = (int(raw.left), int(raw.top), int(raw.right), int(raw.bottom))
        except Exception:
            rect = None
        return {"type": ctype, "name": name, "rect": rect}

    def focus(self, control) -> bool:
        """Поднимает окно и отдаёт ему фокус; True — если система приняла."""
        try:
            control.SetActive()
            control.SetFocus()
            return True
        except Exception as e:
            _log.info("Подъём окна не удался: %s", e.__class__.__name__)
            return False

    def foreground_title(self) -> str:
        """Заголовок окна на переднем плане; пусто, если не прочиталось."""
        try:
            control = self._auto.GetFocusedControl()
            root = control.GetTopLevelControl() if control is not None else None
            return str(root.Name or "") if root is not None else ""
        except Exception:
            return ""


class FakeNode:
    """Узел дерева для тестов: тот же набор данных, что отдаёт props()."""

    def __init__(self, type_="Button", name="", rect=(0, 0, 100, 30), children=None):
        self.type = type_
        self.name = name
        self.rect = tuple(rect)
        self.children = list(children or [])


class FakeDriver:
    """Двойник для тестов: дерево задаёт тест, окна системы не трогаются."""

    def __init__(self, windows=None, active=None, foreground="", raise_focus=False,
                 focus_changes_foreground=True):
        self.windows = list(windows or [])
        self.active = active
        self.foreground = foreground
        self.raise_focus = raise_focus
        self.focus_changes_foreground = focus_changes_foreground
        self.focused = []
        self.calls = []

    def active_window(self):
        self.calls.append(("active_window",))
        if self.active is None:
            raise UiaError("не вижу активного окна")
        return self.active

    def top_windows(self) -> list:
        self.calls.append(("top_windows",))
        return list(self.windows)

    def children(self, control) -> list:
        return list(getattr(control, "children", []))

    def props(self, control) -> dict:
        return {
            "type": getattr(control, "type", ""),
            "name": getattr(control, "name", ""),
            "rect": getattr(control, "rect", None),
        }

    def focus(self, control) -> bool:
        if self.raise_focus:
            return False
        title = getattr(control, "name", "")
        self.focused.append(title)
        if self.focus_changes_foreground:
            self.foreground = title
        return True

    def foreground_title(self) -> str:
        return self.foreground
