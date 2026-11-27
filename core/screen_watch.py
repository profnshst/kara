"""Локальный наблюдатель кадров экрана: дифф малых снимков.

Поручение владельца (15.11.2026): экран курсорных действий анализируется
ЛОКАЛЬНО и в модель не отправляется — туда идут только числа и слова («экран
изменился / не изменился»). Снимок целиком уходит модели лишь когда она сама
просит look_screen. Кадр — уменьшенный grayscale-снимок экрана, сравнение по
средней яркости сетки ячеек: дешёво и достаточно, чтобы отличить «клик мимо»
от «страница отреагировала».
"""

from . import log

_log = log.get("kara.screen_watch")

#: Размер рабочего кадра в пикселях: мелко ради скорости, крупно ради деталей.
FRAME_SIZE = (160, 90)
#: Сетка ячеек, по которой считается доля изменений.
GRID = (16, 9)
#: Доля изменившихся ячеек, начиная с которой экран считаем отреагировавшим.
CHANGED_SHARE_MIN = 0.03


def _box_resample():
    """Фильтр BOX (среднее по ячейке) из PIL; None, если PIL это не умеет."""
    try:
        from PIL import Image

        return getattr(getattr(Image, "Resampling", Image), "BOX", None)
    except Exception:  # noqa: BLE001 — без PIL останется медленный путь
        return None


def _cells_by_loop(img) -> list:
    """Запасной путь: средние по ячейкам считаем сами (медленно, но без PIL)."""
    fw, fh = FRAME_SIZE
    gw, gh = GRID
    cw, ch = fw // gw, fh // gh
    pixels = list(img.getdata())
    cells = []
    for gy in range(gh):
        for gx in range(gw):
            acc = 0
            count = 0
            for y in range(gy * ch, (gy + 1) * ch):
                row = y * fw
                for x in range(gx * cw, (gx + 1) * cw):
                    acc += pixels[row + x]
                    count += 1
            cells.append(acc / max(count, 1))
    return cells


def grab_frame(grabber=None) -> list:
    """Снимает экран и возвращает сетку средних яркостей ячеек (float 0..255).

    grabber подменяется в тестах: настоящий путь — PIL.ImageGrab.grab().
    Средние по ячейкам считает PIL (resize с фильтром BOX) — это тот же
    результат, что и прежний цикл по 14 400 пикселям, но в C и в разы быстрее.
    """
    if grabber is None:
        from PIL import ImageGrab

        grabber = ImageGrab.grab
    img = grabber().convert("L")
    resample = _box_resample()
    if resample is not None:
        try:
            small = img.resize(GRID, resample)
            return [float(value) for value in small.getdata()]
        except Exception as e:  # noqa: BLE001 — вернёмся к медленному пути
            _log.debug("Быстрый кадр не вышел (%s), считаю ячейки циклом", e.__class__.__name__)
    return _cells_by_loop(img.resize(FRAME_SIZE))


def changed_share(before: list, after: list, threshold: float = 6.0) -> float:
    """Доля ячеек (0..1), чья яркость изменилась сильнее порога.

    Порог гасит шум кодека и антиалиасинг: лёгкое «дыхание» экрана не считается
    изменением, а появившаяся кнопка/меню — считается.
    """
    if not before or not after or len(before) != len(after):
        return 0.0
    changed = 0
    for a, b in zip(before, after):
        if abs(a - b) > threshold:
            changed += 1
    return changed / len(before)
