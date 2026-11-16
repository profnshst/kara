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
#: Драйвер курсора (запасной путь нажатия и прокрутки): тоже подменяемый.
_CURSOR = None

#: Сколько элементов искать при поиске цели нажатия/чтения.
FIND_MAX_ITEMS = 25
#: Сколько похожих названий показывать, когда элемент не нашёлся.
SIMILAR_MAX = 8
#: Потолок текста окна: рабочий и абсолютный (страховка от правки константы).
TEXT_MAX_CHARS = uia_tree.UIA_TEXT_MAX_CHARS
TEXT_HARD_CHARS = uia_tree.UIA_TEXT_HARD_CHARS
TRUNCATION_NOTE = "… (текст окна обрезан — показаны первые %d символов)"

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


def set_cursor(drv) -> None:
    """Подмена курсора тестами; None возвращает ленивое создание."""
    global _CURSOR
    _CURSOR = drv


def cursor_driver():
    """Драйвер курсора для запасного пути нажатия и прокрутки."""
    global _CURSOR
    if _CURSOR is None:
        from .. import cursor as cursor_mod

        _CURSOR = cursor_mod.Driver()
    return _CURSOR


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


# --- действия в окне: ui_click, ui_text, ui_scroll (task-88) ----------------
#
# Зачем: Edge 136+ (у владельца 157) блокирует remote-debugging на основном
# профиле, поэтому в ЕГО браузере CDP недоступен в принципе. Остаётся работать
# через интерфейс: дерево элементов, нажатие паттерном UIA (мышь не двигается),
# чтение текста и прокрутка. Всё под той же галочкой uia_mode.

#: Как называем способы нажатия в ответе модели.
VIA_TITLES = {
    "Invoke": "паттерном Invoke",
    "Toggle": "паттерном Toggle",
    "SelectionItem": "паттерном SelectionItem",
    "Legacy": "через LegacyIAccessible",
}


def _element(info: dict, name: str, role: str, automation_id: str) -> bool:
    """Подходит ли элемент под запрос (подстрока без регистра, пустое — не фильтр)."""
    if automation_id:
        if str(info.get("automation_id") or "").casefold() != automation_id.casefold():
            return False
    if role and role.casefold() not in str(info.get("type") or "").casefold():
        return False
    if name and name.casefold() not in str(info.get("name") or "").casefold():
        return False
    return True


def _find_elements(drv, root, name: str, role: str, automation_id: str, cancel) -> tuple:
    """Ищет элементы в окне: (подходящие [(контрол, инфо)], похожие названия).

    Порядок найденных: сначала точное совпадение названия, потом более короткие
    названия (то есть более конкретные кнопки, а не контейнеры).
    """
    found = []
    names = []
    seen = 0
    deadline = time.monotonic() + uia_tree.UIA_WALK_BUDGET_S
    stack = [root]
    while stack:
        if cancel():
            raise ToolError("Остановлено пользователем — поиск элемента прерван.")
        if time.monotonic() > deadline or seen >= uia_tree.UIA_SCAN_MAX_ITEMS:
            break
        node = stack.pop()
        seen += 1
        try:
            info = drv.props(node)
        except Exception:
            info = {"type": "?", "name": "", "rect": None}
        label = str(info.get("name") or "")
        if label:
            names.append(label)
        if len(found) < FIND_MAX_ITEMS and _element(info, name, role, automation_id):
            found.append((node, info))
        if len(found) < FIND_MAX_ITEMS:
            stack.extend(reversed(drv.children(node)))
    wanted = name.casefold()

    def order(item):
        label = str(item[1].get("name") or "")
        low = label.casefold()
        return (0 if wanted and low == wanted else 1, len(label))

    found.sort(key=order)
    return found, names


