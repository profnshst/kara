import base64
import fnmatch
import io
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
MAX_TEXT_BYTES = 60_000
MAX_IMAGES = 4
MAX_FILES = 8


def looks_secret(path: Path) -> bool:
    """Имя файла похоже на секрет — такой файл в чат не уходит."""
    name = path.name.lower()
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_PATTERNS)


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
                try:
                    content = data.decode("utf-8")
                except UnicodeDecodeError:
                    content = data.decode("cp1251", "replace")
                texts.append("Файл %s:\n%s" % (p.name, content))
            except Exception:
                notes.append("Не смогла прочитать файл: %s" % p.name)
            continue
        notes.append("Такой формат пока не читаю: %s" % p.name)
    return texts, images, notes
