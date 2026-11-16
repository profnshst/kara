"""Инструменты чтения интерфейсов окон: ui_tree, ui_wait, ui_focus (Windows).

Поручение владельца (16.11.2026): от испытанного Windows-MCP берём только
семантику — свои ui_* на UI Automation самой Windows. Журнал, лимиты и
мгновенный «стоп» даёт общий диспетчер (dispatch.py); галочка в настройках
(uia_mode) — как у курсора: включает ТОЛЬКО владелец. Если окно не отдаёт
дерево (браузер, своя отрисовка), инструменты честно говорят об этом и
советуют координаты со снимка look_screen.
"""

import time

from .. import log, uia_tree
from ..uia_tree import UiaError
from .registry import MODE_READ, REGISTRY, ToolError, ToolSpec, register

_log = log.get("kara.tools.uia")

#: Ядро Кары: у него берём настройку uia_mode (см. set_core).
_CORE = None
#: Драйвер UIA: настоящий создаётся лениво, в тестах — двойник (set_driver).
_DRIVER = None

OFF_TEXT = (
    "Чтение интерфейсов окон выключено. Включить его может только "
    "владелец — галочкой в настройках."
)
STOP_TEXT = (
    "Действует аварийный «стоп»: окна не трогаю, пока работу "
    "не разрешат заново."
)
FALLBACK_TEXT = (
    "не отдаёт дерево элементов — скорее всего, это браузер или программа "
    "со своей отрисовкой. Деревом тут не поработать: бери координаты со "
    "снимка look_screen и действуй курсором."
)


def set_core(core) -> None:
    """Регистрирует ядро: из его настроек инструменты берут галочку uia_mode."""
    global _CORE
    _CORE = core


def set_driver(drv) -> None:
    """Подмена драйвера тестами; None возвращает ленивое создание."""
    global _DRIVER
    _DRIVER = drv


def driver():
    global _DRIVER
    if _DRIVER is None:
        _DRIVER = uia_tree.Driver()
    return _DRIVER


def _gate(ctx) -> str:
    """Пустая строка — работать можно; иначе текст отказа для модели."""
    settings = getattr(_CORE, "settings", None)
    if not isinstance(settings, dict):
        settings = {}
    if str(settings.get("uia_mode", "off")) != "on":
        return OFF_TEXT
    if ctx is not None and ctx.cancelled():
        return STOP_TEXT
    return ""


def _check_cancel(ctx) -> None:
    if ctx is not None and ctx.cancelled():
        raise ToolError("Остановлено пользователем — работа с окнами прервана.")


