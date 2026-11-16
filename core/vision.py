import base64
import ctypes
import ctypes.wintypes
import io
import os
import subprocess
import sys
import time

from PIL import Image, ImageGrab

from . import log, screen_scale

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


class RegionError(ValueError):
    """Область снимка задана непонятно (не числа, слишком мелкая и т.п.)."""


class Snapshot:
    """Снимок и его геометрия.

    * ``width``/``height`` — размер ПРИШЕДШЕЙ картинки (после уменьшения);
    * ``origin`` — левый верхний угол области снимка в пикселях экрана;
    * ``screen_width``/``screen_height`` — размер области снимка на экране
      (до уменьшения/увеличения). Отсюда считается коэффициент: модель читает
      координаты с картинки, а клик должен попасть в экран.
    """

    def __init__(self, b64: str, title: str, width: int, height: int, size: int,
                 origin=(0, 0), screen_width: int = 0, screen_height: int = 0):
        self.b64 = b64
        self.title = title
        self.width = width
        self.height = height
        self.size = size
        self.created = time.monotonic()
        self.origin = (int(origin[0]), int(origin[1]))
        # Если геометрия не задана (картинка из буфера и старые вызовы), считаем,
        # что картинка и экран — одно и то же: коэффициент 1.0, origin (0,0).
        self.screen_width = int(screen_width or width)
        self.screen_height = int(screen_height or height)

    @property
    def scale_x(self) -> float:
        """Сколько пикселей экрана в одном пикселе картинки по ширине."""
        return (self.screen_width / self.width) if self.width else 1.0

    @property
    def scale_y(self) -> float:
        return (self.screen_height / self.height) if self.height else 1.0

    @property
    def zoom(self) -> float:
        """>1 — фрагмент увеличен (картинка больше области экрана)."""
        return (self.width / self.screen_width) if self.screen_width else 1.0

    def to_screen(self, x, y) -> tuple:
        """Координата на картинке → координата экрана."""
        return image_to_screen(self, x, y)


SCREEN_TITLE = "экран"

#: Заголовок снимка увеличенного фрагмента.
FRAGMENT_TITLE = "фрагмент экрана"
#: Границы области фрагмента (пиксели экрана) и кратности увеличения.
MIN_REGION_SIDE = 8
MAX_REGION_SIDE = 20_000
#: Мелкий фрагмент (уже этой ширины) увеличивается автоматически: иначе мелкий
#: шрифт на снимке не читается. Явный zoom в region отменяет автоматику.
AUTO_ZOOM_BELOW_WIDTH = 400
AUTO_ZOOM = 2


def image_to_screen(shot: Snapshot, x, y) -> tuple:
    """Координата на картинке → координата экрана (origin + фактический коэффициент).

    Коэффициент берётся из ФАКТИЧЕСКИХ чисел снимка (размер области на экране
    делится на размер пришедшей картинки), а не из константы: если картинка
    пришла другого размера — коэффициент пересчитается сам. Формула одна и для
    уменьшённого снимка экрана, и для увеличенного фрагмента.
    """
    return (
        int(shot.origin[0]) + round(float(x) * shot.scale_x),
        int(shot.origin[1]) + round(float(y) * shot.scale_y),
    )


