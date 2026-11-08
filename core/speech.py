"""Что из ответа произносить вслух, а что показывать в окне.

Зачем
-----
Инструменты возвращают технический вывод: JSON, листинги, таблицы, трейсбеки,
длинные пути. Синтез речи читает это как мусор («h t t p s двоеточие слэш слэш»),
поэтому вслух идёт короткая человеческая фраза, а подробности — в окно диалога
(живая жалоба владельца 05.11.2026).

Правила
-------
* **Один источник правды.** И ``main.speak()``, и ``llm._fallback_answer()`` зовут
  :func:`speech_ready`; своих копий проверок больше нет.
* **Молчания не бывает.** Если после чистки не осталось ни одной человеческой
  строки, отдаём шаблон: пользователь всегда что-то услышит.
* **Важное не теряем.** Строки, начинающиеся с «Внимание», «Осторожно»,
  «Не смогла», «Нужно», проходят всегда — даже если внутри есть техническое.
* Модуль не зависит от ``main``/``llm`` (иначе цикл импортов): только stdlib.

Что возвращает
--------------
:func:`speech_ready` отдаёт пару ``(что произносить, что показать)``. Второй
элемент — ПОЛНЫЙ исходный текст, если из речи что-то вырезано, и пустая строка,
если резать было нечего. Пустая строка означает «в окно добавлять нечего»:
именно так вызывающий код понимает, что подробности нужны.
"""

import json
import re
import time

#: Готовые короткие фразы вместо технического вывода.
TEMPLATE_GENERIC = "Готово. Подробности в окне."
TEMPLATE_ERROR = "Не получилось — подробности в окне"
TEMPLATE_DONE = "Готово, подробности в окне"
TEMPLATE_FOUND = "Нашла %d записей, показываю в окне"

#: С этих слов начинается важное: такие строки не вырезаем никогда.
HUMAN_PREFIXES = ("внимание", "осторожно", "не смогла", "нужно")

#: Адрес в речь не годится: синтез читает его по буквам.
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
URL_WORDS = "ссылка в окне"

#: Блок кода: закрытый или оборванный (модель часто не дописывает закрытие).
_FENCE_RE = re.compile(r"```.*?(?:```|$)", re.DOTALL)

#: Технические метки в НАЧАЛЕ строки — прежний набор main.py, оставлен для
#: совместимости: «Ошибки:» само по себе ещё не технический вывод, но следом
#: за ним всегда идёт он.
_LABEL_RE = re.compile(
    r"^\s*(?:код возврата|ошибки|команда выполнена|команда не успела|"
    r"вывод слишком большой|stdout|stderr|traceback)\b",
    re.IGNORECASE,
)
#: Технические подстроки в ЛЮБОМ месте строки: разведка показала, что привязка
#: к началу строки пропускала «Ошибка: Traceback…» и «Команда упала: stderr: …».
_ANYWHERE_RE = re.compile(
    r"traceback|stderr|stdout|код возврата|\bfile\s+\"",
    re.IGNORECASE,
)
#: Приглашение и вывод оболочки.
_SHELL_RE = re.compile(r"^\s*(?:\$|>|PS\s+[A-Za-z]:|[A-Za-z]:\\[^>]{0,80}>)")
#: Строка листинга: «файл.txt 1234», «отчёт.pdf — 10 байт».
_LISTING_RE = re.compile(
    r"^\s*\S+\s*(?:[—–-]\s*)?\d[\d\s.,]*\s*"
    r"(?:[КкМмГгТт]?[Бб]|bytes?|байт\w*)?\s*$"
)
#: Путь с расширением (не меньше двух разделителей).
_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|\.{0,2}[\\/])[^\s\"'|<>]*")
#: Длинный токен без пробелов — это хеш, base64 или кусок JSON.
_LONG_TOKEN_RE = re.compile(r"\S{32,}")
#: Пары «ключ: значение» / «ключ = значение» — JSON и файлы настроек. Значение
#: должно выглядеть как данные (число, строка в кавычках, скобка, true/false),
#: иначе под правило попадёт обычная фраза «Итог: всё хорошо».
_PAIR_RE = re.compile(
    r"^\s*(?:\"[^\"]{1,60}\"|[\w\-.()]{1,40})\s*[:=]\s*"
    r"(?:[\"\[\{\d]|true\b|false\b|null\b)"
)
#: Секция INI.
_SECTION_RE = re.compile(r"^\s*\[[^\]\n]{1,60}\]\s*$")
#: Строка кода: ключевое слово в начале строки (латиница в русской речи не
#: встречается, поэтому ложных срабатываний не бывает).
_CODE_RE = re.compile(
    r"^\s*(?:import|from|def|class|return|async|await|const|let|var|function|"
    r"#include|using|package|public|private|static)\b"
)
#: JSON внутри строки, а не с её начала: «Напоминание: {"task": …}». Без этого
#: правила техническое после человеческого префикса уходило в голос целиком.
_JSON_INLINE_RE = re.compile(r"[\{\[][^\{\}\[\]]*\"[^\"\n]{1,40}\"\s*:")

