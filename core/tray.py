"""Иконка в трее: шесть пунктов и вызов окна настроек.

Меню разрослось до 23 пунктов верхнего уровня, и владелец выбрал вариант
«трей из шести строк, остальное — окно „Настройки…“ с вкладками». Поэтому здесь
остались только иконка, шесть пунктов и запуск окна; все обработчики (доступ,
голос, память, журналы, задачи, плагины) живут в core/settings_ui.py и
переиспользуются оттуда — копий логики нет.

Инвариант доступа не ослаблен: режим меняет только человек — из вкладки
«Доступ» окна настроек. Инструмента смены режима у модели нет и быть не должно.
"""

import asyncio
import base64
import ctypes
import ctypes.wintypes
import os
import subprocess
import threading
import time
import winreg

from . import log, paths
from .version import VERSION

_log = log.get("kara.tray")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "Kara"
#: Маркер «автозапуск был включён»: его читает установщик, чтобы вернуть запись
#: Run после переустановки. Деинсталлятор удаляет значение Run
#: (uninsdeletevalue + RegDeleteValue), а пункт «autostart» в мастере по
#: умолчанию снят — 23.11.2026 после переустановки Кара перестала
#: подниматься при входе в Windows, и владелец искал причину.
AUTOSTART_MARKER = "autostart.state"
#: Контакт автора в «О программе». Пусто по умолчанию: установщик передают другим
#: людям, и личный адрес в поставке не нужен. Впишите сюда строку — она появится
#: в «О программе» сама (см. contact_line()).
AUTHOR_EMAIL = ""
ABOUT_TITLE = "О программе — Кара"
#: Класс окна всплывающего меню Windows: по нему видно, что меню открыто.
MENU_WINDOW_CLASS = "#32768"
#: Панели оболочки, которые обязаны быть ВИДНЫ поверх окна Кары: «список программ
#: в трее» (панель скрытых значков), системные панели (звук, сеть, календарь),
#: «Пуск» и поиск. Живая жалоба владельца 11.11.2026: он открывает список
#: программ в трее, а Кара через секунду снова сверху — меню не успеть открыть.
#: Причина была в том, что сторож следил ТОЛЬКО за меню самой Кары.
SHELL_MENU_CLASSES = ("#32768",)
SHELL_FLYOUT_CLASSES = (
    "NotifyIconOverflowWindow",              # панель скрытых значков (Windows 10)
    "TopLevelWindowForOverflowXamlIsland",   # она же (Windows 11)
    "Windows.UI.Core.CoreWindow",            # системные панели: звук, сеть, календарь
    "XamlExplorerHostIslandWindow",          # «Пуск», поиск, быстрые настройки
    "Shell_InputSwitchTopLevelWindow",       # переключатель раскладки
)
#: Панель задач. Она видна ВСЕГДА, поэтому учитываем её только под курсором —
#: иначе Кара теряла бы «поверх всех» навсегда.
SHELL_TASKBAR_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
#: Насколько расширяем прямоугольник панели задач при проверке курсора, пиксели.
TASKBAR_CURSOR_MARGIN = 8
#: Панель оболочки считаем «всплывающей», только если она заметно меньше экрана.
#: Живая проверка 11.11.2026: `Windows.UI.Core.CoreWindow` бывает полноэкранной
#: поверхностью (0,0)-(2560,1440), видимой ВСЕГДА — без этого фильтра Кара
#: уступала бы верх постоянно.
FLYOUT_MAX_SCREEN_SHARE = 0.8
#: Как часто сторож проверяет, не открылось ли меню, секунды.
MENU_WATCH_INTERVAL = 0.15


