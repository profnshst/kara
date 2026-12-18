"""Тесты трея из шести пунктов и окна «Настройки…» с вкладками.

Герметично: каталог данных временный (tests/_kara_testbase.py), трей собирается
на фейковой иконке, окно — на настоящем tkinter, но без входа в главный цикл
(как в scripts/check_dialogs.ps1). Если в сборке нет tkinter — тесты окна
пропускаются, а не падают.
"""

import asyncio
import json
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import config, paths, settings_ui, tray  # noqa: E402

#: Шесть подписей трея, ровно в этом порядке.
TRAY_LABELS = ["Стоп!", None, "Диалог с Карой…", "Настройки…", "О программе…", "Выход"]
#: Подписи, которые обязаны были переехать в окно настроек.
MOVED_LABELS = (
    "Очистить историю",
    "Автозапуск",
    "API-ключ…",
    "Настройка…",
    "Голос: узнавать хозяина",
    "Голос: реагировать только на хозяина",
    "Голос: кто записан…",
    "Голос: забыть профиль…",
    "Фоновые задачи…",
    "Субагенты…",
    "Папка плагинов…",
    "Разрешить выход из папки",
    "Журнал действий…",
    "Журнал проблем…",
    "Что Кара помнит…",
    "Очистить память",
    "Доступ Кары",
)


class ImmediateThread:
    """Поток, который выполняется сразу: тесты не ждут планировщик."""

    def __init__(self, target=None, daemon=None, **kwargs):
        self._target = target

    def start(self):
        if self._target is not None:
            self._target()


class FakeBridge:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)

    def notes(self):
        return [item.get("text", "") for item in self.sent if item.get("type") == "chat_note"]

    def blocks(self):
        return [item for item in self.sent if item.get("type") == "chat_show"]


class FakeLlm:
    def __init__(self):
        self.cleared = 0

    def clear_history(self):
        self.cleared += 1


class FakeVoice:
    """Заглушка VoiceId: пороги и профили без модели."""

    def __init__(self):
        self._low, self._high = 0.45, 0.60
        self._profiles = []
        self.forgotten = []

    def thresholds(self):
        return (self._low, self._high)

    def set_thresholds(self, low, high):
        if not float(low) < float(high):
            raise RuntimeError("Пороги должны идти по возрастанию.")
        self._low, self._high = float(low), float(high)

    def profiles(self):
        return [dict(item) for item in self._profiles]

    def forget(self, name):
        self.forgotten.append(name)
        self._profiles = [item for item in self._profiles if item["name"] != name]
        return "Забыла голос: %s" % name


class FakeKara:
    def __init__(self):
        self.bridge = FakeBridge()
        self.llm = FakeLlm()
        self.settings = dict(config.DEFAULTS)
        self._events = None
        self._dispatcher = None
        self.voice = FakeVoice()
        self.applied = 0
        self.journal_shown = 0

    def voice_id_instance(self):
        return self.voice

    def apply_voice_settings(self, settings=None):
        """Как настоящее ядро: переносит пороги в объект голоса."""
        self.applied += 1
        values = settings if isinstance(settings, dict) else self.settings
        self.voice.set_thresholds(
            values.get("voice_threshold_low", 0.45),
            values.get("voice_threshold_high", 0.60),
        )

    def show_journal(self):
        self.journal_shown += 1


class SettingsUiTestCase(_kara_testbase.KaraTestCase):
    def setUp(self):
        super().setUp()
        icon_dir = self.project / "assets" / "icon"
        icon_dir.mkdir(parents=True, exist_ok=True)
        import shutil

        shutil.copy2(
            _kara_testbase.PROJECT_ROOT / "assets" / "icon" / "tray_icon.png",
            icon_dir / "tray_icon.png",
        )

    def make_kara(self) -> FakeKara:
        return FakeKara()

    def build_tray(self, kara=None, loop=None):
        """Собирает меню трея на фейковой иконке: возвращает (menu, kara)."""
        import pystray

        kara = kara if kara is not None else self.make_kara()
        kara._events = asyncio.Queue()
        captured = {}

        class FakeIcon:
            def __init__(self, name, image, title, menu):
                captured["menu"] = menu

            def run(self, setup=None):
                return None

        with mock.patch.object(pystray, "Icon", FakeIcon), mock.patch(
            "threading.Thread", ImmediateThread
        ):
            tray.start_tray(kara, loop)
        self.assertIsNotNone(captured.get("menu"), "меню трея не собрано")
        return captured["menu"], kara


# --- трей -----------------------------------------------------------------


class TrayCompositionTests(SettingsUiTestCase, unittest.IsolatedAsyncioTestCase):
    async def test_exactly_six_items_and_stop_first(self):
        menu, _kara = self.build_tray(loop=asyncio.get_running_loop())
        labels = [str(item.text) for item in menu]
        self.assertEqual(len(labels), 6, "в трее должно быть ровно шесть пунктов: %s" % labels)
        self.assertEqual(labels[0], "Стоп!", "аварийный стоп обязан быть первым")
        self.assertIn(labels[1], ("Показать", "Скрыть"), "одна строка про окно")
        self.assertEqual(labels[2:], TRAY_LABELS[2:])

    async def test_moved_labels_are_gone_from_tray(self):
        menu, _kara = self.build_tray(loop=asyncio.get_running_loop())
        labels = [str(item.text) for item in menu]
        for gone in MOVED_LABELS:
            self.assertNotIn(gone, labels, "«%s» должен был переехать в настройки" % gone)

    async def test_toggle_label_follows_state(self):
        menu, kara = self.build_tray(loop=asyncio.get_running_loop())
        toggle = [item for item in menu if str(item.text) in ("Показать", "Скрыть")][0]
        before = str(toggle.text)
        toggle(None)
        await asyncio.sleep(0.05)
        self.assertNotEqual(str(toggle.text), before, "подпись не отражает состояние окна")
        self.assertIn({"type": "command", "command": "toggle"}, kara.bridge.sent)
        toggle(None)
        await asyncio.sleep(0.05)
        self.assertEqual(str(toggle.text), before, "подпись должна вернуться")

    async def test_stop_item_calls_emergency_stop(self):
        kara = self.make_kara()
        calls = []

        async def stop():
            calls.append(True)

        kara.do_emergency_stop = stop
        menu, _kara = self.build_tray(kara, loop=asyncio.get_running_loop())
        items = {str(item.text): item for item in menu}
        items["Стоп!"](None)
        await asyncio.sleep(0.05)
        self.assertEqual(calls, [True], "«Стоп!» не запускает аварийный стоп")

    async def test_chat_and_exit_items_work(self):
        menu, kara = self.build_tray(loop=asyncio.get_running_loop())
        items = {str(item.text): item for item in menu}
        items["Диалог с Карой…"](None)
        await asyncio.sleep(0.05)
        self.assertIn({"type": "command", "command": "chat_open"}, kara.bridge.sent)
        items["Выход"](SimpleNamespace(stop=lambda: None))
        await asyncio.sleep(0.05)
        self.assertEqual(kara._events.get_nowait(), "quit")

    async def test_settings_item_opens_window(self):
        opened = []
        menu, _kara = self.build_tray(loop=asyncio.get_running_loop())
        items = {str(item.text): item for item in menu}
        with mock.patch.object(
            settings_ui, "open_settings_window", lambda kara, loop: opened.append(True)
        ), mock.patch("threading.Thread", ImmediateThread):
            items["Настройки…"](None)
        self.assertEqual(opened, [True], "пункт «Настройки…» не открывает окно")

    async def test_about_item_shows_about(self):
        shown = []
        menu, _kara = self.build_tray(loop=asyncio.get_running_loop())
        items = {str(item.text): item for item in menu}
        with mock.patch.object(tray, "show_about", lambda s=None: shown.append(s)), mock.patch(
            "threading.Thread", ImmediateThread
        ):
            items["О программе…"](None)
        self.assertEqual(len(shown), 1, "«О программе…» ничего не показал")

    def test_tray_stays_thin(self):
        """tray.py — иконка и шесть пунктов; обработчики живут в settings_ui.py."""
        source = Path(tray.__file__).read_text(encoding="utf-8")
        for moved in (
            "def do_show_memory",
            "def do_clear_memory",
            "def do_show_journal",
            "def do_show_tasks",
            "def do_show_subagents",
            "def do_open_plugins",
            "def set_access_mode",
            "def do_toggle_voice",
            "def do_forget_voices",
            "def open_settings(kara, loop) -> None",
        ):
            self.assertNotIn(moved, source, "логика осталась в трее: %s" % moved)
        self.assertIn("settings_ui", source, "трей должен звать окно настроек")


# --- окно -----------------------------------------------------------------


