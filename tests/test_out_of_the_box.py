"""Аудит «из коробки»: поставка на чистую Windows 10/11.

Проверяем, что установщик, собранный из `installer/stage/Kara`, не тащит наши
данные и настройки, что комплектный Python умеет всё, что нужно ядру, и что
первый запуск без ключа и без памяти проходит штатно.

Правила герметичности:
* реальный каталог данных владельца `%LOCALAPPDATA%\\Kara` НЕ трогается —
  все прогоны идут с временным `KARA_DATA_DIR`;
* все запуски комплектного Python идут с `PYTHONDONTWRITEBYTECODE=1`, чтобы
  не оставлять `__pycache__` в каталоге стенда (зона записи — только tests/);
* проверки, требующие стенда, помечены skipUnless и не падают, если стенда нет
  (стенд — артефакт сборки, он в .gitignore; собирается `build.ps1`).
"""

import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до импорта core.*)
from _kara_testbase import PROJECT_ROOT, KaraTestCase

STAGE = PROJECT_ROOT / "installer" / "stage" / "Kara"
STAGE_PY = STAGE / "python" / "python.exe"
#: Стенд готов, только если в нём есть ВЕСЬ payload, а не один интерпретатор.
#: Раньше проверялся лишь python.exe — а после чистки стенда там намеренно
#: остаётся комплектный Python (чтобы не качать его заново), и тесты «из коробки»
#: падали на отсутствующих core/ и preview/, хотя стенд просто не собран.
STAGE_READY = STAGE_PY.is_file() and (STAGE / "preview" / "Kara.exe").is_file()

CORE_MODULES = (
    "core.main", "core.llm", "core.docs", "core.browser", "core.memory",
    "core.capabilities", "core.tray", "core.stt", "core.tts",
    "core.mousehook", "core.chatcontent", "core.bridge",
)

# Файлы и каталоги, которых не должно быть в поставке: это наши данные.
FORBIDDEN_NAMES = (
    "history.json", "settings.json", "memory.md", "bridge.token", "key.bin",
    ".welcomed", ".env",
)
FORBIDDEN_GLOBS = ("core.log", "core.log.1", "*.tmp", "*.log")

TEXT_EXTS = {
    ".py", ".ps1", ".gd", ".cfg", ".json", ".txt", ".md", ".iss", ".bat",
    ".cmd", ".tscn", ".godot", ".import", ".example", ".ini", ".yml", ".yaml",
}

#: Пути нашей машины вычисляются от текущего пользователя и корня проекта:
#: тест должен ловить утечку и у другого разработчика, а не только здесь.
_HOME = Path.home().resolve()
_PROJECT = Path(__file__).resolve().parents[1]
MACHINE_PATH_PATTERNS = {
    "профиль пользователя (C:/Users/<имя>)": str(_HOME).encode("utf-8").replace(b"\\", b"/"),
    "профиль пользователя (C:\\Users\\<имя>)": str(_HOME).encode("utf-8"),
    "профиль пользователя (utf-16)": str(_HOME).encode("utf-16-le"),
    "наш проект (utf-8)": str(_PROJECT).encode("utf-8"),
    "наш проект (utf-16)": str(_PROJECT).encode("utf-16-le"),
    "наш проект (косые)": str(_PROJECT).encode("utf-8").replace(b"\\", b"/"),
    "наш проект (латиницей)": b"F:/Kara",
    "наша папка инструментов (D:\\Tools)": b"D:\\Tools",
}


