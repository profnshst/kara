import html
import re
import ssl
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


def find_urls(text: str) -> list:
    seen = []
    for url in URL_RE.findall(text or ""):
        url = url.rstrip(".,;:!?)»")
        if url not in seen:
            seen.append(url)
    return seen


def fetch_text(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8"},
    )
    try:
        if certifi is not None:
            ctx = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(req, timeout=12, context=ctx) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read(600_000)
        else:
            with urllib.request.urlopen(req, timeout=12) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read(600_000)
    except Exception as e:
        return "Не удалось открыть страницу: %s." % e.__class__.__name__
    charset = "utf-8"
    m = re.search(r"charset=([\w\-]+)", ctype)
    if m:
        charset = m.group(1)
    try:
        page = raw.decode(charset, "replace")
    except LookupError:
        page = raw.decode("utf-8", "replace")
    if "html" in ctype or "<html" in page.lower() or "<body" in page.lower():
        page = re.sub(r"(?is)<(script|style|noscript|svg)\b[^>]*>.*?</\1>", " ", page)
        page = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>|</tr>", "\n", page)
        text = html.unescape(re.sub(r"[ \t\r\f\v]+", " ", page))
        text = re.sub(r"\n\s*\n+", "\n", re.sub(r"\n ", "\n", TAG_STRICT.sub(" ", text)))
        text = "\n".join(line.strip() for line in text.splitlines())
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
    else:
        text = page.strip()
    if not text:
        return "Страница пустая или не содержит текста."
    return text[:MAX_CHARS]
