"""Независимый аудит приватности биометрии голоса (task-24).

Голос — биометрия, поэтому проверяется не «на словах», а инструментально:

1) нет сети: ни импортов сетевых модулей в core/voice_id.py и
   core/voice_engine_onnx.py, ни фактических обращений (socket/urlopen под
   патчем, который падает при любом вызове);
2) векторы не попадают ни в лог, ни в текст исключения;
3) профили лежат ТОЛЬКО в каталоге данных (<данные>/voice), имена санитизированы;
4) «забудь голос» действительно удаляет файл, битый профиль не роняет identify;
5) профилей и модели нет ни в git, ни в стенде; модель игнорируется .gitignore;
6) нет подъёма прав и зависимости от сети;
7) при enabled=False движок не загружается вообще;
8) профиль не смешивается с key.bin и не попадает в журнал действий.

Герметично: KARA_DATA_DIR — временный каталог (_kara_testbase), реальный
%LOCALAPPDATA%\\Kara не трогается; модель не загружается (движок подменяется
FakeEngine). Если core/voice_id.py ещё нет — тесты модуля пропускаются.
"""

import json
import logging
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import paths

PROJECT = Path(__file__).resolve().parent.parent
VOICE_ID_SRC = PROJECT / "core" / "voice_id.py"
ENGINE_SRC = PROJECT / "core" / "voice_engine_onnx.py"
VOICE_SOURCES = (VOICE_ID_SRC, ENGINE_SRC)
STAGE = PROJECT / "installer" / "stage" / "Kara"
BUILD_PS1 = PROJECT / "build.ps1"

HAS_VOICE_ID = VOICE_ID_SRC.is_file()
requires_voice = unittest.skipUnless(HAS_VOICE_ID, "core/voice_id.py ещё нет")

if HAS_VOICE_ID:
    from core import voice_id

#: Сетевые модули: их не должно быть ни в импортах, ни в вызовах (аудит п.1).
NETWORK_MODULES = (
    "socket", "urllib", "http", "requests", "aiohttp", "websockets",
    "ftplib", "smtplib", "telnetlib", "xmlrpc", "ssl", "httpx",
)
#: Модули, которые могли бы унести профиль наружу (чат, ссылки, модель, процессы).
OUTWARD_MODULES = ("chatcontent", "webread", "llm", "openai", "subprocess", "dispatch", "builtin")
#: Признаки подъёма прав и служб (аудит п.6).
PRIVILEGE_MARKERS = ("runas", "schtasks", "shell32.shellexecute", "verb runas", "start /high", "reg add", "net user")

SAMPLE_RATE = 16000
#: Заметные значения вектора: если утечёт в лог/исключение — тест поймает.
VECTOR = (0.1234567, 0.7654321, 0.1111111, 0.2222222)


def _import_lines(source: str) -> list:
    return [line.strip() for line in source.splitlines() if re.match(r"\s*(import|from)\s", line)]


def _imported(lines: list, module: str) -> list:
    pattern = re.compile(r"^(?:import|from)\s+%s(?:[\.\s,]|$)" % re.escape(module), re.IGNORECASE)
    return [line for line in lines if pattern.match(line)]


def _speech(seconds: float = 2.0, rate: int = SAMPLE_RATE) -> "numpy.ndarray":
    """«Речь»: ровный тон. Содержимое не важно — векторы задаёт FakeEngine."""
    count = max(1, int(seconds * rate))
    return (0.2 * numpy.sin(numpy.arange(count) * 0.01)).astype("float32")


class FakeEngine:
    """Движок с заранее заданным вектором: модель и сеть не нужны вовсе."""

    name = "fake"
    dim = len(VECTOR)

    def __init__(self, vector=VECTOR, error=None, load_error=None):
        self.vector = list(vector)
        self.error = error
        self.load_error = load_error
        self.loads = 0
        self.embeds = 0

    def load(self):
        self.loads += 1
        if self.load_error is not None:
            raise self.load_error

    def embed(self, samples, rate):
        self.embeds += 1
        if self.error is not None:
            raise self.error
        return numpy.asarray(self.vector, dtype="float32")