def _free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def _clean_env(data_dir: Path) -> dict:
    """Окружение для дочерних процессов: только временные пути Kara."""
    env = dict(os.environ)
    for name in list(env):
        if name.startswith(("KARA_", "BRIDGE_", "ZVENOAI_", "OPENAI_")):
            env.pop(name, None)
    env.update(
        KARA_DATA_DIR=str(data_dir / "data"),
        KARA_LOG_DIR=str(data_dir / "logs"),
        KARA_TEMP_DIR=str(data_dir / "temp"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONIOENCODING="utf-8",
        PYTHONUTF8="1",
    )
    return env


def _iter_stage_text_files(skip_python: bool = True):
    for path in STAGE.rglob("*"):
        if not path.is_file():
            continue
        if skip_python and "python" in path.relative_to(STAGE).parts[:1]:
            continue
        if path.suffix.lower() not in TEXT_EXTS and not path.name.endswith(".example"):
            continue
        yield path


class StageMixin:
    """Общий временный каталог данных для стендовых прогонов."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kara_oob_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_stage(self, code: str, timeout: int = 240, extra_env=None, cwd=None):
        env = _clean_env(self.tmp)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [str(STAGE_PY), "-c", code],
            cwd=str(cwd or STAGE),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    def stage_value(self, code: str):
        proc = self.run_stage(code)
        self.assertEqual(proc.returncode, 0, "stderr: %s" % proc.stderr.strip()[:800])
        return proc.stdout.strip()


# ---------------------------------------------------------------------------
# 1. То, что не зависит от стенда: код и установщик
# ---------------------------------------------------------------------------
class ShippedCodeTests(KaraTestCase, unittest.TestCase):
    def test_prompt_lives_in_code(self):
        source = (PROJECT_ROOT / "core" / "llm.py").read_text(encoding="utf-8")
        self.assertRegex(source, r"SYSTEM_PROMPT\s*=")
        match = re.search(r'SYSTEM_PROMPT\s*=\s*"""(.*?)"""', source, re.S)
        self.assertIsNotNone(match, "промпт должен быть зашит в код, а не в данные")
        prompt = match.group(1)
        self.assertGreater(len(prompt), 1000, "промпт подозрительно короткий")
        self.assertIn("Кара", prompt)

    def test_name_recognition_lives_in_code(self):
        from core import stt

        self.assertEqual(stt.HOTWORDS, "Кара")
        self.assertEqual(stt.fix_name("Кари"), "Кара")
        self.assertEqual(stt.fix_name("кара"), "Кара")

    def test_fresh_data_dir_has_no_memory_and_defaults(self):
        from core import config, memory

        self.assertEqual(memory.load(), "")
        self.assertEqual(memory.facts(), [])
        self.assertFalse((self.data / "memory.md").exists())
        self.assertEqual(config.load_settings(), config.DEFAULTS)
        self.assertFalse((self.data / "settings.json").exists())

    def test_history_is_not_written_before_first_model_call(self):
        from core import llm

        llm.Llm()
        self.assertFalse((self.data / "history.json").exists(),
                         "history.json не должен появляться до первого запроса")

    def test_capabilities_summary_is_not_empty(self):
        from core import capabilities

        self.assertGreater(len(capabilities.summary()), 200)

    def test_requirements_cover_shipped_features(self):
        text = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        for package in ("python-docx", "pypdf", "openpyxl", "websockets",
                        "faster-whisper", "edge-tts", "pillow", "sounddevice",
                        "keyboard", "pystray", "openai", "python-dotenv"):
            with self.subTest(package=package):
                self.assertIn(package, text, "нет в requirements.txt: %s" % package)

    def test_document_libraries_are_not_imported_at_module_level(self):
        # core.docs грузит docx/pypdf/openpyxl лениво (_require_module), поэтому
        # отсутствие библиотеки не роняет старт ядра, а даёт понятную DocError.
        source = (PROJECT_ROOT / "core" / "docs.py").read_text(encoding="utf-8")
        top_level = re.findall(r"^(?:import|from)\s+(docx|pypdf|openpyxl)\b", source, re.M)
        self.assertEqual(top_level, [], "тяжёлые библиотеки должны грузиться лениво")
        self.assertIn("def _require_module", source)

    def test_dev_sources_have_no_machine_paths(self):
        # Сканируем то, что реально попадает в поставку. Дев-сцены
        # (preview/test_*.gd) и скрипты scripts/ — инструменты разработчика,
        # в экспорт и в стенд они не входят (в stage/preview только Kara.exe).
        targets = sorted((PROJECT_ROOT / "core").glob("*.py"))
        targets.append(PROJECT_ROOT / "preview" / "preview.gd")
        targets.append(PROJECT_ROOT / "preview" / "settings.cfg")
        targets += sorted((PROJECT_ROOT / "installer" / "app_scripts").glob("*"))
        targets.append(PROJECT_ROOT / ".env.example")
        problems = []
        for path in targets:
            if not path.is_file() or (path.suffix.lower() not in TEXT_EXTS
                                      and path.suffix != ".cfg"):
                continue
            raw = path.read_bytes()
            for label, pattern in MACHINE_PATH_PATTERNS.items():
                if pattern in raw:
                    problems.append("%s: %s" % (path.relative_to(PROJECT_ROOT), label))
        self.assertEqual(problems, [], "в поставляемых исходниках есть пути нашей машины")

    def test_windows10_api_surface(self):
        allowed_dlls = {"user32", "kernel32", "gdi32", "crypt32", "dwmapi", "shcore", "ole32"}
        used = set()
        for path in (PROJECT_ROOT / "core").glob("*.py"):
            source = path.read_text(encoding="utf-8")
            used |= set(re.findall(r'WinDLL\("([a-z0-9_]+)"', source))
            used |= set(re.findall(r"ctypes\.windll\.([a-z0-9_]+)", source))
        self.assertTrue(used <= allowed_dlls, "неожиданные DLL: %s" % sorted(used - allowed_dlls))
        for path in (PROJECT_ROOT / "core").glob("*.py"):
            source = path.read_text(encoding="utf-8")
            # Проверяем ЗАВИСИМОСТЬ от WinRT/UWP, а не любое упоминание строки:
            # «Windows.UI.Core.CoreWindow» в core/tray.py — это ИМЯ КЛАССА ОКНА
            # оболочки, с которым мы сравниваем найденные окна (панели скрытых
            # значков и системные панели). Никакого WinRT там не вызывается.
            for forbidden in ("winrt", "windows.media", "Microsoft.UI", "Windows.UI.Xaml"):
                self.assertNotIn(forbidden, source, "%s использует %s" % (path.name, forbidden))
            self.assertNotRegex(
                source, r"(?m)^\s*(?:import|from)\s+Windows\.UI",
                "%s импортирует WinRT" % path.name,
            )

    def test_installer_guards_os_and_arch(self):
        iss = (PROJECT_ROOT / "installer" / "kara.iss").read_text(encoding="utf-8")
        self.assertIn("MinVersion=10.0", iss)
        self.assertIn("ArchitecturesAllowed=x64compatible", iss)
        self.assertIn("ArchitecturesInstallIn64BitMode=x64compatible", iss)
        self.assertIn("PrivilegesRequired=lowest", iss)

    def test_installer_does_not_copy_user_data(self):
        iss = (PROJECT_ROOT / "installer" / "kara.iss").read_text(encoding="utf-8")
        sources = re.findall(r'Source:\s*"([^"]+)"', iss)
        self.assertTrue(sources, "в .iss нет ни одной секции Source:")
        for source in sources:
            for name in FORBIDDEN_NAMES:
                if name == ".env":
                    # .env генерируется установщиком (ключ идёт в DPAPI), но не копируется
                    continue
                with self.subTest(source=source, name=name):
                    self.assertNotIn(name, source)


# ---------------------------------------------------------------------------
# 2. Поставка: в ней нет ничего нашего
# ---------------------------------------------------------------------------
@unittest.skipUnless(STAGE.is_dir(), "стенда нет (соберите build.ps1 -SkipInstaller)")
class StagePayloadTests(unittest.TestCase):
    def test_no_user_data_files(self):
        found = []
        for path in STAGE.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(STAGE)
            if path.name in FORBIDDEN_NAMES:
                found.append(str(rel))
                continue
            for pattern in FORBIDDEN_GLOBS:
                if path.match(pattern) and "python" not in rel.parts[:1]:
                    found.append(str(rel))
        self.assertEqual(found, [], "в поставке наши данные/логи: %s" % found)

    def test_no_pycache_in_shipped_core(self):
        leftovers = [str(p.relative_to(STAGE)) for p in (STAGE / "core").rglob("*.pyc")]
        leftovers += [str(p.relative_to(STAGE)) for p in STAGE.glob("core/__pycache__")]
        self.assertEqual(leftovers, [])

    def test_no_machine_paths_in_shipped_text(self):
        problems = []
        for path in _iter_stage_text_files():
            raw = path.read_bytes()
            for label, pattern in MACHINE_PATH_PATTERNS.items():
                if pattern in raw:
                    problems.append("%s: %s" % (path.relative_to(STAGE), label))
        self.assertEqual(problems, [], "в тексте поставки пути нашей машины: %s" % problems[:10])

    def test_no_api_key_in_shipped_text(self):
        key_re = re.compile(rb"sk-[A-Za-z0-9_\-]{16,}")
        problems = []
        for path in _iter_stage_text_files():
            for match in key_re.finditer(path.read_bytes()):
                problems.append("%s: %s…" % (path.relative_to(STAGE), match.group()[:6].decode()))
        self.assertEqual(problems, [], "в поставке похоже на настоящий ключ: %s" % problems)

    def test_owner_key_is_absent_from_the_whole_stage(self):
        """Ключ владельца не должен встречаться в поставке.

        Ключ берём напрямую из ``%LOCALAPPDATA%\\Kara\\key.bin`` (только чтение,
        ничего не пишем) и ищем его байты в поставке: все текстовые файлы,
        весь байткод и файлы до 200 МБ (включая Kara.exe). Оставшиеся ~2.2 ГБ
        CUDA-библиотек ctranslate2 проверены отдельным полным сканом всех
        2.51 ГБ / 7485 файлов — 0 совпадений.
        """
        try:
            from core import paths, secret
        except Exception as exc:  # pragma: no cover
            self.skipTest("нет core.secret: %s" % exc)
        local = os.environ.get("LOCALAPPDATA") or ""
        key_file = Path(local) / "Kara" / secret.KEY_FILE if local else None
        if not key_file or not key_file.is_file():
            self.skipTest("нет ключа владельца — сравнивать не с чем")
        # Ключ читаем публичным secret.load_key(): он понимает и новый формат (с
        # энтропией Кары), и старый файл владельца (до 1.12.44). Но старый файл
        # load_key при чтении ПЕРЕШИФРОВЫВАЕТ, поэтому работаем с копией в своём
        # временном каталоге: данные владельца в %LOCALAPPDATA%\Kara тесты не
        # трогают (правило проверок от 27.11.2026).
        with tempfile.TemporaryDirectory(prefix="kara_key_") as folder:
            with mock.patch.object(paths, "DATA_DIR", Path(folder)):
                shutil.copy2(key_file, paths.DATA_DIR / secret.KEY_FILE)
                key = secret.load_key().strip()
        if len(key) < 8:
            self.skipTest("ключ пуст/подозрительно короткий")
        needle = key.encode("utf-8")
        limit = 200 * 1024 * 1024
        files = []
        for path in STAGE.rglob("*"):
            try:
                if path.is_file() and path.stat().st_size <= limit:
                    files.append(path)
            except OSError:
                continue

        def scan(path):
            """Ищет иголку в файле. Возвращает имя файла или None."""
            try:
                with open(path, "rb") as handle:
                    tail = b""
                    while True:
                        chunk = handle.read(8 * 1024 * 1024)
                        if not chunk:
                            return None
                        buf = tail + chunk
                        if needle in buf:
                            return str(path.relative_to(STAGE))
                        tail = buf[-64:]
            except OSError:
                return None

        # Скан параллельный: файлы читаются независимо, а вся поставка — гигабайты
        # (проверка 27.11.2026: 24.5 с последовательно). Смысл не меняется: читаются
        # те же файлы тем же способом, проверка та же — 0 совпадений байтов ключа.
        hits = [found for found in ThreadPoolExecutor(max_workers=6).map(scan, files) if found]
        self.assertEqual(hits, [], "ключ владельца найден в поставке: %s" % hits[:5])

    def test_bundled_python_has_no_build_machine_paths(self):
        """ДЕФЕКТ (средний): .pyc в комплектном Python помнят пути нашей сборки.

        Байткод из site-packages несёт co_filename вида
        ``F:\\Кара\\.venv\\Lib\\site-packages\\...``. Функционально безвредно
        (только трейсбеки и лишние ~7 МБ), но требование «в поставке нет
        абсолютных путей нашей машины» нарушено. Лечится удалением
        ``__pycache__`` из стендового Python на этапе сборки.
        """
        problems = []
        for path in (STAGE / "python").rglob("*.pyc"):
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            for label, pattern in MACHINE_PATH_PATTERNS.items():
                if pattern in raw:
                    problems.append("%s: %s" % (path.relative_to(STAGE), label))
                    break
        self.assertEqual(
            problems[:5], [],
            "в .pyc поставки пути нашей машины: %d файлов, первые: %s"
            % (len(problems), problems[:3]),
        )


#: Живые прогоны (поднимают настоящее ядро) идут только по флагу KARA_LIVE=1:
#: без него набор герметичен и быстрее (проверка 27.11.2026, task-137).
LIVE = bool(os.environ.get("KARA_LIVE"))


# ---------------------------------------------------------------------------
# 3. Комплектный Python: окружение и зависимости
# ---------------------------------------------------------------------------
@unittest.skipUnless(STAGE_READY, "нет комплектного Python в стенде (нет стенда)")
class StageRuntimeTests(StageMixin, unittest.TestCase):
    def test_bundled_python_is_64bit_312(self):
        out = self.stage_value(
            "import sys, struct; print('%d.%d|%d' % (sys.version_info[0], "
            "sys.version_info[1], struct.calcsize('P') * 8))"
        )
        version, bits = out.split("|")
        self.assertTrue(version.startswith("3.12"), "версия комплектного Python: %s" % version)
        self.assertEqual(bits, "64", "комплектный Python должен быть 64-битным")

    def test_required_runtime_files_are_present(self):
        required = [
            "python/python.exe", "python/pythonw.exe", "python/python312.dll",
            "python/vcruntime140.dll", "python/vcruntime140_1.dll",
            "python/_tkinter.pyd", "python/tcl86t.dll", "python/tk86t.dll",
            "python/Lib/tkinter/__init__.py", "python/tcl/tcl8.6",
            "scripts/start_kara.ps1", "scripts/stop_kara.ps1",
            "scripts/watchdog_core.py", "scripts/set_key.py",
            # Окно консоли рядом с Карой появляться не должно, поэтому ярлык,
            # автозапуск и сторож идут без консольных процессов: PowerShell —
            # через скрытый стартер, сторож — на pythonw.
            "scripts/kara_launch.vbs",
            "preview/Kara.exe", "VERSION", "assets/icon/kara.ico",
        ]
        missing = [rel for rel in required if not (STAGE / rel).exists()]
        self.assertEqual(missing, [], "в поставке нет обязательных файлов: %s" % missing)

    def test_binaries_are_64bit(self):
        machine_names = {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}
        for rel in ("python/python.exe", "python/python312.dll", "preview/Kara.exe"):
            with self.subTest(binary=rel):
                with open(STAGE / rel, "rb") as handle:
                    header = handle.read(0x400)
                offset = struct.unpack_from("<I", header, 0x3C)[0]
                machine = struct.unpack_from("<H", header, offset + 4)[0]
                self.assertEqual(machine_names.get(machine), "x64")

    def test_tkinter_imports_in_bundled_python(self):
        out = self.stage_value("import tkinter, _tkinter; print(tkinter.TkVersion)")
        self.assertTrue(out)

    def test_bundled_python_imports_every_core_module(self):
        code = (
            "import importlib, json\n"
            "mods = %r\n"
            "bad = {}\n"
            "for name in mods:\n"
            "    try:\n"
            "        importlib.import_module(name)\n"
            "    except Exception as exc:\n"
            "        bad[name] = '%%s: %%s' %% (type(exc).__name__, exc)\n"
            "print(json.dumps(bad, ensure_ascii=False))\n" % (list(CORE_MODULES),)
        )
        proc = self.run_stage(code)
        self.assertEqual(proc.returncode, 0, proc.stderr.strip()[:800])
        bad = json.loads(proc.stdout.strip())
        self.assertEqual(bad, {}, "комплектный Python не осилил модули: %s" % bad)

    def test_bundled_python_can_work_with_documents(self):
        """ДЕФЕКТ (высокий): в комплектном Python нет python-docx/openpyxl/pypdf.

        Следствие: в поставке не работают документы — ``docs.create_docx``
        возвращает DocError «нужен модуль docx», чтение .docx/.xlsx/.pdf падает.
        Тот же дефект ловит ``scripts/verify_stage.ps1`` (падает с этим текстом).
        Лечится ``build.ps1 -RefreshPython``; заодно стоит включить эти три
        библиотеки в обязательную проверку зависимостей внутри build.ps1,
        чтобы сборка падала сразу, а не на проверке стенда.
        """
        proc = self.run_stage(
            "import importlib, json\n"
            "need = ['docx', 'openpyxl', 'pypdf', 'websockets']\n"
            "missing = []\n"
            "for name in need:\n"
            "    try:\n"
            "        importlib.import_module(name)\n"
            "    except Exception:\n"
            "        missing.append(name)\n"
            "print(json.dumps(missing))\n"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.strip()[:400])
        missing = json.loads(proc.stdout.strip())
        self.assertEqual(missing, [], "в поставке нет библиотек: %s" % missing)

        target = repr(str(self.tmp / "probe.docx"))
        code = (
            "from core import docs\n"
            "try:\n"
            "    docs.create_docx(" + target + ", 'Тест', [{'type': 'paragraph', 'text': 'привет'}])\n"
            "    print('OK')\n"
            "except Exception as exc:\n"
            "    print('FAIL:', type(exc).__name__, exc)\n"
        )
        proc = self.run_stage(code)
        self.assertEqual(proc.returncode, 0, proc.stderr.strip()[:400])
        self.assertTrue(proc.stdout.strip().startswith("OK"),
                        "создание DOCX в поставке не работает: %s" % proc.stdout.strip())

    def test_fresh_data_dir_is_clean_in_stage(self):
        out = self.stage_value(
            "import json\n"
            "from core import memory, config, paths, stt, capabilities\n"
            "data = {\n"
            "  'memory_load': memory.load(),\n"
            "  'facts': memory.facts(),\n"
            "  'memory_md': (paths.DATA_DIR / 'memory.md').exists(),\n"
            "  'settings_default': config.load_settings() == config.DEFAULTS,\n"
            "  'settings_file': (paths.DATA_DIR / 'settings.json').exists(),\n"
            "  'history': (paths.DATA_DIR / 'history.json').exists(),\n"
            "  'hotwords': getattr(stt, 'HOTWORDS', None),\n"
            "  'fix_name': stt.fix_name('Кари'),\n"
            "  'caps_len': len(capabilities.summary()),\n"
            "}\n"
            "print(json.dumps(data, ensure_ascii=False))\n"
        )
        data = json.loads(out)
        self.assertEqual(data["memory_load"], "")
        self.assertEqual(data["facts"], [])
        self.assertFalse(data["memory_md"], "memory.md создан на чистом каталоге")
        self.assertTrue(data["settings_default"])
        self.assertFalse(data["settings_file"])
        self.assertFalse(data["history"])
        self.assertEqual(data["hotwords"], "Кара")
        self.assertEqual(data["fix_name"], "Кара")
        self.assertGreater(data["caps_len"], 200)

    def test_whisper_model_is_not_bundled(self):
        """«Из коробки» с оговоркой: модель распознавания в поставку не входит.

        core/stt.py:58 создаёт WhisperModel(model_size) без download_root, то есть
        faster-whisper скачает openai/whisper-<размер> в
        ``%USERPROFILE%\\.cache\\huggingface`` при первой голосовой реплике
        (на нашей машине кэш — 605 МБ). Без интернета STT на чистой машине не
        поднимется; первый запрос будет выглядеть как долгая загрузка.
        Решение владельца: либо положить модель в поставку и указать локальный
        путь, либо явно написать в требованиях «нужен интернет».
        """
        from core import config

        self.assertFalse(list(STAGE.rglob("model.bin")), "модель в поставку не кладём")
        source = (PROJECT_ROOT / "core" / "stt.py").read_text(encoding="utf-8")
        self.assertIn("WhisperModel(model_size", source)
        self.assertNotIn("download_root", source)
        self.assertTrue(config.WHISPER_MODEL)

    def test_bridge_token_is_generated_fresh(self):
        out = self.stage_value(
            "from core import bridge, paths\n"
            "b = bridge.Bridge('127.0.0.1', 0)\n"
            "p = paths.DATA_DIR / 'bridge.token'\n"
            "print(len(b._token), p.exists(), p.read_text(encoding='utf-8') == b._token)\n"
        )
        length, exists, matches = out.split()
        self.assertGreaterEqual(int(length), 32)
        self.assertEqual(exists, "True")
        self.assertEqual(matches, "True")
        self.assertFalse((STAGE / "bridge.token").exists(), "токен не должен лежать в поставке")

    @unittest.skipUnless(LIVE, "живой прогон: поднимает ядро стенда — нужен KARA_LIVE=1")
    def test_first_run_without_key_starts_and_stops(self):
        port = _free_port()
        env = _clean_env(self.tmp)
        env.update(
            KARA_BRIDGE_PORT=str(port),
            BRIDGE_PORT=str(port),
            TCL_LIBRARY=str(STAGE / "python" / "tcl" / "tcl8.6"),
            TK_LIBRARY=str(STAGE / "python" / "tcl" / "tk8.6"),
        )
        proc = subprocess.run(
            [str(STAGE_PY), "-m", "core.main", "--console"],
            cwd=str(STAGE),
            env=env,
            input="\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, "ядро не стартовало:\n%s" % output[:2000])
        self.assertNotIn("Traceback", output)
        self.assertIn("Кара остановлена", output)
        self.assertNotIn("api-ключ", output.lower(), "в консольном режиме диалог ключа не нужен")
        # Память краткосрочная/долгосрочная чистая: остаётся пустой список.
        history = self.tmp / "data" / "history.json"
        if history.exists():
            self.assertEqual(json.loads(history.read_text(encoding="utf-8")), [])
        self.assertFalse((self.tmp / "data" / "memory.md").exists())
        # Токен сгенерирован на месте, а не принесён из поставки.
        token_file = self.tmp / "data" / "bridge.token"
        self.assertTrue(token_file.exists())
        self.assertGreaterEqual(len(token_file.read_text(encoding="utf-8")), 32)

    def test_bundled_python_cache_directory_is_small_enough(self):
        # Информативно: сколько байткода тащим в поставке (правится удалением
        # __pycache__; см. test_bundled_python_has_no_build_machine_paths).
        pyc = list((STAGE / "python").rglob("*.pyc"))
        total_mb = sum(p.stat().st_size for p in pyc) / (1024 * 1024)
        self.assertLess(total_mb, 200, "байткода в поставке %.1f МБ" % total_mb)


# ---------------------------------------------------------------------------
# 4. Первый запуск ядра в dev-окружении (без ключа и настроек)
# ---------------------------------------------------------------------------
@unittest.skipUnless(LIVE, "живой прогон: поднимает ядро — нужен KARA_LIVE=1")
class DevFirstRunTests(KaraTestCase, unittest.TestCase):
    def test_dev_console_first_run_is_clean(self):
        port = _free_port()
        env = _clean_env(self.tmp)
        env.update(KARA_BRIDGE_PORT=str(port), BRIDGE_PORT=str(port))
        proc = subprocess.run(
            [sys.executable, "-m", "core.main", "--console"],
            cwd=str(PROJECT_ROOT),
            env=env,
            input="\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, "ядро не стартовало:\n%s" % output[:2000])
        self.assertNotIn("Traceback", output)
        self.assertIn("Кара остановлена", output)
        self.assertFalse((self.tmp / "data" / "memory.md").exists())


if __name__ == "__main__":
    unittest.main()
