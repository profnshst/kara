"""Ядро Кары: запуск, горячие клавиши, голосовой и текстовый диалог.

Правила этого модуля:
* ни одного print с ответом модели, буфером или текстом пользователя —
  только log.* и log.content();
* любой ход (голос, чат, буфер, напоминание) обязан вернуть аватар в idle,
  даже если edge-tts, микрофон или модель упали;
* выход — штатный: микрофон, история, мост и окно закрываются по порядку.
"""

import asyncio
import atexit
import base64
import faulthandler
import contextlib
import functools
import html
import shutil
import threading
import uuid
from pathlib import Path
import os
import re
import signal
import sys
import time

import keyboard
from .version import VERSION

from . import audio, clock, log, paths, sources, soul, speech
from . import executors
from .apikey import prompt_and_apply, read_key
from .bridge import Bridge
from .chatcontent import build_attachments
from .config import (
    welcome_text,
    resolve_language,
    BRIDGE_HOST,
    BRIDGE_PORT,
    DEFAULTS,
    HIDE_HOTKEY,
    TTS_VOICE,
    VISION_FRAGMENT_MAX_ZOOM,
    VISION_FRAGMENT_SMALL_WIDTH,
    VISION_JPEG_QUALITY,
    VISION_MAX_WIDTH,
    VISION_SHOT_STALE_S,
    VISION_TTL,
    WELCOME_TEXT,
    WHISPER_COMPUTE,
    WHISPER_DEVICE,
    WHISPER_MODEL,
    apply_settings,
    load_settings,
    save_settings,
)
from .llm import Llm
from .mic import Mic, remove as remove_wav
from .mousehook import MousePtt
from . import stt as stt_mod
from .stt import Stt
from .tray import start_tray
from .tts import Tts, remove as remove_mp3, speakable
from .vision import (
    SCREEN_TITLE,
    capture,
    capture_region,
    clipboard_files,
    clipboard_text,
    grab_clipboard,
    image_to_screen,
)
from .webread import fetch_text, find_urls

_log = log.get("kara.main")

# Нажатие короче — дребезг клавиши, ещё короче MIN_HOLD — «слишком коротко».
PTT_DEBOUNCE = 0.04
MIN_HOLD = 0.25
# Лимит запроса к модели и всего хода целиком (модель + озвучка + проигрывание).
#: Сколько ждём ответ модели за ход. Было 75 с — меньше, чем бюджет хода
#: (900/1800 с) и меньше суммы инструментов внутри ask (офисный вызов ~20 с,
#: прогон Harness — минуты): аудит 05.12.2026. Держим на уровне бюджета хода:
#: висящий ход всё равно снимается TURN_TIMEOUT и кнопкой «стоп».
LLM_TIMEOUT = 1800.0
#: Потолок одного хода. 150 с не хватало на многошаговые задачи (разбор
#: 03.12.2026), но потолок обязателен: без него зависший ход не кончается.
TURN_TIMEOUT = 900.0

# Сколько ссылок и текста принимаем от инструмента показа (защита от простыней).
SHOW_MAX_LINKS = 3
SHOW_MAX_TEXT = 4000
SHOW_MAX_TITLE = 120
# Потолок для ПОДРОБНОСТЕЙ, которые speak() отправляет в окно, когда фильтр речи
# что-то вырезал. Смысл правки «технический вывод не читается вслух» — подробности
# должны быть видны целиком, поэтому здесь 20000 символов (было общее 4000).
# Отдельная константа, потому что SHOW_MAX_TEXT ограничивает ещё и инструмент
# показа от модели: у него своя защита от простыней и свой тест на 4000.
# Окно рисует сообщение целиком, а предел моста (websockets, 1 МиБ на кадр) на
# два порядка выше — ниже 20000 потолков нет.
DETAILS_MAX_TEXT = 20000
# След источников: как называть виды источников в окне «Откуда это взято».
SOURCE_KIND_TITLES = {
    "search": "Поиск",
    "browser": "Открытая страница",
    "page": "Страница из сообщения",
    "file": "Прочитанный файл",
}
# Тот же адрес, что ищет find_urls, но без учёта регистра: «HTTPS://выдумка.example»
# фильтр неподтверждённых адресов иначе не видел и пропускал в окно (нашла
# независимая проверка 23.11.2026).
URL_ANY_CASE_RE = re.compile(r"https?://[^\s<>\"'\]]+", re.IGNORECASE)
# Липсинк при потоковой озвучке: слова уходят в окно порциями. Порция — 3 новых
# слова или ~1 секунда уже отданного звука, что раньше: окно знает слова примерно
# на секунду вперёд (глаза не отстают от губ), а по мосту порция — 80–120 байт,
# то есть на фразу в 14 слов выходит 4–5 сообщений вместо одного неполного.
STREAM_WORDS_PER_MESSAGE = 3
STREAM_WORDS_SECONDS = 1.0
# Сколько ждать после первой отдачи звука, прежде чем сообщить окну положение в
# аудио: рабочему потоку нужно открыть поток устройства, иначе задержка ещё
# неизвестна и метка липсинка выйдет нулевой (живая проверка 09.11.2026 —
# первая метка 0.0 вместо −0,18, губы уходили вперёд на всю задержку).
FIRST_AUDIO_SETTLE = 0.05
# Что сказать пользователю, если ответ модели состоял ТОЛЬКО из разметки вызова
# инструмента: показать сырую разметку нельзя, а молчать — значит «Кара онемела».
TOOL_MARKUP_REPLY = "Не получилось выполнить — попробую иначе"
# Что сказать, если от ответа после всей чистки не осталось ни знака. Пустая
# строка уходит в окно и в голос молчанием — это выглядит как «Кара зависла»
# (живой случай 17.11.2026: 62 пустых ответа, 60 — сразу после переспроса).
EMPTY_ANSWER_REPLY = "Не смогла ответить — повтори, пожалуйста."
EMPTY_ANSWER_REPLY_EN = "I could not answer — please repeat."
# Сколько ждём ответа на «записать файл?» / «отправить форму?» в окне.
# Владелец выбрал вариант «спрашивать перед записью и отправкой»: без ответа
# считаем отказом, а не действуем наугад.
CONFIRM_TIMEOUT = 60.0
#: Уборка памяти: когда её запускать. Порог по объёму файла и период между
#: уборками — чтобы модель не переписывала память на каждом ходу.
MEMORY_COMPACT_MIN_BYTES = 8_000
MEMORY_COMPACT_EVERY = 12 * 3600.0

# Что видит человек, если ключа API нет. Раньше в чат уходило сухое «Что-то
# пошло не так: API-ключ не настроен» — понятно, что ключ нужен, но не понятно,
# что делать (нашлось на репетиции «новой машины»: это первое, что видит
# владелец на чистой системе).
NO_API_KEY_HINT = (
    "Ключ API не настроен — откройте «Настройки…» в трее и нажмите «API-ключ…» "
    "(или введите ключ в открывшемся окне)"
)


def chat_error_text(exc) -> str:
    """Текст ошибки хода в чате: без технических деталей, с понятной подсказкой.

    Отсутствие ключа — самая частая ошибка на новой машине, поэтому она
    получает отдельный текст: что именно сделать. Остальные ошибки остаются
    коротким «Что-то пошло не так: …» без трейсбеков.
    """
    text = str(exc).strip()
    low = text.lower()
    if "ключ" in low and "настроен" in low:
        return NO_API_KEY_HINT
    return "Что-то пошло не так: %s" % (text or "неизвестная ошибка")

# --- проверка говорящего (core/voice_id.py) --------------------------------
#: Сколько записей нужно, чтобы запомнить голос, и сколько ждём все три.
VOICE_ENROLL_SAMPLES = 3
VOICE_ENROLL_TIMEOUT = 90.0
#: Минимальная длина записи для профиля. Модуль берёт от 1.0 с, но из короткой
#: фразы отпечаток выходит шумным: живая приёмка владельца дала свои же фразы со
#: сходством около 0.45 — профиль, собранный из коротких записей, узнаёт хуже.
#: Поэтому короткую фразу просим повторить, а не считаем её образцом.
VOICE_ENROLL_MIN_SECONDS = 2.0
#: Проверка голоса идёт ДО распознавания речи, в горячем пути диалога. Движок
#: держит модель загруженной (~0.14 с на отпечаток), но ответ ждать дольше
#: секунды нельзя: лучше «не знаю», чем молчание.
VOICE_ID_TIMEOUT = 0.9
#: Подсказки при записи голоса: между подходами говорим и пишем в окно.
VOICE_ENROLL_PHRASES = (
    "Записываю голос: скажи первую фразу, три-пять секунд, и отпусти %s.",
    "Хорошо. Теперь вторая фраза — три-пять секунд, и отпусти %s.",
    "И последняя, третья фраза — три-пять секунд, и отпусти %s.",
)
VOICE_REFUSAL = "Это не голос хозяина — не выполняю."
#: Общий предел распознавания в ходе микрофона: страховка от зависшей сборки
#: модели. Сам предел распознавания живёт в core/stt.py (TRANSCRIBE_TIMEOUT,
#: 25 с) — здесь чуть больше, чтобы stt.py успел сказать своё «долго думаю».
STT_TURN_TIMEOUT = 30.0

#: Папка по умолчанию для созданных Карой документов (выбор владельца).
SAVE_DIR_NAME = "Кара"
#: Имя файла для проверки записи в рабочей папке. Имя случайное, файл создаётся и
#: сразу удаляется — в проверяемой папке и только он (память Кары и чужие файлы
#: не трогаем).
WORKDIR_PROBE_PREFIX = ".kara-write-check-"
#: Сколько ждём подтверждения от окна, что блок действительно показан. Больше
#: нельзя: показ идёт внутри хода, а речь не должна зависать (жалоба владельца
#: 13.11.2026: «сказала, что показала, а окна не было»).
CHAT_SHOWN_TIMEOUT = 2.5
#: Сколько ждём ПОЯВЛЕНИЯ окна перед отправкой показа. bridge.send молча роняет
#: блок при нуле клиентов: окно ещё поднимается — и без этого ожидания Kara
#: сказала бы «окно не ответило», хотя правда «окна ещё нет».
SHOW_CLIENT_WAIT = 3.0
#: Сколько текста страницы отдаём модели из браузера.
BROWSER_TEXT_CHARS = 9000
#: Сколько фактов памяти отдаём модели списком. Память держит 400 фактов, но
#: вываливать их все в промпт нельзя — показываем первые 100 и честно говорим,
#: что список обрезан (иначе модель считает, что помнит только это).
MEMORY_LIST_LIMIT = 100
#: Какие расширения считаем таблицами Excel и документами Word.
XLSX_EXTS = {".xlsx", ".xlsm"}
DOCX_EXTS = {".docx"}
CREATE_EXTS = {".docx", ".pdf"}
# Адрес показываем только с http/https — остальные схемы отбрасываем.
URL_OK_RE = re.compile(r"^https?://[^\s<>\"']+$", re.I)
URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"')\]]+")

LOOK_SCREEN_RE = re.compile(
    r"(посмотр\w*|взглян\w*|глян\w*|смотри)\s*(на\s+|во\s+)?(экран|монитор)\w*"
    r"|что\s+(?:у\s+меня\s+)?(?:сейчас\s+)?на\s+экране"
    # Живые формулировки владельца: «посмотри что у меня на экране», «взгляни,
    # что там на мониторе» — между просьбой и словом «экран» есть другие слова.
    r"|(посмотр\w*|взглян\w*|глян\w*|смотр\w*)[^.!?]{0,25}(экран|монитор)\w*",
    re.IGNORECASE,
)
F_SCANS = {
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
}

_kara_ref = None


def _human_size(size: int) -> str:
    """Человеческий размер файла для заметок в окне."""
    if size >= 1024 * 1024:
        return "%.1f МБ" % (size / (1024 * 1024))
    if size >= 1024:
        return "%d КБ" % round(size / 1024)
    return "%d байт" % size


def _describe_action_change(label: str, result: dict) -> str:
    """Честный отчёт о действии браузера с проверкой результата.

    Поручение владельца 25.11.2026: после действия Кара должна проверять, что
    оно сработало, а не отчитываться «нажала» без проверки. ``changed`` приходит
    из core/browser.py: True — отклик есть, False — отклика нет, None — проверить
    не удалось. False НЕ выдаём за успех: так и говорим, что похоже на промах.
    """
    changed = result.get("changed")
    where = str(result.get("where") or "страница")
    verb = "изменилось" if where == "поле" else "изменилась"
    if changed is True:
        return "%s — %s %s." % (label, where, verb)
    if changed is False:
        return (
            "%s, но %s не %s — похоже, действие не сработало (или открылась "
            "другая вкладка). Посмотри снимком look_screen, вкладки — действием "
            "tabs, и скажи человеку правду." % (label, where, verb)
        )
    return "%s. Проверить, сработало ли, не удалось." % label


def _drop_duplicate_title(content: str, title: str) -> str:
    """Убирает из тела документа первую строку-заголовок, повторяющую title.

    Модель нередко присылает и заголовок, и его же первой строкой в content —
    в документе заголовок вставал дважды. Правка детерминированная: сравниваем
    без учёта регистра и «#»-разметки.
    """
    want = (title or "").strip().lower()
    if not want:
        return content
    lines = (content or "").splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        text = stripped.lstrip("#").strip().lower()
        if text == want:
            _log.info("Дубль заголовка в теле документа убран")
            return "\n".join(lines[:index] + lines[index + 1 :]).strip("\n")
        return content  # первый непустой строкой заголовок не является — не трогаем
    return content


#: Служебные строки разметки документа: разрыв страницы и оглавление.
_PAGE_BREAK_TAGS = ("[page_break]", "[pagebreak]", "[разрыв страницы]")
_TOC_TAGS = ("[toc]", "[оглавление]", "[содержание]")
#: Картинка в разметке: «![подпись](путь)».
_IMAGE_LINE_RE = re.compile(r"^!\[([^\]]*)\]\((.+)\)$")

#: Виды блоков документа — структура для core/docs.py, а НЕ сообщения окну.
#: Тип берём из константы, а не литералом в словаре: проверка протокола
#: (tests/test_protocol.py) ищет в исходнике пары ключ-значение вида type: "…"
#: и иначе принимает блоки документа за неизвестные сообщения моста.
BLOCK_TYPE_PAGE_BREAK = "page_break"
BLOCK_TYPE_IMAGE = "image"
BLOCK_TYPE_TOC = "toc"


def _markup_special_block(line: str):
    """Разметка-блок документа: разрыв страницы, оглавление, картинка.

    Возвращает блок для docs.create_docx или None, если строка обычная.
    """
    lowered = line.strip().lower()
    if lowered in _PAGE_BREAK_TAGS:
        return {"type": BLOCK_TYPE_PAGE_BREAK}
    if lowered in _TOC_TAGS:
        return {"type": BLOCK_TYPE_TOC}
    match = _IMAGE_LINE_RE.match(line.strip())
    if match:
        caption = match.group(1).strip()
        block = {"type": BLOCK_TYPE_IMAGE, "path": match.group(2).strip()}
        if caption:
            block["caption"] = caption
        return block
    return None


def markup_to_blocks(text: str) -> list:
    """Простая разметка → блоки для core.docs.create_docx.

    Модель присылает обычный текст, а не структуру: «# Заголовок» — заголовок,
    «- пункт» — пункт списка, строки с «|» — таблица, остальное — абзацы. Так
    проще и модели, и человеку, который диктует текст голосом.

    Отдельные строки-команды: «[page_break]» — новая страница, «[toc]» —
    оглавление, «![подпись](путь)» — картинка.
    """
    blocks: list = []
    items: list = []
    rows: list = []

    def flush() -> None:
        if items:
            blocks.append({"type": "list", "items": items[:]})
            items.clear()
        if rows:
            blocks.append({"type": "table", "rows": [r[:] for r in rows]})
            rows.clear()

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        if line.startswith(("- ", "• ", "* ")):
            if rows:
                flush()
            items.append(line[2:].strip())
            continue
        if line.startswith("|") and line.count("|") >= 2:
            if items:
                flush()
            cells = [c.strip() for c in line.strip("|").split("|")]
            # Строка-разделитель markdown (|---|---|) в документе не нужна.
            if all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
                continue
            rows.append(cells)
            continue
        flush()
        special = _markup_special_block(line)
        if special is not None:
            blocks.append(special)
            continue
        if line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            blocks.append(
                {
                    "type": "heading",
                    "text": line[level:].strip() or " ",
                    "level": min(max(level, 1), 9),
                }
            )
        else:
            blocks.append({"type": "paragraph", "text": line})
    flush()
    return blocks


def _image_html(caption: str, raw_path: str) -> str:
    """Картинка для PDF: вставляем только реально существующий файл."""
    try:
        candidate = Path(raw_path).expanduser()
        if candidate.is_file():
            label = (
                "<div style=\"font-size:12px;color:#555\">%s</div>" % html.escape(caption)
                if caption
                else ""
            )
            return (
                "<div style=\"text-align:center\"><img src=\"%s\" style=\"max-width:100%%\">%s</div>"
                % (candidate.resolve().as_uri(), label)
            )
    except Exception:  # noqa: BLE001 — картинка не должна ломать PDF
        pass
    return "<p>[картинка: %s]</p>" % html.escape(caption or raw_path)


def markup_to_html(text: str, title: str = "") -> str:
    """Та же разметка → HTML: его печатает в PDF сам Edge (без Office)."""
    parts = [
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"><style>",
        "body{font-family:'Segoe UI',Arial,sans-serif;font-size:14px;line-height:1.5;margin:32px}",
        "h1{font-size:22px}h2{font-size:18px}h3{font-size:16px}",
        "table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #999;padding:6px 10px}",
        "</style></head><body>",
    ]
    if title.strip():
        parts.append("<h1>%s</h1>" % html.escape(title.strip(), quote=False))
    items: list = []
    rows: list = []

    def flush() -> None:
        if items:
            parts.append("<ul>%s</ul>" % "".join("<li>%s</li>" % html.escape(i, quote=False) for i in items))
            items.clear()
        if rows:
            body = "".join(
                "<tr>%s</tr>" % "".join("<td>%s</td>" % html.escape(c, quote=False) for c in r) for r in rows
            )
            parts.append("<table>%s</table>" % body)
            rows.clear()

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        if line.startswith(("- ", "• ", "* ")):
            if rows:
                flush()
            items.append(line[2:].strip())
            continue
        if line.startswith("|") and line.count("|") >= 2:
            if items:
                flush()
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
                continue
            rows.append(cells)
            continue
        flush()
        if line.strip().lower() in _PAGE_BREAK_TAGS:
            parts.append("<div style=\"page-break-after:always\"></div>")
            continue
        if line.strip().lower() in _TOC_TAGS:
            # В PDF автосодержание не собрать: тег не печатаем как текст.
            continue
        image = _IMAGE_LINE_RE.match(line.strip())
        if image:
            parts.append(_image_html(image.group(1).strip(), image.group(2).strip()))
            continue
        if line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            tag = "h%d" % min(max(level, 1), 6)
            parts.append("<%s>%s</%s>" % (tag, html.escape(line[level:].strip(), quote=False), tag))
        else:
            parts.append("<p>%s</p>" % html.escape(line, quote=False))
    flush()
    parts.append("</body></html>")
    return "".join(parts)


def welcome_marker():
    """Метка «приветствие уже показано» — в каталоге данных, не в проекте."""
    return paths.resolve(".welcomed")


#: Держим файл открытым: faulthandler пишет в него при нативном падении.
_FAULT_FILE = None


def enable_faulthandler() -> None:
    """Пишет стеки Python, если процесс убьёт нативный крах (SIGSEGV/SIGABRT).

    Без этого падение в C-библиотеке (например, в звуковом стеке PortAudio) не
    оставляет следов: у pythonw.exe нет консоли, а stderr может быть никуда не
    направлен. Файл faults.log в каталоге логов показывает, какой код выполнялся.
    """
    global _FAULT_FILE
    try:
        paths.ensure_dirs()
        _FAULT_FILE = open(paths.LOG_DIR / "faults.log", "a", buffering=1, encoding="utf-8")
        faulthandler.enable(file=_FAULT_FILE, all_threads=True)
        _log.debug("faulthandler включён: %s", paths.LOG_DIR / "faults.log")
    except Exception as e:  # noqa: BLE001 — диагностика не должна мешать работе
        _log.warning("Не удалось включить faulthandler: %s", e)


def startup_maintenance() -> None:
    """Переносит старые файлы в каталог данных и чистит временные."""
    moved = paths.migrate_legacy()
    if moved:
        _log.info("Перенесла старые файлы в %s: %s", paths.DATA_DIR, ", ".join(moved))
    removed = paths.cleanup_temp(3600)
    if removed:
        _log.info("Удалено старых временных файлов: %d", removed)


#: Тот же шаблон адреса, что использует фильтр речи: ссылку нельзя произносить,
#: её место в окне диалога. Имя оставлено здесь, потому что на него смотрят
#: прежние проверки; сама логика речи живёт в core/speech.py — единственный
#: источник правды о том, что читать вслух, а что показывать в окне.
URL_IN_TEXT_RE = speech.URL_RE


async def send_talking(bridge, spoken: str, words: list, append: bool,
                       at: float = None) -> None:
    """Отправляет окну состояние речи и слова для липсинка.

    ``append`` — дописать слова к уже идущей речи, не перезапуская её: окно в
    этом случае не трогает точку отсчёта и курсор слова, только дополняет список
    (контракт с preview.gd, версия 1.7.22). Первое сообщение и файловый путь идут
    без флага — прежнее поведение «заменить и заякорить».

    ``at`` — что слышно в колонках СЕЙЧАС, в секундах от начала фразы (может быть
    отрицательным: звук ещё в пути к устройству). Окно выравнивает по нему часы
    речи, поэтому губы не уходят вперёд на задержку буфера (жалоба владельца
    09.11.2026). Без метки окно работает как раньше — якорит по приходу сообщения.

    Функция модульная, а не метод: её зовёт speak(), который в проверках
    вызывается и на лёгкой заглушке Кары (там своих методов нет), а всё, что
    нужно для отправки, — это мост.
    """
    payload = {"type": "state", "state": "talking", "text": spoken, "words": words}
    if append:
        payload["append"] = True
    if at is not None:
        payload["at"] = round(float(at), 3)
    await bridge.send(payload)


def audio_position(player) -> float:
    """Что реально слышно: отдано в поток минус задержка буфера устройства."""
    played = float(getattr(player, "played_seconds", 0.0) or 0.0)
    latency = float(getattr(player, "latency", 0.0) or 0.0)
    return played - latency


#: Знак конца фразы: после него можно начинать синтез, не дожидаясь остального
#: ответа. Пробел и ЗАГЛАВНАЯ после знака обязательны: иначе «т.е.», «т.д.» и
#: «3.5» рвались бы посередине. Конец буфера — тоже граница: последнюю фразу
#: всё равно нужно озвучить.
_SENTENCE_END_RE = re.compile(r"[.!?…]+(?=\s+[«\"—А-ЯЁA-Z]|\s*$)")
#: Слишком короткий «огрызок» предложением не считаем.
_SENTENCE_MIN = 4


async def _queue_texts(queue):
    """Очередь кусков текста → асинхронный источник (None означает конец)."""
    while True:
        item = await queue.get()
        if item is None:
            return
        yield item


def _sentence_end(text: str) -> int:
    """Длина первого законченного предложения; 0 — предложение ещё не готово."""
    match = _SENTENCE_END_RE.search(str(text or ""))
    if not match or match.end() < _SENTENCE_MIN:
        return 0
    return match.end()


def speech_text(text: str) -> str:
    """Текст для озвучки: адреса и технический вывод инструментов убираются.

    Тонкая обёртка над core/speech.py. Синтез читает «h t t p s двоеточие слэш
    слэш» — ссылку произносить нельзя, её место в окне диалога. Так же нельзя
    произносить технический вывод команды: коды возврата, stderr и трейсбеки
    остаются в журнале и в окне, но не в речи (живая жалоба владельца
    05.11.2026). Обёртка сохранена ради прежних вызовов и проверок.
    """
    if text is None:
        return None
    return speech.speech_ready(text)[0]


def drop_tool_markup(text: str) -> str:
    """Вырезает разметку вызова инструмента из текста, который увидит пользователь.

    Модель иногда пишет вызов инструмента ПРЯМО В ТЕКСТ ответа: «<tool_calls>»,
    «<invoke_name="read_file">», «<parameter_name="path">» (живая жалоба владельца
    07.11.2026: Кара прочитала такую разметку вслух и показала в окне). Помощник
    общий для ответа модели и для заметок (отчёты фоновых задач и субагентов) —
    одна логика вместо копий.

    Если человеческого текста не осталось, ответ был одной разметкой (пусть даже
    с путями внутри), — возвращаем короткую фразу, а не осиротевшие куски
    сломанного вызова. Разметку НЕ исполняем: модель могла выдумать вызов, это
    опасно; в журнал уходит только предупреждение с именем инструмента.

    Функция модульная, а не метод: её зовут и из путей, где Kara подменена
    лёгкой заглушкой (проверки озвучки), — там лишних атрибутов нет.
    """
    if not speech.has_tool_markup(text):
        return text
    names = speech.tool_markup_tools(text)
    _log.warning(
        "В тексте была разметка вызова инструмента (%s) — вырезаю",
        ", ".join(names) if names else "инструмент не назван",
    )
    cleaned = speech.strip_tool_markup(text)
    spoken, _details = speech.speech_ready(cleaned)
    if not spoken.strip() or speech.looks_like_template(spoken):
        return TOOL_MARKUP_REPLY
    return cleaned


def _clean_field(value, limit: int) -> str:
    """Чистит ОДНУ строку от модели: тип, длина, разметка и переводы строк."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    value = value.replace("[", "(").replace("]", ")")
    value = re.sub(r"[\r\n\t]+", " ", value)
    value = re.sub(r"\s{2,}", " ", value).strip()
    return value[:limit]


def _clean_text_block(value, limit: int) -> str:
    """Чистит БЛОК текста от модели, СОХРАНЯЯ абзацы и строки списка.

    Перевод строки и пустая строка здесь — разметка, а не мусор: по ним окно
    строит абзацы, списки и заголовки. Поэтому вместо склейки в одну строку
    (как делает `_clean_field` для заголовка и ссылок) нормализуем концы строк,
    снимаем хвостовые пробелы и схлопываем три и более пустых строк в одну.
    Жалоба владельца 14.11.2026: «абзацы не разделились» — текст склеивался
    в одну строку ещё в ядре, до окна.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    text = value.replace("[", "(").replace("]", ")")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\t", "  ")
    # Хвостовые пробелы в каждой строке и схлопывание длинных простыней.
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()[:limit]


def _beep_now() -> None:
    """Сам сигнал. Отдельная функция — её же зовёт поток из confirm_beep()."""
    try:
        import winsound
    except Exception:  # noqa: BLE001 — не Windows или модуля нет: тихий no-op
        return
    try:
        winsound.MessageBeep()
    except Exception:  # noqa: BLE001 — звук не важнее запроса разрешения
        pass


def confirm_beep() -> None:
    """Короткий сигнал: Кара спрашивает разрешение и ждёт ответа.

    MessageBeep — системный звук уведомления: он асинхронный и это НЕ PortAudio,
    поэтому sd.play()/sd.stop() здесь не нужны и запрещены (проект дважды падал
    с 0xc0000005 из-за звука). Поток-демон на случай, если система всё же
    задумается: ждать звук в горячем пути нельзя, ответ пользователя важнее.
    Нет winsound (не Windows, тесты) — просто ничего не происходит.
    """
    try:
        threading.Thread(target=_beep_now, daemon=True).start()
    except Exception:  # noqa: BLE001 — без потока сигнала просто не будет
        pass


def chat_show_payload(title: str = "", text: str = "", links=None, note: str = "") -> dict:
    """Единственный сборщик chat_show: с id, по которому окно подтвердит показ.

    Модульная функция, а не метод: её зовут и пути, где Kara подменена лёгкой
    заглушкой (проверки озвучки), — там лишних атрибутов нет. Без id окно
    (task-73) молчит, и ядро не может отличить «показала» от «не показала» —
    именно на этом владелец слышал неправду 13.11.2026.
    """
    payload = {
        "type": "chat_show",
        "id": uuid.uuid4().hex,
        "title": title,
        "text": text,
        "links": list(links or []),
    }
    if note:
        payload["note"] = note
    return payload


class ChatQueue:
    """Очередь реплик из окна: ход идёт — не теряем, отвечаем сразу после.

    Зачем: окно разблокирует ввод по `chat_assistant`, а ход в этот момент ещё
    не закончен (синтез и воспроизведение ответа — секунды), поэтому владелец
    успевает отправить следующую реплику. Раньше она молча отбрасывалась
    (`if name != "chat" or busy: continue`) — живой дефект 1.8.1: вопрос без
    ответа и без объяснения.

    Заметка в окно показывается один раз на серию сообщений (пока очередь не
    разобрана), чтобы не спамить: `push` возвращает True, когда заметку пора
    показать, `take` начинает новую серию.
    """

    #: Что говорим в окне, когда реплика встала в очередь.
    NOTICE = "Услышала — отвечу, как договорю."

    def __init__(self):
        self._items = []
        self._noticed = False

    def push(self, payload) -> bool:
        """Ставит реплику в очередь. True — заметку про очередь ещё не показывали."""
        self._items.append(payload)
        first = not self._noticed
        self._noticed = True
        return first

    def take(self):
        """Следующая реплика; None, если очередь пуста. Начинает новую серию."""
        if not self._items:
            return None
        payload = self._items.pop(0)
        self._noticed = False
        return payload

    def clear(self) -> None:
        """Забыть очередь (выход): отвечать уже некому."""
        self._items = []
        self._noticed = False

    def __len__(self) -> int:
        return len(self._items)

    def __bool__(self) -> bool:
        return bool(self._items)


def _speech_begin(owner) -> None:
    """Отметка «заговорили» — на объекте Кары ИЛИ на лёгкой заглушке.

    Озвучку зовут и на заглушках приёмки, где методов Кары нет вовсе; без такой
    проверки отметка роняла озвучку целиком (живой прогон 01.12.2026).
    """
    method = getattr(owner, "speech_begin", None)
    if method is not None:
        method()