class LogCapture:
    """Перехват ВСЕХ сообщений логгеров kara.* (включая DEBUG)."""

    NAMES = ("kara", "kara.voice", "kara.voice.engine")

    def __init__(self, test: unittest.TestCase):
        self.messages = []
        self.handler = logging.Handler()
        self.handler.emit = lambda record: self.messages.append("%s: %s" % (record.name, record.getMessage()))
        self.loggers = [logging.getLogger(name) for name in self.NAMES]
        self.levels = [logger.level for logger in self.loggers]
        for logger in self.loggers:
            logger.addHandler(self.handler)
            logger.setLevel(logging.DEBUG)
        test.addCleanup(self.close)

    def close(self):
        for logger, level in zip(self.loggers, self.levels):
            logger.removeHandler(self.handler)
            logger.setLevel(level)

    @property
    def text(self) -> str:
        return "\n".join(self.messages)

    def assert_no(self, needle: str, why: str):
        if needle and needle in self.text:
            raise AssertionError("%s: в логе найдено %r\n--- лог ---\n%s" % (why, needle, self.text))


@requires_voice
class VoiceCase(KaraTestCase, unittest.TestCase):
    """Общая обвязка: временный каталог данных + профиль через FakeEngine."""

    def make(self, engine=None, **kwargs):
        kwargs.setdefault("data_dir", self.data)
        kwargs.setdefault("engine", FakeEngine() if engine is None else engine)
        return voice_id.VoiceId(**kwargs)

    def voice_dir(self) -> Path:
        return Path(self.data) / "voice"

    def enroll(self, name="Олег", seconds=2.0, engine=None, samples=1):
        assistant = self.make(engine=engine)
        records = [(_speech(seconds), SAMPLE_RATE) for _ in range(samples)]
        assistant.enroll(name, records)
        return assistant

    def profile_files(self) -> list:
        folder = self.voice_dir()
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def stored_vector(self, path) -> list:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return [float(value) for value in payload["vector"][:4]]

    @staticmethod
    def leak_forms(values) -> list:
        """Как числа вектора могут выглядеть в тексте (для поиска утечки)."""
        forms = set()
        for value in values:
            for form in (repr(float(value)), str(float(value)), "%.6f" % value,
                         "%.4f" % value, "%.8f" % value):
                if len(form) >= 6:
                    forms.add(form)
        return sorted(forms)


# ---------------------------------------------------------------------------
# 1. НЕТ СЕТИ
# ---------------------------------------------------------------------------


@requires_voice
class NetworkIsolationTests(VoiceCase):
    def test_sources_import_no_network_modules(self):
        for source in VOICE_SOURCES:
            with self.subTest(source=source.name):
                lines = _import_lines(source.read_text(encoding="utf-8"))
                for module in NETWORK_MODULES:
                    self.assertEqual(_imported(lines, module), [],
                                     "%s импортирует %s" % (source.name, module))

    def test_sources_do_not_import_outward_channels(self):
        for source in VOICE_SOURCES:
            with self.subTest(source=source.name):
                lines = _import_lines(source.read_text(encoding="utf-8"))
                for module in OUTWARD_MODULES:
                    self.assertEqual(_imported(lines, module), [],
                                     "%s импортирует %s" % (source.name, module))

    def test_sources_have_no_network_calls(self):
        needles = ("urlopen(", "urlretrieve(", "socket.socket(", "socket.create_connection(",
                   "requests.get(", "requests.post(", "aiohttp.", "websockets.connect(",
                   "http.client", "ftplib.", "smtplib.")
        for source in VOICE_SOURCES:
            text = source.read_text(encoding="utf-8")
            for needle in needles:
                with self.subTest(source=source.name, needle=needle):
                    self.assertNotIn(needle, text)

    def test_full_flow_never_touches_socket_or_urlopen(self):
        boom = AssertionError("сетевой вызов в голосовом модуле!")
        with mock.patch("socket.socket", side_effect=boom) as sock, \
                mock.patch("socket.create_connection", side_effect=boom) as conn, \
                mock.patch("socket.getaddrinfo", side_effect=boom) as dns, \
                mock.patch("urllib.request.urlopen", side_effect=boom) as open_url:
            assistant = self.enroll()
            matched = assistant.identify(_speech(), SAMPLE_RATE)
            assistant.forget("Олег")
            after = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertFalse(sock.called, "создавался сокет")
        self.assertFalse(conn.called, "открывалось соединение")
        self.assertFalse(dns.called, "разрешалось имя")
        self.assertFalse(open_url.called, "вызывался urlopen")
        self.assertEqual(matched.verdict, voice_id.VERDICT_OWNER)  # поток реально работал
        self.assertEqual(after.verdict, voice_id.VERDICT_NONE)  # профиль удалён
        self.assertEqual(self.profile_files(), [])


