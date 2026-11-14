"""Пути от рабочей папки Кары, а не от каталога запуска программы.

Ошибка жила с этапа 1 и нашлась живой проверкой 06.11.2026: субагент попросил
`list_dir` без пути, получил список папки ПРОГРАММЫ (`core`, `preview`, `python`,
`unins000.exe`) и сам заметил, что `dir` показывает совсем другое. Причина: при
отсутствии аргумента обработчик брал «.», то есть текущий каталог процесса — у
установленной Кары это каталог установки, а не рабочая папка владельца.

Теперь база всех относительных путей — `ctx.workdir`; это же относится к чтению и
записи файлов, чтобы инструмент вёл себя одинаково независимо от того, откуда
запущено ядро.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core.tools import builtin  # noqa: E402
from core.tools.dispatch import ToolContext  # noqa: E402
from core.tools.registry import MODE_SANDBOX  # noqa: E402

PROJECT_ROOT = _kara_testbase.PROJECT_ROOT


class ListDirBaseTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.work = Path(self.tmp) / "рабочая"
        self.work.mkdir(parents=True, exist_ok=True)
        (self.work / "файл-владельца.txt").write_text("мой файл", encoding="utf-8")
        (self.work / "подпапка").mkdir()
        self.ctx = ToolContext(workdir=self.work, mode=MODE_SANDBOX)

    def test_without_path_lists_workdir(self):
        out = builtin.list_dir({}, self.ctx)
        self.assertIn("файл-владельца.txt", out)
        self.assertIn("подпапка", out)
        self.assertEqual(out.splitlines()[0], str(self.work), "показан не рабочий каталог")

    def test_does_not_list_program_directory(self):
        """Каталог запуска (проект/папка программы) в вывод попасть не должен."""
        out = builtin.list_dir({}, self.ctx)
        for foreign in ("preview", "unins000", ".venv", "installer", "assets"):
            self.assertNotIn(foreign, out, "в списке оказался каталог программы: %s" % foreign)

    def test_dot_means_workdir(self):
        out = builtin.list_dir({"path": "."}, self.ctx)
        self.assertIn("файл-владельца.txt", out)

    def test_relative_subfolder_is_inside_workdir(self):
        out = builtin.list_dir({"path": "подпапка"}, self.ctx)
        self.assertEqual(out.splitlines()[0], str(self.work / "подпапка"))

    def test_relative_file_read_from_workdir(self):
        out = builtin.read_file({"path": "файл-владельца.txt"}, self.ctx)
        self.assertIn("мой файл", out)

    def test_relative_file_written_to_workdir(self):
        out = builtin.write_file({"path": "новый.txt", "content": "проверка"}, self.ctx)
        self.assertTrue((self.work / "новый.txt").is_file(), out)
        self.assertFalse(
            (PROJECT_ROOT / "новый.txt").exists(),
            "файл записался в каталог запуска, а не в рабочую папку",
        )

    def test_absolute_path_still_works(self):
        target = self.work / "абсолютный.txt"
        target.write_text("да", encoding="utf-8")
        self.assertIn("да", builtin.read_file({"path": str(target)}, self.ctx))

    def test_resolve_helper_keeps_absolute_paths(self):
        absolute = self.work / "файл-владельца.txt"
        self.assertEqual(builtin.resolve_in_workdir(str(absolute), self.ctx), absolute)
        self.assertEqual(builtin.resolve_in_workdir("", self.ctx), self.work)
        self.assertEqual(builtin.resolve_in_workdir(None, self.ctx), self.work)
        self.assertEqual(builtin.resolve_in_workdir("подпапка", self.ctx), self.work / "подпапка")


class GuardStillAppliesTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Новая база путей не должна открывать выход за рабочую папку."""

    def setUp(self):
        super().setUp()
        from core.tools import register_builtin

        register_builtin()

    def test_outside_read_is_allowed_and_write_asks(self):
        """Чтение снаружи свободно, а запись вне папки спрашивает человека."""
        from core.tools.dispatch import Dispatcher

        work = Path(self.tmp) / "рабочая"
        work.mkdir(parents=True, exist_ok=True)
        outside = Path(self.tmp) / "снаружи.txt"
        outside.write_text("данные", encoding="utf-8")
        asked = []
        ctx = ToolContext(
            workdir=work, mode=MODE_SANDBOX,
            confirm=lambda text, kind: asked.append(kind) or False,
        )
        dispatcher = Dispatcher(ctx)
        self.assertIn("данные", dispatcher.run("read_file", {"path": str(outside)}))
        result = dispatcher.run(
            "write_file", {"path": str(Path(self.tmp) / "новый.txt"), "content": "x"}
        )
        self.assertTrue(asked, "запись вне папки без вопроса: %r" % result[:120])
        self.assertFalse((Path(self.tmp) / "новый.txt").exists())


if __name__ == "__main__":
    unittest.main()
