"""Документы Kara: чтение, создание и правка docx/pdf/xlsx — без Office.

Почему без COM: Word на машине владельца виснет (WINWORD не отвечает), поэтому
docx→PDF делается через HTML → Edge `Page.printToPDF` (модуль core/browser.py),
а не через Word. Excel COM оставлен единственной опциональной функцией
`xlsx_recalc_via_excel`, и она запускается в отдельном процессе с жёстким
таймаутом, чтобы зависший Excel не повесил Кару.

Правила модуля:
* любая ошибка чтения/записи — DocError с понятным русским текстом;
* исходный файл НИКОГДА не меняется: результат всегда пишется в dst, а
  существующий dst по умолчанию не перезаписывается (overwrite=False);
* всё, что уходит модели, обрезается до MAX_TEXT_CHARS; файлы больше
  MAX_FILE_BYTES не читаются;
* содержимое документов в лог не попадает — только пути, размеры и числа.

Содержимое документов в чат не отправляется автоматически: это задача
вызывающего кода (main/llm), здесь только чтение с диска.
"""

import base64
import html as html_module
import importlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import log, paths

_log = log.get("kara.docs")

# Лимиты (заморожены контрактом task-13).
#: Стиль таблиц по умолчанию: аккуратная сетка Word. Если шаблон его не знает,
#: _add_table откатится на «Table Grid».
DEFAULT_TABLE_STYLE = "Light Grid Accent 1"

MAX_TEXT_CHARS = 60000
#: Сводка по таблице: сколько строк и колонок показываем и сколько знаков всего.
#: Лист целиком не выгружаем: модель тонула в тексте и путалась (жалоба
#: владельца 30.11.2026). Нужен кусок — модель просит диапазон.
XLSX_PREVIEW_ROWS = 20
XLSX_PREVIEW_COLS = 12
XLSX_SUMMARY_CHARS = 4000
#: Порог размера файла, который берёмся разбирать. Владелец попросил поднять до
#: 600 МБ: большие сканы и выгрузки встречаются часто, а отказ «файл слишком
#: большой» раздражает сильнее, чем время на разбор. Помним, что docx/xlsx
#: читаются в память целиком — для них реальным ограничителем становится ОЗУ.
MAX_FILE_BYTES = 600 * 1024 * 1024
# Сколько страниц PDF разбираем при чтении: скан на 3000 страниц не должен
# занимать поток модели на минуты.
MAX_PDF_PAGES = 300

# --- сканы без текстового слоя (просьба владельца 18.11.2026) --------------
# pypdf умеет читать только текст, а у скана его нет вовсе. Поэтому страницу
# ОТРИСОВЫВАЕТ отдельный движок (pypdfium2), а читает её зрение Кары — тот же
# путь, что уже работает для картинок и скриншотов. Настоящий OCR не нужен:
# живая проверка 18.11.2026 — отрисованная выписка прочитана верно.
#: Пометка «текста нет». Её же узнаёт чат, чтобы показать страницы глазами.
NO_TEXT_LAYER = "В PDF нет текстового слоя (возможно, это скан — нужен OCR)."
#: Сколько страниц скана показываем зрению: каждая стоит токенов.
SCAN_MAX_PAGES = 3
#: Ширина и качество отрисованной страницы — как у скриншотов (VISION_*).
SCAN_MAX_WIDTH = 1280
SCAN_JPEG_QUALITY = 80
#: Во сколько раз увеличиваем страницу при отрисовке. Масштаб считается от
#: размера страницы в точках (72 dpi), а не от исходной картинки: при 3.0 лист A4
#: даёт ~1786 точек по ширине и упирается в SCAN_MAX_WIDTH — то есть в модель
#: уходит максимум деталей, который мы готовы оплатить токенами.
SCAN_RENDER_SCALE = 3.0
#: Сколько страниц скана вычитываем ЛОКАЛЬНЫМ OCR. Текст вместо картинок дешевле
#: в разы, поэтому тут можно взять больше страниц, чем для показа зрению.
SCAN_OCR_MAX_PAGES = 20

TEXT_EXTS = frozenset({
    ".txt", ".md", ".markdown", ".csv", ".log", ".json", ".xml", ".html",
    ".htm", ".ini", ".cfg", ".yaml", ".yml",
})
DOCX_EXTS = frozenset({".docx"})
XLSX_EXTS = frozenset({".xlsx", ".xlsm"})
PDF_EXTS = frozenset({".pdf"})

# Свойства документа, которые разрешено менять через edit_docx.
CORE_PROPERTIES = frozenset({
    "title", "author", "subject", "keywords", "comments", "category",
    "last_modified_by", "content_status", "identifier", "language", "version",
})

