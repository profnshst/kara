"""Логирование Kara.

Правила:
* всё пишется в файл с ротацией и в stdout (если он есть — у pythonw его нет);
* stdout/stderr принудительно переводятся в UTF-8 с errors="replace",
  иначе печать символа вне CP1251 роняет обработку ответа (был реальный баг:
  'charmap' codec can't encode character '\\xd7');
* содержимое ответов модели, буфера обмена, скриншотов и файлов в лог по
  умолчанию НЕ попадает — только через content() и только в режиме --verbose.
"""

import logging
import sys
from logging.handlers import RotatingFileHandler

from . import paths

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_CONFIGURED = False
VERBOSE = False


def _reconfigure(stream) -> None:
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def setup(verbose: bool = False) -> None:
    global _CONFIGURED, VERBOSE
    if _CONFIGURED:
        return
    _CONFIGURED = True
    VERBOSE = verbose

    if sys.stdout is not None:
        _reconfigure(sys.stdout)
    if sys.stderr is not None:
        _reconfigure(sys.stderr)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)

    formatter = logging.Formatter(_FORMAT)
    paths.ensure_dirs()
    try:
        handler = RotatingFileHandler(
            paths.LOG_DIR / "core.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(formatter)
        root.addHandler(handler)
    except OSError:
        pass

    # У pythonw (установленная сборка) консоли нет — только файл.
    if sys.stdout is not None:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(formatter)
        root.addHandler(console)

    # Штатный обрыв клиента моста — не ошибка приложения.
    logging.getLogger("websockets").setLevel(logging.CRITICAL)
    logging.getLogger("openai").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def get(name: str) -> logging.Logger:
    return logging.getLogger(name)


def content(text, limit: int = 200) -> str:
    """Безопасное представление пользовательского текста для лога."""
    if text is None:
        return "-"
    value = str(text)
    if VERBOSE:
        flat = " ".join(value.split())
        return flat[:limit] + ("…" if len(flat) > limit else "")
    return "[%d символов]" % len(value)