# ---------------------------------------------------------------------------
# 2. ВЕКТОРЫ НЕ В ЛОГАХ
# ---------------------------------------------------------------------------


@requires_voice
class LogPrivacyTests(VoiceCase):
    def test_flow_does_not_log_vector_numbers(self):
        capture = LogCapture(self)
        assistant = self.enroll()
        path = self.profile_files()[0]
        values = self.stored_vector(path)
        assistant.identify(_speech(), SAMPLE_RATE)
        assistant.forget("Олег")
        self.assertTrue(capture.text, "лог вообще пуст — проверка ничего не доказала")
        for form in self.leak_forms(values):
            capture.assert_no(form, "утечка значения вектора")

    def test_flow_does_not_log_user_paths(self):
        capture = LogCapture(self)
        assistant = self.enroll()
        path = self.profile_files()[0]
        assistant.identify(_speech(), SAMPLE_RATE)
        assistant.forget("Олег")
        for needle in (str(path), str(path.parent), str(self.data), path.name):
            capture.assert_no(needle, "утечка пути к профилю")

    def test_corrupt_profile_logs_no_vector(self):
        assistant = self.enroll()
        path = self.profile_files()[0]
        capture = LogCapture(self)
        Path(path).write_text("не json, а мусор 0.1234567 0.7654321", encoding="utf-8")
        match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        capture.assert_no("0.1234567", "утечка чисел из битого профиля")

    def test_engine_failure_text_has_no_vector(self):
        engine = FakeEngine(error=RuntimeError("вектор: %s" % (VECTOR,)))
        capture = LogCapture(self)
        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            self.enroll(engine=engine)
        message = str(ctx.exception)
        for form in self.leak_forms(VECTOR):
            self.assertNotIn(form, message, "вектор попал в текст ошибки")
            capture.assert_no(form, "вектор попал в лог")

    def test_engine_load_failure_text_has_no_vector(self):
        engine = FakeEngine(load_error=RuntimeError("нет модели"))
        capture = LogCapture(self)
        assistant = self.make(engine=engine)
        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            assistant.enroll("Тест", [(_speech(), SAMPLE_RATE)])
        self.assertIn("нет модели", str(ctx.exception))
        for form in self.leak_forms(VECTOR):
            capture.assert_no(form, "вектор попал в лог")

    def test_profiles_listing_has_no_vectors(self):
        assistant = self.enroll()
        listing = assistant.profiles()
        serialized = json.dumps(listing, ensure_ascii=False)
        for form in self.leak_forms(self.stored_vector(self.profile_files()[0])):
            self.assertNotIn(form, serialized)
        self.assertEqual(set(listing[0]), {"name", "samples", "created"})


# ---------------------------------------------------------------------------
# 3. ГДЕ ЛЕЖИТ И ЧТО ВИДНО
# ---------------------------------------------------------------------------


