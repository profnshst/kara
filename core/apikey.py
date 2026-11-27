import asyncio
import os
import re
import sys
from pathlib import Path

#: openai импортируется ЛЕНИВО (см. проверку ключа): ~0,7 с и сотни модулей
#: на старте ядра, а нужен только при проверке ключа.

from . import log, secret
from .config import ZVENOAI_BASE_URL, ZVENOAI_MODEL

_log = log.get("kara.apikey")

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
KEY_NAME = "ZVENOAI_API_KEY"
# Подсказка остаётся на месте ключа: сам ключ теперь лежит в DPAPI.
ENV_HINT = "# Ключ хранится зашифрованным (DPAPI): %LOCALAPPDATA%\\Kara\\key.bin"

#: Надписи в окне ввода ключа: обычная и две объясняющие.
DIALOG_PROMPT = "Вставь ключ с zveno.ai (начинается с sk-): Ctrl+V или кнопка «Вставить»"
PROMPT_MISSING = "Ключ не настроен — вставь ключ с zveno.ai (начинается с sk-):"
PROMPT_BROKEN = "Ключ повреждён — введи ключ заново (zveno.ai, sk-…):"
#: Объяснения для человека: разные для «ключа нет» и «ключ не расшифровался».
NO_KEY_HINT = (
    "Ключ API не настроен — нажмите «API-ключ…» в трее "
    "(или введите ключ в открывшемся окне)."
)
BROKEN_KEY_HINT = (
    "Файл ключа повреждён — введите ключ заново (трей → «API-ключ…»). "
    "Ключ сохранялся, но больше не расшифровывается."
)


def _stored_state() -> str:
    """Состояние файла ключа: ok / missing / broken. Никогда не бросает."""
    try:
        return secret.load_key_info()[1]
    except Exception:  # noqa: BLE001 — состояние не важнее показа окна
        return secret.STATE_MISSING


def key_hint() -> str:
    """Что сказать человеку про ключ: пусто, если ключ на месте.

    «Файла нет» и «файл не расшифровался» — разные случаи: во втором ключ был,
    но потерялся (повреждён или его писал другой пользователь Windows).
    """
    if read_key():
        return ""
    if _stored_state() == secret.STATE_BROKEN:
        return BROKEN_KEY_HINT
    return NO_KEY_HINT


def dialog_prompt() -> str:
    """Надпись в окне ввода ключа: обычная, «ключа нет» или «ключ повреждён»."""
    if read_key():
        return DIALOG_PROMPT
    if _stored_state() == secret.STATE_BROKEN:
        return PROMPT_BROKEN
    return PROMPT_MISSING


def _env_key_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return False
    return stripped.split("=", 1)[0].strip() == KEY_NAME


def _clean_value(raw: str) -> str:
    """Снимает пробелы и обрамляющие кавычки: '  sk-x  ' -> 'sk-x'."""
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value.strip()


def _read_env_lines() -> list:
    """Строки .env, устойчиво к кодировке.

    Установщик мог записать файл в ANSI/cp1251 — строгое чтение UTF-8 бросало
    UnicodeDecodeError и роняло работу с ключом, поэтому перебираем кодировки.
    """
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return ENV_PATH.read_text(encoding=encoding).splitlines()
        except UnicodeDecodeError:
            continue
        except OSError:
            return []
    return []


def _read_env_key() -> str:
    """Legacy: ключ открытым текстом в .env (для переноса в DPAPI)."""
    for line in _read_env_lines():
        if _env_key_line(line):
            return _clean_value(line.split("=", 1)[1])
    return ""


def read_key() -> str:
    """Ключ: сначала DPAPI, затем переменная окружения, затем legacy-значение .env."""
    key = secret.load_key().strip()
    if key:
        return key
    key = os.getenv(KEY_NAME, "").strip()
    if key:
        return key
    return _read_env_key()


def save_key(key: str) -> None:
    """Шифрует ключ через DPAPI; открытым текстом в .env больше не пишем."""
    secret.store_key(key.strip())


def _write_lines(path: Path, lines) -> None:
    """Атомарная запись: обрыв не портит существующий файл."""
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _blank_env_key() -> None:
    """Убирает legacy-ключ из .env, оставляя подсказку."""
    lines = _read_env_lines()
    if not lines:
        return
    out = []
    hinted = False
    changed = False
    for line in lines:
        if _env_key_line(line):
            if not hinted:
                out.append(ENV_HINT)
                hinted = True
            out.append(KEY_NAME + "=")
            changed = True
        else:
            out.append(line)
    if changed:
        _write_lines(ENV_PATH, out)


