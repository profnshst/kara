"""Размер экрана для пересчёта координат: спрашиваем один раз и помним.

Зачем: модель читает координаты с КАРТИНКИ, а картинка меньше экрана (снимок
уменьшается до VISION_MAX_WIDTH) и может быть смещена на левый/верхний край
окна. Чтобы клик не «мазал», нужны фактические числа: размер области снимка,
размер пришедшей картинки и её origin. Здесь живёт только размер экрана.

Правило расхода: GetSystemMetrics спрашивается ОДИН раз за процесс, дальше
берётся из кеша. `refresh()` вызывается, только когда мы ЗАМЕТИЛИ изменение
(например, полный кадр пришёл другого размера) — на каждое действие систему не
дёргаем, иначе клик по кнопке стоил бы лишнего системного вызова.

DPI: размеры должны быть в физических пикселях, а не в «логических», поэтому
перед опросом включаем DPI-осознанность процесса (та же функция, что в vision).
"""

import ctypes
import sys

from . import log

_log = log.get("kara.screen")

SM_CXSCREEN = 0
SM_CYSCREEN = 1
#: Границы «виртуального экрана» — объединения всех мониторов. Нужны, чтобы
#: фрагмент на втором мониторе (координаты могут быть отрицательными) не
#: «съезжал» в левый верхний угол первого.
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

#: Кеш размера экрана: (ширина, высота) или None, если ещё не спрашивали.
_cached = None
#: Кеш границ виртуального экрана: (x, y, ширина, высота) или None.
_cached_virtual = None


def _dpi_aware() -> None:
    """Процесс должен быть DPI-осознанным, иначе GetSystemMetrics врёт."""
    try:
        from . import vision

        vision._dpi_aware()
    except Exception:  # noqa: BLE001 — без этого размер просто может быть меньше
        pass


def _query() -> tuple:
    """Спросить у Windows размер экрана. В тестах подменяется."""
    if sys.platform != "win32":
        return (0, 0)
    _dpi_aware()
    try:
        user32 = ctypes.windll.user32
        width = int(user32.GetSystemMetrics(SM_CXSCREEN))
        height = int(user32.GetSystemMetrics(SM_CYSCREEN))
        return (width, height)
    except Exception as e:  # noqa: BLE001 — размер экрана не повод падать
        _log.warning("Не смогла узнать размер экрана: %s", e.__class__.__name__)
        return (0, 0)


def refresh() -> tuple:
    """Переспрашивает размер экрана и обновляет кэш.

    Вызывать только когда есть повод: увидели другой размер кадра, сменилось
    разрешение. Возвращает актуальный размер (или прежний, если спросить не
    удалось — например, не Windows).
    """
    global _cached
    try:
        size = _query()
    except Exception as e:  # noqa: BLE001 — размер экрана не повод падать
        _log.warning("Опрос размера экрана не удался: %s", e.__class__.__name__)
        return _cached if _cached is not None else (0, 0)
    if size[0] <= 0 or size[1] <= 0:
        return _cached if _cached is not None else size
    if _cached != size:
        if _cached is not None:
            _log.info("Размер экрана изменился: %dx%d → %dx%d", _cached[0], _cached[1], size[0], size[1])
        _cached = size
    return _cached


def screen_size() -> tuple:
    """Размер экрана в пикселях. Первый вызов спрашивает, дальше — из кеша."""
    if _cached is None:
        return refresh()
    return _cached


def note_observed(width: int, height: int) -> tuple:
    """Сверяет наблюдаемый размер полного кадра с кэшем.

    Полный кадр экрана пришёл другого размера, чем мы помним, — значит,
    разрешение или масштаб Windows сменились: переспрашиваем один раз.
    """
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError):
        return screen_size()
    size = screen_size()
    if width > 0 and height > 0 and (width, height) != size:
        return refresh()
    return size


def _query_virtual() -> tuple:
    """Границы всех мониторов: (x, y, ширина, высота). В тестах подменяется."""
    if sys.platform != "win32":
        return (0, 0, 0, 0)
    _dpi_aware()
    try:
        user32 = ctypes.windll.user32
        return (
            int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)),
        )
    except Exception as e:  # noqa: BLE001 — обойдёмся основным экраном
        _log.warning("Не смогла узнать границы мониторов: %s", e.__class__.__name__)
        return (0, 0, 0, 0)


def virtual_screen() -> tuple:
    """Границы всех мониторов (x, y, w, h); при неудаче — основной экран.

    Левое поле может быть отрицательным: монитор слева от главного начинается
    с отрицательного x. Фрагмент с такого монитора нельзя «прижимать» к нулю —
    иначе снимется совсем другой участок.
    """
    global _cached_virtual
    if _cached_virtual is None:
        left, top, width, height = _query_virtual()
        if width > 0 and height > 0:
            _cached_virtual = (left, top, width, height)
        else:
            width, height = screen_size()
            _cached_virtual = (0, 0, width, height)
    return _cached_virtual


def forget() -> None:
    """Сбрасывает кэш (тесты, смена разрешения по требованию)."""
    global _cached, _cached_virtual
    _cached = None
    _cached_virtual = None