@requires_voice
class StorageLocationTests(VoiceCase):
    def test_profile_lands_only_in_data_dir_voice(self):
        assistant = self.make()  # путь по умолчанию: paths.DATA_DIR (временный)
        assistant.enroll("Олег", [(_speech(), SAMPLE_RATE)])
        expected = Path(paths.DATA_DIR) / "voice" / "Олег.json"
        self.assertTrue(expected.is_file(), "профиля нет в каталоге данных")
        self.assertEqual([str(p) for p in self.profile_files()], [str(expected)])
        payload = json.loads(expected.read_text(encoding="utf-8"))
        self.assertEqual(payload["name"], "Олег")
        self.assertEqual(payload["samples"], 1)
        self.assertEqual(len(payload["vector"]), 4)

    def test_nothing_appears_in_the_project_tree(self):
        watched = [PROJECT, PROJECT / "core", PROJECT / "voice"]
        before = {folder: sorted(p.name for p in folder.iterdir()) for folder in watched if folder.is_dir()}
        self.enroll()
        for folder, names in before.items():
            with self.subTest(folder=str(folder)):
                self.assertEqual(sorted(p.name for p in folder.iterdir()), names,
                                 "enroll насорил в %s" % folder)

    def test_profile_filename_is_sanitized(self):
        assistant = self.make()
        assistant.enroll("..\\..\\злой/имя: *?\"<>|", [(_speech(), SAMPLE_RATE)])
        files = self.profile_files()
        self.assertEqual(len(files), 1)
        name = files[0].name
        for bad in ("..", "/", "\\", ":", "*", "?", '"', "<", ">", "|"):
            self.assertNotIn(bad, name, "небезопасное имя профиля: %r" % name)
        self.assertTrue(name.endswith(".json"))
        self.assertEqual(files[0].parent.resolve(), self.voice_dir().resolve())

    def test_evil_name_cannot_write_outside_voice_dir(self):
        assistant = self.make()
        assistant.enroll("../../evil", [(_speech(), SAMPLE_RATE)])
        inside = self.voice_dir().glob("*.json")
        self.assertEqual(len(list(inside)), 1)
        self.assertFalse((Path(self.data) / "evil.json").exists())
        self.assertFalse((Path(self.data).parent / "evil.json").exists())

    def test_long_name_is_trimmed(self):
        assistant = self.make()
        assistant.enroll("я" * 200, [(_speech(), SAMPLE_RATE)])
        name = self.profile_files()[0].name
        self.assertLessEqual(len(name) - len(".json"), voice_id.MAX_STEM)

    def test_name_without_letters_falls_back_to_safe_stem(self):
        assistant = self.make()
        assistant.enroll("***", [(_speech(), SAMPLE_RATE)])
        files = self.profile_files()
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].name.endswith(".json"))
        self.assertNotIn("*", files[0].name)

    def test_no_temporary_files_left_behind(self):
        self.enroll()
        leftovers = list(Path(self.data).rglob("*.kara-tmp"))
        self.assertEqual(leftovers, [], "остались временные файлы записи")

    def test_model_file_is_not_touched_by_enroll(self):
        model = PROJECT / "voice" / "ecapa.onnx"
        if not model.is_file():
            self.skipTest("модели в проекте нет")
        before = (model.stat().st_size, model.stat().st_mtime_ns)
        self.enroll()
        after = (model.stat().st_size, model.stat().st_mtime_ns)
        self.assertEqual(before, after, "enroll тронул файл модели")

    def test_no_new_stray_files_in_temp_root(self):
        temp_root = Path(tempfile.gettempdir())
        before = {p.name for p in temp_root.iterdir()}
        self.enroll()
        assistant = self.make()
        assistant.identify(_speech(), SAMPLE_RATE)
        assistant.forget("Олег")
        new = [name for name in {p.name for p in temp_root.iterdir()} - before
               if "voice" in name.lower() or "kara-tmp" in name.lower() or "олег" in name.lower()]
        self.assertEqual(new, [], "голосовой модуль насорил в каталоге временных файлов: %s" % new)


