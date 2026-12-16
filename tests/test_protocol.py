"""Пункт 4: статические контракты протокола ядро <-> preview.gd.

Проверяем не «текст совпал», а реальные инварианты: каждое сообщение ядра
кем-то разбирается в окне, каждое сообщение окна кем-то разбирается в ядре,
heartbeat закрыт с обеих сторон, а barge-in снимает блокировку кнопки чата.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Модуль обязан запускаться и как `-m unittest tests.test_protocol` (аудит
# task-136): соседние тесты вставляют каталог tests в путь, здесь этого не было
# и модуль падал с «No module named '_kara_testbase'».
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: F401,E402  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import PROJECT_ROOT  # noqa: E402

CORE_DIR = PROJECT_ROOT / "core"
PREVIEW = PROJECT_ROOT / "preview" / "preview.gd"

# Сообщения ядра, которые обязано понимать окно (pong отдельно: он не
# разбирается по типу, а обновляет метку жизни входящим пакетом).
CORE_TO_GUI = {
    "state", "command", "settings", "chat_assistant", "chat_note",
    "chat_clipboard_paste_result", "reminder",
    # Кара сама показывает в окне ссылки и текст (инструмент show_in_chat).
    "chat_show",
    # Ядро спрашивает разрешение перед записью файла и отправкой формы,
    # ответ приходит кнопками из окна.
    "confirm_request",
    # Сообщение другого клиента моста (агента) показывается в окне как строка.
    "chat_user_echo",
}
# Сообщения окна, которые обязано понимать ядро. Список — для чтения человеком;
# проверка ниже собирает отправляемые типы ИЗ ИСХОДНИКА окна, поэтому забытое
# здесь имя больше не прячет расхождение (аудит task-136: emergency_stop слал
# окно, ядро его разбирало, а в списке его не было).
GUI_TO_CORE = {
    "chat_user",
    "get_settings",
    "chat_clipboard_paste",
    "confirm_result",
    "visibility",
    # task-73/task-74: окно подтверждает, что блок chat_show действительно показан.
    "chat_shown",
    # Окно само сменило режим аватара (клавиша M): ядро запоминает его, чтобы
    # галочка в «Настройках…» осталась правдой (жалоба 17.11.2026).
    "avatar_mode",
    # Двойной Esc — аварийный стоп; ядро разбирает его как kind == "emergency_stop".
    "emergency_stop",
}
#: Ядро умеет и это, но отправителя нет (ветка main.py: kind == "clear_stop").
#: Держим отдельно и НЕ требуем от окна: либо ядро уберёт ветку, либо появится
#: кнопка «Снять стоп» — тогда имя переедет в GUI_TO_CORE.
CORE_ONLY_RESERVED = {"clear_stop"}

#: Сообщения моста для СКРИПТОВ (Code Mode), а не для окна. Сценарий живёт
#: отдельным процессом и зовёт инструменты через мост: он шлёт ``tool_call``,
#: мост отвечает ``tool_result``. Окну эти имена не нужны, поэтому держим их
#: отдельным набором — иначе проверка «окно разбирает всё» ложно краснела бы
#: на сообщениях, которых окно не должно видеть вовсе.
BRIDGE_TO_SCRIPT = {"tool_call", "tool_result"}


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
        # Окно «Настройки…» переехало в отдельный модуль: часть сообщений окну
        # (chat_note, chat_show) и внутренний save_settings теперь оттуда.
        self.settings_ui = self.core_sources["settings_ui.py"]

    # --- ядро -> окно -----------------------------------------------------
    def test_window_handles_every_core_message_type(self):
        handled = set(re.findall(r'msg\.get\("type"\)\s*==\s*"([^"]+)"', self.preview))
        missing = CORE_TO_GUI - handled
        self.assertEqual(missing, set(), "окно не разбирает сообщения ядра: %s" % sorted(missing))

    def test_core_sends_no_unknown_types(self):
        text = self.main + self.tray + self.settings_ui + self.bridge
        sent = set(re.findall(r'"type"\s*:\s*"([^"]+)"', text))
        # «type» есть и у блоков документа (markup_to_blocks): это структура для
        # core/docs.py, по мосту такие словари не ходят — держим их отдельно,
        # чтобы проверка не ловила их как неизвестные сообщения окну.
        # page_break/image/toc добавлены в 1.8.0: разметка научилась разрыву
        # страницы, картинке и автосодержанию.
        doc_blocks = {
            "heading", "paragraph", "list", "table",
            "page_break", "image", "toc",
        }
        allowed = CORE_TO_GUI | {"pong", "save_settings"} | doc_blocks | BRIDGE_TO_SCRIPT
        self.assertEqual(sent - allowed, set())
        # save_settings по мосту не ходит: это внутренний вызов окна настроек
        # (раньше жил в трее) — принимаем обе локации, инвариант тот же.
        self.assertNotIn('"type": "save_settings"', self.preview)
        call = 'handle_gui({"type": "save_settings"'
        self.assertTrue(
            call in self.settings_ui or call in self.tray,
            "вызов save_settings не найден ни в окне настроек, ни в трее",
        )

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

    def test_window_sends_only_types_core_understands(self):
        """Инвариант целиком: собираем типы ИЗ ИСХОДНИКА окна, а не из списка.

        Иначе забытое в GUI_TO_CORE имя прячет расхождение (task-136: так и было
        с emergency_stop — окно слало, ядро разбирало, а проверка молчала).
        """
        sent = set(re.findall(r'"type":\s*"([a-z_]+)"', self.preview))
        self.assertIn("emergency_stop", sent, "окно больше не шлёт аварийный стоп?")
        # ping/pong — служебный обмен моста, его разбирает core/bridge.py.
        handled = set(re.findall(r'kind == "([^"]+)"', self.main)) | {"ping"}
        missing = sent - handled
        self.assertEqual(
            missing, set(), "ядро не разбирает сообщения окна: %s" % sorted(missing)
        )

    def test_reserved_core_only_types_are_not_in_window_list(self):
        """clear_stop ядро разбирает, но не шлёт никто: держим это явно, а не молча."""
        kinds = set(re.findall(r'kind == "([^"]+)"', self.main))
        self.assertTrue(CORE_ONLY_RESERVED <= kinds, "ядро перестало разбирать зарезервированное")
        self.assertEqual(
            GUI_TO_CORE & CORE_ONLY_RESERVED, set(), "зарезервированное попало в список окна"
        )

    def test_window_sends_token_header(self):
        self.assertIn('"X-Kara-Token: " + token', self.preview)
        self.assertIn('OS.get_environment("KARA_BRIDGE_TOKEN")', self.preview)
        self.assertIn('"bridge.token"', self.preview)
        self.assertIn('"X-Kara-Token"', self.bridge)
        # Заголовок ставится до connect_to_url.
        self.assertRegex(self.preview, r'handshake_headers = PackedStringArray\(\["X-Kara-Token: " \+ token\]\)')

    def test_window_reads_kara_bridge_env_names(self):
        # Окно обязано читать именно KARA_BRIDGE_*: эти имена теперь понимает
        # и ядро (core/config.py:41-42), поэтому пара переменных управляет
        # обеими сторонами.
        self.assertIn('OS.get_environment("KARA_BRIDGE_HOST")', self.preview)
        self.assertIn('OS.get_environment("KARA_BRIDGE_PORT")', self.preview)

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


class BridgeEnvContractTests(unittest.TestCase):
    """D6/регресс: фактические значения config против ожиданий preview.gd.

    Сравниваем не текст исходника, а реальные значения модуля в подпроцессе —
    тест не ломается от рефакторинга констант.
    """

    ENV_NAMES = (
        "BRIDGE_HOST", "BRIDGE_PORT", "KARA_BRIDGE_HOST", "KARA_BRIDGE_PORT",
        "SEARCH_MAX_TURNS", "VISION_TTL", "VISION_MAX_WIDTH", "VISION_JPEG_QUALITY",
    )

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kara_env_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.preview = _read(PREVIEW)

    def _probe(self, extra_env, expr):
        env = {k: v for k, v in os.environ.items() if k not in self.ENV_NAMES}
        env.update(extra_env)
        env["KARA_DATA_DIR"] = str(self.tmp / "data")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-c", "import core.config as c; " + expr],
            cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()

    def _value(self, extra_env, expr):
        code, out, err = self._probe(extra_env, expr)
        self.assertEqual(code, 0, "импорт core.config упал: %s" % err)
        return out

    def test_core_accepts_kara_bridge_names(self):
        self.assertEqual(self._value({"KARA_BRIDGE_PORT": "9999"}, "print(c.BRIDGE_PORT)"), "9999")
        self.assertEqual(self._value({"KARA_BRIDGE_HOST": "10.0.0.5"}, "print(c.BRIDGE_HOST)"), "10.0.0.5")

    def test_core_still_accepts_legacy_bridge_names(self):
        self.assertEqual(self._value({"BRIDGE_PORT": "9998"}, "print(c.BRIDGE_PORT)"), "9998")
        self.assertEqual(self._value({"BRIDGE_HOST": "10.0.0.6"}, "print(c.BRIDGE_HOST)"), "10.0.0.6")

    def test_kara_names_win_over_legacy(self):
        self.assertEqual(
            self._value({"KARA_BRIDGE_PORT": "9999", "BRIDGE_PORT": "9998"},
                        "print(c.BRIDGE_PORT)"),
            "9999",
        )

    def test_bridge_defaults_match_window_constants(self):
        gui_port = re.search(r'const BRIDGE_PORT_DEFAULT\s*:=\s*"(\d+)"', self.preview)
        gui_host = re.search(r'const BRIDGE_HOST_DEFAULT\s*:=\s*"([^"]+)"', self.preview)
        self.assertIsNotNone(gui_port)
        self.assertIsNotNone(gui_host)
        self.assertEqual(
            self._value({}, "print(c.BRIDGE_HOST, c.BRIDGE_PORT)"),
            "%s %s" % (gui_host.group(1), gui_port.group(1)),
        )

    def test_garbage_bridge_and_search_env_do_not_break_import(self):
        self.assertEqual(self._value({"BRIDGE_PORT": "abc"}, "print(c.BRIDGE_PORT)"), "9876")
        self.assertEqual(self._value({"KARA_BRIDGE_PORT": "не число"}, "print(c.BRIDGE_PORT)"), "9876")
        #: 16.12.2026: умолчание поднято 2 → 8 (витков не хватало на многошаговую
        #: задачу и на проверку результата).
        self.assertEqual(self._value({"SEARCH_MAX_TURNS": "abc"}, "print(c.SEARCH_MAX_TURNS)"), "8")

    def test_garbage_vision_env_uses_defaults(self):
        """Мусор в VISION_* не роняет импорт и подменяется значением по умолчанию.

        Раньше здесь были сырые int()/float(): опечатка в .env (VISION_MAX_WIDTH=abc)
        роняла импорт core.config с ValueError, и ядро не стартовало вообще.
        Теперь разбор идёт через _env_int/_env_float, как у BRIDGE_PORT.
        Значения сравниваются численно: float-настройка печатается как «120.0».
        """
        for name, default in (("VISION_TTL", 120), ("VISION_MAX_WIDTH", 1280),
                              ("VISION_JPEG_QUALITY", 80)):
            with self.subTest(name=name):
                code, out, err = self._probe({name: "abc"}, "print(c.%s)" % name)
                self.assertEqual(code, 0, "импорт упал на мусорном %s: %s" % (name, err))
                self.assertEqual(float(out), float(default))


if __name__ == "__main__":
    unittest.main()