#: Разметка вызова инструмента, пришедшая от модели ОБЫЧНЫМ ТЕКСТОМ: модель
#: написала вызов вместо того, чтобы его сделать. Живая жалоба владельца
#: 07.11.2026: Кара прочитала такую разметку вслух и показала её в окне.
#: Прежние правила требовали границы слова после «invoke», поэтому форма
#: «<invoke_name="read_file">» (подчёркивание — тоже словообразующий символ) и
#: теги «<tool_calls>» не ловились вовсе. Здесь шаблон съедает тег ЦЕЛИКОМ,
#: до «>», иначе в тексте остался бы мусор вида «="read_file">».
_TOOL_TAG_RE = re.compile(
    r"<\|?\s*/?\s*(?:tool_calls?|function_calls?|tool_use|tool_result|"
    r"invoke\w*|parameter\w*|dsml\w*)[^>]{0,300}>?"
    r"|antml\s*:[a-z_]{0,40}(?:\s+[a-z_]{1,30}\s*=\s*[\"'][^\"']{0,80}[\"'])*",
    re.IGNORECASE,
)
#: Имя инструмента внутри такой разметки — только для предупреждения в журнале.
_TOOL_NAME_RE = re.compile(
    r"(?:invoke|tool|function)_?name\s*=\s*[\"']([^\"'\s>]{1,60})[\"']",
    re.IGNORECASE,
)

#: Имя инструмента, оставшееся от вырезанной разметки: «read_file», «list_dir».
#: Одиночный токен со подчёркиванием — это не фраза, а имя функции.
_TOOL_NAME_ONLY_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")

#: Признаки настоящего сбоя. Одиночное русское «ошибка» сюда НЕ входит: оно
#: встречается и в нейтральном тексте сообщения («общая ошибка команды»), а
#: живой ответ «Код возврата: 1 (общая ошибка команды)» должен остаться
#: нейтральным «Готово. Подробности в окне.», как и было.
_ERROR_RE = re.compile(
    r"traceback|stderr|exception|\berror\b|\berrors\b|\bfailed\b|\bfailure\b|"
    r"\bfatal\b|не удалось|не получилось|сбой|провал|аварийн",
    re.IGNORECASE,
)
_FOUND_RE = re.compile(r"(?:нашл\w*|найден\w*|найдено|found)\D{0,12}(\d+)", re.IGNORECASE)
_DONE_RE = re.compile(
    r"готово|успешно|выполнен\w*|сохранен\w*|обновлен\w*|\bdone\b|\bok\b",
    re.IGNORECASE,
)


def _looks_like_json(line: str) -> bool:
    """Строка целиком — объект или массив JSON."""
    if len(line) < 2 or line[0] not in "{[":
        return False
    try:
        json.loads(line)
    except ValueError:
        return False
    return True


