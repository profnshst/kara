"""Единые пути Kara.

Правило: всё изменяемое во время работы (история, настройки, логи, временные
файлы, ключ) живёт в каталоге данных пользователя, а не в дереве проекта.

Каталог данных по умолчанию: %LOCALAPPDATA%\\Kara
Переопределяется переменными окружения (используется в тестах и при отладке):
    KARA_DATA_DIR, KARA_LOG_DIR, KARA_TEMP_DIR
"""

import os
import shutil
import tempfile
import time
from pathlib import Path

APP_NAME = "Kara"
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Файлы, которые в старых версиях лежали в корне проекта.
LEGACY_FILES = ("history.json", "settings.json", ".welcomed")


def _env_path(name: str):
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else None


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / ("." + APP_NAME.lower())


DATA_DIR = _env_path("KARA_DATA_DIR") or _default_data_dir()
LOG_DIR = _env_path("KARA_LOG_DIR") or (DATA_DIR / "logs")
TEMP_DIR = _env_path("KARA_TEMP_DIR") or (DATA_DIR / "temp")


def ensure_dirs() -> None:
    for folder in (DATA_DIR, LOG_DIR, TEMP_DIR):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def resolve(name: str) -> Path:
    """Путь для записи пользовательского файла (в каталоге данных)."""
    ensure_dirs()
    return DATA_DIR / name


def legacy_path(name: str) -> Path:
    """Путь к файлу старого формата (в корне проекта)."""
    return PROJECT_ROOT / name


def read_text(name: str, encoding: str = "utf-8"):
    """Читает файл данных: сначала из каталога данных, затем legacy из корня."""
    ensure_dirs()
    for path in (DATA_DIR / name, legacy_path(name)):
        try:
            return path.read_text(encoding=encoding)
        except OSError:
            continue
    return None


def migrate_legacy() -> list:
    """Копирует файлы старого формата в каталог данных. Возвращает список имён."""
    ensure_dirs()
    moved = []
    for name in LEGACY_FILES:
        src, dst = legacy_path(name), DATA_DIR / name
        if src.exists() and not dst.exists():
            try:
                shutil.copy2(src, dst)
                moved.append(name)
            except OSError:
                continue
    return moved


def temp_file(prefix: str, suffix: str) -> Path:
    """Новый временный файл Kara в нашем каталоге (подчищается cleanup_temp)."""
    ensure_dirs()
    try:
        fd, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=str(TEMP_DIR))
        os.close(fd)
        return Path(name)
    except OSError:
        return Path(tempfile.gettempdir()) / (prefix + os.urandom(6).hex() + suffix)


#: Шаблоны уборки. Раньше здесь были только mp3/ptt-wav/jpg/tmp, поэтому
#: kara_page_*.png (main.py:4483), kara_scan_*.png (docs.py:447),
#: kara_ocr_*.ps1/.lst/.json (ocr.py:140,181-183), kara_sapi_*.wav (tts.py:1041)
#: и kara_local_*.wav (tts.py:1105) не убирались никогда — проба 27.11.2026:
#: cleanup_temp(0) удалил 4 вида из 9. Префиксы перечислены точно, а не одним
#: «kara_*.*»: чужой файл с нашим началом имени уборка трогать не должна
#: (это проверяет test_cleanup_temp_leaves_foreign_files_alone).
TEMP_PATTERNS = (
    "kara_*.mp3",  # tts.py — озвучка (prefix задаёт вызывающий)
    "kara_*.tmp",  # temp_file по умолчанию
    "kara_ptt_*.wav",  # mic.py — запись с микрофона
    "kara_sapi_*.wav",  # tts.py — SAPI
    "kara_local_*.wav",  # tts.py — локальный голос
    "kara_paste_*.jpg",  # main.py — картинка из буфера
    "kara_page_*.png",  # main.py — кадр для зрения
    "kara_scan_*.png",  # docs.py — страница скана PDF
    "kara_ocr_*.ps1",  # ocr.py — скрипт (и kara_ocr_langs_*.ps1)
    "kara_ocr_*.lst",  # ocr.py — список файлов
    "kara_ocr_*.json",  # ocr.py — вывод OCR
)


def cleanup_temp(max_age_seconds: float = 3600.0) -> int:
    """Удаляет временные файлы Kara старше max_age_seconds.

    Чистит и наш каталог, и прежние места: %TEMP% и %TEMP%\\kara_paste,
    а также недописанные *.tmp в каталоге данных (например history.json.tmp,
    оставшийся после аварийного завершения между записью и os.replace).
    max_age_seconds <= 0 означает «удалить все подходящие файлы независимо от
    возраста» (на Windows часы имеют гранулярность ~15 мс, поэтому сравнение
    строго «моложе нуля секунд» иначе не удаляло бы ничего).
    Возвращает число удалённых файлов.
    """
    now = time.time()
    removed = 0
    seen = set()

    def sweep(folder: Path, patterns, min_age: float) -> None:
        nonlocal removed
        if not folder.is_dir():
            return
        for pattern in patterns:
            for item in folder.glob(pattern):
                try:
                    resolved = str(item.resolve()).lower()
                except OSError:
                    resolved = str(item).lower()
                if resolved in seen:
                    continue
                seen.add(resolved)
                try:
                    if min_age > 0 and now - item.stat().st_mtime < min_age:
                        continue
                    item.unlink()
                    removed += 1
                except OSError:
                    continue

    temp_folders = [TEMP_DIR, Path(tempfile.gettempdir()), Path(tempfile.gettempdir()) / "kara_paste"]
    for folder in temp_folders:
        sweep(folder, TEMP_PATTERNS, max_age_seconds)
    # Промежуточные файлы записываются и живут секунды: в каталоге данных
    # используем безопасный минимум, чтобы не задеть активную запись.
    sweep(DATA_DIR, ("*.tmp",), max(max_age_seconds, 300.0))
    return removed
