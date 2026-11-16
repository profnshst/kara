"""Чтение и действия в интерфейсах окон через UI Automation Windows.

Поручение владельца (16.11.2026, после испытания Windows-MCP): «берём только
семантику» — свои инструменты на UI Automation самой Windows, без сторонних
серверов и без Python 3.14. Технический слой здесь чисто механический: он не
знает ни про настройки, ни про журнал, ни про подтверждения — их решает
tools/uia.py. Вся работа с библиотекой uiautomation (ctypes-обёртка над COM
UI Automation) собрана в Driver: в тестах его подменяют двойником, поэтому
настоящие окна из проверок не трогаются никогда.

С 16.11.2026 (task-88) здесь и ДЕЙСТВИЯ: нажатие (Invoke/Toggle/SelectionItem/
Legacy-DoDefaultAction — мышь не двигается), чтение текста (TextPattern/
ValuePattern) и прокрутка (ScrollPattern). Так Кара работает в обычном окне
владельца, где CDP недоступен (Edge 136+ блокирует отладку на основном профиле).
"""

import types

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
#: Пауза после нажатия/прокрутки: окну нужно время перерисоваться, иначе
#: «изменилось ли» проверялось бы слишком рано.
UIA_ACTION_SETTLE_S = 0.4
#: Потолок текста, который отдаём модели из окна (и жёсткий потолок-страховка).
UIA_TEXT_MAX_CHARS = 2000
UIA_TEXT_HARD_CHARS = 4000

