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

#: Титульный лист: (текст, выравнивание, полужирный). Пустой текст — отступ.
TITLE_PAGE_LINES = (
    ("", "center", False),
    ("НАИМЕНОВАНИЕ ОРГАНИЗАЦИИ", "center", True),
    ("", "center", False),
    ("", "center", False),
    ("", "center", False),
    ("ОТЧЁТ", "center", True),
    ("", "center", False),
    ("на тему: «ТЕМА ДОКУМЕНТА»", "center", False),
    ("", "center", False),
    ("", "center", False),
    ("", "center", False),
    ("Выполнил: Фамилия И.О.", "right", False),
    ("", "center", False),
    ("", "center", False),
    ("", "center", False),
    ("Москва", "center", False),
    ("2026", "center", False),
)


def template_path() -> Path:
    """Путь к файлу ГОСТ-шаблона в каталоге данных (может ещё не существовать)."""
    return Path(paths.DATA_DIR) / TEMPLATE_DIR_NAME / TEMPLATE_FILE_NAME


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


def _add_title_page(doc) -> None:
    for text, align, bold in TITLE_PAGE_LINES:
        _add_title_paragraph(doc, text, align, bold)
    doc.add_page_break()


def build_gost_template():
    """Собирает ГОСТ-шаблон и возвращает объект Document (не сохраняет)."""
    docx = docs._require_module("docx", "DOCX")
    doc = docx.Document()
    _setup_page(doc)
    _setup_body_style(doc)
    _setup_headings(doc)
    docs.ensure_heading_numbering(doc, HEADING_LEVELS)
    _setup_footer(doc)
    _add_title_page(doc)
    docs._log.info("ГОСТ-шаблон собран (A4, %s %d pt)", BODY_FONT, BODY_SIZE_PT)
    return doc


def ensure_template() -> Path:
    """Путь к ГОСТ-шаблону; при отсутствии файла — собирает и сохраняет его.

    Если владелец заменил `gost.docx` своим файлом в Word, он используется как
    есть: перестраиваем только отсутствующий файл.
    """
    target = template_path()
    try:
        if target.exists() and target.stat().st_size > 0:
            return target
    except OSError:
        pass
    doc = build_gost_template()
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
    _log.info("ГОСТ-шаблон создан: %s", target)
    return target
