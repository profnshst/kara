"""ГОСТ-шаблон документа Word для Кары.

Зачем: владелец просил, чтобы Кара умела оформлять документы «как положено» —
A4, поля 3/1,5/2/2 см, Times New Roman 14 pt, полуторный интервал, отступ
первой строки 1,25 см, нумерованные заголовки, номера страниц, титульный лист.
Word и COM здесь не нужны: шаблон собирается python-docx и XML (oxml) один раз
и кэшируется в каталоге данных.

Кэш важен и по-человечески: файл `gost.docx` можно открыть в Word, поправить
под свою организацию и сохранить — дальше Кара берёт его как есть, ничего не
перестраивая. Если файла нет, он создаётся при первом обращении.

Состав шаблона:
* страница A4, поля сверху 3 см, справа 1,5 см, снизу 2 см, слева 2 см;
* стиль Normal: Times New Roman 14 pt, интервал 1,5, красная строка 1,25 см,
  выравнивание по ширине, интервалы до/после абзаца 0;
* заголовки 1–3 уровней: Times New Roman полужирный, без красной строки,
  с автоматической нумерацией (w:numPr → numbering.xml, формат «1», «1.1»,
  «1.1.1»), «держаться вместе» и «не отрывать от следующего»;
* нижний колонтитул с номером страницы (поле PAGE, по центру);
* отдельный титульный лист без номера страницы (Word: different first page).

Никаких новых зависимостей — только python-docx, который уже в поставке.
"""

import os
import re
from pathlib import Path

from . import docs, log, paths

_log = log.get("kara.gost")

#: Размер бумаги и поля по ГОСТ 7.32 (см).
PAGE_WIDTH_CM = 21.0
PAGE_HEIGHT_CM = 29.7
MARGIN_TOP_CM = 3.0
MARGIN_RIGHT_CM = 1.5
MARGIN_BOTTOM_CM = 2.0
MARGIN_LEFT_CM = 2.0

#: Основной текст (стиль Normal).
BODY_FONT = "Times New Roman"
BODY_SIZE_PT = 14
LINE_SPACING = 1.5
FIRST_LINE_INDENT_CM = 1.25

#: Заголовки: уровни и размер шрифта.
HEADING_LEVELS = 3
HEADING_SIZE_PT = 14

#: Где лежит кэш шаблона (в каталоге данных пользователя).
TEMPLATE_DIR_NAME = "templates"
TEMPLATE_FILE_NAME = "gost.docx"
#: Отдельные файлы кэша для вариантов без заглушек: gost.docx владельца не
#: трогаем никогда.
TEMPLATE_EMPTY_FILE_NAME = "gost-empty.docx"
TEMPLATE_NO_TITLE_FILE_NAME = "gost-no-title.docx"
TEMPLATE_FILLED_PREFIX = "gost-"

#: Поля титульного листа и их значения-заглушки (только для режима
#: "placeholders"; в остальных режимах незаданные поля остаются пустыми).
TITLE_FIELDS = ("organization", "kind", "topic", "author", "city", "year")
TITLE_PLACEHOLDERS = {
    "organization": "НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ",
    "kind": "ОТЧЁТ",
    "topic": "ТЕМА ДОКУМЕНТА",
    "author": "Фамилия И.О.",
    "city": "Москва",
    "year": "2026",
}

#: Режимы титульного листа.
TITLE_PAGE_PLACEHOLDERS = "placeholders"
TITLE_PAGE_EMPTY = "empty"
TITLE_PAGE_NONE = "none"
TITLE_PAGE_MODES = (TITLE_PAGE_PLACEHOLDERS, TITLE_PAGE_EMPTY, TITLE_PAGE_NONE)


