"""Версия приложения — единый источник истины.

В дереве разработки читается файл VERSION в корне проекта, в установленной
сборке он копируется рядом с ядром. Если файла нет — используется константа.
"""

from pathlib import Path

_FALLBACK = "1.1.0"


def _read() -> str:
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "VERSION", here / "VERSION"):
        try:
            value = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return _FALLBACK


VERSION = _read()