#: Нужные нам паттерны UIA: короткое имя → PatternId в библиотеке.
PATTERN_IDS = {
    "Invoke": "InvokePattern",
    "Toggle": "TogglePattern",
    "SelectionItem": "SelectionItemPattern",
    "Legacy": "LegacyIAccessiblePattern",
    "Text": "TextPattern",
    "Value": "ValuePattern",
    "Scroll": "ScrollPattern",
}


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
        """Тип, название, автоматический id и рамка элемента; нечитаемое — пусто."""
        try:
            name = str(control.Name or "")
        except Exception:
            name = ""
        try:
            ctype = str(control.ControlTypeName or "Control")
        except Exception:
            ctype = "Control"
        try:
            automation_id = str(control.AutomationId or "")
        except Exception:
            automation_id = ""
        rect = None
        try:
            raw = control.BoundingRectangle
            rect = (int(raw.left), int(raw.top), int(raw.right), int(raw.bottom))
        except Exception:
            rect = None
        return {
            "type": ctype,
            "name": name,
            "rect": rect,
            "automation_id": automation_id,
        }

    # --- действия (task-88) -------------------------------------------------

    def pattern(self, control, name: str):
        """Объект паттерна UIA или None, если он недоступен.

        Идём через GetPattern(PatternId.*): типовые геттеры вроде GetInvokePattern
        есть только у отдельных классов контролов, а GetPattern работает у любого.
        """
        pid_name = PATTERN_IDS.get(name)
        if not pid_name:
            return None
        pid = getattr(self._auto.PatternId, pid_name, None)
        if pid is None:
            return None
        try:
            return control.GetPattern(pid)
        except Exception:
            return None

    def invoke(self, control) -> str:
        """Нажимает элемент паттерном UIA — мышь НЕ двигается.

        Порядок: Invoke → Toggle → SelectionItem → LegacyIAccessible.DoDefaultAction
        (последний выручает старые и «самодельные» контролы). Пустая строка — ни один
        паттерн не сработал: вызывающий решает, жать курсором или честно сказать.
        """
        for label, method in (
            ("Invoke", "Invoke"),
            ("Toggle", "Toggle"),
            ("SelectionItem", "Select"),
            ("Legacy", "DoDefaultAction"),
        ):
            pattern = self.pattern(control, label)
            if pattern is None:
                continue
            action = getattr(pattern, method, None)
            if action is None:
                continue
            try:
                if action() is False:
                    _log.info("Паттерн %s ответил «не сработало»", label)
                    continue
                return label
            except Exception as e:
                _log.info("Паттерн %s не сработал: %s", label, e.__class__.__name__)
                continue
        return ""

    def text(self, control) -> str:
        """Текст элемента: TextPattern → ValuePattern → LegacyIAccessible → Name."""
        pattern = self.pattern(control, "Text")
        if pattern is not None:
            try:
                text = pattern.DocumentRange.GetText(-1)
                if text and str(text).strip():
                    return str(text)
            except Exception as e:
                _log.debug("TextPattern не отдал текст: %s", e.__class__.__name__)
        for label in ("Value", "Legacy"):
            pattern = self.pattern(control, label)
            if pattern is None:
                continue
            try:
                value = getattr(pattern, "Value", "")
                if value and str(value).strip():
                    return str(value)
            except Exception:
                continue
        try:
            return str(control.Name or "")
        except Exception:
            return ""

    def scroll(self, control, vertical: int = 0, horizontal: int = 0) -> bool:
        """Прокрутка через ScrollPattern; False — паттерна нет или он не ответил."""
        pattern = self.pattern(control, "Scroll")
        if pattern is None:
            return False
        amounts = getattr(self._auto, "ScrollAmount", None)
        no_amount = int(getattr(amounts, "NoAmount", 0) or 0)
        big_in = int(getattr(amounts, "LargeIncrement", 3) or 3)
        big_out = int(getattr(amounts, "LargeDecrement", 2) or 2)
        v = no_amount if not vertical else (big_in if vertical > 0 else big_out)
        h = no_amount if not horizontal else (big_in if horizontal > 0 else big_out)
        try:
            return bool(pattern.Scroll(h, v))
        except Exception as e:
            _log.info("ScrollPattern не сработал: %s", e.__class__.__name__)
            return False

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
    """Узел дерева для тестов: тот же набор данных, что отдаёт props().

    Дополнительно описывает действие: ``invoke_via`` — каким паттерном «нажатие»
    удаётся ("" — ни одним, значит пойдёт курсор), ``no_scroll`` — окно не умеет
    прокручиваться паттерном, ``text`` — текст элемента.
    """

    def __init__(self, type_="Button", name="", rect=(0, 0, 100, 30), children=None,
                 automation_id="", text="", invoke_via="Invoke", no_scroll=False,
                 invoke_fails=False):
        self.type = type_
        self.name = name
        self.rect = tuple(rect)
        self.children = list(children or [])
        self.automation_id = automation_id
        self.text = text
        self.invoke_via = invoke_via
        self.no_scroll = no_scroll
        self.invoke_fails = invoke_fails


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
        self.invoked = []
        self.scrolled = []
        self.on_invoke = None
        self.text_error = False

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
            "automation_id": getattr(control, "automation_id", ""),
        }

    def pattern(self, control, name: str):
        """Двойник: паттерн есть, если узел так сказал (invoke_via)."""
        wanted = getattr(control, "invoke_via", "Invoke")
        if name == wanted:
            return types.SimpleNamespace(name=name)
        if name in ("Text", "Value") and getattr(control, "text", ""):
            return types.SimpleNamespace(name=name)
        return None

    def invoke(self, control) -> str:
        """Двойник нажатия: возвращает способ, которым «нажалось»."""
        self.calls.append(("invoke", getattr(control, "name", "")))
        if getattr(control, "invoke_fails", False):
            return ""
        via = getattr(control, "invoke_via", "Invoke")
        if not via:
            return ""
        self.invoked.append((via, getattr(control, "name", "")))
        if self.on_invoke is not None:
            self.on_invoke(control)
        return via

    def text(self, control) -> str:
        self.calls.append(("text", getattr(control, "name", "")))
        if self.text_error:
            raise UiaError("текст окна не читается")
        return getattr(control, "text", "") or getattr(control, "name", "")

    def scroll(self, control, vertical: int = 0, horizontal: int = 0) -> bool:
        self.calls.append(("scroll", vertical, horizontal))
        if getattr(control, "no_scroll", False):
            return False
        self.scrolled.append((vertical, horizontal))
        if self.on_invoke is not None:
            self.on_invoke(control)
        return True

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