def title_lines(fields=None, placeholders: bool = False) -> list:
    """Строки титульного листа по полям: [(текст, выравнивание, полужирный)].

    Незаданные поля остаются пустыми строками — никакого выдуманного текста.
    ``placeholders=True`` подставляет значения-заглушки (старое поведение).
    """
    data = dict(TITLE_PLACEHOLDERS if placeholders else {})
    for key, value in (fields or {}).items():
        if key not in TITLE_FIELDS:
            continue
        text = " ".join(str(value or "").split())
        if text:
            data[key] = text
    organization = data.get("organization", "")
    kind = data.get("kind", "")
    topic = data.get("topic", "")
    author = data.get("author", "")
    city = data.get("city", "")
    year = data.get("year", "")
    blank = ("", "center", False)
    lines = [blank]
    lines.append((organization, "center", True))
    lines.extend([blank, blank, blank])
    lines.append((kind, "center", True))
    lines.append(blank)
    lines.append(("на тему: «%s»" % topic if topic else "", "center", False))
    lines.extend([blank, blank, blank])
    lines.append(("Выполнил: %s" % author if author else "", "right", False))
    lines.extend([blank, blank, blank])
    lines.append((city, "center", False))
    lines.append((year, "center", False))
    return lines


#: Титульный лист с заглушками (прежнее поведение; по нему же строятся тесты).
TITLE_PAGE_LINES = tuple(title_lines(placeholders=True))


def template_path(title_page: str = TITLE_PAGE_PLACEHOLDERS, fields=None) -> Path:
    """Путь к файлу шаблона нужного варианта (может ещё не существовать).

    * ``placeholders`` — `gost.docx` (его может заменить владелец);
    * ``empty`` — `gost-empty.docx` (титул есть, текста нет);
    * ``none`` — `gost-no-title.docx` (без титульного листа);
    * заполненный титул — `gost-<хеш полей>.docx`, чтобы не пересобирать зря.
    """
    base = Path(paths.DATA_DIR) / TEMPLATE_DIR_NAME
    mode = _title_mode(title_page, fields)
    if mode == TITLE_PAGE_NONE:
        return base / TEMPLATE_NO_TITLE_FILE_NAME
    if mode == TITLE_PAGE_EMPTY:
        return base / TEMPLATE_EMPTY_FILE_NAME
    if mode == "filled":
        import hashlib
        import json

        payload = json.dumps(
            {key: fields[key] for key in sorted(fields or {})}, ensure_ascii=False, sort_keys=True
        )
        digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:10]
        return base / ("%s%s.docx" % (TEMPLATE_FILLED_PREFIX, digest))
    return base / TEMPLATE_FILE_NAME


#: Сколько файлов кэша «заполненного» титула держим. Каждый новый набор полей
#: (организация, тема, исполнитель, город, год) даёт свой gost-<хеш>.docx, и без
#: уборки они копились навсегда (находка 27.11.2026).
TEMPLATE_CACHE_KEEP = 5
#: Имя файла кэша: gost-<10 шестнадцатеричных знаков>.docx. Именно шестнадцать:
#: gost-empty.docx и gost-no-title.docx тоже начинаются с «gost-», но это НЕ
#: кэш — их не удаляем никогда.
_FILLED_CACHE_RE = re.compile(
    r"^%s[0-9a-f]{10}\.docx$" % re.escape(TEMPLATE_FILLED_PREFIX)
)


def filled_cache_files() -> list:
    """Файлы кэша заполненного титула (только наши gost-<хеш>.docx)."""
    base = Path(paths.DATA_DIR) / TEMPLATE_DIR_NAME
    try:
        items = [item for item in base.iterdir() if _FILLED_CACHE_RE.match(item.name)]
    except OSError:
        return []
    result = []
    for item in items:
        try:
            if item.is_file():
                result.append(item)
        except OSError:
            continue
    return result


