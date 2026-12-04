# -*- coding: utf-8 -*-
"""Работа в ОТКРЫТОМ документе Word и Excel: разбор адресов, отказы, инструменты.

Владелец 03.12.2026: «надо сделать работу и в word и в exel» — совместная работа в
том документе, который у него открыт. Живьём это проверяет
`scripts/check_live_office.py` (он поднимает Word и Excel), а здесь — логика,
которая защищает владельца: разбор адресов, честные отказы и то, что адрес НЕ
подставляется в скрипт текстом (иначе кавычка в имени закладки сломала бы вызов).
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import live_office as live  # noqa: E402
from core import live_office as live_mod  # noqa: E402
from core.tools import REGISTRY  # noqa: E402
from core.tools import office_live  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AppAndRangeTests(KaraTestCase, unittest.TestCase):
    def test_app_names_are_understood(self):
        for value in ("word", "Word", "ворд", "docx", "документ"):
            self.assertEqual(live.app_key(value), "word", value)
        for value in ("excel", "Excel", "эксель", "xlsx", "книга"):
            self.assertEqual(live.app_key(value), "excel", value)
        self.assertEqual(live.app_key("блокнот"), "")

    def test_valid_range_accepts_cells_and_rejects_junk(self):
        for value in ("B2", "b2", "A1:C10", "$A$1", "AA100"):
            self.assertTrue(live.valid_range(value), value)
        for value in ("", "привет", "B2; rm -rf", "B2'", "1:2", "'=cmd"):
            self.assertFalse(live.valid_range(value), value)

    def test_word_target_kinds(self):
        self.assertEqual(live.word_target(""), ("end", ""))
        self.assertEqual(live.word_target("в конец"), ("end", ""))
        self.assertEqual(live.word_target("start"), ("start", ""))
        self.assertEqual(live.word_target("3"), ("paragraph", "3"))
        self.assertEqual(live.word_target("абзац 7"), ("paragraph", "7"))
        self.assertEqual(live.word_target("Итог"), ("bookmark", "Итог"))

    def test_summary_is_human_readable(self):
        self.assertIn("абзац №3", live.summary("word", "3"))
        self.assertIn("B2", live.summary("excel", "b2"))


class RefusalTests(KaraTestCase, unittest.TestCase):
    """Отказы. ВАЖНО: движок подменён целиком — тесты не смеют трогать живые
    Word и Excel.

    Живой случай 03.12.2026: тест проверки отказа дошёл до настоящего COM и
    дописал слово «текст» в открытый документ владельца («Документ1» стало
    «тексттекст »). Тесты обязаны работать на заглушках.
    """

    def setUp(self):
        super().setUp()
        self._real_run = live_mod._run

        def no_app(*args, **kwargs):
            raise live.LiveError("живое приложение в тестах не трогаем")

        live_mod._run = no_app

    def tearDown(self):
        live_mod._run = self._real_run
        super().tearDown()

    def test_unknown_app_is_refused(self):
        with self.assertRaises(live.LiveError):
            live.info("блокнот")

    def test_not_running_is_explained_without_com(self):
        original = live.running
        live.running = lambda app: False
        try:
            with self.assertRaises(live.LiveError) as caught:
                live.write("word", "end", "текст")
            self.assertIn("не запущен", str(caught.exception))
            with self.assertRaises(live.LiveError):
                live.read("excel", "B2")
        finally:
            live.running = original

    def test_empty_text_is_refused(self):
        original = live.running
        live.running = lambda app: True
        try:
            with self.assertRaises(live.LiveError) as caught:
                live.write("word", "end", "   ")
            self.assertIn("Пустой текст", str(caught.exception))
        finally:
            live.running = original

    def test_bad_excel_address_is_refused_before_touching_excel(self):
        original = live.running
        live.running = lambda app: True
        try:
            with self.assertRaises(live.LiveError) as caught:
                live.write("excel", "B2; del", "42")
            self.assertIn("не похож", str(caught.exception))
        finally:
            live.running = original

    def test_friendly_errors_explain_com_failures(self):
        self.assertIn("не запущено", live._friendly("Exception calling GetActiveObject"))
        self.assertIn("занято", live._friendly("0x800AC472"))
        self.assertIn("не открыт документ", live._friendly("0x800A01A8"))
        self.assertTrue(live._friendly("что-то совсем иное").startswith("Не получилось"))


class ParsingTests(KaraTestCase, unittest.TestCase):
    def test_info_output_is_parsed(self):
        data = live._lines(
            "DOC|Отчёт.docx|C:\\Docs\\Отчёт.docx\n"
            "ACTIVE|Отчёт.docx|C:\\Docs\\Отчёт.docx\n"
            "SELECTION|10|40|важный кусок\n"
            "PAGES|3\n"
        )
        self.assertEqual(live._first(data, "ACTIVE", 0), "Отчёт.docx")
        self.assertEqual(live._first(data, "SELECTION", 2), "важный кусок")
        self.assertEqual(live._first(data, "PAGES", 0), "3")

    def test_missing_keys_do_not_raise(self):
        self.assertEqual(live._first({}, "ACTIVE", 0), "")
        self.assertEqual(live._lines("мусор без разделителя"), {})
        self.assertEqual(live._lines(""), {})


class ToolTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        office_live.register_live_office()
        from core.tools.builtin import register_builtin

        register_builtin()

    def test_tools_are_registered(self):
        self.assertIsNotNone(REGISTRY.get("live_document"))
        self.assertIsNotNone(REGISTRY.get("edit_live_document"))
        self.assertTrue(
            REGISTRY.get("edit_live_document").requires_confirm,
            "запись в открытый документ обязана спрашивать разрешение",
        )
        self.assertFalse(bool(REGISTRY.get("live_document").requires_confirm))

    def test_read_tool_explains_when_app_is_off(self):
        """Отказ приложения показываем текстом, а не выдумываем «не запущен».

        Проверка процессов в окружении Кары ненадёжна, поэтому инструмент не
        выносит по ней приговор: он спрашивает приложение и передаёт причину.
        """
        original_info = live_mod.info

        def broken(app):
            raise live.LiveError("Word не запущен (процесса нет: tasklist: код 0, строк 0)")

        live_mod.info = broken
        try:
            text = office_live.live_document({"app": "word"}, None)
            self.assertIn("не запущен", text)
            self.assertIn("tasklist", text, "потерялась диагностика — снова будем гадать")
        finally:
            live_mod.info = original_info

    def test_edit_tool_reports_that_nothing_is_saved(self):
        original = live_mod.write
        live_mod.write = lambda app, target, text, as_formula=False: {
            "app": "excel", "target": "B2", "target_kind": "value", "shown": "42", "saved": False,
        }
        try:
            text = office_live.edit_live_document(
                {"app": "excel", "target": "B2", "text": "42"}, None
            )
            self.assertIn("B2", text)
            self.assertIn("НЕ сохранён", text)
            self.assertIn("Ctrl+Z", text)
        finally:
            live_mod.write = original


class SafetyTests(KaraTestCase, unittest.TestCase):
    """Адрес не подставляется в скрипт текстом: он уходит переменной окружения."""

    def test_scripts_use_environment_for_address(self):
        text = (ROOT / "core" / "live_office.py").read_text(encoding="utf-8")
        self.assertIn("KARA_LIVE_TARGET", text, "адрес должен идти через переменную окружения")
        # Интерполяция адреса в текст скрипта была бы дырой: кавычка в имени
        # закладки сломала бы PowerShell, а в худшем случае — подменила команду.
        for bad in ('%s".format(target', "$target\"", "' + target + '"):
            self.assertNotIn(bad, text, "адрес попал в скрипт текстом: %s" % bad)

    def test_nothing_saves_the_document(self):
        """Кару нельзя заподозрить в сохранении за владельца."""
        text = (ROOT / "core" / "live_office.py").read_text(encoding="utf-8")
        for forbidden in (".Save()", "SaveAs", "wb.Close($true)"):
            self.assertNotIn(forbidden, text, "в модуле есть сохранение: %s" % forbidden)
        self.assertIn("'SAVED|0'", text, "скрипт должен подтверждать, что не сохраняет")


class RegistrationTests(KaraTestCase, unittest.TestCase):
    """Инструмент есть в коде — мало: он обязан ВЫДАВАТЬСЯ Каре при запуске.

    Живой случай 03.12.2026: модуль и инструменты лежали в поставке, но
    register_live_office() никто не звал — в реестре их не было, и Кара честно
    отвечала владельцу «в чужой документ печатать не могу». Моя прежняя проверка
    это пропустила: я вызывал регистрацию вручную, а не проверял запуск.
    """

    def test_startup_registers_them(self):
        source = (ROOT / "core" / "main.py").read_text(encoding="utf-8")
        self.assertIn(
            "register_live_office()", source,
            "запуск ядра не регистрирует инструменты работы в открытом документе",
        )

    def test_prompt_knows_about_them(self):
        prompt = (ROOT / "core" / "llm.py").read_text(encoding="utf-8")
        self.assertIn("live_document", prompt, "инструкция не знает про инструмент чтения")
        self.assertIn("edit_live_document", prompt, "инструкция не знает про инструмент записи")
        self.assertIn(
            "«не умею» — вызови инструмент",
            prompt,
            "нет прямого запрета отговариваться «не умею»",
        )

    def test_every_tool_module_is_wired_somewhere(self):
        """Общая защита: у каждого модуля с register_* должен быть вызов."""
        import re

        tools_dir = ROOT / "core" / "tools"
        callers = "\n".join(
            path.read_text(encoding="utf-8")
            for path in [ROOT / "core" / "main.py"] + sorted(tools_dir.glob("*.py"))
        )
        missing = []
        for path in sorted(tools_dir.glob("*.py")):
            body = path.read_text(encoding="utf-8")
            for name in re.findall(r"^def (register_[a-z_]+)\(", body, re.M):
                without_def = callers.replace("def %s()" % name, "")
                if ("%s()" % name) not in without_def:
                    missing.append("%s.%s" % (path.name, name))
        self.assertEqual(missing, [], "инструменты никто не регистрирует: %s" % missing)


class PwshellCompatibilityTests(KaraTestCase, unittest.TestCase):
    """Живой случай 03.12.2026: Word открыт, а Кара отвечала «Word не запущен».

    Причина: в PowerShell 7 метода [Runtime.InteropServices.Marshal]::
    GetActiveObject НЕТ ВООБЩЕ (убрали в .NET Core), а прежний код любую ошибку
    выдавал за «не запущено». Здесь проверяем и откат, и то, что настоящая
    причина теперь видна.
    """

    def test_scripts_use_the_safe_getter(self):
        text = (ROOT / "core" / "live_office.py").read_text(encoding="utf-8")
        self.assertIn("function Get-KaraApp", text, "нет надёжного получения объекта")
        self.assertIn("New-Object -ComObject", text, "нет отката для PowerShell 7")
        # Прямой GetActiveObject без отката в скрипты не попадает.
        self.assertNotIn(
            "$word=[Runtime.InteropServices.Marshal]::GetActiveObject", text,
            "остался вызов, падающий в PowerShell 7",
        )

    def test_com_failure_shows_the_real_reason(self):
        original_run, original_running = live_mod._run, live_mod.running
        live_mod._run = lambda script, target="", payload="", timeout=0: (
            "FAIL|Сбой вызова метода: Marshal не содержит метод GetActiveObject"
        )
        # Проверку процессов тоже подменяем: иначе для Excel (он у владельца не
        # запущен) до COM дело не дойдёт и проверять будет нечего.
        live_mod.running = lambda app: True
        try:
            for info in (live.word_info, live.excel_info):
                with self.assertRaises(live.LiveError) as caught:
                    info()
                self.assertIn("GetActiveObject", str(caught.exception), "причина потерялась")
        finally:
            live_mod._run = original_run
            live_mod.running = original_running

    def test_tasklist_failure_does_not_claim_not_running(self):
        """Проверка не удалась — «не запущен» утверждать нельзя, решает COM."""
        original = live_mod.subprocess.run

        def broken(*args, **kwargs):
            raise FileNotFoundError("tasklist не найден")

        live_mod.subprocess.run = broken
        try:
            self.assertTrue(
                live.running("word"),
                "при сбое проверки инструмент обязан попробовать COM, а не отказывать",
            )
        finally:
            live_mod.subprocess.run = original

    def test_tasklist_uses_absolute_path(self):
        text = (ROOT / "core" / "live_office.py").read_text(encoding="utf-8")
        self.assertIn("System32", text, "tasklist ищется по PATH — у приложения он свой")


class ErrorMessageTests(KaraTestCase, unittest.TestCase):
    """Следы отказов должны быть различимы — иначе ищут не там.

    Живой случай 03.12.2026: и проверка процесса, и отказ COM давали один и тот
    же текст «не запущен», а чтение файла отвечало «Файл не читается:
    FileNotFoundError» без пути — Кара и владелец пошли по ложному следу.
    """

    def test_not_running_and_com_refusal_differ(self):
        engine = (ROOT / "core" / "live_office.py").read_text(encoding="utf-8")
        self.assertIn("не запущен (процесса нет:", engine, "причины снова слились в одну")
        self.assertIn("_LAST_CHECK", engine, "в отказе нет диагностики проверки процессов")
        self.assertIn("def with_app", engine, "истина должна быть у приложения, а не у tasklist")
        tool = (ROOT / "core" / "tools" / "office_live.py").read_text(encoding="utf-8")
        self.assertIn("не отдал документ", tool)
        self.assertNotIn(
            "live_office.running(app)", tool,
            "инструмент снова выносит приговор по ненадёжной проверке процессов",
        )

    def test_file_read_error_names_the_path(self):
        text = (ROOT / "core" / "tools" / "builtin.py").read_text(encoding="utf-8")
        self.assertIn("Искала: %s (названо: %s)", text, "не видно, какой путь искали")


class ConfirmSettingTests(KaraTestCase, unittest.TestCase):
    """Настройка «не спрашивать»: владелец разрешает запись заранее.

    Просьба 03.12.2026: «делай (не спрашивать) в настройках». Настройка снимает
    вопрос ТОЛЬКО у того, кто её включил: по умолчанию предохранитель на месте.
    """

    def setUp(self):
        super().setUp()
        office_live.register_live_office()

    def test_tool_declares_its_setting(self):
        spec = REGISTRY.get("edit_live_document")
        self.assertEqual(spec.confirm_setting, "confirm_live_edit")
        self.assertTrue(spec.requires_confirm, "без настройки вопрос обязан остаться")

    def test_setting_off_removes_the_question(self):
        from core.tools.dispatch import Dispatcher, ToolContext

        def make(turn_on: bool):
            ctx = ToolContext(
                workdir=ROOT, mode="workdir",
                extra={"confirm_live_edit": turn_on},
            )
            return Dispatcher(ctx)

        spec = REGISTRY.get("edit_live_document")
        args = {"app": "word", "target": "end", "text": "проверка"}
        self.assertTrue(make(True)._destructive(spec, args), "вопрос пропал зря")
        self.assertFalse(make(False)._destructive(spec, args), "настройка не сработала")

    def test_other_tools_are_unaffected(self):
        """Настройка касается только записи в открытый документ."""
        from core.tools.registry import ToolSpec

        plain = ToolSpec(
            name="probe", description="проверка", parameters={}, handler=lambda a, c: ""
        )
        self.assertEqual(plain.confirm_setting, "", "настройка протекла на другие инструменты")


class ComplexTaskTests(KaraTestCase, unittest.TestCase):
    """Сложные задачи: больше шагов, больше времени, сильная модель со второго витка.

    Разбор 03.12.2026: владелец — «на сложных задачах не получается». В журнале
    видно и причину: 12 шагов и 150 с на ход, дешёвая модель, а сценарий звал
    библиотеку, которой в изолированном Python нет («No module named fitz»).
    """

    def test_limits_are_raised_but_bounded(self):
        from core.tools import limits

        self.assertGreaterEqual(limits.STEPS_PER_TURN, 20, "шагов снова мало")
        self.assertLessEqual(limits.STEPS_PER_TURN, 40, "потолок обязан остаться")
        self.assertGreaterEqual(limits.TURN_TIME_LIMIT, 600.0)
        self.assertLessEqual(limits.TURN_TIME_LIMIT, 1800.0, "без потолка ход не кончится")

    def test_voice_turn_timeout_is_raised(self):
        from core import main

        self.assertGreaterEqual(main.TURN_TIMEOUT, 300.0)
        self.assertLessEqual(main.TURN_TIMEOUT, 900.0)

    def test_strong_model_is_used_after_the_first_turn(self):
        from core import llm

        engine = llm.Llm({"model": "deepseek/deepseek-v4.1-flash",
                          "model_complex": "moonshotai/kimi-k3"})
        self.assertEqual(engine.model, "deepseek/deepseek-v4.1-flash")
        self.assertEqual(engine.complex_model, "moonshotai/kimi-k3")

    def test_unknown_complex_model_falls_back(self):
        from core import llm

        engine = llm.Llm({"model_complex": "выдуманная/модель"})
        self.assertEqual(engine.complex_model, "", "незнакомая модель должна отпасть")

    def test_prompt_forbids_foreign_libraries(self):
        from core import llm

        text = llm.SYSTEM_PROMPT
        self.assertIn("Не импортируй сторонние библиотеки", text)
        self.assertIn("read_document", text)


class NoHiddenInstanceTests(KaraTestCase, unittest.TestCase):
    """Скрытый экземпляр Office создавать НЕЛЬЗЯ.

    Живой случай 04.12.2026: Harness через MCP писал в пустой НЕВИДИМЫЙ Excel —
    его создавал мой же повтор с `New-Object -ComObject`, он перехватывал привязку,
    и открытая владельцем книга оставалась нетронутой, а движок получал «книга не
    открыта». Теперь повтора нет: честная причина вместо нового экземпляра.
    """

    def test_action_is_attempted_exactly_once(self):
        calls = []

        def action():
            calls.append(1)
            raise live.LiveError("Excel не отдал документ")

        original_running = live_mod.running
        live_mod.running = lambda key: True
        try:
            with self.assertRaises(live.LiveError) as caught:
                live.with_app("excel", action)
        finally:
            live_mod.running = original_running
        self.assertEqual(len(calls), 1, "была вторая попытка — она создаёт скрытый экземпляр")
        self.assertIn("подключиться не удалось", str(caught.exception))

    def test_hidden_instance_hint_when_several_processes(self):
        """Несколько процессов — подсказываем про скрытый экземпляр."""

        def action():
            raise live.LiveError("Excel не отдал документ")

        original_running = live_mod.running
        original_count = live_mod.process_count
        live_mod.running = lambda key: True
        live_mod.process_count = lambda key: 3
        try:
            with self.assertRaises(live.LiveError) as caught:
                live.with_app("excel", action)
        finally:
            live_mod.running = original_running
            live_mod.process_count = original_count
        text = str(caught.exception)
        self.assertIn("3", text)
        self.assertIn("скрытый экземпляр", text)

    def test_powershell_is_taken_by_absolute_path_first(self):
        """Имя из PATH может оказаться седьмой версией без GetActiveObject."""
        text = (ROOT / "core" / "live_office.py").read_text(encoding="utf-8")
        self.assertIn("WindowsPowerShell", text, "нет абсолютного пути к PowerShell 5.1")
        absolute = text.find("system_51")
        by_name = text.find('"powershell.exe", "pwsh.exe"')
        self.assertGreater(absolute, 0)
        self.assertGreater(by_name, 0)
        self.assertLess(absolute, by_name, "PATH проверяется раньше абсолютного пути")


class BusyRetryTests(KaraTestCase, unittest.TestCase):
    """Excel «занят» — обычное состояние, а не сбой.

    Совет старшей модели 04.12.2026: владелец, стоящий в ячейке в режиме правки или
    с открытым модальным диалогом, заставляет COM отвечать RPC_E_CALL_REJECTED
    (0x80010001) или RPC_E_RETRYLATER (0x8001010A). Без повтора Кара «не смогла» бы
    на ровном месте.
    """

    def test_prelude_has_retry_helper(self):
        text = live_mod._GET_APP
        self.assertIn("function Invoke-KaraBusy", text, "нет повтора при занятости")
        self.assertIn("0x80010001", text, "не обрабатывается RPC_E_CALL_REJECTED")
        self.assertIn("0x8001010A", text, "не обрабатывается RPC_E_RETRYLATER")

    def test_excel_read_and_write_use_it(self):
        self.assertIn("Invoke-KaraBusy", live_mod._EXCEL_READ, "чтение без повтора")
        self.assertIn("Invoke-KaraBusy", live_mod._excel_write_script(False), "запись без повтора")

    def test_formula_branch_has_the_app_prelude(self):
        """В ветке формул не хватало определения Get-KaraApp — это была живая поломка."""
        script = live_mod._excel_write_script(True)
        self.assertIn("function Get-KaraApp", script, "формулы упадут с «не опознано»")
        self.assertIn("Invoke-KaraBusy", script, "формула без повтора при занятости")

    def test_com_objects_are_released(self):
        self.assertIn("ReleaseComObject", live_mod._EXCEL_READ)
        self.assertIn("ReleaseComObject", live_mod._excel_write_script(False))


class OpenDocumentsTests(KaraTestCase, unittest.TestCase):
    """Предпроверка по заголовкам окон: «файл не открыт» — ответ, а не сбой.

    Совет старшей модели 04.12.2026: земная правда до COM — заголовок окна
    («ИмяФайла.xlsx - Excel»). Дёшево, без C#, и позволяет различить ветки:
    документ не открыт (нормально) против «не удалось привязаться» (сбой).
    """

    def test_parses_window_titles(self):
        original = live_mod._run
        live_mod._run = lambda *a, **k: (
            "TITLE|XLMAIN|1234|Отчёт.xlsx - Excel\n"
            "TITLE|OpusApp|55|Документ1 - Word\n"
        )
        try:
            found = live_mod.open_documents("")
        finally:
            live_mod._run = original
        self.assertEqual(found[0], ("XLMAIN", "1234", "Отчёт.xlsx - Excel"))
        self.assertEqual(found[1][1], "55")
        self.assertEqual(len(found), 2)

    def test_garbage_output_gives_nothing(self):
        original = live_mod._run
        live_mod._run = lambda *a, **k: "какой-то мусор\nи ещё строка"
        try:
            self.assertEqual(live_mod.open_documents("excel"), [])
        finally:
            live_mod._run = original

    def test_check_failure_is_not_fatal(self):
        """Предпроверка не имеет права ломать сам отказ."""
        original = live_mod._run
        live_mod._run = lambda *a, **k: (_ for _ in ()).throw(live.LiveError("нет PowerShell"))
        try:
            self.assertEqual(live_mod.open_documents("word"), [])
        finally:
            live_mod._run = original

    def test_prelude_declares_the_check(self):
        self.assertIn("Get-KaraOfficeTitles", live_mod._GET_APP)

    def test_refusal_names_the_open_windows(self):
        """В отказе видно, какие окна открыты, — это снимает половину догадок."""

        def action():
            raise live.LiveError("Excel не отдал документ")

        original_running = live_mod.running
        original_count = live_mod.process_count
        original_docs = live_mod.open_documents
        live_mod.running = lambda key: True
        live_mod.process_count = lambda key: 1
        live_mod.open_documents = lambda key="": [("XLMAIN", "9", "Отчёт.xlsx - Excel")]
        try:
            with self.assertRaises(live.LiveError) as caught:
                live.with_app("excel", action)
        finally:
            live_mod.running = original_running
            live_mod.process_count = original_count
            live_mod.open_documents = original_docs
        text = str(caught.exception)
        self.assertIn("Отчёт.xlsx - Excel", text)
        self.assertIn("Открытые окна", text)

    def test_refusal_says_when_nothing_is_open(self):
        def action():
            raise live.LiveError("Excel не отдал документ")

        original_running = live_mod.running
        original_count = live_mod.process_count
        original_docs = live_mod.open_documents
        live_mod.running = lambda key: True
        live_mod.process_count = lambda key: 1
        live_mod.open_documents = lambda key="": []
        try:
            with self.assertRaises(live.LiveError) as caught:
                live.with_app("excel", action)
        finally:
            live_mod.running = original_running
            live_mod.process_count = original_count
            live_mod.open_documents = original_docs
        self.assertIn("не открыт", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()