class SettingsWindowTests(SettingsUiTestCase, unittest.TestCase):
    def build_window(self, kara=None):
        """Собирает окно без входа в главный цикл (как check_dialogs.ps1)."""
        import tkinter as tk

        kara = kara if kara is not None else self.make_kara()
        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, None)
        except tk.TclError as e:  # нет дисплея — честно пропускаем
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        self.addCleanup(self._destroy, root)
        return root

    @staticmethod
    def _destroy(root):
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def notebook(self, root):
        for child in root.winfo_children():
            if child.winfo_class() == "TNotebook":
                return child
        self.fail("в окне нет Notebook")

    def test_window_has_all_tabs_in_order(self):
        root = self.build_window()
        notebook = self.notebook(root)
        titles = [notebook.tab(tab, "text") for tab in notebook.tabs()]
        self.assertEqual(titles, [title for title, _ in settings_ui.TABS])
        self.assertEqual(
            titles, ["Общие", "Аватар", "Доступ", "Голос", "Память и журналы", "Задачи и плагины"]
        )

    def test_window_builds_without_bridge_or_llm(self):
        """Окно собирается и на «пустом» ядре (как в scripts/check_dialogs.ps1)."""
        kara = SimpleNamespace(settings=dict(config.DEFAULTS))
        root = self.build_window(kara)
        self.assertIsNotNone(root)

    def test_general_tab_has_key_widgets(self):
        root = self.build_window()
        texts = self.widget_texts(root)
        for expected in ("Голос (удерживать):", "Показать экран:", "Объяснить буфер:",
                         "Диалог (в окне Кары):", "Микрофон мышью:", "Громкость голоса:"):
            self.assertIn(expected, texts, "нет поля «%s»" % expected)
        self.assertIn("Запускать Кару вместе с Windows", texts)
        self.assertIn("API-ключ…", texts)

    def test_avatar_tab_has_controls(self):
        """Вкладка «Аватар»: яркость, бледность, размер и стиль (просьба 18.12.2026)."""
        root = self.build_window()
        texts = self.widget_texts(root)
        for expected in ("Яркость:", "Бледность:", "Размер аватара:",
                         "Андроид-стиль кожи (клавиша G в окне)", "Применить"):
            self.assertIn(expected, texts, "во вкладке «Аватар» нет «%s»" % expected)

    def test_general_tab_has_avatar_autohide_toggle(self):
        """Режим окна виден в «Настройках…», а не только в окне.

        Живая жалоба владельца 17.11.2026: «Кара не исчезает сама когда разговор
        закончен». Причина — ручной режим, сохранённый в окне клавишей M.
        """
        root = self.build_window()
        self.assertIn(
            "Кара исчезает сама, когда разговор закончен",
            self.widget_texts(root),
            "в «Общих» нет галочки режима окна",
        )

    def test_avatar_toggle_flips_the_setting(self):
        kara = self.make_kara()
        root = self.build_window(kara)
        button = self.find_by_text(root, "Кара исчезает сама, когда разговор закончен")
        self.assertIsNotNone(button, "галочка режима окна не найдена")
        self.assertEqual(
            kara.settings["avatar_mode"], "dialog", "по умолчанию Кара уходит сама"
        )
        button.invoke()
        self.assertEqual(kara.settings["avatar_mode"], "manual")
        button.invoke()
        self.assertEqual(kara.settings["avatar_mode"], "dialog")

    def test_access_tab_explains_what_stays_closed(self):
        root = self.build_window()
        texts = self.window_text(root)
        for fragment in ("только чтение", "Разрешить выход из папки", "Закрыты навсегда"):
            self.assertIn(fragment, texts, "нет «%s»" % fragment)

    def test_voice_tab_has_thresholds_and_profiles(self):
        root = self.build_window()
        texts = self.window_text(root)
        for fragment in ("Узнавать хозяина по голосу", "Реагировать только на хозяина",
                         "Порог «чужой»", "Порог «свой»", "Кто записан…", "Забыть профиль…"):
            self.assertIn(fragment, texts, "нет «%s»" % fragment)
        self.assertIn("voice", texts, "нужен путь к каталогу профилей")

    def test_memory_and_tasks_tabs_have_buttons(self):
        root = self.build_window()
        texts = self.widget_texts(root)
        for expected in ("Что Кара помнит…", "Очистить память", "Очистить историю",
                         "Журнал действий…", "Журнал проблем…",
                         "Фоновые задачи…", "Субагенты…", "Папка плагинов…"):
            self.assertIn(expected, texts, "нет кнопки «%s»" % expected)

    def test_window_has_save_and_close(self):
        root = self.build_window()
        texts = self.widget_texts(root)
        self.assertIn("Сохранить", texts)
        self.assertIn("Закрыть", texts)

    # --- обход виджетов ---------------------------------------------------

    def find_by_text(self, widget, text):
        """Виджет по подписи — чтобы нажать галочку в проверке."""
        try:
            if str(widget.cget("text")) == text:
                return widget
        except Exception:  # noqa: BLE001 — у фреймов и ползунков текста нет
            pass
        for child in widget.winfo_children():
            found = self.find_by_text(child, text)
            if found is not None:
                return found
        return None

    def widget_texts(self, widget) -> list:
        """Все подписи виджетов (кнопки, галочки, метки) в окне."""
        found = []
        try:
            text = widget.cget("text")
        except Exception:  # noqa: BLE001 — у фреймов и ползунков текста нет
            text = ""
        if text:
            found.append(str(text))
        for child in widget.winfo_children():
            found.extend(self.widget_texts(child))
        return found

    def window_text(self, root) -> str:
        return "\n".join(self.widget_texts(root))


# --- обработчики ----------------------------------------------------------