def migrate_env_key() -> bool:
    """Переносит ключ из .env в DPAPI. True, если ключ перенесён."""
    if secret.load_key().strip():
        return False
    key = _read_env_key()
    if not key:
        return False
    try:
        secret.store_key(key)
    except OSError:
        return False
    _blank_env_key()
    return True


def _validate_sync(key: str) -> tuple[bool, str]:
    # openai импортируется ЛЕНИВО: пакет тянет сотни модулей и ~0,7 с на старте
    # ядра, а нужен только здесь — при проверке ключа.
    from openai import OpenAI

    try:
        client = OpenAI(api_key=key, base_url=ZVENOAI_BASE_URL)
        client.chat.completions.create(
            model=ZVENOAI_MODEL,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=5,
        )
        return True, ""
    except Exception as e:
        return False, str(e)[:300]


async def validate_key(loop, key: str) -> tuple[bool, str]:
    return await loop.run_in_executor(None, _validate_sync, key)


#: Начало ключа ZvenoAI: по нему вытаскиваем ключ из «грязного» буфера.
KEY_PREFIX = "sk-"

#: Ключ внутри произвольного текста: из буфера приходит и «ZVENOAI_API_KEY=sk-…»,
#: и «ключ: sk-…». Ищем шаблон, а не первое слово: иначе в поле уезжает обёртка.
KEY_IN_TEXT = re.compile(r"sk-[A-Za-z0-9_\-]{8,}", re.IGNORECASE)

#: Подсказка про вставку. Без неё владелец пробует привычное «правая кнопка →
#: Вставить», а у поля ввода tkinter своего меню нет вовсе — выглядит как
#: «ключ не вставляется».
PASTE_HINT = (
    "Вставь ключ: Ctrl+V, правая кнопка мыши → «Вставить» "
    "или кнопка «Вставить из буфера»."
)


def clean_key(text) -> str:
    """Приводит вставленный текст к ключу.

    Из буфера часто приходит лишнее: перевод строки, кавычки, слова вокруг
    («ключ: sk-…», «ZVENOAI_API_KEY="sk-…"»). Поэтому сначала ищем по шаблону сам
    ключ, и только если его нет — берём первое слово как есть.
    """
    if text is None:
        return ""
    cleaned = str(text).replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
    cleaned = cleaned.strip("\"'«» ")
    if not cleaned:
        return ""
    found = KEY_IN_TEXT.search(cleaned)
    if found:
        return found.group(0)
    return cleaned.split()[0].strip("\"'«»,;:")


def insert_from_clipboard(entry, widget=None) -> str:
    """Вставляет ключ из буфера в поле и возвращает подсказку для человека.

    Отдельная функция, потому что к ней привязаны и кнопка, и правая кнопка
    мыши, и Ctrl+V: так вставка работает даже если окно не получило фокус
    (клик мышью доходит всегда), и это можно проверить тестом без живой GUI.
    """
    source = widget if widget is not None else entry
    try:
        raw = source.clipboard_get()
    except Exception:  # noqa: BLE001 — пустой буфер или чужой формат
        return "Буфер обмена пуст или недоступен — скопируй ключ и нажми ещё раз."
    key = clean_key(raw)
    if not key:
        return "В буфере нет текста с ключом."
    try:
        entry.delete(0, "end")
        entry.insert(0, key)
    except Exception:  # noqa: BLE001 — поле может быть уже уничтожено
        return "Не удалось вставить ключ в поле."
    return "Вставила ключ (%d символов)." % len(key)


def _dialog(prompt: str = "") -> str:
    """Ввод ключа. На Windows — только Win32, без Tk.

    Надпись берётся из ``dialog_prompt()``: «ключа нет» и «ключ повреждён» — разные
    поводы, и человек должен видеть, что именно случилось.

    Tcl/Tk не потокобезопасен, а этот диалог зовут из рабочего потока ядра
    (main.py: asyncio.to_thread(prompt_and_apply)). Раньше здесь создавался
    отдельный корень Tk из чужого потока — прямой путь к падению в tcl86t.dll
    (живые аварии 21.11.2026). Win32-диалог живёт в своём потоке и Tcl не трогает.
    """
    text = prompt or dialog_prompt()
    if sys.platform == "win32":
        return _dialog_win32(text)
    return _dialog_tk(text)


