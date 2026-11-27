import codecs
import html
import re
import ssl
import urllib.parse
import urllib.request

try:
    import certifi
except ImportError:
    certifi = None

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Kara/1.0"
URL_RE = re.compile(r"https?://[^\s<>\"'\]]+")
# Объявлено до первого использования в fetch_text (иначе NameError).
TAG_STRICT = re.compile(r"<[^>]+>")
MAX_CHARS = 9000
#: Сколько байт страницы читаем (было литералом 600_000 внутри fetch_text).
MAX_BYTES = 600_000
# Кодировку часто пишут только в <meta>: заголовок «text/html» без charset, а
# в теле — <meta charset="windows-1251">. Без этого разбора страница
# декодировалась как UTF-8 и превращалась в мусор.
META_CHARSET_RE = re.compile(
    rb"<meta[^>]{0,400}?charset\s*=\s*[\"']?\s*([A-Za-z0-9_\-]+)", re.I
)
SNIFF_BYTES = 4096
TRAILING_PUNCT = ".,;:!?»…\"'"
BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def _known_charset(name) -> str:
    """Каноническое имя кодировки или '' для неизвестной."""
    if not name:
        return ""
    try:
        return codecs.lookup(str(name).strip().lower()).name
    except (LookupError, TypeError, ValueError):
        return ""


def _sniff_charset(raw: bytes) -> str:
    """Кодировка из BOM или <meta>, если заголовок её не назвал."""
    for bom, name in BOMS:
        if raw.startswith(bom):
            return _known_charset(name)
    m = META_CHARSET_RE.search(raw[:SNIFF_BYTES])
    return _known_charset(m.group(1).decode("ascii", "ignore")) if m else ""


def decode_page(raw: bytes, declared: str = "") -> str:
    """Декодирует страницу: заголовок > BOM/meta > UTF-8, без исключений."""
    charset = _known_charset(declared) or _sniff_charset(raw) or "utf-8"
    return raw.decode(charset, "replace")


def find_urls(text: str) -> list:
    seen = []
    for url in URL_RE.findall(text or ""):
        url = url.rstrip(TRAILING_PUNCT)
        # Закрывающая скобка — часть адреса, только если открывающая тоже
        # внутри: /wiki/Foo_(bar) сохраняем, а «(https://ya.ru/x)» — нет.
        while url.endswith(")") and url.count("(") < url.count(")"):
            url = url[:-1]
        if url and url not in seen:
            seen.append(url)
    return seen


NEEDS_QUOTING_RE = re.compile(r"[^\x21-\x7e]")


def _ascii_url(url: str) -> str:
    """Приводит адрес к ASCII: urllib не умеет кириллицу в URL.

    Ссылки вида https://ru.wikipedia.org/wiki/Привет (их же находит find_urls)
    роняли запрос в UnicodeEncodeError — страница не открывалась вообще.
    Адрес из печатных ASCII-символов возвращается без изменений.
    """
    if not NEEDS_QUOTING_RE.search(url):
        return url
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc
    try:
        netloc.encode("ascii")
    except UnicodeEncodeError:
        userinfo, _, hostport = netloc.rpartition("@")
        host, _, port = hostport.partition(":")
        host = host.encode("idna").decode("ascii")
        netloc = (userinfo + "@" if userinfo else "") + host + ((":" + port) if port else "")
    return urllib.parse.urlunsplit((
        parts.scheme,
        netloc,
        urllib.parse.quote(parts.path, safe="/%:@!$&'()*+,;=~-._"),
        urllib.parse.quote(parts.query, safe="=&%:@!$'()*+,;/?~-._"),
        urllib.parse.quote(parts.fragment, safe="%:/?&=~"),
    ))


def _declared_length(resp) -> int:
    """Content-Length страницы, если сервер его назвал (иначе 0).

    Нужен, чтобы честно сказать «прочитана только часть страницы»: сам read()
    ограничен, и по нему не видно, остались ли данные за лимитом.
    """
    try:
        value = resp.headers.get("Content-Length")
    except Exception:  # noqa: BLE001 — заголовков может не быть вовсе
        return 0
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _cut_text(text: str, bytes_cut: bool = False) -> str:
    """Обрезка до MAX_CHARS с ЧЕСТНОЙ пометкой (пометка входит в лимит).

    Раньше текст молча уходил как text[:MAX_CHARS], и модель считала выжимку
    полной. В браузерном пути пометка «текст страницы обрезан» есть, и промпт
    прямо учит модель на неё опираться, — держим то же слово здесь.
    """
    if len(text) <= MAX_CHARS and not bytes_cut:
        return text
    if len(text) > MAX_CHARS:
        what = "показано начало (лимит %d символов)" % MAX_CHARS
        if bytes_cut:
            what += ", прочитаны первые %d КБ страницы" % (MAX_BYTES // 1024)
    else:
        what = "прочитаны первые %d КБ страницы" % (MAX_BYTES // 1024)
    note = "\n\n[текст страницы обрезан: %s]" % what
    keep = max(0, MAX_CHARS - len(note))
    return text[:keep] + note


def fetch_text(url: str) -> str:
    url = _ascii_url(url)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8"},
    )
    try:
        if certifi is not None:
            ctx = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(req, timeout=12, context=ctx) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read(MAX_BYTES)
                bytes_cut = _declared_length(resp) > len(raw)
        else:
            with urllib.request.urlopen(req, timeout=12) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read(MAX_BYTES)
                bytes_cut = _declared_length(resp) > len(raw)
    except Exception as e:
        return "Не удалось открыть страницу: %s." % e.__class__.__name__
    charset = ""
    m = re.search(r"charset\s*=\s*[\"']?([\w\-]+)", ctype)
    if m:
        charset = m.group(1)
    page = decode_page(raw, charset)
    if "html" in ctype or "<html" in page.lower() or "<body" in page.lower():
        page = re.sub(r"(?is)<(script|style|noscript|svg)\b[^>]*>.*?</\1>", " ", page)
        page = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>|</tr>", "\n", page)
        # Сначала СНИМАЕМ теги и только потом раскрываем сущности: иначе
        # «&lt;div&gt;» становился настоящим тегом и вырезался вместе с ним —
        # пример кода со страницы исчезал из текста (находка 27.11.2026).
        text = html.unescape(re.sub(r"[ \t\r\f\v]+", " ", TAG_STRICT.sub(" ", page)))
        text = re.sub(r"\n\s*\n+", "\n", re.sub(r"\n ", "\n", text))
        text = "\n".join(line.strip() for line in text.splitlines())
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
    else:
        text = page.strip()
    if not text:
        return "Страница пустая или не содержит текста."
    return _cut_text(text, bytes_cut)
