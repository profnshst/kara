"""Тесты сигнала при запросе разрешения (task-38).

Настоящего звука нет: `winsound` подменяется заглушкой-счётчиком, а `sounddevice`
и `core/audio` — стражем: если кто-то позовёт `sd.play`/`sd.stop`, тест упадёт
(проект дважды падал с 0xc0000005 именно из-за PortAudio).
"""

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import config  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import settings_ui  # noqa: E402


class FakeBridge:
    """Мост-двойник: запоминает отправленное и умеет отвечать на подтверждение."""

    def __init__(self, clients: bool = True):
        self.sent = []
        self._clients = clients
        self.on_send = None

    def has_clients(self) -> bool:
        return self._clients

    async def send(self, payload: dict) -> None:
        self.sent.append(payload)
        if self.on_send is not None:
            self.on_send(payload)


class BeepRecorder:
    """Заглушка winsound: считает вызовы, умеет «задуматься» и «сломаться»."""

    def __init__(self, delay: float = 0.0, fail: bool = False):
        self.calls = 0
        self.delay = delay
        self.fail = fail

    def MessageBeep(self, *args):
        self.calls += 1
        if self.fail:
            raise OSError("звука нет")
        if self.delay:
            time.sleep(self.delay)


class ConfirmSoundTestCase(_kara_testbase.KaraTestCase):
    def setUp(self):
        super().setUp()
        self.beep = BeepRecorder()
        patcher = mock.patch.dict(sys.modules, {"winsound": self.beep})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_kara(self, bridge=None, settings=None):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.bridge = bridge if bridge is not None else FakeBridge()
        kara._loop = None
        kara._confirm_waiters = {}
        kara.settings = dict(config.DEFAULTS)
        kara.settings.update(settings or {})
        return kara

    def wait_beeps(self, count: int = 1, timeout: float = 1.0) -> bool:
        """Ждём сигнал: он звучит в отдельном потоке, чтобы не держать цикл."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.beep.calls >= count:
                return True
            time.sleep(0.01)
        return False

    async def run_confirm(self, kara, text="Записать файл?", kind="destructive", timeout=0.3):
        """Запускает запрос и отвечает «разрешаю», как это сделает окно."""
        bridge = kara.bridge
        task = asyncio.ensure_future(kara._confirm_async(text, kind, timeout))
        await asyncio.sleep(0.05)
        request = next(item for item in bridge.sent if item.get("type") == "confirm_request")
        kara._resolve_confirm({"id": request["id"], "ok": True})
        return await task


class BeepTests(ConfirmSoundTestCase, unittest.IsolatedAsyncioTestCase):
    async def test_one_beep_per_request(self):
        kara = self.make_kara()
        kara._loop = asyncio.get_running_loop()
        self.assertTrue(await self.run_confirm(kara))
        self.assertTrue(self.wait_beeps(1), "сигнала не было")
        await asyncio.sleep(0.05)
        self.assertEqual(self.beep.calls, 1, "сигнал должен быть ровно один на запрос")

    async def test_no_beep_when_setting_off(self):
        kara = self.make_kara(settings={"confirm_sound": False})
        kara._loop = asyncio.get_running_loop()
        self.assertTrue(await self.run_confirm(kara))
        time.sleep(0.05)
        self.assertEqual(self.beep.calls, 0, "при выключенной настройке звука нет")

    async def test_garbage_setting_counts_as_enabled(self):
        for junk in ("может быть", 42, None, []):
            with self.subTest(junk=junk):
                kara = self.make_kara(settings={"confirm_sound": junk})
                self.assertTrue(kara._confirm_sound_enabled(), junk)

    async def test_garbage_setting_still_beeps(self):
        kara = self.make_kara(settings={"confirm_sound": "может быть"})
        kara._loop = asyncio.get_running_loop()
        await self.run_confirm(kara)
        self.assertTrue(self.wait_beeps(1), "мусор трактуется как «включено»")

    async def test_auto_approved_action_is_silent(self):
        """Когда человека не спрашивают, сигнала быть не должно."""
        kara = self.make_kara()
        kara._user_asked = True
        self.assertTrue(kara.request_confirm("Записать файл?", "file_write", 1.0))
        time.sleep(0.05)
        self.assertEqual(self.beep.calls, 0, "автоодобрение не должно пищать")

    async def test_no_window_is_silent(self):
        """Панель не показана (окно не подключено) — и сигнала нет."""
        kara = self.make_kara(FakeBridge(clients=False))
        self.assertFalse(kara.request_confirm("Записать файл?", "destructive", 1.0))
        time.sleep(0.05)
        self.assertEqual(self.beep.calls, 0)

    async def test_hidden_window_still_beeps(self):
        """Окно скрыто или прозрачно для кликов — панель всё равно показывается."""
        bridge = FakeBridge()
        kara = self.make_kara(bridge)
        kara._loop = asyncio.get_running_loop()
        kara.window_visible = False  # скрытое окно: клиент моста на месте
        await self.run_confirm(kara)
        self.assertTrue(self.wait_beeps(1))

    async def test_beep_does_not_block_the_request(self):
        """Даже если системный звук «задумается», запрос уходит сразу."""
        # Задержка звука заведомо больше границы проверки: так «блокировались на
        # звуке» видно даже на медленной машине (раньше звук 0.5 с и граница 0.3 с).
        self.beep.delay = 1.0
        kara = self.make_kara()
        kara._loop = asyncio.get_running_loop()
        started = time.monotonic()
        task = asyncio.ensure_future(kara._confirm_async("Записать файл?", "destructive", 0.3))
        await asyncio.sleep(0.05)
        self.assertTrue(kara.bridge.sent, "панель не ушла в окно")
        self.assertLess(time.monotonic() - started, 0.5,
                        "звук задержал запрос (ждали %.2f с при звуке %.1f с)"
                        % (time.monotonic() - started, self.beep.delay))
        kara._resolve_confirm({"id": kara.bridge.sent[0]["id"], "ok": True})
        self.assertTrue(await task)

    async def test_object_without_settings_is_silent(self):
        """Тесты и встраивание собирают Kara без настроек — там звука нет.

        У настоящего ядра settings всегда есть (Kara.__init__ → load_settings),
        поэтому на продукт это не влияет; зато набор тестов не пищит.
        """
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.bridge = FakeBridge()
        kara._loop = asyncio.get_running_loop()
        kara._confirm_waiters = {}
        self.assertFalse(kara._confirm_sound_enabled())
        await self.run_confirm(kara)
        time.sleep(0.05)
        self.assertEqual(self.beep.calls, 0)

    async def test_missing_winsound_is_quiet(self):
        with mock.patch.dict(sys.modules, {"winsound": None}):
            main_mod.confirm_beep()
            time.sleep(0.05)
        self.assertEqual(self.beep.calls, 0, "без winsound — тихий no-op")

    async def test_beep_failure_is_swallowed(self):
        self.beep.fail = True
        main_mod.confirm_beep()  # не бросает
        self.assertTrue(self.wait_beeps(1), "попытка сигнала была")
        time.sleep(0.05)

    async def test_no_sounddevice_calls(self):
        """sd.play/sd.stop запрещены: проект падал с 0xc0000005."""
        def boom(*args, **kwargs):
            raise AssertionError("PortAudio нельзя: sd.play/sd.stop под запретом")

        with mock.patch("sounddevice.play", boom), mock.patch(
            "sounddevice.stop", boom
        ), mock.patch("core.audio.play", boom), mock.patch("core.audio.stop", boom):
            kara = self.make_kara()
            kara._loop = asyncio.get_running_loop()
            self.assertTrue(await self.run_confirm(kara))
            self.assertTrue(self.wait_beeps(1))


class SettingTests(ConfirmSoundTestCase, unittest.TestCase):
    def test_default_is_on(self):
        self.assertIs(config.DEFAULTS["confirm_sound"], True)

    def test_apply_settings_accepts_flags(self):
        merged, errors = config.apply_settings({"confirm_sound": False})
        self.assertEqual(errors, {})
        self.assertIs(merged["confirm_sound"], False)
        merged, errors = config.apply_settings({"confirm_sound": "да"})
        self.assertEqual(errors, {})
        self.assertIs(merged["confirm_sound"], True)

    def test_apply_settings_rejects_junk_but_keeps_value(self):
        base = dict(config.DEFAULTS)
        base["confirm_sound"] = False
        merged, errors = config.apply_settings({"confirm_sound": "может быть"}, base)
        self.assertIn("confirm_sound", errors)
        self.assertIs(merged["confirm_sound"], False, "мусор не меняет выбор человека")

    def test_setting_survives_save_load(self):
        merged, errors = config.apply_settings({"confirm_sound": False}, config.DEFAULTS)
        self.assertEqual(errors, {})
        config.save_settings(merged)
        self.assertIs(config.load_settings()["confirm_sound"], False)
        merged, _ = config.apply_settings({"confirm_sound": "да"}, merged)
        config.save_settings(merged)
        self.assertIs(config.load_settings()["confirm_sound"], True)

    def test_garbage_in_file_does_not_break_load(self):
        (self.data / "settings.json").write_text(
            json.dumps({"confirm_sound": "может быть", "tts_volume": 0.5}), encoding="utf-8"
        )
        loaded = config.load_settings()  # не бросает
        self.assertIs(loaded["confirm_sound"], True, "мусор → включено по умолчанию")
        self.assertEqual(loaded["tts_volume"], 0.5, "соседние поля не пострадали")

    def test_save_setting_writes_to_disk(self):
        kara = self.make_kara()
        settings_ui.save_setting(kara, "confirm_sound", False)
        self.assertIs(kara.settings["confirm_sound"], False)
        self.assertIs(config.load_settings()["confirm_sound"], False)

    def test_window_checkbox_reads_setting(self):
        kara = self.make_kara(settings={"confirm_sound": False})
        self.assertFalse(settings_ui._confirm_sound_on(kara))
        kara = self.make_kara(settings={"confirm_sound": "может быть"})
        self.assertTrue(settings_ui._confirm_sound_on(kara))

    def test_window_has_confirm_sound_checkbox(self):
        """Галочка есть на вкладке «Общие» (окно собирается без главного цикла)."""
        import tkinter as tk

        kara = self.make_kara()
        original = tk.Tk.mainloop
        tk.Tk.mainloop = lambda self: None
        try:
            root = settings_ui.open_settings_window(kara, None)
        except tk.TclError as e:  # нет дисплея — честно пропускаем
            self.skipTest("tkinter недоступен: %s" % e)
        finally:
            tk.Tk.mainloop = original
        try:
            texts = self.widget_texts(root)
        finally:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
        self.assertIn("Звук при запросе разрешения", texts)

    def widget_texts(self, widget) -> list:
        found = []
        try:
            text = widget.cget("text")
        except Exception:  # noqa: BLE001 — у фреймов текста нет
            text = ""
        if text:
            found.append(str(text))
        for child in widget.winfo_children():
            found.extend(self.widget_texts(child))
        return found


if __name__ == "__main__":
    unittest.main()