def _int_arg(value, default: int, low: int, high: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _float_arg(value, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _window_title(drv, control) -> str:
    try:
        return str(drv.props(control).get("name") or "")
    except Exception:
        return ""


def _find_window(drv, name: str) -> tuple:
    """(контрол, заголовок, подсказка). Пустое имя — активное окно.

    Подсказка непуста, когда окно не нашлось: там список открытых окон, чтобы
    модель поправила название, а не перебирала варианты вслепую.
    """
    if not name:
        control = drv.active_window()
        return control, _window_title(drv, control), ""
    wanted = name.casefold()
    matches = [(title, ctrl) for title, ctrl in drv.top_windows() if wanted in title.casefold()]
    if matches:
        title, ctrl = matches[0]
        return ctrl, title, ""
    candidates = [title for title, _ in drv.top_windows()]
    hint = ", ".join("«%s»" % title for title in candidates[:8] if title) or "видимых окон нет"
    return None, "", hint


def _node_line(info: dict, level: int) -> str:
    pad = "  " * level
    name = info.get("name")
    name = "«%s»" % name if name else "без названия"
    rect = info.get("rect")
    if rect and len(rect) == 4:
        left, top, right, bottom = rect
        place = " (%d,%d %dx%d)" % (left, top, max(0, right - left), max(0, bottom - top))
    else:
        place = " (координаты недоступны)"
    return "%s[%s] %s%s" % (pad, info.get("type") or "?", name, place)


def _walk(drv, root, depth: int, cancel) -> tuple:
    """Текстовое дерево: (строки, обрезано). Нечитаемый узел помечаем, идём дальше."""
    lines = []
    truncated = False
    deadline = time.monotonic() + uia_tree.UIA_WALK_BUDGET_S
    stack = [(root, 0)]
    while stack:
        if cancel():
            raise ToolError("Остановлено пользователем — обход дерева прерван.")
        if time.monotonic() > deadline:
            truncated = True
            break
        node, level = stack.pop()
        try:
            info = drv.props(node)
        except Exception:
            info = {"type": "?", "name": "", "rect": None}
        lines.append(_node_line(info, level))
        if len(lines) >= uia_tree.UIA_WALK_MAX_ITEMS:
            truncated = True
            break
        if level < depth - 1:
            stack.extend((kid, level + 1) for kid in reversed(drv.children(node)))
    return lines, truncated


def _contains_text(drv, root, text: str, cancel) -> bool:
    """Подстрока ищется в названиях элементов (без регистра)."""
    wanted = text.casefold()
    seen = 0
    stack = [root]
    while stack:
        if cancel():
            raise ToolError("Остановлено пользователем — поиск в окне прерван.")
        node = stack.pop()
        seen += 1
        try:
            info = drv.props(node)
        except Exception:
            info = {"name": ""}
        if wanted in str(info.get("name") or "").casefold():
            return True
        if seen >= uia_tree.UIA_SCAN_MAX_ITEMS:
            break
        stack.extend(reversed(drv.children(node)))
    return False


def ui_tree(args, ctx) -> str:
    refuse = _gate(ctx)
    if refuse:
        return refuse
    data = args if isinstance(args, dict) else {}
    window = str(data.get("window") or "").strip()
    depth = _int_arg(
        data.get("depth"), uia_tree.UIA_WALK_DEPTH_DEFAULT, 1, uia_tree.UIA_WALK_DEPTH_MAX
    )
    try:
        drv = driver()
        control, title, hint = _find_window(drv, window)
        if control is None:
            if hint:
                return "Окно с «%s» среди открытых не нашла. Открытые окна: %s." % (
                    window,
                    hint,
                )
            return "Активного окна не вижу — открой то, чьё дерево нужно показать."
        lines, truncated = _walk(drv, control, depth, ctx.cancelled)
    except UiaError as e:
        _log.info("Дерево окна не удалось: %s", e)
        return "Дерево окна прочитать не вышло: %s. Бери координаты со снимка look_screen." % e
    if not drv.children(control):
        return "Окно «%s» %s" % (title or window, FALLBACK_TEXT)
    head = "Окно «%s»: элементов %d, глубина %d." % (title or window, len(lines), depth)
    tail = ""
    if truncated:
        tail = "\n… (показала первые %d — уменьши глубину или уточни окно)" % uia_tree.UIA_WALK_MAX_ITEMS
    return head + "\n" + "\n".join(lines) + tail


def ui_wait(args, ctx) -> str:
    refuse = _gate(ctx)
    if refuse:
        return refuse
    data = args if isinstance(args, dict) else {}
    text = str(data.get("text") or "").strip()
    if not text:
        return "Скажи, какого текста ждать (параметр text)."
    window = str(data.get("window") or "").strip()
    condition = str(data.get("condition") or "exists").strip().lower()
    if condition not in ("exists", "gone"):
        return "condition понимает exists (появится) или gone (исчезнет)."
    timeout = _float_arg(
        data.get("timeout"), uia_tree.UIA_WAIT_DEFAULT_S, 1.0, uia_tree.UIA_WAIT_MAX_S
    )
    try:
        drv = driver()
    except UiaError as e:
        return "Слой чтения окон недоступен: %s." % e
    started = time.monotonic()
    deadline = started + timeout
    attempts = 0
    last_window = ""
    saw_window = False
    while True:
        _check_cancel(ctx)
        attempts += 1
        found_in_pass = False
        try:
            control, title, _hint = _find_window(drv, window)
            if control is not None:
                saw_window = True
                last_window = title
                found_in_pass = _contains_text(drv, control, text, ctx.cancelled)
        except UiaError as e:
            _log.debug("Проход ожидания не удался: %s", e)
            found_in_pass = False
        matched = found_in_pass if condition == "exists" else (saw_window and not found_in_pass)
        if matched:
            waited = time.monotonic() - started
            if condition == "exists":
                return "Нашла «%s» в окне «%s» за %.1f с (попыток: %d)." % (
                    text,
                    last_window or window,
                    waited,
                    attempts,
                )
            return "Текста «%s» в окне «%s» нет (%.1f с, попыток: %d)." % (
                text,
                last_window or window,
                waited,
                attempts,
            )
        if time.monotonic() >= deadline:
            break
        step_end = time.monotonic() + uia_tree.UIA_WAIT_POLL_S
        while time.monotonic() < step_end:
            _check_cancel(ctx)
            time.sleep(min(0.1, max(0.0, step_end - time.monotonic())))
    if condition == "gone":
        return (
            "Не дождалась исчезновения «%s» в окне «%s» за %.0f с (попыток: %d)."
            % (text, last_window or window or "—", timeout, attempts)
        )
    if window and not saw_window:
        return "Окно с «%s» за %.0f с так и не появилось среди открытых (попыток: %d)." % (
            window,
            timeout,
            attempts,
        )
    hint = (
        " Если это браузер или программа со своей отрисовкой, текст в дереве "
        "может быть недоступен — проверь снимком look_screen."
    )
    return "Не дождалась «%s» в окне «%s» за %.0f с (попыток: %d).%s" % (
        text,
        last_window or window or "—",
        timeout,
        attempts,
        hint if saw_window else "",
    )


def ui_focus(args, ctx) -> str:
    refuse = _gate(ctx)
    if refuse:
        return refuse
    data = args if isinstance(args, dict) else {}
    window = str(data.get("window") or "").strip()
    if not window:
        return "Назови, какое окно поднять (часть названия)."
    try:
        drv = driver()
    except UiaError as e:
        return "Слой чтения окон недоступен: %s." % e
    wanted = window.casefold()
    matches = [(title, ctrl) for title, ctrl in drv.top_windows() if wanted in title.casefold()]
    if not matches:
        names = [title for title, _ in drv.top_windows()]
        where = ""
        if names:
            where = " Открытые окна: %s." % ", ".join("«%s»" % title for title in names[:8])
        return "Окно с «%s» среди открытых не нашла.%s" % (window, where)
    title, control = matches[0]
    if not drv.focus(control):
        return "Окно «%s» не подняла: система не отдала ему передний план." % title
    step_end = time.monotonic() + uia_tree.UIA_FOCUS_SETTLE_S
    while time.monotonic() < step_end:
        _check_cancel(ctx)
        time.sleep(min(0.05, max(0.0, step_end - time.monotonic())))
    foreground = str(drv.foreground_title() or "")
    if wanted in foreground.casefold():
        return "Окно «%s» подняла на передний план." % title
    return "Окно «%s» вызвала, но передний план у «%s» — поднять не вышло." % (
        title,
        foreground or "неизвестного окна",
    )


def register_uia() -> None:
    """Регистрирует инструменты окон (повторный вызов безопасен)."""
    if REGISTRY.get("ui_tree") is not None:
        return
    register(
        ToolSpec(
            name="ui_tree",
            description=(
                "Прочитать дерево интерфейса окна Windows: кнопки, поля, надписи — "
                "с названиями и координатами. Укажи часть названия окна (пусто — "
                "активное окно). Помогает нажимать точно курсором: видно, где какой "
                "элемент. Браузеры и программы со своей отрисовкой дерево не "
                "отдают — тогда инструмент честно скажет и предложит координаты "
                "со снимка look_screen."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window": {
                        "type": "string",
                        "description": "Часть названия окна (регистр не важен). Пусто — активное окно",
                    },
                    "depth": {
                        "type": "number",
                        "description": "Глубина дерева, по умолчанию 3 (потолок 4)",
                    },
                },
                "required": [],
            },
            handler=ui_tree,
            mode=MODE_READ,
            max_output=4000,
            category="windows",
        )
    )
    register(
        ToolSpec(
            name="ui_wait",
            description=(
                "Подождать, пока в окне появится (exists) или исчезнет (gone) текст "
                "по дереву элементов. Отвечает, за сколько дождалась и сколько было "
                "попыток. Текст ищется в названиях элементов окна; если дерево окна "
                "недоступно, честно скажет об этом."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Текст, которого ждём (часть названия элемента)",
                    },
                    "window": {
                        "type": "string",
                        "description": "Часть названия окна (пусто — активное окно)",
                    },
                    "condition": {
                        "type": "string",
                        "enum": ["exists", "gone"],
                        "description": "exists — дождаться появления, gone — дождаться исчезновения",
                    },
                    "timeout": {
                        "type": "number",
                        "description": "Секунды ожидания, по умолчанию 10 (потолок 30)",
                    },
                },
                "required": ["text"],
            },
            handler=ui_wait,
            mode=MODE_READ,
            timeout=uia_tree.UIA_WAIT_MAX_S + 10.0,
            max_output=2000,
            category="windows",
        )
    )
    register(
        ToolSpec(
            name="ui_focus",
            description=(
                "Поднять окно на передний план по части названия (регистр не важен). "
                "Отвечает, окно какого заголовка в итоге на переднем плане; если "
                "название не нашлось, перечислит открытые окна."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window": {
                        "type": "string",
                        "description": "Часть названия окна, которое поднять",
                    },
                },
                "required": ["window"],
            },
            handler=ui_focus,
            mode=MODE_READ,
            timeout=15.0,
            max_output=1000,
            category="windows",
        )
    )
    _log.info("Инструменты окон зарегистрированы")
