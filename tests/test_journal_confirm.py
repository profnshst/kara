"""Подтверждения в журнале: видно, кто именно разрешил действие (task-131).

Раньше диспетчер писал в журнал константу «пользователь» — даже когда кнопок не
было вовсе (действие по просьбе человека выполняется без диалога). Теперь журнал
различает: «подтвердил человек в окне», «по просьбе самого человека без диалога»
и «отказ». Здесь это проверяется на настоящем диспетчере с временным каталогом
данных (tests/_kara_testbase.py), без запуска команд.
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import tools as T
from core.tools import dispatch, journal


class _Recorder:
    """Заглушка журнала: запоминает, что именно диспетчер собирался записать."""

    def __init__(self):
        self.records = []

    def record(self, tool, args, result, **kwargs):
        self.records.append({"tool": tool, "args": args, "result": result, **kwargs})


class ConfirmSourceTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        T.register_builtin()
        self.work = Path(tempfile.mkdtemp(dir=self.tempdir))
        self.recorder = _Recorder()

    def context(self, *, confirm=True, user_asked=False):
        ctx = dispatch.ToolContext(workdir=self.work, mode=T.MODE_SANDBOX)
        ctx.confirm = lambda text, kind="destructive": bool(confirm)
        ctx.user_asked = user_asked
        ctx.journal = self.recorder
        return ctx

    def last_record(self) -> dict:
        self.assertTrue(self.recorder.records, "в журнал ничего не записано")
        return self.recorder.records[-1]

    # --- запись файла: спрашивают или нет --------------------------------

    def test_overwrite_from_window_is_named(self):
        target = self.work / "заметка.txt"
        target.write_text("старое", encoding="utf-8")
        dispatcher = dispatch.Dispatcher(self.context(confirm=True, user_asked=False))
        result = dispatcher.run("write_file", {"path": str(target), "content": "новое"})
        self.assertNotIn("не подтвердил", result)
        self.assertEqual(self.last_record()["confirmed"], "подтвердил человек в окне")

    def test_user_request_is_named_as_request_not_as_window(self):
        target = self.work / "заметка.txt"
        target.write_text("старое", encoding="utf-8")
        dispatcher = dispatch.Dispatcher(self.context(confirm=True, user_asked=True))
        dispatcher.run("write_file", {"path": str(target), "content": "новое"})
        self.assertEqual(
            self.last_record()["confirmed"], "по просьбе самого человека без диалога"
        )

    def test_refusal_is_written_to_journal(self):
        target = self.work / "заметка.txt"
        target.write_text("старое", encoding="utf-8")
        dispatcher = dispatch.Dispatcher(self.context(confirm=False, user_asked=False))
        result = dispatcher.run("write_file", {"path": str(target), "content": "новое"})
        self.assertIn("не подтвердил", result)
        self.assertEqual(target.read_text(encoding="utf-8"), "старое")
        self.assertEqual(self.last_record()["confirmed"], "отказ")

    # --- «разрушительный» вид: просьба человека согласием НЕ считается ----

    def test_destructive_kind_is_named_as_window_even_in_user_turn(self):
        spec = dispatch.ToolSpec(
            name="probe_action",
            description="тест",
            parameters={},
            handler=lambda args, ctx: "сделано",
            mode=T.MODE_READ,
            requires_confirm=True,
        )
        dispatcher = dispatch.Dispatcher(self.context(confirm=True, user_asked=True))
        with mock.patch.object(
            dispatch.REGISTRY, "get", side_effect=lambda name: spec if name == "probe_action" else None
        ):
            result = dispatcher.run("probe_action", {})
        self.assertEqual(result, "сделано")
        self.assertEqual(self.last_record()["confirmed"], "подтвердил человек в окне")

    def test_writing_new_file_does_not_ask_at_all(self):
        # Нового файла нет — перезаписывать нечего, подтверждение не нужно.
        dispatcher = dispatch.Dispatcher(self.context(confirm=False, user_asked=False))
        result = dispatcher.run(
            "write_file", {"path": str(self.work / "новый.txt"), "content": "текст"}
        )
        self.assertNotIn("не подтвердил", result)
        self.assertEqual(self.last_record()["confirmed"], "")


class JournalLineTests(KaraTestCase, unittest.TestCase):
    """Как источники подтверждения выглядят в самом файле журнала."""

    def setUp(self):
        super().setUp()
        journal._reset_cache()

    def test_window_confirmation_line(self):
        journal.record("write_file", {"path": "x.txt"}, "готово", mode="sandbox",
                       confirmed="подтвердил человек в окне")
        body = journal.journal_path().read_text(encoding="utf-8")
        self.assertIn("подтвердил: подтвердил человек в окне", body)

    def test_user_request_line(self):
        journal.record("write_file", {"path": "x.txt"}, "готово", mode="sandbox",
                       confirmed="по просьбе самого человека без диалога")
        body = journal.journal_path().read_text(encoding="utf-8")
        self.assertIn("по просьбе самого человека без диалога", body)

    def test_refusal_line_reads_clearly(self):
        journal.record("write_file", {"path": "x.txt"}, "не подтвердил", mode="sandbox",
                       confirmed="отказ", ok=False)
        body = journal.journal_path().read_text(encoding="utf-8")
        self.assertIn("подтверждение: отказ человека", body)
        self.assertNotIn("подтвердил: отказ", body)


class ConsentKindsDriftTests(unittest.TestCase):
    def test_consent_kinds_match_core(self):
        """Список «просьба = согласие» в диспетчере не должен разойтись с ядром."""
        from core import main as main_mod

        self.assertEqual(dispatch._CONSENT_KINDS, main_mod.Kara.CONSENT_KINDS)


if __name__ == "__main__":
    unittest.main()