# ---------------------------------------------------------------------------
# 4. УДАЛЕНИЕ ДЕЙСТВИТЕЛЬНО УДАЛЯЕТ
# ---------------------------------------------------------------------------


@requires_voice
class DeletionTests(VoiceCase):
    def test_forget_removes_file_completely(self):
        assistant = self.enroll()
        path = self.profile_files()[0]
        text = assistant.forget("Олег")
        self.assertIn("Забыла голос", text)
        self.assertFalse(path.exists(), "файл профиля остался на диске")
        lookalikes = [p for p in Path(self.data).rglob(path.stem + "*")]
        self.assertEqual(lookalikes, [], "остались следы профиля: %s" % lookalikes)

    def test_identify_after_forget_finds_nobody(self):
        assistant = self.enroll()
        assistant.forget("Олег")
        match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertEqual(match.name, "")

    def test_forget_works_when_module_disabled(self):
        assistant = self.enroll()
        path = self.profile_files()[0]
        assistant.set_enabled(False)
        assistant.forget("Олег")
        self.assertFalse(path.exists(), "выключенный модуль не удалил профиль")

    def test_forget_does_not_touch_lookalike_outside_voice_dir(self):
        decoy = Path(self.data) / "Олег.json"
        decoy.write_text('{"name": "Олег", "vector": [1, 0, 0, 0]}', encoding="utf-8")
        assistant = self.enroll()
        assistant.forget("Олег")
        self.assertTrue(decoy.is_file(), "forget удалил файл вне каталога голосов")

    def test_forget_unknown_name_is_calm(self):
        assistant = self.enroll()
        text = assistant.forget("Пётр")
        self.assertIn("Не нашла", text)
        self.assertEqual(len(self.profile_files()), 1)

    def test_corrupt_profile_neither_matches_nor_crashes(self):
        assistant = self.enroll()
        path = self.profile_files()[0]
        Path(path).write_text("это не json", encoding="utf-8")
        capture = LogCapture(self)
        match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertEqual(assistant.profiles(), [])
        self.assertIn("не читается", capture.text)
        capture.assert_no(str(path), "в лог попал полный путь к профилю")

    def test_corrupt_profile_with_wrong_vector_shape(self):
        assistant = self.enroll()
        path = self.profile_files()[0]
        Path(path).write_text(json.dumps({"name": "Олег", "vector": "строка"}),
                              encoding="utf-8")
        match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertEqual(match.name, "")

    def test_manually_deleted_profile_is_survived(self):
        assistant = self.enroll()
        self.profile_files()[0].unlink()
        match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertIn("Не нашла", assistant.forget("Олег"))


# ---------------------------------------------------------------------------
# 7. ВЫКЛЮЧЕННЫЙ МОДУЛЬ = КАК СЕЙЧАС
# ---------------------------------------------------------------------------


