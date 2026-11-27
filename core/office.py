"""Локальный офисный движок: формулы, PDF, картинки страниц.

Что это даёт Каре (19.11.2026). Раньше она умела считать формулы только через
установленный Microsoft Excel (COM), а COM у владельца виснет; перевод документа
в PDF делала сама и теряла картинки, сноски и колонтитулы. Офисный движок DSH
(`dsoffice`) делает это локально: без Excel, без модели, без ключа и без
интернета — и кладёт результат в НОВЫЙ файл, не трогая исходник.

Как устроено. Python-часть приходит пакетом `deepseek-harness-sdk`; сам движок
(295 МБ: LibreOffice-набор и свой node) скачивается один раз и кэшируется в
`~/.cache/deepseek-harness/resources`, то есть общий с установленным DSH. Пакета
может не быть (старая установка) — тогда функции честно говорят «недоступно», и
Кара работает как раньше: ничего не падает и не молчит.

Чего движок НЕ делает: не проверяет бизнес-логику формул и верность Excel.
Считает то, что написано в формулах, — и об этом честно сказано владельцу.
"""

import asyncio
import time
from pathlib import Path

from . import log

_log = log.get("kara.office")

#: Сколько ждём одну операцию: большая книга с формулами считается небыстро.
OFFICE_TIMEOUT = 180.0
#: Скачивание движка (295 МБ) — разово, но по медленной сети долго.
DOWNLOAD_TIMEOUT = 1800.0
#: Сколько страниц документа рисуем по умолчанию.
RENDER_DPI = 150


class OfficeError(RuntimeError):
    """Офисная операция не удалась — с человеческим объяснением."""


def _modules():
    """(office, runtime) или понятная ошибка: пакета может не быть вовсе."""
    try:
        from deepseek_harness import office
    except Exception as e:  # noqa: BLE001 — старая установка без пакета
        raise OfficeError(
            "Офисный движок не установлен (нет пакета deepseek-harness-sdk): %s"
            % e.__class__.__name__
        ) from e
    try:
        from deepseek_harness_runtime import download_office
    except Exception as e:  # noqa: BLE001
        raise OfficeError(
            "Офисный движок установлен не полностью (нет deepseek-harness-runtime-bin): %s"
            % e.__class__.__name__
        ) from e
    return office, download_office


def available() -> tuple:
    """(доступен ли движок, объяснение). Недоступен — Кара работает как раньше."""
    try:
        office, _ = _modules()
    except OfficeError as e:
        return False, str(e)
    return True, "офисный движок доступен: %s" % getattr(office, "__name__", "office")


def runtime_ready() -> bool:
    """Скачан ли сам движок (пакет может быть, а ресурсов ещё нет)."""
    try:
        _launch_args()
    except Exception:  # noqa: BLE001 — ресурсов нет: это и проверяем
        return False
    return True


def _launch_args() -> tuple:
    """Пути запуска движка (node + CLI). Знает только рантайм DSH.

    Берём ЕГО функцию, а не повторяем её логику: платформа, тег и путь к
    манифесту загрузок — внутреннее дело пакета и может меняться между версиями.
    """
    from deepseek_harness_runtime import resolve_office_launch_args

    return resolve_office_launch_args()


def download_runtime(timeout: float = DOWNLOAD_TIMEOUT) -> str:
    """Скачивает движок (295 МБ, разово). Возвращает человеческий результат."""
    _office, download_office = _modules()
    started = time.monotonic()
    try:
        path = download_office()
    except Exception as e:  # noqa: BLE001 — сеть и диск бывают всякими
        _log.warning("Скачивание офисного движка не удалось: %s", e.__class__.__name__)
        raise OfficeError(
            "Не смогла скачать офисный движок: %s" % (str(e).strip()[:200] or e.__class__.__name__)
        ) from e
    seconds = time.monotonic() - started
    _log.info("Офисный движок готов за %.1f с", seconds)
    return "Офисный движок скачан за %.0f с: %s" % (seconds, path)


def _run(operation: str, function, *args, timeout: float = OFFICE_TIMEOUT, output_dir=None, **kwargs) -> str:
    """Общий путь: понятные ошибки, таймаут и запись в журнал."""
    office, _ = _modules()
    if not runtime_ready():
        raise OfficeError(
            "Офисный движок ещё не скачан (295 МБ, разово). Скажи об этом человеку и "
            "вызови office с action=download — потом повтори."
        )
    options = office.OfficeOptions(timeout_ms=int(timeout * 1000))
    started = time.monotonic()
    try:
        result = function(*args, options=options, **kwargs)
    except Exception as e:  # noqa: BLE001 — движок отвечает своими ошибками
        _log.warning("Офисная операция %s не удалась: %s", operation, e.__class__.__name__)
        raise OfficeError(_human_error(e)) from e
    seconds = time.monotonic() - started
    _log.info("Офисная операция %s заняла %.1f с", operation, seconds)
    return _describe(operation, result, seconds, output_dir)


