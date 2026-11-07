"""Оставшиеся поверхности ядра: трей, ключ API, автозапуск, логирование.

Всё без сети, звука и без видимых окон: меню трея строится на фейковом pystray,
диалог ввода ключа подменяется, автозапуск проверяется в реестре и возвращается
в исходное состояние.
"""

import asyncio
import logging
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import apikey, log, paths, secret, tray, version  # noqa: E402


class FakeBridge:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


class FakeLlm:
    def __init__(self):
        self.cleared = 0
        self.key = ""

    def clear_history(self):
        self.cleared += 1

    def set_key(self, key):
        self.key = key


class FakeKara:
    def __init__(self):
        self.bridge = FakeBridge()
        self.llm = FakeLlm()
        self.settings = {"ptt_key": "f9", "see_hotkey": "f10", "clip_hotkey": "f8", "chat_key": "c"}
        self._events = None


class TrayTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _kara_testbase.KaraTestCase.setUp(self)
        # Иконка трея берётся из PROJECT_ROOT — копируем настоящую в проект-заглушку.
        icon_dir = self.project / "assets" / "icon"
        icon_dir.mkdir(parents=True, exist_ok=True)
        source = _kara_testbase.PROJECT_ROOT / "assets" / "icon" / "tray_icon.png"
        shutil.copy2(source, icon_dir / "tray_icon.png")

    async def asyncTearDown(self):
        _kara_testbase.KaraTestCase.tearDown(self)

    def test_about_text_has_version_and_keys(self):
        text = tray.build_about_text({"ptt_key": "f9", "see_hotkey": "f10", "clip_hotkey": "f8", "chat_key": "v"})
        self.assertIn(version.VERSION, text, "в «О программе» нет версии")
        for fragment in ("F9", "F10", "F8", "V"):
            self.assertIn(fragment, text, "нет подсказки про %s" % fragment)
        self.assertIn("API-ключ", text)

    def test_autostart_command_points_to_project(self):
        command = tray.autostart_command()
        self.assertIn("start_kara.ps1", command)
        self.assertIn(str(self.project), command)
        self.assertNotIn("F:\\Кара", command, "остался жёсткий путь")

    def test_autostart_registry_roundtrip_restores_previous_state(self):
        import winreg

        previous = None
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, tray.RUN_KEY) as key:
                previous, _ = winreg.QueryValueEx(key, tray.APP_NAME)
        except OSError:
            previous = None

        try:
            tray.set_autostart(True)
            self.assertTrue(tray.autostart_enabled())
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, tray.RUN_KEY) as key:
                value, _ = winreg.QueryValueEx(key, tray.APP_NAME)
            self.assertEqual(value, tray.autostart_command())
            tray.set_autostart(False)
            self.assertFalse(tray.autostart_enabled())
        finally:
            # Возвращаем как было: у пользователя мог быть свой автозапуск.
            if previous is None:
                tray.set_autostart(False)
            else:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, tray.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, tray.APP_NAME, 0, winreg.REG_SZ, previous)
            self.assertEqual(tray.autostart_enabled(), previous is not None)

    async def test_tray_menu_has_exactly_six_items(self):
        """Трей — ровно шесть строк, «Стоп!» первой: аварийный стоп в один клик."""
        menu, _kara = self.build_tray()
        labels = [str(item.text) for item in menu]
        self.assertEqual(len(labels), 6, "в трее должно быть ровно шесть пунктов: %s" % labels)
        self.assertEqual(labels[0], "Стоп!", "«Стоп!» обязан быть первым пунктом")
        self.assertIn(labels[1], ("Показать", "Скрыть"), "одна строка про окно: %s" % labels[1])
        self.assertEqual(
            labels[2:],
            ["Диалог с Карой…", "Настройки…", "О программе…", "Выход"],
        )
        # Всё остальное переехало в окно «Настройки…» — на верхнем уровне этого нет.
        for gone in (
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
        ):
            self.assertNotIn(gone, labels, "пункт «%s» должен был переехать в настройки" % gone)

    async def test_tray_items_do_their_jobs(self):
        menu, kara = self.build_tray()
        items = {str(item.text): item for item in menu}

        items["Диалог с Карой…"](None)
        await asyncio.sleep(0.05)
        self.assertIn({"type": "command", "command": "chat_open"}, kara.bridge.sent)

        # «Показать/Скрыть» — одна динамическая строка: подпись отражает состояние.
        toggle = [item for item in menu if str(item.text) in ("Показать", "Скрыть")][0]
        before = str(toggle.text)
        toggle(None)
        await asyncio.sleep(0.05)
        self.assertIn({"type": "command", "command": "toggle"}, kara.bridge.sent)
        self.assertNotEqual(str(toggle.text), before, "подпись не отражает состояние окна")

        items["Выход"](SimpleNamespace(stop=lambda: None))
        await asyncio.sleep(0.05)
        self.assertEqual(kara._events.get_nowait(), "quit", "выход не приводит к завершению")

    async def test_memory_and_journal_handlers_moved_to_settings(self):
        """Память и журналы переехали в окно настроек: обработчики на месте."""
        from core import settings_ui

        kara = FakeKara()
        kara._events = asyncio.Queue()
        loop = asyncio.get_running_loop()
        settings_ui.do_clear_history(kara, loop)
        await asyncio.sleep(0.2)
        self.assertGreaterEqual(kara.llm.cleared, 1, "история не очищена")

    def build_tray(self, kara=None):
        """Собирает меню трея на фейковой иконке и возвращает (menu, kara)."""
        import pystray

        kara = kara if kara is not None else FakeKara()
        kara._events = asyncio.Queue()
        loop = asyncio.get_running_loop()
        captured = {}

        class FakeIcon:
            def __init__(self, name, image, title, menu):
                captured["menu"] = menu
                captured["title"] = title

            def run(self, setup=None):
                return None

        with mock.patch.object(pystray, "Icon", FakeIcon), mock.patch(
            "threading.Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})()
        ):
            tray.start_tray(kara, loop)
        self.assertIsNotNone(captured.get("menu"), "меню трея не собрано")
        return captured["menu"], kara