def _visible_shell_windows() -> list:
    """[(класс, (left, top, right, bottom))] для видимых окон верхнего уровня."""
    if os.name != "nt":
        return []
    found = []
    user32 = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        buffer = ctypes.create_unicode_buffer(128)
        if not user32.GetClassNameW(hwnd, buffer, 128):
            return True
        rect = ctypes.wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        found.append((buffer.value, (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(callback, 0)
    return found


def _cursor_position():
    """(x, y) курсора или None."""
    if os.name != "nt":
        return None
    point = ctypes.wintypes.POINT()
    if not ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
        return None
    return (point.x, point.y)


def _point_in(rect, point) -> bool:
    left, top, right, bottom = rect
    return (left - TASKBAR_CURSOR_MARGIN) <= point[0] <= (right + TASKBAR_CURSOR_MARGIN) and (
        top - TASKBAR_CURSOR_MARGIN
    ) <= point[1] <= (bottom + TASKBAR_CURSOR_MARGIN)


def _screen_size():
    """(ширина, высота) экрана или None."""
    if os.name != "nt":
        return None
    user32 = ctypes.windll.user32
    width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return (width, height) if width > 0 and height > 0 else None


def _is_flyout_sized(rect) -> bool:
    """Похоже ли окно на всплывающую панель, а не на полноэкранную поверхность."""
    screen = _screen_size()
    if screen is None:
        return True
    left, top, right, bottom = rect
    return (right - left) <= screen[0] * FLYOUT_MAX_SCREEN_SHARE and (
        bottom - top
    ) <= screen[1] * FLYOUT_MAX_SCREEN_SHARE


def shell_popup_is_open() -> bool:
    """Нужно ли уступить верх оболочке Windows.

    Три случая: открыто меню (любое — класс ``#32768``); открыта панель скрытых
    значков или системная панель (и она меньше экрана); курсор находится над
    панелью задач. Пока это так, окно Кары отпускает «поверх всех», иначе меню и
    список программ проваливаются под аватара.
    """
    windows = _visible_shell_windows()
    if not windows:
        return False
    cursor = _cursor_position()
    for class_name, rect in windows:
        if class_name in SHELL_MENU_CLASSES:
            return True
        if class_name in SHELL_FLYOUT_CLASSES and _is_flyout_sized(rect):
            return True
        if class_name in SHELL_TASKBAR_CLASSES and cursor is not None:
            if _point_in(rect, cursor):
                return True
    return False


def menu_is_open() -> bool:
    """Открыто ли НАШЕ всплывающее меню (меню трея).

    Windows рисует меню отдельным окном класса «#32768». Перебираем окна рабочего
    стола и ищем среди них такое — СВОЁ (по PID), чужие меню трогать нельзя.

    Проверять именно ``GetForegroundWindow()`` нельзя: pystray перед показом меню
    вызывает SetForegroundWindow для СВОЕГО окна, и активным остаётся оно, а не
    меню — живая проверка 10.11.2026 показала, что так меню не замечается вовсе.

    Нужно потому, что окно Кары теперь всегда «поверх всех» (1.8.3) — и меню трея
    уходило под аватара (жалоба владельца 10.11.2026).
    """
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def callback(hwnd, _lparam):
            buffer = ctypes.create_unicode_buffer(64)
            if not user32.GetClassNameW(hwnd, buffer, 64):
                return True
            if buffer.value != MENU_WINDOW_CLASS:
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) == os.getpid():
                found.append(hwnd)
                return False  # дальше искать нечего
            return True

        user32.EnumWindows(callback, 0)
        return bool(found)
    except Exception:  # noqa: BLE001 — сторож не важнее работы Кары
        return False


def watch_menu(should_stop, send, is_open=shell_popup_is_open) -> None:
    """Просит окно приостановить «поверх всех», пока верх нужен оболочке.

    Меню трея, список программ в трее, системные панели и панель задач под
    курсором — всё это должно быть видно поверх Кары. Команды шлём только на
    переходах (нужно уступить / можно вернуться), чтобы не дёргать окно каждые
    0.15 с.
    """
    paused = False
    while not should_stop():
        try:
            opened = is_open()
            if opened and not paused:
                send("topmost_pause")
                paused = True
                _log.debug("Меню трея открыто — «поверх всех» приостановлен")
            elif not opened and paused:
                send("topmost_resume")
                paused = False
                _log.debug("Меню трея закрыто — «поверх всех» возвращён")
        except Exception as e:  # noqa: BLE001
            _log.debug("Сторож меню: %s", e.__class__.__name__)
        time.sleep(MENU_WATCH_INTERVAL)


def contact_line() -> str:
    """Строка с контактом для «О программе» (пустая, если контакт не задан)."""
    return "\n\nПо всем вопросам пишите: %s" % AUTHOR_EMAIL if AUTHOR_EMAIL else ""


def autostart_command() -> str:
    """Команда автозапуска — через скрытый стартер, а не powershell.exe напрямую.

    powershell.exe — консольная программа, и её консоль в Windows 11 отдаётся
    Windows Terminal: ключ «-WindowStyle Hidden» такое окно НЕ скрывает, поэтому
    при автозапуске рядом с Карой появлялось окно командной строки (жалоба
    владельца 06.11.2026). Стартер kara_launch.vbs запускает скрипт со скрытым
    окном. Путь не зашит: при переносе папки пункт «Автозапуск» надо переключить
    заново, но в реестр попадёт актуальный путь.
    """
    root = paths.PROJECT_ROOT
    script = root / "scripts" / "start_kara.ps1"
    starter = root / "scripts" / "kara_launch.vbs"
    if starter.is_file():
        return 'wscript.exe //B //Nologo "%s" "%s"' % (starter, script)
    return (
        "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden "
        '-File "' + str(script) + '"'
    )


def build_about_text(s: dict | None = None) -> str:
    if s is None:
        from .config import load_settings

        s = load_settings()
    ptt = str(s.get("ptt_key", "f9")).upper()
    see = str(s.get("see_hotkey", "f10")).upper()
    clip = str(s.get("clip_hotkey", "f8")).upper()
    chat = str(s.get("chat_key", "c")).upper()
    from .config import MOUSE_PTT_LABELS

    try:
        mouse = MOUSE_PTT_LABELS.get(int(s.get("ptt_mouse", 0) or 0), MOUSE_PTT_LABELS[0])
    except (TypeError, ValueError):
        mouse = MOUSE_PTT_LABELS[0]
    return (
        "Кара, версия %s — голосовой ассистент в стиле Detroit: Become Human.\n\n"
        "Аватар-андроид живёт на рабочем столе: слушает голос и отвечает вслух,\n"
        "смотрит на экран, ищет в интернете, читает файлы, ссылки и буфер обмена,\n"
        "ставит напоминания и ведёт текстовый диалог.\n\n"
        "Глобальные клавиши:\n"
        "  %s (удерживать) — говорить с Карой\n"
        "  %s — показать экран (снимок приложится к следующему вопросу)\n"
        "  %s — объяснить то, что скопировано в буфер обмена\n"
        "  Ctrl+Alt+K — показать или скрыть аватар\n"
        "  Микрофон мышью: %s (настраивается в «Настройках…»)\n\n"
        "Клавиша диалога (%s) работает, только когда окно Кары активно —\n"
        "чтобы не перехватывать набор текста в других приложениях.\n\n"
        "Меню в трее (шесть пунктов):\n"
        "  «Стоп!» — аварийный стоп инструментов в один клик.\n"
        "  «Показать» / «Скрыть» — управляют аватаром (одна строка).\n"
        "  «Диалог с Карой…» — открыть окно чата в любой момент (глобально).\n"
        "  «Настройки…» — клавиши, доступ, голос, память, журналы, задачи и плагины.\n"
        "  «О программе…» — этот текст.\n"
        "  «Выход» — закрыть Кару.\n\n"
        "В окне «Настройки…» (вкладки):\n"
        "  «Общие» — клавиши, кнопка мыши для микрофона, громкость, автозапуск,\n"
        "  API-ключ; «Доступ» — три ступени и выход из рабочей папки;\n"
        "  «Голос» — узнавать хозяина, пороги и профили;\n"
        "  «Память и журналы» — что Кара помнит, очистка памяти и истории, журналы;\n"
        "  «Задачи и плагины» — фоновые задачи, субагенты, папка плагинов.\n\n"
        "В окне чата: текст, ссылки, картинки и текстовые файлы\n"
        "(перетащить или вставить картинку по Ctrl+V).\n"
        "Кара сама открывает это окно, когда хочет показать ссылки\n"
        "или длинный текст: адреса в окне кликабельны.\n"
        "Ответы приходят в окно аватара, озвучку можно отключить.\n\n"
        "В окне аватара:\n"
        "  G — андроид-стиль · -/= — бледность · [/] — яркость · M — режим\n"
        "  H — скрыть · B — подложка · Esc — выход\n"
        "  Ctrl+Alt+тащить — переместить · Ctrl+Alt+колесо — зум\n\n"
        "Индикация на груди:\n"
        "  Синий — ждёт · Бирюзовый — слушает голос\n"
        "  Оранжевый — думает · Фиолетовый — говорит\n"
        "  Голубой — смотрит на экран · Салатовый — ищет в интернете\n"
        "  Красный — ошибка\n\n"
        "Файлы настроек:\n"
        "  .env — ключ API, модели, голос\n"
        "  settings.json — клавиши, доступ и голос (редактируется в «Настройках…»)\n"
        "  настройки окна (яркость, бледность, положение) — в данных Godot,\n"
        "    файл user://settings.cfg; preview\\settings.cfg — только заводские\n"
        "    значения, он вшит в сборку и не редактируется\n"
        "  история диалога и логи — в каталоге данных пользователя\n\n"
        "Память Кары:\n"
        "  долгосрочная — memory.md в каталоге данных (можно править руками);\n"
        "  посмотреть и очистить — в «Настройках…», вкладка «Память и журналы».\n\n"
        "Документы и браузер:\n"
        "  Кара читает docx, pdf, xlsx и текст, создаёт документы Word и PDF,\n"
        "  правит Word в копии и работает в браузере Edge (с подтверждениями)."
        "%s"
    ) % (VERSION, ptt, see, clip, mouse, chat, contact_line())


def show_about(s: dict | None = None) -> None:
    text = build_about_text(s)
    # Контакт автора может быть пустым (личный адрес в поставке не нужен):
    # тогда строка про «пишите» просто не появляется.
    ps = _ABOUT_PS.replace(
        "%TEXT%", (text + contact_line()).replace("\n", "\r\n")
    ).replace("%EMAIL%", AUTHOR_EMAIL)
    b64 = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-EncodedCommand",
                b64,
            ],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return
    except Exception:
        pass
    import ctypes

    ctypes.windll.user32.MessageBoxW(0, text + contact_line(), ABOUT_TITLE, 0x40)


_ABOUT_PS = r"""
Add-Type -AssemblyName System.Windows.Forms | Out-Null
Add-Type -AssemblyName System.Drawing | Out-Null
$form = New-Object System.Windows.Forms.Form
$form.Text = 'О программе — Кара'
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$form.BackColor = [System.Drawing.Color]::FromArgb(247, 247, 249)
$form.FormBorderStyle = 'FixedDialog'
$form.Font = New-Object System.Drawing.Font('Segoe UI', 10)
$link = New-Object System.Windows.Forms.LinkLabel
$link.Text = '%EMAIL%'
$link.AutoSize = $false
$link.Height = 36
$link.Dock = 'Bottom'
$link.TextAlign = 'MiddleCenter'
$link.LinkBehavior = 'AlwaysUnderline'
$link.LinkColor = [System.Drawing.Color]::FromArgb(10, 88, 202)
$link.Add_Click({ Start-Process ('mailto:' + $link.Text) })
$text = New-Object System.Windows.Forms.TextBox
$text.Multiline = $true
$text.ReadOnly = $true
$text.ScrollBars = 'None'
$text.BorderStyle = 'None'
$text.WordWrap = $true
$text.BackColor = $form.BackColor
$text.Font = $form.Font
$text.Dock = 'Fill'
$text.Text = @'
%TEXT%
'@
$text.SelectionStart = 0
$text.SelectionLength = 0
$form.Controls.Add($text)
$form.Controls.Add($link)
$screen = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$flags = [System.Windows.Forms.TextFormatFlags]::WordBreak
$sz = [System.Windows.Forms.TextRenderer]::MeasureText(
    $text.Text, $text.Font,
    (New-Object System.Drawing.Size(600, 20000)), $flags
)
$h = [int][Math]::Ceiling($sz.Height) + 56
$maxH = [int]($screen.Height - 80)
if ($h -gt $maxH) { $h = $maxH; $text.ScrollBars = 'Vertical' }
$form.ClientSize = New-Object System.Drawing.Size(620, $h)
$form.Add_Shown({ $form.ActiveControl = $link })
$form.ShowDialog() | Out-Null
"""


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def autostart_marker_path():
    """Путь маркера автозапуска — рядом с данными пользователя.

    Каталог берём через ``paths.resolve``, а не хардкодом: проверки уводят
    ``paths.DATA_DIR`` во временную папку, и реальные ``%LOCALAPPDATA%\\Kara``
    при этом не трогаются.
    """
    return paths.resolve(AUTOSTART_MARKER)


def _sync_autostart_marker(enabled: bool) -> None:
    """Синхронизирует маркер с состоянием автозапуска.

    Маркер нужен установщику: деинсталлятор удаляет запись Run из реестра, а
    пункт «autostart» в мастере установки по умолчанию снят. Без маркера
    переустановка молча выключала автозапуск (живая жалоба 23.11.2026).

    Ошибка записи маркера не важнее самой настройки: реестр уже переключён, а
    маркер — только подсказка для установщика, и он обновится при следующем
    переключении галочки.
    """
    try:
        marker = autostart_marker_path()
        if enabled:
            marker.write_text("1", encoding="utf-8")
        else:
            try:
                marker.unlink()
            except FileNotFoundError:
                pass
    except OSError as e:  # noqa: BLE001 — маркер не важнее настройки
        _log.warning("Маркер автозапуска не обновлён: %s", e.__class__.__name__)


def set_autostart(enabled: bool) -> None:
    """Включает или выключает автозапуск и запоминает выбор для установщика."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
    except OSError as e:
        _log.warning("Автозапуск: %s", e)
        return
    _sync_autostart_marker(enabled)


def open_settings(kara, loop):
    """Тонкая обёртка: окно настроек живёт в core/settings_ui.py.

    Оставлена для scripts/check_dialogs.ps1 и старых вызовов: логики здесь нет.
    """
    from . import settings_ui

    return settings_ui.open_settings_window(kara, loop)


def start_tray(kara, loop) -> None:
    import pystray
    from PIL import Image

    from . import settings_ui

    icon_path = paths.PROJECT_ROOT / "assets" / "icon" / "tray_icon.png"

    def send(cmd: str) -> None:
        asyncio.run_coroutine_threadsafe(
            kara.bridge.send({"type": "command", "command": cmd}), loop
        )

    def request_quit() -> None:
        """Просит цикл событий завершиться штатно (микрофон, история, мост)."""
        events = getattr(kara, "_events", None)
        if events is None:
            _log.warning("Очередь событий недоступна — штатный выход невозможен")
            return
        loop.call_soon_threadsafe(events.put_nowait, "quit")

    def do_exit(icon, item) -> None:
        request_quit()
        #: Сторож верхнего окна больше не нужен: без этого его поток жил бы до
        #: конца процесса (вреда нет, он daemon, но путь останова был мёртвым —
        #: нашлось инспекцией 11.11.2026).
        stop_watch.set()
        icon.stop()

    def do_emergency_stop(icon, item) -> None:
        """Аварийный стоп: глушит выполнение инструментов немедленно."""
        asyncio.run_coroutine_threadsafe(kara.do_emergency_stop(), loop)

    #: Состояние окна теперь сообщает само окно (visibility: shown/hidden/
    #: minimized), ядро кладёт его в kara.window_visible — поэтому подпись
    #: следует за реальностью, а не за прошлым нажатием. Локальная память нужна
    #: лишь как запасной вариант: окно ещё не отчиталось (старая сборка окна).
    state = {"visible": True}

    def window_visible() -> bool:
        known = getattr(kara, "window_visible", None)
        if isinstance(known, bool):
            return known
        return state["visible"]

    def toggle_window(icon, item) -> None:
        if not isinstance(getattr(kara, "window_visible", None), bool):
            state["visible"] = not window_visible()
        #: toggle работает и в диалоговом режиме: раньше команда делала что-то
        #: только при ручном режиме, и пункт «Скрыть/Показать» был мёртвым.
        #: Из свёрнутого состояния окно разворачивается само (preview.gd).
        send("toggle")

    menu = pystray.Menu(
        pystray.MenuItem("Стоп!", do_emergency_stop),
        pystray.MenuItem(
            lambda item: "Скрыть" if window_visible() else "Показать",
            toggle_window,
        ),
        pystray.MenuItem("Диалог с Карой…", lambda icon, item: send("chat_open")),
        pystray.MenuItem(
            "Настройки…",
            lambda icon, item: settings_ui.run_guarded(
                "Настройки", settings_ui.open_settings_window, kara, loop
            ),
        ),
        pystray.MenuItem(
            "О программе…",
            lambda icon, item: settings_ui.run_guarded("О программе", show_about, kara.settings),
        ),
        pystray.MenuItem("Выход", do_exit),
    )
    img = Image.open(icon_path).convert("RGBA").resize((64, 64), Image.LANCZOS)
    img.load()
    icon = pystray.Icon("Kara", img, "Кара — голосовой ассистент", menu)

    stop_watch = threading.Event()

    def setup(icon_) -> None:
        icon_.visible = True
        #: Сторож меню: пока открыто меню трея, окно Кары отпускает «поверх
        #: всех» — иначе меню проваливается под аватар (жалоба владельца
        #: 10.11.2026). Запускаем только для настоящей иконки pystray: в
        #: проверках иконка подменяется, и лишний поток там не нужен.
        if type(icon_).__module__.startswith("pystray"):
            threading.Thread(
                target=watch_menu, args=(stop_watch.is_set, send), daemon=True
            ).start()
            _log.info("Сторож меню трея запущен")

    threading.Thread(target=lambda: icon.run(setup=setup), daemon=True).start()
