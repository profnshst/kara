import base64
import fnmatch
import io
import json
import re
from pathlib import Path

from PIL import Image

from .config import VISION_JPEG_QUALITY, VISION_MAX_WIDTH

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
#: Документы: их разбирает core/docs.py (python-docx, pypdf, openpyxl).
DOC_EXTS = {".pdf", ".docx", ".xlsx", ".xlsm"}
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


#: Каталог профилей голоса в каталоге данных. Профиль — биометрия: его место
#: только на диске пользователя, в модель (а значит и на сервер) он не уходит.
VOICE_DIR_NAME = "voice"


def voice_dir() -> Path | None:
    """Каталог профилей голоса (или None, если ядро недоступно)."""
    try:
        from . import paths

        return Path(paths.DATA_DIR) / VOICE_DIR_NAME
    except Exception:  # noqa: BLE001 — без ядра проверка просто не сработает
        return None


def in_voice_dir(path: Path) -> bool:
    """Лежит ли файл в каталоге профилей голоса."""
    root = voice_dir()
    if root is None:
        return False
    try:
        resolved = Path(path).resolve()
        root = root.resolve()
    except OSError:
        return False
    return resolved == root or root in resolved.parents


def looks_like_voice_profile(content: str) -> bool:
    """Похож ли текст на профиль голоса (копию могли унести из каталога данных).

    Профиль — это JSON с непустым вектором и размерностью; по имени такой файл
    не отличить (у владельца он может называться как угодно).
    """
    text = str(content or "").strip()
    if not text.startswith("{"):
        return False
    try:
        data = json.loads(text)
    except ValueError:
        return False
    if not isinstance(data, dict) or "dim" not in data:
        return False
    vector = data.get("vector")
    return isinstance(vector, (list, tuple)) and len(vector) > 8


