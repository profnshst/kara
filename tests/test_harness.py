"""Обвязка тестов: временные каталоги не должны копиться в %TEMP%.

Найдено 18.11.2026: в %TEMP% лежали **12 609** пустых каталогов `kara_case_*`
(самый старый — от 02.11). Причина: unittest зовёт и `setUp`, и `asyncSetUp`, а
классы на `IsolatedAsyncioTestCase` поднимают каталог в `asyncSetUp` — то есть
`KaraTestCase.setUp` выполнялся ДВАЖДЫ. Второй каталог перезаписывал `self.tmp`,
`tearDown` убирал только его, а первый оставался навсегда.

Проверки здесь стерегут именно это: повторный `setUp` обязан переиспользовать
каталог, а не заводить второй.
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402


def case_dirs() -> int:
    return len(list(Path(tempfile.gettempdir()).glob("kara_case_*")))


class HarnessTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_setup_creates_a_working_dir(self):
        self.assertTrue(Path(self.tmp).is_dir())
        self.assertTrue(self.data.is_dir())
        self.assertTrue(self.tempdir.is_dir())

    def test_second_setup_reuses_the_same_dir(self):
        first = self.tmp
        _kara_testbase.KaraTestCase.setUp(self)
        self.assertEqual(self.tmp, first, "повторный setUp завёл второй каталог")

    def test_repeated_setup_does_not_leak_directories(self):
        before = case_dirs()
        for _ in range(5):
            _kara_testbase.KaraTestCase.setUp(self)
        self.assertEqual(case_dirs(), before, "повторные setUp плодят каталоги в %TEMP%")

    def test_directory_removal_is_registered_as_cleanup(self):
        """Гарантию даёт addCleanup, а не tearDown.

        tearDown выполняется ДО cleanups, а тесты логирования закрывают файловые
        обработчики именно в своих cleanups: к моменту tearDown лог-файл ещё
        открыт, rmtree спотыкается и каталог с `logs/` остаётся (найдено
        18.11.2026 — 23 каталога за один полный прогон).
        """
        funcs = [func for func, _args, _kwargs in self._cleanups]
        self.assertIn(
            _kara_testbase.remove_tree, funcs, "уборка каталога не зарегистрирована в cleanups"
        )

    def test_registered_cleanup_removes_exactly_our_dir(self):
        removals = [
            args for func, args, _kwargs in self._cleanups if func is _kara_testbase.remove_tree
        ]
        self.assertTrue(removals, "нет уборки каталога")
        self.assertEqual(Path(removals[-1][0]), Path(self.tmp))

    def test_our_cleanup_runs_after_test_cleanups(self):
        """Порядок LIFO: пользовательский cleanup должен идти раньше нашего rmtree."""
        order = [func for func, _args, _kwargs in self._cleanups]
        registered_later = []
        self.addCleanup(registered_later.append, "тест")
        ours = order.index(_kara_testbase.remove_tree)
        theirs = [f for f, _a, _k in self._cleanups].index(registered_later.append)
        self.assertGreater(theirs, ours, "cleanup теста зарегистрирован раньше нашего rmtree")

    def test_remove_tree_retries_a_locked_directory(self):
        """Каталог, который «не удалился», обязан исчезнуть со второй попытки.

        Windows не даёт удалить каталог, пока он — текущий каталог живого
        процесса, а дескриптор отпускается не мгновенно.
        """
        target = self.tmp / "Рабочая"
        target.mkdir()
        (target / "файл.txt").write_text("данные", encoding="utf-8")
        calls = []
        real = shutil.rmtree

        def flaky(path, ignore_errors=False):
            calls.append(path)
            if len(calls) == 1:
                return  # первая попытка «не удалась»
            return real(path, ignore_errors=ignore_errors)

        with mock.patch.object(_kara_testbase.shutil, "rmtree", flaky):
            _kara_testbase.remove_tree(target)
        self.assertFalse(target.exists(), "каталог не убран после повтора")
        self.assertEqual(len(calls), 2, "повтор должен был случиться ровно один раз")

    def test_cwd_restore_is_registered_after_the_cleanup(self):
        """cwd возвращаем РАНЬШЕ удаления: иначе временный каталог не удалить."""
        funcs = [func for func, _args, _kwargs in self._cleanups]
        self.assertIn(self._restore_cwd, funcs, "возврат cwd не зарегистрирован")
        self.assertLess(
            funcs.index(_kara_testbase.remove_tree),
            funcs.index(self._restore_cwd),
            "cwd вернётся позже уборки — каталог останется",
        )

    def test_cwd_restore_returns_to_the_original_directory(self):
        """Тесты рабочей папки уводят cwd внутрь tmp — стенд обязан вернуть его."""
        before = os.getcwd()
        os.chdir(self.tmp)
        self._restore_cwd()
        self.assertEqual(os.getcwd(), before)
        self.assertNotEqual(os.getcwd(), str(self.tmp))

    def test_paths_are_patched_to_our_dir(self):
        from core import paths

        self.assertEqual(paths.DATA_DIR, self.data)
        self.assertEqual(paths.TEMP_DIR, self.tempdir)


class AsyncHarnessTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Тот самый случай: каталог поднимается и в setUp, и в asyncSetUp."""

    async def asyncSetUp(self):
        # Ровно так делают классы на IsolatedAsyncioTestCase в этом проекте.
        _kara_testbase.KaraTestCase.setUp(self)

    async def test_no_second_directory_appears(self):
        before = case_dirs()
        _kara_testbase.KaraTestCase.setUp(self)
        self.assertEqual(case_dirs(), before, "asyncSetUp создал лишний каталог")

    async def test_data_dir_is_ours(self):
        from core import paths

        self.assertEqual(paths.DATA_DIR, self.data)


if __name__ == "__main__":
    unittest.main()
