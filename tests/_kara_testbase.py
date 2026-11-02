"""Общая обвязка независимых тестов Kara (только stdlib).

ВАЖНО: этот модуль обязан импортироваться РАНЬШЕ любого `core.*`, потому что
`core.paths` вычисляет DATA_DIR/LOG_DIR/TEMP_DIR на импорте. Здесь мы уводим
каталог данных во временную папку (KARA_DATA_DIR), чтобы тесты никогда не
трогали %LOCALAPPDATA%\\Kara и F:\\Кара\\.env.

Дальше каждый тест-кейс подменяет paths.DATA_DIR/LOG_DIR/TEMP_DIR на свой
собственный временный каталог (setUp/cleanup) — изоляция между тестами.
"""

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Единый временный корень на весь прогон; из него берутся пути до импорта core.
_RUN_ROOT = Path(tempfile.mkdtemp(prefix="kara_test_run_"))
os.environ["KARA_DATA_DIR"] = str(_RUN_ROOT / "data")
os.environ["KARA_LOG_DIR"] = str(_RUN_ROOT / "logs")
os.environ["KARA_TEMP_DIR"] = str(_RUN_ROOT / "temp")
# Токен моста не должен приходить из окружения разработчика.
os.environ.pop("KARA_BRIDGE_TOKEN", None)


def _cleanup_run_root():
    shutil.rmtree(_RUN_ROOT, ignore_errors=True)


atexit.register(_cleanup_run_root)

from core import paths  # noqa: E402  (импорт строго после установки env)


class KaraTestCase:
    """Миксин: свой временный каталог данных на каждый тест."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kara_case_"))
        self.data = self.tmp / "data"
        self.logdir = self.tmp / "logs"
        self.tempdir = self.tmp / "temp"
        # Проект-заглушка: legacy-файлы не должны читаться из реального F:\Кара.
        self.project = self.tmp / "project"
        for folder in (self.data, self.logdir, self.tempdir, self.project):
            folder.mkdir(parents=True, exist_ok=True)

        for name, value in (
            ("DATA_DIR", self.data),
            ("LOG_DIR", self.logdir),
            ("TEMP_DIR", self.tempdir),
            ("PROJECT_ROOT", self.project),
        ):
            patcher = mock.patch.object(paths, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- удобные ассерты -------------------------------------------------
    def assertUnder(self, path, folder, msg=None):
        p = Path(path).resolve()
        root = Path(folder).resolve()
        if root not in p.parents and p != root:
            raise AssertionError(msg or "%s не внутри %s" % (p, root))
