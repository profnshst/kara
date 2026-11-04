import base64
import ctypes
import ctypes.wintypes
import io
import os
import subprocess
import sys
import time

from PIL import Image, ImageGrab

from . import log

_log = log.get("kara.vision")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
dwmapi = ctypes.windll.dwmapi
DWMWA_EXTENDED_FRAME_BOUNDS = 9
CF_UNICODETEXT = 13
user32.GetClipboardData.restype = ctypes.c_void_p
user32.GetClipboardData.argtypes = [ctypes.c_uint]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]


def _dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


_dpi_aware()


class Snapshot:
    def __init__(self, b64: str, title: str, width: int, height: int, size: int):
        self.b64 = b64
        self.title = title
        self.width = width
        self.height = height
        self.size = size
        self.created = time.monotonic()


SCREEN_TITLE = "экран"


def _foreground_box():
    """Область активного окна или None, если снимать надо весь экран.

    None означает «весь экран», поэтому и заголовок тогда — SCREEN_TITLE:
    окно Kara (её собственный фейс), слишком маленькое окно и отсутствие
    активного окна дают именно этот случай. Иначе title — имя окна, которое
    реально попало в снимок.
    """
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None, SCREEN_TITLE
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value.strip()
    if title.lower() == "kara":
        # Активно окно самой Kara — снимаем весь экран, чтобы не снять себя.
        return None, SCREEN_TITLE
    rect = ctypes.wintypes.RECT()
    res = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
    )
    if res != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None, SCREEN_TITLE
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width < 80 or height < 80:
        # Служебные/всплывающие окна: их область бессмысленна, берём экран.
        return None, SCREEN_TITLE
    return (rect.left, rect.top, rect.right, rect.bottom), title


def _shrink(img: Image.Image, max_width: int) -> Image.Image:
    """Уменьшает снимок до max_width. max_width <= 0 — «без ограничения»."""
    if max_width > 0 and img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, round(img.height * ratio)), Image.Resampling.LANCZOS)
    return img


def image_to_b64(img: Image.Image, max_width: int, quality: int) -> str:
    img = _shrink(img, max_width)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    data = buf.getvalue()
    return base64.b64encode(data).decode("ascii")


def capture(max_width: int, quality: int) -> Snapshot:
    box, title = _foreground_box()
    if box:
        img = ImageGrab.grab(bbox=box, all_screens=True)
    else:
        img = ImageGrab.grab()
    return _encode_snapshot(img, max_width, quality, title)


def _encode_snapshot(img: Image.Image, max_width: int, quality: int, title: str) -> Snapshot:
    img = _shrink(img, max_width)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    data = buf.getvalue()
    return Snapshot(
        base64.b64encode(data).decode("ascii"),
        title,
        img.width,
        img.height,
        len(data),
    )


def _open_clipboard(attempts: int = 3, delay: float = 0.03) -> bool:
    """Захват буфера с повторами: его часто держит другой процесс."""
    for attempt in range(attempts):
        if user32.OpenClipboard(0):
            return True
        if attempt < attempts - 1:
            time.sleep(delay)
    return False



def clipboard_files() -> list:
    """Пути файлов из буфера обмена (скопированы в Проводнике).

    Windows держит их в формате CF_HDROP; проще всего спросить PowerShell
    (Get-Clipboard -Format FileDropList). Нужно для F8: если скопирован файл,
    текста в буфере нет, и раньше Кара не получала ничего.
    """
    if sys.platform != "win32":
        return []
    try:
        done = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Get-Clipboard -Format FileDropList | ForEach-Object { $_.FullName }",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as e:
        _log.warning("Список файлов из буфера не прочитан: %s", e.__class__.__name__)
        return []
    if done.returncode != 0:
        return []
    paths = []
    for line in (done.stdout or "").splitlines():
        item = line.strip().strip('"')
        if item and os.path.isfile(item):
            paths.append(item)
    return paths[:8]

def clipboard_text() -> str:
    if not _open_clipboard():
        return ""
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def grab_clipboard(max_width: int, quality: int) -> Snapshot:
    try:
        obj = ImageGrab.grabclipboard()
    except Exception as e:
        _log.warning("Буфер недоступен: %s", e)
        return None
    if isinstance(obj, Image.Image):
        return _encode_snapshot(obj, max_width, quality, "буфер обмена")
    if isinstance(obj, list) and obj:
        for path in obj:
            p = str(path)
            try:
                with Image.open(p) as img:
                    img.load()
                    # Кодируем, пока файл ещё открыт: закрытый Image корректно
                    # работает не во всех версиях Pillow.
                    return _encode_snapshot(img, max_width, quality, "картинка из буфера")
            except Exception:
                continue
    return None