class ApiKeyTests(_kara_testbase.KaraTestCase):
    def test_store_and_read_key_via_dpapi(self):
        self.assertEqual(apikey.read_key(), "", "ключ не должен откуда-то браться в чистом каталоге")
        apikey.save_key("sk-test-value-1234567890")
        self.assertTrue(secret.key_path().exists())
        self.assertEqual(apikey.read_key(), "sk-test-value-1234567890")
        secret.clear_key()
        self.assertEqual(apikey.read_key(), "")

    def test_prompt_and_apply_validates_and_saves(self):
        kara = FakeKara()
        with mock.patch.object(apikey, "_dialog", lambda: "sk-from-dialog"), mock.patch.object(
            apikey, "_alert"
        ) as alert, mock.patch.object(
            apikey, "validate_key", lambda loop, key: asyncio.sleep(0, result=(True, ""))
        ):
            apikey.prompt_and_apply(kara, None)
        self.assertEqual(secret.load_key(), "sk-from-dialog", "ключ не сохранён")
        self.assertEqual(kara.llm.key, "sk-from-dialog", "ключ не передан в модель")
        alert.assert_called_once()

    def test_prompt_and_apply_keeps_key_on_rejection(self):
        kara = FakeKara()
        with mock.patch.object(apikey, "_dialog", lambda: "sk-bad-key-1234567890"), mock.patch.object(
            apikey, "_alert"
        ) as alert, mock.patch.object(
            apikey, "validate_key", lambda loop, key: asyncio.sleep(0, result=(False, "401"))
        ):
            apikey.prompt_and_apply(kara, None)
        self.assertEqual(secret.load_key(), "", "отвергнутый ключ не должен сохраняться")
        self.assertEqual(kara.llm.key, "")
        self.assertIn("не принят", alert.call_args[0][0].lower())


class LoggingTests(_kara_testbase.KaraTestCase):
    def test_setup_creates_rotating_file_handler(self):
        with mock.patch.object(log, "_CONFIGURED", False):
            log.setup()
        handlers = [h for h in logging.getLogger().handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
        self.assertTrue(handlers, "нет файлового обработчика с ротацией")
        handler = handlers[0]
        self.assertEqual(handler.maxBytes, 5 * 1024 * 1024)
        self.assertEqual(handler.backupCount, 3)
        self.assertTrue(Path(handler.baseFilename).is_relative_to(self.logdir))
        logging.getLogger("kara.test").info("проверка записи: символ × и кириллица")
        for h in handlers:
            h.flush()
        self.assertIn("×", Path(handler.baseFilename).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
