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


TEMP_PATTERNS = ("kara_*.mp3", "kara_ptt_*.wav", "kara_*.jpg", "kara_*.tmp")


def cleanup_temp(max_age_seconds: float = 3600.0) -> int:
    """Удаляет временные файлы Kara старше max_age_seconds.

    Чистит и наш каталог, и прежние места: %TEMP% и %TEMP%\\kara_paste.
    Возвращает число удалённых файлов.
    """
    now = time.time()
    removed = 0
    folders = [TEMP_DIR, Path(tempfile.gettempdir()), Path(tempfile.gettempdir()) / "kara_paste"]
    for folder in folders:
        if not folder.is_dir():
            continue
        for pattern in TEMP_PATTERNS:
            for item in folder.glob(pattern):
                try:
                    if now - item.stat().st_mtime < max_age_seconds:
                        continue
                    item.unlink()
                    removed += 1
                except OSError:
                    continue
    return removed