@requires_voice
class DisabledModuleTests(VoiceCase):
    def test_disabled_identify_returns_none_with_reason(self):
        assistant = self.make(enabled=False)
        match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertIn("выключ", match.reason.lower())
        self.assertEqual(match.name, "")

    def test_disabled_identify_does_not_touch_engine(self):
        assistant = self.make(enabled=False)
        with mock.patch.object(voice_id, "_load_engine") as loader:
            match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertFalse(loader.called, "выключенный модуль полез за движком")

    def test_disabled_enroll_refuses_without_engine(self):
        assistant = self.make(enabled=False)
        with mock.patch.object(voice_id, "_load_engine") as loader:
            with self.assertRaises(voice_id.VoiceIdError) as ctx:
                assistant.enroll("Олег", [(_speech(), SAMPLE_RATE)])
        self.assertIn("выключ", str(ctx.exception).lower())
        self.assertFalse(loader.called, "выключенный модуль полез за движком")
        self.assertEqual(self.profile_files(), [])

    def test_disabled_works_even_if_engine_import_fails(self):
        saved = sys.modules.get("core.voice_engine_onnx", "НЕТ")
        sys.modules["core.voice_engine_onnx"] = None  # импорт упадёт
        self.addCleanup(self._restore_module, "core.voice_engine_onnx", saved)
        voice_id.reset_engine_cache()
        self.addCleanup(voice_id.reset_engine_cache)
        assistant = voice_id.VoiceId(engine=voice_id.ENGINE_AUTO, enabled=False,
                                     data_dir=self.data)
        match = assistant.identify(_speech(), SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertIn("выключ", match.reason.lower())

    def test_disabled_identify_is_fast(self):
        assistant = self.make(enabled=False)
        started = time.monotonic()
        for _ in range(5):
            assistant.identify(_speech(seconds=1.0), SAMPLE_RATE)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0, "выключенный identify тормозит: %.3f с" % elapsed)

    def test_enable_disable_cycles_keep_profiles(self):
        assistant = self.enroll()
        path = self.profile_files()[0]
        assistant.set_enabled(False)
        assistant.set_enabled(True)
        self.assertTrue(path.is_file(), "переключение режима потеряло профиль")
        self.assertEqual(assistant.identify(_speech(), SAMPLE_RATE).verdict,
                         voice_id.VERDICT_OWNER)

    @staticmethod
    def _restore_module(name: str, saved):
        if saved == "НЕТ":
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = saved


# ---------------------------------------------------------------------------
# 6. БЕЗ ПРАВ АДМИНИСТРАТОРА
# ---------------------------------------------------------------------------


@requires_voice
class PrivilegeTests(VoiceCase):
    def test_sources_ask_for_no_privileges(self):
        for source in VOICE_SOURCES:
            text = source.read_text(encoding="utf-8").lower()
            for marker in PRIVILEGE_MARKERS:
                with self.subTest(source=source.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_module_has_no_shell_or_registry_calls(self):
        needles = ("shell32.shellexecute", "createprocessw", "winexec", "winreg",
                   "ctypes.windll", "subprocess.")
        for source in VOICE_SOURCES:
            text = source.read_text(encoding="utf-8").lower()
            for needle in needles:
                with self.subTest(source=source.name, needle=needle):
                    self.assertNotIn(needle, text)


# ---------------------------------------------------------------------------
# 8. СЕКРЕТЫ РЯДОМ
# ---------------------------------------------------------------------------


@requires_voice
class NeighbourDataTests(VoiceCase):
    def test_key_bin_is_untouched_and_not_mistaken_for_profile(self):
        key_file = Path(self.data) / "key.bin"
        blob = bytes(range(64))
        key_file.write_bytes(blob)
        assistant = self.make()
        self.assertEqual(assistant.profiles(), [], "key.bin принят за профиль")
        assistant.enroll("Олег", [(_speech(), SAMPLE_RATE)])
        assistant.identify(_speech(), SAMPLE_RATE)
        assistant.forget("Олег")
        self.assertEqual(key_file.read_bytes(), blob, "модуль испортил key.bin")

    def test_foreign_files_in_voice_dir_are_ignored(self):
        folder = self.voice_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "key.bin").write_bytes(b"\x00\x01\x02")
        (folder / "ecapa.onnx").write_bytes(b"not a model")
        assistant = self.make()
        self.assertEqual(assistant.profiles(), [])
        self.enroll()
        self.assertEqual(len(assistant.profiles()), 1)
        self.assertEqual(assistant.identify(_speech(), SAMPLE_RATE).verdict,
                         voice_id.VERDICT_OWNER)

    def test_journal_has_no_vectors_after_voice_flow(self):
        try:
            from core.tools import journal
        except Exception as exc:  # noqa: BLE001 — журнала может ещё не быть
            self.skipTest("журнала действий нет: %s" % exc)
        assistant = self.enroll()
        assistant.identify(_speech(), SAMPLE_RATE)
        assistant.forget("Олег")
        path = Path(journal.journal_path())
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        for form in self.leak_forms(VECTOR):
            self.assertNotIn(form, text, "вектор попал в журнал действий")
        self.assertNotIn(str(self.data), text, "в журнале путь каталога голосов")

    def test_module_never_hands_profile_to_chat(self):
        # Профиль — обычный .json; сам голосовой модуль никуда его не отдаёт:
        # ни chatcontent, ни llm не импортируются (проверка в NetworkIsolationTests).
        self.enroll()
        payload = json.loads(self.profile_files()[0].read_text(encoding="utf-8"))
        self.assertIn("vector", payload)  # файл действительно содержит биометрию
        self.assertEqual(_imported(_import_lines(VOICE_ID_SRC.read_text(encoding="utf-8")),
                                   "chatcontent"), [])

    def test_voice_tool_reports_names_without_vectors(self):
        """Инструмент «голос» показывает имена и счётчики, но не числа вектора."""
        try:
            from core.tools import voice as voice_tool
        except Exception as exc:  # noqa: BLE001 — инструмента может ещё не быть
            self.skipTest("инструмента голоса нет: %s" % exc)
        assistant = self.enroll()
        forms = self.leak_forms(self.stored_vector(self.profile_files()[0]))
        with mock.patch.object(voice_tool, "_instance", return_value=assistant):
            status = voice_tool._status_text(voice_id)
            listing = voice_tool._list_text(voice_id)
        for text in (status, listing):
            self.assertIn("Олег", text)
            for form in forms:
                self.assertNotIn(form, text, "инструмент показал вектор голоса")


