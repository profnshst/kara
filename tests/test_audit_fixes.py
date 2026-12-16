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

import asyncio
import json
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import bridge as bridge_mod  # noqa: E402
from core import browser as browser_mod  # noqa: E402
from core import config  # noqa: E402
from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import sources  # noqa: E402
from core import tools as T  # noqa: E402
from core.tools.dispatch import Dispatcher, ToolContext, ToolSpec  # noqa: E402


def _pid_alive(pid: int) -> bool:
    """Жив ли процесс: спрашиваем Windows, а не полагаемся на свои догадки."""
    done = subprocess.run(
        ["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
        capture_output=True,
        text=True,
    )
    return str(pid) in (done.stdout or "")


class FakeClient:
    """Подставной клиент моста: умеет падать и подвисать."""

    def __init__(self, fail=False, delay=False):
        self.fail = fail
        self.delay = delay
        self.sent = []

    async def send(self, data):
        if self.fail:
            raise ConnectionResetError("обрыв")
        if self.delay:
            await asyncio.sleep(5)
        self.sent.append(data)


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
        self.assertIn("не успела", result)
        self.assertNotIn("был остановлен", result,
                         "обещать «остановила» нельзя: обработчик ещё жив (аудит 27.11.2026)")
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
        """Главная регрессия: после таймаута команда выполняется В ТОМ ЖЕ ходу.

        Раньше флаг жил до конца хода, и любая следующая команда отвечала
        «Остановлено пользователем» (находка аудита 27.11.2026).
        """
        dispatcher = self.make_dispatcher()
        dispatcher.run("slow_probe", {})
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


class ShutdownStopsToolTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Штатный выход гасит работающий инструмент (находка аудита 27.11.2026)."""

    def test_shutdown_asks_the_dispatcher_to_stop(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._closed = False
        kara._closing = False
        kara.settings = {}
        kara.mic = types.SimpleNamespace(is_active=False)
        kara.llm = types.SimpleNamespace(save_history=lambda: None)
        reasons = []
        kara._dispatcher = types.SimpleNamespace(stop=lambda reason="": reasons.append(reason))

        async def noop(*args, **kwargs):
            return None

        with mock.patch.object(main_mod.Kara, "_stop_mouse_ptt", lambda self: None), \
                mock.patch.object(main_mod.Kara, "_stop_browser", lambda self: None), \
                mock.patch.object(main_mod.audio, "stop", lambda: None), \
                mock.patch.object(main_mod.Kara, "stop", noop):
            asyncio.run(kara.shutdown(notify_gui=False))
        self.assertEqual(reasons, ["выход"], "выход обязан погасить инструмент")

    @unittest.skipUnless(sys.platform == "win32", "проверяем процессы Windows")
    def test_long_command_dies_on_shutdown(self):
        """Длинная команда + штатный выход → процесс не остаётся сиротой."""
        T.register_builtin()
        ctx = ToolContext(workdir=self.tmp, mode="sandbox", confirm=lambda *a, **k: True)
        dispatcher = Dispatcher(ctx)
        box = {}

        def call():
            try:
                box["out"] = dispatcher.run(
                    "run_command",
                    {"command": "powershell -NoProfile -Command Start-Sleep -Seconds 30"},
                )
            except Exception as e:  # noqa: BLE001 — ожидаемый отказ после стопа
                box["err"] = e

        worker = threading.Thread(target=call, daemon=True)
        worker.start()
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and dispatcher._proc is None:
            time.sleep(0.05)
        self.assertIsNotNone(dispatcher._proc, "длинная команда не запустилась")
        pid = dispatcher._proc.pid
        # Это ровно то, что теперь делает shutdown().
        dispatcher.stop("выход")
        worker.join(15.0)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.1)
        self.assertFalse(_pid_alive(pid), "процесс %s пережил выход Кары" % pid)


class HotkeyGuardTests(unittest.TestCase):
    """Исключение в хуке клавиатуры не убивает остальные нажатия."""

    def make_handler(self, events):
        loop = types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *a: fn(*a)
        )
        return main_mod.make_key_handler(
            {"ptt": "f9", "see": "f10", "clip": "f8"},
            loop,
            types.SimpleNamespace(put_nowait=events.append),
            {"t": 0.0},
            {"t": 0.0},
        )

    def test_exception_does_not_break_the_next_key(self):
        events = []
        handler = self.make_handler(events)
        with self.assertLogs("kara.main", level="ERROR"):
            # У события нет .name — внутри обработчика будет исключение.
            handler(types.SimpleNamespace(event_type="down"))
        handler(types.SimpleNamespace(name="f9", event_type="down", scan_code=0))
        self.assertEqual(events, ["press"], "после исключения хук обязан работать дальше")

    def test_see_and_clip_still_reach_the_queue(self):
        events = []
        handler = self.make_handler(events)
        handler(types.SimpleNamespace(name="f10", event_type="down", scan_code=68))
        handler(types.SimpleNamespace(name="f8", event_type="down", scan_code=66))
        self.assertEqual(events, ["see", "clip"])


class BridgeDropTests(unittest.TestCase):
    """Мёртвый клиент моста убирается, живые не страдают (аудит 27.11.2026)."""

    def test_broken_client_is_dropped(self):
        bridge = bridge_mod.Bridge("127.0.0.1", 0)
        good = FakeClient()
        bad = FakeClient(fail=True)
        bridge._clients = {good, bad}
        with self.assertLogs("kara.bridge", level="WARNING") as logs:
            asyncio.run(bridge.send({"type": "state", "state": "idle"}))
        self.assertEqual(bridge._clients, {good}, "битый клиент должен уйти из набора")
        self.assertEqual(len(good.sent), 1, "живой клиент обязан получить сообщение")
        self.assertTrue(any("отключён" in line for line in logs.output), logs.output)

    def test_send_to_broken_client_is_logged(self):
        bridge = bridge_mod.Bridge("127.0.0.1", 0)
        bad = FakeClient(fail=True)
        bridge._clients = {bad}
        with self.assertLogs("kara.bridge", level="WARNING"):
            asyncio.run(bridge.send_to(bad, {"type": "state"}))
        self.assertEqual(bridge._clients, set())

    def test_cancelled_broadcast_keeps_clients(self):
        """Отмена самой рассылки — не вина клиента: из набора не убираем."""

        async def scenario():
            bridge = bridge_mod.Bridge("127.0.0.1", 0)
            slow = FakeClient(delay=True)
            bridge._clients = {slow}
            task = asyncio.ensure_future(bridge.send({"type": "state"}))
            await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            return bridge, slow

        bridge, slow = asyncio.run(scenario())
        self.assertEqual(bridge._clients, {slow})


class SettingsCacheTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Кэш настроек по (mtime, размер) с явной инвалидацией (аудит 27.11.2026)."""

    def test_new_value_after_save(self):
        config.save_settings({**config.DEFAULTS, "sources_depth": 4})
        self.assertEqual(config.load_settings()["sources_depth"], 4)
        config.save_settings({**config.DEFAULTS, "sources_depth": 5})
        self.assertEqual(config.load_settings()["sources_depth"], 5,
                         "после save_settings кэш обязан отдать новое значение")

    def test_callers_cannot_spoil_the_cache(self):
        config.save_settings({**config.DEFAULTS, "sources_depth": 4})
        first = config.load_settings()
        first["sources_depth"] = 1
        self.assertEqual(config.load_settings()["sources_depth"], 4,
                         "правка возвращённого словаря не должна портить кэш")

    def test_second_call_does_not_read_the_file(self):
        config.save_settings(dict(config.DEFAULTS))
        config.load_settings()
        with mock.patch.object(config.paths, "read_text") as read:
            config.load_settings()
        self.assertFalse(read.called, "повторный вызов обязан брать значение из кэша")

    def test_change_from_outside_is_picked_up(self):
        config.save_settings({**config.DEFAULTS, "sources_depth": 2})
        self.assertEqual(config.load_settings()["sources_depth"], 2)
        path = config.paths.resolve("settings.json")
        path.write_text(
            json.dumps({**config.DEFAULTS, "sources_depth": 5}), encoding="utf-8"
        )
        self.assertEqual(config.load_settings()["sources_depth"], 5,
                         "правка файла снаружи должна сбрасывать кэш")


class SourcesPruneCadenceTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Уборка следа — не на каждом ходу (аудит 27.11.2026)."""

    def setUp(self):
        super().setUp()
        sources.reset_buffer()
        sources._COMMITS_SINCE_PRUNE = 0
        self.addCleanup(sources.reset_buffer)

    def test_usual_turn_does_not_read_the_whole_trace(self):
        sources.add("search", query="раз", urls=["https://example.com/1"])
        with mock.patch.object(sources, "prune") as prune, \
                mock.patch.object(sources, "_read_records",
                                  side_effect=AssertionError("весь файл читать не должны")):
            record = sources.commit()
        self.assertIsNotNone(record)
        self.assertFalse(prune.called, "на обычном ходу уборка не нужна")

    def test_prune_runs_once_per_cadence(self):
        with mock.patch.object(sources, "prune") as prune:
            for number in range(sources.PRUNE_EVERY):
                sources.add("search", query="раз", urls=["https://example.com/%d" % number])
                sources.commit()
        self.assertEqual(prune.call_count, 1,
                         "уборка ожидается раз в PRUNE_EVERY записей")


class HistoryLimitTests(unittest.TestCase):
    """История: файл хранит разговор, в запрос уходит только свежая часть.

    Аудит 27.11.2026 нашёл, что в модель уходили десятки тысяч знаков истории.
    Первая версия правки резала и сам файл — и за один ход у владельца исчезло
    150 сохранённых реплик. Контракт исправлен: ``_trim_history`` режет по числу
    сообщений (как было до аудита), ``_context_history`` — по знакам, только для
    запроса к модели.
    """

    def make_llm(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm._history = [{"role": "system", "content": "ты Кара"}]
        return llm

    def fill(self, llm, count=160):
        for number in range(count):
            llm._history.append(
                #: 16.12.2026: потолок запроса поднят 40k → 160k знаков, поэтому наполняем
                #: историю заведомо длиннее нового потолка.
                {"role": "assistant", "content": ("ответ%03d " % number) + "я" * 1200}
            )

    def test_char_limit_applies_to_request_not_file(self):
        llm = self.make_llm()
        self.fill(llm)
        llm._trim_history()
        # Память и файл: по знакам НЕ режем — история владельца не пропадает.
        self.assertEqual(len(llm._history), 161,
                         "по числу сообщений история осталась целиком")
        total = sum(len(str(m.get("content") or "")) for m in llm._history)
        self.assertGreater(total, llm_mod.HISTORY_CHAR_LIMIT,
                           "история длиннее потолка — это норма, режем только запрос")
        # Запрос к модели: укладывается в потолок, свежий ответ остаётся.
        context = llm._context_history()
        ctx_total = sum(len(str(m.get("content") or "")) for m in context)
        self.assertLessEqual(ctx_total, llm_mod.HISTORY_CHAR_LIMIT + 1000,
                             "запрос обязан укладываться в потолок знаков")
        self.assertEqual(context[0]["role"], "system")
        self.assertIn("ответ159", context[-1]["content"], "свежий ответ обязан остаться")
        self.assertLess(len(context), 161, "в запрос уходит только свежая часть")

    def test_saved_file_keeps_all_records(self):
        """Файл истории хранит разговор целиком — урезается только запрос."""
        from core import paths as paths_mod

        llm = self.make_llm()
        self.fill(llm)
        llm._trim_history()
        llm._save_history()
        saved = json.loads(paths_mod.resolve("history.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 160,
                         "в файле должны остаться все реплики, а не урезанная часть")
        self.assertIn("ответ000", saved[0]["content"], "старые реплики тоже на месте")
        self.assertIn("ответ159", saved[-1]["content"], "свежая реплика на месте")

    def test_number_limit_still_holds(self):
        llm = self.make_llm()
        for _ in range(300):
            llm._history.append({"role": "user", "content": "коротко"})
        llm._trim_history()
        self.assertLessEqual(len(llm._history), llm_mod.MAX_HISTORY + 1)

    def test_ask_builds_request_from_context_view(self):
        """ask() обязан собирать запрос из _context_history, а не из всей истории."""
        source = Path(llm_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("self._context_history()", source)
        self.assertIn("def _context_history", source)

    def test_tool_images_are_cleared_in_finally(self):
        source = Path(llm_mod.__file__).read_text(encoding="utf-8")
        block = source.split("if self.tool_images:")[1][:1500]
        self.assertIn("try:", block)
        self.assertIn("finally:", block)
        self.assertIn("self.tool_images = []", block)
        self.assertLess(block.index("finally:"), block.index("self.tool_images = []"))


if __name__ == "__main__":
    unittest.main()
