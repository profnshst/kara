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

import html as html_module
import importlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import log

_log = log.get("kara.docs")

# Лимиты (заморожены контрактом task-13).
#: Стиль таблиц по умолчанию: аккуратная сетка Word. Если шаблон его не знает,
#: _add_table откатится на «Table Grid».
DEFAULT_TABLE_STYLE = "Light Grid Accent 1"

MAX_TEXT_CHARS = 60000
#: Порог размера файла, который берёмся разбирать. Владелец попросил поднять до
#: 600 МБ: большие сканы и выгрузки встречаются часто, а отказ «файл слишком
#: большой» раздражает сильнее, чем время на разбор. Помним, что docx/xlsx
#: читаются в память целиком — для них реальным ограничителем становится ОЗУ.
MAX_FILE_BYTES = 600 * 1024 * 1024
# Сколько страниц PDF разбираем при чтении: скан на 3000 страниц не должен
# занимать поток модели на минуты.
MAX_PDF_PAGES = 300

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


def _clip(text: str) -> str:
    """Обрезка до MAX_TEXT_CHARS с честной пометкой в конце."""
    if len(text) <= MAX_TEXT_CHARS:
        return text
    note = "\n\n[показаны первые символы: %d из %d]" % (MAX_TEXT_CHARS, len(text))
    keep = max(0, MAX_TEXT_CHARS - len(note))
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
        return "В PDF нет текстового слоя (возможно, это скан — нужен OCR)."
    text = "\n\n".join(chunks)
    if total > MAX_PDF_PAGES:
        text += "\n\n[прочитаны первые %d страниц из %d]" % (MAX_PDF_PAGES, total)
    return text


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
        paragraph = doc.add_heading("", level=_block_level(block, index))
        _add_runs(paragraph, _block_text(block, index))
    elif kind == "paragraph":
        _add_runs(doc.add_paragraph(), _block_text(block, index))
    elif kind == "list":
        items = block.get("items")
        if not isinstance(items, (list, tuple)):
            raise DocError("В блоке %d (список) нет списка items" % (index + 1))
        for item in items:
            _add_runs(doc.add_paragraph(style="List Bullet"), str(item))
    elif kind == "table":
        _add_table(doc, _block_rows(block, index))
    else:
        raise DocError(
            "Неизвестный тип блока: %r (позиция %d). Допустимо: heading, paragraph, list, table"
            % (block.get("type"), index + 1)
        )


def create_docx(path: str, title: str, blocks: list, overwrite: bool = False) -> str:
    """Новый .docx: заголовок и блоки (heading/paragraph/list/table)."""
    docx = _require_module("docx", "DOCX")
    target = _prepare_output(path, overwrite, ".docx")
    doc = docx.Document()
    if title is not None and str(title).strip():
        doc.add_heading(_clean(title).strip(), level=0)
    for index, block in enumerate(_blocks_list(blocks)):
        _add_block(doc, block, index)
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
    else:
        raise DocError(
            "Неизвестная правка: %r (позиция %d). Допустимо: replace, append_paragraph, "
            "append_heading, append_table, set_core_property" % (edit.get("op"), index + 1)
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
    """Текст листов xlsx: значения и формулы (формулы — как записаны)."""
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
        bounds = None
        if cell_range is not None:
            bounds = _range_bounds(cell_range)
        parts = []
        for name in targets:
            worksheet = book[name]
            parts.append("Лист: %s" % name)
            row_iter = _sheet_rows(worksheet, bounds)
            for row in row_iter:
                cells = [_cell_text(value) for value in row]
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    parts.append("\t".join(cells))
        return _clip("\n".join(parts).strip())
    finally:
        try:
            book.close()
        except Exception:
            pass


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


def xlsx_write(path: str, sheet: str, cells: dict) -> str:
    """Записывает ячейки в лист xlsx; файл создаётся, если его нет.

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