# ---------------------------------------------------------------------------
# 5. НЕ В РЕПОЗИТОРИИ И НЕ В ПОСТАВКЕ
# ---------------------------------------------------------------------------


class RepositoryTests(KaraTestCase, unittest.TestCase):
    """Проверки репозитория выполняются и без core/voice_id.py."""

    def git(self, *args) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(["git", "-C", str(PROJECT), *args],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            self.skipTest("git недоступен: %s" % exc)
        if proc.returncode == 128:
            self.skipTest("это не git-репозиторий: %s" % proc.stderr.strip()[:120])
        return proc

    def test_git_tracks_no_model_and_no_profiles(self):
        proc = self.git("ls-files")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tracked = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        bad = [p for p in tracked
               if p.lower().endswith((".onnx", ".onnx.part", ".onnx.sha256",
                                      ".wav", ".mp3", ".kara-tmp"))]
        self.assertEqual(bad, [], "в git попали бинарные/голосовые файлы: %s" % bad)
        stray_json = [p for p in tracked
                      if p.replace("\\", "/").startswith("voice/") and p.endswith(".json")
                      and not p.endswith("voice/model.json")]
        self.assertEqual(stray_json, [], "в git попали профили: %s" % stray_json)

    def test_gitignore_excludes_model_and_build_environment(self):
        for path in ("voice/ecapa.onnx", "voice/ecapa.onnx.part", "voice/ecapa.onnx.sha256",
                     ".build-voice/x", "installer/stage/Kara/x", ".voice-samples/x.wav",
                     # Эталоны клона — записи, как и модель: в git их не храним,
                     # в поставку их кладёт build.ps1 с машины сборки.
                     "voice-local/voice/reference-4s.wav",
                     "voice-local/voice/variants/calm/reference.wav"):
            with self.subTest(path=path):
                proc = self.git("check-ignore", path)
                self.assertEqual(proc.returncode, 0, "%s не исключён .gitignore" % path)

    def test_manifest_is_committable(self):
        proc = self.git("check-ignore", "voice/model.json")
        self.assertNotEqual(proc.returncode, 0,
                            "манифест модели не должен быть исключён из git")

    def test_default_data_dir_is_outside_the_project(self):
        default = Path(paths._default_data_dir()).resolve()
        self.assertFalse(str(default).lower().startswith(str(PROJECT).lower()),
                         "каталог данных внутри проекта: %s" % default)
        self.assertTrue(str(default), "каталог данных не определён")

    def test_build_script_copies_model_and_can_require_it(self):
        text = BUILD_PS1.read_text(encoding="utf-8")
        self.assertIn("-RequireVoiceModel", text)
        self.assertIn("$voiceModel", text)
        self.assertIn("ecapa.onnx", text)
        self.assertRegex(text, r"Copy-Item[^\n]*\$voiceModel", "модель не копируется в стенд")
        self.assertIsNone(re.search(r"Copy-Item[^\n]*LOCALAPPDATA", text, re.IGNORECASE),
                          "build.ps1 копирует пользовательские данные")

    def test_build_script_does_not_copy_voice_samples(self):
        text = BUILD_PS1.read_text(encoding="utf-8")
        self.assertNotIn(".voice-samples", text)

    def test_public_release_excludes_biometrics_and_personal_dict(self):
        """PublicRelease: биометрия (wav/чекпойнт) и личный словарь не выходят."""
        text = BUILD_PS1.read_text(encoding="utf-8")
        self.assertIn("[switch]$PublicRelease", text, "нет режима публичного релиза")
        self.assertIn("PublicRelease", text)
        self.assertIn("personal.tsv", text, "личный словарь не исключается")
        self.assertIn("model_1800_ema.pt", text, "файнтюн владельца не исключается")

    def test_kara_iss_does_not_overwrite_personal_dict(self):
        """Обновление не должно затирать личный словарь пользователя."""
        iss = PROJECT / "installer" / "kara.iss"
        text = iss.read_text(encoding="utf-8")
        self.assertRegex(
            text, r'Excludes:[^\n]*personal\.tsv',
            "kara.iss перезаписывает personal.tsv при обновлении",
        )

    def test_install_ps1_can_fetch_open_model(self):
        """Без файнтюна установщик качает открытую базу, а не просто отказывает."""
        install = PROJECT / "voice-local" / "install.ps1"
        text = install.read_text(encoding="utf-8")
        self.assertIn("Misha24-10/F5-TTS_RUSSIAN", text, "нет имени открытой модели")
        self.assertIn("hf_hub_download", text, "нет скачивания через huggingface_hub")


@unittest.skipUnless(STAGE.is_dir(), "стенда нет")
class StagePrivacyTests(KaraTestCase, unittest.TestCase):
    def test_stage_has_no_user_data(self):
        for name in ("key.bin", "history.json", "settings.json", "memory.md",
                     "bridge.token", ".welcomed", ".env", "core.log"):
            with self.subTest(name=name):
                self.assertFalse((STAGE / name).exists(), "в поставке нашлись данные пользователя: %s" % name)
        for pattern in ("*.wav", "*.mp3", "*.kara-tmp"):
            found = [str(p) for p in STAGE.rglob(pattern)]
            self.assertEqual(found, [], "в поставке голосовые файлы: %s" % found)

    def test_stage_voice_dir_has_no_profiles(self):
        voice_dir = STAGE / "voice"
        if not voice_dir.is_dir():
            self.skipTest("в стенде нет voice/ (стенд собран до правки build.ps1)")
        extra = [p.name for p in voice_dir.iterdir()
                 if p.name not in ("ecapa.onnx", "ecapa.onnx.sha256", "model.json")]
        self.assertEqual(extra, [], "в поставке лишние файлы голоса: %s" % extra)

    def test_stage_scripts_do_not_fetch_or_export_models(self):
        scripts = STAGE / "scripts"
        for name in ("fetch_voice_model.py", "export_voice_model.py"):
            with self.subTest(name=name):
                self.assertFalse((scripts / name).exists(),
                                 "в поставке сетевой скрипт получения модели: %s" % name)

    def test_stage_core_has_no_profiles(self):
        found = [str(p) for p in (STAGE / "core").rglob("*.json")]
        self.assertEqual(found, [], "в исходниках поставки json-профили: %s" % found)


if __name__ == "__main__":
    unittest.main()