def _has_path(line: str) -> bool:
    """Есть ли в строке путь к файлу (не меньше двух разделителей + расширение)."""
    for match in _PATH_RE.finditer(line):
        token = match.group(0)
        if token.count("\\") + token.count("/") < 2:
            continue
        tail = token.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if "." in tail[1:]:
            return True
    return False


def _is_human_line(line: str) -> bool:
    """Важное предупреждение: такие строки не режем ни при каких условиях."""
    return line.strip().lower().startswith(HUMAN_PREFIXES)


def _line_is_technical(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if len(line) - len(line.lstrip()) >= 4:
        return True  # отступ — это вывод программы, а не фраза
    if "|" in stripped:
        return True  # таблица
    if _LABEL_RE.match(stripped) or _ANYWHERE_RE.search(stripped):
        return True
    if _SHELL_RE.match(stripped):
        return True
    if _SECTION_RE.match(stripped):
        return True
    if _CODE_RE.match(stripped):
        return True
    if _looks_like_json(stripped):
        return True
    if _JSON_INLINE_RE.search(stripped):
        return True
    if _TOOL_NAME_ONLY_RE.match(stripped):
        return True
    if _has_path(stripped):
        return True
    if _LONG_TOKEN_RE.search(stripped):
        return True
    return False


def _listing_indexes(lines) -> set:
    """Номера строк листинга — их техническими делает не строка, а их количество."""
    hits = [index for index, line in enumerate(lines) if _LISTING_RE.match(line.strip())]
    return set(hits) if len(hits) >= 3 else set()


def _classify(lines) -> list:
    """Флаги «строка техническая» для каждой строки."""
    listing = _listing_indexes(lines)
    flags = []
    for index, line in enumerate(lines):
        if not line.strip() or _is_human_line(line):
            flags.append(False)
        else:
            flags.append(index in listing or _line_is_technical(line))
    return flags


def _whole_text_is_structured(text: str) -> bool:
    """Весь текст — JSON, файл настроек или INI: значит это дамп, а не ответ."""
    stripped = text.strip()
    if not stripped:
        return False
    if stripped[0] in "{[":
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    lines = [line for line in stripped.splitlines() if line.strip()]
    pairs = sum(1 for line in lines if _PAIR_RE.match(line.strip()))
    sections = sum(1 for line in lines if _SECTION_RE.match(line.strip()))
    return pairs >= 2 or (sections >= 1 and pairs >= 1)


def _template(text: str) -> str:
    """Короткая фраза вместо вырезанного технического вывода."""
    if _ERROR_RE.search(text):
        return TEMPLATE_ERROR
    found = _FOUND_RE.search(text)
    if found:
        return TEMPLATE_FOUND % int(found.group(1))
    if _DONE_RE.search(text):
        return TEMPLATE_DONE
    return TEMPLATE_GENERIC


def looks_like_template(text: str) -> bool:
    """Готовая короткая фраза: пересказывать её («Готово: …») не нужно."""
    if text in (TEMPLATE_ERROR, TEMPLATE_DONE, TEMPLATE_GENERIC):
        return True
    return bool(re.match(r"^Нашла \d+ записей, показываю в окне$", text or ""))


# --- служебная метка реплики ------------------------------------------------
#: Слово про метку в любой форме: метка, метку, метки, метке…
_LABEL_STEM_RE = re.compile(r"метк\w*", re.IGNORECASE)
#: Буквальная метка вида «(07.11.2026 22:41)».
_LABEL_LITERAL_RE = re.compile(r"\(\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}\)")
#: Временные слова: вместе со словом «метк*» они означают разговор о служебной
#: метке. «час» и «минут» — строго как слова, иначе «метка часто встречается»
#: попала бы под правило.
_LABEL_WORDS_RE = re.compile(
    r"\b(время|времени|временем|минут\w*|час|часа|часов|часу|часы|"
    r"идёт|идет|работает|работают|вижу|показыва\w*)\b",
    re.IGNORECASE,
)
#: Готовые обороты: по ним видно, что говорят о метке, даже без слова «метк*».
_LABEL_PHRASES = (
    "минута после",
    "минуту после",
    "минуты после",
    "время идёт",
    "время идет",
    "метка работает",
    "метки работают",
)
#: На что заменить ответ, который состоял только из разговора о метке.
LABEL_TEMPLATE = "Хорошо."
#: Прямой вопрос «когда я это сказал?»: тогда время в ответе уместно.
_WHEN_QUESTION_RE = re.compile(
    r"(когда|во сколько|в каком часу)[^.!?]{0,60}"
    r"(сказал|говорил|написал|писал|это было|я это|спросил)",
    re.IGNORECASE,
)
#: Границы предложений: режем по ним, разделители сохраняем.
_SENTENCE_SPLIT_RE = re.compile(r"([.!?…]+[ \t]*|\n+)")


def asks_when(text) -> bool:
    """Спросил ли пользователь прямо, КОГДА что-то было сказано.

    Тогда время в ответе — ответ по делу, а не болтовня о служебной метке.
    """
    if not text:
        return False
    return bool(_WHEN_QUESTION_RE.search(str(text)))


def _sentence_is_label_talk(sentence: str) -> bool:
    """Говорит ли это предложение о служебной метке реплики.

    `\\x00` — спрятанная буквальная метка (её точки рвут разбиение на
    предложения, поэтому до разбора она заменяется маркером).
    """
    if not sentence.strip():
        return False
    if "\x00" in sentence:
        return True
    low = sentence.lower()
    if any(phrase in low for phrase in _LABEL_PHRASES):
        return True
    if not _LABEL_STEM_RE.search(sentence):
        return False
    return bool(_LABEL_WORDS_RE.search(sentence))


def strip_label_remarks(text, *, asked_when: bool = False) -> str:
    """Убирает из ответа разговоры о служебной метке реплики.

    Метка «(07.11.2026 22:41)» перед репликами пользователя — внутренняя: она
    нужна модели, чтобы понимать паузы и порядок, но проговаривать её нельзя
    (живая проверка 1.7.15: «Вижу: двадцать три десять, ровно минута после
    предыдущей. Метка работает как надо.»). Правило в промпте снизило частоту,
    но не гарантирует — поэтому чистим кодом.

    Режем только предложения, которые действительно про метку: слово «метк*»
    вместе с временным словом, буквальная метка или готовый оборот («минута
    после», «время идёт», «метка работает»). Обычная «метка» в другом смысле
    («поставь метку на карте») остаётся нетронутой. Если пользователь прямо
    спросил, когда что-то было сказано (`asked_when=True`), время в ответе
    уместно и текст не трогаем. Если после чистки не осталось ничего, отвечаем
    нейтральной фразой, а не тишиной.
    """
    if not text:
        return text
    if asked_when:
        return text
    original = str(text)
    if not original.strip():
        return text  # текста не было вовсе — выдумывать ответ не нужно
    # Буквальные метки прячем до разбиения на предложения: точки внутри даты
    # («07.11.2026») иначе рвут предложение на куски, и хвост остался бы в ответе.
    masked, _marks = _LABEL_LITERAL_RE.subn("\x00", original)
    body = _SENTENCE_SPLIT_RE.split(masked)
    pieces = []
    for index in range(0, len(body), 2):
        sentence = body[index]
        separator = body[index + 1] if index + 1 < len(body) else ""
        if _sentence_is_label_talk(sentence):
            continue
        pieces.append(sentence + separator)
    cleaned = "".join(pieces).replace("\x00", "").strip()
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"^[ \t]*[.,;:]+[ \t]*", "", cleaned)
    if not cleaned:
        return LABEL_TEMPLATE
    return cleaned


