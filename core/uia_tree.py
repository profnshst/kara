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

import queue
import threading
import time
import types

from . import log

_log = log.get("kara.uia")

#: Сколько ждём один COM-вызов UI Automation.
#: Вызовы UIA уходят в чужое приложение и, если оно зависло, могут не вернуться
#: никогда — тогда ядро висело в инструменте окна и даже двойной Esc не читался
#: (отмена проверяется между вызовами). Поэтому каждый COM-вызов идёт в
#: отдельный поток-владелец, а вызывающий ждёт не дольше этого времени.
UIA_CALL_TIMEOUT_S = 2.5
#: Текст отказа, когда окно не ответило: модели нужен понятный выход, а не тишина.
UIA_CALL_TIMEOUT_TEXT = (
    "окно не отвечает: UI Automation не ответил за %.1f с. "
    "Проверь его снимком look_screen или попроси владельца вернуть окно в чувство"
)
#: Текст отказа, когда окно отвечает, но обход не уложился в бюджет времени.
UIA_SLOW_TEXT = (
    "окно отвечает слишком медленно: обход не уложился в %.0f с. "
    "Уменьши глубину (depth) или проверь окно снимком look_screen"
)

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
#: Шаг 1.5 с: каждый проход — это обход элементов COM, чаще незачем.
UIA_WAIT_POLL_S = 1.5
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


def _init_thread_com() -> None:
    """Готовит COM в ТЕКУЩЕМ потоке — без этого UIA-вызовы падают.

    Библиотека uiautomation — обёртка над COM, а COM инициализируется в каждом
    потоке отдельно. comtypes делает это при импорте, а импорт uiautomation
    случается в ГЛАВНОМ потоке (когда создаётся Driver), поэтому рабочий поток
    UIA оставался без инициализации: каждый вызов падал с «Не был произведён
    вызов CoInitialize», и все инструменты окон отвечали «UI Automation не
    отвечает» (находка 27.11.2026 — перезапуск не лечил, потому что дефект в
    коде, а не в настройке).

    Проверено на живом процессе: без вызова — OSError WinError -2147221008,
    с вызовом — дерево читается (7 окон).
    """
    try:
        import uiautomation as auto

        auto.InitializeUIAutomationInCurrentThread()
    except Exception as e:  # noqa: BLE001 — пусть первый вызов упадёт со своей ошибкой
        _log.warning("COM для потока UIA не поднялся: %s", e.__class__.__name__)


class _CallWorker:
    """Один поток для COM-вызовов UIA с ожиданием по времени.

    Зачем отдельный поток: прервать COM-вызов к зависшему чужому окну нельзя —
    ни `join`, ни таймаутом. Зато можно не ждать его самому: вызывающий получает
    отказ через UIA_CALL_TIMEOUT_S и остаётся живым (и видит «стоп»), а висящий
    вызов остаётся в потоке-демоне и умрёт вместе с процессом.

    После таймаута поток считается испорченным: следующий вызов поднимает новый
    (старый может так и не вернуться), иначе одно зависшее окно отключило бы
    чтение интерфейсов до перезапуска Кары.
    """

    def __init__(self):
        self._jobs: "queue.Queue" = queue.Queue()
        self._lock = threading.Lock()
        self._thread = None
        self._poisoned = False

    def call(self, func, args, timeout: float):
        with self._lock:
            if self._poisoned or self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._loop, name="kara-uia", daemon=True
                )
                self._poisoned = False
                self._thread.start()
        box: dict = {}
        done = threading.Event()
        self._jobs.put((func, args, box, done))
        if not done.wait(timeout):
            with self._lock:
                self._poisoned = True
            raise UiaError(UIA_CALL_TIMEOUT_TEXT % timeout)
        error = box.get("error")
        if error is not None:
            raise error
        return box.get("value")

    def _loop(self) -> None:
        # COM — в этом потоке, до первого вызова: см. _init_thread_com.
        _init_thread_com()
        while True:
            job = self._jobs.get()
            if job is None:
                return
            func, args, box, done = job
            try:
                box["value"] = func(*args)
            except BaseException as e:  # noqa: BLE001 — исключение несём вызывающему
                box["error"] = e
            finally:
                done.set()


