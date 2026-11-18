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
import time
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def remove_tree(path, attempts: int = 6) -> None:
    """Удаляет каталог, повторяя попытку при временной блокировке Windows.

    Одного `rmtree` мало: тесты запускают дочерние процессы (PowerShell, python,
    Edge) с `cwd` внутри временного каталога, а Windows не даёт удалить каталог,
    пока он — текущий каталог живого процесса. Процесс уже завершился, но
    дескриптор отпускается не мгновенно. Без повторов за полный прогон
    оставалось 23 каталога (проверено 18.11.2026), с повторами — один
    (профиль Edge, он отпускается дольше всех). Повторы бесплатны: спим только
    если каталог действительно остался.
    """
    target = Path(path)
    for attempt in range(max(1, attempts)):
        shutil.rmtree(target, ignore_errors=True)
        if not target.exists():
            return
        time.sleep(0.1 * (attempt + 1))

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
        # ИДЕМПОТЕНТНО, и это не мелочь: unittest зовёт и setUp, и asyncSetUp, а
        # классы на IsolatedAsyncioTestCase поднимают каталог в asyncSetUp — то
        # есть setUp выполняется ДВАЖДЫ. Раньше это создавало второй каталог, а
        # tearDown убирал только последний: в %TEMP% накопилось 12 609 пустых
        # kara_case_* (найдено 18.11.2026, самая старая — от 02.11).
        if getattr(self, "tmp", None) is not None and Path(self.tmp).is_dir():
            return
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

        # Уборку вешаем на addCleanup, а НЕ только на tearDown. Причина: tearDown
        # выполняется ДО cleanups, а тесты логирования (test_adversarial) закрывают
        # файловые обработчики именно в addCleanup — к моменту tearDown лог-файл ещё
        # открыт, rmtree спотыкается и каталог с logs/ остаётся. addCleanup идут
        # LIFO: этот зарегистрирован раньше пользовательских, значит выполнится
        # последним — уже после закрытия обработчиков.
        self.addCleanup(remove_tree, self.tmp)

        # Возврат cwd регистрируем ПОСЛЕ уборки: cleanups идут LIFO, поэтому
        # текущий каталог вернётся на место раньше, чем мы попробуем удалить
        # временный. Иначе тесты рабочей папки (test_workdir) уводят cwd
        # процесса внутрь tmp, а Windows не даёт удалить текущий каталог —
        # за прогон оставалось 7 каталогов (проверено 18.11.2026).
        self._cwd = os.getcwd()
        self.addCleanup(self._restore_cwd)

    def _restore_cwd(self) -> None:
        """Возвращает текущий каталог процесса туда, где он был до теста."""
        try:
            os.chdir(self._cwd)
        except OSError:  # каталог мог исчезнуть — тогда просто не трогаем
            pass

    def tearDown(self):
        # Ранняя попытка: если ничего не держит файлы, каталог исчезнет сразу.
        # Гарантию даёт addCleanup выше — он сработает и после cleanups теста.
        remove_tree(self.tmp)

    # --- удобные ассерты -------------------------------------------------
    def assertUnder(self, path, folder, msg=None):
        p = Path(path).resolve()
        root = Path(folder).resolve()
        if root not in p.parents and p != root:
            raise AssertionError(msg or "%s не внутри %s" % (p, root))