def has_tool_markup(text) -> bool:
    """Есть ли в тексте разметка вызова инструмента — в ЛЮБОЙ позиции.

    Ловит и многострочный блок («<tool_calls>…</tool_calls>»), и один тег внутри
    человеческой фразы («Сейчас посмотрю: <invoke_name="read_file">»).
    """
    return bool(text) and bool(_TOOL_TAG_RE.search(str(text)))


def tool_markup_tools(text) -> list:
    """Имена инструментов из разметки — только для журнала.

    Исполнять разметку нельзя: модель могла выдумать вызов, а это опасное
    поведение. Нам нужно лишь видеть в логе, какой инструмент она назвала.
    """
    found = {match.group(1) for match in _TOOL_NAME_RE.finditer(str(text or ""))}
    return sorted(found)


def strip_tool_markup(text) -> str:
    """Убирает разметку вызова инструмента, оставляя человеческие слова."""
    if not text:
        return ""
    cleaned = _TOOL_TAG_RE.sub(" ", str(text))
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def speech_ready(text) -> tuple:
    """(что произносить, что показать в окне).

    Речь всегда непустая, если на входе был непустой текст: технический вывод
    заменяется шаблоном, а не тишиной. Второй элемент непустой ровно тогда,
    когда из речи что-то вырезано, — это и есть подробности для окна.
    """
    if text is None:
        return "", ""
    original = str(text)
    if not original.strip():
        return "", ""

    # Разметку вызова инструмента вырезаем ДО разбора строк: она может стоять и
    # блоком, и внутри человеческой фразы — тогда фраза должна остаться, а теги
    # нет. В «подробности» для окна она тоже не попадает: это не подробности,
    # а сломанный вызов (живая жалоба владельца 07.11.2026).
    without_markup, markup_hits = _TOOL_TAG_RE.subn(" ", original)
    body = URL_RE.sub(URL_WORDS, without_markup)
    # Блок кода вырезаем целиком — и закрытый, и оборванный (модель часто не
    # дописывает закрывающие кавычки). Оборванный иначе утёк бы в речь.
    without_fences, fences = _FENCE_RE.subn(" ", body)
    lines = without_fences.splitlines()
    flags = _classify(lines)
    # Дампом считаем только текст, который ЦЕЛИКОМ является данными (JSON, INI,
    # файл настроек). Просто «много технических строк» — не повод выбросить
    # человеческую фразу рядом с ними: её пользователь как раз и должен услышать.
    dump = _whole_text_is_structured(body)

    kept = []
    cut = fences > 0 or markup_hits > 0
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if _is_human_line(line):
            kept.append(line.strip())  # предупреждение не теряем никогда
            continue
        if dump or flags[index]:
            cut = True
            continue
        kept.append(line.strip())

    # В окно уходит текст без разметки; если от неё ничего не осталось — пусто.
    details_text = strip_tool_markup(original) if markup_hits else original
    if not kept:
        # Ни одной человеческой строки не осталось — молчания быть не должно.
        return _template(body), details_text

    spoken = " ".join(" ".join(kept).split())
    # Страховка от длинного ответа: вслух — короткая суть, полный текст — в окно.
    # Стоит здесь, в единственной точке чистки ответа, поэтому «слышно» и
    # «видно» не разъезжаются: что вырезали из речи, то и показали.
    short, dropped = shorten_for_voice(spoken)
    if dropped:
        return short, details_text
    return spoken, (details_text if cut else "")