_HEADING_IN_STYLE_ID = re.compile(r"heading\s*(\d+)", re.I)
_HEADING_IN_STYLE_NAME = re.compile(r"(?:heading|заголовок)\s*(\d+)", re.I)
_CELL_REF = re.compile(r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class DocError(RuntimeError):
    """Ошибка чтения или записи документа (текст пригоден для показа)."""


# --- общие помощники --------------------------------------------------------


def _as_path(path, what: str = "файл") -> Path:
    if isinstance(path, (str, os.PathLike)):
        raw = str(path).strip()
    else:
        raw = ""
    if not raw:
        raise DocError("Не указан путь к %s" % what)
    return Path(raw)


def _short(error) -> str:
    text = " ".join(str(error).split())
    return text[:200] if text else error.__class__.__name__


def _require_module(name: str, what: str):
    try:
        return importlib.import_module(name)
    except Exception as e:  # ImportError и любые поломки самого модуля
        raise DocError(
            "Для работы с %s нужен модуль %s (pip install %s): %s"
            % (what, name, name, _short(e))
        ) from e


def _require_input(path, exts=None, what: str = "файл") -> Path:
    """Существующий файл допустимого размера (и расширения, если задано)."""
    p = _as_path(path, what)
    if not p.exists():
        raise DocError("Файл не найден: %s" % p)
    if p.is_dir():
        raise DocError("Это папка, а не файл: %s" % p)
    if exts is not None and p.suffix.lower() not in exts:
        raise DocError(
            "Ожидаю файл %s, а не %s"
            % ("/".join(sorted(exts)), p.suffix or "без расширения")
        )
    try:
        size = p.stat().st_size
    except OSError as e:
        raise DocError("Не смогла прочитать файл %s: %s" % (p.name, _short(e))) from e
    if size > MAX_FILE_BYTES:
        raise DocError(
            "Файл слишком большой: %.1f МБ (лимит %d МБ)"
            % (size / 1024 / 1024, MAX_FILE_BYTES // 1024 // 1024)
        )
    return p


def _prepare_output(dst, overwrite: bool, suffix: str = "") -> Path:
    """Путь для результата: не перезаписываем молча и создаём папку."""
    p = _as_path(dst, "результат")
    if suffix and p.suffix.lower() != suffix:
        raise DocError(
            "Результат должен быть %s, а не %s" % (suffix, p.suffix or "без расширения")
        )
    if p.exists():
        if p.is_dir():
            raise DocError("Это папка, а не файл: %s" % p)
        if not overwrite:
            raise DocError(
                "Файл уже существует: %s. Перезапись не разрешена (overwrite=True — если нужно)."
                % p.name
            )
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise DocError("Не смогла создать папку для результата: %s" % _short(e)) from e
    return p


#: Word 2013+ — без плашки «Режим совместимости» и с полным оформлением.
DOCX_COMPAT_MODE = "15"
DOCX_APP_VERSION = "16.0000"


def _modernize_docx(target: Path) -> None:
    """Помечает .docx документом Word 2013+.

    Шаблон python-docx объявляет в нём compatibilityMode=14 и AppVersion 14.0000,
    и Word показывает «Режим совместимости», урезая часть оформления. Переписываем
    два XML внутри архива (word/settings.xml и docProps/app.xml), остальное не
    трогаем; при любой неудаче документ остаётся как есть — это не критично.
    """
    if target.suffix.lower() not in (".docx", ".docm"):
        return
    import re
    import zipfile

    try:
        with zipfile.ZipFile(target) as z:
            items = {name: z.read(name) for name in z.namelist()}
        changed = False
        settings = items.get("word/settings.xml")
        if settings:
            text = settings.decode("utf-8")
            new = re.sub(
                r'(w:name="compatibilityMode"[^>]*w:val=")14(")',
                r"\g<1>%s\g<2>" % DOCX_COMPAT_MODE,
                text,
            )
            if new != text:
                items["word/settings.xml"] = new.encode("utf-8")
                changed = True
        app = items.get("docProps/app.xml")
        if app:
            text = app.decode("utf-8")
            new = re.sub(
                r"(<AppVersion>)14\.0000(</AppVersion>)",
                r"\g<1>%s\g<2>" % DOCX_APP_VERSION,
                text,
            )
            if new != text:
                items["docProps/app.xml"] = new.encode("utf-8")
                changed = True
        if not changed:
            return
        temp = target.with_name(target.name + ".kara-zip")
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in items.items():
                z.writestr(name, data)
        os.replace(temp, target)
        _log.debug("Документ помечен как Word 2013+: %s", target.name)
    except Exception as e:
        _log.warning("Не удалось снять режим совместимости у %s: %s", target.name, _short(e))
        try:
            leftover = target.with_name(target.name + ".kara-zip")
            if leftover.exists():
                leftover.unlink()
        except OSError:
            pass


def _save_atomic(target: Path, write) -> None:
    """Пишем через временный файл: неудача не портит уже существующий файл."""
    temp = target.with_name(target.name + ".kara-tmp")
    try:
        write(temp)
        os.replace(temp, target)
    except DocError:
        raise
    except Exception as e:
        raise DocError("Не смогла записать %s: %s" % (target.name, _short(e))) from e
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            _log.debug("Не смогла убрать временный файл %s", temp)


def _clip(text: str, limit: int = 0) -> str:
    """Обрезка до потолка знаков с честной пометкой в конце.

    Потолок читаем В МОМЕНТ ВЫЗОВА (0 — «взять MAX_TEXT_CHARS»): если записать
    его значением по умолчанию, подмена константы в тестах и настройках
    перестанет работать — так и вышло при первой правке.
    """
    limit = int(limit or MAX_TEXT_CHARS)
    if len(text) <= limit:
        return text
    note = "\n\n[показаны первые символы: %d из %d]" % (limit, len(text))
    keep = max(0, limit - len(note))
    return text[:keep] + note


def _clean(text) -> str:
    """Текст без управляющих символов, которые ломают XML/HTML."""
    return _ILLEGAL_XML.sub(" ", str(text))


# --- чтение -----------------------------------------------------------------


def read_document(path: str) -> str:
    """Текст документа для модели: docx, pdf, xlsx и простые текстовые файлы."""
    p = _require_input(path)
    ext = p.suffix.lower()
    if ext in DOCX_EXTS:
        text = _read_docx(p)
    elif ext in XLSX_EXTS:
        text = xlsx_read(p)
    elif ext in PDF_EXTS:
        text = _read_pdf(p)
    elif ext in TEXT_EXTS:
        text = _read_plain_text(p)
    else:
        raise DocError("Такой формат пока не читаю: %s" % (ext or "без расширения"))
    _log.info("Прочитан документ %s: %d символов", p.name, len(text))
    return _clip(text)


def _read_plain_text(p: Path) -> str:
    """UTF-8, при явной не-UTF8 кодировке — cp1251 (как в старых .txt)."""
    try:
        size = p.stat().st_size
        if size > MAX_TEXT_CHARS * 4:
            with p.open("rb") as fh:
                data = fh.read(MAX_TEXT_CHARS * 4)
        else:
            data = p.read_bytes()
    except OSError as e:
        raise DocError("Не смогла прочитать файл %s: %s" % (p.name, _short(e))) from e
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1251", "replace")


def _open_docx(p: Path):
    """Открывает .docx; битый zip/чужой формат → DocError."""
    docx = _require_module("docx", "DOCX")
    try:
        return docx.Document(str(p))
    except Exception as e:
        raise DocError("Не смогла открыть DOCX %s: %s" % (p.name, _short(e))) from e


def _iter_blocks(doc) -> list:
    """Абзацы и таблицы в порядке документа (python-docx 1.1+)."""
    inner = getattr(doc, "iter_inner_content", None)
    if callable(inner):
        try:
            return list(inner())
        except Exception as e:  # неожиданный документ — читаем что можем
            _log.debug("iter_inner_content не сработал: %s", _short(e))
    return list(doc.paragraphs) + list(doc.tables)


def _classify_paragraph(paragraph):
    """('heading', level) | ('list', None) | ('text', None)."""
    style_id = (getattr(paragraph.style, "style_id", "") or "").strip().lower()
    style_name = (getattr(paragraph.style, "name", "") or "").strip()
    if style_id == "title" or style_name.lower() in ("title", "название"):
        return "heading", 0
    m = _HEADING_IN_STYLE_ID.search(style_id) or _HEADING_IN_STYLE_NAME.search(style_name)
    if m:
        return "heading", int(m.group(1))
    if style_id.startswith("list") or "list" in style_id or style_name.lower().startswith("list"):
        return "list", None
    return "text", None


def _read_docx(p: Path) -> str:
    doc = _open_docx(p)
    table_cls = _require_module("docx.table", "DOCX").Table
    lines = []
    for block in _iter_blocks(doc):
        if isinstance(block, table_cls):
            rows = []
            for row in block.rows:
                rows.append(" | ".join(_clean(cell.text).strip() for cell in row.cells))
            if rows:
                lines.append("Таблица:")
                lines.extend(rows)
            continue
        text = _clean(block.text).strip()
        kind, level = _classify_paragraph(block)
        if kind == "heading" and text:
            lines.append("%s %s" % ("#" * max(1, min(level or 1, 6)), text))
        elif kind == "list" and text:
            lines.append("- %s" % text)
        elif text:
            lines.append(text)
    return "\n".join(lines).strip()


def _open_pdf(p: Path):
    """PdfReader с понятными ошибками; зашифрованный файл — DocError."""
    pypdf = _require_module("pypdf", "PDF")
    try:
        reader = pypdf.PdfReader(str(p), strict=False)
    except Exception as e:
        raise DocError("Не смогла открыть PDF %s: %s" % (p.name, _short(e))) from e
    if getattr(reader, "is_encrypted", False):
        opened = False
        try:
            opened = bool(reader.decrypt(""))
        except Exception:
            opened = False
        if not opened:
            raise DocError("PDF %s зашифрован — нужен пароль" % p.name)
    return reader


def _read_pdf(p: Path) -> str:
    reader = _open_pdf(p)
    try:
        total = len(reader.pages)
    except Exception as e:
        raise DocError("Не смогла разобрать страницы PDF %s: %s" % (p.name, _short(e))) from e
    chunks = []
    for index in range(min(total, MAX_PDF_PAGES)):
        page = reader.pages[index]
        try:
            page_text = page.extract_text() or ""
        except Exception as e:
            # Одна нечитаемая страница не должна ломать весь документ.
            _log.debug("Страница %d в %s не разобралась: %s", index + 1, p.name, _short(e))
            page_text = ""
        if page_text.strip():
            chunks.append(page_text.strip())
    if not chunks:
        return NO_TEXT_LAYER
    text = "\n\n".join(chunks)
    if total > MAX_PDF_PAGES:
        text += "\n\n[прочитаны первые %d страниц из %d]" % (MAX_PDF_PAGES, total)
    return text


def _render_page(document, index: int, max_width: int):
    """Страница PDF картинкой PIL — общее для OCR и для показа зрению."""
    bitmap = document[index].render(scale=SCAN_RENDER_SCALE)
    image = bitmap.to_pil()
    if image.width > max_width:
        ratio = max_width / float(image.width)
        image = image.resize((max_width, max(1, round(image.height * ratio))))
    return image


def pdf_scan_text(
    path,
    max_pages: int = SCAN_OCR_MAX_PAGES,
    max_width: int = SCAN_MAX_WIDTH,
) -> str:
    """Текст скана ЛОКАЛЬНЫМ OCR (Windows.Media.Ocr). Пусто — не вышло.

    Текст вместо картинок: двадцать страниц стоят примерно как одна картинка,
    поэтому длинный скан становится читаемым целиком (просьба владельца
    18.11.2026). Если OCR на машине недоступен — возвращаем пусто, и вызывающий
    показывает страницы зрению: скан будет прочитан в любом случае.
    """
    from . import ocr

    p = _require_input(path, PDF_EXTS, "файл PDF")
    if not ocr.available():
        _log.info("Скан %s: OCR недоступен — остаётся зрение", p.name)
        return ""
    pdfium = _require_module("pypdfium2", "сканов PDF")
    try:
        document = pdfium.PdfDocument(str(p))
    except Exception as e:  # noqa: BLE001
        raise DocError("Не смогла открыть PDF %s: %s" % (p.name, _short(e))) from e
    shots: list = []
    texts: list = []
    total = 0
    try:
        total = len(document)
        for index in range(min(total, max(1, int(max_pages)))):
            try:
                image = _render_page(document, index, max_width)
            except Exception as e:  # noqa: BLE001 — одна страница не рушит скан
                _log.debug("Страница %d в %s не отрисовалась: %s",
                           index + 1, p.name, _short(e))
                continue
            target = paths.temp_file(prefix="kara_scan_", suffix=".png")
            # Путь попадает в список очистки СРАЗУ: temp_file уже создал файл, и
            # если save не удастся (диск, права, память), пустой файл всё равно
            # уберётся в finally. Раньше append шёл после save — при исключении
            # файл оставался навсегда (уборка имя kara_scan_*.png не знала).
            shots.append(target)
            image.save(target, "PNG")
        texts = ocr.recognize_many(shots)
    finally:
        try:
            document.close()
        except Exception:  # noqa: BLE001
            pass
        for shot in shots:
            try:
                shot.unlink(missing_ok=True)
            except OSError:
                pass
    pages = [text.strip() for text in texts if text and text.strip()]
    if not pages:
        _log.info("Скан %s: OCR не дал текста", p.name)
        return ""
    text = "\n\n".join(pages)
    if total > max_pages:
        text += "\n\n[распознаны первые %d страниц из %d]" % (max_pages, total)
    _log.info("Скан %s: OCR распознал %d страниц(ы) из %d", p.name, len(pages), total)
    return text


def pdf_scan_pages(
    path,
    max_pages: int = SCAN_MAX_PAGES,
    max_width: int = SCAN_MAX_WIDTH,
    quality: int = SCAN_JPEG_QUALITY,
) -> list:
    """Страницы PDF картинками (base64 JPEG) — для сканов без текстового слоя.

    Читает их зрение Кары: тот же путь, что для картинок и скриншотов, поэтому
    отдельный OCR-движок не нужен. Страниц берём немного: каждая стоит токенов,
    а «первые три» обычно и есть то, что нужно.

    Отсутствие pypdfium2 — понятная ошибка, а не падение: сборка поставляет его
    вместе с остальными зависимостями, но старая установка могла не обновиться.
    """
    p = _require_input(path, PDF_EXTS, "файл PDF")
    pdfium = _require_module("pypdfium2", "сканов PDF")
    try:
        import io as _io

        from PIL import Image  # noqa: F401 — нужен для to_pil()/resize
    except Exception as e:  # noqa: BLE001
        raise DocError("Для отрисовки сканов нужен Pillow: %s" % _short(e)) from e
    try:
        document = pdfium.PdfDocument(str(p))
    except Exception as e:  # noqa: BLE001
        raise DocError("Не смогла открыть PDF %s: %s" % (p.name, _short(e))) from e
    pages: list = []
    total = 0
    try:
        total = len(document)
        for index in range(min(total, max(1, int(max_pages)))):
            try:
                bitmap = document[index].render(scale=SCAN_RENDER_SCALE)
                image = bitmap.to_pil()
            except Exception as e:  # noqa: BLE001 — одна страница не рушит скан
                _log.debug(
                    "Страница %d в %s не отрисовалась: %s", index + 1, p.name, _short(e)
                )
                continue
            if image.width > max_width:
                ratio = max_width / float(image.width)
                image = image.resize((max_width, max(1, round(image.height * ratio))))
            buffer = _io.BytesIO()
            image.convert("RGB").save(buffer, "JPEG", quality=quality)
            pages.append(base64.b64encode(buffer.getvalue()).decode("ascii"))
    finally:
        try:
            document.close()
        except Exception:  # noqa: BLE001 — закрытие не важнее результата
            pass
    _log.info("Скан %s: отрисовано страниц %d из %d", p.name, len(pages), total)
    return pages


# --- создание и правка DOCX -------------------------------------------------


def _blocks_list(blocks) -> list:
    if blocks is None:
        return []
    if isinstance(blocks, (str, bytes)) or not isinstance(blocks, (list, tuple)):
        raise DocError("blocks должен быть списком блоков")
    return list(blocks)


def _block_text(block: dict, index: int) -> str:
    text = block.get("text")
    if text is None:
        raise DocError("В блоке %d нет поля text" % (index + 1))
    return _clean(text)


def _block_level(block: dict, index: int, default: int = 1) -> int:
    raw = block.get("level", default)
    try:
        level = int(raw)
    except (TypeError, ValueError):
        raise DocError("У блока %d некорректный level: %r" % (index + 1, raw)) from None
    return max(1, min(level, 9))


def _block_rows(block: dict, index: int) -> list:
    rows = block.get("rows")
    if not isinstance(rows, (list, tuple)) or not rows:
        raise DocError("В блоке %d (таблица) нет строк" % (index + 1))
    prepared = []
    width = None
    for row in rows:
        if isinstance(row, (str, bytes)) or not isinstance(row, (list, tuple)):
            raise DocError("Строка таблицы в блоке %d должна быть списком" % (index + 1))
        if not row:
            raise DocError("Пустая строка таблицы в блоке %d" % (index + 1))
        if width is None:
            width = len(row)
        elif len(row) != width:
            raise DocError("Строки таблицы в блоке %d разной длины" % (index + 1))
        prepared.append([_clean(cell) for cell in row])
    return prepared


def _add_table(doc, rows, style: str = ""):
    """Добавляет таблицу Word: со стилем и выделенной строкой заголовка.

    Владелец сказал: «таблицы делает по своему усмотрению, пусть эффективно
    пользуется Word». Поэтому по умолчанию берём аккуратный встроенный стиль,
    делаем первую строку полужирной и включаем повтор заголовка на новых
    страницах — это штатные возможности Word, а не украшательство.
    """
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    for candidate in (style, DEFAULT_TABLE_STYLE, "Table Grid"):
        if not candidate:
            continue
        try:
            table.style = candidate
            break
        except Exception:
            _log.debug("Стиль таблицы %r недоступен — пробую следующий", candidate)
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            cell = table.cell(r, c)
            paragraph = cell.paragraphs[0]
            _add_runs(paragraph, str(value))
            if r == 0:
                # Первая строка — заголовок: полужирный, как принято в Word.
                for run in paragraph.runs:
                    run.bold = True
    if len(rows) > 1:
        _repeat_header_row(table)
    return table


def _repeat_header_row(table) -> None:
    """Повторять строку заголовка на каждой странице (свойство Word)."""
    try:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        tr_pr = table.rows[0]._tr.get_or_add_trPr()
        header = OxmlElement("w:tblHeader")
        header.set(qn("w:val"), "true")
        tr_pr.append(header)
    except Exception as e:  # noqa: BLE001 — без повтора таблица всё равно валидна
        _log.debug("Не удалось включить повтор заголовка: %s", _short(e))


_INLINE_RE = re.compile(r"\*\*(.+?)\*\*|\*(.+?)\*")


def _add_runs(paragraph, text: str) -> None:
    """Добавляет текст в абзац, понимая **жирный** и *курсив*.

    Word умеет rich-текст, и владелец попросил этим пользоваться: модели проще
    пометить важное звёздочками, чем описывать словами. Текст без пометок
    остаётся одним run — внешне ничего не меняется.
    """
    text = _clean(text)
    if "**" not in text and "*" not in text:
        paragraph.add_run(text)
        return
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            paragraph.add_run(text[pos : match.start()])
        bold, italic = match.group(1), match.group(2)
        run = paragraph.add_run(bold if bold is not None else italic)
        run.bold = bold is not None
        run.italic = italic is not None
        pos = match.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def _add_block(doc, block, index: int) -> None:
    if not isinstance(block, dict):
        raise DocError("Блок %d должен быть словарём" % (index + 1))
    kind = str(block.get("type", "")).strip().lower()
    if kind == "heading":
        level = _block_level(block, index)
        paragraph = doc.add_heading("", level=level)
        _add_runs(paragraph, _block_text(block, index))
        if block.get("numbering"):
            # Автонумерация: номер ставит Word, а не текст абзаца.
            _number_paragraph(doc, paragraph, level)
    elif kind == "paragraph":
        paragraph = doc.add_paragraph()
        _add_runs(paragraph, _block_text(block, index))
        footnote = block.get("footnote")
        if footnote is not None and str(footnote).strip():
            add_footnote(doc, paragraph, str(footnote))
    elif kind == "list":
        items = block.get("items")
        if not isinstance(items, (list, tuple)):
            raise DocError("В блоке %d (список) нет списка items" % (index + 1))
        for item in items:
            _add_runs(doc.add_paragraph(style="List Bullet"), str(item))
    elif kind == "table":
        _add_table(doc, _block_rows(block, index))
    elif kind == "page_break":
        doc.add_page_break()
    elif kind == "image":
        _add_image(doc, block, index)
    elif kind == "toc":
        depth = int(_as_number(block.get("depth", 3), "глубина содержания", 1, 9))
        insert_toc(doc, depth=depth, title=str(block.get("title") or "Содержание"))
    else:
        raise DocError(
            "Неизвестный тип блока: %r (позиция %d). Допустимо: heading, paragraph, "
            "list, table, page_break, image, toc" % (block.get("type"), index + 1)
        )


TITLE_PAGE_FIELDS = ("organization", "kind", "topic", "author", "city", "year")


def normalize_title_page(value):
    """title_page из инструмента → None | "none" | "empty" | "placeholders" | dict.

    None — «как в шаблоне» (совместимость прежнего поведения). Словарь — данные
    титульного листа (незаданные поля остаются пустыми).
    """
    if value is None:
        return None
    if value is False:
        return "none"
    if value is True:
        return "placeholders"
    if isinstance(value, dict):
        mode = str(value.get("mode", "")).strip().lower()
        if mode in ("none", "empty", "placeholders"):
            return mode
        unknown = sorted(set(value) - set(TITLE_PAGE_FIELDS))
        if unknown:
            raise DocError(
                "Неизвестные поля титульного листа: %s. Допустимо: %s"
                % (", ".join(unknown), ", ".join(TITLE_PAGE_FIELDS))
            )
        fields = {}
        for key in TITLE_PAGE_FIELDS:
            if key in value and str(value[key] or "").strip():
                fields[key] = _clean(str(value[key]).strip())
        if not fields:
            raise DocError(
                "Для титульного листа нужен хотя бы один пункт: organization, kind, "
                "topic, author, city, year (или mode: empty/none)"
            )
        return fields
    text = str(value).strip().lower()
    if text in ("none", "нет", "без", "без титула", "без титульного листа"):
        return "none"
    if text in ("empty", "пустой", "пустым", "пусто"):
        return "empty"
    if text in ("placeholders", "заглушки", "примерный"):
        return "placeholders"
    raise DocError(
        "title_page: ожидаю \"empty\", \"none\", \"placeholders\" или объект с полями "
        "титульного листа, а не %r" % (value,)
    )


def _open_template_document(template, title_page=None):
    """Документ из шаблона: "gost" — ГОСТ-шаблон из каталога данных, иначе путь."""
    docx = _require_module("docx", "DOCX")
    if isinstance(template, str) and template.strip().lower() == "gost":
        from . import gost_template

        if isinstance(title_page, dict):
            path = gost_template.ensure_template(fields=title_page)
        else:
            path = gost_template.ensure_template(title_page or gost_template.TITLE_PAGE_PLACEHOLDERS)
    else:
        path = _require_input(template, DOCX_EXTS, "шаблон DOCX")
        if title_page is not None:
            raise DocError(
                "Титульный лист задаётся только ГОСТ-шаблоном (template=\"gost\"): "
                "в своём файле он уже есть как есть."
            )
    try:
        return docx.Document(str(path))
    except Exception as e:
        raise DocError("Не смогла открыть шаблон %s: %s" % (path, _short(e))) from e


def _gost_style_requested(spec):
    """format со style="gost" — это просьба оформить по ГОСТ."""
    if not isinstance(spec, dict):
        return False
    return str(spec.get("style", "")).strip().lower() in ("gost", "гост")


def create_docx(path: str, title: str, blocks: list, overwrite: bool = False,
                format=None, template=None, title_page=None) -> str:
    """Новый .docx: заголовок и блоки (heading/paragraph/list/table/image/toc/page_break).

    template="gost" берёт ГОСТ-шаблон из каталога данных (A4, Times New Roman 14,
    полуторный интервал, титульный лист), template="/путь/файл.docx" — свой файл.
    title_page управляет титульным листом ГОСТ-шаблона: None — как в шаблоне,
    "empty" — пустой, "none"/False — без титула, словарь — заполненный
    (organization, kind, topic, author, city, year). format применяется при
    создании (см. FORMAT_SPEC); format.style="gost" означает «по ГОСТ».
    """
    docx = _require_module("docx", "DOCX")
    target = _prepare_output(path, overwrite, ".docx")
    if _gost_style_requested(format):
        # «Оформи по ГОСТ» без явного шаблона: берём ГОСТ-шаблон и убираем
        # псевдо-стиль из формата, чтобы он не искал несуществующий стиль.
        format = {key: value for key, value in format.items() if key != "style"}
        template = template or "gost"
    if title_page is not None and not template:
        raise DocError(
            "Титульный лист есть только у ГОСТ-шаблона: укажи template=\"gost\"."
        )
    normalized_title_page = normalize_title_page(title_page) if template else None
    doc = _open_template_document(template, normalized_title_page) if template else docx.Document()
    if title is not None and str(title).strip():
        doc.add_heading(_clean(title).strip(), level=0)
    for index, block in enumerate(_blocks_list(blocks)):
        _add_block(doc, block, index)
    if format:
        apply_docx_format(doc, format)
    _save_atomic(target, doc.save)
    _modernize_docx(target)
    _log.info("Создан DOCX %s (блоков: %d)", target, len(_blocks_list(blocks)))
    return str(target)


def _document_paragraphs(doc) -> list:
    """Все абзацы: тело документа и ячейки таблиц (включая вложенные)."""
    docx_table = _require_module("docx.table", "DOCX").Table
    found = list(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                found.extend(cell.paragraphs)
                for nested in cell.tables:
                    if isinstance(nested, docx_table):
                        for nrow in nested.rows:
                            for ncell in nrow.cells:
                                found.extend(ncell.paragraphs)
    return found


def _replace_once(paragraph, find: str, replace: str) -> int:
    """Замена внутри абзаца; учитывает текст, разорванный по runs."""
    count = 0
    for run in paragraph.runs:
        if find in run.text:
            run.text = run.text.replace(find, replace)
            count += run.text.count(replace) if replace else 1
    if count:
        return count
    if find not in paragraph.text:
        return 0
    occurrences = paragraph.text.count(find)
    merged = paragraph.text.replace(find, replace)
    if paragraph.runs:
        paragraph.runs[0].text = merged
        for run in paragraph.runs[1:]:
            run.text = ""
    else:
        paragraph.add_run(merged)
    return occurrences


def _apply_edit(doc, edit, index: int) -> None:
    if not isinstance(edit, dict):
        raise DocError("Правка %d должна быть словарём" % (index + 1))
    op = str(edit.get("op", "")).strip().lower()
    if op == "replace":
        find = edit.get("find")
        if not isinstance(find, str) or not find:
            raise DocError("В правке %d (replace) нет непустого find" % (index + 1))
        replace = edit.get("replace", "")
        if replace is None:
            replace = ""
        if not isinstance(replace, str):
            replace = str(replace)
        total = 0
        for paragraph in _document_paragraphs(doc):
            total += _replace_once(paragraph, find, replace)
        if not total:
            raise DocError("Текст для замены не найден: %r" % find[:80])
    elif op == "append_paragraph":
        if "text" not in edit:
            raise DocError("В правке %d нет поля text" % (index + 1))
        _add_runs(doc.add_paragraph(), str(edit.get("text") or ""))
    elif op == "append_heading":
        if "text" not in edit:
            raise DocError("В правке %d нет поля text" % (index + 1))
        level = _block_level({"level": edit.get("level", 1)}, index)
        paragraph = doc.add_heading("", level=level)
        _add_runs(paragraph, str(edit.get("text") or ""))
    elif op == "append_table":
        _add_table(doc, _block_rows(edit, index))
    elif op == "clear":
        # «Вычистить документ»: убираем тело, оставляя стили и параметры страницы
        # (sectPr не трогаем). what="text" чистит только текст и СОХРАНЯЕТ таблицы —
        # владелец просил именно такой вариант: переписать текст, не потеряв данные.
        what = str(edit.get("what") or "all").strip().lower()
        if what not in ("all", "body", "text", ""):
            raise DocError("Правка %d (clear): не понимаю what=%r" % (index + 1, edit.get("what")))
        keep_tables = what == "text"
        body = doc.element.body
        removed = 0
        for child in list(body):
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p" or (tag == "tbl" and not keep_tables):
                body.remove(child)
                removed += 1
        _log.info(
            "Очистка документа: убрано блоков %d (таблицы %s)",
            removed,
            "сохранены" if keep_tables else "убраны",
        )
    elif op == "set_core_property":
        name = str(edit.get("name", "")).strip()
        if name not in CORE_PROPERTIES:
            raise DocError(
                "Свойство %r менять нельзя. Можно: %s"
                % (name, ", ".join(sorted(CORE_PROPERTIES)))
            )
        value = edit.get("value", "")
        try:
            setattr(doc.core_properties, name, "" if value is None else str(value))
        except Exception as e:
            raise DocError("Не смогла записать свойство %s: %s" % (name, _short(e))) from e
    elif op == "format":
        spec = edit.get("format", edit.get("spec"))
        if spec is None:
            raise DocError("В правке %d (format) нет поля format" % (index + 1))
        apply_docx_format(doc, spec)
    elif op == "page_break":
        doc.add_page_break()
    elif op == "image":
        _add_image(doc, edit, index)
    elif op == "toc":
        depth = int(_as_number(edit.get("depth", 3), "глубина содержания", 1, 9))
        insert_toc(doc, depth=depth, title=str(edit.get("title") or "Содержание"))
    elif op == "set_font":
        spec = {"style": edit.get("style", "Normal")}
        for source, target in (("name", "font"), ("font", "font"), ("size", "size"), ("color", "color")):
            if edit.get(source) is not None:
                spec[target] = edit[source]
        if len(spec) == 1:
            raise DocError("В правке %d (set_font) нет ни шрифта, ни кегля, ни цвета" % (index + 1))
        apply_docx_format(doc, spec)
    elif op == "set_margins":
        margins = {
            side: edit[side] for side in ("top", "right", "bottom", "left") if edit.get(side) is not None
        }
        if not margins:
            raise DocError("В правке %d (set_margins) нет полей" % (index + 1))
        apply_docx_format(doc, {"margins": margins})
    elif op == "set_page":
        spec = {}
        if edit.get("size") is not None:
            spec["page_size"] = edit["size"]
        if edit.get("orientation") is not None:
            spec["orientation"] = edit["orientation"]
        if not spec:
            raise DocError("В правке %d (set_page) нет размера или ориентации" % (index + 1))
        apply_docx_format(doc, spec)
    elif op == "set_spacing":
        spec = {}
        if edit.get("line_spacing") is not None:
            spec["line_spacing"] = edit["line_spacing"]
        elif edit.get("spacing") is not None:
            spec["line_spacing"] = edit["spacing"]
        if edit.get("before") is not None:
            spec["spacing_before"] = edit["before"]
        if edit.get("after") is not None:
            spec["spacing_after"] = edit["after"]
        if not spec:
            raise DocError("В правке %d (set_spacing) нет интервалов" % (index + 1))
        spec["style"] = edit.get("style", "Normal")
        apply_docx_format(doc, spec)
    elif op == "set_alignment":
        if edit.get("align") is None:
            raise DocError("В правке %d (set_alignment) нет поля align" % (index + 1))
        apply_docx_format(doc, {"align": edit["align"], "style": edit.get("style", "Normal")})
    elif op == "set_indent":
        value = edit.get("first_line", edit.get("indent"))
        if value is None:
            raise DocError("В правке %d (set_indent) нет отступа first_line" % (index + 1))
        apply_docx_format(doc, {"first_line_indent": value, "style": edit.get("style", "Normal")})
    else:
        raise DocError(
            "Неизвестная правка: %r (позиция %d). Допустимо: replace, append_paragraph, "
            "append_heading, append_table, set_core_property, format, page_break, image, "
            "toc, set_font, set_margins, set_page, set_spacing, set_alignment, set_indent"
            % (edit.get("op"), index + 1)
        )


def edit_docx(src: str, dst: str, edits: list, overwrite: bool = False) -> str:
    """Копия .docx с правками. src не меняется никогда, результат — в dst."""
    source = _require_input(src, DOCX_EXTS, "документ DOCX")
    target = _as_path(dst, "результат")
    if target.exists() and source.exists() and _same_file(source, target):
        raise DocError("src и dst — один и тот же файл: исходный документ менять нельзя")
    target = _prepare_output(dst, overwrite, ".docx")
    # Открываем источник и здесь: битый docx должен давать понятную ошибку, а не
    # молча копироваться. Для копии без правок результат открытия не нужен.
    doc = _open_docx(source)
    if edits is not None and (isinstance(edits, (str, bytes)) or not isinstance(edits, (list, tuple))):
        raise DocError("edits должен быть списком правок")
    items = list(edits or [])
    if not items:
        # Пустые правки — это именно КОПИЯ, а не пересохранение. python-docx
        # штампует в ZIP текущее время с гранулярностью 2 секунды, поэтому
        # пересохранённая копия перестаёт быть побайтово равной исходнику, если
        # сохранение попало в другое окно: из-за этого «изредка» падал
        # tests/test_docs_module.py::test_empty_edits_make_a_copy (task-45).
        # Копирование байтов верно всегда и не зависит от часов; исходник уже
        # помечен как Word 2013+ тем, кто его создавал (create_docx).
        _save_atomic(target, lambda temp: shutil.copyfile(source, temp))
        _log.info("DOCX %s скопирован как %s (правок: 0)", source.name, target)
        return str(target)
    for index, edit in enumerate(items):
        _apply_edit(doc, edit, index)
    _save_atomic(target, doc.save)
    _modernize_docx(target)
    _log.info("DOCX %s сохранён как %s (правок: %d)", source.name, target, len(items))
    return str(target)


def _same_file(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        try:
            return first.resolve() == second.resolve()
        except OSError:
            return str(first) == str(second)


# --- XLSX -------------------------------------------------------------------


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "ИСТИНА" if value else "ЛОЖЬ"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return _clean(value)


def xlsx_read(path: str, sheet: str = None, cell_range: str = None) -> str:
    """Таблица xlsx: КОМПАКТНАЯ сводка (размеры, шапка, первые строки).

    Раньше сюда выгружался весь лист — до 60 000 знаков. Модель получала гору
    текста, медленно её переваривала и путалась (живая жалоба владельца
    30.11.2026: «Кара тупит в Excel»). Теперь по умолчанию — сводка: сколько
    строк и колонок, шапка и первые XLSX_PREVIEW_ROWS строк. Нужен кусок
    целиком — модель называет cell_range, и он отдаётся как есть.
    """
    openpyxl = _require_module("openpyxl", "XLSX")
    p = _require_input(path, XLSX_EXTS, "таблицу XLSX")
    try:
        book = openpyxl.load_workbook(str(p), data_only=False, read_only=True)
    except Exception as e:
        raise DocError("Не смогла открыть таблицу %s: %s" % (p.name, _short(e))) from e
    try:
        names = list(book.sheetnames)
        if sheet is not None:
            if sheet not in names:
                raise DocError("В файле нет листа %r. Есть: %s" % (sheet, ", ".join(names)))
            targets = [sheet]
        else:
            targets = names
        bounds = _range_bounds(cell_range) if cell_range is not None else None
        explicit = bounds is not None
        parts = ["Файл: %s" % p.name]
        if len(names) > 1:
            parts.append("Листы: %s" % ", ".join(names))
        for name in targets:
            worksheet = book[name]
            if explicit:
                parts.append("Лист: %s (диапазон %s)" % (name, cell_range))
            else:
                parts.append("Лист: %s" % name)
                parts.append(_sheet_shape(worksheet))
            rows = _sheet_rows(worksheet, bounds)
            if explicit:
                for row in rows:
                    cells = [_cell_text(value) for value in row]
                    while cells and not cells[-1]:
                        cells.pop()
                    if any(cells):
                        parts.append("\t".join(cells))
                continue
            parts.extend(_preview_lines(rows))
        parts.append(
            "Нужны строки целиком — попроси диапазон (cell_range, например «A1:F100»). "
            "Посчитать формулы — office action=recalculate."
        )
        return _clip("\n".join(parts).strip(), XLSX_SUMMARY_CHARS)
    finally:
        try:
            book.close()
        except Exception:
            pass


def _sheet_shape(worksheet) -> str:
    """«A1:F42 — 42 строки, 6 колонок» без чтения всех ячеек."""
    try:
        dimension = str(worksheet.calculate_dimension() or "")
    except Exception:  # noqa: BLE001 — размер не важнее содержимого
        dimension = ""
    rows = worksheet.max_row or 0
    cols = worksheet.max_column or 0
    if not dimension:
        return "Размер: строк %s, колонок %s" % (rows or "?", cols or "?")
    return "Размер: %s (строк %s, колонок %s)" % (dimension, rows or "?", cols or "?")


def _preview_lines(rows) -> list:
    """Шапка и первые строки: то, по чему модель понимает, что за таблица."""
    lines = []
    header = None
    shown = 0
    total = 0
    for row in rows:
        cells = [_cell_text(value) for value in row]
        while cells and not cells[-1]:
            cells.pop()
        if not any(cells):
            continue
        total += 1
        if header is None:
            header = cells[:XLSX_PREVIEW_COLS]
            lines.append("Шапка: " + " | ".join(
                "%s: %s" % (_column_letter(index), value)
                for index, value in enumerate(header)
                if value
            ))
            continue
        if shown >= XLSX_PREVIEW_ROWS:
            continue
        lines.append("\t".join(cells[:XLSX_PREVIEW_COLS]))
        shown += 1
    if total > shown + 1:
        lines.append("… ещё %d строк (показаны первые %d)" % (total - shown - 1, shown))
    return lines


def _column_letter(index: int) -> str:
    """Номер колонки → буква: 0 → A, 25 → Z, 26 → AA."""
    letter = ""
    number = int(index) + 1
    while number > 0:
        number, remainder = divmod(number - 1, 26)
        letter = chr(ord("A") + remainder) + letter
    return letter


def _range_bounds(cell_range: str):
    from openpyxl.utils.cell import range_boundaries

    try:
        min_col, min_row, max_col, max_row = range_boundaries(str(cell_range))
    except Exception as e:
        raise DocError("Не поняла диапазон %r: %s" % (cell_range, _short(e))) from e
    if min_row is None or max_row is None:
        raise DocError("Не поняла диапазон %r" % cell_range)
    return min_col, min_row, max_col, max_row


def _sheet_rows(worksheet, bounds):
    if bounds is None:
        return worksheet.iter_rows(values_only=True)
    min_col, min_row, max_col, max_row = bounds
    return worksheet.iter_rows(min_row=min_row, max_row=max_row,
                               min_col=min_col, max_col=max_col, values_only=True)


def _cell_value(value, coordinate: str):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        known = [key for key in ("formula", "value", "text") if key in value]
        if len(known) != 1:
            raise DocError(
                "Ячейка %s: в словаре нужно ровно одно поле из formula/value/text" % coordinate
            )
        key = known[0]
        raw = value[key]
        if key == "formula":
            if not isinstance(raw, str) or not raw.startswith("="):
                raise DocError("Ячейка %s: формула должна быть строкой, начиная с '='" % coordinate)
            return raw
        if isinstance(raw, (str, int, float, bool)) or raw is None:
            return raw
        raise DocError("Ячейка %s: значение неподходящего типа" % coordinate)
    raise DocError(
        "Ячейка %s: не смогла записать значение типа %s" % (coordinate, type(value).__name__)
    )


def xlsx_write(path: str, sheet: str, cells: dict, format=None) -> str:
    """Записывает ячейки в лист xlsx; файл создаётся, если его нет.

    format оформляет лист: ячейки/диапазоны (шрифт, заливка, границы, формат
    чисел, выравнивание), ширины колонок, высоты строк, объединение, заморозку
    и автофильтр. См. XLSX_FORMAT_KEYS.

    Это ЕДИНСТВЕННАЯ операция модуля, которая меняет файл по месту: контракт
    требует «создать, если нет» и правку листа, то есть источник и результат —
    один путь. Остальные функции всегда пишут в отдельный dst.
    """
    openpyxl = _require_module("openpyxl", "XLSX")
    p = _as_path(path, "таблицу XLSX")
    if p.suffix.lower() not in XLSX_EXTS:
        raise DocError("Таблица должна быть .xlsx/.xlsm, а не %s" % (p.suffix or "без расширения"))
    if not isinstance(sheet, str) or not sheet.strip():
        raise DocError("Не указано имя листа")
    sheet = sheet.strip()
    if not isinstance(cells, dict) or not cells:
        raise DocError("cells должен быть непустым словарём вида {\"A1\": значение}")

    prepared = {}
    for raw_coord, value in cells.items():
        coordinate = str(raw_coord).strip().upper()
        if not _CELL_REF.match(coordinate):
            raise DocError("Не поняла адрес ячейки: %r" % raw_coord)
        prepared[coordinate] = _cell_value(value, coordinate)

    if p.exists():
        _require_input(p, XLSX_EXTS, "таблицу XLSX")
        try:
            book = openpyxl.load_workbook(str(p))
        except Exception as e:
            raise DocError("Не смогла открыть таблицу %s: %s" % (p.name, _short(e))) from e
        created = False
    else:
        book = openpyxl.Workbook()
        created = True

    try:
        if sheet in book.sheetnames:
            worksheet = book[sheet]
        else:
            if created and len(book.sheetnames) == 1 and book.sheetnames[0] == "Sheet":
                worksheet = book.active
                worksheet.title = sheet
            else:
                worksheet = book.create_sheet(sheet)
        for coordinate, value in prepared.items():
            worksheet[coordinate] = value
        if format:
            _apply_xlsx_format(worksheet, format)
        _save_atomic(p, book.save)
    finally:
        if created:
            try:
                book.close()
            except Exception:
                pass
    _log.info("%s XLSX %s: ячеек %d", "Создан" if created else "Обновлён", p, len(prepared))
    return str(p)


def xlsx_recalc_via_excel(path: str, timeout: float = 60.0) -> str:
    """ОПЦИОНАЛЬНО: пересчёт формул через Excel COM (в базовый путь не входит).

    Excel COM работает на машине владельца, но COM-сервер может зависнуть
    (Word там виснет стабильно), поэтому пересчёт идёт в отдельном процессе
    PowerShell с жёстким таймаутом: по истечении процесс убивается вместе с
    потомками, а наружу уходит DocError.
    """
    p = _require_input(path, XLSX_EXTS, "таблицу XLSX")
    if timeout <= 0:
        raise DocError("Таймаут должен быть больше нуля")
    script = (
        "$ErrorActionPreference='Stop';"
        "$path=$env:KARA_XLSX_PATH;"
        "$excel=New-Object -ComObject Excel.Application;"
        "$excel.Visible=$false; $excel.DisplayAlerts=$false;"
        "try {"
        "  $book=$excel.Workbooks.Open($path);"
        "  $excel.CalculateFullRebuild();"
        "  $book.Save(); $book.Close($false);"
        "} finally {"
        "  $excel.Quit();"
        "  [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($excel)"
        "}"
    )
    exe = _powershell_exe()
    if exe is None:
        raise DocError("PowerShell не найден — пересчёт через Excel недоступен")
    env = dict(os.environ)
    env["KARA_XLSX_PATH"] = str(p)
    process = None
    try:
        process = subprocess.Popen(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        try:
            _, errors = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            raise DocError(
                "Excel не ответил за %.0f с — пересчёт отменён, файл не изменён" % timeout
            ) from None
    except DocError:
        raise
    except OSError as e:
        raise DocError("Не смогла запустить пересчёт через Excel: %s" % _short(e)) from e
    if process.returncode != 0:
        raise DocError(
            "Excel-пересчёт не удался (код %s): %s"
            % (process.returncode, _short(errors.decode("cp1251", "replace")))
        )
    _log.info("Формулы в %s пересчитаны через Excel", p.name)
    return str(p)


def _powershell_exe():
    for candidate in ("powershell.exe", "pwsh.exe"):
        try:
            subprocess.run([candidate, "-NoProfile", "-Command", "exit 0"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            return candidate
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _kill_tree(process) -> None:
    """Убивает только наше дерево процессов (Excel, запущенный нами)."""
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


# --- PDF --------------------------------------------------------------------


def _open_pdf_writer():
    pypdf = _require_module("pypdf", "PDF")
    return pypdf, pypdf.PdfWriter()


def _write_pdf(writer, target: Path) -> None:
    def save(temp):
        with open(temp, "wb") as fh:
            writer.write(fh)

    _save_atomic(target, save)


def _pages_arg(pages, total: int, allow_none: bool = False) -> list:
    if pages is None:
        if not allow_none:
            raise DocError("pages должен быть непустым списком номеров страниц (нумерация с 1)")
        return list(range(1, total + 1))
    if isinstance(pages, (str, bytes)) or not isinstance(pages, (list, tuple)) or not pages:
        raise DocError("pages должен быть непустым списком номеров страниц (нумерация с 1)")
    numbers = []
    for raw in pages:
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise DocError("Номер страницы должен быть целым числом, а не %r" % (raw,))
        if raw < 1 or raw > total:
            raise DocError("Страницы %d нет в документе (всего %d)" % (raw, total))
        numbers.append(raw)
    return numbers


def pdf_merge(paths: list, dst: str, overwrite: bool = False) -> str:
    """Склеивает PDF в порядке списка."""
    if isinstance(paths, (str, bytes)) or not isinstance(paths, (list, tuple)) or not paths:
        raise DocError("paths должен быть непустым списком PDF-файлов")
    target = _prepare_output(dst, overwrite, ".pdf")
    _pypdf, writer = _open_pdf_writer()
    for raw in paths:
        source = _require_input(raw, PDF_EXTS, "PDF")
        reader = _open_pdf(source)
        for page in reader.pages:
            writer.add_page(page)
    _write_pdf(writer, target)
    _log.info("Склеены PDF (%d файлов) → %s", len(paths), target.name)
    return str(target)


def pdf_extract(path: str, dst: str, pages: list, overwrite: bool = False) -> str:
    """Новый PDF из выбранных страниц (нумерация с 1, порядок сохраняется)."""
    source = _require_input(path, PDF_EXTS, "PDF")
    reader = _open_pdf(source)
    total = len(reader.pages)
    numbers = _pages_arg(pages, total)
    target = _prepare_output(dst, overwrite, ".pdf")
    _pypdf, writer = _open_pdf_writer()
    for number in numbers:
        writer.add_page(reader.pages[number - 1])
    _write_pdf(writer, target)
    _log.info("Из %s взято страниц: %d → %s", source.name, len(numbers), target.name)
    return str(target)


def pdf_rotate(path: str, dst: str, degrees: int, pages: list = None,
               overwrite: bool = False) -> str:
    """Поворот страниц (кратно 90°): pages=None — все страницы."""
    source = _require_input(path, PDF_EXTS, "PDF")
    if isinstance(degrees, bool) or not isinstance(degrees, int):
        raise DocError("Угол должен быть целым числом, а не %r" % (degrees,))
    if degrees % 90 != 0:
        raise DocError("Угол должен быть кратен 90, а не %d" % degrees)
    reader = _open_pdf(source)
    total = len(reader.pages)
    numbers = _pages_arg(pages, total, allow_none=True)
    target = _prepare_output(dst, overwrite, ".pdf")
    _pypdf, writer = _open_pdf_writer()
    for page in reader.pages:
        writer.add_page(page)
    # Поворачиваем уже страницы writer: у страниц из reader нет владельца,
    # pypdf 6 на этом ругается DeprecationWarning.
    for index, page in enumerate(writer.pages, 1):
        if index in numbers:
            page.rotate(degrees % 360)
    _write_pdf(writer, target)
    _log.info("Поворот %d страниц на %d° → %s", len(numbers), degrees % 360, target.name)
    return str(target)


def pdf_add_watermark(path: str, dst: str, text: str, overwrite: bool = False) -> str:
    """Диагональный текстовый водяной знак поверх каждой страницы.

    Шрифт — встроенный Helvetica (WinAnsi), поэтому текст должен быть латиницей
    (кириллицу стандартные шрифты PDF не содержат, а встраивать TTF без
    fonttools/reportlab нельзя). Для другого текста — понятная ошибка.
    """
    source = _require_input(path, PDF_EXTS, "PDF")
    if text is None or not str(text).strip():
        raise DocError("Пустой текст водяного знака")
    try:
        payload = str(text).strip().encode("cp1252")
    except UnicodeEncodeError as e:
        raise DocError(
            "Водяной знак поддерживает только латиницу (WinAnsi): символ %r не входит. "
            "Кириллицу стандартные шрифты PDF не содержат." % str(text)[e.start:e.start + 1]
        ) from e
    reader = _open_pdf(source)
    target = _prepare_output(dst, overwrite, ".pdf")
    _pypdf, writer = _open_pdf_writer()
    for page in reader.pages:
        writer.add_page(page)
    # Оверлей накладываем на страницы, уже принадлежащие writer (см. pdf_rotate).
    for page in writer.pages:
        overlay = _watermark_page(float(page.mediabox.width), float(page.mediabox.height), payload)
        page.merge_page(overlay)
    _write_pdf(writer, target)
    _log.info("Водяной знак добавлен в %s → %s", source.name, target.name)
    return str(target)


def _watermark_page(width: float, height: float, payload: bytes):
    """Страница-оверлей с диагональным текстом (без сторонних библиотек)."""
    pypdf = _require_module("pypdf", "PDF")
    generic = _require_module("pypdf.generic", "PDF")
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=width, height=height)
    size = max(24.0, min(72.0, width / 12.0))
    x = width * 0.12
    y = height * 0.30
    content = (
        b"q 0.85 0.85 0.85 rg BT /F1 %.1f Tf "
        b"0.7071 0.7071 -0.7071 0.7071 %.1f %.1f Tm (" % (size, x, y)
        + _pdf_escape(payload)
        + b") Tj ET Q"
    )
    stream = generic.DecodedStreamObject()
    stream.set_data(content)
    font = generic.DictionaryObject({
        generic.NameObject("/Type"): generic.NameObject("/Font"),
        generic.NameObject("/Subtype"): generic.NameObject("/Type1"),
        generic.NameObject("/BaseFont"): generic.NameObject("/Helvetica"),
        generic.NameObject("/Encoding"): generic.NameObject("/WinAnsiEncoding"),
    })
    page[generic.NameObject("/Resources")] = generic.DictionaryObject({
        generic.NameObject("/Font"): generic.DictionaryObject({
            generic.NameObject("/F1"): font,
        })
    })
    page[generic.NameObject("/Contents")] = stream
    return page


def _pdf_escape(payload: bytes) -> bytes:
    return payload.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def pdf_from_html(html: str, dst: str, browser=None, overwrite: bool = False) -> str:
    """HTML → PDF через Edge (core.browser.Browser.print_to_pdf)."""
    if not isinstance(html, str) or not html.strip():
        raise DocError("Пустой HTML — печатать нечего")
    target = _prepare_output(dst, overwrite, ".pdf")
    _print_html(html, target, browser)
    _verify_pdf(target)
    _log.info("PDF из HTML готов: %s (%d КБ)", target.name, target.stat().st_size // 1024)
    return str(target)


def _load_browser():
    """Единственная точка загрузки core.browser (тесты подменяют её).

    Импорт внутри функции: модуль браузера тянет websockets и Edge, а при
    чтении обычного docx он не нужен. Тесты обязаны быть герметичными, поэтому
    подменяют именно эту функцию, а не import-систему: `from . import browser`
    берёт атрибут пакета core и на подмену sys.modules не реагирует.
    """
    return importlib.import_module(".browser", __package__)


def _print_html(html: str, target: Path, browser) -> None:
    if browser is not None:
        _call_print_to_pdf(browser, html, target)
        return
    try:
        browser_module = _load_browser()
    except Exception as e:
        raise DocError(
            "Нет браузера для печати PDF: модуль core.browser недоступен (%s). "
            "Передайте browser= или установите Edge." % _short(e)
        ) from e
    factory = getattr(browser_module, "Browser", None)
    if factory is None:
        raise DocError("В core.browser нет класса Browser — передайте browser= вручную")
    try:
        own = factory(visible=False)
    except TypeError:
        own = factory()
    except Exception as e:
        raise DocError("Не смогла создать браузер для PDF: %s" % _short(e)) from e
    try:
        start = getattr(own, "start", None)
        if callable(start):
            start()
        _call_print_to_pdf(own, html, target)
    finally:
        close = getattr(own, "close", None)
        if callable(close):
            try:
                close()
            except Exception as e:
                _log.debug("Браузер не закрылся чисто: %s", _short(e))


def _call_print_to_pdf(browser, html: str, target: Path) -> None:
    method = getattr(browser, "print_to_pdf", None)
    if not callable(method):
        raise DocError("У объекта browser нет метода print_to_pdf(html, path)")
    try:
        method(html, str(target))
    except DocError:
        raise
    except Exception as e:
        raise DocError("Браузер не смог напечатать PDF: %s" % _short(e)) from e


def _verify_pdf(target: Path) -> None:
    if not target.exists() or target.stat().st_size == 0:
        raise DocError("Браузер не создал PDF: %s" % target.name)
    with open(target, "rb") as fh:
        if fh.read(5) != b"%PDF-":
            raise DocError("Браузер записал не PDF: %s" % target.name)


def docx_to_html(src: str) -> str:
    """DOCX → HTML (абзацы, заголовки, списки, таблицы) со экранированием."""
    p = _require_input(src, DOCX_EXTS, "документ DOCX")
    doc = _open_docx(p)
    table_cls = _require_module("docx.table", "DOCX").Table
    parts = []
    list_open = False
    for block in _iter_blocks(doc):
        if isinstance(block, table_cls):
            if list_open:
                parts.append("</ul>")
                list_open = False
            rows = []
            for row in block.rows:
                cells = "".join(
                    "<td>%s</td>" % html_module.escape(_clean(cell.text).strip())
                    for cell in row.cells
                )
                rows.append("<tr>%s</tr>" % cells)
            if rows:
                parts.append("<table>%s</table>" % "".join(rows))
            continue
        text = html_module.escape(_clean(block.text).strip())
        kind, level = _classify_paragraph(block)
        if not text:
            continue
        if kind == "list":
            if not list_open:
                parts.append("<ul>")
                list_open = True
            parts.append("<li>%s</li>" % text)
            continue
        if list_open:
            parts.append("</ul>")
            list_open = False
        if kind == "heading":
            tag = "h%d" % max(1, min(level or 1, 6))
            parts.append("<%s>%s</%s>" % (tag, text, tag))
        else:
            parts.append("<p>%s</p>" % text)
    if list_open:
        parts.append("</ul>")
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>%s</title>"
        "<style>body{font-family:Segoe UI,Arial,sans-serif;font-size:12pt;margin:18mm}"
        "table{border-collapse:collapse}td{border:1px solid #999;padding:4px 8px}"
        "h1,h2,h3{page-break-after:avoid}</style></head><body>%s</body></html>"
        % (html_module.escape(p.name), "".join(parts))
    )


def docx_to_pdf(src: str, dst: str, browser=None, html_renderer=None,
                overwrite: bool = False) -> str:
    """DOCX → PDF: свой рендер в HTML и печать через Edge.

    html_renderer — необязательный callable(path) -> html, если нужен свой рендер.
    """
    source = _require_input(src, DOCX_EXTS, "документ DOCX")
    target = _prepare_output(dst, overwrite, ".pdf")
    if html_renderer is not None:
        if not callable(html_renderer):
            raise DocError("html_renderer должен быть вызываемым: path -> html")
        try:
            html = html_renderer(str(source))
        except DocError:
            raise
        except Exception as e:
            raise DocError("Свой рендер DOCX→HTML упал: %s" % _short(e)) from e
    else:
        html = docx_to_html(str(source))
    if not isinstance(html, str) or not html.strip():
        raise DocError("Рендер DOCX→HTML не дал текста")
    _print_html(html, target, browser)
    _verify_pdf(target)
    _log.info("DOCX %s → PDF %s (%d КБ)", source.name, target.name, target.stat().st_size // 1024)
    return str(target)

# ===========================================================================
# Форматирование DOCX и XLSX (task-56)
# ===========================================================================
#
# Владелец: «не могу задать шрифт, кегль, поля, интервал, нумерацию,
# содержание». Здесь слой библиотеки: описание формата (FORMAT_SPEC),
# нормализация с понятными ошибками и применение через python-docx/oxml.
#
# Единицы: поля и отступы — сантиметры, кегль и интервалы — пункты.
# Межстрочный интервал: число <= 10 — множитель (1.5 = полуторный), больше —
# точное значение в pt (18 = «точно 18 пт»). Так одинаково понятно и модели,
# и человеку.

#: Что можно передать в format. Ключ -> объяснение (используется в ошибках).
FORMAT_SPEC = {
    "style": "имя стиля Word (по умолчанию Normal) или \"gost\" — оформить по ГОСТ",
    "font": "шрифт, например Times New Roman",
    "size": "кегль в pt (например 14)",
    "color": "цвет текста RRGGBB (auto — как в Word по умолчанию)",
    "align": "left | center | right | justify",
    "line_spacing": "межстрочный: 1.5 — множитель, 18 — точно 18 pt",
    "first_line_indent": "отступ первой строки в см (например 1.25)",
    "spacing_before": "интервал до абзаца в pt",
    "spacing_after": "интервал после абзаца в pt",
    "margins": "поля {top, right, bottom, left} в см",
    "page_size": "A4 | A3 | A5 | Letter | Legal",
    "orientation": "portrait (книжная) | landscape (альбомная)",
    "page_numbers": "true/false или {align: center, start: 1}",
    "heading_numbering": "true/false или {levels: 3} — автонумерация заголовков",
    "chapter_page_break": "true/false — каждая глава (Heading 1) с новой страницы",
    "toc": "true/false или {depth: 3, title: Содержание} — поле оглавления",
    "toc_depth": "глубина оглавления 1..9",
}

#: Допустимые ключи (для проверки и сообщений об ошибке).
FORMAT_KEYS = frozenset(FORMAT_SPEC)

ALIGN_ALIASES = {
    "left": "left", "center": "center", "centre": "center", "right": "right",
    "justify": "justify", "both": "justify",
    "влево": "left", "по центру": "center", "вправо": "right", "по ширине": "justify",
}

PAGE_SIZES_CM = {
    "a4": (21.0, 29.7),
    "a3": (29.7, 42.0),
    "a5": (14.8, 21.0),
    "letter": (21.59, 27.94),
    "legal": (21.59, 35.56),
}

ORIENTATION_ALIASES = {
    "portrait": "portrait", "landscape": "landscape",
    "книжная": "portrait", "альбомная": "landscape",
}

#: Стили, которым достаётся шрифт/кегль/цвет, чтобы документ выглядел едино.
TEXT_STYLE_NAMES = ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3")
#: Глубина автонумерации заголовков по умолчанию.
HEADING_NUMBERING_LEVELS = 3

#: «Оформить по ГОСТ» одним словом: style="gost" разворачивается в этот набор.
#: Явно переданные поля format перекрывают пресет.
GOST_STYLE_ALIASES = frozenset({"gost", "гост"})
GOST_PRESET = {
    "font": "Times New Roman",
    "size": 14.0,
    "align": "justify",
    "line_spacing": 1.5,
    "first_line_indent": 1.25,
    "spacing_before": 0.0,
    "spacing_after": 0.0,
    "margins": {"top": 3.0, "right": 1.5, "bottom": 2.0, "left": 2.0},
    "page_size": "a4",
    "orientation": "portrait",
    "page_numbers": True,
    "heading_numbering": True,
    "chapter_page_break": True,
}

#: Значения border для ячеек Excel: стили линий openpyxl.
XLSX_BORDER_STYLES = (
    "thin", "medium", "thick", "dashed", "dotted", "double", "hair",
    "mediumDashed", "dashDot", "mediumDashDot", "dashDotDot",
    "mediumDashDotDot", "slantDashDot",
)
XLSX_CELL_KEYS = frozenset({
    "bold", "italic", "size", "font", "color", "fill", "align", "wrap",
    "number_format", "border",
})
XLSX_FORMAT_KEYS = frozenset({
    "cells", "ranges", "widths", "heights", "merge", "freeze", "autofilter",
})
XLSX_ALIGNS = {"left": "left", "center": "center", "right": "right", "justify": "justify"}


class _DocxApi:
    """Всё, что нужно из python-docx, одним ленивым объектом (импорт по требованию)."""

    def __init__(self):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor

        self.WD_ALIGN_PARAGRAPH = WD_ALIGN_PARAGRAPH
        self.OxmlElement = OxmlElement
        self.qn = qn
        self.Cm = Cm
        self.Pt = Pt
        self.RGBColor = RGBColor


_API = None


def _api():
    global _API
    if _API is None:
        _require_module("docx", "DOCX")
        _API = _DocxApi()
    return _API


def _as_number(value, name: str, minimum=None, maximum=None) -> float:
    """Число из format: числа и числовые строки, с понятной ошибкой."""
    if isinstance(value, bool) or value is None:
        raise DocError("%s должен быть числом, а не %r" % (name, value))
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DocError("%s должен быть числом, а не %r" % (name, value)) from None
    if minimum is not None and number < minimum:
        raise DocError("%s не может быть меньше %s" % (name, minimum))
    if maximum is not None and number > maximum:
        raise DocError("%s не может быть больше %s" % (name, maximum))
    return number


def _as_flag(value, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "да", "yes", "on", "1"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "нет", "no", "off", "0", ""):
        return False
    raise DocError("%s должен быть true или false, а не %r" % (name, value))


def _normalize_color(value) -> str:
    if value is None:
        return ""
    text = str(value).strip().lstrip("#").upper()
    if not text or text in ("AUTO", "АВТО"):
        return ""
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if not re.fullmatch(r"[0-9A-F]{6}", text):
        raise DocError("Цвет должен быть вида RRGGBB, а не %r" % (value,))
    return text


def _normalize_align(value) -> str:
    key = str(value or "").strip().lower()
    if key not in ALIGN_ALIASES:
        raise DocError("Выравнивание должно быть одно из: left, center, right, justify")
    return ALIGN_ALIASES[key]


def normalize_format(spec) -> dict:
    """Проверяет format и возвращает нормализованный словарь.

    Неизвестный ключ — DocError со списком допустимых; неверное значение —
    DocError с понятным текстом. None и {} допустимы (ничего не меняем).
    """
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        raise DocError("format должен быть словарём, а не %s" % type(spec).__name__)
    unknown = sorted(set(spec) - FORMAT_KEYS)
    if unknown:
        raise DocError(
            "Неизвестные поля format: %s. Допустимо: %s"
            % (", ".join(unknown), ", ".join(sorted(FORMAT_KEYS)))
        )
    result = {}
    if "style" in spec:
        style = str(spec["style"] or "").strip()
        if not style:
            raise DocError("format.style не может быть пустым")
        result["style"] = style
    if "font" in spec:
        font = str(spec["font"] or "").strip()
        if not font:
            raise DocError("format.font не может быть пустым")
        result["font"] = font
    if "size" in spec:
        result["size"] = _as_number(spec["size"], "format.size", 1, 200)
    if "color" in spec:
        result["color"] = _normalize_color(spec["color"])
    if "align" in spec:
        result["align"] = _normalize_align(spec["align"])
    if "line_spacing" in spec:
        result["line_spacing"] = _as_number(spec["line_spacing"], "format.line_spacing", 0.5, 100)
    if "first_line_indent" in spec:
        result["first_line_indent"] = _as_number(
            spec["first_line_indent"], "format.first_line_indent", -10, 20
        )
    for key in ("spacing_before", "spacing_after"):
        if key in spec:
            result[key] = _as_number(spec[key], "format.%s" % key, 0, 500)
    if "margins" in spec:
        margins = spec["margins"]
        if not isinstance(margins, dict) or not margins:
            raise DocError("format.margins должен быть словарём {top, right, bottom, left} в см")
        unknown_sides = sorted(set(margins) - {"top", "right", "bottom", "left"})
        if unknown_sides:
            raise DocError(
                "Неизвестные поля margins: %s. Допустимо: top, right, bottom, left"
                % ", ".join(unknown_sides)
            )
        result["margins"] = {
            side: _as_number(value, "format.margins.%s" % side, 0, 15)
            for side, value in margins.items()
        }
    if "page_size" in spec:
        size = str(spec["page_size"] or "").strip().lower()
        if size not in PAGE_SIZES_CM:
            raise DocError(
                "Размер бумаги должен быть один из: %s" % ", ".join(sorted(PAGE_SIZES_CM))
            )
        result["page_size"] = size
    if "orientation" in spec:
        orientation = str(spec["orientation"] or "").strip().lower()
        if orientation not in ORIENTATION_ALIASES:
            raise DocError("Ориентация должна быть portrait или landscape")
        result["orientation"] = ORIENTATION_ALIASES[orientation]
    if "page_numbers" in spec:
        value = spec["page_numbers"]
        if isinstance(value, dict):
            align = str(value.get("align", "center") or "").strip().lower()
            align = ALIGN_ALIASES.get(align, "")
            if align not in ("left", "center", "right"):
                raise DocError("Номера страниц выравниваются left, center или right")
            entry = {"align": align}
            if "start" in value:
                entry["start"] = int(_as_number(value["start"], "format.page_numbers.start", 1, 100000))
            result["page_numbers"] = entry
        else:
            result["page_numbers"] = _as_flag(value, "format.page_numbers")
    if "heading_numbering" in spec:
        value = spec["heading_numbering"]
        if isinstance(value, dict):
            levels = int(_as_number(value.get("levels", HEADING_NUMBERING_LEVELS),
                                    "format.heading_numbering.levels", 1, 9))
            result["heading_numbering"] = {"levels": levels}
        else:
            result["heading_numbering"] = _as_flag(value, "format.heading_numbering")
    if "chapter_page_break" in spec:
        result["chapter_page_break"] = _as_flag(spec["chapter_page_break"], "format.chapter_page_break")
    if "toc" in spec:
        value = spec["toc"]
        if isinstance(value, dict):
            depth = int(_as_number(value.get("depth", 3), "format.toc.depth", 1, 9))
            title = str(value.get("title", "Содержание") or "Содержание").strip()
            result["toc"] = {"depth": depth, "title": title}
        else:
            result["toc"] = {"depth": 3, "title": "Содержание"} if _as_flag(value, "format.toc") else False
    if "toc_depth" in spec:
        result["toc_depth"] = int(_as_number(spec["toc_depth"], "format.toc_depth", 1, 9))
    return result


# --- DOCX: стили и абзацы ---------------------------------------------------


def _require_style(doc, name: str):
    try:
        return doc.styles[name]
    except KeyError:
        names = sorted({style.name for style in doc.styles if style.name})
        examples = ", ".join(names[:12])
        raise DocError("В документе нет стиля %r. Есть, например: %s" % (name, examples)) from None


def _style_or_none(doc, name: str):
    try:
        return doc.styles[name]
    except KeyError:
        return None


def _set_style_font(style, name: str, api) -> None:
    """Шрифт стиля: ascii/hAnsi плюс eastAsia/cs, иначе Word берёт другой шрифт."""
    qn = api.qn
    style.font.name = name
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:  # страховка: font.name обычно уже создал
        rfonts = api.OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attribute in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attribute), name)


def _apply_text_props(style, spec: dict, api) -> None:
    if "font" in spec:
        _set_style_font(style, spec["font"], api)
    if "size" in spec:
        style.font.size = api.Pt(spec["size"])
    if "color" in spec:
        color = spec["color"]
        if color:
            style.font.color.rgb = api.RGBColor.from_string(color)
        else:
            style.font.color.rgb = None


def _apply_paragraph_props(style, spec: dict, api) -> None:
    fmt = style.paragraph_format
    if "align" in spec:
        fmt.alignment = {
            "left": api.WD_ALIGN_PARAGRAPH.LEFT,
            "center": api.WD_ALIGN_PARAGRAPH.CENTER,
            "right": api.WD_ALIGN_PARAGRAPH.RIGHT,
            "justify": api.WD_ALIGN_PARAGRAPH.JUSTIFY,
        }[spec["align"]]
    if "line_spacing" in spec:
        value = spec["line_spacing"]
        # <= 10 — это «полтора/двойной», больше — «точно N пунктов».
        fmt.line_spacing = value if value <= 10 else api.Pt(value)
    if "first_line_indent" in spec:
        fmt.first_line_indent = api.Cm(spec["first_line_indent"])
    if "spacing_before" in spec:
        fmt.space_before = api.Pt(spec["spacing_before"])
    if "spacing_after" in spec:
        fmt.space_after = api.Pt(spec["spacing_after"])


def _apply_sections(doc, spec: dict, api) -> None:
    """Поля, размер бумаги и ориентация — для всех разделов документа."""
    margins = spec.get("margins")
    size = spec.get("page_size")
    orientation = spec.get("orientation")
    if not margins and not size and not orientation:
        return
    for section in doc.sections:
        if margins:
            for side, value in margins.items():
                setattr(section, "%s_margin" % side, api.Cm(value))
        if size or orientation:
            base = PAGE_SIZES_CM[size] if size else None
            if base is None:
                current_width = section.page_width.cm if section.page_width else 21.0
                current_height = section.page_height.cm if section.page_height else 29.7
                base = (current_width, current_height)
            width, height = base
            landscape = orientation == "landscape" if orientation else width > height
            if landscape:
                width, height = max(width, height), min(width, height)
            else:
                width, height = min(width, height), max(width, height)
            section.page_width = api.Cm(width)
            section.page_height = api.Cm(height)


def _enable_update_fields(doc, api) -> None:
    """Word пересчитает поля (PAGE/TOC) при открытии."""
    settings = doc.settings.element
    if settings.find(api.qn("w:updateFields")) is not None:
        return
    element = api.OxmlElement("w:updateFields")
    element.set(api.qn("w:val"), "true")
    compat = settings.find(api.qn("w:compat"))
    if compat is not None:
        compat.addprevious(element)  # по схеме updateFields идёт до compat
    else:
        settings.append(element)


def _add_field(doc, paragraph, instruction: str, placeholder: str = "", api=None) -> None:
    """Вставляет поле Word (PAGE, TOC…) в абзац; placeholder — текст до обновления."""
    api = api or _api()
    qn = api.qn
    begin_run = paragraph.add_run()
    begin = api.OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    begin_run._r.append(begin)
    instr_run = paragraph.add_run()
    instr = api.OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " %s " % instruction
    instr_run._r.append(instr)
    sep_run = paragraph.add_run()
    sep = api.OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    sep_run._r.append(sep)
    if placeholder:
        paragraph.add_run(placeholder)
    end_run = paragraph.add_run()
    end = api.OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    end_run._r.append(end)
    _enable_update_fields(doc, api)


def _clear_paragraph(paragraph) -> None:
    for run in list(paragraph.runs):
        run._r.getparent().remove(run._r)


def _apply_page_numbers(doc, value, api) -> None:
    enabled = value is not False
    align = value.get("align", "center") if isinstance(value, dict) else "center"
    start = value.get("start") if isinstance(value, dict) else None
    for section in doc.sections:
        if not enabled:
            for paragraph in section.footer.paragraphs:
                _clear_paragraph(paragraph)
            continue
        footer = section.footer
        paragraph = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        _clear_paragraph(paragraph)
        paragraph.alignment = {
            "left": api.WD_ALIGN_PARAGRAPH.LEFT,
            "center": api.WD_ALIGN_PARAGRAPH.CENTER,
            "right": api.WD_ALIGN_PARAGRAPH.RIGHT,
        }[align]
        _add_field(doc, paragraph, "PAGE", "1", api=api)
        if start:
            _set_page_number_start(section, start, api)


def _set_page_number_start(section, start: int, api) -> None:
    sect_pr = section._sectPr
    pg_num = sect_pr.find(api.qn("w:pgNumType"))
    if pg_num is None:
        pg_num = api.OxmlElement("w:pgNumType")
        sect_pr.append(pg_num)
    pg_num.set(api.qn("w:start"), str(int(start)))


# --- DOCX: автонумерация заголовков ----------------------------------------


def _numbering_root(doc, api):
    try:
        part = doc.part.numbering_part
    except Exception as e:  # документ без numbering.xml (редкий случай)
        raise DocError("В документе нет части нумерации — нумерацию не включить") from e
    return part.element


def _next_numbering_ids(numbering, api) -> tuple:
    abstract_ids = [
        int(element.get(api.qn("w:abstractNumId")) or 0)
        for element in numbering.findall(api.qn("w:abstractNum"))
    ]
    num_ids = [
        int(element.get(api.qn("w:numId")) or 0)
        for element in numbering.findall(api.qn("w:num"))
    ]
    abstract_id = (max(abstract_ids) + 1) if abstract_ids else 0
    num_id = (max(num_ids) + 1) if num_ids else 1
    return abstract_id, num_id


def _multilevel_abstract(api, abstract_id: int, levels: int):
    qn = api.qn
    abstract = api.OxmlElement("w:abstractNum")
    abstract.set(qn("w:abstractNumId"), str(abstract_id))
    multi = api.OxmlElement("w:multiLevelType")
    multi.set(qn("w:val"), "multilevel")
    abstract.append(multi)
    for level in range(levels):
        lvl = api.OxmlElement("w:lvl")
        lvl.set(qn("w:ilvl"), str(level))
        start = api.OxmlElement("w:start")
        start.set(qn("w:val"), "1")
        fmt = api.OxmlElement("w:numFmt")
        fmt.set(qn("w:val"), "decimal")
        text = api.OxmlElement("w:lvlText")
        text.set(qn("w:val"), ".".join("%%%d" % (index + 1) for index in range(level + 1)) + ".")
        justify = api.OxmlElement("w:lvlJc")
        justify.set(qn("w:val"), "left")
        ppr = api.OxmlElement("w:pPr")
        ind = api.OxmlElement("w:ind")
        ind.set(qn("w:left"), "0")
        ind.set(qn("w:firstLine"), "0")
        ppr.append(ind)
        for element in (start, fmt, text, justify, ppr):
            lvl.append(element)
        abstract.append(lvl)
    return abstract


def _heading_num_id(doc, api):
    """Уже включённая нумерация заголовков (numId) или None."""
    style = _style_or_none(doc, "Heading 1")
    if style is None or style.element.pPr is None:
        return None
    numpr = style.element.pPr.find(api.qn("w:numPr"))
    if numpr is None:
        return None
    num_id = numpr.find(api.qn("w:numId"))
    return num_id.get(api.qn("w:val")) if num_id is not None else None


def _set_style_num_pr(style, num_id: str, ilvl: int, api) -> None:
    ppr = style.element.get_or_add_pPr()
    for existing in ppr.findall(api.qn("w:numPr")):
        ppr.remove(existing)
    numpr = api.OxmlElement("w:numPr")
    level = api.OxmlElement("w:ilvl")
    level.set(api.qn("w:val"), str(ilvl))
    ident = api.OxmlElement("w:numId")
    ident.set(api.qn("w:val"), str(num_id))
    numpr.append(level)
    numpr.append(ident)
    ppr.append(numpr)


def ensure_heading_numbering(doc, levels: int = HEADING_NUMBERING_LEVELS) -> str:
    """Включает автоматическую нумерацию заголовков (1..levels) и возвращает numId."""
    api = _api()
    levels = max(1, min(int(levels), 9))
    existing = _heading_num_id(doc, api)
    if existing:
        return str(existing)
    numbering = _numbering_root(doc, api)
    abstract_id, num_id = _next_numbering_ids(numbering, api)
    abstract = _multilevel_abstract(api, abstract_id, levels)
    first_num = numbering.find(api.qn("w:num"))
    if first_num is not None:
        first_num.addprevious(abstract)  # abstractNum идут до num
    else:
        numbering.append(abstract)
    num = api.OxmlElement("w:num")
    num.set(api.qn("w:numId"), str(num_id))
    link = api.OxmlElement("w:abstractNumId")
    link.set(api.qn("w:val"), str(abstract_id))
    num.append(link)
    numbering.append(num)
    for level in range(1, levels + 1):
        style = _style_or_none(doc, "Heading %d" % level)
        if style is not None:
            _set_style_num_pr(style, str(num_id), level - 1, api)
    _log.info("Включена автонумерация заголовков (уровней: %d)", levels)
    return str(num_id)


def _number_paragraph(doc, paragraph, level: int) -> None:
    """Нумерует один заголовок (нумерация включается при необходимости)."""
    api = _api()
    num_id = ensure_heading_numbering(doc, max(level, HEADING_NUMBERING_LEVELS))
    ppr = paragraph._p.get_or_add_pPr()
    for existing in ppr.findall(api.qn("w:numPr")):
        ppr.remove(existing)
    numpr = api.OxmlElement("w:numPr")
    ilvl = api.OxmlElement("w:ilvl")
    ilvl.set(api.qn("w:val"), str(max(0, level - 1)))
    numid = api.OxmlElement("w:numId")
    numid.set(api.qn("w:val"), str(num_id))
    numpr.append(ilvl)
    numpr.append(numid)
    ppr.append(numpr)


# --- DOCX: содержание (поле TOC) -------------------------------------------


def _paragraph_heading_level(paragraph) -> int:
    kind, level = _classify_paragraph(paragraph)
    return level if kind == "heading" else 0


def insert_toc(doc, depth: int = 3, title: str = "Содержание") -> None:
    """Вставляет поле оглавления (Word соберёт его сам по F9/при открытии).

    Место — перед первым заголовком документа (после титульного листа), а если
    заголовков нет — в начало текста.
    """
    api = _api()
    anchor = None
    for paragraph in doc.paragraphs:
        if _paragraph_heading_level(paragraph) > 0:
            anchor = paragraph._p
            break
    if anchor is None:
        body = doc.element.body
        anchor = body[0] if len(body) else None
    title_text = str(title or "").strip()
    title_paragraph = None
    if title_text:
        title_paragraph = doc.add_paragraph(title_text)
        title_paragraph.alignment = api.WD_ALIGN_PARAGRAPH.CENTER
        style = _style_or_none(doc, "TOC Heading")
        if style is not None:
            try:
                title_paragraph.style = style
            except Exception:
                pass
    toc_paragraph = doc.add_paragraph()
    _add_field(
        doc, toc_paragraph, 'TOC \\o "1-%d" \\h \\z \\u' % int(depth),
        "Содержание появится после обновления поля (F9).", api=api,
    )
    for paragraph in (title_paragraph, toc_paragraph):
        if paragraph is None:
            continue
        if anchor is not None:
            anchor.addprevious(paragraph._p)
    _log.info("Добавлено поле содержания (глубина: %d)", depth)


# --- DOCX: сноски -----------------------------------------------------------


FOOTNOTES_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
)


def _make_xml_part(doc, partname: str, element):
    from docx.opc.packuri import PackURI
    from docx.opc.part import XmlPart

    return XmlPart(PackURI(partname), FOOTNOTES_CONTENT_TYPE, element, doc.part.package)


def _empty_footnotes(api):
    """Пустая часть сносок с обязательными разделителями Word (-1 и 0)."""
    root = api.OxmlElement("w:footnotes")
    for note_type, note_id, separator in (
        ("separator", "-1", "w:separator"),
        ("continuationSeparator", "0", "w:continuationSeparator"),
    ):
        note = api.OxmlElement("w:footnote")
        note.set(api.qn("w:type"), note_type)
        note.set(api.qn("w:id"), note_id)
        paragraph = api.OxmlElement("w:p")
        run = api.OxmlElement("w:r")
        run.append(api.OxmlElement(separator))
        paragraph.append(run)
        note.append(paragraph)
        root.append(note)
    return root


def _footnotes_element(doc, api):
    """Элемент части сносок: существующий (в т.ч. «чужой») или новый."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    part = None
    try:
        part = doc.part.part_related_by(RT.FOOTNOTES)
    except Exception:
        part = None
    if part is None:
        element = _empty_footnotes(api)
        new_part = _make_xml_part(doc, "/word/footnotes.xml", element)
        doc.part.relate_to(new_part, RT.FOOTNOTES)
        return element
    element = getattr(part, "element", None)
    if element is not None:
        return element
    # Часть пришла «чёрным ящиком» (python-docx не знает этот тип): разбираем
    # XML и заменяем часть разобранной, иначе сноски не расширить.
    from lxml import etree

    parsed = etree.fromstring(part.blob)
    new_part = _make_xml_part(doc, str(part.partname), parsed)
    for rel_id, relationship in list(doc.part.rels.items()):
        if relationship.reltype == RT.FOOTNOTES:
            doc.part.drop_rel(rel_id)
            break
    doc.part.relate_to(new_part, RT.FOOTNOTES)
    return parsed


def _next_footnote_id(element, api) -> int:
    used = []
    for note in element.findall(api.qn("w:footnote")):
        try:
            used.append(int(note.get(api.qn("w:id"))))
        except (TypeError, ValueError):
            continue
    return max([value for value in used if value >= 1] or [0]) + 1


def _footnote_element(api, footnote_id: int, text: str):
    note = api.OxmlElement("w:footnote")
    note.set(api.qn("w:id"), str(footnote_id))
    paragraph = api.OxmlElement("w:p")
    ppr = api.OxmlElement("w:pPr")
    pstyle = api.OxmlElement("w:pStyle")
    pstyle.set(api.qn("w:val"), "FootnoteText")
    ppr.append(pstyle)
    paragraph.append(ppr)
    marker_run = api.OxmlElement("w:r")
    rpr = api.OxmlElement("w:rPr")
    rstyle = api.OxmlElement("w:rStyle")
    rstyle.set(api.qn("w:val"), "FootnoteReference")
    rpr.append(rstyle)
    marker_run.append(rpr)
    marker_run.append(api.OxmlElement("w:footnoteRef"))
    paragraph.append(marker_run)
    text_run = api.OxmlElement("w:r")
    text_element = api.OxmlElement("w:t")
    text_element.set(api.qn("xml:space"), "preserve")
    text_element.text = " " + _clean(text)
    text_run.append(text_element)
    paragraph.append(text_run)
    note.append(paragraph)
    return note


def add_footnote(doc, paragraph, text: str) -> int:
    """Настоящая сноска Word: надстрочный номер в абзаце + текст в footnotes.xml."""
    api = _api()
    value = str(text or "").strip()
    if not value:
        raise DocError("Пустой текст сноски")
    element = _footnotes_element(doc, api)
    footnote_id = _next_footnote_id(element, api)
    element.append(_footnote_element(api, footnote_id, value))
    run = paragraph.add_run()
    run.font.superscript = True
    reference = api.OxmlElement("w:footnoteReference")
    reference.set(api.qn("w:id"), str(footnote_id))
    run._r.append(reference)
    return footnote_id


# --- DOCX: картинки ---------------------------------------------------------


def _add_image(doc, block, index: int) -> None:
    api = _api()
    raw_path = block.get("path")
    if not raw_path:
        raise DocError("В блоке %d (image) нет поля path" % (index + 1))
    image = _require_input(raw_path, None, "картинку")
    options = {}
    if block.get("width") is not None:
        width_cm = _as_number(block["width"], "ширина картинки", 0.5, 30)
        options["width"] = api.Cm(width_cm)
    try:
        doc.add_picture(str(image), **options)
    except Exception as e:
        raise DocError("Не смогла вставить картинку %s: %s" % (image.name, _short(e))) from e
    caption = block.get("caption")
    if caption is not None and str(caption).strip():
        paragraph = doc.add_paragraph(_clean(str(caption).strip()))
        caption_style = _style_or_none(doc, "Caption")
        if caption_style is not None:
            try:
                paragraph.style = caption_style
            except Exception:
                pass
        paragraph.alignment = api.WD_ALIGN_PARAGRAPH.CENTER


# --- DOCX: применение формата ----------------------------------------------


def _gost_preset(spec: dict):
    """style="gost" → полный набор ГОСТ; явные поля format перекрывают пресет."""
    style = str(spec.get("style") or "").strip().lower()
    if style not in GOST_STYLE_ALIASES:
        return None
    merged = {key: value for key, value in GOST_PRESET.items()}
    for key, value in spec.items():
        if key in ("style", "margins"):
            continue
        merged[key] = value
    if "margins" in spec:
        margins = dict(GOST_PRESET["margins"])
        margins.update(spec["margins"])
        merged["margins"] = margins
    merged["style"] = "Normal"
    return merged


def apply_docx_format(doc, spec):
    """Применяет оформление к объекту Document (шрифт, поля, нумерацию, TOC)."""
    api = _api()
    spec = normalize_format(spec)
    if not spec:
        return doc
    preset = _gost_preset(spec)
    if preset:
        spec = preset
    style_name = spec.get("style", "Normal")
    style = _require_style(doc, style_name)
    text_styles = [style]
    if style_name == "Normal":
        # Шрифт/кегль/цвет — и заголовкам, иначе документ выглядит разнобойно.
        for name in TEXT_STYLE_NAMES:
            if name == "Normal":
                continue
            extra = _style_or_none(doc, name)
            if extra is not None:
                text_styles.append(extra)
    for item in text_styles:
        _apply_text_props(item, spec, api)
    _apply_paragraph_props(style, spec, api)
    _apply_sections(doc, spec, api)
    if "page_numbers" in spec:
        _apply_page_numbers(doc, spec["page_numbers"], api)
    if "heading_numbering" in spec:
        value = spec["heading_numbering"]
        if value:
            levels = value["levels"] if isinstance(value, dict) else HEADING_NUMBERING_LEVELS
            ensure_heading_numbering(doc, levels)
    if "chapter_page_break" in spec:
        heading = _style_or_none(doc, "Heading 1")
        if heading is not None:
            heading.paragraph_format.page_break_before = spec["chapter_page_break"]
    toc = spec.get("toc")
    if toc:
        depth = toc["depth"] if isinstance(toc, dict) else 3
        title = toc["title"] if isinstance(toc, dict) else "Содержание"
        if spec.get("toc_depth"):
            depth = spec["toc_depth"]
        insert_toc(doc, depth=depth, title=title)
    return doc


def format_docx(path: str, spec) -> str:
    """Применяет оформление к готовому .docx на месте; возвращает путь."""
    p = _require_input(path, DOCX_EXTS, "документ DOCX")
    doc = _open_docx(p)
    apply_docx_format(doc, spec)
    _save_atomic(p, doc.save)
    _modernize_docx(p)
    _log.info("Оформление DOCX %s применено", p.name)
    return str(p)


# --- XLSX: оформление -------------------------------------------------------


def _xlsx_imports():
    openpyxl = _require_module("openpyxl", "XLSX")
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    return openpyxl, Alignment, Border, Font, PatternFill, Side


def _xlsx_border_side(Side, style: str, color: str):
    if style not in XLSX_BORDER_STYLES:
        raise DocError(
            "Стиль границы %r неизвестен. Допустимо: %s" % (style, ", ".join(XLSX_BORDER_STYLES))
        )
    return Side(style=style, color=color or "000000")


def _xlsx_border(value, Side):
    if value is True:
        side = Side(style="thin", color="000000")
        return side, side, side, side
    if isinstance(value, str) and value.strip():
        side = _xlsx_border_side(Side, value.strip(), "")
        return side, side, side, side
    if isinstance(value, dict):
        style = str(value.get("style", "thin")).strip()
        color = _normalize_color(value.get("color", ""))
        default_side = _xlsx_border_side(Side, style, color)
        sides = []
        for name in ("top", "bottom", "left", "right"):
            raw = value.get(name)
            if raw is None:
                sides.append(default_side)
            elif isinstance(raw, str):
                sides.append(_xlsx_border_side(Side, raw.strip(), color))
            elif isinstance(raw, dict):
                sides.append(_xlsx_border_side(
                    Side, str(raw.get("style", style)).strip(),
                    _normalize_color(raw.get("color", color)),
                ))
            else:
                raise DocError("Граница %s должна быть строкой или словарём" % name)
        return tuple(sides)
    raise DocError("format.border: ожидаю true, стиль линии или словарь сторон")


def _apply_cell_style(cell, props, styles) -> None:
    _, Alignment, Border, Font, PatternFill, Side = styles
    if not isinstance(props, dict) or not props:
        raise DocError("Оформление ячейки %s должно быть непустым словарём" % cell.coordinate)
    unknown = sorted(set(props) - XLSX_CELL_KEYS)
    if unknown:
        raise DocError(
            "Неизвестные свойства ячейки %s: %s. Допустимо: %s"
            % (cell.coordinate, ", ".join(unknown), ", ".join(sorted(XLSX_CELL_KEYS)))
        )
    font_kwargs = {}
    for key, attribute in (("bold", "bold"), ("italic", "italic")):
        if key in props:
            font_kwargs[attribute] = _as_flag(props[key], "format.%s" % key)
    if "size" in props:
        font_kwargs["size"] = _as_number(props["size"], "format.size", 1, 200)
    if "font" in props:
        name = str(props["font"] or "").strip()
        if not name:
            raise DocError("format.font для ячейки не может быть пустым")
        font_kwargs["name"] = name
    if "color" in props:
        color = _normalize_color(props["color"])
        font_kwargs["color"] = color or "000000"
    if font_kwargs:
        cell.font = Font(**font_kwargs)
    if "fill" in props:
        fill = _normalize_color(props["fill"])
        if not fill:
            raise DocError("format.fill: нужен цвет вида RRGGBB")
        cell.fill = PatternFill(fill_type="solid", start_color=fill, end_color=fill)
    alignment_kwargs = {}
    if "align" in props:
        align = str(props["align"] or "").strip().lower()
        if align not in XLSX_ALIGNS:
            raise DocError("Выравнивание ячейки должно быть: left, center, right, justify")
        alignment_kwargs["horizontal"] = XLSX_ALIGNS[align]
    if "wrap" in props:
        alignment_kwargs["wrap_text"] = _as_flag(props["wrap"], "format.wrap")
    if alignment_kwargs:
        cell.alignment = Alignment(**alignment_kwargs)
    if "number_format" in props:
        number_format = str(props["number_format"] or "").strip()
        if not number_format:
            raise DocError("format.number_format не может быть пустым")
        cell.number_format = number_format
    if "border" in props:
        top, bottom, left, right = _xlsx_border(props["border"], Side)
        cell.border = Border(top=top, bottom=bottom, left=left, right=right)


def _xlsx_target_cells(worksheet, reference: str):
    try:
        cells = worksheet[reference]
    except Exception as e:
        raise DocError("Не поняла адрес %r в таблице: %s" % (reference, _short(e))) from e
    if not isinstance(cells, tuple):
        return [cells]
    result = []
    for row in cells:
        if isinstance(row, tuple):
            result.extend(row)
        else:
            result.append(row)
    return result


def _apply_xlsx_format(worksheet, spec) -> None:
    """Оформление листа: ячейки, диапазоны, ширины, высоты, объединение, фильтры."""
    openpyxl, Alignment, Border, Font, PatternFill, Side = _xlsx_imports()
    styles = (openpyxl, Alignment, Border, Font, PatternFill, Side)
    if not isinstance(spec, dict):
        raise DocError("format таблицы должен быть словарём")
    unknown = sorted(set(spec) - XLSX_FORMAT_KEYS)
    if unknown:
        raise DocError(
            "Неизвестные поля format таблицы: %s. Допустимо: %s"
            % (", ".join(unknown), ", ".join(sorted(XLSX_FORMAT_KEYS)))
        )
    for reference, props in (spec.get("cells") or {}).items():
        for cell in _xlsx_target_cells(worksheet, str(reference).strip().upper()):
            _apply_cell_style(cell, props, styles)
    for reference, props in (spec.get("ranges") or {}).items():
        for cell in _xlsx_target_cells(worksheet, str(reference).strip().upper()):
            _apply_cell_style(cell, props, styles)
    for column, width in (spec.get("widths") or {}).items():
        value = _as_number(width, "ширина колонки", 0.5, 255)
        worksheet.column_dimensions[str(column).strip().upper()].width = value
    for row, height in (spec.get("heights") or {}).items():
        value = _as_number(height, "высота строки", 1, 500)
        try:
            number = int(str(row).strip())
        except ValueError:
            raise DocError("Высота строки: нужен номер строки, а не %r" % (row,)) from None
        worksheet.row_dimensions[number].height = value
    for reference in spec.get("merge") or []:
        try:
            worksheet.merge_cells(str(reference).strip().upper())
        except Exception as e:
            raise DocError("Не смогла объединить %r: %s" % (reference, _short(e))) from e
    freeze = spec.get("freeze")
    if freeze:
        worksheet.freeze_panes = str(freeze).strip().upper()
    autofilter = spec.get("autofilter")
    if autofilter:
        worksheet.auto_filter.ref = str(autofilter).strip().upper()

