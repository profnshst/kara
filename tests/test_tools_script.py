"""Тесты «Code Mode» по-нашему: run_script, вызов инструментов через мост, клиент.

Проверяем три вещи, ради которых всё делалось:

1. вызов инструмента из сценария идёт через мост и ЯДРО — права не расширяются;
2. сценарий получает только разрешённые действия (политика ядра, не клиента);
3. мост не путает сценарий с окном и не отдаёт результат не тому клиенту.

Плюс сквозная проверка: настоящий сценарий в отдельном процессе зовёт настоящий
мост и получает ответ инструмента.
"""

import asyncio
import json
import os
import threading
import unittest
from unittest import mock

import websockets

import _kara_testbase  # noqa: F401 — уводит каталог данных во временный
from _kara_testbase import KaraTestCase

from core import bridge as bridge_mod
from core import main as main_mod
from core.tools import kara_tools as client_mod
from core.tools import registry as registry_mod
from core.tools import script as script_mod


# --------------------------------------------------------------------------
# Общие помощники
# --------------------------------------------------------------------------


class FakeCtx:
    """Двойник ToolContext: сценарию нужны только отмена и рабочая папка."""

    def __init__(self, workdir, cancelled=False):
        self.workdir = str(workdir)
        self._cancelled = cancelled
        self.processes = []

    def cancelled(self):
        return self._cancelled

    def register_process(self, proc):
        self.processes.append(proc)

    def unregister_process(self, proc):
        if proc in self.processes:
            self.processes.remove(proc)


class BridgeServer:
    """Мост в отдельном потоке: нужен синхронному клиенту kara_tools."""

    def __init__(self, on_tool_call):
        self.bridge = bridge_mod.Bridge("127.0.0.1", 0)
        self.bridge.on_tool_call = on_tool_call
        self.loop = asyncio.new_event_loop()
        self.port = 0
        self._server = None
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._start())
        self.loop.run_forever()

    async def _start(self):
        # serve() в websockets 17 — обычная функция, звать её нужно ВНУТРИ цикла.
        self._server = await websockets.serve(self.bridge._handler, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    def start(self):
        self.thread.start()
        for _ in range(300):
            if self.port:
                return self
            threading.Event().wait(0.01)
        raise RuntimeError("мост не поднялся")

    def stop(self):
        async def _shutdown():
            self._server.close()
            await self._server.wait_closed()

        try:
            asyncio.run_coroutine_threadsafe(_shutdown(), self.loop).result(timeout=5)
        except Exception:  # noqa: BLE001 — уборка не должна ронять тест
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)
        try:
            self.loop.run_until_complete(asyncio.sleep(0))
        except Exception:  # noqa: BLE001
            pass
        self.loop.close()


# --------------------------------------------------------------------------
# 1. Мост: сценарий — не окно, вызов идёт через on_tool_call
# --------------------------------------------------------------------------


class BridgeToolCallTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Мост различает окно и сценарий и не путает адресатов."""

    TOKEN = "test-bridge-token"

    async def asyncSetUp(self):
        self._env = mock.patch.dict(os.environ, {bridge_mod.TOKEN_ENV: self.TOKEN})
        self._env.start()
        self.bridge = bridge_mod.Bridge("127.0.0.1", 0)
        self.calls = []
        self.answer = ("True", "готово")
        self.bridge.on_tool_call = self._on_tool_call
        self.server = await websockets.serve(self.bridge._handler, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        self._env.stop()

    async def _on_tool_call(self, name, args):
        self.calls.append((name, args))
        return self.answer

    async def _connect(self, role=""):
        headers = {"X-Kara-Token": self.TOKEN}
        if role:
            headers[bridge_mod.ROLE_HEADER] = role
        return await websockets.connect(
            "ws://127.0.0.1:%d" % self.port, additional_headers=headers
        )

    async def _tool_call(self, ws, name="browser", args=None, call_id="c1"):
        await ws.send(
            json.dumps(
                {
                    "type": "tool_call",
                    "id": call_id,
                    "name": name,
                    "args": args or {"action": "list"},
                }
            )
        )
        return json.loads(await asyncio.wait_for(ws.recv(), 5))

    async def test_script_is_not_counted_as_window(self):
        """Сценарий не должен выглядеть как открытое окно."""
        async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
            await asyncio.sleep(0.1)
            self.assertFalse(self.bridge.has_clients(), "сценарий — не окно")
            self.assertEqual(len(self.bridge._tool_clients), 1)
            await ws.send(json.dumps({"type": "ping"}))
            await asyncio.wait_for(ws.recv(), 5)

    async def test_call_reaches_core_and_returns_result(self):
        async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
            answer = await self._tool_call(ws, "browser", {"action": "list"})
        self.assertEqual(self.calls, [("browser", {"action": "list"})])
        self.assertEqual(answer["type"], "tool_result")
        self.assertEqual(answer["id"], "c1")
        self.assertEqual(answer["text"], "готово")

    async def test_call_does_not_go_through_on_message(self):
        """Вызов инструмента не должен попадать в обработчик окна."""
        seen = []

        async def on_message(payload):
            seen.append(payload)

        self.bridge.on_message = on_message
        async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
            await self._tool_call(ws)
        self.assertEqual(seen, [])

    async def test_result_does_not_reach_window(self):
        """Результат сценария не должен уходить окну."""
        async with await self._connect() as window:
            async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
                await self._tool_call(ws)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(window.recv(), 0.5)

    async def test_refusal_is_reported_as_text(self):
        self.answer = ("", "из сценария нельзя")
        async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
            answer = await self._tool_call(ws, "run_command")
        self.assertEqual(answer["text"], "из сценария нельзя")

    async def test_no_handler_gives_honest_answer(self):
        self.bridge.on_tool_call = None
        async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
            answer = await self._tool_call(ws)
        self.assertIn("недоступен", answer["text"])

    async def test_failing_handler_does_not_break_bridge(self):
        async def boom(name, args):
            raise RuntimeError("внутренняя беда")

        self.bridge.on_tool_call = boom
        async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
            answer = await self._tool_call(ws)
            # Мост жив: следующий вызов тоже получает ответ.
            await ws.send(json.dumps({"type": "ping"}))
            await asyncio.wait_for(ws.recv(), 5)
        self.assertIn("не сработал", answer["text"])

    async def test_budget_is_per_connection(self):
        with mock.patch.object(bridge_mod, "TOOL_CALLS_PER_CONNECTION", 2):
            async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
                await self._tool_call(ws, call_id="1")
                await self._tool_call(ws, call_id="2")
                third = await self._tool_call(ws, call_id="3")
        self.assertIn("потолок", third["text"])
        self.assertEqual(len(self.calls), 2, "сверх потолка инструмент не зовётся")

    async def test_budget_is_forgotten_after_disconnect(self):
        with mock.patch.object(bridge_mod, "TOOL_CALLS_PER_CONNECTION", 1):
            async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
                await self._tool_call(ws, call_id="1")
            await asyncio.sleep(0.1)
            self.assertEqual(self.bridge._tool_calls, {}, "счётчик не должен течь")

    async def test_unknown_message_type_does_not_break_bridge(self):
        async with await self._connect(bridge_mod.ROLE_SCRIPT) as ws:
            await ws.send(json.dumps({"type": "неизвестное"}))
            await ws.send(json.dumps({"type": "ping"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
        self.assertEqual(answer["type"], "pong")


# --------------------------------------------------------------------------
# 2. Клиент kara_tools: скрипт зовёт инструменты как функции
# --------------------------------------------------------------------------


class KaraToolsClientTests(KaraTestCase, unittest.TestCase):
    """Клиент моста: вызов, ошибка, отсутствие токена, список разрешённого."""

    def setUp(self):
        super().setUp()
        self.answers = {}
        self.server = BridgeServer(self._on_tool_call).start()
        self.addCleanup(self.server.stop)

    async def _on_tool_call(self, name, args):
        if name == "_list_tools":
            return True, json.dumps({"browser": ["list", "open"]})
        return True, self.answers.get(name, "ответ инструмента")

    def _client(self):
        return client_mod.Client(
            port=self.server.port, token=self.server.bridge.token
        )

    def test_call_returns_tool_text(self):
        client = self._client()
        self.addCleanup(client.close)
        self.assertEqual(client.call("browser", action="list"), "ответ инструмента")

    def test_call_passes_action_and_args(self):
        seen = []

        async def spy(name, args):
            seen.append((name, args))
            return True, "ок"

        self.server.bridge.on_tool_call = spy
        client = self._client()
        self.addCleanup(client.close)
        client.call("browser", action="open", url="https://example.com")
        self.assertEqual(
            seen, [("browser", {"action": "open", "url": "https://example.com"})]
        )

    def test_refusal_raises_so_script_can_catch_it(self):
        """Отказ ядра — исключение, а не тихий пустой ответ."""
        async def refuse(name, args):
            return "", "из сценария нельзя"

        self.server.bridge.on_tool_call = refuse
        client = self._client()
        self.addCleanup(client.close)
        with self.assertRaises(client_mod.KaraToolsError) as caught:
            client.call("run_command", command="dir")
        self.assertIn("нельзя", str(caught.exception))

    def test_tools_lists_allowed_actions(self):
        client = self._client()
        self.addCleanup(client.close)
        allowed = client.tools()
        self.assertEqual(allowed["browser"], ["list", "open"])

    def test_without_token_refuses_before_connecting(self):
        client = client_mod.Client(port=self.server.port, token="")
        with self.assertRaises(client_mod.KaraToolsError):
            client.call("browser", action="list")

    def test_env_endpoint_is_used(self):
        """Ядро передаёт адрес и токен переменными окружения."""
        with mock.patch.dict(
            os.environ,
            {
                "KARA_BRIDGE_PORT": str(self.server.port),
                "KARA_BRIDGE_TOKEN": self.server.bridge.token,
            },
        ):
            client = client_mod.Client()
            self.addCleanup(client.close)
            self.assertEqual(client.call("browser", action="list"), "ответ инструмента")

    def test_module_level_tools_lists_actions(self):
        """Сценарий может спросить у ядра, что ему разрешено, до первого вызова."""
        with mock.patch.dict(
            os.environ,
            {
                "KARA_BRIDGE_PORT": str(self.server.port),
                "KARA_BRIDGE_TOKEN": self.server.bridge.token,
            },
        ):
            self.addCleanup(setattr, client_mod, "_CLIENT", None)
            allowed = client_mod.tools()
        self.assertEqual(allowed["browser"], ["list", "open"])

    def test_close_is_safe_twice(self):
        client = self._client()
        client.call("browser", action="list")
        client.close()
        client.close()  # повторное закрытие не должно падать


# --------------------------------------------------------------------------
# 3. Инструмент run_script: регистрация, границы, исполнение
# --------------------------------------------------------------------------


class RunScriptRegistrationTests(KaraTestCase, unittest.TestCase):
    """run_script описан так, чтобы модель понимала, зачем он, и не злоупотребляла."""

    def setUp(self):
        super().setUp()
        # Свой реестр: глобальный мог быть заморожен другим тестом.
        self.registry = registry_mod.Registry()
        patcher = mock.patch.object(script_mod, "REGISTRY", self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_registers_with_confirm_and_sandbox_mode(self):
        script_mod.register_script()
        spec = self.registry.get("run_script")
        self.assertIsNotNone(spec)
        self.assertTrue(spec.requires_confirm, "чужой код — всегда с подтверждением")
        self.assertEqual(spec.mode, registry_mod.MODE_SANDBOX)

    def test_second_registration_is_noop(self):
        script_mod.register_script()
        script_mod.register_script()
        self.assertEqual(self.registry.names().count("run_script"), 1)

    def test_description_explains_batch_purpose(self):
        script_mod.register_script()
        text = self.registry.get("run_script").description
        self.assertIn("print()", text)
        self.assertIn("мост", text)
        self.assertIn("browser", text)

    def test_confirm_text_shows_code_head(self):
        """Человек должен видеть, ЧТО именно разрешает, а не только «сценарий»."""
        from core.tools.dispatch import _confirm_text

        script_mod.register_script()
        spec = self.registry.get("run_script")
        text = _confirm_text(
            spec, {"script": "import kara_tools\nprint(kara_tools.call('browser'))"}
        )
        self.assertIn("import kara_tools", text)
        self.assertIn("print", text)

    def test_client_module_is_shipped_next_to_script(self):
        """Клиент лежит рядом с инструментом — его копируют в папку сценария."""
        path = script_mod.Path(script_mod.__file__).with_name(script_mod.CLIENT_NAME)
        self.assertTrue(path.exists(), "kara_tools.py должен лежать рядом с script.py")
        self.assertIn("def call", path.read_text(encoding="utf-8"))


class RunScriptExecutionTests(KaraTestCase, unittest.TestCase):
    """Сценарий исполняется отдельным процессом; в модель уходит только stdout."""

    def setUp(self):
        super().setUp()
        self.registry = registry_mod.Registry()
        patcher = mock.patch.object(script_mod, "REGISTRY", self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)
        script_mod.register_script()

    def _run(self, script, timeout=60, cancelled=False):
        spec = self.registry.get("run_script")
        ctx = FakeCtx(self.tmp, cancelled=cancelled)
        return spec.handler({"script": script, "timeout": timeout}, ctx)

    def test_prints_only_its_own_output(self):
        result = self._run("print('итог: 3 ссылки')")
        self.assertIn("итог: 3 ссылки", result)

    def test_script_runs_as_main(self):
        """Сценарий выполняется как главный модуль: так его и писал человек."""
        result = self._run("print('имя:', __name__)")
        self.assertIn("__main__", result)

    def test_client_importable_when_python_ignores_pythonpath(self):
        """Живой случай 28.11.2026 (нашла Кара): у поставленного Python рядом
        лежит ``._pth``, интерпретатор идёт в изолированном режиме и PYTHONPATH
        ИГНОРИРУЕТ — сценарий падал с «модуль kara_tools не найден», хотя файл
        был скопирован рядом. Проверяем ровно это: запуск с ``-I`` (полная
        изоляция) обязан найти клиента. Метка латинская: в ``-I`` игнорируются и
        переменные кодировки, а суть проверки — импорт, не кодировка.
        """
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        folder = Path(tempfile.mkdtemp(prefix="kara_script_import_"))
        self.addCleanup(shutil.rmtree, folder, True)
        wrapper = script_mod._prepare(
            folder, "import kara_tools\nprint('client-ok', kara_tools.ROLE_SCRIPT)"
        )
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [sys.executable, "-I", str(wrapper)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("client-ok script", proc.stdout)

    def test_empty_script_is_refused(self):
        from core.tools.registry import ToolError

        with self.assertRaises(ToolError):
            self._run("   ")

    def test_huge_script_is_refused(self):
        from core.tools.registry import ToolError

        with self.assertRaises(ToolError):
            self._run("print(1)\n" * 5000)

    def test_cancelled_run_does_not_start(self):
        from core.tools.registry import ToolError

        with self.assertRaises(ToolError):
            self._run("print('не должно выполниться')", cancelled=True)

    def test_error_output_is_reported_honestly(self):
        result = self._run("raise ValueError('поломка')")
        self.assertIn("код", result.lower())
        self.assertIn("ValueError", result)

    def test_silent_script_is_told_to_print(self):
        result = self._run("x = 1 + 1")
        self.assertIn("print()", result)

    def test_timeout_is_enforced(self):
        """Долгий сценарий прерывается, а не висит до конца сессии."""
        result = self._run("import time\ntime.sleep(20)\nprint('не дождалась')", timeout=2)
        self.assertIn("не уложился", result)
        self.assertNotIn("не дождалась", result)

    def test_output_is_capped(self):
        result = self._run("print('я' * 20000)")
        self.assertIn("обрезано", result)
        self.assertLessEqual(len(result), 5000)

    def test_temp_dir_is_cleaned_up(self):
        import glob

        before = set(glob.glob(os.path.join(os.environ.get("TEMP", "."), "kara_script_*")))
        self._run("print('раз')")
        after = set(glob.glob(os.path.join(os.environ.get("TEMP", "."), "kara_script_*")))
        self.assertEqual(before, after, "временная папка сценария должна исчезнуть")


class ScriptCallsBridgeTests(KaraTestCase, unittest.TestCase):
    """Сквозная проверка: сценарий в отдельном процессе зовёт настоящий мост."""

    def setUp(self):
        super().setUp()
        self.registry = registry_mod.Registry()
        patcher = mock.patch.object(script_mod, "REGISTRY", self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)
        script_mod.register_script()

        async def on_tool_call(name, args):
            if name == "browser":
                return True, "нашла 3 ссылки: раз, два, три"
            return "", "нельзя"

        self.server = BridgeServer(on_tool_call).start()
        self.addCleanup(self.server.stop)
        script_mod.configure(self.server.port, self.server.bridge.token)

    def _run(self, script):
        spec = self.registry.get("run_script")
        return spec.handler({"script": script, "timeout": 60}, FakeCtx(self.tmp))

    def test_script_calls_tool_through_bridge(self):
        result = self._run(
            "import kara_tools\n"
            "print(kara_tools.call('browser', action='list'))\n"
        )
        self.assertIn("нашла 3 ссылки", result)

    def test_script_gets_refusal_as_exception(self):
        result = self._run(
            "import kara_tools\n"
            "try:\n"
            "    kara_tools.call('run_command', command='dir')\n"
            "except kara_tools.KaraToolsError as exc:\n"
            "    print('отказ:', exc)\n"
        )
        self.assertIn("отказ", result)
        self.assertIn("нельзя", result)


# --------------------------------------------------------------------------
# 4. Политика ядра: сценарию доступны только читающие действия
# --------------------------------------------------------------------------


class ScriptPolicyTests(KaraTestCase, unittest.TestCase):
    """Ядро решает, что можно сценарию; клиент обойти это не может."""

    def _kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        self.calls = []

        def run_tool(name, args):
            self.calls.append((name, args))
            return "сделано"

        kara.run_tool = run_tool
        return kara

    def _call(self, kara, name, args=None):
        return asyncio.run(kara.handle_tool_call(name, args or {}))

    def test_list_tools_returns_allowed_actions(self):
        ok, text = self._call(self._kara(), "_list_tools")
        self.assertTrue(ok)
        allowed = json.loads(text)
        self.assertIn("browser", allowed)
        self.assertIn("list", allowed["browser"])

    def test_read_action_is_allowed(self):
        kara = self._kara()
        ok, text = self._call(kara, "browser", {"action": "list"})
        self.assertTrue(ok)
        self.assertEqual(text, "сделано")
        self.assertEqual(self.calls, [("browser", {"action": "list"})])

    def test_write_action_is_refused(self):
        """submit меняет данные на сайте — сценарию нельзя."""
        kara = self._kara()
        ok, text = self._call(kara, "browser", {"action": "submit"})
        self.assertFalse(ok)
        self.assertIn("submit", text)
        self.assertEqual(self.calls, [], "инструмент не должен вызываться")

    def test_unknown_tool_is_refused(self):
        kara = self._kara()
        ok, text = self._call(kara, "run_command", {"command": "dir"})
        self.assertFalse(ok)
        self.assertIn("browser", text)
        self.assertEqual(self.calls, [])

    # --- чтение файлов и памяти (просьба владельца 28.11.2026) --------------

    def test_file_read_is_allowed(self):
        """Читающие файловые инструменты сценарию можно."""
        for name, args in (
            ("read_file", {"path": "заметки.txt"}),
            ("list_dir", {"path": "."}),
            ("find_files", {"name": "*.pdf"}),
        ):
            with self.subTest(name=name):
                kara = self._kara()
                ok, text = self._call(kara, name, args)
                self.assertTrue(ok, text)
                self.assertEqual(self.calls, [(name, args)])

    def test_file_write_is_refused(self):
        """А запись файла — нельзя: сценарий только читает."""
        kara = self._kara()
        ok, text = self._call(kara, "write_file", {"path": "x.txt", "content": "нет"})
        self.assertFalse(ok)
        self.assertIn("read_file", text)
        self.assertEqual(self.calls, [], "запись не должна вызываться")

    def test_memory_recall_is_allowed(self):
        kara = self._kara()
        ok, text = self._call(kara, "remember", {"action": "recall", "text": "танки"})
        self.assertTrue(ok, text)
        self.assertEqual(self.calls, [("remember", {"action": "recall", "text": "танки"})])

    def test_memory_write_is_refused(self):
        for action in ("add", "replace", "forget"):
            with self.subTest(action=action):
                kara = self._kara()
                ok, text = self._call(kara, "remember", {"action": action, "text": "факт"})
                self.assertFalse(ok)
                self.assertIn(action, text)
                self.assertEqual(self.calls, [], "память нельзя менять из сценария")

    def test_list_tools_names_files_and_memory(self):
        ok, text = self._call(self._kara(), "_list_tools")
        allowed = json.loads(text)
        self.assertEqual(sorted(allowed["remember"]), ["list", "recall"])
        for name in ("read_file", "list_dir", "find_files"):
            self.assertIn(name, allowed)
            self.assertEqual(allowed[name], [], "у читающих инструментов действий нет")

    def test_documents_and_office_are_allowed(self):
        """Сценарий собирает отчёт целиком: документы и таблицы ему доступны.

        Просьба владельца 30.11.2026: «прочитать лист → посчитать → собрать
        отчёт → оформить → сохранить» одним сценарием вместо десяти витков.
        """
        for name, args in (
            ("read_document", {"name": "отчёт.docx"}),
            ("create_document", {"file_name": "отчёт.docx", "content": "текст"}),
            ("edit_document", {"name": "отчёт.docx", "append": "абзац"}),
            ("format_document", {"name": "отчёт.docx", "format": {"font": "Times"}}),
            ("excel", {"action": "read", "name": "смета.xlsx"}),
            ("excel", {"action": "write", "name": "смета.xlsx", "cells": {"A1": 1}}),
            ("office", {"action": "recalculate", "name": "смета.xlsx"}),
            ("office", {"action": "to_pdf", "name": "отчёт.docx"}),
        ):
            with self.subTest(name=name, action=args.get("action")):
                kara = self._kara()
                ok, text = self._call(kara, name, args)
                self.assertTrue(ok, text)
                self.assertEqual(self.calls, [(name, args)])

    def test_office_download_is_refused(self):
        """Сценарий не должен тянуть 300 МБ офисного движка втихую."""
        kara = self._kara()
        ok, text = self._call(kara, "office", {"action": "download"})
        self.assertFalse(ok)
        self.assertIn("download", text)
        self.assertEqual(self.calls, [], "скачивание из сценария запрещено")

    def test_actions_policy_has_no_destructive_entries(self):
        """Политика не должна незаметно расшириться до пишущих действий."""
        forbidden = {
            "submit", "click", "click_text", "screenshot",
            "type",  # ввод текста в поле — тоже запись
            "add", "replace", "forget",  # запись и удаление в памяти
        }
        for name, actions in main_mod.Kara.SCRIPT_TOOL_ACTIONS.items():
            for action in actions:
                self.assertNotIn(
                    action,
                    forbidden,
                    "%s:%s — пишущее действие в политике сценариев" % (name, action),
                )


if __name__ == "__main__":
    unittest.main()