def _speech_end(owner) -> None:
    """Отметка «договорили» (см. _speech_begin)."""
    method = getattr(owner, "speech_end", None)
    if method is not None:
        method()


class Kara:
    def __init__(self):
        self.bridge = Bridge(BRIDGE_HOST, BRIDGE_PORT)
        # Скрипты (Code Mode): сценарий живёт отдельным процессом и зовёт
        # инструменты через мост. Вызов принимает ядро — права и запреты остаются
        # на месте, сценарий не получает больше, чем сама Кара.
        self.bridge.on_tool_call = self.handle_tool_call
        self.tts = Tts(TTS_VOICE)
        self.llm = Llm()
        self.llm.reminder_tool = self.reminder_tool
        self.llm.show_tool = self.show_in_chat
        # Служебный взгляд на экран (look_screen): снимок без подтверждений.
        self.llm.look_tool = self.look_screen_tool
        # Документы, Excel и браузер выполняет ядро: у него есть пути,
        # подтверждения и окно, а llm.py остаётся транспортом.
        self.llm.tool_handler = self.run_tool
        # Долгосрочная память подмешивается в системный промпт при каждом запросе.
        self.llm.memory_provider = self._memory_text
        # Где лежат копии памяти: Кара должна знать путь к своим воспоминаниям
        # и уметь назвать его человеку (просьба владельца 22.11.2026).
        self.llm.archive_provider = self._archive_text
        # Кто обращается (проверка голоса) — тоже строка в промпт, но на один ход.
        self.llm.speaker_provider = self._speaker_text
        # И короткая пометка в метке САМОЙ реплики: инструкция в промпте тонет в
        # 14 000 токенов, а история разговора тянет модель к прежнему собеседнику
        # (живой случай 18.11.2026: опознан Хозяин, а ответ «Спасибо, Анна!»).
        self.llm.speaker_brief_provider = self._speaker_brief
        # Настоящая рабочая папка и правило «файл называй без пути»: без этого
        # модель выдумывала «C:\Users\<имя>\…» (живая жалоба владельца 11.11.2026).
        self.llm.workdir_provider = self._workdir_text
        # Душа: характер живёт файлом soul.md в рабочей папке и подставляется
        # ПЕРВОЙ частью промпта (см. core/soul.py).
        soul.set_workdir_provider(self._workdir)
        self.llm.soul_provider = self._soul_text
        #: След источников: поиск, открытые страницы и вложения кладут сюда свой
        #: след, а инструмент show_sources показывает его человеку по просьбе
        #: («где это написано?» — просьба владельца 23.11.2026).
        self.llm.source_hook = self._note_source
        #: Кто говорил в текущем ходе: Match от voice_id или None (не проверяли).
        self._speaker = None
        #: Общий объект распознавания голоса (движок грузится лениво и один раз).
        self._voice_instance = None
        #: Сбор записей голоса: {"name", "samples", "deadline"} или None.
        self._enroll = None
        #: Сторож таймаута сбора: три записи должны уложиться в VOICE_ENROLL_TIMEOUT.
        self._enroll_task = None
        self.stt = None
        self.mic = Mic()
        self.mouse_ptt = None
        #: Браузер поднимается по требованию и живёт до выхода Кары.
        self._browser = None
        #: Разрешение на перезапуск Edge: None — ещё не спрашивали, True/False — ответ.
        #: (Забытая инициализация этой переменной роняла инструмент browser с
        #: AttributeError ещё до действия — так и случилось в 1.3.2/1.3.3.)
        #: При переподключении НЕ сбрасывается: это ответ человека, а не состояние связи.
        self._browser_restart_ok = None
        #: Об обрыве CDP уже сообщено: одна запись в журнал проблем на серию,
        #: а не строка на каждый вызов (жалоба владельца 16.11.2026).
        self._browser_problem_noted = False
        #: True, когда работаем в своём окне Edge (профиль Кары), а не в окне владельца.
        self._browser_fell_back = False
        #: Про своё окно уже сказали в окно Кары — второй раз не повторяем.
        self._browser_fallback_told = False
        #: True, пока идёт ход, начатый просьбой пользователя (голос/текст/буфер).
        self._user_asked = False
        #: Предупредили ли, что говорим запасным голосом Windows.
        self._told_about_fallback = False
        #: Отправлены ли уже подробности в окно в этом ходе (один раз за ход).
        self._details_shown = False
        #: Замер текущего хода (speech.TurnTimer) или None: ставится только для
        #: голосового хода и чата, поэтому уведомления и напоминания его не засоряют.
        self._turn_timer = None
        #: Бюджет хода не считает время, пока Кара ГОВОРИТ: иначе длинный ответ
        #: (1185 знаков ≈ 100 с речи) съедал весь таймаут, и ход обрывался на
        #: полуслове вместе с ложным «Ответа всё нет» (разбор 01.12.2026).
        self._speech_clock = None
        self._speech_total = 0.0
        #: Фоновая задача прогрева синтеза — держим ссылку, чтобы не потерялась.
        self._warmup_task = None
        #: Фоновая задача прогрева распознавания (создание модели Whisper).
        self._stt_warmup_task = None
        #: Замок создания модели распознавания: прогрев и первый голосовой ход
        #: могут прийти одновременно — второго экземпляра модели быть не должно.
        self._stt_lock = threading.Lock()
        #: Видно ли окно Кары: его выставляет окно сообщением visibility
        #: (shown / hidden / minimized). None — окно ещё не отчиталось, тогда
        #: трей опирается на своё последнее известное состояние.
        self.window_visible = None
        #: Последнее состояние окна как есть (для журнала переходов).
        self.window_state = None
        #: Аварийный стоп: True — инструменты не выполняются до снятия.
        self._tools_stopped = False
        #: Текущий процесс инструмента (для аварийного стопа) и диспетчер.
        self._tool_process = None
        self._dispatcher = None
        #: Движок фоновых задач (этап 2) — None, если не поднялся.
        self._background = None
        try:
            from .tools import register_builtin

            register_builtin()
            # Голосовые профили: инструмент просит ядро собрать записи PTT.
            from .tools import voice as voice_tools

            voice_tools.set_core(self)
            voice_tools.register_voice()
            # Чтение и действия в интерфейсах окон (ui_tree/ui_wait/ui_focus и
            # ui_click/ui_text/ui_scroll): ядро отдаёт настройку uia_mode, драйверы
            # UIA и курсора инструменты создают лениво.
            from .tools import uia as uia_tools

            uia_tools.set_core(self)
            uia_tools.register_uia()
            uia_tools.register_uia_actions()
            # Душа: инструмент `soul` (add/read/replace) — обработчик у ядра.
            soul.register_soul(self.soul_tool)
            # След источников: инструмент show_sources («где это написано?») —
            # обработчик у ядра, оно же ведёт след хода (core/sources.py).
            from .tools import sources as sources_tools

            sources_tools.set_core(self)
            sources_tools.register_sources()
            # Совместная работа в ОТКРЫТОМ документе владельца: live_document
            # (посмотреть и прочитать) и edit_live_document (записать по адресу).
            # Без этого вызова инструменты существовали, но Каре не выдавались —
            # и она честно отвечала «в чужой документ печатать не могу» (случай
            # 03.12.2026: в журнале ни одного вызова нового инструмента).
            from .tools import office_live as live_tools

            live_tools.register_live_office()
            # Сложные многошаговые задачи — движку Harness (скрытое окружение,
            # включается галочкой «Подключить Harness» в настройках).
            from .tools import harness_tool

            harness_tool.register_harness()
            # Расшифровка аудио с разделением по голосам: transcribe_audio
            # (GigaAM + диаризация; владелец 26.12.2026: «подключить диаризацию
            # с GigaAM»). Модели (~200 МБ) — по требованию, не в поставке.
            from .tools import audio_transcribe as audio_tools

            audio_tools.set_core(self)
            audio_tools.register_audio_transcribe()
            # Скрипты (Code Mode): один сценарий вместо десятка вызовов модели.
            # Мост уже создан — передаём ему адрес и токен для дочернего процесса.
            from .tools import script as script_tools

            script_tools.configure(BRIDGE_PORT, self.bridge.token)
            script_tools.register_script()
        except Exception as e:  # noqa: BLE001 — без реестра Кара всё равно работает
            _log.warning("Реестр инструментов не поднялся: %s", e.__class__.__name__)
        self._setup_background()
        self._subagents = None
        self._setup_subagents()
        self.pending_shot = None
        # Последний снимок экрана: по нему cursor пересчитывает координаты,
        # считанные моделью с картинки (origin + коэффициент сжатия).
        self._last_shot = None
        self._serve = None
        self._loop = None
        self._events = None
        self._keys = None
        self._turn = None
        self._closed = False
        self._closing = False
        # Адреса, которые реально встречались в разговоре: по ним проверяем,
        # что показанная ссылка не выдумана, и что её уже не показывали.
        self._known_urls = set()
        self._shown_urls = set()
        # Ожидающие ответа запросы подтверждения: id → (событие, результат).
        # Инструменты модели работают в рабочем потоке и ждут ответа кнопок в окне.
        self._confirm_waiters: dict = {}
        #: Ожидающие подтверждения показа: id → {"event", "ok", "rect"}.
        self._shown_waiters: dict = {}
        self.settings = load_settings()
        # Модель из настроек: выбор владельца важнее значения в .env (01.12.2026).
        self.apply_model_settings(self.settings)
        # Настройки голоса применяем сразу: выключенный модуль не должен даже
        # поднимать движок, а пороги — расходиться с тем, что видит владелец.
        self.apply_voice_settings()
        # И политику синтеза (облако → локальный клон → встроенный голос):
        # переключатель local_voice должен работать с первого хода.
        self.apply_voice_policy()

    def note_known_urls(self, *texts) -> None:
        """Запоминает адреса из сообщения пользователя и скачанных страниц."""
        for text in texts:
            for url in find_urls(text or ""):
                self._known_urls.add(url.rstrip("/"))

    def _known_sources(self) -> set:
        """Адреса, считающиеся подтверждёнными: разговор + результаты поиска.

        Поиск идёт внутри хода (инструмент web_search), поэтому к моменту вызова
        show_in_chat его текст уже есть в llm.last_search_text.
        """
        llm = getattr(self, "llm", None)
        search_text = getattr(llm, "last_search_text", "") or ""
        if search_text:
            self.note_known_urls(search_text)
        return self._known_urls

    def _chat_show_payload(self, title: str = "", text: str = "", links=None, note: str = "") -> dict:
        """Сборщик chat_show для методов ядра (см. chat_show_payload выше)."""
        return chat_show_payload(title, text, links, note)

    def _send_chat_show(self, payload: dict, wait: bool = True) -> str:
        """Отправляет блок в окно и (если нужно) ждёт подтверждения «показано».

        Возвращает текст для модели — правду, а не обещание:
        * окно ответило `ok:true` с фокусом → «Показала в окне»;
        * окно ответило `ok:true` БЕЗ фокуса → «Отправила в окно, но оно сейчас
          не на переднем плане…»: блок доставлен, но человек его ещё не видел;
        * окна нет вовсе → «не удалось: окно не подключено к ядру»
          (показ ждёт окно не дольше SHOW_CLIENT_WAIT и не тратит таймаут);
        * окно ответило `ok:false` → «не удалось» (окно скрыто или недоступно);
        * ответа нет за CHAT_SHOWN_TIMEOUT → «не удалось» (окно не ответило).

        Отправка планируется в цикле событий (мы можем быть в потоке модели), а
        ожидание идёт на threading.Event с жёстким таймаутом: ход не зависает.
        """
        token = str(payload.get("id") or "")
        waiters = getattr(self, "_shown_waiters", None)
        if waiters is None:
            # Объект собран вручную (тесты, встраивание): реестра ожиданий нет,
            # подтверждать некому. Показываем как раньше, без ожидания — в
            # настоящем ядре реестр есть всегда, и там ответ честный.
            self._schedule_show(payload)
            _log.debug("Показ в окне без ожидания подтверждения: нет реестра ожиданий")
            return "Показала в окне"
        waiter = None
        if wait and token:
            waiter = {"event": threading.Event(), "ok": False, "rect": None, "focused": None}
            waiters[token] = waiter
        self._schedule_show(payload)
        if waiter is None:
            return ""
        try:
            answered = waiter["event"].wait(CHAT_SHOWN_TIMEOUT)
        finally:
            waiters.pop(token, None)
        if answered and waiter["ok"]:
            if waiter.get("focused") is False:
                # Окно показало блок, но без фокуса (свернуто, под другими
                # окнами): честно различаем «отправила» и «видно» — человек
                # блок ещё не видел, и Кара не должна говорить «показала».
                _log.info("Окно показало блок без фокуса (id=%s)", token[:8])
                return (
                    "Отправила в окно, но оно сейчас не на переднем плане: "
                    "блок увидят, когда откроют окно Кары"
                )
            _log.info("Окно подтвердило показ (id=%s)", token[:8])
            return "Показала в окне"
        if answered:
            reason = str(waiter.get("reason") or "")
            if reason == "no_window":
                _log.info("Окно не подключено, показ не доставлен (id=%s)", token[:8])
                return "В окне показать не удалось: окно не подключено к ядру"
            if reason == "send_failed":
                _log.info("Доставка показа не прошла (id=%s)", token[:8])
                return "В окне показать не удалось: отправка не прошла"
            _log.info("Окно не показало блок (id=%s)", token[:8])
            return "В окне показать не удалось: окно скрыто или недоступно"
        _log.warning("Окно не ответило на показ за %.1f с", CHAT_SHOWN_TIMEOUT)
        return "В окне показать не удалось: окно не ответило"

    def note_chat_shown(self, payload: dict) -> None:
        """Ответ окна «показано»: будим того, кто ждёт подтверждения."""
        token = str(payload.get("id") or "")
        waiter = (getattr(self, "_shown_waiters", None) or {}).get(token)
        if waiter is None:
            # Ответ на чужой или просроченный показ: молча игнорируем.
            _log.debug("chat_shown без ожидающего показа")
            return
        waiter["ok"] = bool(payload.get("ok"))
        waiter["rect"] = payload.get("rect")
        # focused/minimized: None = окно поле не прислало (старое окно) — тогда
        # не различаем; False = явно «фокуса нет», и Кара скажет «отправила».
        waiter["focused"] = payload.get("focused")
        waiter["minimized"] = payload.get("minimized")
        waiter["event"].set()

    # --- след источников («где это написано?») ------------------------------

    def _note_source(self, kind: str, *, query: str = "", text: str = "",
                     url: str = "", title: str = "", excerpt: str = "") -> None:
        """Кладёт источник в след текущего хода.

        Зовут: поиск (через llm.source_hook), браузер (открытая страница),
        разбор сообщения (страница по ссылке) и чтение вложений. Выключенный след
        (``sources_enabled``) не пишет ничего. След не важнее ответа: любая беда —
        только в debug, наружу ничего не бросаем.
        """
        try:
            settings = getattr(self, "settings", None) or {}
            if not bool(settings.get("sources_enabled", True)):
                return
            urls = [url] if url else []
            if text:
                urls.extend(find_urls(text))
            body = excerpt or text
            sources.add(
                kind,
                query=query,
                urls=[item for item in urls if item],
                title=title,
                excerpt=(body or "")[:sources.EXCERPT_LIMIT],
            )
        except Exception as e:  # noqa: BLE001 — след не важнее ответа
            _log.debug("Источник не записан: %s", e.__class__.__name__)

    def show_sources(self, args: dict) -> str:
        """Инструмент show_sources: «где это написано?» — источник в окне.

        Показываем след ПОСЛЕДНЕГО ЗАПИСАННОГО хода: он пишется в конце хода
        (`_idle`). Если следа нет — окно не трогаем вовсе и честно говорим, что
        ни поиска, ни открытых страниц не было.
        """
        settings = getattr(self, "settings", None) or {}
        if not bool(settings.get("sources_enabled", True)):
            return "След источников выключен в настройках."
        entries = sources.last_turn()
        if not entries:
            return (
                "Не нашла, откуда это взято: в прошлом ответе не было ни поиска, "
                "ни открытых страниц."
            )
        try:
            depth = int(settings.get("sources_depth", 3) or 3)
        except (TypeError, ValueError):
            depth = 3
        depth = max(1, depth)
        links = []
        seen = set()
        lines = []
        for entry in entries[:depth]:
            kind = str(entry.get("kind") or "").strip()
            query = str(entry.get("query") or "").strip()
            title = str(entry.get("title") or "").strip()
            excerpt = str(entry.get("excerpt") or "").strip()
            stamp = str(entry.get("ts") or "").strip()
            head = SOURCE_KIND_TITLES.get(kind, "Источник")
            if kind == "search":
                # Честно говорим, откуда адреса: это ответ поискового модуля, а не
                # проверенная нами страница (проверка живости — отдельная задача).
                head += " (адреса из ответа поиска)"
            parts = [head]
            if query:
                parts.append("запрос: «%s»" % query)
            if title:
                parts.append(title)
            if stamp:
                parts.append(stamp.replace("T", " ")[:16])
            lines.append(" — ".join(parts))
            if excerpt:
                lines.append(excerpt)
            for item in entry.get("urls") or []:
                url = str(item or "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                links.append({"url": url, "title": url})
                if len(links) >= depth:
                    break
            if len(links) >= depth:
                break
        text = "\n".join(lines)
        if not (text or links):
            return (
                "Не нашла, откуда это взято: в прошлом ответе не было ни поиска, "
                "ни открытых страниц."
            )
        payload = self._chat_show_payload("Откуда это взято", text, links)
        confirmed = self._send_chat_show(payload)
        shown = len(entries[:depth])
        if confirmed.startswith("Показала в окне"):
            _log.info("Показываю источники: записей %d, ссылок %d", shown, len(links))
            return "Показала в окне %d источников. Ссылки голосом не читай." % shown
        _log.info("Показ источников не подтверждён: записей %d", shown)
        return "%s. Скажи человеку об этом словами." % confirmed

    def _hide_unverified_urls(self, text: str, title: str) -> tuple:
        """Заменяет непроверенные адреса в тексте и заголовке на пометку.

        Возвращает (текст, заголовок, сколько заменено). Нужно потому, что окно
        делает кликабельным любой адрес из списка ссылок, а адрес в прозе человек
        всё равно прочитает как настоящий. Проверенный адрес — тот, что реально
        встретился в этом разговоре. Регистр схемы не важен: «HTTPS://…» — тот же
        адрес (иначе фильтр обходился одной заглавной буквой).
        """
        marker = "(ссылка не подтверждена)"
        replaced = 0
        known = {str(item).rstrip("/").lower() for item in self._known_urls}

        def clean(value: str) -> str:
            nonlocal replaced
            result = value or ""
            for match in reversed(list(URL_ANY_CASE_RE.finditer(result))):
                url = match.group(0).rstrip(".,;:!?»…\"'")
                if not url or url.rstrip("/").lower() in known:
                    continue
                result = result[: match.start()] + marker + result[match.start() + len(url):]
                replaced += 1
            return result

        return clean(text), clean(title), replaced

    def show_in_chat(self, args: dict) -> str:
        """Инструмент show_in_chat: показывает текст и ссылки в окне диалога.

        Вызывается из потока модели (как reminder_tool), поэтому сама отправка
        планируется в цикле событий, а не выполняется здесь.
        """
        if not isinstance(args, dict):
            return "Не поняла аргументы показа."
        title = _clean_field(args.get("title"), SHOW_MAX_TITLE)
        # Текст — блочный: переводы строк и пустые строки здесь РАЗМЕТКА (абзацы,
        # пункты списка). Склеивать их в одну строку нельзя — окно по ним строит
        # абзацы и списки (жалоба владельца 14.11.2026: «абзацы не разделились»).
        text = _clean_text_block(args.get("text"), SHOW_MAX_TEXT)
        self._known_sources()
        links, unverified = self._collect_links(args.get("links"))
        # «Не подтверждено» по умолчанию НЕ навязываем (настройка
        # sources_show_unverified, по умолчанию False): непроверенные адреса в
        # окно не попадают вовсе, а модели говорим честно, сколько их скрыто.
        # Проверенный адрес — тот, что реально встретился в этом разговоре
        # (сообщение, скачанная страница, результат поиска).
        hidden_unverified = 0
        settings = getattr(self, "settings", None) or {}
        show_unverified = bool(settings.get("sources_show_unverified", False))
        if unverified and not show_unverified:
            hidden_unverified = unverified
            links = [
                link for link in links
                if str(link.get("url") or "").rstrip("/") in self._known_urls
            ]
            unverified = 0
        # Адрес может приехать и внутри текста или заголовка: окно рисует его
        # кликабельным так же, как ссылку из списка.
        hidden_in_text = 0
        if not show_unverified:
            text, title, hidden_in_text = self._hide_unverified_urls(text, title)
            # Подпись ссылки — тоже текст: адрес в подписи человек прочитает как
            # настоящий, хотя сам адрес ссылки при этом подтверждён.
            for link in links:
                cleaned, _, count = self._hide_unverified_urls(str(link.get("title") or ""), "")
                if count:
                    hidden_in_text += count
                    link["title"] = cleaned
        if not (title or text or links):
            hidden = hidden_unverified + hidden_in_text
            if hidden:
                return "%d ссылок не подтверждены — не показываю." % hidden
            return "Показывать нечего: нет ни текста, ни ссылок."
        payload = self._chat_show_payload(title, text, links)
        if unverified:
            payload["note"] = "Не подтверждено источниками: %d" % unverified
        self._mark_shown(payload)
        # Ждём подтверждения от окна: «показала» говорим только тогда, когда окно
        # действительно показало блок (жалоба владельца 13.11.2026). Ответ окна
        # различает «отправила» и «видно»: без фокуса блок уже в окне, но
        # человек его ещё не видел — и Кара обязана сказать именно это.
        confirmed = self._send_chat_show(payload)
        shown = []
        if links:
            shown.append("%d ссылк(и)" % len(links))
        if text:
            shown.append("текст")
        if title and not shown:
            shown.append("заголовок")
        detail = ", ".join(shown)
        if confirmed.startswith("Показала в окне"):
            _log.info(
                "Показываю в окне: ссылок %d, текста %d символов%s",
                len(links),
                len(text),
                " (часть не подтверждена)" if unverified else "",
            )
            answer = "Показала в окне: %s." % detail
            if unverified:
                answer += " Часть ссылок не подтверждена источниками — скажи об этом словами."
            if hidden_unverified:
                # Скрытое не прячем от модели: она должна честно сказать человеку.
                answer += " %d ссылок не подтверждены — не показываю." % hidden_unverified
            if hidden_in_text:
                answer += (
                    " %d адресов в тексте не подтверждены — заменила пометкой."
                    % hidden_in_text
                )
            return answer
        if confirmed.startswith("Отправила в окно"):
            _log.info(
                "Показ в окне без фокуса: ссылок %d, текста %d символов",
                len(links),
                len(text),
            )
            return (
                "Отправила в окно, но оно сейчас не на переднем плане (%s). "
                "Скажи человеку правду: блок уже в окне, он увидит его, "
                "когда откроет окно Кары." % detail
            )
        _log.info(
            "Показ в окне не подтверждён: ссылок %d, текста %d символов",
            len(links),
            len(text),
        )
        return "%s. Скажи человеку об этом словами." % confirmed

    def look_screen_tool(self, args: dict) -> str:
        """Служебный взгляд на экран: снимок без вопросов и подтверждений.

        Поручение владельца (15.11.2026, пункт про проверку действий): после
        действий, меняющих экран, модель проверяет результат сама. Снимок
        прикладывается к её следующему сообщению через tool_images — тем же
        путём, что и скриншот браузера. Экран читать можно всегда: это не
        запись и не чужая программа, поэтому подтверждение не нужно.

        С 16.11.2026 (промахи по координатам) снимок становится «последним
        снимком» для инструмента cursor: в ответе отдаются размер экрана,
        размер картинки, коэффициент и origin области — иначе модель считает
        координаты по картинке, а клик уезжает. Необязательный region снимает
        только указанную область в натуральном разрешении: так читается мелкий
        текст, который на общем снимке пропадает.
        """
        why = ""
        region = None
        if isinstance(args, dict):
            why = str(args.get("why") or "").strip()[:200]
            region = args.get("region")
        try:
            if region:
                shot = capture_region(
                    region, VISION_JPEG_QUALITY, VISION_MAX_WIDTH,
                    max_zoom=VISION_FRAGMENT_MAX_ZOOM,
                    small_width=VISION_FRAGMENT_SMALL_WIDTH,
                )
            else:
                shot = capture(VISION_MAX_WIDTH, VISION_JPEG_QUALITY)
        except Exception as e:  # noqa: BLE001 — любая ошибка снимка честно наверх
            _log.warning("Служебный снимок экрана не удался: %s", e.__class__.__name__)
            if region:
                return "Не вижу этот участок экрана (%s). Скажи об этом словами." % self._error_text(e)
            return "Снимок экрана не удался (%s). Скажи об этом словами." % e.__class__.__name__
        self._keep_shot(shot)
        b64 = getattr(shot, "b64", "") or ""
        if b64:
            llm = getattr(self, "llm", None)
            if llm is not None and getattr(llm, "tool_images", None) is not None:
                llm.tool_images.append(b64)
        _log.info(
            "Служебный взгляд на экран: %s %dx%d (область %dx%d от %d,%d, коэффициент %.2f) (%d КБ)%s",
            shot.title or "экран",
            shot.width,
            shot.height,
            shot.screen_width,
            shot.screen_height,
            shot.origin[0],
            shot.origin[1],
            shot.scale_x,
            shot.size // 1024,
            " — %s" % why if why else "",
        )
        return self._shot_report(shot)

    def _keep_shot(self, shot) -> None:
        """Запоминает последний снимок: по нему cursor считает координаты."""
        if shot is not None:
            self._last_shot = shot

    def _shot_report(self, shot) -> str:
        """Текст для модели: что снято и как пересчитывать координаты."""
        if getattr(shot, "title", "") == SCREEN_TITLE:
            area = "экран %d×%d" % (shot.screen_width, shot.screen_height)
        else:
            area = "область «%s» %d×%d" % (
                shot.title or "снимок", shot.screen_width, shot.screen_height,
            )
        parts = [
            "Снимок сделан: %s, картинка %d×%d, коэффициент %.2f, область от (%d, %d)."
            % (area, shot.width, shot.height, shot.scale_x, shot.origin[0], shot.origin[1]),
        ]
        if shot.zoom > 1.01:
            parts.append("Картинка фрагмента увеличена ×%.0f." % shot.zoom)
            if shot.screen_width < VISION_FRAGMENT_SMALL_WIDTH // 2:
                parts.append(
                    "Если текст всё равно не читается, повтори тот же region с zoom=%d."
                    % VISION_FRAGMENT_MAX_ZOOM
                )
        elif shot.screen_width < VISION_FRAGMENT_SMALL_WIDTH:
            # Сюда попадаем только при явном zoom=1: при мелком участке
            # автоматика увеличила бы снимок сама.
            parts.append(
                "Участок мелкий: если текст не читается, посмотри тот же region с zoom=%d."
                % min(2, VISION_FRAGMENT_MAX_ZOOM)
            )
        parts.append(
            "Посмотри на снимок и проверь результат. Координаты, считанные с картинки, "
            "передавай в cursor как units=\"image\" — пересчёт в экранные сделаю сама."
        )
        return " ".join(parts)

    # --- курсор (поэтапное внедрение, по умолчанию выключен) ----------------

    def _cursor_driver(self):
        """Драйвер курсора: настоящий — лениво, в тестах — двойник-подмена."""
        drv = getattr(self, "_cursor_driver_obj", None)
        if drv is None:
            from . import cursor as cursor_mod

            drv = cursor_mod.Driver()
            self._cursor_driver_obj = drv
        return drv

    def _screen_watcher(self):
        """Наблюдатель кадров: настоящий модуль — лениво, в тестах — двойник."""
        watcher = getattr(self, "_screen_watcher_obj", None)
        if watcher is None:
            from . import screen_watch

            watcher = screen_watch
            self._screen_watcher_obj = watcher
        return watcher

    def cursor_tool(self, args: dict) -> str:
        """Инструмент cursor: движение, нажатие, прокрутка (Windows).

        Этапность (поручение 15.11.2026): включается ТОЛЬКО владельцем
        галочкой в настройках (cursor_mode), по умолчанию — отказ. Пока
        включено, клики идут без пошаговых вопросов: согласие уже дано
        галочкой, а «стоп» (двойной Esc) глушит выполнение мгновенно. Перед
        нажатием курсор наводится на точку и позиция видна в окне; после —
        кадр диффится ЛОКАЛЬНО: в модель идут только слова об изменении.
        """
        if not isinstance(args, dict):
            args = {}
        settings = getattr(self, "settings", {}) or {}
        if str(settings.get("cursor_mode", "off")) != "on":
            return (
                "Управление курсором выключено. Включить его может только "
                "владелец — галочкой в настройках."
            )
        if getattr(self, "_tools_stopped", False):
            return (
                "Действует аварийный «стоп»: курсор не трогаю, пока работу "
                "не разрешат заново."
            )
        action = str(args.get("action") or "").strip().lower()
        units = str(args.get("units") or "image").strip().lower()
        if units not in ("image", "screen"):
            return (
                "units бывает \"image\" (координаты, считанные с картинки look_screen — "
                "пересчитаю сама) или \"screen\" (уже экранные, например из ui_tree)."
            )
        try:
            x = int(args.get("x"))
            y = int(args.get("y"))
        except (TypeError, ValueError):
            x = y = None
        # Пересчёт «картинка → экран» до клампа: без него промах ровно в
        # коэффициент сжатия плюс смещение окна (жалоба владельца 16.11.2026).
        converted_from = None
        converted_shot = None
        if x is not None and y is not None and units == "image":
            shot = getattr(self, "_last_shot", None)
            if shot is None:
                return (
                    "Пересчитать координаты не могу: снимка экрана ещё не было. "
                    "Сначала посмотри экран (look_screen) и назови координаты с картинки, "
                    "либо передай units=\"screen\", если координаты уже экранные."
                )
            converted_from = (x, y)
            converted_shot = shot
            x, y = image_to_screen(shot, x, y)
            _log.info(
                "Курсор: координата с картинки (%d, %d) → экран (%d, %d) "
                "(коэффициент %.2f, origin %d,%d)",
                converted_from[0], converted_from[1], x, y,
                shot.scale_x, shot.origin[0], shot.origin[1],
            )
        driver = self._cursor_driver()
        try:
            if action == "move":
                if x is None or y is None:
                    return "Для move нужны координаты: x и y."
                x, y = self._clamp_cursor(driver, x, y)
                driver.move(x, y)
                self._note_to_gui("Курсор: (%d, %d)" % (x, y))
                _log.info("Курсор наведён: (%d, %d)", x, y)
                where = self._cursor_where(x, y, converted_from, converted_shot)
                return "Курсор навела на %s." % where
            if action in ("click", "right", "double"):
                button = {"click": "left", "right": "right", "double": "left"}[action]
                if x is None or y is None:
                    x, y = driver.position()
                    self._note_to_gui("Нажимаю там, где курсор: (%d, %d)" % (x, y))
                x, y = self._clamp_cursor(driver, x, y)
                driver.move(x, y)
                self._note_to_gui(
                    "Курсор на (%d, %d) — нажимаю%s" % (
                        x, y, " дважды" if action == "double" else ""
                    )
                )
                from . import cursor as cursor_mod

                watcher = self._screen_watcher()
                before = watcher.grab_frame()
                time.sleep(cursor_mod.CURSOR_CLICK_PAUSE_S)
                driver.click(button)
                if action == "double":
                    time.sleep(0.05)
                    driver.click(button)
                time.sleep(cursor_mod.CURSOR_SETTLE_S)
                after = watcher.grab_frame()
                share = watcher.changed_share(before, after)
                _log.info(
                    "Курсор: %s на (%d, %d), экран изменился на %.2f",
                    action, x, y, share,
                )
                if share >= getattr(watcher, "CHANGED_SHARE_MIN", 0.03):
                    return (
                        "Нажала%s на %s: экран изменился — похоже, "
                        "сработало. Проверь взглядом (look_screen), что "
                        "получилось именно то, что нужно." % (
                            " дважды" if action == "double" else "",
                            self._cursor_where(x, y, converted_from, converted_shot),
                        )
                    )
                return (
                    "Нажала на %s, но экран не изменился — возможно, мимо "
                    "или элемент не отреагировал. То же самое не повторяй: "
                    "посмотри look_screen и скажи человеку честно."
                    % self._cursor_where(x, y, converted_from, converted_shot)
                )
            if action == "scroll":
                try:
                    steps = int(args.get("steps"))
                except (TypeError, ValueError):
                    return (
                        "Для scroll нужен steps: сколько шагов прокрутить "
                        "(плюс — вверх, минус — вниз)."
                    )
                from . import cursor as cursor_mod

                watcher = self._screen_watcher()
                before = watcher.grab_frame()
                driver.scroll(steps)
                time.sleep(cursor_mod.CURSOR_SETTLE_S)
                after = watcher.grab_frame()
                share = watcher.changed_share(before, after)
                direction = "вверх" if steps > 0 else "вниз"
                if share >= getattr(watcher, "CHANGED_SHARE_MIN", 0.03):
                    return "Прокрутила %s на %d: экран изменился." % (direction, abs(steps))
                return (
                    "Прокрутила %s на %d, но экран не изменился — листать было "
                    "некуда или элемент не отреагировал." % (direction, abs(steps))
                )
        except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            _log.warning("Курсорное действие не сработало: %s", e.__class__.__name__)
            return "Действие курсора не удалось: %s." % e
        return "Не поняла действие курсора: %s. Доступны move, click, right, double, scroll." % (
            action or "(пусто)"
        )

    @staticmethod
    def _shot_age_text(shot) -> str:
        """«снимок 2,4 с назад» + мягкая подсказка, если снимок старый.

        Возраст не запрещает действие: он честно говорит модели, что координаты
        могли устареть (окно переключилось), и подсказывает посмотреть заново.
        """
        try:
            age = max(0.0, time.monotonic() - float(getattr(shot, "created", 0.0) or 0.0))
        except (TypeError, ValueError):
            return ""
        if age < 0.1:
            return "снимок только что"
        text = ("снимок %.1f с назад" % age).replace(".", ",")
        if age > VISION_SHOT_STALE_S:
            text += " — снимок старый, лучше посмотреть заново (look_screen)"
        return text

    @staticmethod
    def _cursor_where(x: int, y: int, converted_from=None, shot=None) -> str:
        """«(1280, 720) — это (640, 360) с картинки, снимок 2,4 с назад»."""
        where = "(%d, %d)" % (x, y)
        if converted_from is not None:
            where += " — это (%d, %d) с картинки" % (converted_from[0], converted_from[1])
            if shot is not None:
                age = Kara._shot_age_text(shot)
                if age:
                    where += ", " + age
        return where

    @staticmethod
    def _clamp_cursor(driver, x: int, y: int) -> tuple:
        """Координаты не выходят за экран: курсор нельзя «потерять» за краем.

        Границы берём у ВИРТУАЛЬНОГО рабочего стола: у монитора слева или сверху
        от основного начало координат отрицательное, и «0..ширина» его отрезает —
        действие на втором экране прижималось к первому.
        """
        try:
            left, top, right, bottom = driver.screen_rect()
        except Exception:  # noqa: BLE001 — без границ экрана не клампим
            try:
                cx, cy = driver.screen_size()
            except Exception:  # noqa: BLE001
                return int(x), int(y)
            left, top, right, bottom = 0, 0, cx, cy
        return (
            max(int(left), min(int(x), int(right) - 1)),
            max(int(top), min(int(y), int(bottom) - 1)),
        )

    def _collect_links(self, raw) -> tuple:
        """Проверяет ссылки от модели: схема, дубли, лимит, известность."""
        links = []
        unverified = 0
        if not isinstance(raw, list):
            return links, unverified
        seen = set()
        for item in raw:
            if len(links) >= SHOW_MAX_LINKS:
                break
            if isinstance(item, dict):
                url = item.get("url")
                title = item.get("title")
            elif isinstance(item, str):
                url, title = item, ""
            else:
                continue
            url = _clean_field(url, 500)
            if not URL_OK_RE.match(url):
                _log.info("Ссылка с недопустимой схемой отклонена: %s", url[:60])
                continue
            key = url.rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            entry = {"url": url, "title": _clean_field(title, SHOW_MAX_TITLE) or url}
            if key not in self._known_urls:
                unverified += 1
            links.append(entry)
        return links, unverified

    def _mark_shown(self, payload: dict) -> None:
        """Помечает адреса показанными — чтобы не показать их второй раз."""
        for link in payload.get("links", []):
            url = link.get("url")
            if isinstance(url, str) and url:
                self._shown_urls.add(url.rstrip("/"))

    def _schedule_show(self, payload: dict) -> None:
        """Отправляет блок в окно из любого потока."""
        loop = self._loop
        if loop is None:
            _log.debug("Показ в окне пропущен: цикл событий не готов")
            return
        token = str(payload.get("id") or "")
        loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(self._send_show_now(payload, token))
        )

    async def _send_show_now(self, payload: dict, token: str = "") -> None:
        """Доставка chat_show с честным разбором «окна нет».

        bridge.send молча роняет блок при нуле клиентов — окно ещё поднимается,
        а Kara уже обещает «не ответило». Здесь недолгий SHOW_CLIENT_WAIT ждём
        окно; если оно не появилось или отправка упала — сразу отвечаем
        ожидающему с причиной (no_window / send_failed), не тратя таймаут.
        """
        waiter = (self._shown_waiters or {}).get(token) if token else None
        has_clients = getattr(self.bridge, "has_clients", None)
        wait_client = getattr(self.bridge, "wait_client", None)
        try:
            if callable(has_clients) and not has_clients():
                if callable(wait_client):
                    await wait_client(SHOW_CLIENT_WAIT)
                if callable(has_clients) and not has_clients():
                    self._fail_shown(waiter, "no_window")
                    _log.warning("Показ в окне отменён: окно не подключено к ядру")
                    return
            await asyncio.shield(self.bridge.send(payload))
        except Exception as e:  # noqa: BLE001 — доставка не должна ронять ход
            _log.warning("Ошибка доставки показа: %s", e.__class__.__name__)
            self._fail_shown(waiter, "send_failed")

    @staticmethod
    def _fail_shown(waiter, reason: str) -> None:
        """Будит ожидающего показа с провалом и понятной причиной."""
        if waiter is None:
            return
        waiter["ok"] = False
        waiter["reason"] = reason
        waiter["event"].set()

    def _auto_show_answer_links(self, answer: str) -> None:
        """Страховка: если в ответе есть известные адреса, а модель не показала их
        инструментом — показываем сами, чтобы ссылка не потерялась в речи."""
        if not answer:
            return
        self._known_sources()
        fresh = []
        for url in find_urls(answer):
            key = url.rstrip("/")
            if key in self._known_urls and key not in self._shown_urls:
                fresh.append({"url": url, "title": url})
        if not fresh:
            return
        fresh = fresh[:SHOW_MAX_LINKS]
        payload = self._chat_show_payload("Ссылки", "", fresh)
        self._mark_shown(payload)
        # Страховка в конце хода: ждать подтверждения нельзя — иначе речь
        # задержится; показ идёт «выстрелил и забыл».
        self._send_chat_show(payload, wait=False)
        _log.info("Ссылки из ответа показаны в окне: %d", len(fresh))

    async def start(self) -> None:
        # Рабочая папка резолвится и проверяется сразу при старте, и там же
        # выставляется cwd процесса: иначе он наследуется от лаунчера и команды
        # без явного cwd работают не в папке Кары (живая жалоба владельца).
        try:
            directory = self._workdir()
        except Exception as e:  # noqa: BLE001 — старт важнее папки
            _log.warning("Рабочая папка при старте не разобрана: %s", e.__class__.__name__)
        else:
            # Душа: файл создаётся ОДИН раз и никогда не перезаписывается —
            # дальше живёт правками владельца и самой Кары (core/soul.py).
            try:
                soul.ensure_initial(workdir=directory)
            except Exception as e:  # noqa: BLE001 — без души Кара работает
                _log.warning("Душу не удалось подготовить: %s", e.__class__.__name__)
        self._serve = asyncio.create_task(self.bridge.start())
        # Прогрев синтеза — фоном: он поднимает сеанс связи и заранее рендерит
        # заполняющую реакцию («Секунду…»), но запуск Кары задерживать не должен.
        self._warmup_task = asyncio.create_task(self._warm_tts())
        # Распознавание греем так же заранее: создание модели Whisper стоит
        # секунды, и первый голосовой ход не должен за них платить (живой замер
        # 16.11.2026: первый ход 12,19 с, дальше 1,5–1,7 с). Фоном, без ожидания.
        self._stt_warmup_task = asyncio.create_task(self._warm_stt())
        # Автообновление с GitHub: тихая проверка в фоне (см. core/updates.py).
        self._update_task = asyncio.create_task(self._update_watch())
        await asyncio.sleep(0.3)
        if self._serve.done():
            error = self._serve.exception()
            if isinstance(error, OSError):
                # Порт занят: почти всегда это второй экземпляр Кары.
                _log.error(
                    "Порт %s занят — похоже, Кара уже запущена. "
                    "Второй экземпляр не нужен: закройте прежний или укажите другой BRIDGE_PORT.",
                    BRIDGE_PORT,
                )
                raise SystemExit(1)
            if error is not None:
                raise error
        await self._idle()

    async def _warm_tts(self) -> None:
        """Прогрев синтеза: поднимает сеанс связи и готовит «Секунду…».

        Отдельным методом и с проверкой наличия: у заглушек в тестах синтеза может
        не быть вовсе, а прогрев — не повод не запуститься. Никогда не бросает.
        """
        warmup = getattr(self.tts, "warmup", None)
        if not callable(warmup):
            return
        try:
            await warmup()
        except Exception as e:  # noqa: BLE001 — прогрев не важнее работы Кары
            _log.debug("Прогрев синтеза не удался: %s", e.__class__.__name__)

    async def _update_watch(self) -> None:
        """Автообновление с GitHub: проверить и, если вышла новая версия, поставить её.

        Владелец 15.12.2026: «важно, чтобы новая версия Кары могла обновляться
        самостоятельно с репозитория GitHub». Тихо: пауза после запуска, затем
        проверка и дальше раз в несколько часов. Скачиваем, сверяем SHA256 и отдаём
        установку помощнику, который переживёт остановку Кары (core/updates.py).
        """
        from . import updates

        if os.environ.get("KARA_NO_UPDATE"):
            return
        await asyncio.sleep(30.0)
        while True:
            try:
                if bool(self.settings.get("auto_update", True)):
                    found = await asyncio.to_thread(updates.available)
                    if found:
                        _log.info("Нашла обновление Кары: %s (сейчас %s)", found["tag"], VERSION)
                        await self._send(
                            {
                                "type": "chat_note",
                                "text": "Нашла новую версию Кары %s — обновляюсь…" % found["tag"],
                            }
                        )
                        await asyncio.to_thread(self._apply_update, found)
                        return
            except Exception as e:  # noqa: BLE001 — обновление не важнее работы
                _log.warning("Проверка обновлений не удалась: %s", e.__class__.__name__)
            await asyncio.sleep(updates.CHECK_INTERVAL)

    def _apply_update(self, found: dict) -> None:
        """Скачать установщик и запустить установку. Работает в отдельном потоке."""
        from . import updates

        try:
            installer = updates.download(found)
        except updates.UpdateError as e:
            _log.warning("Обновление не скачалось: %s", e)
            return
        try:
            updates.apply(installer)
        except updates.UpdateError as e:
            _log.warning("Обновление не запустилось: %s", e)

    async def _warm_stt(self) -> None:
        """Прогрев распознавания: создаёт модель Whisper заранее, в фоне.

        Модель создаётся и один раз «вхолостую» распознаёт тишину — без этого
        первый голосовой ход платил за неё 12 секунд (живой замер 16.11.2026).
        Запуск Кары прогрев не задерживает и никогда не бросает: без него Кара
        просто дольше ответит на первую фразу, а падать из-за этого нельзя.
        """
        ensure = getattr(self, "ensure_stt", None)
        if not callable(ensure):
            return
        try:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(executors.stt_pool(), ensure)
        except Exception as e:  # noqa: BLE001 — прогрев не важнее работы Кары
            _log.debug("Прогрев распознавания не удался: %s", e.__class__.__name__)

    async def stop(self) -> None:
        """Закрывает мост: сервер websockets и все подключённые окна."""
        serve = self._serve
        self._serve = None
        if serve is not None:
            serve.cancel()
            await asyncio.gather(serve, return_exceptions=True)

    async def _send(self, payload: dict) -> None:
        """Отправка в окно, которая не падает и переживает отмену хода."""
        try:
            await asyncio.shield(self.bridge.send(payload))
        except BaseException:
            pass

    async def _idle(self, end_turn: bool = False) -> None:
        """Возвращает аватар в покой и запускает уборку памяти.

        ``end_turn`` — конец ПОЛЬЗОВАТЕЛЬСКОГО хода: тогда источники хода уходят в
        след одной записью. Флаг нужен потому, что `_idle` зовётся ещё и внутри
        `speak()`: за один ход она вызывается дважды, и запись «пустого» следа на
        втором вызове затирала бы источники только что отвеченного хода (нашла
        проверка 23.11.2026: «поиск → где это написано?» перестал работать).
        """
        await self._send({"type": "state", "state": "idle"})
        if end_turn:
            # Пишем и ПУСТОЙ ход: иначе «где это написано?» после ответа без
            # поиска показал бы источники предыдущего хода как свежие.
            try:
                sources.commit(keep_empty=True)
            except Exception as e:  # noqa: BLE001 — след не важнее покоя
                _log.debug("След источников не записан: %s", e.__class__.__name__)
        self.maybe_snapshot_memory()
        self.maybe_compact_memory()

    # --- архив памяти (просьба владельца 21.11.2026) ------------------------

    def maybe_snapshot_memory(self) -> None:
        """Раз в день делает копию памяти в архив, если память изменилась.

        Копии НЕ уходят в промпт: они лежат отдельно и читаются только по
        запросу («вспомнить»). Проверка дешёвая — отпечаток файла и дата
        последней копии, поэтому её можно звать на каждый покой.
        """
        today = time.strftime("%Y-%m-%d")
        if getattr(self, "_memory_snapshot_day", "") == today:
            return
        try:
            result = self._memory_module().snapshot()
        except Exception as e:  # noqa: BLE001 — архив не важнее разговора
            _log.warning("Архив памяти: копия не удалась (%s)", e.__class__.__name__)
            return
        if not result:
            # Пометка дня ставится только после удачной копии. Иначе первый же
            # покой «съедал» день: пустая память или разовый сбой ввода-вывода
            # отменяли архив до полуночи.
            return
        self._memory_snapshot_day = today
        _log.info("Архив памяти: %s", result)

    # --- уборка памяти (просьба владельца 17.11.2026) -----------------------

    def maybe_compact_memory(self) -> None:
        """Запускает уборку памяти в фоне, если есть что убирать и пора.

        Уборка — не разговор: она идёт отдельной задачей, чтобы не задерживать
        покой и следующий ход. Проверки дешёвые (размер файла и время), сам
        запрос к модели уходит в поток.
        """
        if getattr(self, "_memory_compacting", False):
            return
        now = time.monotonic()
        last = float(getattr(self, "_memory_compacted_at", 0.0) or 0.0)
        if last and now - last < MEMORY_COMPACT_EVERY:
            return
        try:
            stats = self._memory_module().stats()
        except Exception:  # noqa: BLE001 — без памяти уборки нет
            return
        if int(stats.get("bytes") or 0) < MEMORY_COMPACT_MIN_BYTES:
            return
        self._memory_compacting = True
        self._memory_compacted_at = now
        try:
            asyncio.get_running_loop().create_task(self._compact_memory_task())
        except RuntimeError:  # нет цикла (тесты, выключение)
            self._memory_compacting = False

    async def _compact_memory_task(self) -> None:
        """Уборка: модель переписывает файл, память решает, можно ли записать."""
        try:
            module = self._memory_module()
            raw = module.raw_text()
            if not raw.strip():
                return
            loop = asyncio.get_running_loop()
            _log.info("Уборка памяти: отправляю %d знаков на уплотнение", len(raw))
            new_text = await loop.run_in_executor(
                executors.llm_pool(), self.llm.compact_memory, raw
            )
            if not new_text:
                _log.info("Уборка памяти: модель ничего не вернула — файл не тронут")
                return
            # Перед уборкой — копия в архив: уборка может слить или потерять
            # факты, и к ней всегда должно быть к чему вернуться.
            try:
                module.snapshot(force=True, reason="before-compaction")
            except Exception as e:  # noqa: BLE001 — уборка важнее архива
                _log.warning(
                    "Архив памяти: копия перед уборкой не сделана (%s)",
                    e.__class__.__name__,
                )
            result = module.replace_all(new_text)
            _log.info("Уборка памяти: %s", result)
            # Прозрачность: владелец должен видеть, что память переписали.
            await self._send({"type": "chat_note", "text": "Память: %s" % result})
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — уборка не важнее работы
            _log.warning("Уборка памяти не удалась: %s", e.__class__.__name__)
        finally:
            self._memory_compacting = False

    async def shutdown(self, notify_gui: bool = True) -> None:
        """Штатное завершение: звук, микрофон, история, окно, мост."""
        if self._closed:
            return
        self._closed = True
        self._closing = True
        self._stop_mouse_ptt()
        self._stop_browser()
        try:
            audio.stop()
        except Exception:
            pass
        if self.mic.is_active:
            try:
                path, _ = self.mic.stop()
                remove_wav(path)
            except Exception as e:
                _log.warning("Не удалось остановить микрофон: %s", e)
        try:
            self.llm.save_history()
        except Exception as e:
            _log.warning("Не удалось сохранить историю: %s", e)
        # Несохранённые источники хода на выходе забываем: незачем копить их в
        # памяти до следующего запуска (на диск они уходят в конце хода).
        try:
            sources.reset_buffer()
        except Exception as e:  # noqa: BLE001 — выход важнее следа
            _log.debug("След источников не очищен: %s", e.__class__.__name__)
        engine = getattr(self, "_background", None)
        if engine is not None:
            try:
                engine.cancel_all()
            except Exception as e:  # noqa: BLE001 — выход важнее уборки задач
                _log.warning("Фоновые задачи не отменены: %s", e.__class__.__name__)
        subagents = getattr(self, "_subagents", None)
        if subagents is not None:
            try:
                subagents.cancel_all()
            except Exception as e:  # noqa: BLE001
                _log.warning("Субагенты не остановлены: %s", e.__class__.__name__)
        # Работающий инструмент надо погасить ДО выхода: иначе длинная команда
        # переживёт Кару осиротевшим cmd/powershell (находка аудита 27.11.2026).
        dispatcher = getattr(self, "_dispatcher", None)
        if dispatcher is not None:
            try:
                dispatcher.stop("выход")
            except Exception as e:  # noqa: BLE001 — выход важнее уборки
                _log.warning("Инструмент не остановлен: %s", e.__class__.__name__)
        if notify_gui:
            await self._send({"type": "command", "command": "quit"})
        await self.stop()
        _log.info("Кара остановлена")

    def _stop_browser(self) -> None:
        """Закрывает браузер, если Кара его поднимала.

        Иначе после выхода Кары остаётся висеть окно Edge с её вкладками — при
        работе в видимом режиме это выглядит как «Кара ушла, а браузер остался».
        """
        browser = self._browser
        if browser is None:
            return
        try:
            browser.close()
        except Exception as e:  # noqa: BLE001 — выход важнее уборки
            _log.warning("Не удалось закрыть браузер: %s", e.__class__.__name__)
        finally:
            self._browser = None

    def _stop_mouse_ptt(self) -> None:
        """Снимает хук мыши, если он был поставлен."""
        if self.mouse_ptt is None:
            return
        try:
            self.mouse_ptt.stop()
        except Exception as e:
            _log.warning("Не удалось снять хук мыши: %s", e)
        finally:
            self.mouse_ptt = None

    def cleanup_sync(self) -> None:
        """Аварийная очистка без цикла событий (atexit, падение ядра)."""
        if self._closed:
            return
        self._closed = True
        self._closing = True
        self._stop_mouse_ptt()
        self._stop_browser()
        try:
            audio.stop()
        except Exception:
            pass
        if self.mic.is_active:
            try:
                path, _ = self.mic.stop()
                remove_wav(path)
            except Exception as e:
                _log.warning("Не удалось остановить микрофон: %s", e)
        try:
            self.llm.save_history()
        except Exception as e:
            _log.warning("Не удалось сохранить историю: %s", e)
        engine = getattr(self, "_background", None)
        if engine is not None:
            try:
                engine.cancel_all()
            except Exception:  # noqa: BLE001 — аварийная уборка не важнее выхода
                pass
        subagents = getattr(self, "_subagents", None)
        if subagents is not None:
            try:
                subagents.cancel_all()
            except Exception:  # noqa: BLE001
                pass

    def ensure_stt(self) -> Stt:
        """Создаёт модель распознавания один раз (потокобезопасно).

        Прогрев при старте идёт в отдельном потоке, и первый голосовой ход может
        прийти, пока он ещё не закончился: без замка получилось бы два экземпляра
        модели — двойная память и двойное время загрузки.
        """
        if self.stt is not None:
            return self.stt
        lock = getattr(self, "_stt_lock", None)
        if lock is None:
            # Лёгкая заглушка в проверках: замка нет, создаём разово.
            self.stt = self._build_stt()
            return self.stt
        with lock:
            if self.stt is None:
                self.stt = self._build_stt()
        return self.stt

    def _build_stt(self):
        """Создать движок распознавания: GigaAM (если включён и установлен) или Whisper.

        Владелец 26.12.2026: «подключить диаризацию с GigaAM». Выбор — настройка
        stt_engine: "gigaam" — GigaAM v3 (русская речь); "whisper" — прежний
        faster-whisper (дефолт для всех). Моделей GigaAM нет — честно пишем в
        журнал и работаем на Whisper: у других людей всё как раньше.
        """
        values = getattr(self, "settings", None) or {}
        engine = str(values.get("stt_engine") or "whisper").strip().lower()
        if engine == "gigaam":
            try:
                from . import gigaam as gigaam_mod

                if gigaam_mod.available():
                    _log.info("Загружаю GigaAM v3 (распознавание речи)…")
                    return gigaam_mod.GigaamStt()
                _log.warning(
                    "GigaAM выбрана, но модели не установлены (%s) — работаю на Whisper",
                    ", ".join(gigaam_mod.missing()) or "нет sherpa-onnx",
                )
            except Exception as e:  # noqa: BLE001 — без GigaAM голос работает как прежде
                _log.warning("GigaAM недоступна (%s) — работаю на Whisper", type(e).__name__)
        model, device, compute = stt_mod.resolve(values)
        stt_lang = resolve_language(values)
        _log.info("Загружаю Whisper (%s, %s/%s, язык %s)…", model, device, compute, stt_lang)
        return Stt(model, device, compute, language=stt_lang)

    async def transcribe(self, path: str) -> str:
        loop = asyncio.get_running_loop()

        def work() -> str:
            return self.ensure_stt().transcribe(path)

        # Предел самого распознавания живёт в core/stt.py (TRANSCRIBE_TIMEOUT), а
        # здесь — общий предел хода: страховка на случай зависшей сборки модели,
        # которую stt.py не покрывает. TimeoutError ловит вызывающий (см. ход
        # микрофона) и говорит вслух «повтори», а не молчит в окно.
        return await asyncio.wait_for(
            loop.run_in_executor(executors.stt_pool(), work), STT_TURN_TIMEOUT
        )

    async def ask_llm(self, *args, on_delta=None, **kwargs) -> str:
        """Запрос к модели с таймаутом; у клиента свой лимит REQUEST_TIMEOUT.

        ``on_delta`` — необязательный приёмник кусков текста: с ним ответ идёт
        потоком, и озвучка может начаться, не дожидаясь всего ответа (см.
        speak_pieces). Без него поведение прежнее.

        Пока идёт такой ход, включён признак «пользователь сам попросил»: он
        начал ход голосом, текстом или через буфер, а значит его просьба и есть
        согласие — инструменты внутри хода не переспрашивают кнопками. Вне хода
        (кара что-то делает по своей инициативе) признак снят, и подтверждение
        спрашивается как раньше.

        kwargs доходят до модели как есть: ядро передаёт сюда `ts` — момент
        ПРИЁМА реплики (см. core/clock.py), а не момент отправки запроса.
        """
        loop = asyncio.get_running_loop()
        self._user_asked = True
        # Ход начался: счётчики шагов инструментов — с нуля, режим и рабочая папка
        # берутся из настроек заново (пользователь мог переключить доступ в трее).
        try:
            dispatcher = self._tools()
            dispatcher.start_turn()
            dispatcher.ctx.mode = self._access_mode()
            dispatcher.ctx.workdir = self._workdir()
            dispatcher.ctx.user_asked = True
            dispatcher.ctx.allow_outside = bool(self.settings.get("allow_outside_paths"))
        except Exception as e:  # noqa: BLE001 — инструменты не важнее ответа
            _log.debug("Диспетчер инструментов недоступен: %s", e.__class__.__name__)
        try:
            call = functools.partial(self.llm.ask, *args, **kwargs)
            if on_delta is not None:
                # Куски текста приходят из рабочего потока: в очередь цикла их
                # кладём потокобезопасно, иначе гонка на asyncio.Queue.
                call = functools.partial(
                    self.llm.ask,
                    *args,
                    on_delta=lambda piece: loop.call_soon_threadsafe(on_delta, piece),
                    **kwargs,
                )
            future = loop.run_in_executor(executors.llm_pool(), call)
            try:
                return await asyncio.wait_for(future, LLM_TIMEOUT)
            except asyncio.TimeoutError:
                _log.warning("Модель не ответила за %.1f с", LLM_TIMEOUT)
                raise
        finally:
            self._user_asked = False

    async def notify_user(self, text: str, voice: bool = True) -> None:
        """Короткое сообщение пользователю: в окно чата и, если нужно, голосом."""
        # Разметка вызова инструмента — мусор и в окне: если она попала в текст
        # заметки (например, из отчёта фоновой задачи или субагента), вырезаем.
        text = drop_tool_markup(text)
        # Полный текст уже уходит заметкой ниже, поэтому подробности считаем
        # показанными: иначе speak() отправит тот же текст вторым сообщением
        # (chat_show). Дубля в окне не будет, а вслух всё равно пойдёт короткая
        # фраза из фильтра речи.
        self._details_shown = True
        await self._send({"type": "chat_note", "text": text})
        if voice:
            try:
                await self.speak(text)
            except Exception as e:
                _log.warning("Не удалось озвучить сообщение: %s", e)
        await self._idle()

    async def barge_in(self) -> None:
        """Прерывает текущий ход и глушит озвучку (barge-in по кнопке)."""
        audio.stop()
        task = self._turn
        self._turn = None
        if task is None or task.done():
            return
        _log.info("Barge-in: прерываю текущий ход")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def stop_speaking(self) -> None:
        """Глушит текущую озвучку, НЕ прерывая ход (пришла новая реплика из окна).

        Владелец уже написал дальше, слушать старый ответ незачем — но сам ход
        (и ответ в окне) должны доиграть: их итог нужен. Через наш аудиомодуль,
        как barge-in: `sd.stop()` из чужого потока запрещён (проект дважды падал
        с 0xc0000005).
        """
        try:
            audio.stop()
        except Exception as e:  # noqa: BLE001 — тишина не важнее хода
            _log.warning("Не удалось остановить озвучку: %s", e.__class__.__name__)

    async def note_queued_chat(self) -> None:
        """Заметка в окно: реплика принята, ответ будет после текущего хода."""
        await self._send({"type": "chat_note", "text": ChatQueue.NOTICE})

    async def converse(self, text: str, ts: str = None) -> None:
        """Голосовой ход: вопрос → ответ → озвучка. Всегда возвращает покой.

        `ts` — момент приёма реплики (ядро берёт его у core/clock.py); если не
        передан, метка поставится по времени вызова.
        """
        # Новый ход: подробности в окно показываем заново, но один раз.
        self._details_shown = False
        # Локальный клон: если модель выгружена — греем её В ФОНЕ, ответ не ждёт
        # (загрузка 11–31 с, а пауза в разговоре дольше трёх минут выгружала
        # модель и наказывала следующий ответ).
        try:
            self.tts.kick_local_warmup()
        except Exception as e:  # noqa: BLE001 — прогрев не важнее ответа
            _log.debug("Фоновый прогрев клона не запустился: %s", e.__class__.__name__)
        shot = self.pending_shot
        self.pending_shot = None
        self.note_known_urls(text)
        try:
            if shot is not None and time.monotonic() - shot.created > VISION_TTL:
                _log.info("Скриншот устарел — не прикладываю")
                self.note_problem("Скриншот устарел и не был приложен (голосовой ход)")
                shot = None
            if shot is not None:
                _log.info("Прикладываю скриншот: %s", shot.title or "экран")
            await self.bridge.send({"type": "state", "state": "thinking"})
            timer = getattr(self, "_turn_timer", None)
            if timer is not None:
                timer.mark("llm_start")
            # Заполняющая реакция уже сыграла в начале хода (см. voice_turn):
            # второй раз её не повторяем — модель думает 3–7 с, и повторное
            # «Секунду…» только раздражало бы.
            # Ответ идёт потоком: первую фразу озвучиваем, не дожидаясь остального
            # (живой ход «модель 34,08 с» ждал ответ целиком, и только потом
            # начинался синтез). Куски принимает отдельная задача-озвучка, а
            # готовый текст нужен дальше как раньше.
            pieces: "asyncio.Queue" = asyncio.Queue()
            first = {"done": False}

            def on_piece(piece: str) -> None:
                if not first["done"]:
                    first["done"] = True
                    if timer is not None:
                        timer.mark("llm_first")
                pieces.put_nowait(piece)

            speaking = asyncio.create_task(
                self.speak_pieces(_queue_texts(pieces), timer)
            )
            try:
                answer = await self.ask_llm(
                    text, shot.b64 if shot is not None else None,
                    ts=ts or clock.now_iso(), on_delta=on_piece,
                )
            finally:
                await pieces.put(None)
            if timer is not None:
                if not first["done"]:
                    # Потока не было (модель ответила разом) — метки как раньше.
                    timer.mark("llm_first")
                timer.mark("llm_done")
            answer = self._clean_answer(answer, question=text)
            _log.info("Ответ получен: %s", log.content(answer))
            self._auto_show_answer_links(answer)
            spoke_early = False
            try:
                spoke_early = await speaking
            except Exception as e:  # noqa: BLE001 — озвучка не важнее текста
                _log.warning("Потоковая озвучка не удалась: %s", e)
            if not spoke_early:
                # Поток не сказал ничего (разметка, пустой ответ, сбой) — обычный
                # путь: иначе ответ остался бы неозвученным.
                try:
                    await self.speak(answer)
                except Exception as e:
                    # Озвучка упала — текст всё равно должен дойти до пользователя.
                    _log.warning("Озвучка не удалась: %s", e)
                    await self._send({"type": "chat_note", "text": answer})
        except asyncio.CancelledError:
            #: Прерывание (barge-in) обязано ОТМЕНИТЬ озвучку, а не только
            #: заглушить устройство: иначе поток продолжает кормить плеер и
            #: досчитывается до конца (аудит 05.12.2026).
            if speaking is not None and not speaking.done():
                speaking.cancel()
            _log.info("Голосовой ход прерван")
            raise
        except asyncio.TimeoutError:
            await self.notify_user("Модель не ответила вовремя — попробуй ещё раз.")
        except Exception as e:
            _log.warning("Ошибка ответа: %s", e)
            await self._send({"type": "state", "state": "error"})
            await asyncio.sleep(1.0)
            await self.notify_user("Что-то пошло не так. Попробуй ещё раз.", voice=False)
        finally:
            await self._idle(end_turn=True)

    def _stream_words(self) -> list:
        """Слова, которые поток уже получил от сервиса (в порядке речи)."""
        return list(getattr(self.tts, "last_stream_words", []) or [])

    async def _stream_speak(self, spoken, timer) -> tuple:
        """Потоковая озвучка: играем куски синтеза по мере прихода.

        ``spoken`` — готовый текст ИЛИ асинхронный источник кусков текста
        (ответ модели ещё печатается): тогда синтез идёт по мере поступления, а
        проигрыватель один на весь ответ — без пауз между предложениями.

        Возвращает ("ok", секунды) — всё сыграно потоком; ("partial", секунды) —
        часть сыграна, остаток надо дополнить из файла; ("none", 0.0) — не
        пришло ничего, играем файловый путь целиком.

        Метка first_audio ставится колбэком из рабочего потока — ровно тогда,
        когда первый звук реально ушёл в устройство.

        Слова для липсинка отдаются окну ПОРЦИЯМИ по мере прихода: первое
        сообщение — как в момент первого звука; дальше — только новые слова с
        ``append``, чтобы губы двигались по всей фразе, а не по её началу.
        """
        loop = asyncio.get_running_loop()
        volume = float(self.settings.get("tts_volume", 0.8))
        marked = {"done": False}
        # Потокового синтеза может не быть (лёгкая заглушка в проверках, старый
        # движок) — тогда просто отдаём ход файловому пути.
        if getattr(self.tts, "synth_stream", None) is None:
            return ("none", 0.0)

        def on_first_audio() -> None:
            if timer is not None and not marked["done"]:
                marked["done"] = True
                loop.call_soon_threadsafe(timer.mark, "first_audio")

        async def text_pieces():
            if isinstance(spoken, str):
                yield spoken
                return
            async for piece in spoken:
                yield piece

        player = audio.StreamPlayer(volume, on_first_audio=on_first_audio)
        sent_state = False
        sent_words = 0
        fed_seconds = 0.0
        last_send_audio = 0.0
        full_text = spoken if isinstance(spoken, str) else ""
        all_words: list = []
        try:
            # Пока звук идёт, бюджет хода не тратится (см. timed_turn). Внутри
            # try — чтобы отметка не осталась включённой, если что-то сорвётся.
            _speech_begin(self)
            async for piece in text_pieces():
                if not isinstance(spoken, str):
                    full_text += piece
                # Метки каждого куска синтеза начинаются с нуля, а окно ждёт
                # секунды ОТ НАЧАЛА ответа (append лишь дополняет список). Поэтому
                # помним, сколько слов взяли из ЭТОГО куска и сколько звука уже
                # сыграно до него. Без сброса счётчика слова второго и следующих
                # предложений не доходили до окна вовсе — «липсинк не срабатывает
                # на втором предложении» (живая жалоба 03.12.2026).
                piece_words = 0
                piece_start = fed_seconds
                async for pcm, rate in self.tts.synth_stream(piece):
                    fed_seconds += len(pcm) / float(rate or 1)
                    current = self._stream_words()
                    if len(current) > piece_words:
                        for mark in current[piece_words:]:
                            all_words.append(
                                {
                                    "t": round(float(mark.get("t") or 0.0) + piece_start, 3),
                                    "d": mark.get("d", 0.0),
                                    "w": mark.get("w", ""),
                                }
                            )
                        piece_words = len(current)
                    words = all_words
                    if not sent_state:
                        sent_state = True
                        # Первое сообщение: окно якорит речь на первом звуке. Сначала
                        # отдаём кусок в устройство и даём рабочему потоку открыть
                        # поток — иначе задержка устройства ещё неизвестна и метка
                        # вышла бы нулевой (губы снова ушли бы вперёд). Метка «at»
                        # говорит, что слышно СЕЙЧАС: звук ещё идёт к колонкам,
                        # поэтому она отрицательная — окно честно ждёт начала.
                        player.feed(pcm, rate)
                        await asyncio.sleep(FIRST_AUDIO_SETTLE)
                        sent_words = len(words)
                        last_send_audio = fed_seconds
                        # Снимок списка: words растёт дальше, а окну нужен тот
                        # набор, что прозвучал сейчас (иначе липсинк уедет вперёд).
                        await send_talking(
                            self.bridge, full_text, list(words), append=False,
                            at=audio_position(player),
                        )
                    else:
                        new_words = len(words) - sent_words
                        due = new_words >= STREAM_WORDS_PER_MESSAGE or (
                            new_words > 0 and fed_seconds - last_send_audio >= STREAM_WORDS_SECONDS
                        )
                        if due:
                            sent_words = len(words)
                            last_send_audio = fed_seconds
                            await send_talking(
                                self.bridge, full_text, words[sent_words - new_words :],
                                append=True, at=audio_position(player),
                            )
                        player.feed(pcm, rate)
            # Поток кончился: остаток слов — одной порцией.
            words = all_words
            if sent_state and len(words) > sent_words:
                await send_talking(
                    self.bridge, full_text, words[sent_words:], append=True,
                    at=audio_position(player),
                )
        except Exception as e:  # noqa: BLE001 — звук не важнее ответа
            _log.warning("Потоковая озвучка не удалась: %s", e.__class__.__name__)
        finally:
            # Доигрываем очередь и закрываем поток в рабочем потоке: из чужого
            # потока PortAudio не трогаем (иначе 0xc0000005).
            await loop.run_in_executor(executors.audio_pool(), player.close)
            _speech_end(self)
        if not player.wrote_any:
            return ("none", 0.0)
        # Возвращаем УСЛЫШАННОЕ, а не записанное: в буфере устройства остаётся
        # задержка (latency), и если по записанному времени считать пропуск для
        # файлового пути, на стыке теряется её кусок — владелец слышит это как
        # «проглоченный» конец слова (разбор 01.12.2026).
        audible = max(0.0, audio_position(player))
        if getattr(self.tts, "last_stream_broken", False) or player.error is not None:
            return ("partial", audible)
        return ("ok", audible)

    async def speak(self, text: str, only_file: bool = False) -> None:
        #: only_file — пропустить поток и сразу синтезировать файлом. Нужно
        #: speak_pieces, когда поток оборвался: добрать хвост, не повторяя уже
        #: сказанное (аудит 05.12.2026: хвост ответа пропадал молча).
        """Озвучивает текст; всегда глушит звук, чистит mp3 и гасит состояние."""
        #: Только эмодзи/знаки — произносить нечего. speech_ready на таком входе
        #: подставил бы шаблон «Готово. Подробности в окне.» — тут он не к месту
        #: (живой случай 18.12.2026: ответы, кончающиеся «🌿»).
        if not speakable(text):
            _log.info("Озвучка: в тексте нет слов (эмодзи/знаки) — пропускаю")
            await self._idle()
            return
        # Технический вывод инструментов вслух не читаем: синтез произносит
        # «h t t p s двоеточие слэш», а нужен короткий итог простыми словами.
        # Подробности при этом не теряются — уходят в окно (один раз за ход).
        spoken, details = speech.speech_ready(text)
        if details and not self._details_shown:
            self._details_shown = True
            # Подробности в окне: ждать подтверждения в озвучке нельзя — речь не
            # должна ждать окно (это лишь дополнительный показ).
            await self._send(chat_show_payload("Подробности", details[:DETAILS_MAX_TEXT], []))
        if not spoken:
            # Озвучивать нечего (пустой текст) — молча возвращаем покой.
            await self._idle()
            return
        if not speakable(spoken):
            #: Только эмодзи/знаки — произносить нечего. Локальный клон такой текст
            #: вырезает в пустую строку и отвечал 500, после чего Кара «падала» на
            #: запасной голос (живой случай 18.12.2026: ответ кончался «🌿»).
            _log.info("Озвучка: в тексте нет слов (эмодзи/знаки) — пропускаю")
            await self._idle()
            return
        timer = getattr(self, "_turn_timer", None)
        # Новый ответ: тембр клона выбираем заново (см. Tts.begin_utterance).
        begin = getattr(self.tts, "begin_utterance", None)
        if callable(begin):
            begin()
        mp3 = None
        try:
            # Метки вокруг озвучки: если процесс убьёт нативный крах, по логу будет
            # видно, на каком именно шаге это случилось.
            _log.debug("Озвучка: синтез %d символов", len(spoken))
            if timer is not None:
                timer.mark("synth_start")
                timer.chars = len(spoken)
            # 1) Потоковый путь: первый звук играется сразу, файла не ждём.
            # Метод ищем через getattr: пути озвучки зовут и на лёгкой заглушке
            # Кары (проверки приёмки), где своих методов нет.
            stream_speak = getattr(self, "_stream_speak", None)
            if stream_speak is not None and not only_file:
                outcome, played = await stream_speak(spoken, timer)
            else:
                outcome, played = ("none", 0.0)
            if outcome == "ok":
                if timer is not None:
                    timer.mark("play_done")
                _log.info("Озвучка: проиграно потоком (%d символов)", len(spoken))
                return
            if outcome == "partial":
                _log.info("Озвучка: поток оборвался на %.1f с — дополняю файлом", played)
            # 2) Файловый путь — запасной после потока: если поток успел озвучить
            # часть, синтезируем ТОЛЬКО остаток (иначе сказанное прозвучит снова).
            remainder = getattr(self.tts, "last_stream_remainder", "") or spoken
            if remainder != spoken:
                _log.info("Остаток: %d из %d знаков", len(remainder), len(spoken))
            if not speakable(remainder):
                #: В остатке одни эмодзи/знаки — синтезировать нечего, а файловый
                #: путь ушёл бы на встроенный голос Windows и «уронил» голос.
                _log.info("Озвучка: в остатке нет слов (эмодзи/знаки) — пропускаю")
                return
            mp3, words = await self.tts.synth_cued(remainder)
            if getattr(self.tts, "used_fallback", False) and not self._told_about_fallback:
                # Один раз за сессию: иначе при сбое облака окно забьётся заметками.
                self._told_about_fallback = True
                await self._send(
                    {
                        "type": "chat_note",
                        "text": "Облачный голос сейчас недоступен — говорю встроенным голосом Windows.",
                    }
                )
            # Файловый путь: полный список слов одним сообщением, без append —
            # окно заменяет список и якорит речь заново, как раньше.
            await send_talking(self.bridge, spoken, words, append=False)
            volume = float(self.settings.get("tts_volume", 0.8))
            _log.info("Озвучка: воспроизведение %d символов", len(spoken))
            if timer is not None and played <= 0:
                timer.mark("first_audio")
            loop = asyncio.get_running_loop()
            # Единственная точка запуска звука в ядре: страж приёмки считает
            # вхождения этой функции, поэтому обращаемся к ней ровно один раз.
            play_file = audio.play
            # skip: уже сыгранное потоком не повторяем — но ТОЛЬКО когда в файле
            # лежит весь ответ. Если поток оставил остаток (локальный клон отдаёт
            # фрагменты по одному), в файле только остаток: пропускать нечего.
            skip = played if remainder == spoken else 0.0
            _speech_begin(self)
            try:
                if skip > 0:
                    await loop.run_in_executor(executors.audio_pool(), play_file, mp3, volume, skip)
                else:
                    await loop.run_in_executor(executors.audio_pool(), play_file, mp3, volume)
            finally:
                _speech_end(self)
            if timer is not None:
                timer.mark("play_done")
            _log.info("Озвучка: проиграно")
        finally:
            audio.stop()
            if mp3:
                remove_mp3(mp3)
            await self._idle()

    async def speak_pieces(self, pieces, timer=None) -> bool:
        """Озвучка ответа, который ещё печатается: играем по мере прихода.

        ``pieces`` — асинхронный источник кусков текста от модели. Режем его на
        предложения и отдаём в потоковый синтез: первая фраза звучит, пока
        остальное ещё досчитывается (живой ход с «модель 34,08 с» ждал целиком).

        Возвращает True, если хоть что-то прозвучало: тогда вызывающий НЕ зовёт
        speak() для этого ответа, иначе ответ прозвучал бы дважды.
        """
        queue: "asyncio.Queue" = asyncio.Queue()
        details_seen = {"text": ""}

        async def splitter() -> None:
            buffer = ""
            try:
                async for piece in pieces:
                    buffer += piece
                    while True:
                        cut = _sentence_end(buffer)
                        if cut <= 0:
                            break
                        sentence, buffer = buffer[:cut], buffer[cut:]
                        await self._queue_sentence(queue, sentence, details_seen)
                if buffer.strip():
                    await self._queue_sentence(queue, buffer, details_seen)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — текст не важнее ответа
                _log.warning("Разбор потока ответа не удался: %s", e.__class__.__name__)
            finally:
                await queue.put(None)

        async def texts():
            while True:
                item = await queue.get()
                if item is None:
                    return
                yield item

        begin = getattr(self.tts, "begin_utterance", None)
        if callable(begin):
            begin()
        producer = asyncio.create_task(splitter())
        try:
            outcome, played = await self._stream_speak(texts(), timer)
        finally:
            if not producer.done():
                producer.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await producer
        if outcome == "partial":
            #: Поток оборвался внутри куска: хвост ответа нельзя терять молча —
            #: добираем его файловым путём, как это делает speak (аудит 05.12.2026).
            tail = (getattr(self.tts, "last_stream_remainder", "") or "").strip()
            if tail:
                _log.info("Озвучка: добираю остаток после обрыва (%d знаков)", len(tail))
                try:
                    await self.speak(tail, only_file=True)
                except Exception as e:  # noqa: BLE001 — ответ важнее озвучки
                    _log.warning("Остаток не озвучился: %s", e.__class__.__name__)
        return outcome in ("ok", "partial") and played > 0

    async def _queue_sentence(self, queue, sentence: str, details_seen: dict) -> None:
        """Готовое предложение — в озвучку; разметку инструмента не читаем вслух."""
        #: «🌿»/«…» отдельным предложением: речи нет, а шаблон «Готово…» вслух
        #: был бы лишним (живой случай 18.12.2026).
        if not speakable(sentence):
            return
        spoken, details = speech.speech_ready(sentence)
        if details:
            details_seen["text"] = (details_seen["text"] + "\n" + details).strip()
            if not self._details_shown:
                self._details_shown = True
                await self._send(
                    chat_show_payload("Подробности", details_seen["text"][:DETAILS_MAX_TEXT], [])
                )
        if not spoken:
            return
        if not speakable(spoken):
            #: «🌿»/«…» отдельным предложением: синтезировать нечего.
            return
        engine = getattr(self, "llm", None)
        checker = getattr(engine, "looks_like_tool_markup", None)
        if callable(checker) and checker(spoken):
            _log.warning("В потоке ответа пришла разметка инструмента — вслух не читаю")
            return
        await queue.put(spoken)

    async def voice_turn(self, path: str) -> None:
        """Голосовой ход целиком: проверка голоса → распознавание → ответ → озвучка."""
        # Момент приёма реплики: запись уже у нас, значит человек закончил
        # говорить. Распознавание и проверка голоса занимают время, и метка
        # должна быть от приёма, а не от отправки запроса (task-47).
        received = clock.now_iso()
        # Замер хода: точка отсчёта — конец записи (voice_turn зовут сразу после
        # mic.stop). Метки ставятся только для настоящих ходов, поэтому
        # напоминания, уведомления и приветствие замер не засоряют.
        self._turn_timer = speech.TurnTimer().start("голос")
        timer = self._turn_timer
        try:
            if self._enroll_active():
                # Идёт запись профиля: это образец голоса, а не команда.
                await self._enroll_take(path)
                return
            # Проверка говорящего — сразу после отсечения тишины и ДО распознавания
            # речи: чужую речь нельзя даже превращать в текст, если владелец
            # запретил реагировать на чужие голоса.
            self._speaker = await self.identify_speaker(path)
            if self._ignore_other_voices() and self._speaker_is_other(self._speaker):
                remove_wav(path)
                self._note_other_speaker(self._speaker)
                await self.notify_user(VOICE_REFUSAL)
                return
            try:
                text = await self.transcribe(path)
            except TimeoutError:
                # Распознавание не уложилось в предел (core/stt.py, TRANSCRIBE_TIMEOUT):
                # владелец ждёт ответа, поэтому говорим вслух, а не молчим в окно.
                _log.warning("Распознавание не уложилось в предел — прошу повторить")
                await self.notify_user("Не расслышала — повтори, пожалуйста.")
                return
            except Exception as e:
                _log.warning("Ошибка распознавания: %s", e)
                await self.notify_user("Не смогла распознать запись.", voice=False)
                return
            finally:
                remove_wav(path)
            timer.mark("stt_done")
            _log.info("Распознано: %s", log.content(text or "(тишина)"))
            if not text:
                #: VAD не нашёл речи (тишина, замьюченный микрофон, шум). Раньше ход
                #: заканчивался МОЛЧА — владелец видел, что окно мигнуло, и Кара
                #: «повисала» (живой случай 18.12.2026: микрофон Storm Pro был
                #: замьючен в Windows, сходство голоса −0.10). Теперь честно просим
                #: повторить и оставляем след в журнале.
                _log.warning(
                    "Речь не распознана (VAD не нашёл речи: тишина или замьюченный "
                    "микрофон) — прошу повторить"
                )
                await self.notify_user("Не расслышала — повтори, пожалуйста.")
                return
            if LOOK_SCREEN_RE.search(text.lower()):
                try:
                    shot = await asyncio.get_running_loop().run_in_executor(
                        None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                    )
                    self.pending_shot = shot
                    self._keep_shot(shot)
                    _log.info(
                        "Скриншот по команде: %s %dx%d (%d КБ)",
                        shot.title or "экран",
                        shot.width,
                        shot.height,
                        shot.size // 1024,
                    )
                except Exception as e:
                    _log.warning("Ошибка скриншота: %s", e)
            await self.converse(text, ts=received)
        finally:
            # Одна строка замера на ход — и сразу отпускаем таймер, чтобы
            # последующие speak() из уведомлений в него не писали.
            self._turn_timer = None
            timer.log(_log)
            await self._idle()

    async def handle_gui(self, payload: dict) -> None:
        kind = payload.get("type")
        if kind == "chat_user" and self._events is not None:
            self._events.put_nowait(("chat", payload))
        elif kind == "get_settings":
            await self.bridge.send({"type": "settings", "settings": self.settings})
        elif kind == "confirm_result":
            self._resolve_confirm(payload)
        elif kind == "chat_shown":
            # Окно подтверждает, что блок действительно показан (task-73/task-74):
            # без этого Кара могла сказать «показала», когда окна не было.
            self.note_chat_shown(payload)
        elif kind == "visibility":
            # Окно сообщает о себе: показано, скрыто или свёрнуто (Win+D, панель
            # задач). Раньше ядро не знало этого вовсе, поэтому подпись трея была
            # «приблизительной», а утренний случай (окно свернули — вернуть нечем)
            # в журнале не оставил следа.
            self._apply_visibility(str(payload.get("state", "")))
            # Окно подключилось или сменило состояние — отдаём ему режим из
            # настроек (см. send_avatar_mode): одна правда, а не две.
            await self.send_avatar_mode()
        elif kind == "avatar_mode":
            # Окно переключили клавишей M: следуем за ним, чтобы настройка
            # «Настройки…» осталась правдой (жалоба владельца 17.11.2026).
            self.note_avatar_mode(str(payload.get("mode", "")))
        elif kind == "avatar_view":
            # Окно меняло оформление клавишами (-/= бледность, [/] яркость, G —
            # стиль): сохраняем в settings.json, чтобы вкладка «Аватар» в
            # «Настройки…» показывала правду и не возвращала старое.
            self.note_avatar_view(payload)
        elif kind == "emergency_stop":
            # Двойной Esc в окне: глушим выполнение немедленно.
            await self.do_emergency_stop()
        elif kind == "clear_stop":
            self.clear_emergency_stop()
            await self._send({"type": "chat_note", "text": "Продолжаю — стоп снят."})
        elif kind == "chat_clipboard_paste":
            loop = asyncio.get_running_loop()

            def paste_grab():
                snap = grab_clipboard(VISION_MAX_WIDTH, VISION_JPEG_QUALITY)
                if snap is not None:
                    p = paths.temp_file(prefix="kara_paste_", suffix=".jpg")
                    p.write_bytes(base64.b64decode(snap.b64))
                    return "image", str(p), ""
                txt = clipboard_text()
                if txt:
                    return "text", "", txt
                return "none", "", ""

            got = await loop.run_in_executor(None, paste_grab)
            if got[0] == "image":
                _log.info("Чат: вставлена картинка из буфера")
            await self.bridge.send(
                {
                    "type": "chat_clipboard_paste_result",
                    "kind": got[0],
                    "path": got[1],
                    "text": got[2],
                }
            )
        elif kind == "save_settings":
            merged, errors = apply_settings(payload.get("settings"), self.settings)
            if not errors:
                self.settings = merged
                save_settings(merged)
                # Модель из настроек применяется сразу: следующая реплика идёт
                # уже выбранной моделью, перезапуск не нужен (01.12.2026).
                self.apply_model_settings(merged)
            if self._keys is not None:
                self._keys.update(
                    ptt=self.settings["ptt_key"],
                    see=self.settings["see_hotkey"],
                    clip=self.settings["clip_hotkey"],
                )
            if self.mouse_ptt is not None:
                # Новый номер кнопки мыши применяется сразу, без перезапуска.
                self.mouse_ptt.set_button(int(self.settings.get("ptt_mouse", 0) or 0))
            # Голос: включение и пороги применяются на ходу, без перезапуска.
            self.apply_voice_settings()
            # Политика синтеза (облако → клон → встроенный) — тоже на ходу.
            self.apply_voice_policy()
            # Режим окна применяем сразу: галочка в «Настройках…» должна
            # действовать без перезапуска Кары.
            await self.send_avatar_mode()
            await self.bridge.send(
                {"type": "settings", "settings": self.settings, "errors": errors}
            )
            if errors:
                _log.warning("Настройки не сохранены: %s", errors)
            else:
                _log.info("Настройки сохранены")

    #: Что сценарию (Code Mode) можно звать через мост: только чтение.
    #: Имя инструмента → разрешённые действия. ПУСТОЕ множество — инструмент
    #: читающий ЦЕЛИКОМ (действий у него нет): он разрешён как есть.
    #: Список нарочно короткий: сценарий в цикле успевает натворить дел быстрее,
    #: чем человек заметит. Пишущие действия остаются за обычным путём с
    #: подтверждением — там человек видит каждый шаг.
    SCRIPT_TOOL_ACTIONS = {
        "browser": frozenset({"open", "text", "list", "wait", "json", "tabs", "search"}),
        # Память: вспомнить и посмотреть список можно; add/replace/forget — нет.
        "remember": frozenset({"list", "recall"}),
        # Файлы — только чтение: write_file и run_command сценарию недоступны.
        "read_file": frozenset(),
        "list_dir": frozenset(),
        "find_files": frozenset(),
        # Документы и таблицы (просьба владельца 30.11.2026): сценарий собирает
        # отчёт за один виток вместо десяти. Чтение — свободно; запись остаётся
        # с подтверждением ВНУТРИ самого инструмента (create/edit/format и
        # excel write спрашивают человека сами, как и в обычном пути).
        "read_document": frozenset(),
        "create_document": frozenset(),
        "edit_document": frozenset(),
        "format_document": frozenset(),
        "excel": frozenset({"read", "write"}),
        # Офисный движок: считает формулы и рисует страницы. «download» НЕ
        # разрешаем: сценарий не должен тянуть 300 МБ втихую.
        "office": frozenset({"recalculate", "to_pdf", "preview"}),
    }

    async def handle_tool_call(self, name: str, args: dict):
        """Вызов инструмента из сценария (Code Mode) — через мост.

        Сценарий живёт отдельным процессом, поэтому дотянуться до диспетчера
        напрямую не может. Вызов приходит сюда, в ядро: значит, права, запреты и
        журнал остаются ровно там, где были, а сценарий не получает больше прав,
        чем сама Кара.

        Возвращает ``(ok, text)``: мост отдаёт это скрипту как результат вызова.
        """
        name = str(name or "").strip()
        args = dict(args or {})
        if name == "_list_tools":
            import json

            return True, json.dumps(
                {key: sorted(value) for key, value in self.SCRIPT_TOOL_ACTIONS.items()},
                ensure_ascii=False,
            )
        allowed = self.SCRIPT_TOOL_ACTIONS.get(name)
        if allowed is None:
            return False, "Из сценария можно вызывать только: %s." % ", ".join(
                sorted(self.SCRIPT_TOOL_ACTIONS)
            )
        action = str(args.get("action") or "").strip().lower()
        if allowed and action not in allowed:
            return False, "Действие «%s» из сценария недоступно: у «%s» можно только %s." % (
                action or "без действия",
                name,
                ", ".join(sorted(allowed)),
            )
        # run_tool зовёт подтверждения, которые ждут ответа окна через цикл
        # событий: запускать его прямо в цикле нельзя — он бы сам себя запер.
        try:
            text = await asyncio.to_thread(self.run_tool, name, args)
        except Exception as e:  # noqa: BLE001 — сценарию нужен текст, а не трейсбек
            _log.warning("Вызов из сценария упал: %s", e.__class__.__name__)
            return False, "Инструмент не сработал: %s." % e.__class__.__name__
        return True, str(text)

    def _apply_visibility(self, state: str) -> None:
        """Окно сказало, видно ли его: shown / hidden / minimized.

        Флаг читает трей (подпись «Скрыть»/«Показать»), а каждый переход пишется
        в журнал — чтобы в следующий раз было видно, КОГДА и КАК Кара ушла с
        экрана (утренний случай 08.11: окно свернули, и в журнале не было следа).
        Неизвестное состояние не меняет флаг: чужое сообщение не должно врать.
        """
        if state not in ("shown", "hidden", "minimized"):
            _log.warning("Окно сообщило неизвестное состояние: %r", state)
            return
        self.window_visible = state == "shown"
        if state == getattr(self, "window_state", None):
            return
        self.window_state = state
        if state == "shown":
            _log.info("Окно Кары показано")
        elif state == "minimized":
            _log.info(
                "Окно Кары свёрнуто (Win+D или кнопка в панели задач) — "
                "вернуть: трей «Показать» или Ctrl+Alt+K"
            )
        else:
            _log.info("Окно Кары скрыто")

    def avatar_mode(self) -> str:
        """Режим окна аватара из настроек: dialog (сама уходит) или manual."""
        mode = str((self.settings or {}).get("avatar_mode", "dialog")).strip().lower()
        return mode if mode in ("dialog", "manual") else "dialog"

    async def send_avatar_mode(self) -> None:
        """Отдаёт окну режим из настроек. Вызов безопасен повторно.

        Окно сообщает о себе (visibility) при подключении — в этот момент ему и
        уходит выбранный владельцем режим. Так «Настройки…» главнее случайной
        клавиши M из прошлой сессии: окно больше не хранит режим только у себя.
        """
        await self._send(
            {"type": "command", "command": "mode", "mode": self.avatar_mode()}
        )

    def note_avatar_mode(self, mode: str) -> None:
        """Окно сменило режим само (клавиша M) — запоминаем и сохраняем.

        Иначе «Настройки…» показывали бы неправду: клавиша переключает окно, а
        настройка осталась бы прежней и вернула бы всё назад при следующем старте.
        """
        mode = str(mode or "").strip().lower()
        if mode not in ("dialog", "manual"):
            return
        if self.avatar_mode() == mode:
            return
        self.settings["avatar_mode"] = mode
        try:
            save_settings(self.settings)
        except Exception as e:  # noqa: BLE001 — настройка не важнее работы
            _log.warning("Режим окна не сохранился: %s", e.__class__.__name__)
        _log.info("Режим окна: %s (переключено в окне клавишей M)", mode)

    def note_avatar_view(self, payload: dict) -> None:
        """Окно сменило яркость/бледность/размер/стиль само (клавиши окна).

        Ключи окно шлёт короткими именами: brightness, pale, scale, android —
        это те же поля settings.json, что хранит вкладка «Аватар». Мусор
        игнорируем: apply_settings проверит границы, а при ошибке настройка не
        меняется (как и в «Настройки…»).
        """
        if not isinstance(payload, dict):
            return
        raw = payload.get("view") if isinstance(payload.get("view"), dict) else payload
        mapping = {
            "brightness": "avatar_brightness",
            "pale": "avatar_pale",
            "scale": "avatar_scale",
            "android": "avatar_android",
        }
        patch = {field: raw[key] for key, field in mapping.items() if key in raw}
        if not patch:
            return
        merged, errors = apply_settings(patch, self.settings)
        if errors:
            _log.warning("Оформление окна не сохранено: %s", errors)
            return
        if all(self.settings.get(k) == merged.get(k) for k in patch):
            return
        self.settings = merged
        try:
            save_settings(self.settings)
        except Exception as e:  # noqa: BLE001 — настройка не важнее работы
            _log.warning("Оформление окна не сохранилось: %s", e.__class__.__name__)
        _log.info(
            "Оформление окна: яркость %.2f, бледность %.2f, размер %.2f, стиль %s",
            merged.get("avatar_brightness", 0.49),
            merged.get("avatar_pale", 0.0),
            merged.get("avatar_scale", 1.0),
            "андроид" if merged.get("avatar_android", True) else "обычный",
        )

    # --- подтверждения пользователя -----------------------------------------
    #: Виды действий, для которых просьба пользователя считается согласием:
    #: он сам попросил — незачем переспрашивать кнопками. Запись всегда идёт в
    #: копию или с резервной копией, поэтому действие обратимо.
    CONSENT_KINDS = frozenset({"file_write", "form_submit"})

    def _confirm_sound_enabled(self) -> bool:
        """Галочка «Звук при запросе разрешения» (по умолчанию включена).

        Настроек может не быть вовсе — объект собран вручную в тестах или при
        встраивании; тогда предпочтения нет и мы молчим. Мусор в значении
        считаем включённым: сигнал полезнее тишины, а падать из-за него нельзя.
        """
        settings = getattr(self, "settings", None)
        if not isinstance(settings, dict):
            return False
        from .config import as_flag

        value = as_flag(settings.get("confirm_sound", True))
        return True if value is None else bool(value)

    def request_confirm(self, text: str, kind: str = "action", timeout: float = CONFIRM_TIMEOUT) -> bool:
        """Спрашивает у пользователя разрешение и ждёт ответа кнопок в окне.

        Вызывается ИЗ РАБОЧЕГО ПОТОКА (инструменты модели выполняются в executor),
        поэтому результат получаем через run_coroutine_threadsafe. Любая
        неопределённость — нет окна, ошибка, таймаут — считается отказом:
        молча записывать файл или отправлять форму нельзя.

        Исключение — просьба самого пользователя: если ход начат его голосом,
        текстом или через буфер, то запись файла и отправка формы выполняются без
        кнопок (владелец прямо попросил об этом). Перезапуск браузера всё равно
        спрашиваем: он закрывает чужие вкладки, и это не то, о чём просили.
        """
        if kind in self.CONSENT_KINDS and getattr(self, "_user_asked", False):
            _log.info("Действие «%s» по просьбе пользователя — без подтверждения", kind)
            return True
        loop = self._loop
        if loop is None or loop.is_closed() or not self.bridge.has_clients():
            _log.info("Подтверждение «%s» недоступно: окно не подключено — считаю отказом", kind)
            return False
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._confirm_async(text, kind, timeout), loop
            )
            return bool(future.result(timeout=timeout + 5.0))
        except Exception as e:  # noqa: BLE001 — отказ важнее причины
            _log.warning("Подтверждение не получено (%s) — считаю отказом", e.__class__.__name__)
            return False

    async def _confirm_async(self, text: str, kind: str, timeout: float) -> bool:
        token = uuid.uuid4().hex
        done = asyncio.Event()
        holder = {"ok": False}
        self._confirm_waiters[token] = (done, holder)
        try:
            await self.bridge.send(
                {
                    "type": "confirm_request",
                    "id": token,
                    "kind": kind,
                    "text": text,
                    "ok_text": "Разрешить",
                    "cancel_text": "Отмена",
                }
            )
            _log.info("Спрашиваю подтверждение (%s)", kind)
            if self._confirm_sound_enabled():
                # Панель уже ушла в окно (окно может быть скрыто или прозрачно
                # для кликов — панель всё равно показывается), поэтому сигнал
                # здесь: ровно один раз на запрос, до ожидания ответа.
                confirm_beep()
            try:
                await asyncio.wait_for(done.wait(), timeout)
            except asyncio.TimeoutError:
                _log.info("Подтверждение не пришло за %.0f с — считаю отказом", timeout)
                return False
            return bool(holder["ok"])
        finally:
            self._confirm_waiters.pop(token, None)

    def _resolve_confirm(self, payload: dict) -> None:
        token = str(payload.get("id") or "")
        entry = self._confirm_waiters.get(token)
        if entry is None:
            # Ответ на неизвестный/просроченный запрос: молча игнорируем.
            return
        done, holder = entry
        holder["ok"] = bool(payload.get("ok"))
        done.set()
        _log.info("Ответ пользователя: %s", "разрешил" if holder["ok"] else "отказал")

    # --- инструменты модели: документы, Excel, браузер ------------------------
    def _docs_module(self):
        """Модуль документов: одна точка загрузки (её подменяют тесты)."""
        from importlib import import_module

        return import_module(".docs", __package__)

    def _word_com(self):
        """Модуль Word COM: одна точка загрузки (её подменяют тесты)."""
        from importlib import import_module

        return import_module(".word_com", __package__)

    def _word_available(self) -> bool:
        """Есть ли Word. available() смотрит только реестр и Word не запускает."""
        try:
            return bool(self._word_com().available())
        except Exception:  # noqa: BLE001 — нет модуля/реестра: считаем, что Word нет
            return False

    @staticmethod
    def _error_text(error) -> str:
        """Короткий текст ошибки для модели: без трейсбека и без простыни."""
        text = " ".join(str(error or "").split())
        if not text:
            return error.__class__.__name__ if error is not None else "неизвестно"
        return text[:200]

    def _word_update_fields(self, path):
        """Обновляет поля и автосодержание через Word. Возвращает (ok, текст модели)."""
        try:
            self._word_com().update_fields(str(path))
            _log.info("Поля документа обновлены через Word: %s", path.name)
            return True, "содержание и номера страниц обновила через Word"
        except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            _log.warning("Word не обновил поля %s: %s", path.name, e.__class__.__name__)
            return False, (
                "автосодержание и номера страниц обновятся, когда документ откроют в Word (F9): "
                "%s" % self._error_text(e)
            )

    @staticmethod
    def _format_summary(spec: dict) -> str:
        """Короткая человеческая выжимка оформления — для ответа модели."""
        parts = []
        if spec.get("font") or spec.get("size"):
            piece = "шрифт"
            if spec.get("font"):
                piece += " %s" % spec["font"]
            if spec.get("size"):
                piece += " %g" % spec["size"]
            parts.append(piece)
        margins = spec.get("margins") or {}
        if margins:
            sides = [margins[s] for s in ("top", "right", "bottom", "left") if s in margins]
            parts.append("поля " + "/".join("%g" % side for side in sides))
        if spec.get("line_spacing"):
            parts.append("интервал %g" % spec["line_spacing"])
        if spec.get("align"):
            parts.append("выравнивание %s" % spec["align"])
        page = " ".join(
            str(item) for item in (spec.get("page_size"), spec.get("orientation")) if item
        )
        if page:
            parts.append("страница %s" % page)
        if spec.get("heading_numbering"):
            parts.append("нумерация заголовков")
        if spec.get("toc"):
            parts.append("содержание")
        if spec.get("page_numbers"):
            parts.append("номера страниц")
        if spec.get("chapter_page_break"):
            parts.append("главы с новой страницы")
        return ", ".join(parts) or "оформление"

    def _format_spec_arg(self, args: dict):
        """format из аргументов инструмента → (спека, текст ошибки)."""
        raw = args.get("format")
        if raw is None:
            return None, ""
        if not isinstance(raw, dict) or not raw:
            return None, "format должен быть непустым объектом оформления."
        try:
            return self._docs_module().normalize_format(raw), ""
        except Exception as e:  # noqa: BLE001 — ошибка формата уходит модели текстом
            return None, "Оформление не принято: %s" % self._error_text(e)

    def _apply_format_to_file(self, path, spec) -> str:
        """Оформляет файл на месте. Возвращает '' или текст ошибки для модели."""
        if not spec:
            return ""
        try:
            self._docs_module().format_docx(str(path), spec)
            return ""
        except Exception as e:  # noqa: BLE001
            _log.warning("Оформление не удалось: %s", e.__class__.__name__)
            return " Оформить не смогла: %s" % self._error_text(e)

    def _browser_classes(self):
        """Классы браузера: одна точка загрузки."""
        from importlib import import_module

        module = import_module(".browser", __package__)
        return module.Browser, module.BrowserError

    def run_tool(self, name: str, args: dict) -> str:
        """Выполняет инструмент, названный моделью (вызывается из рабочего потока).

        Сначала пробуем РЕЕСТР (новые инструменты: команды, файлы, фоновые задачи —
        они проходят через диспетчер с режимами, лимитами и подтверждениями), затем
        прежние инструменты ядра. Возвращаем строку: она уходит модели как результат.
        """
        try:
            from .tools import REGISTRY

            if REGISTRY.get(name) is not None:
                result = self._tools().run(name, args)
                self._show_tool_output(name, result)
                return result
            if name == "read_document":
                return self._tool_read_document(args)
            if name == "create_document":
                return self._tool_create_document(args)
            if name == "edit_document":
                return self._tool_edit_document(args)
            if name == "format_document":
                return self._tool_format_document(args)
            if name == "excel":
                return self._tool_excel(args)
            if name == "office":
                return self._tool_office(args)
            if name == "browser":
                return self._tool_browser(args)
            if name == "remember":
                return self._tool_remember(args)
            if name == "cursor":
                return self.cursor_tool(args)
            if name == "list_capabilities":
                from . import capabilities

                return capabilities.describe(str(args.get("topic") or ""))
        except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            _log.warning("Инструмент %s не сработал: %s", name, e.__class__.__name__)
            # Дублируем в журнал, который видит пользователь: иначе жалоба живёт
            # только внутри одного разговора (сама Кара об этом и попросила).
            self.note_problem("Инструмент %s не сработал" % name, str(e))
            return "Не получилось: %s." % e
        return "Неизвестный инструмент."

    def _memory_module(self):
        """Модуль долгосрочной памяти: одна точка загрузки (её подменяют тесты)."""
        from importlib import import_module

        return import_module(".memory", __package__)

    def _memory_text(self, question: str = "") -> str:
        """Память для промпта: профиль и то, что подходит к вопросу.

        Весь файл больше не отправляем: у владельца это было 15 000+ знаков на
        каждый запрос (почти половина промпта). Полный текст остаётся доступен
        модели через remember action=list, а файл — человеку.
        """
        try:
            return self._memory_module().select(question)
        except Exception:  # noqa: BLE001 — без памяти Кара работает как раньше
            try:
                return self._memory_module().load()
            except Exception:  # noqa: BLE001
                return ""

    def _archive_text(self) -> str:
        """Блок промпта «где мои воспоминания»: путь к папке копий памяти.

        Просьба владельца 22.11.2026: копии памяти живут в отдельной папке
        `remembrance`, и Кара должна знать, куда обратиться за воспоминаниями.
        Путь собирается здесь, а не в llm.py: ядро одно знает, где данные.
        Пусто при любой беде — без подсказки Кара работает как раньше.
        """
        try:
            module = self._memory_module()
            folder = module.archive_dir()
            stats = module.archive_stats()
        except Exception as e:  # noqa: BLE001 — подсказка не важнее разговора
            _log.warning("Папка воспоминаний для промпта не собрана: %s", e.__class__.__name__)
            return ""
        return (
            "## Твои воспоминания\n"
            "Копии твоей памяти лежат в папке %s — это твои воспоминания: снимок "
            "памяти за каждый день и перед каждой уборкой. Искать в них — "
            "remember с action=\"recall\" и deep=true (там прошлые фразы, которых "
            "в текущей памяти уже нет). Если человек спросит, где хранятся твои "
            "воспоминания, назови эту папку. Сейчас: %s"
            % (folder, stats)
        )

    # --- фоновые задачи и плагины (этап 2) --------------------------------

    def _setup_background(self) -> None:
        """Поднимает фоновые задачи и плагины. Любая беда — тихий откат.

        Порядок важен: сначала регистрируются встроенные инструменты, затем
        подключаются плагины (имя плагина не должно перекрывать встроенное), и
        только после этого реестр замораживается: иначе плагин мог бы подменить
        описание уже работающего инструмента на ходу.
        """
        try:
            from .tools import REGISTRY, background, plugins
            from .tools import tasks as tasks_module

            # Каталог плагинов создаём сами: иначе владельцу некуда положить файл,
            # а пункт трея «Папка плагинов» открывал бы несуществующий путь.
            plugins.plugin_dir().mkdir(parents=True, exist_ok=True)
            loaded = plugins.load_plugins()
            if loaded:
                _log.info("Плагины подключены: %s", ", ".join(loaded))
                # Реестр замораживаем только когда подключались внешние файлы:
                # смысл запрета — чтобы плагин не подменил описание уже
                # работающего инструмента. Без плагинов запрет ничего не защищает,
                # зато ломал бы повторную инициализацию ядра в одном процессе.
                try:
                    REGISTRY.freeze()
                except Exception as e:  # noqa: BLE001 — уже заморожен: это не беда
                    _log.debug("Реестр уже заморожен: %s", e.__class__.__name__)
            self._background = background.Runner(notify=self._background_notify)
            tasks_module.set_runner(self._background)
            tasks_module.set_context_factory(self._background_context)
            tasks_module.register_task_tool()
            _log.info("Фоновые задачи готовы; плагинов: %d", len(loaded))
        except Exception as e:  # noqa: BLE001 — без фона Кара работает как раньше
            _log.warning("Фоновые задачи/плагины не поднялись: %s", e.__class__.__name__)

    def _background_context(self, cancel_event=None):
        """Свой контекст для фоновой задачи.

        Диспетчер на время вызова подменяет у контекста поля процесса и отмены,
        поэтому общий контекст с текущим ходом диалога нельзя: фоновая задача и
        разговор затёрли бы друг другу аварийный стоп.
        """
        from .tools.dispatch import ToolContext

        def cancelled() -> bool:
            stopped = bool(self._tools_stopped)
            pending = cancel_event is not None and cancel_event.is_set()
            return bool(stopped or pending)

        return ToolContext(
            workdir=self._workdir(),
            mode=self._access_mode(),
            confirm=self.request_confirm,
            # Просьба пользователя к фоновой задаче не относится: подтверждения
            # спрашиваем как обычно.
            user_asked=False,
            allow_outside=bool(self.settings.get("allow_outside_paths")),
            cancelled=cancelled,
            extra={
                "confirm_live_edit": bool(
                    self.settings.get("confirm_live_edit", True)
                ),
                "harness_enabled": bool(self.settings.get("harness_enabled", False)),
            },
        )

    def _background_notify(self, text: str, state: str) -> None:
        """Отчёт фоновой задачи: в окно всегда, голосом — по завершении.

        Вызывается из рабочего потока задачи и из сторожа, поэтому здесь только
        планируем работу в цикле событий.
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        finished = state in ("done", "error", "timeout", "cancelled")
        try:
            if finished:
                asyncio.run_coroutine_threadsafe(self.notify_user(text), loop)
            else:
                asyncio.run_coroutine_threadsafe(
                    self.bridge.send({"type": "chat_note", "text": text}), loop
                )
        except Exception as e:  # noqa: BLE001 — отчёт не важнее самой работы
            _log.debug("Отчёт фоновой задачи не доставлен: %s", e.__class__.__name__)

    def background_stats_text(self) -> str:
        """Текст о фоновых задачах для трея (без ссылок на объекты движка)."""
        engine = getattr(self, "_background", None)
        if engine is None:
            return "Фоновые задачи недоступны."
        try:
            from .tools.background import STATE_TITLES

            items = engine.list()
            stats = engine.stats()
        except Exception as e:  # noqa: BLE001 — трей не важнее работы
            return "Не смогла прочитать состояние задач (%s)." % e.__class__.__name__
        lines = [
            "Фоновые задачи: всего %s, идут %s, готово %s."
            % (stats.get("tasks", 0), stats.get("running", 0), stats.get("done", 0))
        ]
        if not items:
            lines.append("Пока ничего не запускала в фоне.")
            return "\n".join(lines)
        for task in items[:10]:
            state = STATE_TITLES.get(task.state, task.state)
            lines.append("- %s — %s" % (task.title, state))
        return "\n".join(lines)

    # --- субагенты (этап 3) ----------------------------------------------

    def _setup_subagents(self) -> None:
        """Поднимает движок субагентов: короткие агенты для длинных задач.

        Субагент работает в своём потоке со своим диспетчером и своей историей,
        но контекст берёт у ядра — значит, песочница, рабочая папка и журнал у
        него те же, что у Кары. Подтверждения ему запрещены: ``confirm`` внутри
        движка всегда отвечает отказом (разрушительную команду он просто не
        получит), иначе посреди работы всплывал бы диалог, о котором субагент не
        знает.
        """
        try:
            from .tools import subagents

            self._subagents = subagents.Runner(
                context_factory=self._background_context,
                notify=self._background_notify,
            )
            subagents.set_runner(self._subagents)
            subagents.register_tool()
            _log.info("Субагенты готовы (до %d шагов, %d одновременно)", subagents.MAX_STEPS, subagents.MAX_RUNNING)
        except Exception as e:  # noqa: BLE001 — без субагентов Кара работает как раньше
            _log.warning("Субагенты не поднялись: %s", e.__class__.__name__)

    def subagent_stats_text(self) -> str:
        """Текст о субагентах для трея (без ссылок на объекты движка)."""
        engine = getattr(self, "_subagents", None)
        if engine is None:
            return "Субагенты недоступны."
        try:
            from .tools.subagents import STATE_TITLES

            items = engine.list()
            stats = engine.stats()
        except Exception as e:  # noqa: BLE001 — трей не важнее работы
            return "Не смогла прочитать состояние субагентов (%s)." % e.__class__.__name__
        lines = [
            "Субагенты: всего %s, работают %s, готово %s."
            % (stats.get("total", 0), stats.get("running", 0), stats.get("done", 0))
        ]
        if not items:
            lines.append("Пока никого не запускала.")
            return "\n".join(lines)
        for report in items[:10]:
            state = STATE_TITLES.get(report.state, report.state)
            lines.append("- %s — %s, шагов %d" % (report.title, state, report.steps))
        return "\n".join(lines)

    # --- голос: кто обращается -------------------------------------------

    def _voice_module(self):
        """Модуль распознавания говорящего: одна точка загрузки (её подменяют тесты)."""
        from importlib import import_module

        return import_module(".voice_id", __package__)

    def _ensure_voice_instance(self):
        """Общий объект VoiceId: движок всё равно кэшируется в самом модуле."""
        instance = getattr(self, "_voice_instance", None)
        if instance is None:
            module = self._voice_module()
            instance = module.VoiceId(
                enabled=bool(self.settings.get("voice_id_enabled", True))
            )
            self._voice_instance = instance
        return instance

    def voice_id_instance(self):
        """Общий объект распознавания голоса (его же берёт инструмент voice_profile)."""
        return self._ensure_voice_instance()

    def _voice_thresholds(self, values) -> tuple:
        """Пороги голоса: из настроек, иначе — умолчания самого модуля голоса.

        Литеральные числа здесь были ловушкой: частичный словарь настроек
        (например, только voice_id_enabled) поднимал пороги до 0.75, а это край
        окна — на живом голосе свои фразы узнаются хуже. Поэтому берём
        DEFAULT_LOW/DEFAULT_HIGH у voice_id, а без модуля — из config.DEFAULTS.
        """
        fallback_low = float(DEFAULTS.get("voice_threshold_low", 0.60))
        fallback_high = float(DEFAULTS.get("voice_threshold_high", 0.75))
        try:
            module = self._voice_module()
            fallback_low = float(getattr(module, "DEFAULT_LOW", fallback_low))
            fallback_high = float(getattr(module, "DEFAULT_HIGH", fallback_high))
        except Exception:  # noqa: BLE001 — без модуля живут умолчания настроек
            pass
        try:
            low = float(values.get("voice_threshold_low", fallback_low))
            high = float(values.get("voice_threshold_high", fallback_high))
        except (TypeError, ValueError):
            return fallback_low, fallback_high
        return low, high

    def apply_voice_settings(self, settings=None) -> None:
        """Переносит настройки голоса в модуль. Ошибки не важнее работы Кары."""
        values = settings if isinstance(settings, dict) else self.settings
        try:
            instance = self.voice_id_instance()
        except Exception as e:  # noqa: BLE001 — без голоса Кара работает как раньше
            _log.warning("Распознавание голоса недоступно: %s", e.__class__.__name__)
            return
        try:
            instance.set_enabled(bool(values.get("voice_id_enabled", True)))
            low, high = self._voice_thresholds(values)
            if low < high:
                instance.set_thresholds(low, high)
        except Exception as e:  # noqa: BLE001 — настройки не должны ломать старт
            _log.warning("Настройки голоса не применились: %s", e.__class__.__name__)

    def apply_voice_policy(self, settings=None) -> None:
        """Переносит политику голоса (облако → клон → встроенный) в синтез.

        Настройки читаются из `local_voice` (off/fallback/always) и
        `local_voice_dir`. Компонент может отсутствовать — это штатно, поэтому
        никаких предупреждений: синтез просто идёт ступенью ниже.
        """
        values = settings if isinstance(settings, dict) else self.settings
        language = resolve_language(values)
        #: Уже загруженное распознавание переключаем на лету: язык — часть
        #: настроек, и менять его без перезапуска Кары удобнее.
        if getattr(self, "stt", None) is not None:
            try:
                self.stt.language = language
            except Exception:  # noqa: BLE001 — заглушки в проверках
                pass
        try:
            self.tts.set_language(language)
        except Exception as e:  # noqa: BLE001 — язык не важнее голоса
            _log.warning("Язык озвучки не применился: %s", e.__class__.__name__)
        if language == "en":
            #: Английский режим: локальный клон (F5-TTS_RUSSIAN) русский, поэтому в
            #: английском он выключен — говорит облачный английский голос или
            #: встроенный голос Windows (KARA_SAPI_LANG=en).
            try:
                self.tts.apply_local_voice("off", values.get("local_voice_dir", ""))
            except Exception as e:  # noqa: BLE001
                _log.warning("Политика голоса не применилась: %s", e.__class__.__name__)
            _log.info("Язык: английский — локальный клон (русский) выключен, голос английский")
            return
        try:
            self.tts.apply_local_voice(
                values.get("local_voice", "fallback"),
                values.get("local_voice_dir", ""),
            )
        except Exception as e:  # noqa: BLE001 — голос не важнее работы
            _log.warning("Политика локального голоса не применилась: %s", e.__class__.__name__)
            return
        if self.tts.local_voice != "off":
            _log.info(
                "Голос: облако%s, локальный клон%s",
                " выключено" if self.tts.local_voice == "always" else "",
                "" if self.tts.local_available() else " (компонент не найден — работаю как раньше)",
            )
            # Простой компонента: настройка и служба не должны расходиться.
            # В фоне — сохранение настроек не ждёт сеть; нет компонента или он
            # не знает /idle — просто живём дальше.
            self.tts.push_local_idle_async(values.get("local_voice_idle", 5))
            # И движок (xtts-v2 / f5-ru): старый компонент без /engine — не беда.
            self.tts.push_local_engine_async(values.get("local_voice_engine", "xtts-v2"))
            # Скорость речи и тембр: владелец крутит их из окна, а не правкой
            # файла компонента. Нет компонента или он старой сборки — просто
            # живём дальше, настройка уже сохранена.
            self.tts.push_local_tuning_async(
                values.get("local_voice_speed", 0.85),
                values.get("local_voice_timbre", "energetic"),
            )

    @staticmethod
    def _speaker_is_other(match) -> bool:
        return str(getattr(match, "verdict", "") or "") == "other"

    def _speaker_brief(self) -> str:
        """Короткая пометка говорящего для метки реплики: «говорит Хозяин».

        Пусто — метка остаётся только со временем (как было). Нужна потому, что
        инструкция в системном промпте не всегда перевешивает историю разговора:
        18.11.2026 голос опознали верно, а Кара всё равно ответила «Спасибо,
        Анна!». Пометка стоит на самой реплике — рядом с вопросом.
        """
        match = getattr(self, "_speaker", None)
        if match is None:
            return ""
        name = str(getattr(match, "name", "") or "").strip()
        if not name:
            return ""
        verdict = str(getattr(match, "verdict", "") or "")
        if verdict == "owner":
            return "говорит %s" % name
        if verdict == "unsure":
            return "похоже, говорит %s — неуверенно" % name
        return ""

    def _speaker_text(self) -> str:
        """Строка «кто обращается» для промпта. Пусто — блока нет (как раньше).

        ВАЖНО про вердикт: `owner` означает «голос уверенно совпал с ОДНИМ ИЗ
        сохранённых профилей», а НЕ «это хозяин». Профилей может быть несколько
        (у владельца — свой и жены), и когда говорила Анна, промпт получал
        «Обращается хозяин (уверенно), профиль: Анна» — прямое противоречие.
        Модель не знала, к кому относить факты, и путала людей (живая жалоба
        владельца 18.11.2026: «Путает»). Поэтому называем ЧЕЛОВЕКА; слово
        «хозяин» остаётся только там, где имени профиля нет вовсе.
        """
        match = getattr(self, "_speaker", None)
        if match is None:
            return ""
        verdict = str(getattr(match, "verdict", "") or "")
        name = str(getattr(match, "name", "") or "").strip()
        if verdict == "owner":
            if name:
                return (
                    "Обращается: %s — голос уверенно совпал с сохранённым профилем. "
                    "Говорит именно этот человек: факты о других людях из памяти на "
                    "него не переноси и не называй его чужим именем." % name
                )
            return "Обращается хозяин (уверенно)"
        if verdict == "other":
            return (
                "Голос не совпал ни с одним сохранённым профилем — говорит кто-то "
                "другой, не хозяин."
            )
        if verdict == "unsure":
            try:
                score = float(getattr(match, "score", 0.0) or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            if name:
                # Имя даём как ГИПОТЕЗУ: раньше тут было только число, и модель
                # гадала, кто говорит (171 такой ход в журнале, сходство 0.40–0.60).
                return (
                    "Похоже, обращается %s (сходство %.2f — неуверенно). Не утверждай "
                    "наверняка и не приписывай этому человеку факты о других." % (name, score)
                )
            return "Голос неуверенно опознан (сходство %.2f)" % score
        return ""

    async def identify_speaker(self, path: str):
        """Кто говорил в записи. None — проверять нечем (поведение как раньше).

        Вызывается в начале голосового хода, ДО распознавания речи: движок держит
        модель загруженной, отпечаток трёх секунд — около 0.14 с. Ожидание всё
        равно ограничено секундой: молчание пользователя хуже, чем «не знаю».

        Проверяем через СВОЙ объект VoiceId, а не через модульный identify_wav:
        у того внутренний экземпляр со своими порогами, и настройки владельца
        («реагировать только на хозяина», пороги) на него бы не влияли.
        """
        if not bool(self.settings.get("voice_id_enabled", True)):
            return None
        try:
            module = self._voice_module()
            instance = self.voice_id_instance()
            from .tools.voice import read_wav_pair
        except Exception as e:  # noqa: BLE001 — без модуля ход идёт как прежде
            _log.warning("Распознавание голоса недоступно: %s", e.__class__.__name__)
            return None
        loop = asyncio.get_running_loop()
        started = time.monotonic()
        try:
            pair = await loop.run_in_executor(executors.audio_pool(), read_wav_pair, path)
            if pair is None:
                return None
            match = await asyncio.wait_for(
                loop.run_in_executor(None, instance.identify, pair[0], pair[1]),
                VOICE_ID_TIMEOUT,
            )
        except asyncio.TimeoutError:
            _log.warning("Проверка голоса не уложилась в %.1f с", VOICE_ID_TIMEOUT)
            return None
        except Exception as e:  # noqa: BLE001 — identify не бросает, но бережёмся
            _log.warning("Проверка голоса не удалась: %s", e.__class__.__name__)
            return None
        # Имя профиля в журнал обязательно: без него «Голос: owner» скрывал, КТО
        # именно опознан, и жалобу «Кара путает нас с женой» нельзя было разобрать
        # по журналу (18.11.2026). Имя — личные данные, поэтому через log.content.
        speaker_name = str(getattr(match, "name", "") or "").strip()
        _log.info(
            "Голос: %s%s (%.2f с, сходство %.2f)",
            getattr(match, "verdict", "") or "?",
            " — профиль «%s»" % log.content(speaker_name) if speaker_name else "",
            time.monotonic() - started,
            float(getattr(match, "score", 0.0) or 0.0),
        )
        return match

    def _ignore_other_voices(self) -> bool:
        """Настройка «реагировать только на хозяина» (переключает владелец)."""
        return bool(self.settings.get("ignore_other_voices", False))

    def _note_other_speaker(self, match) -> None:
        """Журнал об отказе чужому голосу. Расшифровки чужой речи в записи НЕТ.

        Чужую речь мы вообще не распознаём: в журнал уходит только факт отказа,
        иначе в файле оседало бы то, что человек говорить не собирался.
        """
        try:
            from .tools import journal

            score = float(getattr(match, "score", 0.0) or 0.0)
            journal.record(
                "voice_id",
                {"verdict": "other", "score": round(score, 3)},
                "Запись не от хозяина: текст не расшифровывался и в модель не ушёл",
                mode="read",
            )
        except Exception as e:  # noqa: BLE001 — журнал не важнее ответа
            _log.warning("Журнал: отказ по голосу не записан (%s)", e.__class__.__name__)

    # --- голос: запись профиля -------------------------------------------

    def _enroll_active(self) -> bool:
        return getattr(self, "_enroll", None) is not None

    def start_voice_enrollment(self, name: str = "") -> str:
        """Просит собрать три записи (зовётся из инструмента, в рабочем потоке).

        Ждать три нажатия внутри вызова инструмента нельзя, поэтому запуск
        переносим в цикл событий и сразу отвечаем модели.
        """
        key = str(self.settings.get("ptt_key", "f9")).upper()
        if self._loop is None:
            return "Запись голоса сейчас недоступна — попробуй после перезапуска Кары."
        if self._enroll_active():
            return "Уже записываю голос: скажи фразу и отпусти %s." % key
        clean = " ".join(str(name or "").split()) or "Хозяин"
        try:
            self._loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self._enroll_begin(clean))
            )
        except RuntimeError as e:  # цикл уже закрывается
            return "Запись голоса сейчас недоступна (%s)." % e.__class__.__name__
        return (
            "Начала запись голоса «%s»: скажи три фразы по 3–5 секунд, каждая — "
            "обычное нажатие %s. Жду первую." % (clean, key)
        )

    async def _enroll_begin(self, name: str) -> None:
        self._enroll = {
            "name": name,
            "samples": [],
            "deadline": time.monotonic() + VOICE_ENROLL_TIMEOUT,
        }
        self._enroll_task = asyncio.ensure_future(self._enroll_watch())
        _log.info("Запись голоса: начали сбор %d записей", VOICE_ENROLL_SAMPLES)
        await self._enroll_prompt(1)

    async def _enroll_prompt(self, number: int) -> None:
        """Голосом и в окне: какую по счёту фразу ждём."""
        index = min(max(int(number), 1), len(VOICE_ENROLL_PHRASES)) - 1
        phrase = VOICE_ENROLL_PHRASES[index] % str(
            self.settings.get("ptt_key", "f9")
        ).upper()
        await self._send({"type": "chat_note", "text": phrase})
        try:
            await self.speak(phrase)
        except Exception as e:  # noqa: BLE001 — озвучка подсказки не критична
            _log.warning("Не удалось озвучить подсказку записи: %s", e.__class__.__name__)

    async def _enroll_watch(self) -> None:
        """Таймаут сбора: не собрали три записи — профиль не сохраняем."""
        try:
            await asyncio.sleep(VOICE_ENROLL_TIMEOUT)
        except asyncio.CancelledError:
            return
        if not self._enroll_active():
            return
        self._enroll = None
        self._enroll_task = None
        _log.info("Запись голоса: таймаут %.0f с, профиль не сохранён", VOICE_ENROLL_TIMEOUT)
        await self.notify_user(
            "Три записи собрать не удалось — голос не сохранён. Попробуй ещё раз.",
            voice=True,
        )

    async def _enroll_take(self, path: str) -> None:
        """Очередная запись для профиля: считаем её и просим следующую."""
        state = self._enroll
        if state is None:
            remove_wav(path)
            return
        from .tools.voice import read_wav_pair

        try:
            pair = await asyncio.to_thread(read_wav_pair, path)
        finally:
            remove_wav(path)
        if pair is None:
            await self.notify_user("Запись не читается — попробуй ещё раз.", voice=False)
            return
        seconds = float(pair[0].size) / float(pair[1] or 16000)
        if seconds < VOICE_ENROLL_MIN_SECONDS:
            # Короткую фразу не считаем образцом: иначе профиль выходит шумным и
            # потом не узнаёт хозяина (живая проверка 06.11.2026).
            await self.notify_user(
                "Фраза коротковата (%.1f с) — для отпечатка голоса нужно 3–5 секунд. "
                "Скажи, пожалуйста, ещё раз подлиннее." % seconds
            )
            return
        state["samples"].append(pair)
        count = len(state["samples"])
        if count < VOICE_ENROLL_SAMPLES:
            await self._enroll_prompt(count + 1)
            return
        name = state["name"]
        samples = list(state["samples"])
        self._enroll = None
        if self._enroll_task is not None:
            self._enroll_task.cancel()
            self._enroll_task = None
        try:
            result = await asyncio.to_thread(self.voice_id_instance().enroll, name, samples)
        except Exception as e:  # noqa: BLE001 — VoiceIdError уже говорит по-русски
            _log.warning("Профиль голоса не сохранён: %s", e.__class__.__name__)
            await self.notify_user("Голос не сохранён: %s" % (str(e) or e.__class__.__name__))
            return
        _log.info("Профиль голоса сохранён: %d записей", len(samples))
        await self.notify_user(result)

    def _tool_remember(self, args: dict) -> str:
        memory_mod = self._memory_module()

        action = str(args.get("action") or "add").strip().lower()
        if action == "list":
            facts = memory_mod.facts()
            if not facts:
                return "Пока ничего важного не запоминала."
            shown = facts[:MEMORY_LIST_LIMIT]
            text = "Я помню:\n" + "\n".join("- %s" % fact for fact in shown)
            if len(facts) > len(shown):
                # Без этой строки список выглядел бы полным, и Кара решала бы,
                # что помнит только показанное (память-то уже на 400 фактов).
                text += "\n…показаны первые %d из %d" % (len(shown), len(facts))
            return text
        if action == "add":
            text = str(args.get("text") or "").strip()
            if not text:
                return "Не поняла, что запомнить."
            result = memory_mod.add(text, section=str(args.get("section") or ""))
            # Прозрачность: пользователь должен видеть, что Кара записала.
            if result.startswith("Запомнила"):
                self._note_to_gui("Запомнила: %s" % text)
            return result
        if action == "recall":
            query = str(args.get("query") or "").strip()
            deep = bool(args.get("deep"))
            return memory_mod.recall(query, deep=deep)
        if action in ("replace", "forget"):
            find = str(args.get("find") or "").strip()
            if not find:
                return "Не поняла, о каком факте речь — назови фрагмент."
            if action == "forget":
                return memory_mod.forget(find)
            text = str(args.get("text") or "").strip()
            if not text:
                return "Не поняла, на что заменить."
            result = memory_mod.replace(find, text)
            if result.startswith("Запомнила") or "заменила" in result.lower():
                self._note_to_gui("Память обновлена: %s" % text)
            return result
        return "Не поняла действие памяти: нужно add, replace, forget, list или recall."

    def _save_dir(self) -> Path:
        """Папка для созданных файлов: Documents\\Кара (учитываем OneDrive)."""
        home = Path.home()
        candidates = [home / "Documents", home / "OneDrive" / "Documents", home / "Документы"]
        base = next((p for p in candidates if p.is_dir()), home / "Documents")
        target = base / SAVE_DIR_NAME
        try:
            # Создаём только при отсутствии и ничего не затираем: смена рабочей
            # папки не переносит и не удаляет прежние файлы.
            target.mkdir(parents=True, exist_ok=True)
        except OSError as e:  # noqa: BLE001 — проверит и подберёт _workdir
            _log.warning("Папку Кары не удалось подготовить (%s)", e.__class__.__name__)
        return target

    def _unique_path(self, directory: Path, name: str) -> Path:
        """Свободное имя в папке: «отчёт (2).docx» вместо перезаписи."""
        candidate = directory / name
        if not candidate.exists():
            return candidate
        stem, suffix = candidate.stem, candidate.suffix
        for index in range(2, 100):
            candidate = directory / ("%s (%d)%s" % (stem, index, suffix))
            if not candidate.exists():
                return candidate
        raise RuntimeError("слишком много файлов с таким именем")

    def _search_dirs(self) -> list:
        home = Path.home()
        dirs = [self._save_dir(), home / "Desktop", home / "Documents", home / "Downloads"]
        dirs.append(home / "OneDrive" / "Desktop")
        dirs.append(home / "OneDrive" / "Documents")
        seen = []
        for d in dirs:
            if d.is_dir() and d not in seen:
                seen.append(d)
        return seen

    #: Русские названия папок → реальные каталоги внутри профиля. Windows хранит
    #: их по-английски (Documents, Desktop, Downloads), а часть может быть
    #: перенесена в OneDrive — проверяем оба места.
    FOLDER_ALIASES = {
        "рабочий стол": ("Desktop", "OneDrive/Desktop"),
        "документы": ("Documents", "OneDrive/Documents"),
        "загрузки": ("Downloads",),
        "скачанное": ("Downloads",),
        "изображения": ("Pictures", "OneDrive/Pictures"),
        "музыка": ("Music",),
        "видео": ("Videos",),
    }

    def _alias_candidate(self, raw: str):
        """Путь, начатый с русского названия папки. Иначе None."""
        import re as _re

        head_tail = _re.split(r"[\\/]", raw, maxsplit=1)
        if len(head_tail) != 2:
            return None
        head, tail = head_tail[0].strip().lower(), head_tail[1]
        names = self.FOLDER_ALIASES.get(head)
        if not names:
            return None
        home = Path.home()
        for name in names:
            candidate = home / name / tail
            try:
                if candidate.is_file():
                    return candidate, ""
            except OSError:
                continue
        return None

    #: Насколько глубоко заглядывать во вложенные папки известных каталогов.
    SEARCH_DEPTH = 4
    #: Сколько файлов просматривать на каждом уровне (защита от гигантских папок).
    SEARCH_LIMIT = 4000

    def _search_nested(self, raw: str) -> list:
        """Ищет файл по имени во вложенных папках известных каталогов.

        Уровни перебираем по одному и останавливаемся на первом, где что-то
        нашлось: так поиск остаётся предсказуемым по времени.
        """
        wanted = raw.lower()
        for depth in range(1, self.SEARCH_DEPTH + 1):
            pattern = "/".join(["*"] * depth)
            found = []
            seen = 0
            for root in self._search_dirs():
                if not root.is_dir():
                    continue
                try:
                    items = list(root.glob(pattern))
                except OSError:
                    continue
                for path in items:
                    seen += 1
                    if seen > self.SEARCH_LIMIT:
                        break
                    try:
                        if path.is_file() and path.name.lower() == wanted:
                            found.append(path)
                    except OSError:
                        continue
            if found:
                return found
        return []

    def _resolve_file(self, name: str, allowed: set):
        """Ищет файл по имени: полный путь или поиск в понятных папках.

        Возвращает (путь, "") либо (None, текст для модели). Рекурсии по всему
        диску нет намеренно: искать файлы по всей системе — не дело голосового
        ассистента, а пользователю нужен предсказуемый результат.
        """
        raw = (name or "").strip().strip('"')
        if not raw:
            return None, "Не поняла, какой файл нужен — назови имя."
        candidate = Path(raw)
        if candidate.is_file():
            if candidate.suffix.lower() not in allowed:
                return None, "Это не тот тип файла: нужен %s." % ", ".join(sorted(allowed))
            return candidate, ""
        if candidate.is_absolute():
            # Абсолютный путь, а файла по нему нет. Если путь похож на выдуманный
            # чужой профиль — либо ведём файл в рабочую папку (хвост
            # «Documents\Kara\<файл>»), либо объясняем человеку, что папки нет
            # (вместо «[WinError 5] Отказано в доступе»).
            from .tools import builtin as builtin_mod

            workdir = self._workdir()
            fixed, note = builtin_mod.fix_guessed_path(raw, workdir)
            if fixed is None:
                if note:
                    self.note_problem("Модель назвала выдуманный путь: %s" % raw)
                    return None, builtin_mod.no_such_folder(raw, workdir)
                return None, "Файл не найден: %s" % raw
            if fixed.is_file() and fixed.suffix.lower() in allowed:
                _log.info("Выдуманный путь %s → %s", raw, fixed)
                return fixed, ""
            if note:
                # Подмена была, но файла в рабочей папке нет: говорим прямо.
                return None, builtin_mod.no_such_folder(raw, workdir)
            return None, "Файл не найден: %s" % raw
        # «Документы\Личное\файл.docx»: пользователь называет папку по-русски, а
        # реальная папка называется Documents (и может лежать в OneDrive).
        aliased = self._alias_candidate(raw)
        if aliased is not None:
            return aliased
        matches = []
        for directory in self._search_dirs():
            try:
                for item in directory.glob("*"):
                    if item.is_file() and item.name.lower() == raw.lower():
                        matches.append(item)
            except OSError:
                continue
        if not matches:
            # Вложенные папки: файл «Документы\Личное\…» по имени не находился,
            # хотя лежал в «Документах» (живая проверка 04.11.2026).
            matches = self._search_nested(raw)
        if not matches:
            return (
                None,
                "Файл «%s» не найден: смотрела Документы (и вложенные папки до %d уровней), "
                "рабочий стол и загрузки. Если файл в другом месте — назови полный путь."
                % (raw, self.SEARCH_DEPTH),
            )
        if len(matches) > 1:
            return None, "Нашла несколько файлов с таким именем: %s. Уточни, какой нужен." % "; ".join(
                str(m) for m in matches[:5]
            )
        if matches[0].suffix.lower() not in allowed:
            return None, "Это не тот тип файла: нужен %s." % ", ".join(sorted(allowed))
        return matches[0], ""

    #: Инструменты, чей технический вывод стоит показать в окне отдельно от речи.
    TECH_OUTPUT_TOOLS = ("run_command",)

    def _show_tool_output(self, name: str, result: str) -> None:
        """Технический вывод инструмента — в окно (и в журнал), но не в речь.

        Голосом Кара говорит только итог; подробности пользователь читает в окне:
        иначе ответ команды подставляется в реплику и произносится вслух
        (живая жалоба владельца 05.11.2026).
        """
        if name not in self.TECH_OUTPUT_TOOLS:
            return
        text = str(result or "").strip()
        if not text:
            return
        limit = 1500
        if len(text) > limit:
            text = text[:limit] + "\n… (обрезано)"
        self._note_to_gui("Вывод команды:\n" + text)

    def _note_to_gui(self, text: str) -> None:
        """Сообщение в окно из рабочего потока инструмента."""
        loop = self._loop
        if loop is None or loop.is_closed() or not self.bridge.has_clients():
            return
        try:
            asyncio.run_coroutine_threadsafe(
                self.bridge.send({"type": "chat_note", "text": text}), loop
            )
        except Exception:  # noqa: BLE001 — сообщение в окно не важнее результата
            pass

    def note_problem(self, what: str, detail: str = "") -> None:
        """Записывает сбой инструмента в журнал, который видит пользователь.

        Кара сама попросила такое: «если инструмент отказывает, я не могу отложить
        это и пересказать позже — жалоба живёт только внутри одного разговора».
        Файл лежит рядом с памятью и открывается из трея.
        """
        try:
            path = paths.resolve("problems.md")
            # Метку времени берём у общего «сейчас» (core/clock.py), чтобы в
            # журнале проблем и в промпте была одна и та же дата.
            stamp = clock.stamp("%d.%m.%Y %H:%M")
            line = "- %s — %s%s" % (
                stamp,
                " ".join(str(what or "сбой").split()),
                (": " + " ".join(str(detail).split()[:20])) if detail else "",
            )
            if not path.exists():
                path.write_text(
                    "# Журнал проблем Кары\n#\n"
                    "# Сюда попадают отказы инструментов: что не получилось и когда.\n"
                    "# Файл можно править руками; пункт трея «Журнал проблем…» показывает его в окне.\n\n",
                    encoding="utf-8",
                )
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception as e:  # noqa: BLE001 — журнал не важнее самого действия
            _log.debug("Журнал проблем недоступен: %s", e.__class__.__name__)

    # --- инструменты: доступ, диспетчер, аварийный стоп ----------------------

    def _access_mode(self) -> str:
        """Текущий режим доступа. Меняет ТОЛЬКО пользователь (трей/настройки).

        Неизвестное значение откатываем в САМУЮ ОГРАНИЧЕННУЮ ступень — «только
        чтение», а не в песочницу: если человек выбрал read, откат в sandbox был
        бы расширением прав (запись разрешена). Ограничение терять нельзя, даже
        когда настройки поправили в обход валидации.
        """
        from .tools import MODE_ORDER, MODE_READ

        mode = str(self.settings.get("access_mode") or "").strip().lower()
        if mode not in MODE_ORDER:
            _log.warning("Неизвестный режим доступа %r — беру «только чтение»", mode)
            self.settings["access_mode"] = MODE_READ
            return MODE_READ
        return mode

    def _forbidden_workdir(self, directory: Path) -> str:
        """Почему папка не годится как рабочая (пустая строка — годится).

        Корень профиля и корень диска Windows не даёт использовать для работы —
        команды падали там с «Отказано в доступе» ещё до чтения файлов (живая
        жалоба владельца). Служебная папка Кары (%LOCALAPPDATA%\\Kara) — это её
        данные: память, история, профили голоса. Рабочей папкой их делать нельзя,
        и правка рабочей папки их не касается вовсе.
        """
        try:
            resolved = directory.expanduser().resolve()
        except OSError:
            return "путь не читается"
        home = Path.home()
        try:
            home = home.resolve()
        except OSError:
            pass
        if resolved == home:
            return "это корень профиля"
        if resolved.parent == resolved:
            return "это корень диска"
        try:
            data = paths.DATA_DIR.resolve()
        except OSError:
            data = None
        if data is not None and resolved == data:
            return "это служебная папка Кары с памятью и историей"
        return ""

    def _workdir_problem(self, directory: Path) -> str:
        """Пустая строка — в папке можно работать; иначе причина отказа.

        Проверка НЕразрушающая: создаём в проверяемой папке один временный файл
        со случайным именем, читаем его и удаляем только его. Ничего другого не
        трогаем: ни данные Кары, ни файлы пользователя, ни саму папку.
        """
        reason = self._forbidden_workdir(directory)
        if reason:
            return reason
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            return "папку не удалось создать"
        probe = directory / (WORKDIR_PROBE_PREFIX + uuid.uuid4().hex)
        try:
            probe.write_text("kara", encoding="utf-8")
            probe.read_text(encoding="utf-8")
        except OSError:
            return "Windows не разрешает чтение или запись"
        finally:
            try:
                probe.unlink()
            except OSError:
                pass
        return ""

    def _default_workdirs(self) -> list:
        """Папки Кары по умолчанию: Documents\\Кара, затем %USERPROFILE%\\Kara."""
        dirs = [self._save_dir()]
        fallback = Path.home() / SAVE_DIR_NAME
        if fallback not in dirs:
            dirs.append(fallback)
        return dirs

    def _warn_workdir(self, raw: str, chosen: Path, problem: str) -> None:
        """Один раз на настройку объясняем в окне, почему папка заменена."""
        if getattr(self, "_workdir_warned", None) == raw:
            return
        self._workdir_warned = raw
        _log.warning("Рабочая папка заменена на %s (%s)", chosen, problem)
        self._note_to_gui(
            "В папке «%s» Windows не разрешает работу. Взяла «%s»: выберите другую "
            "папку в «Настройки…» → «Доступ» или нажмите там «По умолчанию»."
            % (raw, chosen)
        )

    def _workdir_text(self) -> str:
        """Рабочая папка строкой для промпта: настоящая, из одного резолвера.

        Пустая строка (папка ещё не разобрана) — блок в промпт не добавляется.
        """
        try:
            return str(self._workdir())
        except Exception as e:  # noqa: BLE001 — промпт важнее папки
            _log.warning("Рабочая папка для промпта не разобрана: %s", e.__class__.__name__)
            return ""

    def _soul_text(self) -> str:
        """Текст души для промпта: пусто, если файла нет или он не читается.

        Одна точка чтения: сюда же смотрит инструмент `soul`, а кэш в core/soul.py
        сам подхватывает правки руками (сверка по mtime и размеру).
        """
        try:
            return soul.load(workdir=self._workdir())
        except Exception as e:  # noqa: BLE001 — душа не важнее ответа
            _log.warning("Душа не прочитана: %s", e.__class__.__name__)
            return ""

    def soul_tool(self, args: dict, ctx=None) -> str:
        """Инструмент `soul`: дописать, прочитать или переписать свою душу.

        Запись идёт БЕЗ подтверждения — владелец: «Кара дописывает себя сама, по
        ходу разговора». Но не без ведома: после каждой записи заметка в окне с
        тем, что прибавилось, и запись в журнал. Копию для отката делает сам
        core/soul.py.
        """
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "read").strip().lower()
        text = str(args.get("text") or "").strip()
        section = args.get("section")
        workdir = self._workdir()
        try:
            before = soul.read_full(workdir=workdir)
            if action == "read":
                if not before.strip():
                    return "Душа пока пуста: файл %s ещё не создан." % soul.SOUL_NAME
                return before
            if action == "add":
                if not text:
                    return "Нечего дописывать: передай text."
                result = soul.append(text, section=section, workdir=workdir)
            elif action == "replace":
                if not text:
                    return "Нечего записывать: передай text."
                result = soul.replace(text, workdir=workdir)
            else:
                return "Не поняла действие: нужно add, read или replace."
        except soul.SoulError as e:
            return str(e)
        wrote = soul.read_full(workdir=workdir) != before
        if not wrote:
            # Место кончилось: soul.py вернул инструкцию уплотнить — файл не тронут.
            return result
        short = text if len(text) <= 120 else text[:119] + "…"
        what = "Дописала в душу: «%s»" % short if action == "add" else "Переписала душу целиком"
        self._note_to_gui(what)
        self._journal_soul(action, section, short)
        _log.info("Душа изменена (%s, %d символов)", action, len(text))
        return result

    def _journal_soul(self, action: str, section, text: str) -> None:
        """Запись в журнал: видно, что именно прибавилось в душе."""
        try:
            from .tools import journal

            journal.record(
                "soul",
                {"action": action, "section": str(section or ""), "text": text},
                "Душа обновлена: %s" % text,
                mode="sandbox",
            )
        except Exception as e:  # noqa: BLE001 — журнал не важнее записи
            _log.warning("Журнал: правка души не записана (%s)", e.__class__.__name__)

    def _sync_process_cwd(self, directory: Path) -> None:
        """Ставит текущую папку процесса в рабочую папку Кары.

        Раньше cwd ядра наследовался от лаунчера (например, корень профиля), и
        любой запуск БЕЗ явного cwd падал с «Отказано в доступе» — живая жалоба
        владельца. Ничего не переносим и не удаляем: меняем только текущую папку
        процесса. Приложение работает с абсолютными путями (paths.*), поэтому
        смена cwd безопасна.
        """
        try:
            current = Path.cwd()
        except OSError:
            current = None
        if current == directory:
            return
        try:
            os.chdir(str(directory))
            _log.info("Текущая папка процесса: %s", directory)
        except OSError as e:  # noqa: BLE001 — папка проверена выше, но всякое бывает
            _log.warning(
                "Не удалось сделать текущей папкой %s (%s)",
                directory,
                e.__class__.__name__,
            )

    def _workdir(self) -> Path:
        """Рабочая папка: проверенная и пригодная для работы (одна точка).

        Все вызовы (инструменты, диспетчер, показ пути в настройках) получают
        отсюда уже проверенный путь. Корень профиля, корень диска и служебная
        папка Кары рабочей быть не могут; недоступную папку заменяем на папку
        Кары и объясняем это в окне. Ответ запоминается на время действия
        настройки: при старте и при смене папки проверка выполняется заново.
        """
        raw = str(self.settings.get("workdir") or "").strip()
        cache = getattr(self, "_workdir_cache", None)
        if cache is not None and cache[0] == raw:
            return cache[1]
        candidates = [Path(raw)] if raw else []
        candidates.extend(self._default_workdirs())
        chosen = None
        problem = ""
        for candidate in candidates:
            try:
                issue = self._workdir_problem(candidate)
            except Exception as e:  # noqa: BLE001 — папка не повод падать
                issue = "папка недоступна (%s)" % e.__class__.__name__
            if not issue:
                chosen = candidate
                break
            if not problem:
                problem = "%s — %s" % (candidate, issue)
        if chosen is None:
            # Ничего не подошло: отдаём папку по умолчанию как есть — падать
            # из-за папки нельзя, инструменты сами скажут, если не смогут.
            chosen = self._default_workdirs()[-1]
            try:
                chosen.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        if raw and chosen != Path(raw):
            self._warn_workdir(raw, chosen, problem)
        self._workdir_cache = (raw, chosen)
        # Держим cwd процесса в рабочей папке: тогда запуск без явного cwd
        # безопасен (см. _sync_process_cwd).
        self._sync_process_cwd(chosen)
        return chosen

    def _tools(self):
        """Диспетчер инструментов: создаётся один раз и живёт до перезапуска."""
        dispatcher = getattr(self, "_dispatcher", None)
        if dispatcher is not None:
            return dispatcher
        from .tools.dispatch import Dispatcher, ToolContext

        self._dispatcher = Dispatcher(
            ToolContext(
                workdir=self._workdir(),
                mode=self._access_mode(),
                confirm=self.request_confirm,
                user_asked=getattr(self, "_user_asked", False),
                allow_outside=bool(self.settings.get("allow_outside_paths")),
                cancelled=lambda: self._tools_stopped,
                register_process=self._register_tool_process,
                unregister_process=self._unregister_tool_process,
                extra={
                    # Разрешение на запись в открытый документ заранее
                    # (галочка в настройках): без него спрашиваем.
                    "confirm_live_edit": bool(
                        self.settings.get("confirm_live_edit", True)
                    ),
                    "harness_enabled": bool(self.settings.get("harness_enabled", False)),
                },
            )
        )
        return self._dispatcher

    def _register_tool_process(self, proc) -> None:
        self._tool_process = proc

    def _unregister_tool_process(self, proc) -> None:
        if getattr(self, "_tool_process", None) is proc:
            self._tool_process = None

    def emergency_stop(self, reason: str = "пользователь") -> None:
        """Аварийный стоп: немедленно прекращает выполнение инструментов."""
        self._tools_stopped = True
        dispatcher = getattr(self, "_dispatcher", None)
        if dispatcher is not None:
            dispatcher.stop(reason)
        # Субагенты работают в своих потоках со своими диспетчерами: общий стоп у
        # них не сработает, поэтому просим движок остановить всех.
        subagents = getattr(self, "_subagents", None)
        if subagents is not None:
            try:
                stopped = subagents.cancel_all()
                if stopped:
                    _log.info("Аварийный стоп: остановлено субагентов — %d", stopped)
            except Exception as e:  # noqa: BLE001 — стоп важнее уборки
                _log.warning("Субагенты не остановлены: %s", e.__class__.__name__)
        proc = getattr(self, "_tool_process", None)
        if proc is not None:
            try:
                from .tools.dispatch import _kill_tree

                _kill_tree(proc)
            except Exception:  # noqa: BLE001
                pass
        _log.warning("Аварийный стоп Кары (%s)", reason)
        self.note_problem("Аварийный стоп: выполнение инструментов прекращено")

    def clear_emergency_stop(self) -> None:
        """Снимает аварийный стоп, когда пользователь снова разрешил работу."""
        self._tools_stopped = False
        dispatcher = getattr(self, "_dispatcher", None)
        if dispatcher is not None:
            dispatcher.resume()

    async def do_emergency_stop(self) -> None:
        """Стоп по просьбе окна (двойной Esc) или трея: глушим и отвечаем."""
        self.emergency_stop("пользователь")
        await self._send({"type": "chat_note", "text": "Стоп! Выполнение прекращено."})
        await self._idle()

    def show_journal(self) -> None:
        """Отдаёт в окно читаемый журнал действий (пункт трея)."""
        try:
            from . import tools as tools_package  # noqa: F401
            from .tools import journal as journal_module

            text = journal_module.describe(40)
        except Exception as e:  # noqa: BLE001
            _log.warning("Журнал недоступен: %s", e.__class__.__name__)
            text = "Журнал пока недоступен."
        self._note_to_gui("Журнал действий: см. окно чата")
        payload = self._chat_show_payload("Журнал действий Кары", text, [])
        asyncio.run_coroutine_threadsafe(self.bridge.send(payload), self._loop)

    def _tool_read_document(self, args: dict) -> str:
        docs_mod = self._docs_module()

        path, err = self._resolve_file(str(args.get("name") or ""), DOCX_EXTS | XLSX_EXTS | {".pdf", ".txt", ".md", ".csv"})
        if path is None:
            return err
        text = docs_mod.read_document(str(path))
        _log.info("Прочитала документ: %s (%d символов)", path.name, len(text))
        return "Файл %s:\n%s" % (path.name, text)

    def _tool_create_document(self, args: dict) -> str:
        docs_mod = self._docs_module()

        file_name = Path(str(args.get("file_name") or "").strip()).name
        content = str(args.get("content") or "")
        if not file_name or not content.strip():
            return "Нужны имя файла и текст документа."
        suffix = Path(file_name).suffix.lower()
        if suffix not in CREATE_EXTS:
            return "Пока умею создавать только .docx и .pdf."
        # Оформление и шаблон проверяем ДО подтверждения: незачем спрашивать
        # разрешение, если аргументы всё равно неверные.
        spec, spec_error = self._format_spec_arg(args)
        if spec_error:
            return spec_error
        template = args.get("template")
        if isinstance(template, str) and template.strip():
            template = template.strip()
            if template.lower() != "gost" and not Path(template).expanduser().is_file():
                return "Шаблон «%s» не найден: нужен \"gost\" или путь к .docx." % template
        else:
            template = None
        # ГОСТ: template="gost" или format со style="gost".
        is_gost = (template or "").lower() == "gost" or self._gost_requested(spec)
        raw_title_page = args.get("title_page")
        if is_gost and raw_title_page is None:
            # Владелец: «пусть просто спросит... если нет — оставит пустым».
            # Модель забыла спросить/передать — ставим ПУСТОЙ титул, без заглушек.
            raw_title_page = "empty"
        title_page = None
        if raw_title_page is not None:
            try:
                title_page = docs_mod.normalize_title_page(raw_title_page)
            except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
                return "Титульный лист не принят: %s" % self._error_text(e)
        if title_page is not None and not is_gost:
            return (
                "Титульный лист бывает только у ГОСТ-шаблона: укажи template=\"gost\" "
                "или не передавай title_page."
            )
        directory = self._save_dir()
        target = self._unique_path(directory, file_name)
        if not self.request_confirm(
            "Создать файл «%s» в папке «%s»?" % (target.name, directory.name), "file_write"
        ):
            return "Пользователь не разрешил запись — файл не создан."
        title = str(args.get("title") or "")
        # Модель иногда повторяет заголовок в теле документа — тогда он вставал
        # дважды. Убираем первую строку-заголовок, дословно совпадающую с title.
        content = _drop_duplicate_title(content, title)
        blocks = markup_to_blocks(content)
        if suffix == ".docx":
            try:
                if spec or template or title_page is not None:
                    # Параметры передаём только когда они реально заданы: так
                    # прежние вызовы (и их заглушки в тестах) не меняются.
                    kwargs = {}
                    if spec or template:
                        kwargs["format"] = spec
                        kwargs["template"] = template
                    if title_page is not None:
                        kwargs["title_page"] = title_page
                    docs_mod.create_docx(str(target), title, blocks, **kwargs)
                else:
                    docs_mod.create_docx(str(target), title, blocks)
            except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
                _log.warning("Документ не создан: %s", e.__class__.__name__)
                return "Не смогла создать документ: %s" % self._error_text(e)
        else:
            docs_mod.pdf_from_html(markup_to_html(content, title), str(target))
        _log.info("Создала документ: %s (%d КБ)", target.name, target.stat().st_size // 1024)
        self._note_to_gui("Файл сохранён: %s" % target)
        note = ""
        if suffix == ".docx" and spec:
            note = " Оформление: %s." % self._format_summary(spec)
        if suffix == ".docx" and (template or is_gost):
            note += " Шаблон: %s." % (
                "ГОСТ" if is_gost else Path(template).name
            )
            note += " " + self._title_page_note(title_page)
        if suffix == ".pdf" and (spec or template):
            note = " Оформление и ГОСТ задаются только для .docx: PDF печатается как есть."
        return "Файл создан: %s%s" % (target, note)

    @staticmethod
    def _gost_requested(spec) -> bool:
        """format со style="gost" — просьба оформить по ГОСТ."""
        if not isinstance(spec, dict):
            return False
        return str(spec.get("style", "")).strip().lower() in ("gost", "гост")

    @staticmethod
    def _title_page_note(title_page) -> str:
        """Человеческая пометка про титульный лист для ответа модели."""
        if title_page is None:
            return "Титульный лист — как в шаблоне."
        if title_page == "none":
            return "Титульного листа нет."
        if title_page == "empty":
            return "Титульный лист пустой — впишете сами в Word."
        if title_page == "placeholders":
            return "Титульный лист с заглушками — не забудьте заменить."
        if isinstance(title_page, dict):
            filled = [value for value in title_page.values() if str(value or "").strip()]
            return "Титульный лист заполнен: %d поля(ей)." % len(filled)
        return "Титульный лист задан."

    def _tool_format_document(self, args: dict) -> str:
        """Оформление готового документа Word (шрифт, поля, нумерация, содержание)."""
        docs_mod = self._docs_module()

        path, err = self._resolve_file(str(args.get("name") or ""), DOCX_EXTS)
        if path is None:
            return err
        spec, spec_error = self._format_spec_arg(args)
        if spec_error:
            return spec_error
        if not spec:
            return (
                "Скажи, как оформить документ: шрифт, кегль, поля, интервал, "
                "нумерацию заголовков, содержание."
            )
        via = str(args.get("via") or "auto").strip().lower()
        if via not in ("auto", "python", "word"):
            return "via бывает auto, python или word."
        # Word нужен только для автосодержания и номеров страниц: если его нет,
        # всё равно оформляем (python-docx), но честно говорим про поля.
        want_fields = bool(args.get("update_fields")) or via == "word"
        word_ok = self._word_available() if want_fields else False
        backup = self._unique_path(path.parent, "%s (бэкап)%s" % (path.stem, path.suffix))
        if not self.request_confirm(
            "Оформить документ «%s»? Рядом сохраню копию для отката." % path.name, "file_write"
        ):
            return "Пользователь не разрешил оформление — файл не изменён."
        try:
            shutil.copy2(path, backup)
            docs_mod.format_docx(str(path), spec)
        except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            _log.warning("Оформление не удалось: %s", e.__class__.__name__)
            return "Не смогла оформить документ: %s" % self._error_text(e)
        _log.info("Документ оформлен: %s", path.name)
        self._note_to_gui("Документ оформлен: %s" % path)
        pieces = [
            "Готово. Оформила «%s» (%s)." % (path.name, self._format_summary(spec)),
            "Копия для отката: %s." % backup.name,
        ]
        if want_fields:
            if word_ok:
                _ok, note = self._word_update_fields(path)
                pieces.append(note + ".")
            else:
                pieces.append(
                    "Word не найден — автосодержание и номера страниц обновятся, "
                    "когда документ откроют в Word (F9)."
                )
        return " ".join(pieces)

    def _tool_edit_document(self, args: dict) -> str:
        docs_mod = self._docs_module()

        path, err = self._resolve_file(str(args.get("name") or ""), DOCX_EXTS)
        if path is None:
            return err
        find = str(args.get("find") or "")
        replace = str(args.get("replace") or "")
        append = str(args.get("append") or "")
        clear_all = bool(args.get("clear"))
        spec, spec_error = self._format_spec_arg(args)
        if spec_error:
            return spec_error
        want_fields = bool(args.get("update_fields"))
        if not find and not append and not clear_all and not spec:
            return (
                "Скажи, что изменить: что заменить, что дописать, что очистить "
                "или как оформить документ."
            )
        edits = []
        if clear_all:
            # «Вычистить документ»: убираем тело целиком, чтобы собрать заново.
            edits.append({"op": "clear", "what": str(args.get("clear") or "all")})
        if find:
            edits.append({"op": "replace", "find": find, "replace": replace})
        if append:
            edits.append({"op": "append_paragraph", "text": append})
        # Решение владельца: правим САМ файл (у большинства программ есть свой
        # откат, лишние копии только мешают работать вместе). Копию для отката
        # всё равно кладём рядом — это и есть «свой откат» у Кары.
        # Отдельный файл можно попросить явно: as_copy=true.
        in_place = not bool(args.get("as_copy"))
        if in_place:
            backup = self._unique_path(path.parent, "%s (бэкап)%s" % (path.stem, path.suffix))
            if not self.request_confirm(
                "Изменить сам файл «%s»? Рядом сохраню копию для отката." % path.name, "file_write"
            ):
                return "Пользователь не разрешил правку — ничего не изменила."
            tmp = self._unique_path(path.parent, "%s (правка)%s" % (path.stem, path.suffix))
            docs_mod.edit_docx(str(path), str(tmp), edits)
            shutil.copy2(path, backup)
            os.replace(str(tmp), str(path))
            note = self._apply_format_to_file(path, spec)
            _log.info("Правка на месте: %s (бэкап %s)", path.name, backup.name)
            self._note_to_gui("Документ обновлён: %s" % path)
            tail = self._fields_note(path) if want_fields else ""
            return "Готово. Файл обновлён на месте: %s (для отката рядом: %s).%s%s" % (
                path, backup.name, note, tail
            )
        target = self._unique_path(path.parent, "%s (Кара)%s" % (path.stem, path.suffix))
        if not self.request_confirm(
            "Изменить копию «%s»? Исходный файл останется как есть." % path.name, "file_write"
        ):
            return "Пользователь не разрешил правку — ничего не изменила."
        docs_mod.edit_docx(str(path), str(target), edits)
        note = self._apply_format_to_file(target, spec)
        _log.info("Правка документа сохранена в копию: %s", target.name)
        self._note_to_gui("Правка сохранена: %s" % target)
        tail = self._fields_note(target) if want_fields else ""
        return "Готово. Правка в копии: %s (исходный файл не менялся).%s%s" % (target, note, tail)

    def _fields_note(self, path) -> str:
        """Хвост ответа про автосодержание: обновляем через Word, если он есть."""
        if not self._word_available():
            return (
                " Word не найден — автосодержание и номера страниц обновятся, "
                "когда документ откроют в Word (F9)."
            )
        _ok, note = self._word_update_fields(path)
        return " " + note + "."

    def _office_download(self) -> str:
        """Скачивает офисный движок В ФОНЕ: 295 МБ нельзя качать внутри хода.

        Ход голосовой: пока идёт скачивание, Кара должна отвечать и слушать, а не
        замирать на минуту. Поэтому запускаем задачу и сразу говорим человеку.
        """
        from . import office as office_mod

        ok, why = office_mod.available()
        if not ok:
            return why
        if office_mod.runtime_ready():
            return "Офисный движок уже скачан и готов."
        loop = getattr(self, "_loop", None)
        if loop is None:
            return "Скачивание сейчас недоступно — попробуй после перезапуска Кары."
        try:
            asyncio.run_coroutine_threadsafe(
                office_mod.download_in_background(self.notify_user), loop
            )
        except Exception as e:  # noqa: BLE001 — не начали, так скажем честно
            _log.warning("Скачивание офисного движка не запустилось: %s", e.__class__.__name__)
            return "Не смогла начать скачивание: %s" % e.__class__.__name__
        return (
            "Скачиваю офисный движок (295 МБ, разово) в фоне — это займёт минуту-другую. "
            "Скажу, когда будет готово, и тогда посчитаю."
        )

    def _tool_office(self, args: dict) -> str:
        """Локальный офисный движок: формулы, PDF, картинки страниц.

        Работает БЕЗ Excel, без модели и без интернета (19.11.2026). Результат
        всегда ложится в НОВЫЙ файл рядом с исходным: файл владельца не трогаем —
        движок вообще отказывается писать в существующий путь, и это к лучшему.
        """
        from . import office as office_mod

        action = str(args.get("action") or "").strip().lower()
        if action == "download":
            return self._office_download()
        if action not in ("recalculate", "to_pdf", "preview"):
            return "Не поняла действие: нужно recalculate, to_pdf, preview или download."
        raw = str(args.get("name") or "").strip()
        # Word, таблицы и PDF: переводить и рисовать можно любой из них.
        allowed = XLSX_EXTS if action == "recalculate" else (DOCX_EXTS | XLSX_EXTS | {".pdf"})
        path, err = self._resolve_file(raw, allowed)
        if path is None or not path.is_file():
            return err or "Файл не найден: %s" % raw
        folder = path.parent
        try:
            if action == "recalculate":
                target = self._unique_path(folder, "%s (посчитано).xlsx" % path.stem)
                return office_mod.recalculate(str(path), str(target))
            if action == "to_pdf":
                target = self._unique_path(folder, "%s.pdf" % path.stem)
                return office_mod.convert(str(path), str(target))
            target = self._unique_path(folder, "%s — страницы" % path.stem)
            dpi = int(args.get("dpi") or office_mod.RENDER_DPI)
            return office_mod.render_images(str(path), str(target), dpi=dpi)
        except office_mod.OfficeError as e:
            return str(e)
        except Exception as e:  # noqa: BLE001 — движок не важнее разговора
            _log.warning("Офисная операция %s не удалась: %s", action, e.__class__.__name__)
            return "Офисная операция не удалась: %s" % e.__class__.__name__

    def _tool_excel(self, args: dict) -> str:
        docs_mod = self._docs_module()

        action = str(args.get("action") or "read").strip().lower()
        path, err = self._resolve_file(str(args.get("name") or ""), XLSX_EXTS)
        exists = path is not None and path.is_file() if path is not None else False
        if action == "read":
            if path is None:
                return err
            return docs_mod.xlsx_read(str(path), args.get("sheet"), args.get("cell_range"))
        if action != "write":
            return "Не поняла действие: нужно read или write."
        cells = args.get("cells")
        if not isinstance(cells, dict) or not cells:
            return "Для записи нужен объект cells: адрес ячейки → значение."
        sheet_format = args.get("format")
        if sheet_format is not None and not isinstance(sheet_format, dict):
            return "format таблицы должен быть объектом оформления."
        sheet = str(args.get("sheet") or "").strip()
        if path is not None and exists and not sheet:
            # Лист не назван, а файл существует: показать содержимое и спросить имя,
            # иначе можно случайно создать второй лист рядом с исходным.
            preview = docs_mod.xlsx_read(str(path))
            return "Уточни имя листа — вот что есть в файле:\n%s" % preview
        if path is None and not sheet:
            sheet = "Sheet1"
        if path is None:
            directory = self._save_dir()
            path = self._unique_path(directory, Path(str(args.get("name"))).name)
        target = path
        # См. edit_document: по умолчанию пишем в тот же файл, рядом копия для
        # отката; отдельный файл — только по явной просьбе (as_copy=true).
        in_place = not bool(args.get("as_copy"))
        if exists and not in_place:
            # По умолчанию правим копию рядом с оригиналом, не сам файл.
            target = self._unique_path(path.parent, "%s (Кара)%s" % (path.stem, path.suffix))
        backup = None
        if exists and in_place:
            # Совместная работа: пишем в тот же файл, но сначала кладём копию.
            backup = self._unique_path(path.parent, "%s (бэкап)%s" % (path.stem, path.suffix))
        if not self.request_confirm(
            "Записать данные в «%s»?" % target.name, "file_write"
        ):
            return "Пользователь не разрешил запись — таблица не изменена."
        if exists and backup is not None:
            shutil.copy2(path, backup)
        elif exists and target != path:
            shutil.copy2(path, target)
        try:
            if sheet_format is not None:
                docs_mod.xlsx_write(str(target), sheet, cells, format=sheet_format)
            else:
                docs_mod.xlsx_write(str(target), sheet, cells)
        except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
            _log.warning("Таблица не записана: %s", e.__class__.__name__)
            return "Таблица не записана: %s" % self._error_text(e)
        self._note_to_gui("Таблица сохранена: %s" % target)
        if backup is not None:
            return "Записала в %s (лист «%s»); для отката рядом: %s" % (target, sheet, backup.name)
        return "Записала в %s (лист «%s»)" % (target, sheet)

    def _browser_session(self, reconnect: bool = False):
        """Поднимает браузер по требованию. Возвращает (browser, текст_ошибки).

        Кеш больше НЕ отдаётся вслепую: когда Edge закрыли, вкладку закрыли или
        Edge перезапустился, соединение CDP мертво, и раньше Кара билась в него
        на каждом вызове до перезапуска приложения (живая жалоба 16.11.2026,
        «no close frame received or sent» 15 раз в журнале проблем). Теперь
        мёртвая сессия тихо закрывается и поднимается заново; при
        ``reconnect=True`` сессия пересоздаётся безусловно (повтор после обрыва).
        """
        cached = self._browser
        if cached is not None:
            if reconnect or not self._browser_alive(cached):
                if not reconnect:
                    self._note_browser_gone()
                    _log.info("Кеш браузера мёртв — поднимаю сессию заново")
                self._drop_browser(cached)
            else:
                return cached, ""
        try:
            Browser, BrowserError = self._browser_classes()
        except Exception:
            return None, "Браузер сейчас недоступен: модуль не загрузился."
        browser = Browser(profile="Default", visible=True)
        try:
            browser.start()
        except BrowserError as e:
            if "restart" not in str(e).lower():
                return None, "Браузер недоступен: %s" % e
            # Его Edge запущен, но отладочного порта нет. С 1.12.1 (решение
            # владельца 16.11.2026) перезапуск его браузера не предлагаем: Edge
            # 136+ блокирует remote-debugging на основном профиле, и перезапуск
            # ничего не даст. Сразу поднимаем СВОЁ окно с профилем Кары — там
            # живут его входы (профиль сохраняется, мы его не пересоздаём).
            if self._attach_user_edge_wanted():
                return self._rise_user_edge(Browser, BrowserError)
            return self._rise_own_window(Browser, BrowserError)
        self._browser = browser
        self._browser_fell_back = False
        return browser, ""

    def _attach_user_edge_wanted(self) -> bool:
        """Включал ли владелец явную опцию «работать в его Edge через отладку».

        По умолчанию выключена: вопрос о перезапуске его браузера раздражал и был
        бесполезен. Опция остаётся на случай, если он сам запустит Edge с портом.
        """
        settings = getattr(self, "settings", None)
        value = ""
        if isinstance(settings, dict):
            value = str(settings.get("browser_attach_user_edge", "") or "")
        if not value:
            value = str(os.environ.get("KARA_BROWSER_ATTACH_USER_EDGE") or "")
        return value.strip().lower() in ("on", "1", "true", "да", "вкл")

    def _rise_user_edge(self, Browser, BrowserError):
        """Явная опция: перезапустить Edge владельца и работать в его профиле."""
        if self._browser_restart_ok is None:
            self._browser_restart_ok = self.request_confirm(
                "Чтобы работать в ваших вкладках и с вашими входами, нужно перезапустить Edge "
                "(текущие окна закроются и восстановятся). Перезапустить?",
                "browser_restart",
            )
        if not self._browser_restart_ok:
            return self._rise_own_window(Browser, BrowserError)
        browser = Browser(profile="Default", visible=True)
        try:
            browser.start(restart=True)
        except BrowserError as e:
            return None, "Не удалось запустить Edge: %s" % e
        self._browser = browser
        self._browser_fell_back = False
        return browser, ""

    def _rise_own_window(self, Browser, BrowserError):
        """Своё окно Edge с профилем Кары (в нём — его входы в сайты).

        Профиль `edge-profile` НЕ пересоздаём и не чистим: это входы владельца.
        """
        isolated = str(paths.resolve("edge-profile"))
        os.environ["KARA_EDGE_USER_DATA_DIR"] = isolated
        _log.info("Поднимаю своё окно Edge (профиль Кары), вопрос про перезапуск не задаю")
        browser = Browser(profile="Default", visible=True)
        try:
            browser.start()
        except BrowserError as e:
            return None, (
                "Своё окно Edge поднять не удалось (%s). Можно прочитать страницу "
                "по ссылке: скажите адрес." % e
            )
        self._browser = browser
        self._browser_fell_back = True
        if not getattr(self, "_browser_fallback_told", False):
            # Одна заметка за сессию: владельцу важно знать, где он работает и куда
            # входить. На каждый вызов — нельзя, это мусор в окне.
            self._browser_fallback_told = True
            self._note_to_gui(
                "Работаю в своём окне Edge. Войдите здесь один раз в нужные сайты — "
                "входы сохранятся."
            )
        return browser, ""

    @staticmethod
    def _browser_alive(browser) -> bool:
        """Жива ли закешированная сессия браузера.

        У двойников в тестах метода ``alive`` может не быть — тогда считаем
        сессию живой (прежнее поведение), чтобы не ломать чужие проверки.
        """
        check = getattr(browser, "alive", None)
        if check is None:
            return True
        try:
            return bool(check())
        except Exception as e:  # noqa: BLE001 — непонятная проверка = сессия не годится
            _log.debug("Проверка живости браузера не удалась: %s", e.__class__.__name__)
            return False

    def _drop_browser(self, browser) -> None:
        """Тихо закрывает сессию: мёртвое соединение не должно шуметь."""
        self._browser = None
        try:
            browser.close()
        except Exception as e:  # noqa: BLE001 — закрытие мёртвого соединения не повод падать
            _log.debug("Закрытие мёртвой сессии браузера: %s", e.__class__.__name__)

    def _note_browser_gone(self) -> None:
        """Одна запись в журнал проблем на серию обрывов, а не на каждый вызов.

        Живая жалоба 16.11.2026: одна и та же строка про «no close frame»
        попадала в problems.md пятнадцать раз. Серия закрывается успешной
        операцией — тогда следующий обрыв снова попадёт в журнал.
        """
        if getattr(self, "_browser_problem_noted", False):
            return
        self._browser_problem_noted = True
        self.note_problem("Браузер: соединение с CDP оборвалось — переподключаюсь заново")

    @staticmethod
    def _browser_gone_class():
        """Класс «соединение с CDP порвано» (загрузка ленивая: websockets тяжёл)."""
        from . import browser as browser_mod

        return getattr(browser_mod, "BrowserGone", browser_mod.BrowserError)

    @staticmethod
    def _browser_lost_text(detail: str = "") -> str:
        """Честный текст, когда переподключиться не удалось (без «открыла»)."""
        text = (
            "Соединение с браузером потеряно, переподключиться не удалось. "
            "Скажи человеку честно: страница не открыта — пусть проверит, запущен ли Edge."
        )
        if detail:
            text += " (%s)" % detail
        return text

    def _tool_browser(self, args: dict) -> str:
        """Инструмент browser. При обрыве CDP — одно переподключение и один повтор.

        Больше одной попытки не делаем: если связь не поднялась, честно говорим
        модели, что не вышло, — вместо вранья «открыла» и вместо бесконечных
        повторов в мёртвый сокет.
        """
        action = str(args.get("action") or "").strip().lower()
        browser, err = self._browser_session()
        if browser is None:
            return err
        gone = self._browser_gone_class()
        try:
            answer = self._browser_action(browser, action, args)
        except gone as e:
            _log.info("CDP оборвался на действии «%s» — переподключаюсь", action)
            self._note_browser_gone()
            browser, err = self._browser_session(reconnect=True)
            if browser is None:
                return self._browser_lost_text(err)
            try:
                answer = self._browser_action(browser, action, args)
            except gone as e2:
                _log.warning("Повтор после переподключения не удался: %s", e2.__class__.__name__)
                self._drop_browser(browser)
                return self._browser_lost_text(str(e2))
        # Операция прошла — серия обрывов закрыта: следующий обрыв снова попадёт
        # в журнал проблем.
        self._browser_problem_noted = False
        return answer

    def _browser_action(self, browser, action: str, args: dict) -> str:
        """Одно действие браузера (тело инструмента browser)."""
        if action == "open":
            url = str(args.get("url") or "").strip()
            if not url:
                return "Нужен адрес страницы."
            info = browser.open(url)
            # Запоминаем, что за страница открыта: по ней след ответит на «где это
            # написано?», когда модель попросит текст.
            self._browser_page = {
                "url": str(info.get("url") or url),
                "title": str(info.get("title") or ""),
            }
            if info.get("blank"):
                return (
                    "Открыла адрес, но страница осталась пустой (%s) — похоже, "
                    "не загрузилась. Скажи человеку правду." % (info.get("url") or url)
                )
            return "Открыла: %s (%s)" % (info.get("title") or url, info.get("url") or url)
        if action == "text":
            text = browser.text(BROWSER_TEXT_CHARS)
            # Открытая страница — источник ответа: кладём её в след хода (адрес,
            # заголовок и выдержку), чтобы Кара могла показать, откуда взято.
            page = getattr(self, "_browser_page", None) or {}
            self._note_source(
                "browser",
                url=str(page.get("url") or ""),
                title=str(page.get("title") or ""),
                text=text,
            )
            return text or "На странице нет текста."
        if action == "click":
            selector = str(args.get("selector") or "").strip()
            if not selector:
                return "Нужен CSS-селектор элемента."
            result = browser.click(selector)
            if not result.get("ok"):
                return "Не нашла элемент «%s»: %s" % (selector, result.get("reason") or "не найдено")
            return _describe_action_change("Нажала на «%s»" % selector, result)
        if action in ("click_text", "press"):
            # Нажать по ТЕКСТУ: селектор знать не надо — удобно для живых сайтов
            # («Заказы», «Войти», «Купить»). Кара сама просила такую возможность.
            label = str(args.get("text") or args.get("selector") or "").strip()
            if not label:
                return "Скажи, по какому тексту нажать (например «Заказы»)."
            result = browser.click_text(label)
            if not result.get("ok"):
                return "Не получилось нажать «%s»: %s" % (label, result.get("reason") or "не нашла")
            return _describe_action_change("Нажала на «%s»" % label, result)
        if action == "search":
            query = str(args.get("query") or args.get("text") or "").strip()
            if not query:
                return "Скажи, что искать."
            submit = bool(args.get("submit", True))
            # url необязателен: без него и на пустой вкладке browser.search сам
            # откроет ВЫДАЧУ Яндекса (поисковик по умолчанию), иначе поиск уходил
            # бы в about:blank — человек видел пустое окно (жалоба 22.11.2026).
            # Стартовую страницу не открываем: поле поиска на ней не находится
            # (проверено на живом Edge — подсказки в отдельном фрейме).
            result = browser.search(query, submit=submit, url=str(args.get("url") or "").strip())
            if not result.get("ok"):
                return "Поиск не вышел: %s" % (result.get("reason") or "поле не найдено")
            return "Поиск: %s" % result.get("reason")
        if action == "list":
            # Список как данные, а не обрывки: «сколько стоит / есть ли в наличии».
            selector = str(args.get("selector") or "").strip()
            limit = args.get("limit")
            try:
                count = int(limit) if limit is not None else 0
            except (TypeError, ValueError):
                count = 0
            answer = browser.list_items(selector) if count <= 0 else browser.list_items(selector, count)
            if answer.startswith("Список не распознала"):
                # В разметке позиций нет: их рисует скрипт (бесконечная прокрутка,
                # подгрузка). Тогда данные берём прямо из ответа сервера — так
                # владельцу не нужно знать, какой сайт как устроен, а модели не
                # нужно тратить виток на вторую попытку (живая проверка
                # 17.11.2026: выдуманный селектор съедал витки, и ответа не было).
                server = browser.capture_json(timeout=6)
                if server and "не поймала" not in server:
                    return "В разметке списка нет — взяла данные из ответа сервера:\n" + server
            return answer
        if action == "wait":
            selector = str(args.get("selector") or "").strip()
            text = str(args.get("text") or "").strip()
            if not selector and not text:
                return "Скажи, чего ждать: селектор, текст или ничего (полная загрузка)."
            result = browser.wait_for(
                selector=selector, text=text, timeout=args.get("timeout") or 0
            )
            if not result.get("ok"):
                return "Не дождалась: %s так и не появился." % result.get("reason")
            return "Дождалась: %s." % result.get("reason")
        if action == "json":
            # Данные ПРЯМО ИЗ ОТВЕТА сервера (XHR/fetch): там, где список рисует
            # скрипт, в DOM позиций нет вовсе — просьба владельца 17.11.2026.
            return browser.capture_json(
                pattern=str(args.get("pattern") or "").strip(),
                timeout=args.get("timeout") or 0,
                limit=args.get("limit") or 0,
            )
        if action in ("type", "submit"):
            selector = str(args.get("selector") or "").strip()
            if not selector:
                return "Нужен CSS-селектор поля."
            submit = action == "submit" or bool(args.get("submit"))
            text = str(args.get("text") or "")
            if submit and not self.request_confirm(
                "Отправить форму на текущей странице?", "form_submit"
            ):
                return "Пользователь не разрешил отправку формы."
            result = browser.type_text(selector, text, submit=submit)
            if not result.get("ok"):
                return "Не нашла поле «%s»: %s" % (selector, result.get("reason") or "не найдено")
            label = "Заполнила «%s»%s" % (selector, " и отправила форму" if submit else "")
            return _describe_action_change(label, result)
        if action == "screenshot":
            png = browser.screenshot()
            path = paths.temp_file(prefix="kara_page_", suffix=".png")
            path.write_bytes(png)
            self._attach_shot(png)
            self._note_to_gui("Скриншот страницы: %s" % path)
            return "Скриншот страницы сделан — посмотри на него."
        if action == "tabs":
            tabs = browser.tabs()
            if not tabs:
                return "Открытых вкладок нет."
            return "Вкладки:\n" + "\n".join(
                "%s — %s" % (t.get("title") or "без имени", t.get("url") or "") for t in tabs[:10]
            )
        return "Не поняла действие браузера: %s." % action

    def _attach_shot(self, png: bytes) -> None:
        """Отдаёт скриншот страницы модели (следующим сообщением в том же ходе)."""
        try:
            from PIL import Image
            import io

            with Image.open(io.BytesIO(png)) as img:
                buf = io.BytesIO()
                img.convert("RGB").save(buf, "JPEG", quality=VISION_JPEG_QUALITY)
            self.llm.tool_images.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        except Exception as e:  # noqa: BLE001
            _log.warning("Скриншот страницы не удалось приложить: %s", e.__class__.__name__)

    def _clean_answer(self, answer: str, question: str = "") -> str:
        """Последний рубеж: служебное не уходит пользователю.

        Модель иногда присылает вызов инструмента ПРЯМО В ТЕКСТ ответа: и в форме
        «<|DSML|invoke name=…>», и тегами вида «<tool_calls>», «<invoke_name=
        "read_file">», «<parameter_name="path">» (живая жалоба владельца
        07.11.2026: Кара прочитала такую разметку вслух и показала её в окне).
        Прежнее правило требовало границы слова после «invoke», поэтому форма с
        «_name» и теги «<tool_calls>» не ловились вовсе.

        Здесь же вырезается рассказ о служебной метке реплики: правило в промпте
        снизило частоту, но не гарантирует (живая проверка 1.7.15: «Вижу:
        двадцать три десять, ровно минута после предыдущей. Метка работает как
        надо.»). Одна точка на оба пути — и речь, и окно получают уже чистый
        текст, поэтому «слышно одно, видно другое» не бывает.

        Разметку вырезаем из того, что увидит пользователь. Исполнять её НЕЛЬЗЯ:
        модель могла выдумать вызов, а это опасное поведение — в журнал уходит
        только предупреждение с именем инструмента, чтобы случаи были видны.
        """
        text = str(answer or "")
        if speech.has_tool_markup(text):
            self.note_problem("Ответ модели содержал разметку вызова инструмента")
            text = drop_tool_markup(text)
        looks = getattr(self.llm, "looks_like_tool_markup", None)
        if looks is not None and looks(text):
            cleaned = ""
            strip = getattr(self.llm, "strip_tool_markup", None)
            if strip is not None:
                cleaned = strip(text)
            _log.warning("В ответе была разметка вызова инструмента — убираю")
            self.note_problem("Ответ модели содержал разметку вызова инструмента")
            text = cleaned or "Готово."
        # Метка реплики — служебная. Прямой вопрос «когда я это сказал?» —
        # исключение: там время уместно (см. speech.asks_when).
        cleaned = speech.strip_label_remarks(text, asked_when=speech.asks_when(question))
        if cleaned != text:
            _log.info("В ответе был пересказ служебной метки — вырезаю")
        if not cleaned.strip():
            # Пустота не должна уходить пользователю молчанием: ни в окно, ни
            # в голос. Говорим честно, а случай виден в журнале проблем.
            _log.warning("После чистки от ответа ничего не осталось — говорю честно")
            self.note_problem("Ответ модели после чистки оказался пустым")
            if resolve_language(getattr(self, "settings", None)) == "en":
                return EMPTY_ANSWER_REPLY_EN
            return EMPTY_ANSWER_REPLY
        return cleaned

    async def do_chat(self, payload: dict) -> None:
        loop = asyncio.get_running_loop()
        # Новый ход: подробности в окно показываем заново, но один раз.
        self._details_shown = False
        # Чат из окна — тоже ход: локальный клон греем в фоне, ответ не ждёт.
        try:
            self.tts.kick_local_warmup()
        except Exception as e:  # noqa: BLE001 — прогрев не важнее ответа
            _log.debug("Фоновый прогрев клона не запустился: %s", e.__class__.__name__)
        # Замер хода: у чата те же этапы, кроме записи и распознавания.
        self._turn_timer = speech.TurnTimer().start("чат")
        timer = self._turn_timer
        # Текст из окна — не голос: проверять говорящего нечего, блок в промпте
        # «Кто обращается» не должен тянуться с прошлого голосового хода.
        self._speaker = None
        text = str(payload.get("text") or "").strip()
        # Момент приёма реплики: текст пришёл из окна именно сейчас. Вложения,
        # ссылки и инструменты могут занять время — метка не должна «плыть».
        received = clock.now_iso()
        files = [p for p in (payload.get("files") or []) if isinstance(p, str)]
        voice = bool(payload.get("voice", True))
        # Кто написал: окно пользователя (source нет) или другой клиент моста —
        # например, агент-разработчик. Сообщение агента показываем в окне, иначе
        # пользователь видит ответы Кары, но не видит, о чём её спросили.
        source = str(payload.get("source") or "user").strip().lower()
        if source not in ("", "user"):
            await self.bridge.send_except_current(
                {
                    "type": "chat_user_echo",
                    "text": text,
                    "source": source,
                    "files": [Path(p).name for p in files],
                }
            )
        self.note_known_urls(text)
        try:
            await self.bridge.send({"type": "state", "state": "thinking"})
            texts, images, notes = await loop.run_in_executor(
                None, build_attachments, files
            )
            for note in notes:
                await self.bridge.send({"type": "chat_note", "text": note})
            # Явный отклик на вложение: и пользователь, и Кара видят, что файл
            # действительно дошёл (раньше приложенный файл мог «потеряться» молча).
            for path in files[:8]:
                try:
                    size = Path(path).stat().st_size
                    await self.bridge.send(
                        {
                            "type": "chat_note",
                            "text": "Приняла вложение: %s (%s)"
                            % (Path(path).name, _human_size(size)),
                        }
                    )
                except OSError:
                    continue
                # Прочитанное вложение — тоже источник: в след идут имя файла и
                # короткая выдержка из него (текст достаёт build_attachments).
                name = Path(path).name
                body = next(
                    (item for item in texts if item.startswith("Файл %s:" % name)), ""
                )
                self._note_source("file", title=name, text=body)
            pages = []
            for url in find_urls(text)[:2]:
                page = await loop.run_in_executor(None, fetch_text, url)
                pages.append("Содержимое страницы %s:\n%s" % (url, page))
                # Адреса со страницы считаются «виденными»: если модель сошлётся
                # на них, это не выдумка.
                self.note_known_urls(page)
                # И страница из сообщения — источник ответа: в след хода идут
                # адрес, заголовок и выдержка (по просьбе «где это написано?»).
                self._note_source("page", url=url, text=page)
                _log.info("Открыла ссылку: %s", url)
            if LOOK_SCREEN_RE.search(text.lower()):
                try:
                    self.pending_shot = await loop.run_in_executor(
                        None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                    )
                    self._keep_shot(self.pending_shot)
                except Exception as e:
                    _log.warning("Ошибка скриншота: %s", e)
            if not text:
                if pages:
                    text = "Пользователь прислал ссылку. Кратко расскажи, о чём эта страница и что там главное."
                elif images and not texts:
                    text = "Пользователь прислал картинки без вопроса. Расскажи, что на них."
                elif texts:
                    text = "Пользователь прислал файлы без вопроса. Кратко расскажи, что внутри."
                else:
                    text = "Пользователь прислал пустое сообщение — вежливо спроси, что он хотел."
            shot = self.pending_shot
            self.pending_shot = None
            if shot is not None and time.monotonic() - shot.created > VISION_TTL:
                _log.info("Скриншот устарел — не прикладываю")
                # В журнал: если кадр «не дошёл», по этой записи будет видно, что
                # он был, но устарел (жалоба Кары на «посмотри на экран работает
                # не всегда»).
                self.note_problem("Скриншот устарел и не был приложен")
                shot = None
            if shot is not None:
                images = images + [shot.b64]
            answer = await self.ask_llm(
                text, None, images, "\n\n".join(texts + pages) or None, ts=received
            )
            answer = self._clean_answer(answer, question=text)
            _log.info("Ответ получен: %s", log.content(answer))
            self._auto_show_answer_links(answer)
            await self.bridge.send({"type": "chat_assistant", "text": answer})
            if voice:
                try:
                    await self.speak(answer)
                except Exception as e:
                    _log.warning("Озвучка не удалась: %s", e)
        except asyncio.CancelledError:
            _log.info("Ход в чате прерван")
            if not self._closing:
                # Окно чата блокирует ввод до ответа — снимаем блокировку.
                await self._send(
                    {"type": "chat_assistant", "text": "Прервано — слушаю тебя."}
                )
            raise
        except asyncio.TimeoutError:
            await self._send(
                {
                    "type": "chat_assistant",
                    "text": "Модель не ответила вовремя. Попробуй ещё раз.",
                }
            )
        except Exception as e:
            _log.warning("Ошибка чата: %s", e)
            await self._send(
                {"type": "chat_assistant", "text": chat_error_text(e)}
            )
        finally:
            self._turn_timer = None
            timer.log(_log)
            await self._idle(end_turn=True)

    async def explain_clipboard(self) -> None:
        loop = asyncio.get_running_loop()
        # Буфер — не голос: блок «Кто обращается» сюда не относится.
        self._speaker = None
        # Момент приёма: человек нажал клавишу объяснения буфера именно сейчас.
        received = clock.now_iso()

        def grab():
            img = grab_clipboard(VISION_MAX_WIDTH, VISION_JPEG_QUALITY)
            if img is not None:
                return ("image", img)
            txt = clipboard_text()
            if txt and txt.strip():
                return ("text", txt.strip())
            # В буфере может лежать ФАЙЛ, а не текст: тогда прикладываем его
            # вложением (раньше в этом случае не приходило ничего).
            files = clipboard_files()
            if files:
                return ("files", files)
            return None

        try:
            grabbed = await loop.run_in_executor(None, grab)
            if grabbed is None:
                _log.info("Буфер обмена пуст")
                await self.speak("Буфер обмена пуст. Скопируй что-нибудь и нажми ещё раз.")
                return
            if grabbed[0] == "files":
                paths = grabbed[1]
                _log.info("Буфер: файлов %d", len(paths))
                await self.do_chat(
                    {
                        "text": "Пользователь скопировал файлы в буфер обмена — посмотри их.",
                        "files": paths,
                        "voice": False,
                    }
                )
                return
            if grabbed[0] == "image":
                snap = grabbed[1]
                self.pending_shot = snap
                _log.info(
                    "Буфер: картинка %dx%d (%d КБ)",
                    snap.width,
                    snap.height,
                    snap.size // 1024,
                )
                await self.converse(
                    "Пользователь скопировал в буфер обмена картинку — она приложена к сообщению. "
                    "Скажи коротко, что на ней изображено и что там примечательного.",
                    ts=received,
                )
            else:
                content = grabbed[1]
                size = len(content)
                if size > 4000:
                    content = content[:4000] + "…"
                _log.info("Буфер: текст (%d символов)", size)
                await self.converse(
                    "Пользователь скопировал в буфер обмена текст:\n\n«%s»\n\n"
                    "Коротко объясни, что это такое. Если это ссылка, термин или код — "
                    "поясни в двух словах, зачем это может понадобиться." % content,
                    ts=received,
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _log.warning("Ошибка буфера: %s", e)
            await self._send({"type": "state", "state": "error"})
            await asyncio.sleep(1.0)
        finally:
            await self._idle(end_turn=True)

    def reminder_tool(self, args: dict) -> str:
        try:
            minutes = float(args.get("delay_minutes", 0))
        except (TypeError, ValueError):
            return "Не смогла разобрать delay_minutes — нужно число минут."
        text = str(args.get("text") or "").strip() or "Напоминание"
        if minutes < 0.1:
            minutes = 0.1
        if minutes > 10080:
            minutes = 10080
        if self._loop is None:
            return "Напоминания сейчас недоступны."
        self._loop.call_soon_threadsafe(self._spawn_reminder, minutes * 60.0, text)
        _log.info(
            "Напоминание поставлено: %s через %.1f мин", log.content(text), minutes
        )
        if minutes < 1:
            when = "меньше чем через минуту"
        elif minutes < 60:
            when = "через %d мин" % round(minutes)
        else:
            when = "через %.1f ч" % (minutes / 60.0)
        # Абсолютное время считаем тем же «сейчас», что уходит в промпт: иначе
        # форматы и источники времени разъедутся (core/clock.py).
        at = clock.moment_after(minutes).strftime("%H:%M")
        return "Напоминание установлено (%s, в %s): %s" % (when, at, text)

    def _spawn_reminder(self, delay: float, text: str) -> None:
        asyncio.get_running_loop().create_task(self._fire_reminder(delay, text))

    async def _fire_reminder(self, delay: float, text: str) -> None:
        await asyncio.sleep(delay)
        _log.info("Напоминание сработало: %s", log.content(text))
        # Карточка напоминания ниже уже несёт полный текст, поэтому подробности
        # считаем показанными: иначе speak() отправит тот же текст вторым
        # сообщением (chat_show) и в окне будет дубль — как было с уведомлениями.
        self._details_shown = True
        await self.bridge.send({"type": "reminder", "text": text})
        try:
            await self.speak("Напоминание: " + text)
        except Exception as e:
            _log.warning("Ошибка озвучки напоминания: %s", e)
        finally:
            await self._idle()

    # --- бюджет хода и речь -------------------------------------------------

    def apply_model_settings(self, settings) -> None:
        """Передать выбор модели в Llm.

        Через getattr: ядро поднимают и на заглушках Llm (проверки состояния),
        где нового метода нет — падать из-за этого ядро не должно.
        """
        apply = getattr(self.llm, "use_settings", None)
        if apply is not None:
            apply(settings)

    def speech_begin(self) -> None:
        """Отметка «Кара заговорила»: это время таймаут хода не считает.

        Поля читаем через getattr: озвучку зовут и на лёгких заглушках Кары
        (проверки, старые пути), где конструктор класса не выполнялся.
        """
        if getattr(self, "_speech_clock", None) is None:
            self._speech_clock = time.monotonic()

    def speech_end(self) -> None:
        """Отметка «Кара договорила»: время речи уходит в общий счётчик."""
        clock = getattr(self, "_speech_clock", None)
        if clock is not None:
            self._speech_total = getattr(self, "_speech_total", 0.0) + (
                time.monotonic() - clock
            )
            self._speech_clock = None

    def speech_credit(self) -> float:
        """Сколько секунд ход провёл в речи (включая идущую прямо сейчас)."""
        total = float(getattr(self, "_speech_total", 0.0) or 0.0)
        clock = getattr(self, "_speech_clock", None)
        if clock is not None:
            total += time.monotonic() - clock
        return total

    async def timed_turn(self, coro) -> None:
        """Ход целиком с таймаутом; barge-in отменяет его как задачу.

        Бюджет считает РАБОТУ, а не речь: пока Кара говорит, время хода не
        тратится. Иначе длинный ответ (1185 знаков ≈ 100 с речи) съедал бюджет
        целиком, и ход обрывался на полуслове — вместе с ложным «Ответа всё нет»,
        хотя ответ давно пришёл (живой разбор 01.12.2026: 45 таких обрывов в
        журнале). Зависший ход по-прежнему снимается: речь кончилась — счёт
        пошёл снова.
        """
        task = asyncio.ensure_future(coro)
        deadline = time.monotonic() + TURN_TIMEOUT
        credit = self.speech_credit()
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    task.cancel()
                    _log.warning("Ход прерван по таймауту (%.0f с)", TURN_TIMEOUT)
                    await self.notify_user("Ответа всё нет — попробуй ещё раз.")
                    return
                done, _pending = await asyncio.wait({task}, timeout=min(remaining, 2.0))
                if task in done:
                    return task.result()  # пробросит ошибку хода наверх
                fresh = self.speech_credit()
                if fresh > credit:
                    deadline += fresh - credit
                    credit = fresh
        except asyncio.CancelledError:
            _log.info("Ход отменён")
            raise
        finally:
            if not task.done():
                task.cancel()


def install_signal_handlers(loop, events) -> None:
    """SIGINT/SIGTERM/SIGBREAK → штатное завершение через очередь событий.

    Первый сигнал запускает штатную очистку, повторный — выходит немедленно,
    чтобы зависшее завершение нельзя было не прервать.
    """
    seen = {"count": 0}

    def handler(_signum, _frame) -> None:
        seen["count"] += 1
        if seen["count"] > 1:
            os._exit(1)
        try:
            loop.call_soon_threadsafe(events.put_nowait, "quit")
        except RuntimeError:
            pass

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, handler)
        except (OSError, ValueError):
            _log.warning("Не удалось перехватить %s", name)


def make_key_handler(keys, loop, events, see_state, clip_state):
    """Обработчик глобального хука клавиатуры (собран в одном месте).

    Вынесен из ``hotkey_mode``, чтобы его можно было проверить: исключение
    внутри хука убивало обработку ВСЕХ хоткеев до перезапуска Кары (находка
    аудита 27.11.2026). Теперь тело обёрнуто в try/except BaseException — как
    давно сделано в core/mousehook.py.
    """

    def on_any(e) -> None:
        try:
            name = (e.name or "").lower()
            if name == keys["ptt"]:
                loop.call_soon_threadsafe(
                    events.put_nowait, "press" if e.event_type == "down" else "release"
                )
                return
            if e.event_type != "down":
                return
            now = time.monotonic()
            if name == keys["see"] or e.scan_code == F_SCANS.get(keys["see"], -1):
                if now - see_state["t"] < 1.5:
                    return
                see_state["t"] = now
                loop.call_soon_threadsafe(events.put_nowait, "see")
                return
            if name == keys["clip"] or e.scan_code == F_SCANS.get(keys["clip"], -1):
                if now - clip_state["t"] < 1.0:
                    return
                clip_state["t"] = now
                loop.call_soon_threadsafe(events.put_nowait, "clip")
                return
            if (
                name
                and name not in (keys["ptt"], keys["see"], keys["clip"])
                and name.startswith("f")
                and len(name) <= 3
            ):
                _log.debug("Клавиша без привязки: %s (scan %s)", name, e.scan_code)
        except BaseException:  # noqa: BLE001 — хук обязан жить дальше
            _log.exception("Ошибка в обработчике клавиатуры — хоткеи продолжают работать")

    return on_any


async def hotkey_mode() -> None:
    global _kara_ref
    kara = Kara()
    _kara_ref = kara
    await kara.start()
    loop = asyncio.get_running_loop()
    kara._loop = loop
    events: asyncio.Queue = asyncio.Queue()
    kara._events = events
    kara.bridge.on_message = kara.handle_gui
    install_signal_handlers(loop, events)

    keys = {
        "ptt": kara.settings["ptt_key"],
        "see": kara.settings["see_hotkey"],
        "clip": kara.settings["clip_hotkey"],
    }
    kara._keys = keys
    see_state = {"t": 0.0}
    clip_state = {"t": 0.0}

    # Глобально вешаем только удержание голоса и скрытие аватара.
    # Клавиша диалога (chat_key) остаётся локальной для окна Кары — иначе
    # глобальная буква перехватывала бы набор текста в любом приложении.
    keyboard.add_hotkey(HIDE_HOTKEY, lambda: loop.call_soon_threadsafe(events.put_nowait, "toggle"))
    keyboard.hook(make_key_handler(keys, loop, events, see_state, clip_state))

    # Микрофон кнопкой мыши (4/5): тот же путь событий, что и у F9 — включая
    # антидребезг, короткое нажатие и перебивание. Кнопка 0 = выключено.
    # Хук создаём всегда (даже при выключенной кнопке): тогда включение в
    # настройках начинает работать сразу, без перезапуска ядра.
    mouse_button = int(kara.settings.get("ptt_mouse", 0) or 0)
    if MousePtt.available():
        try:
            kara.mouse_ptt = MousePtt(
                on_press=lambda: loop.call_soon_threadsafe(events.put_nowait, "press"),
                on_release=lambda: loop.call_soon_threadsafe(events.put_nowait, "release"),
            )
            kara.mouse_ptt.start()
            kara.mouse_ptt.set_button(mouse_button)
            if kara.mouse_ptt.button:
                _log.info("Микрофон по кнопке мыши %d включён", kara.mouse_ptt.button)
        except Exception as e:
            kara.mouse_ptt = None
            _log.warning("Не удалось включить микрофон по кнопке мыши: %s", e)
    else:
        kara.mouse_ptt = None
        if mouse_button:
            _log.warning("Кнопки мыши недоступны в этой системе — микрофон остаётся на клавише")

    def on_llm(kind: str) -> None:
        loop.call_soon_threadsafe(events.put_nowait, "llm_" + kind)

    kara.llm.notify = on_llm

    async def drag_watch() -> None:
        last = False
        while True:
            await asyncio.sleep(0.15)
            on = keyboard.is_pressed("ctrl") and keyboard.is_pressed("alt")
            if on != last:
                last = on
                await kara.bridge.send({"type": "command", "command": "drag", "on": on})

    async def ensure_api_key() -> bool:
        """Ключ проверяется при каждом запуске, а не только при первом.

        Раньше окно ввода открывалось лишь до появления файла .welcomed, поэтому
        пропавший ключ (переустановка, чистка каталога данных) приводил к тихой
        поломке: Кара запускалась и не отвечала, ничего не объясняя.
        """
        if read_key():
            return True
        if not await kara.bridge.wait_client(45):
            _log.warning("Окно не подключилось — ввод ключа отложен до следующего запуска")
            return False
        _log.info("Ключ API не задан — открываю окно ввода")
        await asyncio.to_thread(prompt_and_apply, kara, loop)
        if not read_key():
            _log.warning("Ключ так и не задан — Кара не сможет отвечать")
            await kara.bridge.send(
                {
                    "type": "chat_note",
                    "text": NO_API_KEY_HINT,
                }
            )
            return False
        _log.info("Ключ API задан")
        return True

    async def first_run_welcome() -> None:
        marker = welcome_marker()
        if marker.exists():
            return
        try:
            _log.info("Первый запуск — приветствие")
            await kara.speak(welcome_text(resolve_language(getattr(kara, "settings", None))))
            marker.write_text("ok", encoding="utf-8")
        except Exception as e:
            _log.warning("Не удалось проиграть приветствие: %s", e)

    async def startup_checks() -> None:
        if not await ensure_api_key():
            return
        await first_run_welcome()

    welcome_task = asyncio.create_task(startup_checks())
    drag_task = asyncio.create_task(drag_watch())
    try:
        start_tray(kara, loop)
    except Exception as e:
        _log.warning("Трей недоступен: %s", e)
    mouse_hint = ""
    if kara.mouse_ptt is not None and kara.mouse_ptt.button:
        mouse_hint = " Кнопка мыши %d — то же самое." % kara.mouse_ptt.button
    _log.info(
        "Кара core запущен (мост %s:%s). Держи %s и говори, отпусти — Кара ответит. "
        "%s — показать экран, %s — объяснить буфер. Клавиша %s открывает диалог, "
        "когда окно Кары активно (глобально — пункт трея «Диалог с Карой…»)."
        "%s Ctrl+C — выход.",
        BRIDGE_HOST,
        BRIDGE_PORT,
        kara.settings["ptt_key"].upper(),
        kara.settings["see_hotkey"].upper(),
        kara.settings["clip_hotkey"].upper(),
        kara.settings["chat_key"].upper(),
        mouse_hint,
    )

    recording = False
    busy = False
    press_at = 0.0
    current_turn = None
    #: Реплики из окна, пришедшие во время хода (раньше терялись молча).
    chats = ChatQueue()

    def start_next_chat() -> bool:
        """Запускает следующую реплику из очереди, если ход свободен.

        Возвращает True, если ход действительно начался. Два хода разом не
        запускаются: busy проверяется здесь же, а `spawn_turn` ещё раз.
        """
        nonlocal busy
        if kara._closing or busy or not chats:
            return False
        payload = chats.take()
        if payload is None:
            return False
        _log.info("Отвечаю на отложенную реплику из окна")
        spawn_turn(kara.do_chat(payload))
        return busy

    def on_turn_done(task: asyncio.Task) -> None:
        nonlocal busy, current_turn
        if current_turn is not task:
            return  # это уже отработанный старый ход
        current_turn = None
        busy = False
        if task.cancelled():
            # Ход прервали (barge-in или выход): очередь подхватит вызывающий —
            # сразу после barge-in идёт голосовой ход, и он важнее.
            return
        exc = task.exception()
        if exc is not None:
            _log.warning("Ход завершился ошибкой: %s", exc)
            asyncio.ensure_future(kara._idle())
        # Ход доиграл: если в очереди ждут реплики — отвечаем на них по порядку.
        start_next_chat()

    def spawn_turn(coro) -> None:
        nonlocal busy, current_turn
        if busy:
            return
        busy = True
        task = asyncio.ensure_future(kara.timed_turn(coro))
        current_turn = task
        kara._turn = task
        task.add_done_callback(on_turn_done)

    try:
        while True:
            kind = await events.get()
            if isinstance(kind, tuple):
                name, payload = kind
                if name != "chat":
                    continue
                if not busy:
                    spawn_turn(kara.do_chat(payload))
                    continue
                # Ход идёт: реплику не теряем, а ставим в очередь и отвечаем
                # сразу после. Старый ответ слушать уже незачем — глушим звук,
                # а в окно один раз пишем, что реплика принята.
                first = chats.push(payload)
                await kara.stop_speaking()
                if first:
                    await kara.note_queued_chat()
                continue
            if kind == "quit":
                _log.info("Завершаю работу по сигналу")
                break
            if kind == "clip":
                if busy or recording:
                    continue
                spawn_turn(kara.explain_clipboard())
                continue
            if kind == "toggle":
                await kara.bridge.send({"type": "command", "command": "toggle"})
                continue
            if kind == "see":
                try:
                    shot = await loop.run_in_executor(
                        None, capture, VISION_MAX_WIDTH, VISION_JPEG_QUALITY
                    )
                except Exception as e:
                    _log.warning("Ошибка скриншота: %s", e)
                    continue
                kara.pending_shot = shot
                kara._keep_shot(shot)
                _log.info(
                    "Скриншот: %s %dx%d (%d КБ) — приложу к следующему вопросу",
                    shot.title or "экран",
                    shot.width,
                    shot.height,
                    shot.size // 1024,
                )
                if not recording and not busy:
                    await kara.bridge.send({"type": "state", "state": "seeing"})
                    await asyncio.sleep(1.2)
                    await kara._idle()
                continue
            if kind == "llm_search":
                await kara.bridge.send({"type": "state", "state": "searching"})
                continue
            if kind == "llm_thinking":
                await kara.bridge.send({"type": "state", "state": "thinking"})
                continue
            if kind == "press":
                if busy:
                    # Barge-in: пользователь заговорил — прерываем ответ.
                    await kara.barge_in()
                    busy = False
                    current_turn = None
                if not recording:
                    try:
                        kara.mic.start()
                    except Exception as e:
                        _log.warning("Ошибка микрофона: %s", e)
                        await kara.notify_user("Микрофон недоступен.", voice=False)
                        # Голосового хода не будет — очередь из окна не забываем.
                        start_next_chat()
                        continue
                    recording = True
                    press_at = time.monotonic()
                    await kara.bridge.send({"type": "state", "state": "listening"})
            elif kind == "release" and recording:
                recording = False
                hold = time.monotonic() - press_at
                try:
                    path, duration = kara.mic.stop()
                except Exception as e:
                    # Сбой звуковой карты не должен ронять ядро: сообщаем и в покой.
                    _log.warning("Не удалось остановить микрофон: %s", e)
                    await kara.notify_user("Микрофон недоступен — запись прервана.", voice=False)
                    start_next_chat()
                    continue
                if hold < PTT_DEBOUNCE:
                    # Дребезг клавиши: молча выбрасываем, это не попытка говорить.
                    _log.debug("Дребезг PTT (%.0f мс) — игнорирую", hold * 1000)
                    remove_wav(path)
                    await kara._idle()
                    start_next_chat()
                    continue
                if hold < MIN_HOLD:
                    _log.info("Слишком короткое нажатие (%.2f с)", hold)
                    remove_wav(path)
                    await kara.notify_user(
                        "Слишком короткое нажатие — удерживай %s, пока говоришь."
                        % kara.settings["ptt_key"].upper()
                    )
                    start_next_chat()
                    continue
                _log.debug("Запись: %.2f с (звук %.2f с)", hold, duration)
                # Голосовой ход важнее отложенной реплики: она дождётся его конца
                # и будет обработана в on_turn_done по порядку.
                spawn_turn(kara.voice_turn(path))
    finally:
        welcome_task.cancel()
        drag_task.cancel()
        # Выходим: отвечать на отложенные реплики уже некому.
        chats.clear()
        if recording:
            try:
                path, _ = kara.mic.stop()
                remove_wav(path)
            except Exception:
                pass
        if current_turn is not None and not current_turn.done():
            kara._closing = True
            current_turn.cancel()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        await kara.shutdown()


async def console_mode() -> None:
    global _kara_ref
    kara = Kara()
    _kara_ref = kara
    await kara.start()
    _log.info(
        "Kara core запущен (мост %s:%s). Пустая строка — выход, !stt — распознать wav.",
        BRIDGE_HOST,
        BRIDGE_PORT,
    )
    loop = asyncio.get_running_loop()
    kara._loop = loop
    kara.bridge.on_message = kara.handle_gui
    # Консольный режим — текст, а не голос: проверять говорящего нечего.
    kara._speaker = None
    try:
        while True:
            try:
                text = (await loop.run_in_executor(None, input, "> ")).strip()
            except EOFError:
                break
            if not text:
                break
            if text == "!stt":
                path = (
                    await loop.run_in_executor(None, input, "путь к аудио: ")
                ).strip().strip('"')
                await kara.bridge.send({"type": "state", "state": "listening"})
                _log.info("Распознаю…")
                heard = await kara.transcribe(path)
                _log.info("Распознано: %s", log.content(heard or "(пусто)"))
                if not heard:
                    await kara._idle()
                    continue
                text = heard
            # Момент приёма: строка введена именно сейчас (в консоли — тот же
            # путь истории, что у голоса и чата).
            await kara.converse(text, ts=clock.now_iso())
    finally:
        # В консольном режиме окно аватара не закрываем: это отладочный запуск.
        await kara.shutdown(notify_gui=False)


def sync_cleanup() -> None:
    """Аварийная очистка для atexit: микрофон, история, звук."""
    kara = _kara_ref
    if kara is not None:
        kara.cleanup_sync()


async def main() -> None:
    log.setup("--verbose" in sys.argv or "-v" in sys.argv)
    enable_faulthandler()
    startup_maintenance()
    atexit.register(sync_cleanup)
    if "--console" in sys.argv:
        await console_mode()
    else:
        await hotkey_mode()


if __name__ == "__main__":
    exit_code = 0
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        _log.exception("Критическая ошибка ядра")
        exit_code = 1
    finally:
        sync_cleanup()
    # faster-whisper/numpy тянут Intel OpenMP, который иногда падает в
    # forrtl-abort при финализации интерпретатора. Всё уже закрыто штатно,
    # поэтому выходим сразу — так процесс завершается чисто.
    os._exit(exit_code)
