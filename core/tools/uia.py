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

#: Отпечаток дерева: глубина и сколько элементов в него входит. Мелкий обход
#: идёт и «до», и «после» действия, поэтому он должен быть дешёвым; «до» вообще
#: собирается на ходу при поиске цели (см. _find_elements).
SIGNATURE_DEPTH = 2
SIGNATURE_MAX_ITEMS = 40
#: Что отвечаем, если инструмент снят (стоп или таймаут) до или после действия.
STOPPED_BEFORE_TEXT = (
    "Не успела: инструмент снят (стоп или таймаут) — действие НЕ выполняла. "
    "Проверь окно снимком look_screen."
)
STOPPED_AFTER_TEXT = (
    "%s, но проверить отклик не успела: время инструмента вышло. "
    "Посмотри окно снимком look_screen."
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


def _bool_arg(value, default: bool = True) -> bool:
    """Галочка из аргументов инструмента: None — по умолчанию."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "нет", "no", "off")
    return bool(value)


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


def _window_rect(drv, control):
    """Рамка окна (для колеса и для обрезки точки клика); None, если не прочиталась."""
    try:
        rect = drv.props(control).get("rect")
    except Exception:  # noqa: BLE001 — без рамки просто нет точки
        return None
    return rect if rect and len(rect) == 4 else None


def _find_window(drv, name: str) -> tuple:
    """(контрол, заголовок, подсказка). Пустое имя — активное окно.

    Подсказка непуста, когда окно не нашлось: там список открытых окон, чтобы
    модель поправила название, а не перебирала варианты вслепую. Открытые окна
    перечисляем ОДИН раз: раньше на неудачный поиск приходилось два полных
    обхода рабочего стола.
    """
    if not name:
        control = drv.active_window()
        return control, _window_title(drv, control), ""
    wanted = name.casefold()
    windows = list(drv.top_windows())
    for title, ctrl in windows:
        if wanted in title.casefold():
            return ctrl, title, ""
    candidates = [title for title, _ in windows]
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


def _cancelled(ctx) -> bool:
    """Инструмент снят: «стоп» пользователя ИЛИ таймаут диспетчера.

    Диспетчер, снимая подвисший инструмент по времени, ставит ctx.extra["cancel"]
    (core/tools/dispatch.py). Действие после этого выполнять нельзя: владелец уже
    получил ответ, что работа остановлена.
    """
    try:
        if ctx is not None and ctx.cancelled():
            return True
        extra = getattr(ctx, "extra", None)
        return bool(extra and extra.get("cancel"))
    except Exception:  # noqa: BLE001 — признак отмены не должен ломать действие
        return False


def _walk(drv, root, depth: int, cancel) -> tuple:
    """Текстовое дерево: (строки, причина обрезки, есть ли дети у корня).

    Причина обрезки: "" — показали всё; "limit" — упёрлись в UIA_WALK_MAX_ITEMS;
    "time" — не уложились в бюджет времени (окно отвечает медленно). Раньше
    наружу отдавался один флаг «обрезано», и в ответе всегда писалось «первые
    150» — даже когда дело было во времени.
    """
    lines = []
    reason = ""
    has_children = False
    deadline = time.monotonic() + uia_tree.UIA_WALK_BUDGET_S
    stack = [(root, 0)]
    while stack:
        if cancel():
            raise ToolError("Остановлено пользователем — обход дерева прерван.")
        if time.monotonic() > deadline:
            reason = "time"
            break
        node, level = stack.pop()
        try:
            info = drv.props(node)
        except Exception:
            info = {"type": "?", "name": "", "rect": None}
        lines.append(_node_line(info, level))
        if len(lines) >= uia_tree.UIA_WALK_MAX_ITEMS:
            reason = "limit"
            break
        if level < depth - 1:
            kids = drv.children(node)
            if level == 0:
                has_children = bool(kids)
            stack.extend((kid, level + 1) for kid in reversed(kids))
        elif level == 0:
            # Детей корня всё равно спрашиваем: по ним отличаем «окно не отдаёт
            # дерево» от «дерево есть, но глубина 1». Это тот же один вызов,
            # что делал вызывающий, только без второго обращения к драйверу.
            has_children = bool(drv.children(node))
    return lines, reason, has_children


def _contains_text(drv, root, text: str, cancel, deadline: float = None) -> bool:
    """Подстрока ищется в названиях элементов (без регистра).

    С дедлайном: раньше ограничение было только по числу элементов, и на окне,
    которое отвечает по секунде на элемент, поиск текста жил минутами.
    """
    wanted = text.casefold()
    limit = (
        time.monotonic() + uia_tree.UIA_WALK_BUDGET_S
        if deadline is None
        else float(deadline)
    )
    seen = 0
    stack = [root]
    while stack:
        if cancel():
            raise ToolError("Остановлено пользователем — поиск в окне прерван.")
        if time.monotonic() > limit:
            raise UiaError(uia_tree.UIA_SLOW_TEXT % uia_tree.UIA_WALK_BUDGET_S)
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


def _signature(drv, root, cancel, limit_items: int = SIGNATURE_MAX_ITEMS) -> tuple:
    """Мелкий отпечаток дерева: строки первых элементов до глубины SIGNATURE_DEPTH.

    Обход прекращается, как только набрано limit_items — дешёвая проверка
    «окно отреагировало». Тот же отпечаток собирается на ходу при поиске цели,
    поэтому отдельный проход «до» действию больше не нужен.
    """
    lines = []
    deadline = time.monotonic() + uia_tree.UIA_WALK_BUDGET_S
    stack = [(root, 0)]
    while stack and len(lines) < limit_items:
        if cancel():
            raise ToolError("Остановлено пользователем — проверка окна прервана.")
        if time.monotonic() > deadline:
            break
        node, level = stack.pop()
        try:
            info = drv.props(node)
        except Exception:
            info = {"type": "?", "name": "", "rect": None}
        lines.append(_node_line(info, level))
        if level < SIGNATURE_DEPTH - 1:
            stack.extend((kid, level + 1) for kid in reversed(drv.children(node)))
    return tuple(lines)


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
        lines, reason, has_children = _walk(drv, control, depth, ctx.cancelled)
    except UiaError as e:
        _log.info("Дерево окна не удалось: %s", e)
        return "Дерево окна прочитать не вышло: %s. Бери координаты со снимка look_screen." % e
    if not has_children:
        return "Окно «%s» %s" % (title or window, FALLBACK_TEXT)
    head = "Окно «%s»: элементов %d, глубина %d." % (title or window, len(lines), depth)
    tail = ""
    if reason == "limit":
        tail = "\n… (показала первые %d — уменьши глубину или уточни окно)" % uia_tree.UIA_WALK_MAX_ITEMS
    elif reason == "time":
        tail = (
            "\n… (показала %d элементов за %.0f с — окно отвечает медленно: "
            "уменьши depth или проверь снимком look_screen)"
            % (len(lines), uia_tree.UIA_WALK_BUDGET_S)
        )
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
    control = None
    unresponsive = ""
    while True:
        _check_cancel(ctx)
        attempts += 1
        found_in_pass = False
        try:
            # Окно ищем ОДИН раз и дальше переиспользуем контрол: раньше каждый
            # проход заново перечислял весь рабочий стол (COM-вызовы на каждое
            # окно), а проходов за ожидание были десятки.
            if control is None:
                control, title, _hint = _find_window(drv, window)
                if control is not None:
                    saw_window = True
                    last_window = title
            if control is not None:
                found_in_pass = _contains_text(drv, control, text, ctx.cancelled)
            unresponsive = ""
        except UiaError as e:
            _log.debug("Проход ожидания не удался: %s", e)
            found_in_pass = False
            unresponsive = str(e)
            control = None  # контрол мог устареть — в следующий раз перечитаем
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
    if unresponsive:
        return "Не дождалась «%s» в окне «%s» за %.0f с (попыток: %d): %s." % (
            text,
            last_window or window or "—",
            timeout,
            attempts,
            unresponsive,
        )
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
    windows = list(drv.top_windows())
    matches = [(title, ctrl) for title, ctrl in windows if wanted in title.casefold()]
    if not matches:
        names = [title for title, _ in windows]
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
    """Ищет элементы в окне: (подходящие, похожие названия, отпечаток «до», успели ли).

    Порядок найденных: сначала точное совпадение названия, потом более короткие
    названия (то есть более конкретные кнопки, а не контейнеры).

    Отпечаток «до» собирается на ЭТОМ ЖЕ обходе (глубина SIGNATURE_DEPTH, до
    SIGNATURE_MAX_ITEMS строк) — отдельный проход перед действием больше не
    нужен, а обходов на одно нажатие стало два вместо трёх.
    """
    found = []
    names = []
    lines = []
    seen = 0
    timed_out = False
    deadline = time.monotonic() + uia_tree.UIA_WALK_BUDGET_S
    stack = [(root, 0)]
    while stack:
        if cancel():
            raise ToolError("Остановлено пользователем — поиск элемента прерван.")
        if time.monotonic() > deadline:
            timed_out = True
            break
        if seen >= uia_tree.UIA_SCAN_MAX_ITEMS:
            break
        node, level = stack.pop()
        seen += 1
        try:
            info = drv.props(node)
        except Exception:
            info = {"type": "?", "name": "", "rect": None}
        label = str(info.get("name") or "")
        if label:
            names.append(label)
        # Отпечаток — тот же порядок и та же глубина, что у _signature().
        if len(lines) < SIGNATURE_MAX_ITEMS and level < SIGNATURE_DEPTH:
            lines.append(_node_line(info, level))
        if len(found) < FIND_MAX_ITEMS and _element(info, name, role, automation_id):
            found.append((node, info))
        if len(found) < FIND_MAX_ITEMS:
            stack.extend((kid, level + 1) for kid in reversed(drv.children(node)))
    wanted = name.casefold()

    def order(item):
        label = str(item[1].get("name") or "")
        low = label.casefold()
        return (0 if wanted and low == wanted else 1, len(label))

    found.sort(key=order)
    return found, names, tuple(lines), timed_out


def _change_happened(drv, control, before, cancel):
    """True/False — отпечаток изменился; None — проверить не удалось."""
    try:
        return _signature(drv, control, cancel) != before
    except UiaError as e:
        _log.info("Отклик окна проверить не удалось: %s", e)
        return None


def _change_suffix(drv, control, before, check_change: bool, cancel, what: str) -> str:
    """Хвост ответа про отклик окна (или честное «не проверяла»)."""
    if not check_change:
        return "Отклик не проверяла: проверка выключена (check_change=false)."
    return _change_text(_change_happened(drv, control, before, cancel), what)


def _action_settle(ctx) -> None:
    """Пауза после действия: окну нужно время перерисоваться."""
    step_end = time.monotonic() + uia_tree.UIA_ACTION_SETTLE_S
    while time.monotonic() < step_end:
        _check_cancel(ctx)
        time.sleep(min(0.05, max(0.0, step_end - time.monotonic())))


def _change_text(changed, what: str) -> str:
    """Слова про отклик окна. ``changed`` = None — проверить не удалось."""
    if changed is None:
        return (
            "Отклик не подтвердила: проверить не удалось (окно не ответило или "
            "проверка выключена) — посмотри снимком look_screen."
        )
    if changed:
        return "Окно отреагировало — дерево изменилось."
    return (
        "%s, но видимых изменений в дереве нет. Если это браузер, содержимое "
        "окна в дерево не попадает: проверь снимком look_screen (мелкий участок — "
        "region с увеличением)." % what
    )


def _visible_center(drv, control, rect) -> tuple:
    """Центр видимой части элемента: пересечение с прямоугольником окна.

    Раньше брался просто центр rect: для уехавшего за край окна элемента это
    клик «в никуда» — по соседнему окну или по пустому месту.
    """
    try:
        window_rect = drv.props(control).get("rect")
    except Exception:  # noqa: BLE001 — без рамки окна считаем по элементу
        window_rect = None
    left, top, right, bottom = (int(v) for v in rect[:4])
    if window_rect and len(window_rect) == 4:
        left = max(left, int(window_rect[0]))
        top = max(top, int(window_rect[1]))
        right = min(right, int(window_rect[2]))
        bottom = min(bottom, int(window_rect[3]))
    if right - left <= 0 or bottom - top <= 0:
        return None
    return ((left + right) // 2, (top + bottom) // 2)


def _cursor_click(drv, control, title: str, center: tuple, double: bool = False) -> str:
    """Запасной путь: поднять окно, убедиться в переднем плане и нажать курсором.

    Без подъёма окна клик по экранным координатам уходит в то окно, которое
    оказалось сверху (например, в окно самой Кары), а модель получает «нажала».
    """
    wanted = str(title or "").casefold()
    if not drv.focus(control):
        return "курсором нажать не вышло: окно не поднялось, а клик ушёл бы в чужое"
    foreground = str(drv.foreground_title() or "")
    if wanted and wanted not in foreground.casefold():
        return "курсором нажать не вышло: передний план у «%s», а не у «%s»" % (
            foreground or "неизвестного окна",
            title,
        )
    x, y = int(center[0]), int(center[1])
    try:
        cursor = cursor_driver()
        cursor.move(x, y)
        cursor.click("left")
        if double:
            cursor.click("left")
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
        matches, names, before, timed_out = _find_elements(
            drv, control, name, role, automation_id, ctx.cancelled
        )
    except UiaError as e:
        _log.info("Нажатие: окно не прочиталось: %s", e)
        return "Окно прочитать не вышло: %s. Посмотри снимок look_screen." % e
    where = title or window or "активное окно"
    if not matches:
        similar = ", ".join("«%s»" % item for item in _similar_names(names, name))
        slow = " Окно отвечает медленно — обход прерван." if timed_out else ""
        if similar:
            return (
                "Элемент «%s» в окне «%s» не нашла (нажатия не было). Похожие: %s. "
                "Уточни name или role, либо посмотри ui_tree.%s"
                % (name or automation_id, where, similar, slow)
            )
        return (
            "Элемент «%s» в окне «%s» не нашла, и похожих названий нет (нажатия не было). "
            "Скорее всего, окно не отдаёт содержимое: тогда действуй по снимку "
            "look_screen и курсором.%s" % (name or automation_id, where, slow)
        )
    target, info = matches[0]
    label = str(info.get("name") or name or automation_id)
    check_change = _bool_arg(data.get("check_change"), True)
    if _cancelled(ctx):
        # Диспетчер уже снял инструмент по таймауту (или пользователь дал «стоп»):
        # действие не выполняем, иначе клик случится после ответа «остановлено».
        return STOPPED_BEFORE_TEXT
    try:
        via = str(drv.invoke(target) or "")
    except UiaError as e:
        return "Элемент «%s» нашла, но нажать не вышло: %s." % (label, e)
    if via:
        _action_settle(ctx)
        done = "Нажала «%s» в окне «%s» %s" % (
            label,
            where,
            VIA_TITLES.get(via, "паттерном UIA"),
        )
        if _cancelled(ctx):
            return STOPPED_AFTER_TEXT % done
        return "%s. %s" % (
            done,
            _change_suffix(drv, control, before, check_change, ctx.cancelled, "Нажатие прошло"),
        )
    rect = info.get("rect")
    if not rect or len(rect) != 4:
        return (
            "Элемент «%s» в окне «%s» нашла, но ни один UIA-паттерн не сработал, "
            "и координат у элемента нет — нажать не могу. Посмотри снимок look_screen."
            % (label, where)
        )
    if info.get("offscreen"):
        return (
            "Элемент «%s» в окне «%s» нашла, но он вне экрана (окно свёрнуто или "
            "элемент прокручен) — нажать не могу. Подними окно (ui_focus) и повтори, "
            "либо посмотри снимок look_screen." % (label, where)
        )
    center = _visible_center(drv, control, rect)
    if center is None:
        return (
            "Элемент «%s» в окне «%s» нашла, но он не виден (за краем окна или "
            "перекрыт) — нажать не могу. Посмотри снимок look_screen." % (label, where)
        )
    if _cancelled(ctx):
        return STOPPED_BEFORE_TEXT
    how = _cursor_click(drv, control, title or window, center, double)
    if how.startswith("курсором нажать"):
        return "Элемент «%s» в окне «%s» нашла, но %s." % (label, where, how)
    _action_settle(ctx)
    done = "Нажала «%s» в окне «%s» %s" % (label, where, how)
    if _cancelled(ctx):
        return STOPPED_AFTER_TEXT % done
    return "%s. %s" % (
        done,
        _change_suffix(drv, control, before, check_change, ctx.cancelled, "Нажатие прошло"),
    )


def ui_type(args, ctx) -> str:
    """Вписать текст в поле окна: ValuePattern.SetValue → LegacyIAccessible.SetValue.

    Мышь и клавиатура не нужны. Нет паттерна записи — честно говорим. После
    записи перечитывает поле и показывает, что там теперь.
    """
    refuse = _gate(ctx)
    if refuse:
        return refuse
    data = args if isinstance(args, dict) else {}
    text = data.get("text")
    if text is None:
        return "Скажи, какой текст вписать: параметр text."
    text = str(text)
    name = str(data.get("name") or "").strip()
    automation_id = str(data.get("automation_id") or "").strip()
    role = str(data.get("role") or data.get("type") or "").strip()
    window = str(data.get("window") or "").strip()
    if not (name or role or automation_id):
        return ("Скажи, в какое поле писать: name («Поле для ввода»), role («Edit») "
                "или automation_id.")
    try:
        drv = driver()
        control, title, hint = _find_window(drv, window)
        if control is None:
            if hint:
                return "Окно с «%s» среди открытых не нашла. Открытые окна: %s." % (
                    window, hint,
                )
            return "Активного окна не вижу — открой то, где нужно заполнить поле."
        matches, names, before, timed_out = _find_elements(
            drv, control, name, role, automation_id, ctx.cancelled
        )
    except UiaError as e:
        _log.info("Ввод текста: окно не прочиталось: %s", e)
        return "Окно прочитать не вышло: %s. Посмотри снимок look_screen." % e
    where = title or window or "активное окно"
    if not matches:
        similar = ", ".join("«%s»" % item for item in _similar_names(names, name))
        slow = " Окно отвечает медленно — обход прерван." if timed_out else ""
        if similar:
            return (
                "Поле «%s» в окне «%s» не нашла (текст не вписан). Похожие: %s. "
                "Уточни name или role, либо посмотри ui_tree.%s"
                % (name or automation_id, where, similar, slow)
            )
        return (
            "Поле «%s» в окне «%s» не нашла, и похожих названий нет (текст не вписан). "
            "Скорее всего, окно не отдаёт содержимое: посмотри снимок look_screen.%s"
            % (name or automation_id, where, slow)
        )
    target, info = matches[0]
    label = str(info.get("name") or name or automation_id)
    if _cancelled(ctx):
        return STOPPED_BEFORE_TEXT
    try:
        via = str(drv.set_value(target, text) or "")
    except UiaError as e:
        return "Поле «%s» нашла, но вписать не вышло: %s." % (label, e)
    if not via:
        return (
            "Поле «%s» в окне «%s» нашла, но оно не принимает запись текста "
            "(ни ValuePattern, ни LegacyIAccessible) — вписать не могу. Можно нажать "
            "поле (ui_click) и попробовать ввод с клавиатуры." % (label, where)
        )
    _action_settle(ctx)
    done = "Вписала текст в поле «%s» в окне «%s» (паттерн %s)" % (label, where, via)
    if _cancelled(ctx):
        return STOPPED_AFTER_TEXT % done
    now = ""
    try:
        now = str(drv.text(target) or "")
    except Exception:  # noqa: BLE001 — перечитать поле не обязаны
        now = ""
    if now == text:
        done += ": теперь там «%s»" % now
    return "%s. %s" % (
        done,
        _change_suffix(drv, control, before, _bool_arg(data.get("check_change"), True),
                       ctx.cancelled, "Запись прошла"),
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
            matches, names, _before, timed_out = _find_elements(
                drv, control, name, role, automation_id, ctx.cancelled
            )
            if not matches:
                similar = ", ".join("«%s»" % item for item in _similar_names(names, name))
                slow = " Окно отвечает медленно — обход прерван." if timed_out else ""
                if similar:
                    return "Элемент «%s» в окне «%s» не нашла. Похожие: %s.%s" % (
                        name or automation_id,
                        where,
                        similar,
                        slow,
                    )
                return "Элемент «%s» в окне «%s» не нашла (похожих тоже нет).%s" % (
                    name or automation_id,
                    where,
                    slow,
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
    check_change = _bool_arg(data.get("check_change"), True)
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
        target_rect = None
        if name:
            matches, _names, before, _timed_out = _find_elements(
                drv, control, name, "", "", ctx.cancelled
            )
            if matches:
                target, target_info = matches[0]
                target_rect = target_info.get("rect")
                where = "%s → «%s»" % (where, target_info.get("name") or name)
            else:
                # Цели нет — отпечаток «до» берём отдельным мелким обходом.
                before = _signature(drv, control, ctx.cancelled)
        else:
            before = _signature(drv, control, ctx.cancelled)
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
        if _cancelled(ctx):
            return STOPPED_BEFORE_TEXT
        scrolled = bool(drv.scroll(target, vertical, horizontal))
    except UiaError as e:
        _log.info("Прокрутка окна не удалась: %s", e)
        return "Прокрутить не вышло: %s." % e
    if scrolled:
        _action_settle(ctx)
        done = "Прокрутила окно «%s» %s на %d" % (
            where,
            {"down": "вниз", "up": "вверх", "left": "влево", "right": "вправо"}[direction],
            pages,
        )
        if _cancelled(ctx):
            return STOPPED_AFTER_TEXT % done
        return "%s. %s" % (
            done,
            _change_suffix(drv, control, before, check_change, ctx.cancelled, "Прокрутка прошла"),
        )
    if direction in ("left", "right"):
        return (
            "Окно «%s» не отдаёт паттерн прокрутки, а колесом вбок я не умею — "
            "прокрутить влево/вправо не могу." % where
        )
    # Колесо действует там, где стоит курсор: наводим его на элемент (или на
    # центр окна), иначе прокрутка ушла бы в то окно, которое оказалось сверху.
    point = _visible_center(drv, control, target_rect) if target_rect else None
    if point is None:
        point = _visible_center(drv, control, _window_rect(drv, control))
    if point is None:
        return (
            "Окно «%s» не отдаёт паттерн прокрутки, а координат для колеса нет — "
            "прокрутить не могу. Посмотри снимок look_screen." % where
        )
    steps = -120 * pages if direction == "down" else 120 * pages
    try:
        drv_cursor = cursor_driver()
        drv_cursor.move(point[0], point[1])
        drv_cursor.scroll(steps)
    except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
        return "Прокрутить колесом не вышло: %s." % e.__class__.__name__
    _action_settle(ctx)
    done = "Прокрутила окно «%s» колесом %s на %d" % (
        where,
        {"down": "вниз", "up": "вверх"}[direction],
        pages,
    )
    if _cancelled(ctx):
        return STOPPED_AFTER_TEXT % done
    return "%s. %s" % (
        done,
        _change_suffix(drv, control, before, check_change, ctx.cancelled, "Прокрутка прошла"),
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
                    "check_change": {
                        "type": "boolean",
                        "description": (
                            "Проверять ли, что дерево окна изменилось после нажатия "
                            "(по умолчанию да). Выключи, если окно медленное и проверка "
                            "только тратит время"
                        ),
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
                    "check_change": {
                        "type": "boolean",
                        "description": (
                            "Проверять ли, что дерево окна изменилось после прокрутки "
                            "(по умолчанию да)"
                        ),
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
    register(
        ToolSpec(
            name="ui_type",
            description=(
                "Вписать текст в поле окна: ValuePattern.SetValue (без клавиатуры), "
                "если паттерна нет — LegacyIAccessible.SetValue. Укажи поле: name "
                "(«Поле для ввода»), role («Edit») или automation_id, и text. "
                "Отвечает, что вписала и что теперь в поле; нет паттерна записи — "
                "честно скажет. Так заполняют поля форм в обычных окнах Windows."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Что вписать в поле",
                    },
                    "window": {
                        "type": "string",
                        "description": "Часть названия окна (пусто — активное)",
                    },
                    "name": {
                        "type": "string",
                        "description": "Часть названия поля, например «Поле для ввода»",
                    },
                    "role": {
                        "type": "string",
                        "description": "Тип элемента: Edit, ComboBox…",
                    },
                    "automation_id": {
                        "type": "string",
                        "description": "Автоматический id поля, необязательно",
                    },
                    "check_change": {
                        "type": "boolean",
                        "description": "Проверять ли, что дерево окна изменилось (по умолчанию да)",
                    },
                },
                "required": ["text"],
            },
            handler=ui_type,
            mode=MODE_READ,
            timeout=20.0,
            max_output=2000,
            category="windows",
        )
    )
    _log.info("Действия в окнах зарегистрированы")