def _load_docs():
    """Модуль документов подгружается лениво и через одну точку входа.

    Почему не «from . import docs»: если модуль уже загружен, пакетный атрибут
    core.docs отдаёт его раньше, чем sys.modules, и подмена в тестах перестаёт
    действовать (проверки начинали работать с настоящим парсером). Здесь ровно
    одна функция — её и подменяют тесты, и её же можно убрать, если библиотек нет.
    """
    from importlib import import_module

    return import_module(".docs", __package__)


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
    if max_width > 0 and img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, round(img.height * ratio)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def read_text_head(path: Path) -> bytes:
    """Первые MAX_TEXT_BYTES байт файла, не читая его целиком в память.

    Раньше здесь был read_bytes()[:MAX_TEXT_BYTES]: перетаскивание
    многогигабайтного лога тянуло его в память целиком ради 60 КБ среза.
    Мелкие файлы по-прежнему читаются одним read_bytes (одна операция), а
    крупные — через поток с ограничением.
    """
    if path.stat().st_size > MAX_TEXT_BYTES:
        with path.open("rb") as fh:
            return fh.read(MAX_TEXT_BYTES)
    return path.read_bytes()[:MAX_TEXT_BYTES]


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
        try:
            exists = p.is_file()
        except OSError as e:
            # pathlib пробрасывает EACCES из is_file(): недоступный путь не
            # должен ронять весь список вложений.
            notes.append("Не смогла открыть файл: %s (%s)" % (p.name, e.__class__.__name__))
            continue
        if not exists:
            notes.append("Файл не найден: %s" % p.name)
            continue
        if looks_secret(p):
            notes.append("Файл похож на секрет, не отправляю: %s" % p.name)
            continue
        if in_voice_dir(p):
            # Профиль голоса — биометрия. Владелец просил не отправлять отпечатки
            # никуда; вложение уходит модели, то есть на сервер (нашла core-security).
            notes.append("Это файл голосового профиля — не отправляю: %s" % p.name)
            continue
        ext = p.suffix.lower()
        if ext in IMAGE_EXTS:
            if len(images) >= MAX_IMAGES:
                notes.append("Картинок больше %d — пропустила %s" % (MAX_IMAGES, p.name))
                continue
            try:
                with Image.open(p) as img:
                    img.load()
                    # Кодируем, пока файл открыт: закрытый Image работает не во
                    # всех версиях Pillow.
                    images.append(image_to_b64(img, VISION_MAX_WIDTH, VISION_JPEG_QUALITY))
            except Exception:
                notes.append("Не смогла открыть картинку: %s" % p.name)
            continue
        if ext in TEXT_EXTS:
            try:
                data = read_text_head(p)
            except Exception:
                notes.append("Не смогла прочитать файл: %s" % p.name)
                continue
            content = decode_text(data)
            if KEY_PATTERN.search(content):
                notes.append("В файле %s найден ключ API — не отправляю" % p.name)
                continue
            if looks_like_voice_profile(content):
                # Копию профиля могли унести из каталога данных (например, бэкап):
                # узнаём биометрию по содержимому, а не по месту.
                notes.append("Это профиль голоса (биометрия) — не отправляю: %s" % p.name)
                continue
            texts.append("Файл %s:\n%s" % (p.name, content))
            continue
        if ext in DOC_EXTS:
            # Разбор документов живёт отдельным модулем: он же нужен инструментам
            # создания и правки. Импорт ленивый — если библиотек нет (их поставляет
            # сборка), чат продолжает работать и честно говорит об этом.
            try:
                docs_mod = _load_docs()
            except Exception:
                notes.append("Такой формат пока не читаю: %s" % p.name)
                continue
            try:
                content = docs_mod.read_document(str(p))
            except Exception as e:
                notes.append("Не смогла прочитать документ: %s (%s)" % (p.name, e.__class__.__name__))
                continue
            if content.strip().startswith(getattr(docs_mod, "NO_TEXT_LAYER", "\0")[:40]):
                # Скан: текстового слоя нет вовсе. Сначала ЛОКАЛЬНЫЙ OCR — он
                # отдаёт текст, а не картинки, поэтому длинный скан читается
                # целиком и стоит в разы дешевле (просьба владельца 18.11.2026).
                # Не вышло (нет OCR или текста) — показываем страницы зрению.
                scanned = ""
                try:
                    scanned = docs_mod.pdf_scan_text(str(p))
                except Exception as e:  # noqa: BLE001 — скан не важнее остальных файлов
                    notes.append(
                        "Скан %s: распознать не удалось (%s)" % (p.name, e.__class__.__name__)
                    )
                if scanned.strip():
                    if KEY_PATTERN.search(scanned):
                        notes.append("В скане %s найден ключ API — не отправляю" % p.name)
                        continue
                    texts.append("Файл %s (распознанный скан):\n%s" % (p.name, scanned))
                    notes.append("Скан %s: распознала текст локально (OCR)" % p.name)
                    continue
                pages = []
                try:
                    pages = docs_mod.pdf_scan_pages(str(p))
                except Exception as e:  # noqa: BLE001 — скан не важнее остальных файлов
                    notes.append(
                        "Скан %s не удалось показать: %s" % (p.name, e.__class__.__name__)
                    )
                room = MAX_IMAGES - len(images)
                if pages and room > 0:
                    shown = pages[:room]
                    images.extend(shown)
                    notes.append(
                        "Скан %s: текстового слоя нет — смотрю %d страниц(ы) глазами"
                        % (p.name, len(shown))
                    )
                    continue
                if pages:
                    notes.append("Картинок уже максимум — скан %s не показала" % p.name)
                    continue
                notes.append("В документе %s нет текста" % p.name)
                continue
            if not content.strip():
                notes.append("В документе %s нет текста" % p.name)
                continue
            # Ключ API может лежать и внутри документа — проверяем извлечённый текст.
            if KEY_PATTERN.search(content):
                notes.append("В файле %s найден ключ API — не отправляю" % p.name)
                continue
            texts.append("Файл %s:\n%s" % (p.name, content))
            continue
        notes.append("Такой формат пока не читаю: %s" % p.name)
    return texts, images, notes