def _dialog_tk(prompt: str = "") -> str:
    try:
        import tkinter as tk

        result = {"key": ""}

        def confirm(event=None) -> str:
            result["key"] = clean_key(entry.get())
            root.destroy()
            return "break"

        root = tk.Tk()
        root.title("Кара — API-ключ ZvenoAI")
        root.geometry("620x230")
        root.attributes("-topmost", True)
        tk.Label(root, text=prompt or DIALOG_PROMPT, anchor="w", justify="left",
                 wraplength=580).pack(
            fill="x", padx=14, pady=(14, 6)
        )
        entry = tk.Entry(root)
        entry.pack(fill="x", padx=14)
        status = tk.Label(root, text=PASTE_HINT, anchor="w", justify="left", wraplength=580)
        status.pack(fill="x", padx=14, pady=(6, 0))

        def paste(event=None) -> str:
            status.config(text=insert_from_clipboard(entry, root))
            try:
                entry.focus_set()
            except Exception:  # noqa: BLE001 — фокус не критичен: текст уже вставлен
                pass
            return "break"

        # Правая кнопка мыши: у Entry в tkinter своего меню нет, а на Windows
        # «правая кнопка → Вставить» — привычный способ.
        menu = tk.Menu(root, tearoff=0)
        menu.add_command(label="Вставить", command=paste)
        menu.add_command(label="Выделить всё", command=lambda: entry.select_range(0, "end"))
        menu.add_command(label="Очистить", command=lambda: entry.delete(0, "end"))

        def popup(event) -> None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        entry.bind("<Button-3>", popup)
        entry.bind("<Control-v>", paste)
        entry.bind("<Control-V>", paste)
        entry.bind("<Shift-Insert>", paste)
        entry.bind("<Return>", confirm)
        entry.bind("<Control-a>", lambda event: (entry.select_range(0, "end"), "break")[1])

        row = tk.Frame(root)
        row.pack(fill="x", padx=14, pady=12)
        tk.Button(row, text="Вставить из буфера", command=paste).pack(side="left")
        tk.Button(row, text="Сохранить и проверить", command=confirm).pack(side="left", padx=(8, 0))
        tk.Button(row, text="Отмена", command=root.destroy).pack(side="left", padx=(8, 0))
        root.protocol("WM_DELETE_WINDOW", root.destroy)

        # Фоновая программа в Windows не всегда получает фокус: система отдаёт
        # его только активному приложению, и тогда Ctrl+V уходит «в пустоту».
        # Просим фокус явно, повторяем чуть позже — а вставка мышью работает
        # в любом случае.
        def grab_focus() -> None:
            for action in (root.lift, root.focus_force, entry.focus_force):
                try:
                    action()
                except Exception:  # noqa: BLE001 — фокус не важнее диалога
                    pass

        grab_focus()
        root.after(150, grab_focus)
        root.mainloop()
        return result["key"]
    except Exception:
        return _dialog_win32()


_DIALOG_WNDPROC = None
_DIALOG_STATE = {}


