import base64
import fnmatch
import io
import re
from pathlib import Path

from PIL import Image

from .config import VISION_JPEG_QUALITY, VISION_MAX_WIDTH

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
TEXT_EXTS = {
    ".txt", ".md", ".py", ".js", ".ts", ".json", ".csv", ".log", ".ini",
    ".cfg", ".xml", ".html", ".htm", ".css", ".yml", ".yaml", ".c", ".cpp",
    ".h", ".hpp", ".cs", ".java", ".gd", ".gdshader", ".tscn", ".sh", ".bat",
    ".ps1", ".sql", ".toml", ".tex", ".srt",
}
# Файлы, похожие на секреты: их не читаем и не отправляем в чат
# (перетаскивание .env раньше утекало API-ключом).
SECRET_PATTERNS = (
    ".env*", "*.env", "id_rsa*", "id_ed25519*", "*.pem", "*.key", "*.pfx",
    "*.p12", "credentials*", "*token*", "*secret*",
)
# Ключ внутри обычного текстового файла (жёсткая ссылка на .env, вставка в
# заметку) — тоже не отправляем. Левая граница обязательна: иначе «risk-
# management-frameworks-and-tools» ловится как ключ (sk- внутри слова).
KEY_PATTERN = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{16,}")
MAX_TEXT_BYTES = 60_000
MAX_IMAGES = 4
MAX_FILES = 8


def looks_secret(path: Path) -> bool:
    """Имя файла похоже на секрет — такой файл в чат не уходит."""
    name = path.name.lower()
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_PATTERNS)


def decode_text(data: bytes) -> str:
    """UTF-8, при явной не-UTF8 кодировке — cp1251.

    Срез по MAX_TEXT_BYTES может разорвать многобайтовый символ: тогда ошибка
    у самого конца данных, и испорчен только обрезанный хвост — его отбрасываем,
    а остальное читаем как UTF-8 (иначе весь русский текст уехал бы в cp1251).
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        truncated_tail = (
            len(data) >= MAX_TEXT_BYTES and e.end >= len(data) - 3
        )
        if truncated_tail:
            return data[: e.start].decode("utf-8", "replace")
        return data.decode("cp1251", "replace")


def image_to_b64(img: Image.Image, max_width: int, quality: int) -> str:
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, round(img.height * ratio)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def build_attachments(paths) -> tuple:
    texts = []
    images = []
    notes = []
    seen = set()
    for raw in list(paths)[:MAX_FILES]:
        p = Path(str(raw))
        key = str(p).lower()
        if key in seen:
            continue
        seen.add(key)
        if not p.is_file():
            notes.append("Файл не найден: %s" % p.name)
            continue
        if looks_secret(p):
            notes.append("Файл похож на секрет, не отправляю: %s" % p.name)
            continue
        ext = p.suffix.lower()
        if ext in IMAGE_EXTS:
            if len(images) >= MAX_IMAGES:
                notes.append("Картинок больше %d — пропустила %s" % (MAX_IMAGES, p.name))
                continue
            try:
                with Image.open(p) as img:
                    img.load()
                images.append(image_to_b64(img, VISION_MAX_WIDTH, VISION_JPEG_QUALITY))
            except Exception:
                notes.append("Не смогла открыть картинку: %s" % p.name)
            continue
        if ext in TEXT_EXTS:
            try:
                data = p.read_bytes()[:MAX_TEXT_BYTES]
            except Exception:
                notes.append("Не смогла прочитать файл: %s" % p.name)
                continue
            content = decode_text(data)
            if KEY_PATTERN.search(content):
                notes.append("В файле %s найден ключ API — не отправляю" % p.name)
                continue
            texts.append("Файл %s:\n%s" % (p.name, content))
            continue
        notes.append("Такой формат пока не читаю: %s" % p.name)
    return texts, images, notes
