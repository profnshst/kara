import base64
import ctypes
import ctypes.wintypes
import io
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


def _foreground_box():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None, ""
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value.strip()
    if title.lower() == "kara":
        return None, title
    rect = ctypes.wintypes.RECT()
    res = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
    )
    if res != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None, title
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width < 80 or height < 80:
        return None, title
    return (rect.left, rect.top, rect.right, rect.bottom), title


def image_to_b64(img: Image.Image, max_width: int, quality: int) -> str:
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, round(img.height * ratio)), Image.Resampling.LANCZOS)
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
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, round(img.height * ratio)), Image.Resampling.LANCZOS)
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


def _encode_snapshot(img: Image.Image, max_width: int, quality: int, title: str) -> Snapshot:
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, round(img.height * ratio)), Image.Resampling.LANCZOS)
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


def clipboard_text() -> str:
    if not user32.OpenClipboard(0):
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
                return _encode_snapshot(img, max_width, quality, "картинка из буфера")
            except Exception:
                continue
    return None
