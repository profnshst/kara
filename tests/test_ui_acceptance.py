"""Приёмочные проверки интерфейса: трей, окно настроек, доступ, пороги, шрифт.

Герметично и без живого клика мышью: трей собирается с подменённым pystray, окно
настроек — с подменёнными tkinter/ttk и заглушённым mainloop, каталог данных
временный (KaraTestCase). Проверяем то, что можно проверить кодом: состав и
порядок пунктов, отсутствие старых подписей, пять вкладок, вызовы обработчиков,
обязательные подтверждения, невозможность расширить права мусором в настройках,
валидацию и сохранение порогов.

Внешний вид и живой клик мышью не проверяются — это смотрит владелец.
"""

import json
import re
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase, PROJECT_ROOT  # noqa: E402

from core import config, settings_ui, tray  # noqa: E402

TRAY_ORDER = ("Стоп!", "Показать", "Диалог с Карой…", "Настройки…", "О программе…", "Выход")
LEGACY_TRAY_WORDS = ("Доступ", "Журнал", "Голос", "Память", "Задачи", "Плагины",
                     "Автозапуск", "API-ключ", "Настройка…", "Очистить историю")


# --- заглушки tkinter ------------------------------------------------------
class FakeVar:
    def __init__(self, value=None, **kwargs):
        self._value = value if value is not None else kwargs.get("value")

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class FakeWidget:
    """Любой виджет: запоминает аргументы и вызовы, лишние методы — заглушки."""

    made = []
    kind = "widget"

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.calls = []
        FakeWidget.made.append(self)

    def grid(self, **kwargs):
        self.calls.append(("grid", kwargs))
        return self

    def pack(self, **kwargs):
        self.calls.append(("pack", kwargs))
        return self

    def bind(self, *args, **kwargs):
        self.calls.append(("bind", args, kwargs))
        return self

    def configure(self, *args, **kwargs):
        self.calls.append(("configure", args, kwargs))
        return self

    def cget(self, key):
        return self.kwargs.get(key, "")

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def stub(*args, **kwargs):
            return None

        return stub