def _normalize_region(region, screen=None, max_zoom: int = 3) -> tuple:
    """region ({x,y,w,h[,zoom]} или [x,y,w,h]) → (x, y, w, h, zoom).

    zoom возвращается таким, каким его задали; None означает «реши сам» — за это
    отвечает capture_region: мелкий участок увеличивается автоматически, иначе
    модель просто не прочитает мелкий шрифт.
    """
    if isinstance(region, dict):
        raw = [region.get("x"), region.get("y"), region.get("w"), region.get("h")]
        zoom = region.get("zoom")
    elif isinstance(region, (list, tuple)) and len(region) == 4:
        raw = list(region)
        zoom = None
    else:
        raise RegionError(
            "Область фрагмента задаётся как {x, y, w, h} в пикселях экрана (и необязательный zoom)."
        )
    try:
        x, y, w, h = (int(value) for value in raw)
    except (TypeError, ValueError):
        raise RegionError("В области фрагмента нужны целые числа x, y, w, h.") from None
    if w < MIN_REGION_SIDE or h < MIN_REGION_SIDE:
        raise RegionError("Слишком маленькая область: нужно хотя бы %d×%d пикселей." % (MIN_REGION_SIDE, MIN_REGION_SIDE))
    if w > MAX_REGION_SIDE or h > MAX_REGION_SIDE:
        raise RegionError("Слишком большая область: до %d пикселей по стороне." % MAX_REGION_SIDE)
    if zoom is not None:
        try:
            zoom = int(zoom)
        except (TypeError, ValueError):
            raise RegionError("zoom должен быть целым числом 1..%d." % max_zoom) from None
        if zoom < 1 or zoom > max(1, int(max_zoom)):
            raise RegionError("zoom бывает от 1 до %d." % max(1, int(max_zoom)))
    if screen:
        # Границы области — по всем мониторам, а не только по главному: слева
        # от него координаты отрицательные, и «прижать» их к нулю значило бы
        # снять совсем другой участок.
        vs_x, vs_y, vs_w, vs_h = screen
        if vs_w > 0 and vs_h > 0:
            left = max(x, vs_x)
            top = max(y, vs_y)
            right = min(x + w, vs_x + vs_w)
            bottom = min(y + h, vs_y + vs_h)
            if right - left < MIN_REGION_SIDE or bottom - top < MIN_REGION_SIDE:
                raise RegionError(
                    "Область %d×%d от (%d, %d) вне экрана (мониторы: %d, %d — %d×%d)."
                    % (w, h, x, y, vs_x, vs_y, vs_w, vs_h)
                )
            x, y, w, h = left, top, right - left, bottom - top
    return x, y, w, h, zoom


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
    """Снимок активного окна (или экрана) с запоминанием геометрии.

    origin и размер области нужны, чтобы модель, читающая координаты с картинки,
    могла попасть в нужную точку экрана: снимок уменьшается, а окно ещё и
    смещено относительно левого верхнего угла экрана.
    """
    box, title = _foreground_box()
    if box:
        img = ImageGrab.grab(bbox=box, all_screens=True)
        origin = (box[0], box[1])
    else:
        img = ImageGrab.grab()
        origin = (0, 0)
        # Полный кадр: если он другого размера, чем мы помним, — разрешение
        # сменилось, переспрашиваем размер экрана (и только здесь).
        screen_scale.note_observed(img.width, img.height)
    return _encode_snapshot(
        img, max_width, quality, title, origin=origin,
        screen_width=img.width, screen_height=img.height,
    )


def capture_region(region, quality: int, max_width: int = 0, max_zoom: int = 3,
                   small_width: int = AUTO_ZOOM_BELOW_WIDTH,
                   auto_zoom: int = AUTO_ZOOM) -> Snapshot:
    """Снимок ОБЛАСТИ экрана в натуральном разрешении (для мелкого текста).

    region — {x, y, w, h} в пикселях экрана и необязательный zoom (1..max_zoom).

    Увеличение: мелкий участок (уже small_width по ширине, по умолчанию 400 px)
    увеличивается автоматически в auto_zoom раз — иначе мелкий шрифт на снимке
    просто не читается, а оставлять увеличение на догадку модели нельзя.
    Явный zoom в region — override: zoom=1 значит «не увеличивать», 3 — сильнее.

    Уменьшения нет: фрагмент и снимается ради читаемости. Исключение — очень
    широкая область: она подрезается до max_width, а координаты всё равно
    считаются от фактических размеров картинки.
    """
    screen = screen_scale.virtual_screen()
    x, y, w, h, explicit_zoom = _normalize_region(region, screen=screen, max_zoom=max_zoom)
    if explicit_zoom is None:
        zoom = int(auto_zoom) if (small_width > 0 and w < small_width) else 1
        zoom = max(1, min(zoom, max(1, int(max_zoom))))
    else:
        zoom = explicit_zoom
    img = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
    if zoom > 1:
        img = img.resize((img.width * zoom, img.height * zoom), Image.Resampling.LANCZOS)
    if max_width > 0 and img.width > max_width:
        # Полотно вчетверо дороже по пикселям, поэтому очень широкая область
        # подрезается; коэффициент считается по факту и остаётся верным.
        img = _shrink(img, max_width)
    return _encode_snapshot(
        img, 0, quality, FRAGMENT_TITLE, origin=(x, y),
        screen_width=w, screen_height=h,
    )


def _encode_snapshot(img: Image.Image, max_width: int, quality: int, title: str,
                     origin=(0, 0), screen_width: int = 0,
                     screen_height: int = 0) -> Snapshot:
    natural_width, natural_height = img.width, img.height
    if max_width > 0:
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
        origin=origin,
        screen_width=screen_width or natural_width,
        screen_height=screen_height or natural_height,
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