def _dialog_win32(prompt: str = "") -> str:
    global _DIALOG_WNDPROC
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    state = _DIALOG_STATE
    state["key"] = ""
    state["edit"] = None

    WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", ctypes.c_void_p),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    if _DIALOG_WNDPROC is None:
        def _wndproc(hwnd, msg, wparam, lparam):
            if msg == 0x0002:
                user32.PostQuitMessage(0)
                return 0
            if msg == 0x0111:
                cid = wparam & 0xFFFF
                if cid == 1 and state["edit"]:
                    n = user32.GetWindowTextLengthW(state["edit"])
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(state["edit"], buf, n + 1)
                    state["key"] = clean_key(buf.value)
                    user32.DestroyWindow(hwnd)
                elif cid == 2:
                    user32.DestroyWindow(hwnd)
                elif cid == 3 and state["edit"]:
                    # Кнопка «Вставить»: WM_PASTE прямо в поле. Нужна потому, что
                    # окно могло не получить фокус — тогда Ctrl+V не доходит.
                    user32.SendMessageW(state["edit"], 0x0302, 0, 0)
                return 0
            if msg == 0x007B and state["edit"]:
                # Правая кнопка мыши по полю: у EDIT в Win32 своего меню нет,
                # поэтому привычное «правая кнопка → Вставить» просто вставляет.
                user32.SendMessageW(state["edit"], 0x0302, 0, 0)
                return 0
            if msg == 0x0010:
                user32.DestroyWindow(hwnd)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        _DIALOG_WNDPROC = WNDPROC(_wndproc)

    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        ctypes.c_void_p,
        wintypes.HINSTANCE,
        ctypes.c_void_p,
    ]
    user32.GetDlgItem.restype = wintypes.HWND
    user32.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.MSG)]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.LoadCursorW.restype = ctypes.c_void_p

    hinstance = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.style = 0x0003
    wc.lpfnWndProc = _DIALOG_WNDPROC
    wc.hInstance = hinstance
    wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
    wc.hbrBackground = user32.GetSysColorBrush(15)
    wc.lpszClassName = "KaraKeyDlg"
    atom = user32.RegisterClassW(ctypes.byref(wc))
    if not atom and ctypes.get_last_error() != 1410:
        raise RuntimeError("RegisterClassW failed: " + str(ctypes.get_last_error()))

    title = "Кара — API-ключ ZvenoAI"
    client_w, client_h = 460, 150
    rect = wintypes.RECT(0, 0, client_w, client_h)
    style = 0x00C00000 | 0x00080000 | 0x00020000
    user32.AdjustWindowRect(ctypes.byref(rect), style, 0)
    w, h = rect.right - rect.left, rect.bottom - rect.top
    hwnd = user32.CreateWindowExW(
        0,
        "KaraKeyDlg",
        title,
        style,
        (user32.GetSystemMetrics(0) - w) // 2,
        (user32.GetSystemMetrics(1) - h) // 3,
        w,
        h,
        None,
        None,
        hinstance,
        None,
    )
    if not hwnd:
        raise RuntimeError("CreateWindowExW failed: " + str(ctypes.get_last_error()))

    hfont = gdi32.CreateFontW(-12, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI")

    def make_ctrl(cls, text, st, ex, x, y, cw, ch, cid):
        hc = user32.CreateWindowExW(
            ex, cls, text, 0x40000000 | 0x10000000 | st, x, y, cw, ch, hwnd,
            ctypes.c_void_p(cid), hinstance, None,
        )
        user32.SendMessageW(hc, 0x0030, hfont, 1)
        return hc

    make_ctrl(
        "STATIC",
        prompt or DIALOG_PROMPT,
        0, 0, 16, 18, client_w - 32, 20, 0,
    )
    edit_h = make_ctrl("EDIT", "", 0x00800000 | 0x00010000 | 0x0080, 0x200, 16, 46, client_w - 32, 24, 200)
    make_ctrl("BUTTON", "Вставить", 0x00010000, 0, 16, 104, 128, 30, 3)
    make_ctrl("BUTTON", "Сохранить", 0x00000001 | 0x00010000 | 0x00020000, 0, client_w - 144, 104, 128, 30, 1)
    make_ctrl("BUTTON", "Отмена", 0x00010000, 0, client_w - 280, 104, 128, 30, 2)
    state["edit"] = edit_h

    user32.ShowWindow(hwnd, 5)
    # ASFW_ANY: без этого Windows не отдаёт фокус фоновой программе и Ctrl+V не
    # доходит до поля — тогда спасает кнопка «Вставить».
    try:
        user32.AllowSetForegroundWindow(-1)
    except Exception:  # noqa: BLE001 — на старых системах функции может не быть
        pass
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0043)
    user32.SetFocus(edit_h)

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if not user32.IsDialogMessageW(hwnd, ctypes.byref(msg)):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    return state["key"]


def _alert(text: str) -> None:
    """Сообщение о ключе — Win32: Tk здесь не нужен и опасен (см. _dialog)."""
    from . import settings_ui

    settings_ui.message_box("Кара — API-ключ", text)


def prompt_and_apply(kara, loop) -> None:
    hint = key_hint()
    key = _dialog()
    if not key:
        # Ключа нет или файл повреждён — окно уже сказало об этом надписью; про
        # повреждённый файл скажем ещё и явно: он был, и тишина тут пугает.
        if hint == BROKEN_KEY_HINT:
            _alert(hint)
        return
    ok, msg = asyncio.run_coroutine_threadsafe(validate_key(loop, key), loop).result(60)
    if not ok:
        _alert("Ключ не принят сервером:\n" + msg)
        return
    save_key(key)
    kara.llm.set_key(key)
    _alert("Ключ сохранён и проверен — можно говорить с Карой.")
    _log.info("Ключ сохранён в DPAPI (значение не пишем)")