class HandlerTests(SettingsUiTestCase, unittest.IsolatedAsyncioTestCase):
    async def test_clear_history_calls_llm(self):
        kara = self.make_kara()
        settings_ui.do_clear_history(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.2)
        self.assertGreaterEqual(kara.llm.cleared, 1)
        self.assertTrue(any("История" in note for note in kara.bridge.notes()))

    async def test_show_memory_sends_block(self):
        kara = self.make_kara()
        with mock.patch("core.memory.facts", lambda: ["Зовут Дмитрий"]):
            settings_ui.do_show_memory(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.1)
        blocks = kara.bridge.blocks()
        self.assertTrue(blocks)
        self.assertIn("Дмитрий", blocks[-1]["text"])

    async def test_show_memory_when_empty(self):
        kara = self.make_kara()
        with mock.patch("core.memory.facts", lambda: []):
            settings_ui.do_show_memory(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.1)
        self.assertIn("Пока ничего важного", kara.bridge.blocks()[-1]["text"])

    async def test_clear_memory_calls_module(self):
        from core import memory

        kara = self.make_kara()
        memory.add("Пользователя зовут Дмитрий")
        called = []
        with mock.patch.object(settings_ui, "ask_yes_no", lambda *a: True), mock.patch(
            "core.memory.clear", lambda: called.append(True)
        ):
            settings_ui.do_clear_memory(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.2)
        self.assertEqual(called, [True])

    async def test_clear_memory_declined_keeps_file(self):
        """Прямой вызов обработчика (без кнопки): «нет» — память не тронута."""
        from core import memory, paths

        kara = self.make_kara()
        memory.add("Пользователя зовут Дмитрий")
        target = paths.resolve("memory.md")
        before = target.read_bytes()
        asked = []
        with mock.patch.object(
            settings_ui, "ask_yes_no", lambda *a: asked.append(a) or False
        ):
            settings_ui.do_clear_memory(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.2)
        self.assertEqual(len(asked), 1, "обработчик не спросил подтверждения")
        self.assertEqual(target.read_bytes(), before, "память стёрта без согласия")
        self.assertEqual(memory.facts(), ["Пользователя зовут Дмитрий"])

    async def test_clear_memory_confirmed_clears(self):
        from core import memory

        kara = self.make_kara()
        memory.add("Пользователя зовут Дмитрий")
        with mock.patch.object(settings_ui, "ask_yes_no", lambda *a: True):
            settings_ui.do_clear_memory(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.3)
        self.assertEqual(memory.facts(), [])
        self.assertTrue(any("очищена" in note for note in kara.bridge.notes()))

    async def test_clear_memory_empty_does_not_ask(self):
        asked = []
        kara = self.make_kara()
        with mock.patch.object(
            settings_ui, "ask_yes_no", lambda *a: asked.append(a) or True
        ):
            settings_ui.do_clear_memory(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.1)
        self.assertEqual(asked, [], "на пустой памяти спрашивать нечего")
        self.assertTrue(any("пуста" in note for note in kara.bridge.notes()))

    async def test_show_problems_reads_file(self):
        kara = self.make_kara()
        (self.data / "problems.md").write_text("# Журнал проблем\nсбой", encoding="utf-8")
        settings_ui.do_show_problems(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.1)
        self.assertIn("сбой", kara.bridge.blocks()[-1]["text"])

    async def test_show_journal_asks_core(self):
        kara = self.make_kara()
        settings_ui.do_show_journal(kara, asyncio.get_running_loop())
        self.assertEqual(kara.journal_shown, 1)

    async def test_access_mode_is_saved_and_reported(self):
        kara = self.make_kara()
        settings_ui.set_access_mode(kara, asyncio.get_running_loop(), "workdir")
        await asyncio.sleep(0.05)
        self.assertEqual(kara.settings["access_mode"], "workdir")
        # Проверяем именно запись на диск: load_settings() тут не годится —
        # apply_settings в config.py не разбирает access_mode (см. отчёт).
        saved = json.loads((self.data / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["access_mode"], "workdir", "режим не записан на диск")
        self.assertTrue(any("Доступ изменён" in note for note in kara.bridge.notes()))

    async def test_no_tool_can_change_access_mode(self):
        """Инвариант: режим меняет только человек, инструмента у модели нет."""
        from core.tools import REGISTRY, register_builtin

        register_builtin()
        names = set(REGISTRY.names())
        self.assertNotIn("set_access_mode", names)
        self.assertNotIn("set_mode", names)
        for name in names:
            self.assertNotIn("access", name, "инструмент %s трогает доступ" % name)

    async def test_toggle_outside_flips_and_updates_dispatcher(self):
        kara = self.make_kara()
        kara._dispatcher = SimpleNamespace(ctx=SimpleNamespace(allow_outside=False))
        settings_ui.do_toggle_outside(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.05)
        self.assertIs(kara.settings["allow_outside_paths"], True)
        self.assertIs(kara._dispatcher.ctx.allow_outside, True)

    async def test_show_tasks_and_subagents(self):
        kara = self.make_kara()
        kara.background_stats_text = lambda: "задач: 2"
        kara.subagent_stats_text = lambda: "субагентов: 1"
        loop = asyncio.get_running_loop()
        settings_ui.do_show_tasks(kara, loop)
        settings_ui.do_show_subagents(kara, loop)
        await asyncio.sleep(0.1)
        texts = " ".join(block["text"] for block in kara.bridge.blocks())
        self.assertIn("задач: 2", texts)
        self.assertIn("субагентов: 1", texts)

    async def test_show_tasks_without_core_helpers(self):
        kara = self.make_kara()
        loop = asyncio.get_running_loop()
        settings_ui.do_show_tasks(kara, loop)
        settings_ui.do_show_subagents(kara, loop)
        await asyncio.sleep(0.1)
        texts = " ".join(block["text"] for block in kara.bridge.blocks())
        self.assertIn("Фоновых задач нет", texts)
        self.assertIn("Субагентов не запускала", texts)

    async def test_open_plugins_opens_folder(self):
        kara = self.make_kara()
        opened = []
        with mock.patch("core.tools.plugins.plugin_dir", lambda: self.tempdir), mock.patch(
            "os.startfile", lambda path: opened.append(path), create=True
        ):
            settings_ui.do_open_plugins(kara, asyncio.get_running_loop())
        self.assertEqual(opened, [str(self.tempdir)])

    async def test_open_plugins_reports_failure(self):
        kara = self.make_kara()
        with mock.patch("core.tools.plugins.plugin_dir", side_effect=OSError("нет папки")):
            settings_ui.do_open_plugins(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.05)
        self.assertTrue(any("плагинов" in note for note in kara.bridge.notes()))

    async def test_handlers_survive_missing_voice_module(self):
        kara = self.make_kara()
        kara.voice_id_instance = lambda: None
        shown = []
        with mock.patch.object(settings_ui, "voice_module", lambda: None), mock.patch.object(
            settings_ui, "message_box", lambda *a: shown.append(a)
        ):
            settings_ui.do_show_voices(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.1)
            self.assertIn("недоступно", kara.bridge.blocks()[-1]["text"])
            settings_ui.do_forget_voices(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.05)
        self.assertTrue(shown, "нужно сообщение, что профили недоступны")


# --- пороги голоса --------------------------------------------------------


class ThresholdTests(SettingsUiTestCase, unittest.TestCase):
    def test_valid_thresholds_are_saved_and_applied(self):
        kara = self.make_kara()
        error = settings_ui.apply_thresholds(kara, 0.35, 0.7)
        self.assertEqual(error, "")
        self.assertEqual(kara.settings["voice_threshold_low"], 0.35)
        self.assertEqual(kara.settings["voice_threshold_high"], 0.7)
        self.assertEqual(config.load_settings()["voice_threshold_low"], 0.35)
        self.assertEqual(kara.voice.thresholds(), (0.35, 0.7))
        self.assertGreaterEqual(kara.applied, 1, "пороги не применены к модулю голоса")

    def test_low_must_be_below_high(self):
        kara = self.make_kara()
        before = dict(kara.settings)
        error = settings_ui.apply_thresholds(kara, 0.8, 0.3)
        self.assertTrue(error, "нужна понятная ошибка")
        self.assertEqual(kara.settings["voice_threshold_low"], before["voice_threshold_low"])
        self.assertEqual(kara.voice.thresholds(), (0.45, 0.60), "пороги не должны меняться")

    def test_equal_thresholds_are_rejected(self):
        kara = self.make_kara()
        self.assertTrue(settings_ui.apply_thresholds(kara, 0.5, 0.5))

    def test_junk_thresholds_are_rejected(self):
        kara = self.make_kara()
        for low, high in (("много", 0.7), (0.3, None), ("", "")):
            with self.subTest(low=low, high=high):
                self.assertTrue(settings_ui.apply_thresholds(kara, low, high))

    def test_out_of_range_is_rejected(self):
        kara = self.make_kara()
        self.assertTrue(settings_ui.apply_thresholds(kara, 0.0, 0.5))
        self.assertTrue(settings_ui.apply_thresholds(kara, 0.5, 1.0))

    def test_defaults_come_from_voice_module(self):
        from core import voice_id

        self.assertEqual(
            settings_ui.voice_threshold_defaults(),
            (voice_id.DEFAULT_LOW, voice_id.DEFAULT_HIGH),
        )
        self.assertEqual(config.DEFAULTS["voice_threshold_low"], voice_id.DEFAULT_LOW)

    def test_save_voice_setting_applies_immediately(self):
        kara = self.make_kara()
        settings_ui.save_voice_setting(kara, "ignore_other_voices", True)
        self.assertIs(kara.settings["ignore_other_voices"], True)
        self.assertIs(config.load_settings()["ignore_other_voices"], True)
        self.assertGreaterEqual(kara.applied, 1)


class AccessFallbackTests(SettingsUiTestCase, unittest.TestCase):
    """Откат режима доступа обязан идти в сторону ограничения (task-32).

    Если в `kara.settings` попал мусор (правка в обход валидации, старый файл,
    чужой код), ядро не должно «поднимать» права до песочницы: человек мог
    выбрать «только чтение», и откат в sandbox — это расширение прав.
    """

    def make_kara_with_mode(self, value):
        from core import main as main_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        kara.settings["access_mode"] = value
        return kara

    def test_garbage_mode_falls_back_to_read(self):
        for junk in ("полный доступ", 42, None, [], "", "sandbox2"):
            with self.subTest(junk=junk):
                kara = self.make_kara_with_mode(junk)
                self.assertEqual(kara._access_mode(), "read", "откат не в сторону ограничения")
                self.assertEqual(kara.settings["access_mode"], "read")

    def test_fallback_is_not_sandbox(self):
        kara = self.make_kara_with_mode("полный доступ")
        self.assertNotEqual(kara._access_mode(), "sandbox", "откат расширил права")

    def test_known_modes_pass_through(self):
        for mode in ("read", "sandbox", "workdir"):
            with self.subTest(mode=mode):
                self.assertEqual(self.make_kara_with_mode(mode)._access_mode(), mode)

    def test_missing_key_falls_back_to_read(self):
        from core import main as main_mod

        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = {}
        self.assertEqual(kara._access_mode(), "read")


class VoiceModeWindowTests(SettingsWindowTests):
    """Режим голоса виден в «Общих» (task-99): три подписи и строка состояния."""

    def voice_combo(self, widget):
        """Находит список режима голоса по его значениям."""
        labels = [label for _mode, label in settings_ui.VOICE_MODE_LABELS]
        try:
            if widget.winfo_class() == "TCombobox":
                values = [str(item) for item in widget.cget("values")]
                if values == labels:
                    return widget
        except Exception:  # noqa: BLE001 — у прочих виджетов values нет
            pass
        for child in widget.winfo_children():
            found = self.voice_combo(child)
            if found is not None:
                return found
        return None

    def test_voice_controls_are_in_general_tab(self):
        root = self.build_window()
        texts = self.widget_texts(root)
        self.assertIn("Голос Кары:", texts, "нет подписи списка режима голоса")
        self.assertTrue(
            any(str(item).startswith("Локальный голос:") for item in texts),
            "нет строки состояния компонента",
        )
        combo = self.voice_combo(root)
        self.assertIsNotNone(combo, "нет списка режима голоса")
        self.assertEqual(str(combo.cget("state")), "readonly", "список должен быть только для выбора")

    def test_voice_combo_shows_current_value(self):
        """Текущее значение видно в списке: always и значение по умолчанию.

        Два окна строим в разных проверках: у второго корня Tk переменные
        попадают в чужой интерпретатор (StringVar без master), а в жизни окно
        настроек одно — проверяем каждое состояние отдельно.
        """
        kara = self.make_kara()
        kara.settings["local_voice"] = "always"
        root = self.build_window(kara)
        combo = self.voice_combo(root)
        self.assertIsNotNone(combo)
        self.assertEqual(combo.get(), "Только локальный голос (клон)")

    def test_voice_combo_shows_default_value(self):
        kara = self.make_kara()
        self.assertEqual(kara.settings["local_voice"], "fallback")
        root = self.build_window(kara)
        combo = self.voice_combo(root)
        self.assertIsNotNone(combo)
        self.assertEqual(
            combo.get(), "Автоматически: облако, при сбое — локальный клон"
        )

    def test_unknown_value_does_not_break_window(self):
        kara = self.make_kara()
        kara.settings["local_voice"] = "что-то странное"
        root = self.build_window(kara)
        combo = self.voice_combo(root)
        self.assertIsNotNone(combo, "окно не собралось с непонятным значением")
        self.assertEqual(
            combo.get(),
            "Автоматически: облако, при сбое — локальный клон",
            "непонятное значение показываем как значение по умолчанию",
        )

    def test_all_three_labels_present(self):
        root = self.build_window()
        combo = self.voice_combo(root)
        values = [str(item) for item in combo.cget("values")]
        self.assertEqual(
            values,
            ["Только облачный голос",
             "Автоматически: облако, при сбое — локальный клон",
             "Только локальный голос (клон)"],
        )

    def test_custom_component_path_is_shown_as_text(self):
        kara = self.make_kara()
        kara.settings["local_voice_dir"] = r"D:\voice-local"
        root = self.build_window(kara)
        self.assertIn("Папка компонента: D:\\voice-local", self.widget_texts(root))


class RecordingKara(FakeKara):
    """Ядро-двойник, которое запоминает присланные настройки."""

    def __init__(self):
        super().__init__()
        self.patches = []

    async def handle_gui(self, payload):
        if payload.get("type") == "save_settings":
            self.patches.append(dict(payload.get("settings") or {}))


class VoiceModeSaveTests(SettingsUiTestCase, unittest.IsolatedAsyncioTestCase):
    """Выбор в списке сохраняется правильным значением настройки."""

    def build_window(self, kara):
        import tkinter as tk

        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, asyncio.get_running_loop())
        except tk.TclError as e:  # нет дисплея
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        self.addCleanup(self._destroy, root)
        return root

    @staticmethod
    def _destroy(root):
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def voice_combo(self, widget):
        labels = [label for _mode, label in settings_ui.VOICE_MODE_LABELS]
        try:
            if widget.winfo_class() == "TCombobox":
                values = [str(item) for item in widget.cget("values")]
                if values == labels:
                    return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.voice_combo(child)
            if found is not None:
                return found
        return None

    def model_combo(self, widget):
        """Список моделей: ищем по значениям из config.MODEL_CHOICES."""
        labels = [label for _value, label in config.MODEL_CHOICES]
        try:
            if widget.winfo_class() == "TCombobox":
                values = [str(item) for item in widget.cget("values")]
                if values[: len(labels)] == labels:
                    return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.model_combo(child)
            if found is not None:
                return found
        return None

    def find_by_text(self, widget, text):
        try:
            if str(widget.cget("text")) == text:
                return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.find_by_text(child, text)
            if found is not None:
                return found
        return None

    async def _save_with(self, label):
        kara = RecordingKara()
        root = self.build_window(kara)
        combo = self.voice_combo(root)
        self.assertIsNotNone(combo, "нет списка режима голоса")
        combo.set(label)
        save = self.find_by_text(root, "Сохранить")
        self.assertIsNotNone(save, "нет кнопки «Сохранить»")
        save.invoke()
        await asyncio.sleep(0.05)
        self.assertTrue(kara.patches, "настройки не ушли в ядро")
        return kara.patches[-1]

    async def test_choice_always_is_saved(self):
        patch = await self._save_with("Только локальный голос (клон)")
        self.assertEqual(patch.get("local_voice"), "always")

    async def test_choice_off_is_saved(self):
        patch = await self._save_with("Только облачный голос")
        self.assertEqual(patch.get("local_voice"), "off")

    async def test_choice_fallback_is_saved(self):
        patch = await self._save_with("Автоматически: облако, при сбое — локальный клон")
        self.assertEqual(patch.get("local_voice"), "fallback")

    async def test_garbage_label_is_not_saved_as_is(self):
        kara = RecordingKara()
        root = self.build_window(kara)
        combo = self.voice_combo(root)
        combo.set("какая-то ерунда")  # так подпись может прийти из старого окна
        save = self.find_by_text(root, "Сохранить")
        save.invoke()
        await asyncio.sleep(0.05)
        self.assertTrue(kara.patches)
        self.assertEqual(
            kara.patches[-1].get("local_voice"), "fallback", "мусор не должен сохраняться"
        )

    # --- модель Кары (просьба владельца 01.12.2026) -------------------------

    async def test_model_choice_is_in_general_tab(self):
        root = self.build_window(self.make_kara())
        self.assertIsNotNone(
            self.find_by_text(root, "Модель Кары:"), "в «Общих» нет выбора модели"
        )
        combo = self.model_combo(root)
        self.assertIsNotNone(combo, "нет списка моделей")
        self.assertEqual(str(combo.cget("state")), "readonly", "список только для выбора")

    async def test_model_combo_shows_current_choice(self):
        kara = self.make_kara()
        kara.settings["model"] = "z-ai/glm-5.3-flash"
        root = self.build_window(kara)
        combo = self.model_combo(root)
        self.assertIsNotNone(combo)
        self.assertEqual(combo.get(), "GLM 5.3 Flash (дешевле)")

    async def test_model_combo_shows_env_model_when_setting_is_empty(self):
        """Пустая настройка — «как в .env»: в списке видно действующую модель."""
        kara = self.make_kara()
        kara.settings["model"] = ""
        root = self.build_window(kara)
        combo = self.model_combo(root)
        self.assertIsNotNone(combo)
        self.assertEqual(combo.get(), "DeepSeek V4.1 Flash")

    async def _save_with_model(self, label):
        kara = RecordingKara()
        root = self.build_window(kara)
        combo = self.model_combo(root)
        self.assertIsNotNone(combo, "нет списка моделей")
        combo.set(label)
        save = self.find_by_text(root, "Сохранить")
        self.assertIsNotNone(save, "нет кнопки «Сохранить»")
        save.invoke()
        await asyncio.sleep(0.05)
        self.assertTrue(kara.patches, "настройки не ушли в ядро")
        return kara.patches[-1]

    async def test_model_choice_is_saved(self):
        patch = await self._save_with_model("Kimi K3 (дорогая, ×6)")
        self.assertEqual(patch.get("model"), "moonshotai/kimi-k3")

    async def test_glm_choice_is_saved(self):
        patch = await self._save_with_model("GLM 5.3 Flash (дешевле)")
        self.assertEqual(patch.get("model"), "z-ai/glm-5.3-flash")


class LocalVoiceStatusTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Строка состояния компонента: понятная и никогда не бросает."""

    def test_missing_component_says_not_installed(self):
        text = settings_ui.local_voice_status(directory=str(self.tmp / "нет-такой-папки"))
        self.assertIn("не установлен", text)
        self.assertIn("README.md", text, "подскажем, где взять компонент")

    def test_folder_without_token(self):
        folder = self.tmp / "voice-local"
        folder.mkdir()
        text = settings_ui.local_voice_status(directory=str(folder))
        self.assertIn("token.txt", text)

    def test_folder_with_token_but_no_python(self):
        folder = self.tmp / "voice-local"
        folder.mkdir()
        (folder / "token.txt").write_text("токен\n", encoding="utf-8")
        with mock.patch.dict("os.environ", {"KARA_LOCAL_VOICE_PYTHON": ""}):
            text = settings_ui.local_voice_status(directory=str(folder))
        self.assertIn("нет своего python", text)

    def test_installed_with_python_and_closed_service(self):
        """Служба не запущена: говорим «остановлена», не падая."""
        folder = self.tmp / "voice-local"
        folder.mkdir()
        (folder / "token.txt").write_text("токен\n", encoding="utf-8")
        external = self.tmp / "python.exe"
        external.write_bytes(b"x")
        import socket

        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
        probe.close()
        with mock.patch.dict("os.environ", {"KARA_LOCAL_VOICE_PYTHON": str(external)}):
            text = settings_ui.local_voice_status(
                directory=str(folder), port=closed_port, timeout=0.3
            )
        self.assertTrue(
            text.startswith("установлен, служба"),
            "ожидалась строка про службу: %s" % text,
        )

    def test_never_raises_on_weird_path(self):
        weird = str(self.tmp / "файл-а-не-папка")
        (self.tmp / "файл-а-не-папка").write_text("x", encoding="utf-8")
        self.assertIsInstance(settings_ui.local_voice_status(directory=weird), str)

    def test_voice_mode_labels_match_config_values(self):
        """Подписи окна и значения настроек не должны разъезжаться."""
        values = [mode for mode, _label in settings_ui.VOICE_MODE_LABELS]
        self.assertEqual(values, ["off", "fallback", "always"])
        self.assertEqual(settings_ui.VOICE_MODE_DEFAULT, config.DEFAULTS["local_voice"])


class VoiceIdleTests(SettingsWindowTests):
    """Простой клона в окне (task-101): минуты рядом с режимом голоса."""

    def idle_widget(self, widget):
        """Список минут простоя: узнаём по значениям (у режима голоса они свои)."""
        try:
            if widget.winfo_class() == "TCombobox":
                values = [str(item) for item in widget.cget("values")]
                if values[:2] == list(settings_ui.VOICE_IDLE_CHOICES[:2]):
                    return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.idle_widget(child)
            if found is not None:
                return found
        return None

    def test_idle_field_is_in_general_tab(self):
        root = self.build_window()
        self.assertIn("Освобождать память после, мин:", self.widget_texts(root))
        self.assertIsNotNone(self.idle_widget(root), "нет поля минут простоя")

    def test_idle_field_shows_current_value(self):
        kara = self.make_kara()
        kara.settings["local_voice_idle"] = 15
        root = self.build_window(kara)
        field = self.idle_widget(root)
        self.assertEqual(str(field.get()), "15")

    def test_idle_field_defaults_to_five(self):
        root = self.build_window()
        field = self.idle_widget(root)
        self.assertEqual(str(field.get()), "5")

    def test_idle_minutes_helper_clamps(self):
        self.assertEqual(settings_ui._idle_minutes(1), 1)
        self.assertEqual(settings_ui._idle_minutes(60), 60)
        self.assertEqual(settings_ui._idle_minutes(0), 1)
        self.assertEqual(settings_ui._idle_minutes(99), 60)
        self.assertEqual(settings_ui._idle_minutes("ерунда"), 5)
        self.assertEqual(settings_ui._idle_minutes(None), 5)


class VoiceIdleSaveTests(SettingsUiTestCase, unittest.IsolatedAsyncioTestCase):
    """Минуты простоя сохраняются целым числом (и не мусором)."""

    def build_window(self, kara):
        import tkinter as tk

        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, asyncio.get_running_loop())
        except tk.TclError as e:
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        self.addCleanup(self._destroy, root)
        return root

    @staticmethod
    def _destroy(root):
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def find(self, widget, predicate):
        try:
            if predicate(widget):
                return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.find(child, predicate)
            if found is not None:
                return found
        return None

    async def _save(self, idle_value):
        kara = RecordingKara()
        root = self.build_window(kara)
        field = self.find(root, self._is_idle_widget)
        self.assertIsNotNone(field, "нет поля минут простоя")
        field.set(idle_value)
        save = self.find(root, lambda w: str(w.cget("text")) == "Сохранить")
        self.assertIsNotNone(save, "нет кнопки «Сохранить»")
        save.invoke()
        await asyncio.sleep(0.05)
        self.assertTrue(kara.patches, "настройки не ушли в ядро")
        return kara.patches[-1]

    @staticmethod
    def _is_idle_widget(widget):
        try:
            if widget.winfo_class() != "TCombobox":
                return False
            values = [str(item) for item in widget.cget("values")]
            return values[:2] == list(settings_ui.VOICE_IDLE_CHOICES[:2])
        except Exception:  # noqa: BLE001
            return False

    async def test_idle_minutes_are_saved_as_int(self):
        patch = await self._save("20")
        self.assertEqual(patch.get("local_voice_idle"), 20)

    async def test_garbage_idle_is_saved_as_default(self):
        patch = await self._save("ерунда")
        self.assertEqual(patch.get("local_voice_idle"), 5)


class VoiceIdleConfigTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Границы настройки простоя — в config.py."""

    def test_default_is_five_minutes(self):
        self.assertEqual(config.DEFAULTS["local_voice_idle"], 5)
        self.assertIn("local_voice_idle", config.FIELD_NAMES)

    def test_bounds_are_checked(self):
        for raw in (1, 5, 60):
            with self.subTest(raw=raw):
                merged, errors = config.apply_settings({"local_voice_idle": raw}, config.DEFAULTS)
                self.assertEqual(errors, {})
                self.assertEqual(merged["local_voice_idle"], raw)
        for raw in (0, 61, -3, "ерунда"):
            with self.subTest(raw=raw):
                merged, errors = config.apply_settings({"local_voice_idle": raw}, config.DEFAULTS)
                self.assertIn("local_voice_idle", errors, "должна быть ошибка: %r" % raw)
                self.assertEqual(merged["local_voice_idle"], 5, "прежнее значение остаётся")


