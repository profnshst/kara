"""Регрессия: кодировка .env не должна ронять ядро.

Установщик (Inno Setup) писал .env в ANSI/cp1251, а python-dotenv читает файл
как UTF-8. На кириллице в комментариях это давало UnicodeDecodeError прямо при
импорте core.config — приложение не стартовало вообще после установки.
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import config  # noqa: E402

KEY = "KARA_ENV_ENCODING_TEST"


class EnvEncodingTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop(KEY, None)

    def _written(self, text: str, encoding: str) -> Path:
        # Каталог убираем за собой: раньше он оставался навсегда — в %TEMP%
        # накопилось 1 059 пустых kara_env_* (найдено 18.11.2026).
        folder = Path(tempfile.mkdtemp(prefix="kara_env_"))
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / ".env"
        path.write_bytes(text.encode(encoding))
        return path

    def test_cp1251_env_is_read_without_error(self):
        path = self._written("# Комментарий по-русски\n%s=значение\n" % KEY, "cp1251")
        encoding = config.load_env_file(path)
        self.assertTrue(encoding, "cp1251-файл не прочитан ни одной кодировкой")
        self.assertEqual(os.environ.get(KEY), "значение")

    def test_utf8_env_is_read(self):
        path = self._written("# Комментарий\n%s=значение\n" % KEY, "utf-8")
        encoding = config.load_env_file(path)
        self.assertEqual(encoding, "utf-8-sig")
        self.assertEqual(os.environ.get(KEY), "значение")

    def test_utf8_with_bom_is_read(self):
        path = self._written("# Комментарий\n%s=значение\n" % KEY, "utf-8-sig")
        self.assertEqual(config.load_env_file(path), "utf-8-sig")
        self.assertEqual(os.environ.get(KEY), "значение")

    def test_missing_file_is_not_an_error(self):
        absent = Path(tempfile.gettempdir()) / "kara_absent_env_file.env"
        self.assertEqual(config.load_env_file(absent), "")

    def test_module_level_env_encoding_is_recorded(self):
        # Значение должно быть строкой ('' если .env нет) и не бросать исключений.
        self.assertIsInstance(config.ENV_ENCODING, str)


if __name__ == "__main__":
    unittest.main()