def prune_filled_cache(keep: int = TEMPLATE_CACHE_KEEP, protected=None) -> int:
    """Убирает старые файлы кэша заполненного титула, оставляя `keep` свежих.

    Трогаем ТОЛЬКО кэш: `gost.docx` владельца (его можно заменить своим),
    `gost-empty.docx` и `gost-no-title.docx` не удаляются никогда.
    ``protected`` — файл, который как раз создаётся: его не трогаем, даже если
    время изменения у него почему-то оказалось старым. Возвращает число
    удалённых файлов.
    """
    try:
        keep = max(1, int(keep))
    except (TypeError, ValueError):
        keep = TEMPLATE_CACHE_KEEP
    current = Path(protected) if protected is not None else None
    files = filled_cache_files()
    allowed = keep - (1 if current is not None and current in files else 0)
    candidates = [item for item in files if item != current]
    extra = len(candidates) - max(0, allowed)
    if extra <= 0:
        return 0

    def changed_at(item):
        try:
            return item.stat().st_mtime
        except OSError:
            return 0.0

    removed = 0
    for item in sorted(candidates, key=changed_at)[:extra]:
        try:
            item.unlink()
            removed += 1
        except OSError:
            continue
    if removed:
        _log.info("Кэш ГОСТ-шаблонов: убрано старых файлов — %d", removed)
    return removed


def _title_mode(title_page, fields=None) -> str:
    """Режим титула: placeholders | empty | none | filled (когда есть поля)."""
    if fields and {key: value for key, value in fields.items() if str(value or "").strip()}:
        return "filled"
    value = title_page
    if value is None or value is True:
        return TITLE_PAGE_PLACEHOLDERS
    if value is False:
        return TITLE_PAGE_NONE
    text = str(value).strip().lower()
    if text in TITLE_PAGE_MODES:
        return text
    if text in ("нет", "без", "без титула", "без титульного листа"):
        return TITLE_PAGE_NONE
    if text in ("пустой", "пустым", "пусто"):
        return TITLE_PAGE_EMPTY
    if text in ("заглушки", "примерный"):
        return TITLE_PAGE_PLACEHOLDERS
    raise docs.DocError(
        "Титульный лист бывает placeholders (заглушки), empty (пустой) или none (без него), "
        "а не %r" % (title_page,)
    )


def _add_title_paragraph(doc, text: str, align: str, bold: bool) -> None:
    """Строка титульного листа: без красной строки, заданное выравнивание."""
    api = docs._api()
    paragraph = doc.add_paragraph()
    if text:
        run = paragraph.add_run(text)
        run.bold = bold
    paragraph.alignment = {
        "left": api.WD_ALIGN_PARAGRAPH.LEFT,
        "center": api.WD_ALIGN_PARAGRAPH.CENTER,
        "right": api.WD_ALIGN_PARAGRAPH.RIGHT,
    }[align]
    fmt = paragraph.paragraph_format
    fmt.first_line_indent = api.Cm(0)
    fmt.space_before = api.Pt(0)
    fmt.space_after = api.Pt(0)


def _setup_page(doc) -> None:
    api = docs._api()
    for section in doc.sections:
        section.page_width = api.Cm(PAGE_WIDTH_CM)
        section.page_height = api.Cm(PAGE_HEIGHT_CM)
        section.top_margin = api.Cm(MARGIN_TOP_CM)
        section.right_margin = api.Cm(MARGIN_RIGHT_CM)
        section.bottom_margin = api.Cm(MARGIN_BOTTOM_CM)
        section.left_margin = api.Cm(MARGIN_LEFT_CM)
        # Титульный лист без колонтитула: Word умеет «особый первый лист».
        section.different_first_page_header_footer = True


def _setup_body_style(doc) -> None:
    api = docs._api()
    normal = docs._require_style(doc, "Normal")
    docs._set_style_font(normal, BODY_FONT, api)
    normal.font.size = api.Pt(BODY_SIZE_PT)
    fmt = normal.paragraph_format
    fmt.line_spacing = LINE_SPACING
    fmt.first_line_indent = api.Cm(FIRST_LINE_INDENT_CM)
    fmt.alignment = api.WD_ALIGN_PARAGRAPH.JUSTIFY
    fmt.space_before = api.Pt(0)
    fmt.space_after = api.Pt(0)