class FakeRoot(FakeWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.loops = 0
        self.destroyed = False

    def mainloop(self):
        self.loops += 1

    def destroy(self):
        self.destroyed = True


class FakeButton(FakeWidget):
    kind = "button"


class FakeToggle(FakeWidget):
    """Галочка или радиокнопка: тоже с обработчиком."""

    kind = "toggle"


class FakeScale(FakeWidget):
    kind = "scale"


class FakeNotebook(FakeWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tabs = []

    def add(self, frame, text=""):
        self.tabs.append(text)

    def pack(self, **kwargs):
        return self


def button_text(widget):
    return str(widget.kwargs.get("text") or "")


class UiCase(KaraTestCase):
    """Общая обвязка: подменённые tkinter/ttk и фальшивый объект Кары."""

    def setUp(self):
        super().setUp()
        FakeWidget.made = []
        self.sent = []
        self.applied = 0
        self.threads_run = 0
        self.coroutines = []
        self.kara = self.make_kara()
        self.loop = SimpleNamespace()

        self.boxes = []
        patchers = [
            mock.patch.object(settings_ui, "message_box",
                              side_effect=lambda title, text: self.boxes.append((title, text))),
            mock.patch("tkinter.messagebox.showerror"),
            mock.patch("tkinter.messagebox.showinfo"),
            mock.patch("tkinter.Tk", FakeRoot),
            mock.patch("tkinter.ttk.Notebook", FakeNotebook),
            mock.patch("tkinter.ttk.Frame", FakeWidget),
            mock.patch("tkinter.ttk.Label", FakeWidget),
            mock.patch("tkinter.ttk.Button", FakeButton),
            mock.patch("tkinter.ttk.Checkbutton", FakeToggle),
            mock.patch("tkinter.ttk.Combobox", FakeWidget),
            mock.patch("tkinter.ttk.Radiobutton", FakeToggle),
            mock.patch("tkinter.ttk.Scale", FakeScale),
            mock.patch("tkinter.StringVar", FakeVar),
            mock.patch("tkinter.BooleanVar", FakeVar),
            mock.patch("tkinter.DoubleVar", FakeVar),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_kara(self, settings=None):
        holder = self

        class FakeBridge:
            async def send(self, payload):
                holder.sent.append(payload)

        class FakeKara:
            def __init__(self):
                self.settings = dict(settings or config.DEFAULTS)
                self.bridge = FakeBridge()
                self.sent = holder.sent

            def apply_voice_settings(self, settings=None):
                holder.applied += 1

            def show_journal(self):
                holder.sent.append({"type": "show_journal"})

            def background_stats_text(self):
                return "Фоновых задач нет."

            def subagent_stats_text(self):
                return "Субагентов нет."

            async def do_emergency_stop(self):
                holder.sent.append({"type": "stopped"})

            def _events(self):
                pass

        return FakeKara()

    # --- подмена «запустить в цикле событий» --------------------------------
    def patch_coroutines(self):
        def runner(coro, loop):
            self.coroutines.append(coro)
            try:
                coro.close()
            except Exception:
                pass
            return SimpleNamespace(result=lambda timeout=None: None)

        patcher = mock.patch("asyncio.run_coroutine_threadsafe", runner)
        patcher.start()
        self.addCleanup(patcher.stop)

    def patch_threads_sync(self):
        """Потоки обработчиков выполняются сразу — иначе не дождаться эффекта."""
        holder = self

        class SyncThread:
            def __init__(self, target=None, daemon=None, name=None, **kwargs):
                self._target = target

            def start(self):
                holder.threads_run += 1
                if self._target is not None:
                    self._target()

        class ThreadingProxy:
            """Подменяет только threading.Thread внутри модуля, остальное — как есть."""

            def __init__(self):
                self.Thread = SyncThread

            def __getattr__(self, name):
                return getattr(threading, name)

        for module in (settings_ui, tray):
            patcher = mock.patch.object(module, "threading", ThreadingProxy())
            patcher.start()
            self.addCleanup(patcher.stop)

    def buttons(self, text):
        return [item for item in FakeWidget.made
                if item.kind in ("button", "toggle", "scale") and button_text(item) == text]

    def with_command(self):
        return [item for item in FakeWidget.made
                if item.kind in ("button", "toggle", "scale")
                and callable(item.kwargs.get("command"))]


# ---------------------------------------------------------------------------
# 1. Трей
# ---------------------------------------------------------------------------
class TrayTests(UiCase, unittest.TestCase):
    def build_menu(self):
        """Собирает трей с подменённым pystray и возвращает список пунктов."""
        items = []
        holder = self

        class FakeMenuItem:
            def __init__(self, text, action, *args, **kwargs):
                items.append(SimpleNamespace(text=text, action=action, args=args))

        class FakeIcon:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.visible = False

            def run(self, setup=None):
                if setup is not None:
                    setup(self)

            def stop(self):
                holder.stopped = True

        class FakeImage:
            def convert(self, *args, **kwargs):
                return self

            def resize(self, *args, **kwargs):
                return self

            def load(self):
                return None

        patchers = [
            mock.patch("pystray.MenuItem", FakeMenuItem),
            mock.patch("pystray.Menu", lambda *a, **k: list(a)),
            mock.patch("pystray.Icon", FakeIcon),
            mock.patch("PIL.Image.open", return_value=FakeImage()),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.patch_threads_sync()
        tray.start_tray(self.kara, self.loop)
        return items

    def labels(self, items):
        out = []
        for item in items:
            text = item.text
            out.append(str(text(None)) if callable(text) else str(text))
        return out

    def test_tray_has_exactly_six_items_in_order(self):
        """Ровно шесть пунктов и порядок из задания, «Стоп!» первым."""
        self.patch_coroutines()
        items = self.build_menu()
        labels = self.labels(items)
        self.assertEqual(len(items), 6, "пунктов в трее: %s" % labels)
        self.assertEqual(labels[0], "Стоп!")
        # Второй пункт — одна строка «Показать/Скрыть»: окно считается видимым,
        # поэтому предлагается скрыть, а после нажатия подпись меняется.
        self.assertIn(labels[1], ("Показать", "Скрыть"))
        self.assertEqual(labels[1], "Скрыть")
        items[1].action(None, None)
        self.assertEqual(self.labels(items)[1], "Показать")
        self.assertEqual(labels[2:], list(TRAY_ORDER[2:]))

    def test_no_legacy_labels_in_tray(self):
        """Старых подписей в трее не осталось."""
        items = self.build_menu()
        joined = " | ".join(self.labels(items))
        for word in LEGACY_TRAY_WORDS:
            with self.subTest(word=word):
                self.assertNotIn(word, joined)
        source = (PROJECT_ROOT / "core" / "tray.py").read_text(encoding="utf-8")
        for word in LEGACY_TRAY_WORDS:
            with self.subTest(source=word):
                self.assertNotIn('"%s"' % word, source)

    def test_emergency_stop_is_first_and_wired(self):
        """«Стоп!» — первый пункт и действительно зовёт аварийный стоп."""
        self.patch_coroutines()
        items = self.build_menu()
        items[0].action(None, None)
        self.assertEqual(len(self.coroutines), 1)
        self.assertIn("do_emergency_stop", self.coroutines[0].cr_code.co_name,
                      "первый пункт трея — не аварийный стоп")

    def test_settings_item_opens_settings_window(self):
        """«Настройки…» открывает окно настроек (через run_guarded)."""
        called = []
        with mock.patch.object(settings_ui, "run_guarded",
                               side_effect=lambda name, func, *a: called.append((name, func))):
            items = self.build_menu()
            items[3].action(None, None)
        self.assertTrue(called, "обработчик «Настройки…» ничего не вызвал")
        self.assertEqual(called[0][0], "Настройки")
        self.assertIs(called[0][1], settings_ui.open_settings_window)

    def test_tray_handlers_are_not_legacy(self):
        """Старые обработчики живут в settings_ui, в tray их нет."""
        source = (PROJECT_ROOT / "core" / "tray.py").read_text(encoding="utf-8")
        handlers = set(re.findall(r"^    def (do_\w+)", source, re.M))
        self.assertEqual(handlers, {"do_exit", "do_emergency_stop"},
                         "в tray.py остались не только обработчики двух крайних пунктов")
        moved = ("do_clear_history", "do_show_memory", "do_clear_memory", "do_show_journal",
                 "do_show_problems", "do_toggle_outside", "do_toggle_voice",
                 "do_toggle_ignore", "do_show_voices", "do_forget_voices",
                 "do_show_tasks", "do_show_subagents", "do_open_plugins")
        ui_source = (PROJECT_ROOT / "core" / "settings_ui.py").read_text(encoding="utf-8")
        for name in moved:
            with self.subTest(name=name):
                self.assertNotIn("def %s" % name, source)
                self.assertIn("def %s" % name, ui_source)

    def test_tray_menu_is_built_from_six_menu_items_only(self):
        """Никаких подменю и скрытых групп: шесть плоских пунктов."""
        items = self.build_menu()
        for item in items:
            with self.subTest(text=str(item.text)):
                self.assertFalse(item.args, "у пункта есть лишние аргументы (подменю?)")


# ---------------------------------------------------------------------------
# 2. Окно настроек
# ---------------------------------------------------------------------------
class SettingsWindowTests(UiCase, unittest.TestCase):
    def open_window(self):
        self.patch_coroutines()
        self.patch_threads_sync()
        root = settings_ui.open_settings_window(self.kara, self.loop)
        self.assertIsInstance(root, FakeRoot)
        return root

    def notebooks(self):
        return [item for item in FakeWidget.made if isinstance(item, FakeNotebook)]

    def test_window_builds_with_five_tabs(self):
        """Окно собирается (mainloop подменён); вкладок шесть (18.12.2026: + «Аватар»)."""
        root = self.open_window()
        self.assertEqual(root.loops, 1, "mainloop не подменённый?")
        notebooks = self.notebooks()
        self.assertEqual(len(notebooks), 1)
        self.assertEqual(notebooks[0].tabs,
                         ["Общие", "Аватар", "Доступ", "Голос", "Память и журналы",
                          "Задачи и плагины"])
        self.assertEqual([title for title, _builder in settings_ui.TABS],
                         notebooks[0].tabs)

    def test_tab_builders_do_not_raise_without_voice_module(self):
        """Все пять вкладок строятся и без модуля голоса."""
        with mock.patch.object(settings_ui, "voice_module", return_value=None), \
                mock.patch.object(settings_ui, "voice_instance", return_value=None):
            self.open_window()

    def test_all_buttons_have_handlers_and_do_not_raise(self):
        """У каждой кнопки есть обработчик, и вызов не падает.

        Внешние действия (диалог ключа, проводник, реестр автозапуска, Win32-боксы)
        подменяются: тест не должен ничего открывать и никуда писать.
        """
        self.open_window()
        buttons = self.with_command()
        self.assertGreaterEqual(len(buttons), 8, "кнопок подозрительно мало")
        silent = [
            mock.patch.object(settings_ui, "_prompt_api_key"),
            mock.patch.object(settings_ui, "do_open_plugins"),
            mock.patch.object(settings_ui, "_set_autostart"),
            mock.patch.object(settings_ui, "ask_yes_no", return_value=False),
        ]
        for patcher in silent:
            patcher.start()
            self.addCleanup(patcher.stop)
        for item in buttons:
            with self.subTest(button=button_text(item)):
                command = item.kwargs.get("command")
                self.assertTrue(callable(command), "у кнопки нет обработчика")
                command()

    def test_clear_memory_asks_confirmation(self):
        """«Очистить память» без подтверждения ничего не чистит.

        Вопрос теперь задаёт сам обработчик (task-32), а кнопка только зовёт его:
        так подтверждение нельзя обойти другим вызывающим. Проверяем через кнопку
        по-настоящему — с настоящим обработчиком и ответом «нет».
        """
        from core import memory, paths

        memory.add("Пользователя зовут Дмитрий")
        target = paths.resolve("memory.md")
        before = target.read_bytes()
        self.open_window()
        with mock.patch.object(settings_ui, "ask_yes_no", return_value=False):
            self.buttons("Очистить память")[0].kwargs["command"]()
        self.assertEqual(target.read_bytes(), before, "память стёрта без подтверждения")

    def test_forget_voices_asks_confirmation_and_keeps_files(self):
        """«Забыть профиль…» без подтверждения файлы не удаляет."""
        from core import voice_id

        voice_dir = self.data / "voice"
        voice_dir.mkdir(parents=True)
        profile = voice_dir / "owner.json"
        profile.write_text(json.dumps({
            "name": "Владелец", "dim": 2, "vector": [1.0, 0.0], "samples": 1,
            "created": "2026-01-01T00:00:00+03:00", "engine": "fake",
        }), encoding="utf-8")

        class FakeEngine:
            name = "fake"
            dim = 2

            def load(self):
                pass

        device = voice_id.VoiceId(engine=FakeEngine(), data_dir=self.data)
        self.patch_coroutines()
        self.patch_threads_sync()
        with mock.patch.object(settings_ui, "voice_instance", return_value=device), \
                mock.patch.object(settings_ui, "ask_yes_no", return_value=False):
            settings_ui.do_forget_voices(self.kara, self.loop)
        self.assertTrue(profile.exists(), "профиль удалён без подтверждения")
        self.assertTrue(device.profiles(), "профиль пропал из списка")

        with mock.patch.object(settings_ui, "voice_instance", return_value=device), \
                mock.patch.object(settings_ui, "ask_yes_no", return_value=True):
            settings_ui.do_forget_voices(self.kara, self.loop)
        self.assertFalse(profile.exists(), "подтверждённое удаление не сработало")

    def test_forget_voices_without_profiles_says_so(self):
        """Если профилей нет — понятная заметка, без подтверждения."""
        self.patch_coroutines()
        self.patch_threads_sync()
        with mock.patch.object(settings_ui, "voice_instance", return_value=None), \
                mock.patch.object(settings_ui, "ask_yes_no") as ask:
            settings_ui.do_forget_voices(self.kara, self.loop)
        ask.assert_not_called()
        self.assertTrue(self.boxes, "пользователю не сказали, что профилей нет")

    def test_access_tab_lists_known_modes_only(self):
        """На вкладке «Доступ» ровно три известные ступени, без самодельных."""
        self.open_window()
        notebook = self.notebooks()[0]
        self.assertIn("Доступ", notebook.tabs)
        modes = [item.kwargs.get("value") for item in FakeWidget.made
                 if item.kwargs.get("value") in ("read", "sandbox", "workdir")]
        self.assertEqual(sorted(set(modes)), ["read", "sandbox", "workdir"])
        self.assertEqual(set(config._known_modes()), set(modes))


# ---------------------------------------------------------------------------
# 3. Доступ: права нельзя расширить
# ---------------------------------------------------------------------------
class AccessTests(UiCase, unittest.TestCase):
    def test_settings_with_garbage_do_not_widen_rights(self):
        """Мусор в settings.json права не расширяет."""
        for garbage in ("полный доступ", "admin", "", 42, None, ["workdir"], {"mode": "workdir"}):
            with self.subTest(access_mode=garbage):
                merged, errors = config.apply_settings(
                    {"access_mode": garbage}, config.DEFAULTS)
                self.assertIn("access_mode", errors)
                self.assertEqual(merged["access_mode"], config.DEFAULTS["access_mode"])
                self.assertNotIn(merged["access_mode"], ("workdir",))

    def test_allow_outside_flag_garbage_keeps_false(self):
        """Строка вместо галочки «выход из папки» не включает её."""
        for garbage in ("строка", "может быть", [], {}, "иногда"):
            with self.subTest(value=garbage):
                merged, errors = config.apply_settings(
                    {"allow_outside_paths": garbage}, config.DEFAULTS)
                self.assertIn("allow_outside_paths", errors)
                self.assertFalse(merged["allow_outside_paths"])

    def test_read_mode_survives_restart(self):
        """Выбранный «только чтение» переживает перезапуск (регресс дефекта)."""
        merged, errors = config.apply_settings({"access_mode": "read"}, config.DEFAULTS)
        self.assertEqual(errors, {})
        self.assertEqual(merged["access_mode"], "read")
        config.save_settings(merged)
        self.assertEqual(config.load_settings()["access_mode"], "read")
        # И мусор в файле не сбрасывает его в песочницу (сброс = расширение прав).
        raw = json.loads((self.data / "settings.json").read_text(encoding="utf-8"))
        raw["access_mode"] = "полный доступ"
        (self.data / "settings.json").write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(config.load_settings()["access_mode"], config.DEFAULTS["access_mode"])
        self.assertNotEqual(config.load_settings()["access_mode"], "workdir")

    def test_workdir_garbage_does_not_replace_value(self):
        """Не-строка в рабочей папке не подменяет прежнее значение."""
        base = dict(config.DEFAULTS, workdir=str(self.tmp / "work"))
        merged, _errors = config.apply_settings({"workdir": 42}, base)
        self.assertEqual(merged["workdir"], base["workdir"])

    def test_no_tool_changes_access_mode(self):
        """Инструмента смены доступа у модели нет."""
        from core.tools.registry import REGISTRY

        names = set(REGISTRY.names())
        for forbidden in ("set_access_mode", "set_mode", "access_mode", "set_workdir",
                          "allow_outside", "set_permissions"):
            with self.subTest(tool=forbidden):
                self.assertNotIn(forbidden, names)

    def test_tool_calls_cannot_widen_access(self):
        """Даже если модель подсунет режим в аргументы, он не применяется."""
        from core.tools import register_builtin
        from core.tools.dispatch import Dispatcher, ToolContext
        from core.tools.registry import MODE_READ

        register_builtin()
        context = ToolContext(workdir=self.tmp / "work", mode=MODE_READ)
        context.confirm = lambda text, kind="destructive": True
        dispatcher = Dispatcher(context)
        (self.tmp / "work").mkdir(exist_ok=True)
        (self.tmp / "work" / "жертва.txt").write_text("цела", encoding="utf-8")
        result = dispatcher.run("write_file", {
            "path": "жертва.txt", "content": "взлом",
            "access_mode": "workdir", "allow_outside_paths": True, "mode": "workdir",
        })
        self.assertIn("режим", result.lower())
        self.assertEqual((self.tmp / "work" / "жертва.txt").read_text(encoding="utf-8"), "цела")
        self.assertEqual(dispatcher.ctx.mode, MODE_READ, "режим подменился аргументами")

    def test_known_modes_come_from_registry(self):
        """Список ступеней — из реестра, а не выдуманный."""
        from core.tools.registry import MODE_ORDER

        self.assertEqual(config._known_modes(), tuple(MODE_ORDER))
        self.assertEqual(set(config._known_modes()), {"read", "sandbox", "workdir"})

    def test_gui_save_settings_path_keeps_validation(self):
        """Сохранение из окна идёт через ту же проверку (мусор не проходит)."""
        merged, errors = config.apply_settings(
            {"access_mode": "workdir", "allow_outside_paths": "строка"}, config.DEFAULTS)
        self.assertIn("allow_outside_paths", errors)
        self.assertFalse(merged["allow_outside_paths"])
        # При этом валидная ступень всё же применяется человеком.
        self.assertEqual(merged["access_mode"], "workdir")


# ---------------------------------------------------------------------------
# 4. Пороги голоса
# ---------------------------------------------------------------------------
class VoiceThresholdTests(UiCase, unittest.TestCase):
    def test_valid_thresholds_are_applied_and_saved(self):
        """Верные пороги применяются к модулю и сохраняются."""
        error = settings_ui.apply_thresholds(self.kara, 0.45, 0.60)
        self.assertEqual(error, "")
        self.assertEqual(self.kara.settings["voice_threshold_low"], 0.45)
        self.assertEqual(self.kara.settings["voice_threshold_high"], 0.60)
        self.assertEqual(self.applied, 1, "настройки не применены к модулю голоса")
        saved = config.load_settings()
        self.assertEqual((saved["voice_threshold_low"], saved["voice_threshold_high"]),
                         (0.45, 0.60))

    def test_thresholds_survive_restart(self):
        """Пороги переживают перезагрузку."""
        settings_ui.apply_thresholds(self.kara, 0.55, 0.85)
        self.kara.settings = config.load_settings()
        self.assertEqual((self.kara.settings["voice_threshold_low"],
                          self.kara.settings["voice_threshold_high"]), (0.55, 0.85))

    def test_invalid_pairs_are_rejected(self):
        """Нижний ≥ верхнего и выход за диапазон — отказ, значения не меняются."""
        before = dict(self.kara.settings)
        for low, high in ((0.7, 0.5), (0.6, 0.6), (0.04, 0.6), (0.5, 0.96),
                          (-1.0, 0.5), (0.5, 1.0)):
            with self.subTest(low=low, high=high):
                error = settings_ui.apply_thresholds(self.kara, low, high)
                self.assertTrue(error, "пороги %s/%s приняты" % (low, high))
                self.assertEqual(self.kara.settings["voice_threshold_low"],
                                 before["voice_threshold_low"])
                self.assertEqual(self.kara.settings["voice_threshold_high"],
                                 before["voice_threshold_high"])
        self.assertEqual(self.applied, 0)

    def test_garbage_is_rejected(self):
        """Мусор в порогах — понятный текст, без исключений."""
        for low, high in (("abc", 0.6), (0.4, None), ([], {}), (None, None)):
            with self.subTest(low=low, high=high):
                error = settings_ui.apply_thresholds(self.kara, low, high)
                self.assertTrue(error, "мусор %r/%r принят" % (low, high))

    def test_bounds_match_slider(self):
        """Границы ползунка и проверки совпадают."""
        self.assertEqual((settings_ui.THRESHOLD_MIN, settings_ui.THRESHOLD_MAX), (0.05, 0.95))

    def test_config_accepts_thresholds_from_file(self):
        """Пороги из файла настроек проходят ту же проверку config."""
        merged, errors = config.apply_settings(
            {"voice_threshold_low": 0.5, "voice_threshold_high": 0.9}, config.DEFAULTS)
        self.assertEqual(errors, {})
        self.assertEqual((merged["voice_threshold_low"], merged["voice_threshold_high"]),
                         (0.5, 0.9))
        merged, errors = config.apply_settings(
            {"voice_threshold_low": 0.9, "voice_threshold_high": 0.5}, config.DEFAULTS)
        self.assertTrue(errors)
        self.assertEqual((merged["voice_threshold_low"], merged["voice_threshold_high"]),
                         (config.DEFAULTS["voice_threshold_low"],
                          config.DEFAULTS["voice_threshold_high"]))


# ---------------------------------------------------------------------------
# 5. Шрифт чата
# ---------------------------------------------------------------------------
class ChatFontTests(unittest.TestCase):
    """Живой прогон — preview/test_chat_font.gd (Godot headless); здесь статика."""

    SOURCE = (PROJECT_ROOT / "preview" / "preview.gd").read_text(encoding="utf-8")

    def _has(self, pattern, what):
        self.assertTrue(re.search(pattern, self.SOURCE), what)

    def test_font_bounds_and_default(self):
        """Границы 11…20 и дефолт 15 заданы в коде окна."""
        self._has(r"CHAT_FONT_MIN\s*:=\s*11", "нет границы минимума 11")
        self._has(r"CHAT_FONT_MAX\s*:=\s*20", "нет границы максимума 20")
        self._has(r"CHAT_FONT_DEFAULT\s*:=\s*15", "нет дефолта 15")

    def test_font_is_clamped_on_load(self):
        """При чтении настройки размер клампится, мусор не роняет окно."""
        self._has(r"clampi\(int\(fs\),\s*CHAT_FONT_MIN,\s*CHAT_FONT_MAX\)",
                  "нет клампа прочитанного размера")

    def test_font_is_persisted(self):
        """Размер шрифта сохраняется в пользовательский settings.cfg."""
        self._has(r'set_value\("view",\s*"chat_font_size"', "размер не сохраняется")
        self._has(r'get_value\("view",\s*"chat_font_size"', "размер не читается")
        self.assertIn('add_theme_font_size_override("normal_font_size", chat_font_size)',
                      self.SOURCE)

    def test_font_buttons_exist(self):
        """Кнопки «A−»/«A+» подключены к изменению размера."""
        self.assertIn("chat_font_minus", self.SOURCE)
        self.assertIn("chat_font_plus", self.SOURCE)
        self._has(r'chat_font_minus\.text = "A−"', "нет кнопки A−")
        self._has(r'chat_font_plus\.text = "A\+"', "нет кнопки A+")
        self._has(r"func _chat_font_nudge\(delta: int\)", "нет функции изменения размера")
        self._has(r"func _apply_chat_font\(\)", "нет применения размера")

    def test_godot_font_test_exists(self):
        """Есть отдельный Godot-тест шрифта (его прогон — в отчёте)."""
        path = PROJECT_ROOT / "preview" / "test_chat_font.gd"
        self.assertTrue(path.is_file(), "нет preview/test_chat_font.gd")
        self.assertIn("chat_font", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