_worker_lock = threading.Lock()
_worker = _CallWorker()


def _uia_worker() -> _CallWorker:
    global _worker
    with _worker_lock:
        if _worker._poisoned:  # noqa: SLF001 — внутренний признак своего же класса
            _worker = _CallWorker()
        return _worker


def run_with_timeout(func, *args, timeout: float = None):
    """Выполняет COM-вызов UIA и не ждёт дольше timeout (по умолчанию 2.5 с).

    Любая ошибка внутри вызова (в том числе UiaError) возвращается вызывающему
    как есть; превышение времени — UiaError с понятным текстом.
    """
    limit = UIA_CALL_TIMEOUT_S if timeout is None else float(timeout)
    return _uia_worker().call(func, args, limit)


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
        return run_with_timeout(self._active_window)

    def _active_window(self):
        control = self._auto.GetFocusedControl()
        if control is None:
            raise UiaError("не вижу активного окна")
        root = control.GetTopLevelControl()
        if root is None:
            raise UiaError("у активного элемента нет окна-родителя")
        return root

    def top_windows(self) -> list:
        """Видимые окна верхнего уровня: [(заголовок, контрол)]."""
        return run_with_timeout(self._top_windows)

    def _top_windows(self) -> list:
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
        return run_with_timeout(self._children, control)

    def _children(self, control) -> list:
        try:
            return list(control.GetChildren())
        except Exception:
            return []

    def props(self, control) -> dict:
        """Тип, название, автоматический id, рамка и видимость элемента.

        ``offscreen`` нужен вызывающему: по нему решается, можно ли вообще
        жать по координатам (элемент в свёрнутом окне — это клик «в никуда»).
        """
        return run_with_timeout(self._props, control)

    def _props(self, control) -> dict:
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
        try:
            offscreen = bool(control.IsOffscreen)
        except Exception:
            offscreen = False
        return {
            "type": ctype,
            "name": name,
            "rect": rect,
            "automation_id": automation_id,
            "offscreen": offscreen,
        }

    # --- действия (task-88) -------------------------------------------------

    def _pattern_raw(self, control, name: str):
        """Объект паттерна UIA или None, если он недоступен.

        Идём через GetPattern(PatternId.*): типовые геттеры вроде GetInvokePattern
        есть только у отдельных классов контролов, а GetPattern работает у любого.
        Вызывается ТОЛЬКО из потока UIA (внутри run_with_timeout): COM-объект
        паттерна нельзя использовать в другом потоке.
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
        """Нажимает элемент паттерном UIA — мышь НЕ двигается."""
        return run_with_timeout(self._invoke, control)

    def _invoke(self, control) -> str:
        """Порядок: Invoke → Toggle → SelectionItem → LegacyIAccessible.

        Пустая строка — ни один паттерн не сработал: вызывающий решает, жать
        курсором или честно сказать.
        """
        for label, method in (
            ("Invoke", "Invoke"),
            ("Toggle", "Toggle"),
            ("SelectionItem", "Select"),
            ("Legacy", "DoDefaultAction"),
        ):
            pattern = self._pattern_raw(control, label)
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
        return run_with_timeout(self._text, control)

    def _text(self, control) -> str:
        pattern = self._pattern_raw(control, "Text")
        if pattern is not None:
            try:
                text = pattern.DocumentRange.GetText(-1)
                if text and str(text).strip():
                    return str(text)
            except Exception as e:
                _log.debug("TextPattern не отдал текст: %s", e.__class__.__name__)
        for label in ("Value", "Legacy"):
            pattern = self._pattern_raw(control, label)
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
        return run_with_timeout(self._scroll, control, vertical, horizontal)

    def _scroll(self, control, vertical: int = 0, horizontal: int = 0) -> bool:
        pattern = self._pattern_raw(control, "Scroll")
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

    def set_value(self, control, text: str) -> str:
        """Вписать текст в поле: ValuePattern.SetValue → LegacyIAccessible.SetValue.

        Пустая строка — ни один паттерн записи не сработал (поле только для чтения
        либо не отдаёт паттерн). Клавиатуру не трогаем: мышь и фокус не нужны.
        """
        return run_with_timeout(self._set_value, control, text)

    def _set_value(self, control, text: str) -> str:
        for label in ("Value", "Legacy"):
            pattern = self._pattern_raw(control, label)
            if pattern is None:
                continue
            action = getattr(pattern, "SetValue", None)
            if action is None:
                continue
            try:
                if action(text) is False:
                    _log.info("Паттерн %s.SetValue ответил «не сработало»", label)
                    continue
                return label
            except Exception as e:
                _log.info("Паттерн %s.SetValue не сработал: %s", label, e.__class__.__name__)
                continue
        return ""

    def focus(self, control) -> bool:
        """Поднимает окно и отдаёт ему фокус; True — если система приняла."""
        return run_with_timeout(self._focus, control)

    def _focus(self, control) -> bool:
        try:
            control.SetActive()
            control.SetFocus()
            return True
        except Exception as e:
            _log.info("Подъём окна не удался: %s", e.__class__.__name__)
            return False

    def foreground_title(self) -> str:
        """Заголовок окна на переднем плане; пусто, если не прочиталось."""
        return run_with_timeout(self._foreground_title)

    def _foreground_title(self) -> str:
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
                 invoke_fails=False, offscreen=False):
        self.type = type_
        self.name = name
        self.rect = tuple(rect)
        self.children = list(children or [])
        self.automation_id = automation_id
        self.text = text
        self.invoke_via = invoke_via
        self.no_scroll = no_scroll
        self.invoke_fails = invoke_fails
        self.offscreen = offscreen


class FakeDriver:
    """Двойник для тестов: дерево задаёт тест, окна системы не трогаются.

    ``props_delay`` / ``children_delay`` — «медленное окно»: вызов висит столько
    секунд. Нужно, чтобы проверять бюджет обхода и таймауты без настоящих окон.
    """

    def __init__(self, windows=None, active=None, foreground="", raise_focus=False,
                 focus_changes_foreground=True, props_delay=0.0, children_delay=0.0):
        self.windows = list(windows or [])
        self.active = active
        self.foreground = foreground
        self.raise_focus = raise_focus
        self.focus_changes_foreground = focus_changes_foreground
        self.props_delay = props_delay
        self.children_delay = children_delay
        self.focused = []
        self.calls = []
        self.invoked = []
        self.scrolled = []
        self.on_invoke = None
        self.text_error = False
        self.set_values = []

    def active_window(self):
        self.calls.append(("active_window",))
        if self.active is None:
            raise UiaError("не вижу активного окна")
        return self.active

    def top_windows(self) -> list:
        self.calls.append(("top_windows",))
        return list(self.windows)

    def children(self, control) -> list:
        self.calls.append(("children", getattr(control, "name", "")))
        if self.children_delay:
            time.sleep(self.children_delay)
        return list(getattr(control, "children", []))

    def props(self, control) -> dict:
        self.calls.append(("props", getattr(control, "name", "")))
        if self.props_delay:
            time.sleep(self.props_delay)
        return {
            "type": getattr(control, "type", ""),
            "name": getattr(control, "name", ""),
            "rect": getattr(control, "rect", None),
            "automation_id": getattr(control, "automation_id", ""),
            "offscreen": getattr(control, "offscreen", False),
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

    def set_value(self, control, text: str) -> str:
        """Двойник записи: пишем в text узла; no_value — «паттерна записи нет»."""
        self.calls.append(("set_value", getattr(control, "name", ""), text))
        if getattr(control, "no_value", False):
            return ""
        control.text = text
        self.set_values.append((getattr(control, "name", ""), text))
        return "Value"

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
