"""Тесты диспетчера инструментов: режимы, лимиты, подтверждения, стоп, журнал.

Здесь проверяется главное обещание этапа 1: расширение доступа не превращается в
«полный доступ». Каждый тест — про отказ или про потолок, а не про удобство.
"""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import tools as T  # noqa: E402
from core.tools import limits  # noqa: E402
from core.tools.dispatch import Dispatcher, ToolContext  # noqa: E402


class ToolsCase(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Общая основа: временная рабочая папка и свой инструмент для проверок."""

    def setUp(self):
        super().setUp()
        T.register_builtin()
        self.work = Path(tempfile.mkdtemp(dir=self.tempdir))

    def context(self, mode=T.MODE_SANDBOX, confirm=None, workdir=None):
        return ToolContext(
            workdir=workdir or self.work,
            mode=mode,
            confirm=confirm if confirm is not None else (lambda text, kind: True),
        )


class ModeTests(ToolsCase):
    def test_write_refused_in_read_mode(self):
        d = Dispatcher(self.context(mode=T.MODE_READ))
        result = d.run("write_file", {"path": "x.txt", "content": "1"})
        self.assertIn("режим", result.lower())
        self.assertIn("только чтение", result)

    def test_command_refused_in_read_mode(self):
        d = Dispatcher(self.context(mode=T.MODE_READ))
        self.assertIn("режим", d.run("run_command", {"command": "echo привет"}).lower())

    def test_read_allowed_in_read_mode(self):
        target = self.work / "есть.txt"
        target.write_text("данные", encoding="utf-8")
        d = Dispatcher(self.context(mode=T.MODE_READ))
        self.assertIn("данные", d.run("read_file", {"path": "есть.txt"}))

    def test_mode_cannot_be_changed_by_model(self):
        """Смены режима в реестре нет — только пользователь через трей."""
        self.assertNotIn("set_access_mode", T.REGISTRY.names())
        self.assertNotIn("set_mode", T.REGISTRY.names())


class LimitTests(ToolsCase):
    def test_steps_per_turn(self):
        d = Dispatcher(self.context())
        for _ in range(limits.STEPS_PER_TURN):
            self.assertEqual(d.run("list_dir", {}).find("Не знаю"), -1)
        result = d.run("list_dir", {})
        self.assertIn("шаг", result.lower())

    def test_steps_reset_on_new_turn(self):
        d = Dispatcher(self.context())
        for _ in range(limits.STEPS_PER_TURN):
            d.run("list_dir", {})
        d.start_turn()
        self.assertNotIn("шаг", d.run("list_dir", {}).lower())

    def test_session_calls_limit(self):
        with mock.patch.object(limits, "CALLS_PER_SESSION", 2):
            d = Dispatcher(self.context())
            d.run("list_dir", {})
            d.run("list_dir", {})
            self.assertIn("сессию", d.run("list_dir", {}))

    def test_output_is_trimmed(self):
        spec = T.ToolSpec(
            name="много_текста",
            description="проверка обрезки",
            parameters={"type": "object", "properties": {}},
            handler=lambda args, ctx: "я" * 500,
            max_output=50,
            category="test",
        )
        T.REGISTRY.register(spec)
        d = Dispatcher(self.context())
        result = d.run("много_текста", {})
        self.assertIn("обрезано", result)
        self.assertLess(len(result), 200)

    def test_unknown_tool(self):
        d = Dispatcher(self.context())
        self.assertIn("Не знаю такого инструмента", d.run("нет_такого", {}))


class ConfirmationTests(ToolsCase):
    def test_overwrite_requires_confirmation(self):
        target = self.work / "файл.txt"
        target.write_text("старое", encoding="utf-8")
        d = Dispatcher(self.context(confirm=lambda text, kind: False))
        result = d.run("write_file", {"path": "файл.txt", "content": "новое"})
        self.assertIn("не подтвердил", result)
        self.assertEqual(target.read_text(encoding="utf-8"), "старое", "файл изменён без разрешения")

    def test_new_file_needs_no_confirmation(self):
        d = Dispatcher(self.context(confirm=lambda text, kind: False))
        result = d.run("write_file", {"path": "новый.txt", "content": "1"})
        self.assertIn("Записала", result)

    def test_destructive_command_requires_confirmation(self):
        asked = []
        d = Dispatcher(self.context(confirm=lambda text, kind: asked.append(kind) or False))
        result = d.run("run_command", {"command": "del файл.txt"})
        self.assertEqual(asked, ["destructive"])
        self.assertIn("не подтвердил", result)

    def test_user_request_does_not_bypass_destructive(self):
        ctx = self.context(confirm=lambda text, kind: False)
        ctx.user_asked = True
        d = Dispatcher(ctx)
        self.assertIn("не подтвердил", d.run("run_command", {"command": "del файл.txt"}))

    def test_harmless_command_does_not_ask(self):
        asked = []
        d = Dispatcher(self.context(confirm=lambda text, kind: asked.append(kind) or True))
        d.run("run_command", {"command": "echo привет"})
        self.assertEqual(asked, [])


class BoundsTests(ToolsCase):
    def test_outside_read_is_allowed(self):
        """Владелец 14.11.2026: чтение свободно везде — отказа «вне папки» нет."""
        outside = self.tempdir / "снаружи.txt"
        outside.write_text("данные", encoding="utf-8")
        d = Dispatcher(self.context())
        self.assertIn("данные", d.run("read_file", {"path": str(outside)}))

    def test_write_outside_needs_confirmation(self):
        """Запись вне рабочей папки без подтверждения не выполняется."""
        outside = self.tempdir / "снаружи-новый.txt"
        asked = []
        ctx = self.context(confirm=lambda text, kind: asked.append(kind) or False)
        d = Dispatcher(ctx)
        result = d.run("write_file", {"path": str(outside), "content": "данные"})
        self.assertTrue(asked, "запись вне папки прошла без вопроса: %r" % result[:120])
        self.assertFalse(outside.exists(), "файл записан без подтверждения")

    def test_outside_allowed_only_with_user_permission(self):
        """Выход из папки открывает ТОЛЬКО пользователь (настройка/трей)."""
        outside = self.tempdir / "снаружи.txt"
        outside.write_text("данные", encoding="utf-8")
        ctx = self.context()
        ctx.allow_outside = True
        d = Dispatcher(ctx)
        self.assertIn("данные", d.run("read_file", {"path": str(outside)}))

    def test_system_read_in_command_works_and_write_refused(self):
        """`type C:\\Windows\\...` — чтение (разрешено), запись в систему — отказ."""
        d = Dispatcher(self.context())
        result = d.run("run_command", {"command": r"type C:\Windows\win.ini"})
        low = result.lower()
        self.assertFalse(
            ("вне рабочей папки" in low) or ("системное место" in low) or ("не выполняю" in low),
            result,
        )
        write = d.run("write_file", {"path": r"C:\Windows\kara.txt", "content": "x"})
        self.assertIn("системное место", write.lower())

    def test_destructive_in_root_is_refused(self):
        d = Dispatcher(self.context())
        result = d.run("run_command", {"command": "del C:\\* /q"})
        self.assertIn("корень диска", result.lower(), result)

    def test_root_read_in_command_is_allowed(self):
        d = Dispatcher(self.context())
        result = d.run("run_command", {"command": "cd / && dir"})
        self.assertFalse(("вне рабочей папки" in result.lower()) or ("не выполняю" in result.lower()),
                         result[:200])

    def test_refusal_is_not_a_crash(self):
        """Отказ guard — это отказ, а не «инструмент сломался»."""
        d = Dispatcher(self.context())
        result = d.run("read_file", {"path": "..\\..\\Windows\\win.ini"})
        self.assertNotIn("не сработал", result.lower())
        self.assertTrue(result.strip())

    def test_denylisted_command_refused(self):
        d = Dispatcher(self.context())
        result = d.run("run_command", {"command": "net user test /add"})
        self.assertIn("Не выполняю", result)

    def test_timeout_kills_command(self):
        d = Dispatcher(self.context())
        started = time.monotonic()
        result = d.run("run_command", {"command": "ping -n 8 127.0.0.1", "timeout": 1})
        self.assertIn("остановлена", result)
        self.assertLess(time.monotonic() - started, 20)


class StopTests(ToolsCase):
    def test_stop_refuses_new_calls(self):
        d = Dispatcher(self.context())
        d.stop("тест")
        self.assertIn("Остановлено", d.run("list_dir", {}))

    def test_resume_allows_work_again(self):
        d = Dispatcher(self.context())
        d.stop("тест")
        d.resume()
        self.assertNotIn("Остановлено", d.run("list_dir", {}))

    def test_stop_kills_running_command(self):
        d = Dispatcher(self.context())
        box = {}

        def run_long():
            box["result"] = d.run(
                "run_command", {"command": "ping -n 30 127.0.0.1", "timeout": 60}
            )

        worker = threading.Thread(target=run_long, daemon=True)
        worker.start()
        time.sleep(1.5)
        d.stop("тест")
        worker.join(25)
        self.assertFalse(worker.is_alive(), "выполнение не прекратилось")
        self.assertIn("Остановлено", box.get("result", ""))


class JournalTests(ToolsCase):
    def test_call_is_recorded(self):
        from core.tools import journal

        journal.clear()
        d = Dispatcher(self.context())
        d.run("list_dir", {})
        text = journal.describe(5)
        self.assertIn("list_dir", text)
        self.assertIn("режим", text)

    def test_refusal_is_recorded_too(self):
        from core.tools import journal

        journal.clear()
        d = Dispatcher(self.context(mode=T.MODE_READ))
        d.run("write_file", {"path": "x.txt", "content": "1"})
        self.assertIn("write_file", journal.describe(5))

    def test_schema_and_summary_cover_registry(self):
        names = T.REGISTRY.names()
        schemas = [item["function"]["name"] for item in T.REGISTRY.schemas()]
        self.assertEqual(sorted(schemas), names)
        summary = T.REGISTRY.summary()
        for name in names:
            self.assertIn(name, summary)


if __name__ == "__main__":
    unittest.main()