# --- короткая суть для голоса ---------------------------------------------

#: Сколько символов вслух — это ещё «суть». Ориентир из замера: 283 символа
#: звучат примерно 20 секунд, значит 300 символов — верхняя граница того, что
#: человек слушает, не теряя нить. Порог сам по себе ничего не режет: он задаёт
#: бюджет при наборе предложений (см. shorten_for_voice).
VOICE_MAX_CHARS = 300
#: Больше трёх предложений в голос не уходит: промпт просит 1–3, а код
#: подстраховывает на случай, если модель не послушалась.
VOICE_MAX_SENTENCES = 3

#: Сокращения: точка после них предложение НЕ заканчивает.
_ABBREVIATIONS = frozenset(
    (
        "т.е.", "т.д.", "т.п.", "т.к.", "г.", "гг.", "ул.", "д.", "кв.", "им.",
        "др.", "пр.", "см.", "рис.", "стр.", "руб.", "коп.", "млн.", "млрд.",
        "тыс.", "напр.", "ок.", "св.", "н.э.", "в.", "вв.", "п.", "пп.", "т.ч.",
    )
)
_SENTENCE_END_RE = re.compile(r"[.!?…]+(?=\s|$)")
_WORD_BEFORE_RE = re.compile(r"([^\s]+)$")