def _human_error(error) -> str:
    """Ошибку движка — словами, без трассировок и кодов наружу."""
    code = str(getattr(error, "code", "") or "").strip()
    message = str(getattr(error, "message", "") or str(error)).strip()
    if not message:
        message = "движок не объяснил причину"
    if "ENOENT" in message or "no such file" in message.lower():
        return "Файл не найден — проверь имя и путь."
    if code:
        return "Офисный движок отказал (%s): %s" % (code, message[:300])
    return "Офисный движок отказал: %s" % message[:300]


def _describe(operation: str, result, seconds: float, output_dir=None) -> str:
    """Результат операции — коротко и по-русски, с честной оговоркой про шрифты."""
    path = getattr(result, "output_path", None)
    missing = list(getattr(result, "missing_fonts", []) or [])
    note = ""
    if missing:
        note = " Часть шрифтов не найдена (%s) — вёрстка может отличаться." % ", ".join(
            missing[:3]
        )
    if operation == "recalculate":
        return (
            "Формулы пересчитаны за %.1f с: %s. Исходный файл не тронут — результат в новом "
            "файле. Движок считает то, что написано в формулах, но не проверяет бизнес-логику.%s"
            % (seconds, path, note)
        )
    if operation == "convert":
        return "Готово за %.1f с: %s.%s" % (seconds, path, note)
    if operation == "render":
        images = list(getattr(result, "images", []) or [])
        pages = int(getattr(result, "page_count", 0) or 0)
        # У картинок в результате нет общего каталога — берём его у первой.
        where = output_dir or (images[0].path.parent if images else None)
        return "Нарисовала картинки страниц: %d из %d за %.1f с — в %s.%s" % (
            len(images), pages, seconds, where, note,
        )
    return "Готово за %.1f с: %s.%s" % (seconds, path, note)


# --- операции, которые видит модель ---------------------------------------


def _require_free_target(target, *, what: str = "файл") -> Path:
    """Проверяет, что результат пишется в НОВЫЙ путь.

    Контракт модуля — «результат в новом файле, исходник не тронут», но раньше
    путь уходил движку как есть: при существующем пути поведение зависело от
    версии движка, и файл владельца мог быть перезаписан (находка 27.11.2026).
    Своя проверка делает отказ одинаковым и до запуска движка.
    """
    path = Path(str(target)).expanduser()
    if path.exists():
        raise OfficeError(
            "Путь «%s» уже занят. Офисные операции пишут в НОВЫЙ %s — назови другое "
            "имя (или убери старый)." % (path.name, what)
        )
    return path


def recalculate(source: str, target: str, timeout: float = OFFICE_TIMEOUT) -> str:
    """Пересчитывает формулы в таблице. Пишет НОВЫЙ файл, исходник не трогает."""
    office, _ = _modules()
    _require_free_target(target)
    return _run(
        "recalculate", office.recalculate, str(source), str(target), timeout=timeout
    )


def convert(
    source: str, target: str, sheet: str = None, timeout: float = OFFICE_TIMEOUT
) -> str:
    """Переводит документ в формат по расширению нового файла (docx/xlsx → pdf)."""
    office, _ = _modules()
    _require_free_target(target)
    kwargs = {"sheet": sheet} if sheet else {}
    return _run("convert", office.convert, str(source), str(target), timeout=timeout, **kwargs)


def render_images(
    source: str, output_dir: str, dpi: int = RENDER_DPI, timeout: float = OFFICE_TIMEOUT
) -> str:
    """Рисует страницы документа картинками (PNG) — чтобы показать, как он выглядит."""
    office, _ = _modules()
    _require_free_target(output_dir, what="каталог")
    return _run(
        "render", office.render_images, str(source), str(output_dir),
        dpi=dpi, timeout=timeout, output_dir=str(output_dir),
    )


async def download_in_background(notify=None) -> str:
    """Скачивает движок, не блокируя ход: для первого раза, когда его ещё нет."""
    loop = asyncio.get_running_loop()
    if notify is not None:
        await notify("Скачиваю офисный движок для документов: 295 МБ, это разово.")
    try:
        text = await loop.run_in_executor(None, download_runtime)
    except OfficeError as e:
        if notify is not None:
            await notify("Офисный движок скачать не удалось: %s" % str(e)[:200])
        return str(e)
    if notify is not None:
        await notify("Офисный движок готов — формулы и PDF теперь работают.")
    return text
