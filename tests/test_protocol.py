"""Пункт 4: статические контракты протокола ядро <-> preview.gd.

Проверяем не «текст совпал», а реальные инварианты: каждое сообщение ядра
кем-то разбирается в окне, каждое сообщение окна кем-то разбирается в ядре,
heartbeat закрыт с обеих сторон, а barge-in снимает блокировку кнопки чата.
"""

import re
import unittest
from pathlib import Path

import _kara_testbase  # noqa: F401
from _kara_testbase import PROJECT_ROOT

CORE_DIR = PROJECT_ROOT / "core"
PREVIEW = PROJECT_ROOT / "preview" / "preview.gd"

# Сообщения ядра, которые обязано понимать окно (pong отдельно: он не
# разбирается по типу, а обновляет метку жизни входящим пакетом).
CORE_TO_GUI = {
    "state", "command", "settings", "chat_assistant", "chat_note",
    "chat_clipboard_paste_result", "reminder",
}
# Сообщения окна, которые обязано понимать ядро.
GUI_TO_CORE = {"chat_user", "get_settings", "chat_clipboard_paste"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class ProtocolContractTests(unittest.TestCase):
    def setUp(self):
        self.preview = _read(PREVIEW)
        self.core_sources = {p.name: _read(p) for p in sorted(CORE_DIR.glob("*.py"))}
        self.core_all = "\n".join(self.core_sources.values())
        self.main = self.core_sources["main.py"]
        self.bridge = self.core_sources["bridge.py"]
        self.tray = self.core_sources["tray.py"]

    # --- ядро -> окно -----------------------------------------------------
    def test_window_handles_every_core_message_type(self):
        handled = set(re.findall(r'msg\.get\("type"\)\s*==\s*"([^"]+)"', self.preview))
        missing = CORE_TO_GUI - handled
        self.assertEqual(missing, set(), "окно не разбирает сообщения ядра: %s" % sorted(missing))

    def test_core_sends_no_unknown_types(self):
        text = self.main + self.tray + self.bridge
        sent = set(re.findall(r'"type"\s*:\s*"([^"]+)"', text))
        allowed = CORE_TO_GUI | {"pong", "save_settings"}
        self.assertEqual(sent - allowed, set())
        # save_settings по мосту не ходит: это внутренний вызов трея.
        self.assertNotIn('"type": "save_settings"', self.preview)
        self.assertIn('handle_gui({"type": "save_settings"', self.tray)

    def test_pong_is_liveness_signal_for_window(self):
        self.assertIn('"pong"', self.bridge)
        self.assertRegex(self.bridge, r'payload\.get\("type"\) == "ping"')
        # Окно обновляет last_packet_ms на ЛЮБОЙ входящий пакет, до разбора типа.
        self.assertRegex(self.preview, r"got_packet = true")
        self.assertRegex(
            self.preview,
            r"if got_packet:\s*\n\s*last_packet_ms = Time\.get_ticks_msec\(\)",
        )
        # И шлёт ping раз в HEARTBEAT_S.
        self.assertRegex(self.preview, r'ws\.send_text\(JSON\.stringify\(\{"type": "ping"\}\)\)')

    def test_window_recreates_peer_when_core_dies(self):
        self.assertIn("BRIDGE_TIMEOUT_S", self.preview)
        self.assertRegex(self.preview, r"last_packet_ms > int\(BRIDGE_TIMEOUT_S \* 1000\.0\)")

    # --- окно -> ядро -----------------------------------------------------
    def test_core_handles_every_window_message_type(self):
        kinds = set(re.findall(r'kind == "([^"]+)"', self.main))
        missing = GUI_TO_CORE - kinds
        self.assertEqual(missing, set(), "ядро не разбирает сообщения окна: %s" % sorted(missing))
        self.assertRegex(self.bridge, r'payload\.get\("type"\) == "ping"')

    def test_window_sends_token_header(self):
        self.assertIn('"X-Kara-Token: " + token', self.preview)
        self.assertIn('OS.get_environment("KARA_BRIDGE_TOKEN")', self.preview)
        self.assertIn('"bridge.token"', self.preview)
        self.assertIn('"X-Kara-Token"', self.bridge)
        # Заголовок ставится до connect_to_url.
        self.assertRegex(self.preview, r'handshake_headers = PackedStringArray\(\["X-Kara-Token: " \+ token\]\)')

    def test_defect_bridge_host_and_port_env_names_differ(self):
        """ДЕФЕКТ D6: окно и ядро читают РАЗНЫЕ переменные для хоста/порта моста.

        core/config.py:18-19 читает BRIDGE_HOST/BRIDGE_PORT, а
        preview/preview.gd:198-201 — KARA_BRIDGE_HOST/KARA_BRIDGE_PORT.
        Значения по умолчанию совпадают (127.0.0.1:9876), поэтому в проде без
        переменных всё работает; но если задать любую из пар, окно и ядро
        разъедутся: окно будет стучаться не на тот порт (или ядро слушать не
        там). Воспроизведение: KARA_BRIDGE_PORT=9999 + `python -m core.main
        --console` → ядро всё равно слушает 9876.
        Ожидается: обе стороны читают одно имя (проще всего в core/config.py
        принять KARA_BRIDGE_PORT/KARA_BRIDGE_HOST с fallback на старые имена).
        """
        core_port = re.search(r'os\.getenv\("([A-Z_]*BRIDGE_PORT)"', self.core_sources["config.py"])
        gui_port = re.search(r'OS\.get_environment\("([A-Z_]*BRIDGE_PORT)"\)', self.preview)
        core_host = re.search(r'os\.getenv\("([A-Z_]*BRIDGE_HOST)"', self.core_sources["config.py"])
        gui_host = re.search(r'OS\.get_environment\("([A-Z_]*BRIDGE_HOST)"\)', self.preview)
        self.assertIsNotNone(core_port)
        self.assertIsNotNone(gui_port)
        self.assertEqual(
            core_port.group(1), gui_port.group(1),
            "порт моста: ядро читает %s, окно — %s" % (core_port.group(1), gui_port.group(1)),
        )
        self.assertEqual(
            core_host.group(1), gui_host.group(1),
            "хост моста: ядро читает %s, окно — %s" % (core_host.group(1), gui_host.group(1)),
        )

    def test_bridge_defaults_match_on_both_sides(self):
        # Даже при рассинхронизации имён переменных дефолты обязаны совпадать,
        # иначе прод сломался бы «из коробки».
        gui_port = re.search(r'const BRIDGE_PORT_DEFAULT\s*:=\s*"(\d+)"', self.preview)
        gui_host = re.search(r'const BRIDGE_HOST_DEFAULT\s*:=\s*"([^"]+)"', self.preview)
        self.assertIsNotNone(gui_port)
        self.assertIsNotNone(gui_host)
        core_port = re.search(r'BRIDGE_PORT = int\(os\.getenv\("[A-Z_]*BRIDGE_PORT", "(\d+)"\)', self.core_sources["config.py"])
        core_host = re.search(r'BRIDGE_HOST = os\.getenv\("[A-Z_]*BRIDGE_HOST", "([^"]+)"\)', self.core_sources["config.py"])
        self.assertIsNotNone(core_port)
        self.assertIsNotNone(core_host)
        self.assertEqual(core_port.group(1), gui_port.group(1))
        self.assertEqual(core_host.group(1), gui_host.group(1))

    # --- barge-in ---------------------------------------------------------
    def test_barge_in_unlocks_chat_button(self):
        message = "Прервано — слушаю тебя."
        self.assertIn(message, self.main)
        # Сообщение обязано уходить из обработчика отмены хода, а не откуда-то
        # ещё: ищем CancelledError-ветку непосредственно перед отправкой.
        index = self.main.index(message)
        self.assertIn(
            "except asyncio.CancelledError:", self.main[max(0, index - 500):index],
            "отмена хода не разблокирует окно",
        )
        self.assertIn("if not self._closing:", self.main[max(0, index - 200):index])
        # В окне именно chat_assistant снимает блокировку кнопки.
        assistant_branch = self.preview.split('== "chat_assistant"', 1)[1][:200]
        self.assertIn("_chat_unlock()", assistant_branch)

    def test_chat_button_has_local_timeout_backstop(self):
        self.assertIn("CHAT_TIMEOUT_MS", self.preview)
        self.assertRegex(
            self.preview,
            r"if chat_pending and chat_unlock_at > 0 and Time\.get_ticks_msec\(\) > chat_unlock_at",
        )

    # --- гигиена вывода ---------------------------------------------------
    def test_no_print_left_in_core(self):
        offenders = {}
        for name, text in self.core_sources.items():
            hits = re.findall(r"^\s*print\(", text, re.M)
            if hits:
                offenders[name] = len(hits)
        self.assertEqual(offenders, {}, "print остался в core: %s" % offenders)

    def test_core_never_passes_key_to_log(self):
        pattern = re.compile(
            r"(?:log\.content|logger\.(?:info|debug|warning|error|exception))\([^)]*"
            r"\b(?:api_key|ZVENOAI_API_KEY|read_key\(\))\b"
        )
        self.assertIsNone(pattern.search(self.core_all))
        self.assertIsNone(re.search(r"print\([^)]*\b(?:api_key|read_key\(\))\b", self.core_all))

    def test_key_is_not_written_to_env_or_project(self):
        # .env не получает открытый ключ: save_key идёт только в DPAPI, а
        # _blank_env_key оставляет на месте ключа пустое значение.
        apikey = self.core_sources["apikey.py"]
        self.assertRegex(apikey, r"def save_key[\s\S]{0,200}secret\.store_key\(")
        self.assertRegex(apikey, r'out\.append\(KEY_NAME \+ "="\)')


if __name__ == "__main__":
    unittest.main()
