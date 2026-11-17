"""Видимость окна: окно отчитывается ядру состоянием shown/hidden/minimized.

Зачем: 08.11.2026 утром визуализация Кары «пропала» — окно оказалось СВЁРНУТЫМ
(Win+D или кнопка в панели задач), при живом ядре, стороже и мосте. Ядро об этом
не знало вовсе: подпись трея складывалась из собственной памяти трея, в журнале
следа не было, а вернуть окно было нечем.

Теперь окно присылает сообщение `visibility` (окно → ядро), ядро кладёт
состояние в `kara.window_visible` (его читает трей) и пишет переход в журнал.

Негативный контроль: `test_dispatch_reaches_the_handler` — если ветку visibility
из `handle_gui` убрать, состояние окна до обработчика не дойдёт и тест упадёт.
"""

import asyncio
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import main as main_mod  # noqa: E402
from core import tray  # noqa: E402

#: Ожидаемые подписи трея: «Показать», когда Кары не видно (в том числе свёрнута).
LABEL_SHOW = "Показать"
LABEL_HIDE = "Скрыть"


class FakeBridge:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


def make_kara() -> "main_mod.Kara":
    """Инстанс без конструктора: нужны только поля состояния окна."""
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.bridge = FakeBridge()
    kara._events = None
    kara._keys = None
    kara.settings = {}
    kara.window_visible = None
    kara.window_state = None
    return kara


class VisibilityMessageTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _kara_testbase.KaraTestCase.setUp(self)

    async def test_states_set_the_flag(self):
        kara = make_kara()
        for state, expected in (
            ("shown", True),
            ("hidden", False),
            ("minimized", False),
            ("shown", True),
        ):
            await kara.handle_gui({"type": "visibility", "state": state})
            self.assertEqual(
                kara.window_visible,
                expected,
                "состояние %r не отразилось в kara.window_visible" % state,
            )
            self.assertEqual(kara.window_state, state)

    async def test_minimized_counts_as_not_visible(self):
        """Свёрнутое окно — это «не видно»: трей обязан предлагать «Показать»."""
        kara = make_kara()
        await kara.handle_gui({"type": "visibility", "state": "shown"})
        self.assertTrue(kara.window_visible)
        await kara.handle_gui({"type": "visibility", "state": "minimized"})
        self.assertFalse(kara.window_visible)

    async def test_unknown_state_does_not_lie(self):
        kara = make_kara()
        await kara.handle_gui({"type": "visibility", "state": "shown"})
        for garbage in ("", "висело", None, 42, ["hidden"]):
            await kara.handle_gui({"type": "visibility", "state": garbage})
        self.assertTrue(kara.window_visible, "мусор в состоянии окна не должен менять флаг")
        self.assertEqual(kara.window_state, "shown")

    async def test_transitions_are_logged(self):
        kara = make_kara()
        with mock.patch.object(main_mod._log, "info") as info:
            await kara.handle_gui({"type": "visibility", "state": "hidden"})
            await kara.handle_gui({"type": "visibility", "state": "minimized"})
            await kara.handle_gui({"type": "visibility", "state": "shown"})
        logged = " | ".join(str(call.args[0]) for call in info.call_args_list)
        self.assertIn("скрыто", logged, "переход «окно скрыто» не попал в журнал")
        self.assertIn("свёрнуто", logged, "переход «окно свёрнуто» не попал в журнал")
        self.assertIn("показано", logged, "переход «окно показано» не попал в журнал")

    async def test_repeated_state_does_not_flood_the_log(self):
        kara = make_kara()
        await kara.handle_gui({"type": "visibility", "state": "shown"})
        with mock.patch.object(main_mod._log, "info") as info:
            for _ in range(5):
                await kara.handle_gui({"type": "visibility", "state": "shown"})
        self.assertEqual(info.call_args_list, [], "повтор одного состояния засоряет журнал")

    async def test_dispatch_reaches_the_handler(self):
        """Негативный контроль: без ветки visibility в handle_gui тест падает."""
        kara = make_kara()
        seen = []
        kara._apply_visibility = seen.append
        await kara.handle_gui({"type": "visibility", "state": "hidden"})
        self.assertEqual(seen, ["hidden"], "handle_gui не передал состояние окна обработчику")


class TrayLabelTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _kara_testbase.KaraTestCase.setUp(self)
        # Иконка трея берётся из PROJECT_ROOT — копируем настоящую в проект-заглушку.
        icon_dir = self.project / "assets" / "icon"
        icon_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            _kara_testbase.PROJECT_ROOT / "assets" / "icon" / "tray_icon.png",
            icon_dir / "tray_icon.png",
        )

    def build_tray(self):
        """Собирает меню трея на фейковой иконке и возвращает (menu, kara)."""
        import pystray

        kara = make_kara()
        kara._events = asyncio.Queue()
        loop = asyncio.get_running_loop()
        captured = {}

        class FakeIcon:
            def __init__(self, name, image, title, menu):
                captured["menu"] = menu

            def run(self, setup=None):
                return None

        with mock.patch.object(pystray, "Icon", FakeIcon), mock.patch(
            "threading.Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})()
        ):
            tray.start_tray(kara, loop)
        self.assertIsNotNone(captured.get("menu"), "меню трея не собрано")
        return captured["menu"], kara

    @staticmethod
    def toggle_item(menu):
        items = [item for item in menu if str(item.text) in (LABEL_SHOW, LABEL_HIDE)]
        if not items:
            raise AssertionError("в меню трея нет пункта «Показать/Скрыть»")
        return items[0]

    def test_label_follows_reported_state(self):
        async def scenario():
            menu, kara = self.build_tray()
            item = self.toggle_item(menu)
            # Ядро ещё не знает состояния окна — трей живёт на своей памяти.
            self.assertIn(str(item.text), (LABEL_SHOW, LABEL_HIDE))

            await kara.handle_gui({"type": "visibility", "state": "hidden"})
            self.assertEqual(str(item.text), LABEL_SHOW, "скрытая Кара: трей должен предлагать показать")

            await kara.handle_gui({"type": "visibility", "state": "minimized"})
            self.assertEqual(
                str(item.text),
                LABEL_SHOW,
                "окно свёрнуто — трей обязан предлагать «Показать», а не «Скрыть»",
            )

            await kara.handle_gui({"type": "visibility", "state": "shown"})
            self.assertEqual(str(item.text), LABEL_HIDE, "показанная Кара: трей должен предлагать скрыть")

            # Нажатие пункта отправляет команду окну (toggle работает в обоих
            # режимах — диалоговом и ручном).
            item(None)
            await asyncio.sleep(0.05)
            self.assertIn({"type": "command", "command": "toggle"}, kara.bridge.sent)

        asyncio.run(scenario())

    def test_label_uses_report_even_before_click(self):
        """Подпись — из отчёта окна, а не из прошлого нажатия трея."""

        async def scenario():
            menu, kara = self.build_tray()
            item = self.toggle_item(menu)
            await kara.handle_gui({"type": "visibility", "state": "hidden"})
            item(None)  # нажали «Показать»
            await asyncio.sleep(0.05)
            # Окно ещё не отчиталось «shown» — трей опирается на прошлую память.
            self.assertEqual(str(item.text), LABEL_SHOW)
            # А как только окно отчиталось — подпись это подтверждает.
            await kara.handle_gui({"type": "visibility", "state": "shown"})
            self.assertEqual(str(item.text), LABEL_HIDE)

        asyncio.run(scenario())


class AvatarModeTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Режим окна живёт в настройках, а не только в окне.

    Живая жалоба владельца 17.11.2026: «Кара не исчезает сама когда разговор
    закончен». Причина — сохранённый в окне ручной режим (клавиша M), в котором
    автоскрытие выключено по замыслу. Теперь режим виден и меняется в
    «Настройки…» → «Общие», а окно его слушается.
    """

    async def test_visibility_report_sends_the_mode(self):
        kara = make_kara()
        kara.settings = {"avatar_mode": "manual"}
        await kara.handle_gui({"type": "visibility", "state": "shown"})
        self.assertIn(
            {"type": "command", "command": "mode", "mode": "manual"},
            kara.bridge.sent,
            "окно не получило выбранный режим",
        )

    async def test_default_mode_is_dialog(self):
        kara = make_kara()
        kara.settings = {}
        await kara.handle_gui({"type": "visibility", "state": "shown"})
        self.assertIn({"type": "command", "command": "mode", "mode": "dialog"}, kara.bridge.sent)

    async def test_broken_setting_falls_back_to_dialog(self):
        kara = make_kara()
        kara.settings = {"avatar_mode": "чушь"}
        self.assertEqual(kara.avatar_mode(), "dialog", "мусор не должен выключать автоскрытие")

    async def test_window_switch_updates_the_setting(self):
        """Клавиша M в окне не должна оставлять настройку во лжи."""
        kara = make_kara()
        kara.settings = {"avatar_mode": "dialog"}
        with mock.patch.object(main_mod, "save_settings") as save:
            await kara.handle_gui({"type": "avatar_mode", "mode": "manual"})
        self.assertEqual(kara.settings["avatar_mode"], "manual")
        save.assert_called_once()

    async def test_garbage_mode_is_ignored(self):
        kara = make_kara()
        kara.settings = {"avatar_mode": "dialog"}
        with mock.patch.object(main_mod, "save_settings") as save:
            for garbage in ("", "висел", None, 42, ["manual"]):
                await kara.handle_gui({"type": "avatar_mode", "mode": garbage})
        self.assertEqual(kara.settings["avatar_mode"], "dialog")
        save.assert_not_called()

    async def test_same_mode_is_not_rewritten(self):
        kara = make_kara()
        kara.settings = {"avatar_mode": "dialog"}
        with mock.patch.object(main_mod, "save_settings") as save:
            await kara.handle_gui({"type": "avatar_mode", "mode": "dialog"})
        save.assert_not_called()

    async def test_dispatch_reaches_the_handler(self):
        """Негативный контроль: без ветки avatar_mode в handle_gui тест падает."""
        kara = make_kara()
        seen = []
        kara.note_avatar_mode = seen.append
        await kara.handle_gui({"type": "avatar_mode", "mode": "manual"})
        self.assertEqual(seen, ["manual"], "handle_gui не передал режим обработчику")