def _is_sentence_boundary(text: str, start: int, end: int) -> bool:
    """Можно ли резать предложение после знаков text[start:end]."""
    mark = text[start:end]
    following = text[end:].lstrip()[:1]
    if mark[-1] != ".":
        # «!», «?», многоточие — обычный конец предложения.
        return True
    word = _WORD_BEFORE_RE.search(text[:start])
    token = word.group(1) if word else ""
    if token.lower() in _ABBREVIATIONS:
        return False  # «т.е.», «г. Москва», «им. Гоголя»
    if len(token) == 1 and token.isalpha():
        return False  # инициалы: «А. С. Пушкин»
    if token and token[-1:].isdigit() and following.isdigit():
        return False  # число: «4.5»
    if following and following.islower():
        return False  # предложение продолжается: «и т.д. и т.п.»
    return True


def split_sentences(text) -> list:
    """Делит текст на предложения, не разрывая числа, имена и сокращения.

    Нужно и для короткой сути вслух, и для фразового синтеза: резать по границам
    предложений, а не по абзацам и не по длине.
    """
    if not text:
        return []
    source = str(text)
    sentences = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(source):
        if not _is_sentence_boundary(source, match.start(), match.end()):
            continue
        chunk = source[start:match.end()].strip()
        if chunk:
            sentences.append(chunk)
        start = match.end()
    tail = source[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def shorten_for_voice(text) -> tuple:
    """(что произносить, вырезали ли что-то) — страховка от длинного ответа.

    Ускорение не должно зависеть от послушания модели: если ответ всё-таки
    длинный, вслух идёт только суть, а полный текст уходит в окно.

    Короткий ответ не трогаем совсем — цельная фраза звучит лучше нарезанной.
    Длинный режем по ГРАНИЦАМ предложений: набираем первые в пределах бюджета
    VOICE_MAX_CHARS, но не больше VOICE_MAX_SENTENCES и всегда хотя бы одно.
    Если границ нет вовсе (одно длинное предложение), произносим целиком: лучше
    длинно, чем оборвать на середине.
    """
    if not text:
        return text, False
    source = str(text).strip()
    sentences = split_sentences(source)
    if len(source) <= VOICE_MAX_CHARS and len(sentences) <= VOICE_MAX_SENTENCES:
        return text, False

    chosen = []
    total = 0
    for sentence in sentences[:VOICE_MAX_SENTENCES]:
        if chosen and total + len(sentence) + 1 > VOICE_MAX_CHARS:
            break
        chosen.append(sentence)
        total += len(sentence) + 1
    short = " ".join(chosen).strip()
    if not short or short == source:
        return text, False
    return short, True


# --- замер скорости голосового хода ---------------------------------------

#: Этапы хода: (ключ, подпись для лога, от какого этапа считать время).
#: Порядок — как идёт ход. В строку попадают только случившиеся этапы: ход мог
#: прерваться (barge-in, «Стоп!», ошибка), и это не должно ломать замер.
TURN_STAGES = (
    ("record_end", "запись", None),
    ("stt_done", "STT", "record_end"),
    ("llm_start", "запрос", "stt_done"),
    ("llm_first", "первый кусок", "llm_start"),
    ("llm_done", "полный текст", "llm_first"),
    ("synth_start", "синтез", "llm_done"),
    ("first_audio", "первый звук", "synth_start"),
    ("play_done", "воспроизведение", "first_audio"),
)

#: Ключи этапов — для проверки опечаток в вызывающем коде.
STAGE_KEYS = tuple(key for key, _title, _after in TURN_STAGES)

#: Подпись строки замера: одна строка на ход, её удобно искать в журнале.
LATENCY_PREFIX = "Замер хода"


class TurnTimer:
    """Метки этапов одного голосового хода и одна строка в журнал.

    Зачем: спор «что тормозит — модель или голос» решается цифрами, а не
    догадками. Вызывающий код ставит метки по ходу (:data:`TURN_STAGES`), а
    строку собирает этот класс — формат один на все ходы, поэтому замеры
    сравнимы между собой.

    Часы подменяются (``clock=``), поэтому и метки, и формат проверяются тестами
    без реального ожидания. Замер ничего не ломает: неизвестный этап
    игнорируется, а недостающие просто не попадают в строку.
    """

    def __init__(self, clock=None, label: str = "голос"):
        self._clock = clock if clock is not None else time.monotonic
        self._label = label
        self._start = None
        self._marks = {}
        #: Сколько символов ушло в синтез — чтобы понимать длительность речи.
        self.chars = 0

    def start(self, label: str = "") -> "TurnTimer":
        """Начало хода: точка отсчёта (конец записи)."""
        if label:
            self._label = label
        self._start = self._clock()
        self._marks = {"record_end": self._start}
        self.chars = 0
        return self

    def mark(self, stage: str) -> float:
        """Ставит метку этапа и возвращает момент по часам замера."""
        if self._start is None:
            self.start()
        now = self._clock()
        if stage in STAGE_KEYS:
            self._marks[stage] = now
        return now

    def at(self, stage: str):
        """Момент этапа или None, если его не было."""
        return self._marks.get(stage)

    def _delta(self, first: str, second: str):
        start = self._marks.get(first)
        stop = self._marks.get(second)
        if start is None or stop is None:
            return None
        return stop - start

    def _last(self):
        if not self._marks:
            return None
        return max(self._marks.values())

    def line(self) -> str:
        """Одна строка замера: «Замер хода [голос]: STT 0.42 с | модель …»."""
        parts = []
        stt = self._delta("record_end", "stt_done")
        if stt is not None:
            parts.append("STT %.2f с" % stt)

        model = self._delta("llm_start", "llm_done")
        if model is not None:
            first = self._delta("llm_start", "llm_first")
            if first is not None and abs(first - model) > 0.005:
                parts.append("модель %.2f с (первый кусок %.2f с)" % (model, first))
            else:
                # Клиент модели пока не отдаёт текст по кускам: первый кусок и
                # полный текст приходят одновременно, отдельная цифра не врёт,
                # но и не добавляет смысла.
                parts.append("модель %.2f с" % model)

        synth = self._delta("synth_start", "first_audio")
        if synth is not None:
            parts.append("синтез %.2f с" % synth)
        play = self._delta("first_audio", "play_done")
        if play is not None:
            parts.append("воспроизведение %.2f с" % play)

        first_sound = self._delta("record_end", "first_audio")
        if first_sound is not None:
            parts.append("до первого звука %.2f с" % first_sound)

        last = self._last()
        if last is not None and self._start is not None:
            total = "всего %.2f с" % (last - self._start)
            if self.chars:
                total += " (%d симв.)" % self.chars
            parts.append(total)
        if not parts:
            parts.append("меток нет")
        return "%s [%s]: %s" % (LATENCY_PREFIX, self._label, " | ".join(parts))

    def log(self, logger) -> str:
        """Пишет строку замера в журнал одной записью и возвращает её."""
        line = self.line()
        if logger is not None:
            logger.info("%s", line)
        return line