def _tree_signature(drv, control, cancel) -> tuple:
    """Отпечаток видимого дерева: (число элементов, первые названия).

    По нему проверяем, сработало ли действие: если дерево изменилось — окно
    отреагировало. Отпечаток дешёвый: глубокий обход тут не нужен.
    """
    lines, _truncated = _walk(drv, control, 2, cancel)
    return (len(lines), tuple(lines[:12]))


def _action_settle(ctx) -> None:
    """Пауза после действия: окну нужно время перерисоваться."""
    step_end = time.monotonic() + uia_tree.UIA_ACTION_SETTLE_S
    while time.monotonic() < step_end:
        _check_cancel(ctx)
        time.sleep(min(0.05, max(0.0, step_end - time.monotonic())))


def _change_text(changed: bool, what: str) -> str:
    if changed:
        return "Окно отреагировало — дерево изменилось."
    return (
        "%s, но видимых изменений в дереве нет. Если это браузер, содержимое "
        "окна в дерево не попадает: проверь снимком look_screen (мелкий участок — "
        "region с увеличением)." % what
    )


def _cursor_click(center: tuple, double: bool = False) -> str:
    """Запасной путь: настоящий курсор в центр элемента (координаты экранные)."""
    x, y = int(center[0]), int(center[1])
    try:
        drv = cursor_driver()
        drv.move(x, y)
        drv.click("left")
        if double:
            drv.click("left")
    except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
        _log.info("Курсорный клик по элементу не удался: %s", e.__class__.__name__)
        return "курсором нажать не вышло (%s)" % e.__class__.__name__
    return "курсором в (%d, %d)" % (x, y)


