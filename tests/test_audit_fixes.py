"""Два исправленных дефекта аудита 19.11.2026.

1. Флаг «прервать текущий инструмент» (`ctx.extra["cancel"]`) ставился при таймауте
   и не снимался никогда: одна ошибка таймаута ломала ВСЕ последующие команды до
   перезапуска Кары («Остановлено пользователем»). Теперь он живёт ровно один ход
   (снимается в `start_turn`) и снимается при снятии аварийного стопа (`resume`).

2. Уборка Edge гасила процессы по имени образа (`taskkill /IM msedge.exe /T /F`) —
   это закрывало и окна владельца. Теперь гасится только дерево НАШЕГО процесса
   (`taskkill /F /T /PID`), а если своего процесса нет — не гасится ничего.

Тесты герметичны: команды и процессы подменяются, ничего в системе не запускается.
"""

import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import browser as browser_mod  # noqa: E402
from core import tools as T  # noqa: E402
from core.tools.dispatch import Dispatcher, ToolContext, ToolSpec  # noqa: E402


class FakeProcess:
    """Подставной Popen: только то, что нужно уборке."""

    def __init__(self, pid=4242, alive=True, raise_on_kill=False):
        self.pid = pid
        self._alive = alive
        self.killed = False
        self.raise_on_kill = raise_on_kill

    def poll(self):
        return None if self._alive else 0

    def kill(self):
        if self.raise_on_kill:
            raise OSError("не дали")
        self.killed = True
        self._alive = False


#: Метка текущего теста: инструмент регистрируется один раз (реестр заморожен
#: после первой регистрации), а наблюдение нужно каждому тесту своё.
MARK = {}


def _slow_tool(args, ctx):
    """Медленный инструмент: спит и заглядывает в флаг — как настоящий run_command."""
    deadline = time.monotonic() + 1.4
    while time.monotonic() < deadline:
        if ctx.extra.get("cancel"):
            MARK["saw_cancel"] = True
            return "увидел отмену и остановился"
        time.sleep(0.05)
    return "доработал до конца"


def _register_slow_tool():
    if T.REGISTRY.get("slow_probe") is None:
        T.REGISTRY.register(
            ToolSpec(
                name="slow_probe",
                description="медленный инструмент для проверки таймаута",
                parameters={"type": "object", "properties": {}},
                handler=_slow_tool,
                mode="sandbox",
                timeout=1.0,
            )
        )


class CancelFlagTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Флаг отмены: ставится на таймауте, живёт один ход, снимается на новом."""

    def make_dispatcher(self):
        """Диспетчер с медленным инструментом и настоящими встроенными."""
        T.register_builtin()
        _register_slow_tool()
        MARK.clear()
        dispatcher = Dispatcher(ToolContext(workdir=self.tmp, mode="sandbox"))
        dispatcher.start_turn()
        return dispatcher

    def test_timeout_sets_the_flag_and_refuses(self):
        dispatcher = self.make_dispatcher()
        result = dispatcher.run("slow_probe", {})
        self.assertIn("не успел", result)
        self.assertIs(dispatcher.ctx.extra.get("cancel"), True,
                      "после таймаута флаг обязан стоять — иначе живой обработчик не остановится")

    def test_running_handler_sees_the_flag(self):
        """Отменённая операция завершается сама: сигнал доходит до обработчика."""
        dispatcher = self.make_dispatcher()
        dispatcher.run("slow_probe", {})
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not MARK.get("saw_cancel"):
            time.sleep(0.05)
        self.assertTrue(MARK.get("saw_cancel"), "обработчик не увидел сигнал отмены")

    def test_new_turn_clears_the_flag(self):
        dispatcher = self.make_dispatcher()
        dispatcher.run("slow_probe", {})
        self.assertIs(dispatcher.ctx.extra.get("cancel"), True)
        dispatcher.start_turn()
        self.assertIsNone(dispatcher.ctx.extra.get("cancel"),
                          "новый ход обязан начинаться с чистым флагом")

    def test_next_command_runs_after_a_timeout(self):
        """Главная регрессия: после таймаута обычная команда обязана выполняться."""
        dispatcher = self.make_dispatcher()
        dispatcher.run("slow_probe", {})
        dispatcher.start_turn()
        result = dispatcher.run("run_command", {"command": "echo привет"})
        self.assertNotIn("Остановлено пользователем", result)
        self.assertIn("привет", result)

    def test_resume_clears_the_flag(self):
        """Пользователь снял аварийный стоп — флаг таймаута тоже снимается."""
        dispatcher = self.make_dispatcher()
        dispatcher.run("slow_probe", {})
        dispatcher.stop("проверка")
        self.assertTrue(dispatcher.stopped())
        dispatcher.resume()
        self.assertFalse(dispatcher.stopped())
        self.assertIsNone(dispatcher.ctx.extra.get("cancel"))
        self.assertNotIn("Остановлено пользователем",
                         dispatcher.run("run_command", {"command": "echo раз"}))

    def test_flag_cleared_even_if_the_turn_raised(self):
        """Исключение в ходу не должно оставлять флаг: его снимает следующий ход."""
        dispatcher = self.make_dispatcher()
        dispatcher.run("slow_probe", {})
        dispatcher.run("нет_такого_инструмента", {})  # не падает, но и не мешает
        dispatcher.start_turn()
        self.assertIsNone(dispatcher.ctx.extra.get("cancel"))


class KillOwnTreeTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Уборка Edge: только своё дерево, чужие окна не трогаем."""

    def test_no_process_means_no_kill_at_all(self):
        with mock.patch.object(browser_mod.subprocess, "run") as run:
            note = browser_mod._kill_own_tree(None)
        self.assertFalse(run.called, "без своего процесса нельзя запускать taskkill")
        self.assertIn("не трогаю", note)

    def test_exited_process_is_not_killed(self):
        with mock.patch.object(browser_mod.subprocess, "run") as run:
            note = browser_mod._kill_own_tree(FakeProcess(alive=False))
        self.assertFalse(run.called)
        self.assertIn("завершился", note)

    def test_own_tree_is_killed_by_pid(self):
        process = FakeProcess(pid=777)
        done = subprocess.CompletedProcess([], 0, b"", b"")
        with mock.patch.object(browser_mod.subprocess, "run", return_value=done) as run:
            note = browser_mod._kill_own_tree(process)
        self.assertTrue(run.called)
        args = list(run.call_args[0][0])
        self.assertEqual(args[:4], ["taskkill", "/F", "/T", "/PID"])
        self.assertEqual(args[4], "777")
        self.assertNotIn("/IM", args, "по имени образа убивать нельзя: закроются чужие окна")
        self.assertIn("777", note)

    def test_no_image_name_in_the_unconsented_path(self):
        """Уборка остатков больше не убивает Edge по имени.

        Единственный оставшийся `/IM` — в `_close_running_edge`: это СОГЛАСОВАННАЯ
        функция «перезапустить браузер» (подтверждение прямо предупреждает, что
        окна закроются). Здесь проверяем, что в пути уборки по таймауту запуска его
        нет — раньше он закрывал все окна Edge владельца без спроса (дефект аудита).
        """
        source = (Path(browser_mod.__file__)).read_text(encoding="utf-8")
        lines = source.splitlines()
        offenders = [
            (number, line.strip())
            for number, line in enumerate(lines, 1)
            if '"/IM"' in line
        ]
        self.assertEqual(len(offenders), 1,
                         "ожидается ровно одно согласованное место: %s" % offenders)
        number = offenders[0][0]
        # Убеждаемся, что это внутри _close_running_edge, а не в уборке запуска.
        start = max(
            (index for index, line in enumerate(lines[:number], 1)
             if line.startswith("    def ")),
            default=1,
        )
        self.assertIn("_close_running_edge", lines[start - 1],
                      "глобальное убийство Edge осталось вне согласованной функции")
        self.assertNotIn('"/IM"', source.split("def _close_running_edge")[0],
                         "в коде до _close_running_edge глобального убийства быть не должно")

    def test_other_windows_cannot_be_affected(self):
        """Сценарий: у владельца открыт свой Edge — наша уборка его не касается.

        Наш процесс 4242, «окна владельца» — просто другие pid. В команде есть
        только наш pid и нет ни одного признака отбора по имени, поэтому чужой
        процесс попасть под уборку не может.
        """
        ours = FakeProcess(pid=4242)
        done = subprocess.CompletedProcess([], 0, b"", b"")
        with mock.patch.object(browser_mod.subprocess, "run", return_value=done) as run:
            browser_mod._kill_own_tree(ours)
        args = list(run.call_args[0][0])
        self.assertIn("4242", args)
        for foreign in ("9999", "1111", "msedge", "msedge.exe", "/IM"):
            self.assertNotIn(foreign, args, "чужая цель в команде: %s" % foreign)

    def test_failed_taskkill_falls_back_to_the_process_only(self):
        process = FakeProcess(pid=555)
        failed = subprocess.CompletedProcess([], 1, b"", b"")
        with mock.patch.object(browser_mod.subprocess, "run", return_value=failed):
            browser_mod._kill_own_tree(process)
        self.assertTrue(process.killed, "если taskkill не справился — гасим сам процесс")
        self.assertFalse(process._alive)

    def test_broken_taskkill_does_not_raise(self):
        process = FakeProcess(pid=556)
        with mock.patch.object(browser_mod.subprocess, "run", side_effect=OSError("нет taskkill")):
            note = browser_mod._kill_own_tree(process)
        self.assertTrue(process.killed)
        self.assertIn("погашен", note)

    def test_unexpected_object_does_not_raise(self):
        """Вместо Popen может прийти что угодно — уборка обязана выжить."""
        with mock.patch.object(browser_mod.subprocess, "run") as run:
            note = browser_mod._kill_own_tree(types.SimpleNamespace(pid=1))
        self.assertFalse(run.called)
        self.assertTrue(note)


if __name__ == "__main__":
    unittest.main()