def _setup_headings(doc) -> None:
    """Заголовки 1–3: TNR полужирный 14, без красной строки, нумерация — позже."""
    api = docs._api()
    for level in range(1, HEADING_LEVELS + 1):
        style = docs._style_or_none(doc, "Heading %d" % level)
        if style is None:
            continue
        docs._set_style_font(style, BODY_FONT, api)
        style.font.size = api.Pt(HEADING_SIZE_PT)
        style.font.bold = True
        style.font.color.rgb = api.RGBColor.from_string("000000")
        fmt = style.paragraph_format
        fmt.first_line_indent = api.Cm(0)
        fmt.line_spacing = LINE_SPACING
        fmt.space_before = api.Pt(12 if level == 1 else 6)
        fmt.space_after = api.Pt(6)
        fmt.keep_with_next = True
        fmt.alignment = (
            api.WD_ALIGN_PARAGRAPH.CENTER if level == 1 else api.WD_ALIGN_PARAGRAPH.LEFT
        )


def _setup_footer(doc) -> None:
    """Номер страницы в нижнем колонтитуле (поле PAGE), по центру."""
    api = docs._api()
    for section in doc.sections:
        footer = section.footer
        paragraph = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        docs._clear_paragraph(paragraph)
        paragraph.alignment = api.WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.first_line_indent = api.Cm(0)
        docs._add_field(doc, paragraph, "PAGE", "1", api=api)


def _add_title_page(doc, lines) -> None:
    for text, align, bold in lines:
        _add_title_paragraph(doc, text, align, bold)
    doc.add_page_break()


def build_gost_template(title_page: str = TITLE_PAGE_PLACEHOLDERS, fields=None):
    """Собирает ГОСТ-шаблон и возвращает объект Document (не сохраняет).

    ``title_page``:
    * ``placeholders`` — титул с заглушками (прежнее поведение, тесты его ждут);
    * ``empty`` — титульный лист есть, но без текста (владелец впишет сам);
    * ``none`` — документа без титульного листа (и без разрыва после него).
    ``fields`` — данные титула (organization, kind, topic, author, city, year);
    незаданные поля остаются пустыми — выдуманного текста не бывает.
    """
    mode = _title_mode(title_page, fields)
    docx = docs._require_module("docx", "DOCX")
    doc = docx.Document()
    _setup_page(doc)
    _setup_body_style(doc)
    _setup_headings(doc)
    docs.ensure_heading_numbering(doc, HEADING_LEVELS)
    _setup_footer(doc)
    if mode != TITLE_PAGE_NONE:
        if mode == "filled":
            lines = title_lines(fields, placeholders=False)
        elif mode == TITLE_PAGE_EMPTY:
            lines = [("", "center", False)] * len(TITLE_PAGE_LINES)
        else:
            lines = TITLE_PAGE_LINES
        _add_title_page(doc, lines)
    docs._log.info(
        "ГОСТ-шаблон собран (A4, %s %d pt, титул: %s)", BODY_FONT, BODY_SIZE_PT, mode
    )
    return doc


def ensure_template(title_page: str = TITLE_PAGE_PLACEHOLDERS, fields=None) -> Path:
    """Путь к ГОСТ-шаблону; при отсутствии файла — собирает и сохраняет его.

    Кэш раздельный: `gost.docx` (заглушки; файл владельца используется как есть
    и НИКОГДА не перезаписывается), `gost-empty.docx`, `gost-no-title.docx` и
    `gost-<хеш полей>.docx` для заполненного титула.
    """
    mode = _title_mode(title_page, fields)
    target = template_path(title_page, fields)
    try:
        if target.exists() and target.stat().st_size > 0:
            return target
    except OSError:
        pass
    doc = build_gost_template(title_page, fields)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise docs.DocError(
            "Не смогла создать каталог шаблонов: %s" % docs._short(e)
        ) from e
    temp = target.with_name(target.name + ".kara-tmp")
    try:
        doc.save(str(temp))
        os.replace(temp, target)
    except Exception as e:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise docs.DocError("Не смогла сохранить ГОСТ-шаблон: %s" % docs._short(e)) from e
    docs._modernize_docx(target)
    if mode == "filled":
        # Кэш заполненного титула копится файлом на каждый набор полей —
        # держим только последние TEMPLATE_CACHE_KEEP.
        prune_filled_cache(protected=target)
    _log.info("ГОСТ-шаблон создан: %s (титул: %s)", target, mode)
    return target
