# -*- coding: utf-8 -*-
"""Скрытое окружение Harness: Кара отдаёт ему сложные задачи.

Владелец 04.12.2026: «на сложных задачах тупит; давай дадим ей скрытое окружение
Harness» — на DeepSeek V4.1 Flash, с оркестрацией как у меня, ключ Кары, полный
доступ, включается галочкой «Подключить Harness».

Рецепт проверен живьём восемь раз (см. HANDOFF §143): профиль `headless`, патч с
маршрутом шлюза `zvenoai` (OpenAI-совместимый) и моделью, ключ ТОЛЬКО переменной
окружения, полный доступ через `DSH_PERMISSION_MODE`.

Здесь проверяем то, что защищает владельца: ключ не попадает ни в файлы, ни в
логи, а без движка инструмент честно говорит об этом.
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]

from core import harness  # noqa: E402
from core import live_office as live_mod  # noqa: E402
from core.tools import harness_tool, office_live  # noqa: E402
from core.tools.registry import REGISTRY  # noqa: E402


class PatchTests(KaraTestCase, unittest.TestCase):
    def test_patch_declares_the_gateway_route_and_model(self):
        text = harness.patch_text()
        self.assertIn("zvenoai", text, "маршрут шлюза не объявлен")
        self.assertIn("apiKeyEnv: ZVENOAI_API_KEY", text, "ключ берётся не из окружения")
        self.assertIn("api: openai-completions", text, "нужен OpenAI-совместимый путь")
        self.assertIn("deepseek/deepseek-v4.1-flash", text, "модель не выбрана")
        self.assertIn("agent-default-model", text, "модель не переключена")

    def test_patch_never_contains_a_key(self):
        """В патче только ИМЯ переменной: значение подставляет наш процесс."""
        text = harness.patch_text().lower()
        self.assertNotIn("sk-", text, "в патч попал ключ")
        self.assertNotIn("bearer", text)
        for marker in ("apiKey:", "apikey =", "token:"):
            self.assertNotIn(marker.lower(), text, "в патче есть значение ключа: %s" % marker)

    def test_patch_file_is_written_and_reused(self):
        first = harness.patch_path()
        self.assertTrue(pathlib.Path(first).is_file(), "файл патча не создан")
        self.assertEqual(harness.patch_path(), first, "путь патча непостоянен")
        self.assertEqual(
            pathlib.Path(first).read_text(encoding="utf-8"), harness.patch_text()
        )


class CommandTests(KaraTestCase, unittest.TestCase):
    def test_command_uses_headless_profile_and_patch(self):
        original = harness.executable
        harness.executable = lambda: "dsh"
        try:
            command = harness.build_command("собери сводку")
        finally:
            harness.executable = original
        self.assertEqual(command[0], "dsh")
        self.assertIn("--profile", command)
        self.assertEqual(command[command.index("--profile") + 1], "headless")
        self.assertIn("--patch", command)
        self.assertEqual(command[-1], "собери сводку", "задача должна идти последней")

    def test_missing_engine_is_explained(self):
        original = harness.executable
        harness.executable = lambda: ""
        try:
            with self.assertRaises(harness.HarnessError) as caught:
                harness.build_command("проба")
            self.assertIn("не установлен", str(caught.exception))
            self.assertIn("не установлен", harness.missing_reason())
        finally:
            harness.executable = original

    def test_environment_carries_key_and_full_access(self):
        env = harness._environment("секретный-ключ-пробы")
        self.assertEqual(env.get("ZVENOAI_API_KEY"), "секретный-ключ-пробы")
        self.assertEqual(env.get("DSH_PERMISSION_MODE"), "danger-full-access")

    def test_empty_task_is_refused(self):
        with self.assertRaises(harness.HarnessError):
            harness.run("   ")


class FriendlyErrorTests(KaraTestCase, unittest.TestCase):
    def test_missing_credential_points_to_the_key(self):
        text = harness._friendly('MISSING_CREDENTIAL: llm-pi-ai: no credential for route "zvenoai"')
        self.assertIn("ключ", text.lower())

    def test_no_network_is_explained(self):
        self.assertIn("интернет", harness._friendly("Error: connect ECONNREFUSED 1.2.3.4:443"))

    def test_unknown_error_is_short(self):
        text = harness._friendly("что-то пошло не так\nвторая строка")
        self.assertLessEqual(len(text), 200)


class ToolTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        office_live.register_live_office()
        harness_tool.register_harness()

    def test_tool_is_registered(self):
        spec = REGISTRY.get("harness_task")
        self.assertIsNotNone(spec, "инструмент не зарегистрирован")
        self.assertEqual(spec.category, "system")

    def test_disabled_setting_is_explained(self):
        """Пока галочка снята, инструмент говорит об этом, а не молчит."""
        ctx = type("Ctx", (), {"extra": {"harness_enabled": False}, "workdir": "."})()
        text = harness_tool.harness_task({"task": "сложная задача"}, ctx)
        self.assertIn("Подключить Harness", text)
        self.assertIn("настройках", text)

    def test_missing_engine_is_explained_when_enabled(self):
        original = harness.available
        harness.available = lambda: False
        try:
            ctx = type("Ctx", (), {"extra": {"harness_enabled": True}, "workdir": "."})()
            text = harness_tool.harness_task({"task": "сложная задача"}, ctx)
            self.assertIn("не подключён", text)
        finally:
            harness.available = original


class PromptTests(KaraTestCase, unittest.TestCase):
    """Кара должна ЗНАТЬ про Harness — иначе она его просто не позовёт.

    Живой случай 04.12.2026: инструмент был зарегистрирован, галочка включена, а
    Кара звала свои инструменты по одному. Причина — правило в инструкции не
    доехало (скрипт правки упал на несовпадении строки), и модель про инструмент
    не знала. Здесь это проверяется прямо.
    """

    def test_prompt_tells_her_to_use_harness_for_hard_tasks(self):
        from core import llm

        text = llm.SYSTEM_PROMPT
        self.assertIn("harness_task", text, "в инструкции нет упоминания инструмента")
        self.assertIn("СЛОЖНУЮ", text, "нет указания, когда именно его звать")
        self.assertIn("фоновой задачей", text, "не сказано, что прогон долгий")

    def test_tool_schema_is_offered_to_the_model(self):
        """Инструмент должен попадать в схемы, которые видит модель."""
        from core.tools import harness_tool, office_live
        from core.tools.registry import REGISTRY

        office_live.register_live_office()
        harness_tool.register_harness()
        names = [item["function"]["name"] for item in REGISTRY.schemas()]
        self.assertIn("harness_task", names)


class NudgeTests(KaraTestCase, unittest.TestCase):
    """Ядро само напоминает про Harness, если ход затянулся своими инструментами.

    Живой случай 04.12.2026: правило в инструкции было, а Кара всё равно делала
    сама («пытается сама работать») — на дешёвой модели уговор не сработал.
    Поэтому напоминание идёт сообщением в переписке после нескольких шагов.
    """

    def _engine(self, responses):
        from types import SimpleNamespace

        from core import llm as llm_mod

        #: Инструменты обязаны быть в реестре: иначе «Harness подключён» — ложь,
        #: и напоминание не сработает (этим и был сломан первый вариант теста).
        office_live.register_live_office()
        harness_tool.register_harness()

        requests = []

        def make_response(calls):
            call = SimpleNamespace(
                id="c1",
                function=SimpleNamespace(name="list_dir", arguments="{}"),
            )
            message = SimpleNamespace(content=None, tool_calls=[call] if calls else [])
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

        class Completions:
            def create(self, **kwargs):
                requests.append(kwargs)
                if not responses:
                    return make_response(False)
                return make_response(responses.pop(0))

        client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
        engine = llm_mod.Llm({"harness_enabled": True})
        engine._client = client
        engine._exec_tool = lambda call: "ок"
        engine._save_history = lambda: None
        return engine, requests

    def test_nudge_appears_after_several_steps(self):
        from core import llm as llm_mod

        original_turns = llm_mod.SEARCH_MAX_TURNS
        llm_mod.SEARCH_MAX_TURNS = 8
        try:
            engine, requests = self._engine([True] * 6)
            engine.ask("собери сводку по папке")
        finally:
            llm_mod.SEARCH_MAX_TURNS = original_turns
        nudged = [
            item
            for request in requests
            for item in request.get("messages", [])
            if item.get("role") == "user" and "harness_task" in str(item.get("content") or "")
        ]
        self.assertTrue(nudged, "ядро не напомнило про Harness")

    def test_no_nudge_when_harness_is_off(self):
        from core import llm as llm_mod

        original_turns = llm_mod.SEARCH_MAX_TURNS
        llm_mod.SEARCH_MAX_TURNS = 8
        try:
            engine, requests = self._engine([True] * 6)
            engine._settings = {"harness_enabled": False}
            engine.ask("собери сводку по папке")
        finally:
            llm_mod.SEARCH_MAX_TURNS = original_turns
        nudged = [
            item
            for request in requests
            for item in request.get("messages", [])
            if item.get("role") == "user" and "harness_task" in str(item.get("content") or "")
        ]
        self.assertEqual(nudged, [], "напоминание пришло при выключенной галочке")

    def test_ready_requires_both_setting_and_tool(self):
        from core import llm as llm_mod
        from core.tools import harness_tool, office_live

        office_live.register_live_office()
        harness_tool.register_harness()
        engine = llm_mod.Llm({"harness_enabled": True})
        self.assertTrue(engine._harness_ready())
        self.assertFalse(llm_mod.Llm({"harness_enabled": False})._harness_ready())


class StreamReportTests(KaraTestCase, unittest.TestCase):
    """Поток событий Harness: Кара должна видеть шаги, а не только финал.

    Живой замер 04.12.2026: `--json` даёт события session/tool_call/tool_result/
    status/text/final — по ним и собирается отчёт «что делал движок».
    """

    STREAM = [
        '{"type": "session", "cwd": "C:/tmp", "sessionId": "s-42"}',
        '{"type": "status", "phase": "step_start", "turn": 1, "step": 1}',
        '{"type": "tool_call", "callId": "c1", "tool": "write", "input": {"path": "отчёт.txt"}}',
        '{"type": "tool_result", "callId": "c1", "status": "ok", "result": "готово"}',
        '{"type": "status", "phase": "step_end", "turn": 1, "step": 1, "usage": {"totalTokens": 8125}}',
        '{"type": "text", "text": "работаю"}',
        '{"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}}',
        '{"type": "final", "text": "готово — файл создан"}',
    ]

    def report(self):
        report = harness.Report()
        for line in self.STREAM:
            report.feed(line)
        report.seconds = 5.7
        return report

    def test_stream_is_parsed(self):
        report = self.report()
        self.assertEqual(report.session, "s-42", "не запомнил сессию для продолжения")
        self.assertEqual(report.steps, 1, "шаги не посчитаны")
        self.assertEqual(report.files, ["отчёт.txt"], "файлы не собраны")
        self.assertEqual(report.tokens, 8125)
        self.assertEqual(report.answer, "готово — файл создан")
        self.assertEqual(report.reason, "completed")

    def test_summary_is_human(self):
        text = self.report().summary()
        self.assertIn("шагов: 1", text)
        self.assertIn("отчёт.txt", text)
        self.assertIn("session=s-42", text, "нет подсказки, как продолжить")

    def test_non_json_lines_are_kept(self):
        report = harness.Report()
        report.feed("просто строка без json")
        self.assertEqual(report.raw, ["просто строка без json"])

    def test_broken_tool_result_is_noted(self):
        report = harness.Report()
        report.feed('{"type": "tool_result", "callId": "c1", "status": "error", "result": "нет файла"}')
        self.assertTrue(report.failed, "ошибка инструмента не отмечена")

    def test_command_asks_for_stream_and_resume(self):
        original = harness.executable
        harness.executable = lambda: "dsh"
        try:
            plain = harness.build_command("задача")
            resumed = harness.build_command("задача", session="s-42")
        finally:
            harness.executable = original
        self.assertIn("--json", plain, "без --json не видно шагов")
        self.assertNotIn("--session-id", plain)
        self.assertIn("--session-id", resumed)
        self.assertEqual(resumed[resumed.index("--session-id") + 1], "s-42")


class OfficeMcpTests(KaraTestCase, unittest.TestCase):
    """MCP-сервер офисных операций: рукопожатие, список инструментов, честные отказы.

    Шаг 2 плана владельца 04.12.2026: Harness правит файлы, но не умеет работать с
    ОТКРЫТЫМ документом (нет pywin32), а у Кары есть проверенный COM-слой. Этот
    сервер выставляет его наружу по протоколу MCP.
    """

    def run_server(self, requests):
        import io
        import json as json_mod

        from core import office_mcp

        payload = "\n".join(json_mod.dumps(item) for item in requests) + "\n"
        out = io.StringIO()
        office_mcp.serve(stdin=io.StringIO(payload), stdout=out)
        return [json_mod.loads(line) for line in out.getvalue().splitlines()]

    def test_handshake_and_tool_list(self):
        events = self.run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "probe", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ])
        self.assertEqual(len(events), 2, "уведомлению отвечать не нужно")
        self.assertEqual(events[0]["result"]["serverInfo"]["name"], "kara-office")
        self.assertEqual(events[0]["result"]["protocolVersion"], "2024-11-05")
        names = [tool["name"] for tool in events[1]["result"]["tools"]]
        self.assertEqual(names, ["office_status", "office_read", "office_write"])

    def test_write_without_app_is_an_honest_error(self):
        """Нет Word — движок должен увидеть причину словами, а не пустоту.

        Герметичность: мокается и `with_app`, а не только `running`, — иначе тест
        звал НАСТОЯЩИЙ Word и на машине с открытым документом владельца запись
        проходила, а «проба» попадала в его текст (случай 12.12.2026).
        """
        original_running = live_mod.running
        original_with_app = live_mod.with_app
        live_mod.running = lambda app: False

        def refuse(_key, _action):
            raise live_mod.LiveError("Word не запущен (процесса нет: tasklist) — открой документ и повтори.")

        live_mod.with_app = refuse
        try:
            events = self.run_server([
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "office_write",
                            "arguments": {"app": "word", "target": "end", "text": "проба"}}},
            ])
        finally:
            live_mod.running = original_running
            live_mod.with_app = original_with_app
        result = events[0]["result"]
        self.assertTrue(result.get("isError"), "ошибка не помечена")
        self.assertIn("не запущен", result["content"][0]["text"])

    def test_unknown_tool_is_reported(self):
        events = self.run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "нет_такого", "arguments": {}}},
        ])
        self.assertTrue(events[0]["result"].get("isError"))

    def test_broken_line_does_not_kill_the_server(self):
        import io
        import json as json_mod

        from core import office_mcp

        payload = "не json\n" + json_mod.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"
        out = io.StringIO()
        office_mcp.serve(stdin=io.StringIO(payload), stdout=out)
        events = [json_mod.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(events[0]["id"], 7, "сервер не пережил мусорную строку")

    def test_patch_connects_the_server(self):
        text = harness.patch_text()
        self.assertIn("mcp-kara-office", text, "MCP-сервер не подключён к Harness")
        self.assertIn("core.office_mcp", text, "не тот модуль сервера")
        self.assertIn("serverName: kara-office", text)

    def test_mcp_row_is_inserted_not_patched(self):
        """Запись MUST вставляться через `insert:`.

        Живой случай 04.12.2026: без `insert:` патч только правит существующие
        записи профиля, а запись, которой в профиле нет, «warned about and skipped»
        (справочник по диалекту патчей DSH). Плагина MCP-клиента в профиле headless
        нет — движок отвечал «23 инструмента», и ни одного mcp__…
        """
        text = harness.patch_text()
        self.assertIn("- insert:", text, "нет вставки — MCP-плагин будет пропущен")
        #: Строка MCP должна быть ВНУТРИ вставки (с отступом), а не отдельным патчем.
        lines = text.splitlines()
        start = lines.index("- insert:")
        block = [line for line in lines[start + 1:] if line.startswith("    - id:")]
        self.assertTrue(block, "внутри insert: нет записи MCP-плагина")

    def test_llm_rows_still_target_existing_entries(self):
        """Правки маршрута и модели остаются правками: они есть в профиле."""
        text = harness.patch_text()
        self.assertIn("- id: llm-pi-ai", text)
        self.assertIn("- id: agent-default-model", text)
        for row in ("- id: llm-pi-ai", "- id: agent-default-model"):
            index = text.splitlines().index(row)
            self.assertFalse(
                text.splitlines()[index].startswith("    -"),
                "%s оказался внутри вставки" % row,
            )


class ToolThinningTests(KaraTestCase, unittest.TestCase):
    """Прореживание офисных инструментов: девять → три, но МЯГКО.

    Владелец 04.12.2026: «проредить её офисные инструменты: девять → три». Девять
    пересекающихся инструментов на офис — источник ошибок выбора. Прячем только из
    списка для модели и только когда подключён Harness: без движка (у людей, где
    его нет) офисная работа обязана работать «из коробки».
    """

    def engine(self, enabled: bool):
        from core import llm as llm_mod
        from core.tools import harness_tool, office_live

        office_live.register_live_office()
        harness_tool.register_harness()
        return llm_mod.Llm({"harness_enabled": enabled})

    def names(self, engine):
        return [item["function"]["name"] for item in engine._tool_schemas()]

    def test_harness_on_keeps_only_three_office_paths(self):
        names = self.names(self.engine(True))
        self.assertIn("harness_task", names)
        self.assertIn("live_document", names, "нечем посмотреть открытый документ")
        self.assertIn("read_document", names, "нечем прочитать файл")
        for hidden in ("create_document", "edit_document", "format_document",
                       "excel", "office", "edit_live_document"):
            self.assertNotIn(hidden, names, "инструмент %s всё ещё виден модели" % hidden)

    def test_harness_off_keeps_everything(self):
        """Без движка офисные инструменты обязаны остаться — иначе «из коробки» беда."""
        names = self.names(self.engine(False))
        for kept in ("create_document", "edit_document", "excel", "office",
                     "edit_live_document"):
            self.assertIn(kept, names, "без Harness инструмент %s пропал" % kept)

    def test_harness_off_hides_the_task_itself(self):
        """И сам harness_task прячем: иначе Кара зовёт его и получает «не подключён».

        Живой замер 04.12.2026: без этой ветки человек без Harness видел инструмент,
        звал его вместо своих шести рабочих и отказывался от офисной работы.
        """
        names = self.names(self.engine(False))
        self.assertNotIn("harness_task", names, "человек без Harness видит harness_task")

    def test_prompt_explains_why_they_are_gone(self):
        from core import llm as llm_mod

        self.assertIn("harness_task", llm_mod.SYSTEM_PROMPT)


class InstallerTaskTests(KaraTestCase, unittest.TestCase):
    """Установщик ставит Harness сам: портативный Node + прибитый пакет.

    Владелец 04.12.2026: «установщик может скачивать Harness и настраивать его?» —
    да. Скачивание из официальных источников (вкладывать чужой продукт в свой
    установщик нельзя), Node портативно в папку Кары (без прав администратора), а
    настройку Кара делает сама: маршрут шлюза, модель и MCP-сервер генерирует она.
    """

    def script(self) -> str:
        path = ROOT / "installer" / "app_scripts" / "install_harness.ps1"
        self.assertTrue(path.is_file(), "задачи установки нет")
        return path.read_text(encoding="utf-8-sig")

    def test_task_pins_the_version(self):
        text = self.script()
        self.assertIn("@deepseek-ai/dsh@$Version", text, "версия не прибита")
        self.assertIn("0.2.0-rc.2", text, "не та версия, что проверена")
        self.assertNotIn("latest", text.lower(), "нельзя ставить «последнюю»")

    def test_task_never_breaks_the_install(self):
        """Не вышло — код 0 и причина в файл, а не падение установки Кары."""
        text = self.script()
        self.assertIn("harness-status.json", text, "нет файла состояния")
        self.assertNotIn("exit 1", text, "задача не имеет права ронять установку")
        self.assertIn("не удалось скачать Node", text)

    def test_task_uses_portable_node(self):
        text = self.script()
        self.assertIn("nodejs.org/dist", text, "Node берётся не из официального источника")
        self.assertIn("--prefix", text, "пакет ставится не в папку Кары")

    def test_installer_calls_the_task(self):
        iss = (ROOT / "installer" / "kara.iss").read_text(encoding="utf-8-sig")
        self.assertIn("install_harness.ps1", iss, "установщик не запускает задачу")

    def test_kara_finds_the_installed_engine(self):
        """Кара должна находить движок, поставленный её же установщиком."""
        import tempfile

        from core import harness

        import shutil as shutil_mod

        original_dir = harness.app_dir
        original_which = shutil_mod.which
        folder = pathlib.Path(tempfile.mkdtemp(prefix="kara_harness_lookup_"))
        self.addCleanup(lambda: shutil_mod.rmtree(folder, ignore_errors=True))
        (folder / "harness").mkdir()
        (folder / "harness" / "dsh.cmd").write_text("@echo off", encoding="utf-8")
        harness.app_dir = lambda: str(folder)
        # Системного движка в этом тесте нет: проверяем именно поставленный.
        shutil_mod.which = lambda name: None
        try:
            found = harness.executable()
            self.assertTrue(found.lower().endswith("dsh.cmd"), "не нашёл поставленный движок: %s" % found)
        finally:
            harness.app_dir = original_dir
            shutil_mod.which = original_which

    def test_missing_reason_quotes_the_installer(self):
        from core import harness

        original_status = harness.status
        original_exe = harness.executable
        harness.status = lambda: {"ok": False, "message": "не удалось скачать Node: нет сети"}
        # Движка нет: иначе первая ветка не сработает и подсказка установщика не видна.
        harness.executable = lambda: ""
        try:
            self.assertIn("не удалось скачать Node", harness.missing_reason())
        finally:
            harness.status = original_status
            harness.executable = original_exe


class AuditFixTests(KaraTestCase, unittest.TestCase):
    """Правки по аудиту 05.12.2026: то, что ломало обещания и вешало установку."""

    def test_call_ceiling_allows_long_tools(self):
        """Потолок диспетчера не должен резать инструмент по его же таймауту."""
        from core.tools import limits

        self.assertGreaterEqual(limits.COMMAND_TIMEOUT_MAX, 1800.0,
                                "долгая делегация снова упрётся в потолок вызова")

    def test_model_wait_is_not_shorter_than_the_turn(self):
        from core import main

        self.assertGreaterEqual(main.LLM_TIMEOUT, 300.0,
                                "ожидание модели короче бюджета хода")

    def test_stderr_goes_to_a_file_and_reading_has_a_deadline(self):
        """Аудит 2.4: пайп stderr переполняется и вешает движок; молчание не ловилось."""
        text = (ROOT / "core" / "harness.py").read_text(encoding="utf-8")
        self.assertIn("kara_harness_err_", text, "stderr не уводится в файл")
        self.assertNotIn("stderr=subprocess.PIPE", text, "stderr всё ещё в пайпе")
        self.assertIn("threading.Thread", text, "нет потока чтения")
        self.assertIn("done.wait(", text, "нет дедлайна на молчание движка")

    def test_powershell_prelude_has_no_readonly_pid(self):
        """Аудит 2.3: $pid в PowerShell только для чтения — вызов COM падал."""
        text = (ROOT / "core" / "window_attach.ps1").read_text(encoding="utf-8-sig")
        self.assertNotIn("$pid", text, "$pid остался")
        self.assertIn("$procId", text)

    def test_installer_has_no_unknown_task_reference(self):
        """Аудит 2.1: Check ссылался на таск skipvoice, которого нет в [Tasks]."""
        text = (ROOT / "installer" / "kara.iss").read_text(encoding="utf-8-sig")
        self.assertNotIn("skipvoice", text, "ссылка на несуществующий таск вернулась")
        self.assertIn("install_harness.ps1", text)

    def test_download_has_a_timeout(self):
        text = (ROOT / "installer" / "app_scripts" / "install_harness.ps1").read_text(
            encoding="utf-8-sig")
        self.assertIn("-TimeoutSec", text, "скачивание без потолка повесит визард")

    def test_temp_script_is_removed(self):
        """Аудит 2.9: каждый офисный вызов оставлял .ps1 в %TEMP%."""
        text = (ROOT / "core" / "live_office.py").read_text(encoding="utf-8")
        self.assertIn("os.unlink(script_path)", text, "временный скрипт не убирается")


class DeferredAuditTests(KaraTestCase, unittest.TestCase):
    """Отложенная очередь аудита 05.12.2026: хвост озвучки, окно вопроса, Esc, мелочи."""

    def test_speech_tail_is_finished_after_a_break(self):
        """2.5: хвост ответа не должен пропадать молча при обрыве потока."""
        text = (ROOT / "core" / "main.py").read_text(encoding="utf-8")
        self.assertIn("only_file: bool = False", text, "у speak нет режима «только файлом»")
        self.assertIn("and not only_file", text, "поток всё ещё запускается при only_file")
        self.assertIn('await self.speak(tail, only_file=True)', text,
                      "остаток после обрыва не досинтезируется")

    def test_confirm_window_is_not_raised_every_frame(self):
        """2.6: окно владельца выталкивалось наверх ~60 раз в секунду."""
        text = (ROOT / "preview" / "preview.gd").read_text(encoding="utf-8")
        self.assertIn("confirm_wake_at", text, "нет троттлинга подъёма")
        self.assertIn("now >= confirm_wake_at", text, "подъём не ограничен по времени")

    def test_escape_cancels_the_question(self):
        """Мёртвый ConfirmEsc не подключался, поэтому Esc не отменял вопрос."""
        text = (ROOT / "preview" / "preview.gd").read_text(encoding="utf-8")
        self.assertIn("func _confirm_escape_pressed", text, "нет обработчика Esc")
        self.assertIn("KEY_ESCAPE", text)
        self.assertIn("_confirm_answer(false)", text, "Esc не отменяет вопрос")

    def test_dead_emotion_regex_is_gone(self):
        text = (ROOT / "core" / "tts.py").read_text(encoding="utf-8")
        self.assertNotIn("EMOTION_QUESTION_RE", text, "мёртвая переменная вернулась")

    def test_stage_check_covers_powershell(self):
        """Сверка стенда должна ловить и .ps1, иначе «файл забыли» не заметить."""
        text = (ROOT / "scripts" / "verify_stage.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("'.ps1'", text, "verify_stage не сверяет .ps1")

    def test_model_for_complex_tasks_has_a_ui(self):
        text = (ROOT / "core" / "settings_ui.py").read_text(encoding="utf-8")
        self.assertIn("model_complex", text, "настройки сложной модели нет в окне")
        self.assertIn("complex_var", text, "нет выбора модели для сложных задач")


class FeedbackTests(KaraTestCase, unittest.TestCase):
    """Обратная связь Каре: что изменилось и почему не вышло (симптомы 2 и 4).

    Жалобы Кары 08.12.2026: «правки кода чую только задним числом» и «получаю итог,
    но не понимаю, что пошло не так, — трудно сформулировать запрос точнее».
    """

    def report(self):
        from core import harness

        report = harness.Report()
        report.steps = 3
        report.answer = "готово"
        report.reason = "completed"
        report.changes = [("write", "C:/tmp/a.py", 120), ("edit", "C:/tmp/b.py", 8)]
        report.seconds = 12.5
        return report

    def test_changes_are_listed(self):
        text = self.report().changes_text()
        self.assertIn("write: C:/tmp/a.py", text)
        self.assertIn("120 знаков", text, "размер правки не показан")
        self.assertIn("edit: C:/tmp/b.py", text)

    def test_changes_are_not_duplicated(self):
        from core import harness

        report = self.report()
        report.changes.append(("write", "C:/tmp/a.py", 120))
        self.assertEqual(report.changes_text().count("C:/tmp/a.py"), 1)

    def test_failure_text_explains_why(self):
        from core import harness

        report = harness.Report()
        report.reason = "failed"
        report.failed = ["нет файла probe.txt"]
        report.errors = ["npm warn: install-scripts"]
        text = report.failure_text()
        self.assertIn("failed", text)
        self.assertIn("нет файла probe.txt", text)
        self.assertIn("npm warn", text)

    def test_successful_run_has_no_failure_text(self):
        self.assertEqual(self.report().failure_text(), "")

    def test_report_keeps_engine_errors(self):
        text = (ROOT / "core" / "harness.py").read_text(encoding="utf-8")
        self.assertIn("report.errors = list(errors)", text, "ошибки движка теряются")

    def test_tool_answer_has_sections(self):
        from core.tools import harness_tool

        text = (ROOT / "core" / "tools" / "harness_tool.py").read_text(encoding="utf-8")
        for section in ("Что изменилось", "Почему могло не выйти", "Что делал"):
            self.assertIn(section, text, "в ответе нет раздела «%s»" % section)

    def test_prompt_requires_structure_and_retry(self):
        from core import llm

        text = llm.SYSTEM_PROMPT
        self.assertIn("СТРУКТУРНО", text, "нет требования к постановке")
        self.assertIn("НЕ начинай", text, "не сказано, что делать при отклонении")


class EmptyPromiseTests(KaraTestCase, unittest.TestCase):
    """«Отдаю Харнессу» без вызова — задача не сделана (живой случай 09.12.2026).

    Владелец: «посмотри причину невыполнения последней задачи». Оказалось: Кара
    объявила делегацию словами, инструмент не вызвала, ход закрылся — и задача
    осталась невыполненной. Напоминание ядра допускало такое толкование.
    """

    def test_nudge_demands_a_real_call(self):
        from core import llm

        text = (ROOT / "core" / "llm.py").read_text(encoding="utf-8")
        self.assertIn("ВЫЗОВИ harness_task ПРЯМО СЕЙЧАС", text, "напоминание не требует вызова")
        self.assertIn("без вызова инструмента задачу", text, "не сказано, что обещание бесполезно")

    def test_prompt_says_a_promise_is_not_a_call(self):
        from core import llm as llm_mod

        text = llm_mod.SYSTEM_PROMPT
        self.assertIn("Обещание", text, "в инструкции нет правила про обещание")
        self.assertIn("вызывай инструмент сразу", text)


class ModelChoiceTests(KaraTestCase, unittest.TestCase):
    """Список моделей и «сложная» модель (решение владельца 11.12.2026).

    Владелец: «есть ли смысл держать модель для сложных задач? может, добавить
    deepseek-v4-flash-vision-exp». Она со зрением (Кара смотрит на экран), из той же
    семьи, что проверенная основная. А дорогая K3 стояла по умолчанию без
    доказанной пользы — за неё платили ×6 на каждом многошаговом ходу.
    """

    def test_the_model_with_vision_is_offered(self):
        from core import config

        self.assertIn("deepseek/deepseek-v4-flash-vision-exp", config.MODEL_VALUES,
                      "модели со зрением нет в списке")
        labels = " ".join(label for _, label in config.MODEL_CHOICES).lower()
        self.assertIn("зрени", labels, "в подписи не сказано, что модель видит экран")

    def test_complex_model_is_not_expensive_by_default(self):
        from core import config

        self.assertEqual(config.DEFAULTS.get("model_complex"), "",
                         "дорогая модель снова оказалась значением по умолчанию")

    def test_empty_complex_means_the_main_model(self):
        from core import llm

        engine = llm.Llm({"model": "deepseek/deepseek-v4.1-flash", "model_complex": ""})
        self.assertEqual(engine.complex_model, "")
        source = (ROOT / "core" / "llm.py").read_text(encoding="utf-8")
        self.assertIn("complex_model or self.model", source,
                      "пустое значение не откатывается на основную модель")

    def test_vision_model_can_be_chosen_explicitly(self):
        from core import llm

        engine = llm.Llm({"model_complex": "deepseek/deepseek-v4-flash-vision-exp"})
        self.assertEqual(engine.complex_model, "deepseek/deepseek-v4-flash-vision-exp")


class RateLimitRetryTests(KaraTestCase, unittest.TestCase):
    """Лимит скорости провайдера — не повод терять ход (живой случай 11.12.2026).

    Vision-запрос со скриншотом получил `rate_limit, upstream 429`, и ход закончился
    ошибкой, хотя лимит снимается за секунду-две. Теперь запрос повторяется.
    """

    def engine(self, calls, fail_times, error):
        from types import SimpleNamespace

        from core import llm as llm_mod

        state = {"n": 0}

        def create(**kwargs):
            state["n"] += 1
            calls.append(kwargs)
            if state["n"] <= fail_times:
                raise error
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content="ок", tool_calls=[]))])

        engine = llm_mod.Llm({"model": "deepseek/deepseek-v4.1-flash"})
        engine._create = create
        engine.RATE_LIMIT_PAUSE = 0.0        #: в проверке не спим
        engine._save_history = lambda: None
        return engine, state

    def test_rate_limit_is_retried(self):
        error = RuntimeError("Provider error (rate_limit, upstream 429): Provider returned error")
        engine, state = self.engine([], 2, error)
        answer = engine._create_with_fallback(model="m", messages=[], stream=False)
        self.assertTrue(answer)
        self.assertEqual(state["n"], 3, "повторов не было")

    def test_other_errors_are_not_retried(self):
        """Прочие ошибки повторяем НЕ мы: их обрабатывает переход на запасную модель.

        Поэтому проверяем именно повтор: у него контракт узкий — только лимит.
        """
        engine, state = self.engine([], 5, RuntimeError("нет сети"))
        with self.assertRaises(RuntimeError):
            engine._create_with_rate_limit_retry(model="m", messages=[], stream=False)
        self.assertEqual(state["n"], 1, "повторяем только лимит скорости")

    def test_rate_limit_retry_is_inside_the_fallback_path(self):
        """Убеждаемся, что общий путь запросов действительно идёт через повтор."""
        source = (ROOT / "core" / "llm.py").read_text(encoding="utf-8")
        self.assertIn("return self._create_with_rate_limit_retry(**kwargs)", source,
                      "повтор не подключён к общему пути")

    def test_rate_limit_detection(self):
        from core import llm as llm_mod

        self.assertTrue(llm_mod._is_rate_limit(RuntimeError("upstream 429")))
        self.assertTrue(llm_mod._is_rate_limit(RuntimeError("rate_limit")))
        self.assertFalse(llm_mod._is_rate_limit(RuntimeError("invalid api key")))
        self.assertFalse(llm_mod._is_rate_limit(RuntimeError("плохой запрос")))


class TokenBudgetTests(KaraTestCase, unittest.TestCase):
    """Потолок ответа и модель Harness (разбор статьи о 1214, 15.12.2026).

    «У «думающих» моделей рассуждения съедают лимит»: при 8192 токенах 1214 провалила
    все 12 попыток, при 32768 — решила 6/6. Наш собственный замер 11.12 показал то же:
    плавающая модель истратила бюджет и вернула ПУСТОЙ ответ. Потолок обязателен.
    """

    def test_answer_cap_is_generous(self):
        from core import llm as llm_mod

        self.assertGreaterEqual(llm_mod.MAX_ANSWER_TOKENS, 8000,
                                "потолок слишком мал: размышления съедят ответ")
        source = (ROOT / "core" / "llm.py").read_text(encoding="utf-8")
        self.assertIn('kwargs.setdefault("max_tokens", MAX_ANSWER_TOKENS)', source,
                      "потолок не применяется к запросам")

    def test_harness_uses_the_snapshot_trained_for_computer_use(self):
        from core import harness

        self.assertEqual(harness.MODEL, "deepseek/deepseek-v4.1-flash-1214",
                         "Computer Use обучен на 1214, а не на плавающей версии")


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

    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()

    unittest.main()