class VoiceEngineWindowTests(SettingsWindowTests):
    """Выбор движка локального голоса в окне (task-107)."""

    def engine_widget(self, widget):
        labels = [label for _engine, label in settings_ui.VOICE_ENGINE_LABELS]
        try:
            if widget.winfo_class() == "TCombobox":
                values = [str(item) for item in widget.cget("values")]
                if values == labels:
                    return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.engine_widget(child)
            if found is not None:
                return found
        return None

    def test_engine_field_is_in_general_tab(self):
        root = self.build_window()
        self.assertIn("Движок локального голоса:", self.widget_texts(root))
        self.assertIsNotNone(self.engine_widget(root), "нет списка движка")

    def test_engine_list_shows_default(self):
        """По умолчанию — выбор владельца по слуху (F5), а не быстрый XTTS."""
        root = self.build_window()
        field = self.engine_widget(root)
        self.assertIn("F5", field.get())
        self.assertEqual(
            field.get(), settings_ui.voice_engine_label(config.DEFAULTS["local_voice_engine"])
        )

    def test_engine_list_shows_current_value(self):
        kara = self.make_kara()
        kara.settings["local_voice_engine"] = "f5-ru"
        root = self.build_window(kara)
        field = self.engine_widget(root)
        self.assertIn("F5", field.get())

    def test_unknown_engine_does_not_break_window(self):
        kara = self.make_kara()
        kara.settings["local_voice_engine"] = "что-то странное"
        root = self.build_window(kara)
        field = self.engine_widget(root)
        self.assertIsNotNone(field, "окно не собралось с непонятным движком")
        self.assertIn("F5", field.get(), "непонятное показываем как умолчание (F5)")

    def test_voice_off_explains_when_engine_applies(self):
        kara = self.make_kara()
        kara.settings["local_voice"] = "off"
        root = self.build_window(kara)
        self.assertTrue(
            any("вступит в силу" in text for text in self.widget_texts(root)),
            "нет пояснения, что движок ждёт включения локального голоса",
        )

    def test_engine_labels_match_config_values(self):
        values = [engine for engine, _label in settings_ui.VOICE_ENGINE_LABELS]
        self.assertEqual(values, list(config.LOCAL_VOICE_ENGINES))
        self.assertEqual(settings_ui.VOICE_ENGINE_DEFAULT, config.DEFAULTS["local_voice_engine"])


class VoiceEngineSaveTests(SettingsUiTestCase, unittest.IsolatedAsyncioTestCase):
    """Движок сохраняется правильным значением."""

    def build_window(self, kara):
        import tkinter as tk

        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, asyncio.get_running_loop())
        except tk.TclError as e:
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        self.addCleanup(self._destroy, root)
        return root

    @staticmethod
    def _destroy(root):
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def find(self, widget, predicate):
        try:
            if predicate(widget):
                return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.find(child, predicate)
            if found is not None:
                return found
        return None

    def _is_engine(self, widget):
        try:
            if widget.winfo_class() != "TCombobox":
                return False
            values = [str(item) for item in widget.cget("values")]
            return values == [label for _engine, label in settings_ui.VOICE_ENGINE_LABELS]
        except Exception:  # noqa: BLE001
            return False

    async def _save_with(self, label):
        kara = RecordingKara()
        root = self.build_window(kara)
        field = self.find(root, self._is_engine)
        self.assertIsNotNone(field, "нет списка движка")
        field.set(label)
        save = self.find(root, lambda w: str(w.cget("text")) == "Сохранить")
        save.invoke()
        await asyncio.sleep(0.05)
        self.assertTrue(kara.patches, "настройки не ушли в ядро")
        return kara.patches[-1]

    async def test_f5_choice_is_saved(self):
        patch = await self._save_with("Красивый (F5) — выбран по слуху, медленнее")
        self.assertEqual(patch.get("local_voice_engine"), "f5-ru")

    async def test_xtts_choice_is_saved(self):
        patch = await self._save_with("Быстрый (XTTS)")
        self.assertEqual(patch.get("local_voice_engine"), "xtts-v2")

    async def test_garbage_label_is_not_saved(self):
        patch = await self._save_with("какая-то ерунда")
        self.assertEqual(patch.get("local_voice_engine"), "f5-ru")


class VoiceEngineStatusTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Строка состояния показывает движок из /health."""

    def _status_with(self, health):
        from core import tts as tts_mod

        folder = self.tmp / "voice-local"
        folder.mkdir(exist_ok=True)
        (folder / tts_mod.LOCAL_VOICE_TOKEN).write_text("токен\n", encoding="utf-8")

        class FakeClient:
            def __init__(self, directory=None, port=None):
                self.directory = folder

            def available(self):
                return True

            def health(self, timeout=None):
                return dict(health)

        with mock.patch.object(tts_mod, "LocalVoice", FakeClient):
            return settings_ui.local_voice_status(directory=str(folder), port=1, timeout=0.1)

    def test_status_shows_engine(self):
        text = self._status_with({"ok": True, "loaded": True, "engine": "f5-ru"})
        self.assertIn("F5 (красивый)", text)

    def test_status_shows_fast_engine(self):
        text = self._status_with({"ok": True, "loaded": True, "engine": "xtts-v2"})
        self.assertIn("XTTS (быстрый)", text)

    def test_status_without_engine_field_is_fine(self):
        text = self._status_with({"ok": True, "loaded": True})
        self.assertIn("установлен, служба запущена", text)
        self.assertNotIn("движок:", text)


class VoiceEngineConfigTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Умолчание и границы настройки движка — в config.py."""

    def test_default_is_f5_the_owners_choice(self):
        """По умолчанию F5: владелец выбрал его по слуху (XTTS назвал неприемлемым)."""
        self.assertEqual(config.DEFAULTS["local_voice_engine"], "f5-ru")
        self.assertIn("local_voice_engine", config.FIELD_NAMES)
        # И первым в списке движков идёт то же значение — окно не должно врать.
        self.assertEqual(config.LOCAL_VOICE_ENGINES[0], config.DEFAULTS["local_voice_engine"])

    def test_known_values_are_accepted(self):
        for raw in ("xtts-v2", "f5-ru", "F5-RU"):
            with self.subTest(raw=raw):
                merged, errors = config.apply_settings(
                    {"local_voice_engine": raw}, config.DEFAULTS
                )
                self.assertEqual(errors, {})
                self.assertIn(merged["local_voice_engine"], config.LOCAL_VOICE_ENGINES)

    def test_unknown_value_falls_back_with_error(self):
        merged, errors = config.apply_settings(
            {"local_voice_engine": "ерунда"}, config.DEFAULTS
        )
        self.assertIn("local_voice_engine", errors)
        self.assertEqual(merged["local_voice_engine"], "f5-ru")


class VoiceTuningWindowTests(SettingsWindowTests):
    """Скорость речи и тембр клона в окне (task-110)."""

    def find_combo(self, widget, values_head):
        try:
            if widget.winfo_class() == "TCombobox":
                values = [str(item) for item in widget.cget("values")]
                if values[: len(values_head)] == list(values_head):
                    return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.find_combo(child, values_head)
            if found is not None:
                return found
        return None

    def speed_widget(self, root):
        return self.find_combo(root, settings_ui.VOICE_SPEED_CHOICES[:2])

    def timbre_widget(self, root):
        labels = [label for _name, label in settings_ui.VOICE_TIMBRE_LABELS]
        return self.find_combo(root, labels[:2])

    def test_tuning_fields_are_in_general_tab(self):
        root = self.build_window()
        texts = self.widget_texts(root)
        self.assertIn("Скорость речи локального голоса:", texts)
        self.assertIn("Тембр локального голоса:", texts)
        self.assertIsNotNone(self.speed_widget(root), "нет списка скоростей")
        self.assertIsNotNone(self.timbre_widget(root), "нет списка тембров")

    def test_lists_show_defaults(self):
        root = self.build_window()
        self.assertEqual(self.speed_widget(root).get(), "0.85")
        self.assertEqual(self.timbre_widget(root).get(), "Энергичный")

    def test_lists_show_current_values(self):
        kara = self.make_kara()
        kara.settings["local_voice_speed"] = 1.10
        kara.settings["local_voice_timbre"] = "question"
        root = self.build_window(kara)
        self.assertEqual(self.speed_widget(root).get(), "1.10")
        self.assertEqual(self.timbre_widget(root).get(), "С вопросительной интонацией")

    def test_custom_speed_from_file_is_kept_in_list(self):
        kara = self.make_kara()
        kara.settings["local_voice_speed"] = 0.93
        root = self.build_window(kara)
        self.assertEqual(self.speed_widget(root).get(), "0.93")

    def test_unknown_timbre_is_shown_as_is(self):
        kara = self.make_kara()
        kara.settings["local_voice_timbre"] = "mystery"
        root = self.build_window(kara)
        field = self.timbre_widget(root)
        self.assertIsNotNone(field, "окно не собралось с незнакомым тембром")
        self.assertEqual(field.get(), "mystery")

    def test_timbre_labels_match_config_values(self):
        values = [name for name, _label in settings_ui.VOICE_TIMBRE_LABELS]
        self.assertEqual(values, list(config.LOCAL_VOICE_TIMBRES))
        self.assertEqual(settings_ui.VOICE_TIMBRE_DEFAULT, config.DEFAULTS["local_voice_timbre"])


class VoiceTuningSaveTests(SettingsUiTestCase, unittest.IsolatedAsyncioTestCase):
    """Скорость и тембр сохраняются правильными значениями."""

    def build_window(self, kara):
        import tkinter as tk

        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, asyncio.get_running_loop())
        except tk.TclError as e:
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        self.addCleanup(self._destroy, root)
        return root

    @staticmethod
    def _destroy(root):
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def find(self, widget, predicate):
        try:
            if predicate(widget):
                return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.find(child, predicate)
            if found is not None:
                return found
        return None

    def _is_speed(self, widget):
        try:
            return (
                widget.winfo_class() == "TCombobox"
                and [str(item) for item in widget.cget("values")][:2]
                == list(settings_ui.VOICE_SPEED_CHOICES[:2])
            )
        except Exception:  # noqa: BLE001
            return False

    def _is_timbre(self, widget):
        try:
            labels = [label for _name, label in settings_ui.VOICE_TIMBRE_LABELS]
            return (
                widget.winfo_class() == "TCombobox"
                and [str(item) for item in widget.cget("values")][:2] == labels[:2]
            )
        except Exception:  # noqa: BLE001
            return False

    async def _save(self, speed=None, timbre=None):
        kara = RecordingKara()
        root = self.build_window(kara)
        if speed is not None:
            field = self.find(root, self._is_speed)
            self.assertIsNotNone(field, "нет списка скоростей")
            field.set(speed)
        if timbre is not None:
            field = self.find(root, self._is_timbre)
            self.assertIsNotNone(field, "нет списка тембров")
            field.set(timbre)
        save = self.find(root, lambda w: str(w.cget("text")) == "Сохранить")
        save.invoke()
        await asyncio.sleep(0.05)
        self.assertTrue(kara.patches, "настройки не ушли в ядро")
        return kara.patches[-1]

    async def test_speed_and_timbre_are_saved(self):
        patch = await self._save(speed="0.90", timbre="С вопросительной интонацией")
        self.assertEqual(patch.get("local_voice_speed"), 0.90)
        self.assertEqual(patch.get("local_voice_timbre"), "question")

    async def test_defaults_are_saved_when_nothing_changed(self):
        patch = await self._save()
        self.assertEqual(patch.get("local_voice_speed"), 0.85)
        self.assertEqual(patch.get("local_voice_timbre"), "energetic")

    async def test_garbage_timbre_label_is_not_saved(self):
        patch = await self._save(timbre="какая-то ерунда")
        self.assertEqual(patch.get("local_voice_timbre"), "energetic")

    async def test_garbage_speed_is_not_saved(self):
        patch = await self._save(speed="ерунда")
        self.assertEqual(patch.get("local_voice_speed"), 0.85)


class VoiceTuningStatusTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Строка состояния показывает темп и тембр из /health."""

    def _status_with(self, health):
        from core import tts as tts_mod

        folder = self.tmp / "voice-local"
        folder.mkdir(exist_ok=True)
        (folder / tts_mod.LOCAL_VOICE_TOKEN).write_text("токен\n", encoding="utf-8")

        class FakeClient:
            def __init__(self, directory=None, port=None):
                self.directory = folder

            def available(self):
                return True

            def health(self, timeout=None):
                return dict(health)

        with mock.patch.object(tts_mod, "LocalVoice", FakeClient):
            return settings_ui.local_voice_status(directory=str(folder), port=1, timeout=0.1)

    def test_status_shows_speed_and_timbre(self):
        text = self._status_with(
            {"ok": True, "loaded": True, "engine": "f5-ru", "speed": 0.9,
             "reference_name": "question"}
        )
        self.assertIn("темп 0.90", text)
        self.assertIn("тембр: С вопросительной интонацией", text)

    def test_unknown_timbre_does_not_break_status(self):
        text = self._status_with({"ok": True, "loaded": True, "reference_name": "mystery"})
        self.assertIn("тембр: mystery", text)

    def test_status_without_tuning_fields_is_fine(self):
        text = self._status_with({"ok": True, "loaded": True})
        self.assertNotIn("темп", text)
        self.assertNotIn("тембр", text)


class VoiceTuningConfigTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Значения и границы скорости/тембра — в config.py."""

    def test_defaults_are_the_owners_choice(self):
        self.assertEqual(config.DEFAULTS["local_voice_speed"], 0.85)
        self.assertEqual(config.DEFAULTS["local_voice_timbre"], "energetic")
        self.assertIn("local_voice_speed", config.FIELD_NAMES)
        self.assertIn("local_voice_timbre", config.FIELD_NAMES)

    def test_speed_is_clamped_to_component_bounds(self):
        for raw, expected in ((0.9, 0.9), (2.0, 1.5), (0.1, 0.5), (0.85, 0.85)):
            with self.subTest(raw=raw):
                merged, errors = config.apply_settings(
                    {"local_voice_speed": raw}, config.DEFAULTS
                )
                self.assertEqual(errors, {})
                self.assertEqual(merged["local_voice_speed"], expected)

    def test_garbage_speed_keeps_previous(self):
        merged, errors = config.apply_settings(
            {"local_voice_speed": "ерунда"}, config.DEFAULTS
        )
        self.assertIn("local_voice_speed", errors)
        self.assertEqual(merged["local_voice_speed"], 0.85)

    def test_known_timbres_are_accepted(self):
        for raw in config.LOCAL_VOICE_TIMBRES:
            with self.subTest(raw=raw):
                merged, errors = config.apply_settings(
                    {"local_voice_timbre": raw}, config.DEFAULTS
                )
                self.assertEqual(errors, {})
                self.assertEqual(merged["local_voice_timbre"], raw)

    def test_unknown_timbre_keeps_previous(self):
        merged, errors = config.apply_settings(
            {"local_voice_timbre": "ерунда"}, config.DEFAULTS
        )
        self.assertIn("local_voice_timbre", errors)
        self.assertEqual(merged["local_voice_timbre"], "energetic")


class TkThreadSafetyTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Tk живёт в одном потоке (аварии 21.11.2026 в tcl86t.dll).

    Механизм падения: окно настроек крутило mainloop в одном потоке, а диалоги
    создавали НОВЫЕ корни Tk из чужих потоков; объекты Tcl с циклами ссылок
    освобождал сборщик мусора — в любом потоке. Отсюда abort в tcl86t.dll.
    """

    def setUp(self):
        super().setUp()
        self.addCleanup(self._reset_host)

    @staticmethod
    def _reset_host():
        settings_ui._tk_busy = False
        settings_ui._tk_thread = None
        while not settings_ui._tk_jobs.empty():
            settings_ui._tk_jobs.get_nowait()

    def _no_tk_root(self):
        """Подмена tkinter.Tk: если её позовут — тест падает с понятным текстом."""
        import tkinter

        def forbidden(*args, **kwargs):
            raise AssertionError("из этого места корень Tk создавать нельзя")

        return mock.patch.object(tkinter, "Tk", forbidden)

    def test_ask_yes_no_does_not_touch_tk(self):
        import inspect

        source = inspect.getsource(settings_ui.ask_yes_no)
        self.assertNotIn("tkinter", source, "диалог «да/нет» не должен трогать Tk")
        calls = []

        class FakeUser32:
            @staticmethod
            def MessageBoxW(hwnd, text, title, flags):
                calls.append((text, title, flags))
                return 6  # IDYES

        import ctypes

        with mock.patch.object(
            ctypes, "windll", SimpleNamespace(user32=FakeUser32), create=True
        ), self._no_tk_root():
            self.assertTrue(settings_ui.ask_yes_no("Кара", "Удалить память?"))
        self.assertTrue(calls, "Win32-диалог не вызван")

    def test_message_box_does_not_touch_tk(self):
        import inspect

        source = inspect.getsource(settings_ui.message_box)
        self.assertNotIn("tkinter", source, "сообщение не должно трогать Tk")

    def test_job_from_foreign_thread_runs_in_tk_thread(self):
        seen = {}

        def job():
            seen["thread"] = threading.current_thread().name
            seen["mine"] = threading.current_thread() is not threading.main_thread()

        self.assertTrue(settings_ui.submit_to_tk(job, wait=True, timeout=3.0))
        self.assertEqual(seen.get("thread"), "kara-tk")
        self.assertTrue(seen.get("mine"), "задание должно уйти из чужого потока")

    def test_second_window_is_not_opened_while_mainloop_runs(self):
        kara = SimpleNamespace(settings=dict(config.DEFAULTS))
        with self._no_tk_root():
            with mock.patch.object(settings_ui, "tk_busy", lambda: True):
                self.assertIsNone(
                    settings_ui.open_settings_window(kara, None),
                    "второе окно при открытом первом открывать нельзя",
                )

    def test_run_guarded_runs_handler_in_tk_thread(self):
        done = threading.Event()
        seen = {}

        def handler():
            seen["thread"] = threading.current_thread().name
            done.set()

        settings_ui.run_guarded("Проверка", handler)
        self.assertTrue(done.wait(3.0), "обработчик не выполнился")
        self.assertEqual(seen.get("thread"), "kara-tk")

    def test_run_guarded_is_refused_while_window_is_open(self):
        called = []
        with mock.patch.object(settings_ui, "tk_busy", lambda: True):
            settings_ui.run_guarded("Проверка", lambda: called.append(1))
        time.sleep(0.2)
        self.assertEqual(called, [], "при открытом окне обработчик не запускаем")

    def test_only_one_tk_root_in_settings_ui(self):
        """В core/settings_ui.py корень Tk создаётся ровно в одном месте."""
        source = Path(settings_ui.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("tk.Tk()"), 1, "должен быть один корень Tk")
        self.assertEqual(source.count("mainloop()"), 1, "и один mainloop")

    def test_apikey_uses_win32_dialog_on_windows(self):
        """Ввод ключа на Windows идёт в Win32, а Tk-путь остаётся только запасным."""
        from core import apikey

        if sys.platform != "win32":
            self.skipTest("проверяем Windows-ветку")
        with mock.patch.object(
            apikey, "_dialog_win32", return_value="sk-ключ"
        ) as win32, mock.patch.object(apikey, "_dialog_tk") as tk_path:
            self.assertEqual(apikey._dialog(), "sk-ключ")
        win32.assert_called_once()
        self.assertFalse(tk_path.called, "Tk-диалог из чужого потока больше не зовём")


class HelperTests(SettingsUiTestCase, unittest.TestCase):
    def test_note_without_bridge_and_loop_is_silent(self):
        """Заметка без моста и цикла: и не исключение, и ничего не отправлено."""
        self.assertIsNone(settings_ui.note(SimpleNamespace(), None, "текст"))

    def test_message_box_never_raises(self):
        """Ошибка Win32 не должна валить обработчик (и не показывает окно в тестах)."""
        user32 = SimpleNamespace(MessageBoxW=mock.Mock(side_effect=OSError("нет окна")))
        with mock.patch("ctypes.windll", SimpleNamespace(user32=user32), create=True):
            self.assertIsNone(settings_ui.message_box("Кара", "текст"))  # не бросает
        user32.MessageBoxW.assert_called_once()

    def test_run_guarded_swallows_errors(self):
        def boom():
            raise RuntimeError("сломалось")

        with mock.patch("threading.Thread", ImmediateThread), mock.patch.object(
            settings_ui, "message_box"
        ) as box:
            settings_ui.run_guarded("Проверка", boom)  # не бросает
        box.assert_called_once()
        self.assertIn("сломалось", str(box.call_args), "в окне нет причины сбоя")

    def test_settings_window_alias_in_tray(self):
        """check_dialogs.ps1 зовёт tray.open_settings — обёртка должна остаться."""
        self.assertTrue(callable(tray.open_settings))


# --- след источников: блок «Откуда взято» (task-119) -----------------------


class SourcesComboMixin:
    """Поиск виджетов блока по их значениям (как у скорости локального голоса)."""

    def find_combo(self, widget, values_head, exact: bool = False):
        try:
            if widget.winfo_class() == "TCombobox":
                values = [str(item) for item in widget.cget("values")]
                if exact:
                    if values == list(values_head):
                        return widget
                elif len(values) >= len(values_head) and values[: len(values_head)] == list(values_head):
                    return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = self.find_combo(child, values_head, exact)
            if found is not None:
                return found
        return None

    def find_by_text(self, widget, text):
        """Виджет по подписи — чтобы нажать галочку в проверке."""
        try:
            if str(widget.cget("text")) == text:
                return widget
        except Exception:  # noqa: BLE001 — у фреймов и ползунков текста нет
            pass
        for child in widget.winfo_children():
            found = self.find_by_text(child, text)
            if found is not None:
                return found
        return None

    def depth_widget(self, root):
        # Список сверяем ЦЕЛИКОМ: у соседнего «простой клона» значения тоже
        # начинаются с «1», «2», и поиск по началу хватал бы не тот виджет.
        return self.find_combo(root, settings_ui.SOURCES_DEPTH_CHOICES, exact=True)

    def keep_widget(self, root):
        head = [str(value) for value in settings_ui.SOURCES_KEEP_DAY_CHOICES[:3]]
        return self.find_combo(root, head)


class SourcesBlockWindowTests(SourcesComboMixin, SettingsWindowTests):
    """Блок «Откуда взято (след источников)» в окне «Настройки…»."""

    def test_block_is_present_with_all_controls(self):
        root = self.build_window()
        texts = self.widget_texts(root)
        for expected in (
            "Откуда взято (след источников):",
            "Помнить, откуда взято",
            "Сколько источников показывать:",
            "Хранить след, дней:",
            "Показывать «не подтверждено»",
            "Стереть след",
        ):
            self.assertIn(expected, texts, "нет «%s»" % expected)
        self.assertIsNotNone(self.depth_widget(root), "нет списка «сколько источников»")
        self.assertIsNotNone(self.keep_widget(root), "нет списка «хранить след»")

    def test_unverified_hint_explains_that_it_is_on_request(self):
        root = self.build_window()
        self.assertIn(
            "по умолчанию выключено: Кара говорит об этом только когда её спросят",
            self.window_text(root),
        )

    def test_defaults_are_shown(self):
        root = self.build_window()
        self.assertEqual(
            self.depth_widget(root).get(), str(config.DEFAULTS["sources_depth"])
        )
        self.assertEqual(
            self.keep_widget(root).get(), str(config.DEFAULTS["sources_keep_days"])
        )
        self.assertEqual(
            int(self.find_by_text(root, "Помнить, откуда взято").instate(["selected"])),
            1,
            "«Помнить, откуда взято» по умолчанию включено",
        )
        self.assertEqual(
            int(
                self.find_by_text(root, "Показывать «не подтверждено»").instate(
                    ["selected"]
                )
            ),
            0,
            "пометка «не подтверждено» по умолчанию не навязывается",
        )

    def test_window_shows_values_from_file(self):
        kara = self.make_kara()
        kara.settings["sources_depth"] = 5
        kara.settings["sources_keep_days"] = 45
        kara.settings["sources_show_unverified"] = True
        root = self.build_window(kara)
        self.assertEqual(self.depth_widget(root).get(), "5")
        self.assertEqual(self.keep_widget(root).get(), "45")
        self.assertEqual(
            int(
                self.find_by_text(root, "Показывать «не подтверждено»").instate(
                    ["selected"]
                )
            ),
            1,
        )
        values = [str(item) for item in self.keep_widget(root).cget("values")]
        self.assertIn("45", values, "своё значение срока потерялось из списка")

    def test_window_shows_custom_depth_from_file(self):
        """Своё число из файла показываем как есть, а не подменяем умолчанием."""
        kara = self.make_kara()
        kara.settings["sources_depth"] = 4
        root = self.build_window(kara)
        self.assertEqual(self.depth_widget(root).get(), "4")

    def test_garbage_in_settings_shows_defaults(self):
        kara = self.make_kara()
        kara.settings["sources_depth"] = 99
        kara.settings["sources_keep_days"] = 999
        root = self.build_window(kara)
        self.assertEqual(
            self.depth_widget(root).get(), str(config.DEFAULTS["sources_depth"])
        )
        self.assertEqual(
            self.keep_widget(root).get(), str(config.DEFAULTS["sources_keep_days"])
        )


class SourcesBlockSaveTests(SourcesComboMixin, SettingsUiTestCase, unittest.TestCase):
    """Каждая настройка следа доходит до kara.settings и до файла настроек."""

    def build_window(self, kara):
        import tkinter as tk

        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, None)
        except tk.TclError as e:  # нет дисплея — честно пропускаем
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        self.addCleanup(self._destroy, root)
        return root

    @staticmethod
    def _destroy(root):
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def saved_file(self) -> dict:
        target = paths.resolve("settings.json")
        self.assertTrue(target.exists(), "файл настроек не записан")
        return json.loads(target.read_text(encoding="utf-8"))

    def pick(self, combo, value: str) -> None:
        """Выбор в списке: значение + событие (как клик мышью)."""
        combo.set(value)
        combo.event_generate("<<ComboboxSelected>>", when="now")

    def test_flags_are_saved(self):
        kara = self.make_kara()
        root = self.build_window(kara)
        self.find_by_text(root, "Помнить, откуда взято").invoke()
        self.assertFalse(kara.settings["sources_enabled"])
        self.assertFalse(self.saved_file()["sources_enabled"])
        self.find_by_text(root, "Показывать «не подтверждено»").invoke()
        self.assertTrue(kara.settings["sources_show_unverified"])
        self.assertTrue(self.saved_file()["sources_show_unverified"])

    def test_depth_is_saved_to_settings_and_file(self):
        kara = self.make_kara()
        root = self.build_window(kara)
        widget = self.depth_widget(root)
        self.assertIsNotNone(widget, "нет списка «сколько источников»")
        self.pick(widget, "5")
        self.assertEqual(kara.settings["sources_depth"], 5)
        self.assertEqual(self.saved_file()["sources_depth"], 5)

    def test_keep_days_is_saved_to_settings_and_file(self):
        kara = self.make_kara()
        root = self.build_window(kara)
        widget = self.keep_widget(root)
        self.assertIsNotNone(widget, "нет списка «хранить след»")
        self.pick(widget, "90")
        self.assertEqual(kara.settings["sources_keep_days"], 90)
        self.assertEqual(self.saved_file()["sources_keep_days"], 90)

    def test_values_survive_reload(self):
        """Сохранённое читается загрузчиком — то есть переживает перезапуск."""
        kara = self.make_kara()
        root = self.build_window(kara)
        self.pick(self.depth_widget(root), "1")
        self.pick(self.keep_widget(root), "365")
        self.find_by_text(root, "Помнить, откуда взято").invoke()
        loaded = config.load_settings()
        self.assertEqual(loaded["sources_depth"], 1)
        self.assertEqual(loaded["sources_keep_days"], 365)
        self.assertFalse(loaded["sources_enabled"])

    def test_garbage_is_not_accepted(self):
        kara = self.make_kara()
        before = dict(kara.settings)
        for field, value in (
            ("sources_depth", 0),
            ("sources_depth", 99),
            ("sources_depth", "ерунда"),
            ("sources_keep_days", 0),
            ("sources_keep_days", 999),
            ("sources_keep_days", "ерунда"),
        ):
            self.assertFalse(
                settings_ui.save_sources_setting(kara, field, value),
                "мусор %r принят в %s" % (value, field),
            )
        self.assertEqual(kara.settings, before, "мусор изменил настройки")
        self.assertFalse(
            paths.resolve("settings.json").exists(), "мусор всё-таки записан в файл"
        )

    def test_garbage_from_window_is_not_saved(self):
        """Значение можно выставить и помимо readonly-списка: окно обязано отказать."""
        kara = self.make_kara()
        root = self.build_window(kara)
        widget = self.depth_widget(root)
        self.pick(widget, "99")
        self.assertEqual(
            kara.settings["sources_depth"],
            config.DEFAULTS["sources_depth"],
            "мусор из окна попал в настройки",
        )
        self.assertFalse(
            paths.resolve("settings.json").exists(), "мусор из окна записан в файл"
        )


class SourcesClearTests(SettingsUiTestCase, unittest.IsolatedAsyncioTestCase):
    """Кнопка «Стереть след»: без подтверждения след не трогаем."""

    def _trace_with_record(self):
        from core import sources

        sources.reset_buffer()
        sources.add("web", query="тест", urls=["https://example.com/a"], title="Пример")
        sources.commit()
        self.assertGreaterEqual(len(sources.recent(limit=50)), 1, "запись следа не создалась")
        return sources

    async def test_confirmed_clears_trace(self):
        from core import sources

        self._trace_with_record()
        kara = self.make_kara()
        called = []
        with mock.patch.object(settings_ui, "ask_yes_no", lambda *a: True), mock.patch(
            "core.sources.clear", lambda: called.append(True)
        ):
            settings_ui.do_clear_sources(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.2)
        self.assertEqual(called, [True], "sources.clear() не позван")
        self.assertTrue(
            any("След источников стёрт" in note for note in kara.bridge.notes()),
            "после стирания нет заметки в окне",
        )
        self.assertEqual(sources.store_path().exists(), True)

    async def test_declined_keeps_trace(self):
        from core import sources

        self._trace_with_record()
        target = sources.store_path()
        before = target.read_bytes()
        kara = self.make_kara()
        asked = []
        called = []
        with mock.patch.object(
            settings_ui, "ask_yes_no", lambda *a: asked.append(a) or False
        ), mock.patch("core.sources.clear", lambda: called.append(True)):
            settings_ui.do_clear_sources(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.2)
        self.assertEqual(len(asked), 1, "обработчик не спросил подтверждения")
        self.assertEqual(called, [], "след стёрт без согласия")
        self.assertEqual(target.read_bytes(), before, "файл следа изменился без согласия")

    async def test_empty_trace_does_not_ask(self):
        from core import sources

        sources.clear()
        kara = self.make_kara()
        asked = []
        with mock.patch.object(settings_ui, "ask_yes_no", lambda *a: asked.append(a)):
            settings_ui.do_clear_sources(kara, asyncio.get_running_loop())
            await asyncio.sleep(0.2)
        self.assertEqual(asked, [], "про пустой след спрашивать нечего")
        self.assertTrue(
            any("и так пуст" in note for note in kara.bridge.notes()),
            "нет заметки, что стирать нечего",
        )

    async def test_button_in_window_calls_cleaner(self):
        """Кнопка в окне зовёт тот же обработчик (подтверждение внутри него)."""
        root = self._build_root()
        button = self._find_by_text(root, "Стереть след")
        self.assertIsNotNone(button, "кнопка «Стереть след» не найдена")
        called = []
        with mock.patch.object(
            settings_ui, "do_clear_sources", lambda *a: called.append(True)
        ):
            button.invoke()
        self.assertEqual(called, [True], "кнопка не зовёт обработчик стирания")

    def _build_root(self):
        import tkinter as tk

        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(self.make_kara(), None)
        except tk.TclError as e:  # нет дисплея — честно пропускаем
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        self.addCleanup(self._destroy, root)
        return root

    @staticmethod
    def _destroy(root):
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _find_by_text(widget, text):
        try:
            if str(widget.cget("text")) == text:
                return widget
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            found = SourcesClearTests._find_by_text(child, text)
            if found is not None:
                return found
        return None


if __name__ == "__main__":
    unittest.main()