def ui_click(args, ctx) -> str:
    """Нажать элемент окна по имени/роли/automation_id.

    Сначала паттерн UIA (мышь не двигается), иначе — курсор в центр элемента
    (координаты у UIA экранные, поэтому units="screen"). Если элемента нет,
    честно говорим об этом и показываем похожие названия.
    """
    refuse = _gate(ctx)
    if refuse:
        return refuse
    data = args if isinstance(args, dict) else {}
    name = str(data.get("name") or "").strip()
    automation_id = str(data.get("automation_id") or "").strip()
    role = str(data.get("role") or data.get("type") or "").strip()
    window = str(data.get("window") or "").strip()
    double = bool(data.get("double"))
    if not (name or role or automation_id):
        return "Скажи, что нажимать: name («Заказы»), role («Button») или automation_id."
    try:
        drv = driver()
        control, title, hint = _find_window(drv, window)
        if control is None:
            if hint:
                return "Окно с «%s» среди открытых не нашла. Открытые окна: %s." % (
                    window,
                    hint,
                )
            return "Активного окна не вижу — открой то, где нужно нажать."
        matches, names = _find_elements(drv, control, name, role, automation_id, ctx.cancelled)
    except UiaError as e:
        _log.info("Нажатие: окно не прочиталось: %s", e)
        return "Окно прочитать не вышло: %s. Посмотри снимок look_screen." % e
    where = title or window or "активное окно"
    if not matches:
        similar = ", ".join("«%s»" % item for item in _similar_names(names, name))
        if similar:
            return (
                "Элемент «%s» в окне «%s» не нашла (нажатия не было). Похожие: %s. "
                "Уточни name или role, либо посмотри ui_tree."
                % (name or automation_id, where, similar)
            )
        return (
            "Элемент «%s» в окне «%s» не нашла, и похожих названий нет (нажатия не было). "
            "Скорее всего, окно не отдаёт содержимое: тогда действуй по снимку "
            "look_screen и курсором." % (name or automation_id, where)
        )
    target, info = matches[0]
    label = str(info.get("name") or name or automation_id)
    before = _tree_signature(drv, control, ctx.cancelled)
    try:
        via = str(drv.invoke(target) or "")
    except UiaError as e:
        return "Элемент «%s» нашла, но нажать не вышло: %s." % (label, e)
    if via:
        _action_settle(ctx)
        changed = _tree_signature(drv, control, ctx.cancelled) != before
        return "Нажала «%s» в окне «%s» %s. %s" % (
            label,
            where,
            VIA_TITLES.get(via, "паттерном UIA"),
            _change_text(changed, "Нажатие прошло"),
        )
    rect = info.get("rect")
    if not rect or len(rect) != 4:
        return (
            "Элемент «%s» в окне «%s» нашла, но ни один UIA-паттерн не сработал, "
            "и координат у элемента нет — нажать не могу. Посмотри снимок look_screen."
            % (label, where)
        )
    center = ((int(rect[0]) + int(rect[2])) // 2, (int(rect[1]) + int(rect[3])) // 2)
    how = _cursor_click(center, double)
    if how.startswith("курсором нажать"):
        return "Элемент «%s» в окне «%s» нашла, но %s." % (label, where, how)
    _action_settle(ctx)
    changed = _tree_signature(drv, control, ctx.cancelled) != before
    return "Нажала «%s» в окне «%s» %s. %s" % (
        label,
        where,
        how,
        _change_text(changed, "Нажатие прошло"),
    )


def _similar_names(names: list, wanted: str) -> list:
    """Похожие названия для честной подсказки: по общим буквам, без дублей."""
    needle = (wanted or "").casefold()
    result = []
    for name in names:
        label = " ".join(str(name).split())
        if not label or label in result:
            continue
        low = label.casefold()
        if needle and (low[:3] in needle or needle[:3] in low):
            result.append(label)
        elif not needle:
            result.append(label)
        if len(result) >= SIMILAR_MAX:
            break
    return result


def text_limit(max_chars=None) -> int:
    """Потолок текста окна: рабочий TEXT_MAX_CHARS и жёсткий TEXT_HARD_CHARS."""
    hard = max(1, int(TEXT_HARD_CHARS))
    running = min(max(1, int(TEXT_MAX_CHARS)), hard)
    if max_chars is None:
        return running
    try:
        wanted = int(max_chars)
    except (TypeError, ValueError):
        return running
    if wanted <= 0:
        return running
    return min(wanted, running)


def cut_text(text: str, limit: int) -> str:
    """Обрезает текст окна и честно помечает это (пометка входит в лимит)."""
    text = str(text or "")
    if limit <= 0 or len(text) <= limit:
        return text
    probe = TRUNCATION_NOTE % limit
    if limit <= len(probe) + 1:
        return text[:limit]
    note = TRUNCATION_NOTE % max(0, limit - len(probe))
    return text[: max(0, limit - len(note))] + note


def _clean_text(raw: str) -> str:
    """Текст окна: без управляющих символов, с нормальными переводами строк."""
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    kept = []
    for line in lines:
        if line or (kept and kept[-1]):
            kept.append(line)
    while kept and not kept[-1]:
        kept.pop()
    return "\n".join(kept).strip()


def ui_text(args, ctx) -> str:
    """Прочитать текст окна или элемента (TextPattern/ValuePattern).

    Это замена чтению страницы через CDP: у браузера владельца отладка закрыта,
    а текст в дереве доступен. Длинный текст честно помечается обрезкой.
    """
    refuse = _gate(ctx)
    if refuse:
        return refuse
    data = args if isinstance(args, dict) else {}
    window = str(data.get("window") or "").strip()
    name = str(data.get("name") or "").strip()
    automation_id = str(data.get("automation_id") or "").strip()
    role = str(data.get("role") or data.get("type") or "").strip()
    limit = text_limit(data.get("max_chars"))
    try:
        drv = driver()
        control, title, hint = _find_window(drv, window)
        if control is None:
            if hint:
                return "Окно с «%s» среди открытых не нашла. Открытые окна: %s." % (
                    window,
                    hint,
                )
            return "Активного окна не вижу — открой то, чей текст нужно прочитать."
        where = title or window or "активное окно"
        target = control
        if name or automation_id:
            matches, names = _find_elements(
                drv, control, name, role, automation_id, ctx.cancelled
            )
            if not matches:
                similar = ", ".join("«%s»" % item for item in _similar_names(names, name))
                if similar:
                    return "Элемент «%s» в окне «%s» не нашла. Похожие: %s." % (
                        name or automation_id,
                        where,
                        similar,
                    )
                return "Элемент «%s» в окне «%s» не нашла (похожих тоже нет)." % (
                    name or automation_id,
                    where,
                )
            target, _info = matches[0]
            where = "%s → «%s»" % (where, _info.get("name") or name)
        text = _clean_text(drv.text(target))
    except UiaError as e:
        _log.info("Чтение текста окна не удалось: %s", e)
        return (
            "Текст окна прочитать не вышло: %s. Мелкий участок читай снимком: "
            "look_screen с region." % e
        )
    if not text:
        return (
            "В окне «%s» текста не видно: похоже, содержимое в дерево не попадает "
            "(браузер или своя отрисовка). Читай снимком: look_screen, для мелкого "
            "участка — region с увеличением." % where
        )
    return "Текст окна «%s»:\n%s" % (where, cut_text(text, limit))


def ui_scroll(args, ctx) -> str:
    """Прокрутить окно или элемент: ScrollPattern, иначе колесо курсора."""
    refuse = _gate(ctx)
    if refuse:
        return refuse
    data = args if isinstance(args, dict) else {}
    direction = str(data.get("direction") or "down").strip().lower()
    if direction not in ("down", "up", "left", "right"):
        return "direction понимает down, up, left или right."
    pages = _int_arg(data.get("pages"), 1, 1, 10)
    window = str(data.get("window") or "").strip()
    name = str(data.get("name") or "").strip()
    try:
        drv = driver()
        control, title, hint = _find_window(drv, window)
        if control is None:
            if hint:
                return "Окно с «%s» среди открытых не нашла. Открытые окна: %s." % (
                    window,
                    hint,
                )
            return "Активного окна не вижу — открой то, что нужно прокрутить."
        where = title or window or "активное окно"
        target = control
        if name:
            matches, names = _find_elements(drv, control, name, "", "", ctx.cancelled)
            if matches:
                target, _info = matches[0]
                where = "%s → «%s»" % (where, _info.get("name") or name)
        before = _tree_signature(drv, control, ctx.cancelled)
        vertical = 0
        horizontal = 0
        if direction == "down":
            vertical = pages
        elif direction == "up":
            vertical = -pages
        elif direction == "right":
            horizontal = pages
        else:
            horizontal = -pages
        scrolled = bool(drv.scroll(target, vertical, horizontal))
    except UiaError as e:
        _log.info("Прокрутка окна не удалась: %s", e)
        return "Прокрутить не вышло: %s." % e
    if scrolled:
        _action_settle(ctx)
        changed = _tree_signature(drv, control, ctx.cancelled) != before
        return "Прокрутила окно «%s» %s на %d. %s" % (
            where,
            {"down": "вниз", "up": "вверх", "left": "влево", "right": "вправо"}[direction],
            pages,
            _change_text(changed, "Прокрутка прошла"),
        )
    if direction in ("left", "right"):
        return (
            "Окно «%s» не отдаёт паттерн прокрутки, а колесом вбок я не умею — "
            "прокрутить влево/вправо не могу." % where
        )
    steps = -120 * pages if direction == "down" else 120 * pages
    try:
        drv_cursor = cursor_driver()
        drv_cursor.scroll(steps)
    except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
        return "Прокрутить колесом не вышло: %s." % e.__class__.__name__
    _action_settle(ctx)
    changed = _tree_signature(drv, control, ctx.cancelled) != before
    return "Прокрутила окно «%s» колесом %s на %d. %s" % (
        where,
        {"down": "вниз", "up": "вверх"}[direction],
        pages,
        _change_text(changed, "Прокрутка прошла"),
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


def register_uia_actions() -> None:
    """Регистрирует действия в окнах: ui_click, ui_text, ui_scroll (task-88).

    Работают за той же галочкой uia_mode, что и чтение: это путь для окна
    владельца, где CDP недоступен (Edge 136+ закрывает отладку на основном
    профиле). Повторный вызов безопасен.
    """
    if REGISTRY.get("ui_click") is not None:
        return
    register(
        ToolSpec(
            name="ui_click",
            description=(
                "Нажать элемент окна Windows: кнопку, ссылку, пункт меню. Ищи по "
                "name (часть названия), role (Button, Hyperlink, MenuItem…) или "
                "automation_id; окно — по части названия (пусто — активное). "
                "Нажатие идёт паттерном UIA — мышь не двигается; если паттерна нет, "
                "курсор наводится в центр элемента. Отвечает честно: что нажала, "
                "каким способом, отреагировало ли окно; если элемента нет — покажет "
                "похожие названия. Так работаем в браузере владельца, где отладка "
                "CDP закрыта."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Часть названия элемента: «Заказы», «Войти»",
                    },
                    "window": {
                        "type": "string",
                        "description": "Часть названия окна (пусто — активное окно)",
                    },
                    "role": {
                        "type": "string",
                        "description": "Тип элемента: Button, Hyperlink, MenuItem, Edit…",
                    },
                    "automation_id": {
                        "type": "string",
                        "description": "Автоматический id элемента, если знаешь точно",
                    },
                    "double": {
                        "type": "boolean",
                        "description": "Двойное нажатие (для курсорного пути)",
                    },
                },
                "required": [],
            },
            handler=ui_click,
            mode=MODE_READ,
            timeout=20.0,
            max_output=2000,
            category="windows",
        )
    )
    register(
        ToolSpec(
            name="ui_text",
            description=(
                "Прочитать текст окна или элемента (UI Automation: TextPattern/"
                "ValuePattern). Это замена чтению страницы: работает в обычном "
                "браузере владельца, где отладка CDP закрыта. Укажи окно (пусто — "
                "активное), при желании name элемента и max_chars. Длинный текст "
                "обрезается с честной пометкой."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window": {
                        "type": "string",
                        "description": "Часть названия окна (пусто — активное окно)",
                    },
                    "name": {
                        "type": "string",
                        "description": "Часть названия элемента, если нужен его текст",
                    },
                    "role": {"type": "string", "description": "Тип элемента, необязательно"},
                    "automation_id": {
                        "type": "string",
                        "description": "Автоматический id элемента, необязательно",
                    },
                    "max_chars": {
                        "type": "number",
                        "description": "Сколько символов вернуть (по умолчанию 2000, потолок 4000)",
                    },
                },
                "required": [],
            },
            handler=ui_text,
            mode=MODE_READ,
            timeout=20.0,
            max_output=TEXT_HARD_CHARS + 200,
            category="windows",
        )
    )
    register(
        ToolSpec(
            name="ui_scroll",
            description=(
                "Прокрутить окно или элемент: сначала паттерном UIA ScrollPattern, "
                "если его нет — колесом курсора (для длинных страниц). direction: "
                "down, up, left или right; pages — сколько «экранов» (по умолчанию 1). "
                "Отвечает, отреагировало ли окно."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "direction": {
                        "type": "string",
                        "enum": ["down", "up", "left", "right"],
                        "description": "Куда прокрутить (по умолчанию вниз)",
                    },
                    "pages": {
                        "type": "number",
                        "description": "Сколько прокрутить, по умолчанию 1 (потолок 10)",
                    },
                    "window": {
                        "type": "string",
                        "description": "Часть названия окна (пусто — активное окно)",
                    },
                    "name": {
                        "type": "string",
                        "description": "Часть названия элемента, если прокрутить нужно его",
                    },
                },
                "required": [],
            },
            handler=ui_scroll,
            mode=MODE_READ,
            timeout=20.0,
            max_output=2000,
            category="windows",
        )
    )
    _log.info("Действия в окнах зарегистрированы")
