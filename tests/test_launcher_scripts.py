"""Тесты скриптов остановки Кары, упаковки app_scripts и текста без ключа (task-40).

Проверяются дефекты репетиции «новой машины» (task-39):

1) скрипт остановки гасил только старый powershell-сторож, а в поставке сторож —
   python (`pythonw -u …\\scripts\\watchdog_core.py`), поэтому он оставался жить
   и поднимал ядро во время сборки. Дефект был в двух скриптах: в поставке
   (`installer/app_scripts/stop_kara.ps1`) и в дереве разработки
   (`scripts/stop_kara.ps1`, его зовут build.ps1, core_restart.ps1,
   acceptance_live.ps1);
2) без ключа API человек видел «Что-то пошло не так: API-ключ не настроен».

Проверки скриптов настоящие: во временном каталоге собирается фальшивый «стенд»
с фальшивыми сторожем и ядром на своём Python, затем запускается сам скрипт
через powershell.exe 5.1. Настоящая установка Кары не затрагивается — скрипты
отбирают процессы по своему корню.
"""

import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

PROJECT = Path(__file__).resolve().parent.parent
APP_SCRIPTS = PROJECT / "installer" / "app_scripts"
BUILD_PS1 = PROJECT / "build.ps1"
MAIN_SOURCE = PROJECT / "core" / "main.py"
STAGE_SCRIPTS = PROJECT / "installer" / "stage" / "Kara" / "scripts"

#: Оба скрипта остановки: поставка и дерево разработки — один и тот же дефект.
STOP_SCRIPTS = (
    ("поставка", APP_SCRIPTS / "stop_kara.ps1"),
    ("дерево разработки", PROJECT / "scripts" / "stop_kara.ps1"),
)

WINDOWS = os.name == "nt"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
#: Живые прогоны (запускают настоящие скрипты и процессы) — только по флагу.
LIVE = bool(os.environ.get("KARA_LIVE"))


def has_bom(path: Path) -> bool:
    return path.read_bytes()[:3] == b"\xef\xbb\xbf"


class StopScriptSourceTests(unittest.TestCase):
    """Быстрые проверки исходников: сторож, контроль результата, кодировка."""

    def test_both_scripts_are_in_place(self):
        for label, path in STOP_SCRIPTS:
            with self.subTest(script=label):
                self.assertTrue(path.is_file(), "нет %s" % path)
        self.assertTrue((APP_SCRIPTS / "watchdog_core.py").is_file(),
                        "в поставке нет самого сторожа")

    def test_watchdog_is_matched_in_both_kinds(self):
        for label, path in STOP_SCRIPTS:
            with self.subTest(script=label):
                low = path.read_text(encoding="utf-8-sig").lower()
                self.assertIn("watchdog_core", low, "скрипт не ищет сторожа")
                self.assertIn("watchdog_core.ps1", low,
                              "потеряна совместимость со старым сторожем")
                self.assertIn("get-ciminstance win32_process", low)

    def test_leftovers_are_checked_and_logged(self):
        for label, path in STOP_SCRIPTS:
            with self.subTest(script=label):
                low = path.read_text(encoding="utf-8-sig").lower()
                self.assertIn("watchdog.err.log", low)
                self.assertIn("не удалось остановить", low)
                # Обход процессов: сторож → ядро/окно → контроль.
                self.assertGreaterEqual(low.count("get-karaprocesses"), 3)

    def test_never_logs_command_lines(self):
        # В командной строке сторожа лежит одноразовый токен моста — в лог нельзя.
        for label, path in STOP_SCRIPTS:
            with self.subTest(script=label):
                for line in path.read_text(encoding="utf-8-sig").splitlines():
                    if "Add-Content" in line or "Write-Warning" in line:
                        self.assertNotIn("CommandLine", line)

    def test_scripts_are_powershell_5_ready(self):
        for label, path in STOP_SCRIPTS:
            with self.subTest(script=label):
                source = path.read_text(encoding="utf-8-sig")
                self.assertTrue(has_bom(path),
                                "нет UTF-8 BOM: powershell.exe 5.1 прочитает русский текст "
                                "как cp1251")
                for bad in ("??", " -Parallel", "?:"):
                    self.assertNotIn(bad, source, "синтаксис PowerShell 7: %r" % bad)
                for line in source.splitlines():
                    self.assertFalse(line.strip().startswith("exit"),
                                     "exit в скрипте завершит и вызывающий start_kara.ps1")

    def test_scripts_protect_caller_and_ancestors(self):
        """Себя, предков и вызывающего скрипт не гасит (иначе убивает сборку)."""
        for label, path in STOP_SCRIPTS:
            with self.subTest(script=label):
                source = path.read_text(encoding="utf-8-sig")
                self.assertIn("param(", source, "нет параметра -CallerPid")
                self.assertIn("$CallerPid", source)
                self.assertIn("Get-ProtectedPids", source)
                self.assertIn("[int]$PID", source, "свой PID не защищён")
                self.assertIn("ParentProcessId", source, "предки не защищены")
                self.assertIn("$cmd.Contains('stop_kara.ps1')", source,
                              "процесс, запускающий этот скрипт, не защищён")


@unittest.skipUnless(WINDOWS and POWERSHELL and LIVE,
                     "живой прогон: запускает скрипты и процессы — нужен Windows, PowerShell и KARA_LIVE=1")
class StopScriptBehaviourTests(KaraTestCase, unittest.TestCase):
    """Честный прогон на фальшивом стенде: сторож действительно гаснет."""

    def setUp(self):
        super().setUp()
        self.stands = {}
        for key, (label, source) in zip(("ship", "dev"), STOP_SCRIPTS):
            root = Path(self.tmp) / ("stand-" + key)
            (root / "scripts").mkdir(parents=True)
            (root / "python").mkdir()
            script = root / "scripts" / "stop_kara.ps1"
            shutil.copy2(source, script)
            watchdog = root / "scripts" / "watchdog_core.py"
            watchdog.write_text("import time\nwhile True: time.sleep(1)\n", encoding="utf-8")
            data = Path(self.tmp) / ("data-" + key)
            self.stands[label] = {
                "root": root, "script": script, "watchdog": watchdog,
                "data": data, "log": data / "logs" / "watchdog.err.log",
                "env": dict(os.environ, KARA_DATA_DIR=str(data)),
            }
        self.spawned = []

    def tearDown(self):
        for proc in self.spawned:
            if proc.poll() is None:
                proc.kill()
        for proc in self.spawned:
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        super().tearDown()

    def spawn(self, args):
        proc = subprocess.Popen([sys.executable, *args],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.spawned.append(proc)
        return proc

    def run_script(self, stand):
        return subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(stand["script"])],
            capture_output=True, text=True, timeout=60, env=stand["env"])

    def wait_dead(self, proc, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                return True
            time.sleep(0.1)
        return proc.poll() is not None

    def test_python_watchdog_is_stopped(self):
        for label, stand in self.stands.items():
            with self.subTest(script=label):
                proc = self.spawn(["-u", str(stand["watchdog"]), "--root", str(stand["root"])])
                time.sleep(0.8)
                self.assertTrue(proc.poll() is None, "фальшивый сторож не запустился")
                result = self.run_script(stand)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.wait_dead(proc),
                                "сторож с watchdog_core.py выжил после stop_kara.ps1 (%s)" % label)

    def test_fake_core_is_stopped(self):
        for label, stand in self.stands.items():
            with self.subTest(script=label):
                # Командная строка как у ядра: в ней есть корень стенда и core.main.
                proc = self.spawn(["-c", "import time; time.sleep(120)",
                                   str(stand["root"]), "-m", "core.main"])
                time.sleep(0.8)
                self.run_script(stand)
                self.assertTrue(self.wait_dead(proc), "ядро выжило (%s)" % label)

    def test_unrelated_process_survives(self):
        proc = self.spawn(["-c", "import time; time.sleep(120)"])
        time.sleep(0.8)
        for label, stand in self.stands.items():
            with self.subTest(script=label):
                self.run_script(stand)
        time.sleep(1.0)
        self.assertTrue(proc.poll() is None, "скрипт погасил посторонний процесс")

    def test_nothing_to_stop_is_quiet(self):
        for label, stand in self.stands.items():
            with self.subTest(script=label):
                result = self.run_script(stand)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(stand["log"].exists(),
                                 "скрипт пишет в лог, когда останавливать нечего (%s)" % label)

    def test_leftover_failure_is_logged_without_token(self):
        """Не удалось погасить — в логе понятная строка, и в ней нет токена."""
        for label, stand in self.stands.items():
            with self.subTest(script=label):
                text = stand["script"].read_text(encoding="utf-8-sig")
                text = text.replace(
                    "function Get-KaraProcesses {",
                    "function Stop-Process { param([int]$Id, [switch]$Force) }\n\n"
                    "function Get-KaraProcesses {")
                stand["script"].write_text(text, encoding="utf-8-sig")
                self.spawn(["-u", str(stand["watchdog"]), "--root", str(stand["root"])])
                time.sleep(0.8)
                self.run_script(stand)
                log = stand["log"]
                self.assertTrue(log.is_file(), "нет строки о неудачной остановке (%s)" % label)
                content = log.read_text(encoding="utf-8-sig")
                self.assertIn("не удалось остановить", content)
                self.assertIn("PID", content)
                self.assertNotIn("--token", content, "в лог попала командная строка с токеном")

    def _wrapper(self, label):
        """Обёртка-вызывающий: её командная строка содержит корень и core.main."""
        stand = self.stands[label]
        wrapper = stand["root"] / "scripts" / "wrapper.ps1"
        wrapper.write_text(
            "$ErrorActionPreference = 'SilentlyContinue'\r\n"
            "Write-Output 'before-stop'\r\n"
            "& (Join-Path $PSScriptRoot 'stop_kara.ps1')\r\n"
            "Write-Output 'after-stop'\r\n",
            encoding="utf-8-sig")
        return wrapper

    def test_caller_survives_while_watchdog_and_core_die(self):
        """Скрипт не должен гасить своего вызывающего (иначе сборка падала с -1).

        Обёртку запускаем с лишним аргументом «core.main»: так её командная
        строка похожа на командную строку сборки, из-за которой дефект и
        проявлялся.
        """
        for label, stand in self.stands.items():
            with self.subTest(script=label):
                wrapper = self._wrapper(label)
                watchdog = self.spawn(["-u", str(stand["watchdog"]),
                                       "--root", str(stand["root"])])
                core = self.spawn(["-c", "import time; time.sleep(120)",
                                   str(stand["root"]), "-m", "core.main"])
                time.sleep(0.8)
                result = subprocess.run(
                    [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
                     "-File", str(wrapper), "core.main"],
                    capture_output=True, text=True, timeout=60, env=stand["env"])
                self.assertEqual(result.returncode, 0,
                                 "вызывающий погиб (%s): %r" % (label, result.stdout + result.stderr))
                self.assertIn("after-stop", result.stdout,
                              "вызывающий не дожил до конца (%s): %r" % (label, result.stdout))
                self.assertTrue(self.wait_dead(watchdog), "сторож выжил (%s)" % label)
                self.assertTrue(self.wait_dead(core), "ядро выжило (%s)" % label)


class PackagingTests(unittest.TestCase):
    """Питон-кэш не должен уезжать в поставку, а .ps1 — терять BOM."""

    def test_all_app_scripts_are_utf8_with_bom(self):
        scripts = sorted(APP_SCRIPTS.glob("*.ps1"))
        self.assertTrue(scripts, "в app_scripts нет ни одного .ps1")
        for path in scripts:
            with self.subTest(script=path.name):
                self.assertTrue(has_bom(path),
                                "%s без UTF-8 BOM: под powershell 5.1 русский текст "
                                "превратится в крякозябры" % path.name)

    def test_build_excludes_python_cache_when_copying_app_scripts(self):
        source = BUILD_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("__pycache__", source)
        self.assertNotIn("Copy-Item (Join-Path $root 'installer\\app_scripts\\*')", source,
                         "app_scripts копируются вслепую — уедет __pycache__")

    def test_build_verifies_no_cache_in_stage(self):
        source = BUILD_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("$strayCache", source)
        self.assertIn("питон-кэш", source)

    def test_build_stops_installed_copy_before_staging(self):
        # Сторож установленной Кары живёт в своём корне: скрипт дерева его не
        # видит, поэтому сборка должна остановить установленную копию её же
        # скриптом — иначе сторож поднимет ядро прямо во время сборки.
        source = BUILD_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("installedStop", source)
        self.assertIn("Programs\\Kara\\scripts\\stop_kara.ps1", source)

    def test_build_passes_caller_pid_and_reports_stop_step(self):
        # Шаг остановки не должен убивать саму сборку: передаём свой PID, ловим
        # ошибку шага и отмечаем в логе, что мы живы и продолжаем.
        source = BUILD_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("-CallerPid $PID", source)
        self.assertIn("$stopProblems", source)
        self.assertIn("Шаг остановки завершился с ошибкой", source)
        self.assertIn("продолжаю сборку", source)

    @unittest.skipUnless(STAGE_SCRIPTS.is_dir(), "стенда нет")
    def test_stage_scripts_have_no_python_cache(self):
        if STAGE_SCRIPTS.stat().st_mtime < BUILD_PS1.stat().st_mtime:
            self.skipTest("стенд собран раньше последней правки build.ps1 — "
                          "проверить после пересборки")
        stray = [str(p.relative_to(STAGE_SCRIPTS)) for p in STAGE_SCRIPTS.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo")]
        self.assertEqual(stray, [], "в стенде питон-кэш: %s" % stray)


class NoKeyMessageTests(KaraTestCase, unittest.TestCase):
    """Текст без ключа объясняет, что делать."""

    def setUp(self):
        super().setUp()
        from core import main as main_mod
        self.main = main_mod

    def test_hint_is_actionable(self):
        hint = self.main.NO_API_KEY_HINT
        self.assertIn("API-ключ", hint)
        self.assertIn("тре", hint.lower())
        self.assertIn("окне", hint.lower())
        self.assertNotIn("Traceback", hint)

    def test_missing_key_error_shows_hint(self):
        text = self.main.chat_error_text(RuntimeError("API-ключ не настроен"))
        self.assertEqual(text, self.main.NO_API_KEY_HINT)
        self.assertNotIn("Что-то пошло не так", text)

    def test_other_errors_stay_short(self):
        text = self.main.chat_error_text(RuntimeError("соединение разорвано"))
        self.assertTrue(text.startswith("Что-то пошло не так"))
        self.assertIn("соединение разорвано", text)
        self.assertNotIn("API-ключ…", text)
        self.assertNotIn("Traceback", text)

    def test_empty_error_text_still_readable(self):
        text = self.main.chat_error_text(RuntimeError("   "))
        self.assertIn("неизвестная ошибка", text)

    def test_chat_error_path_uses_helper(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn("chat_error_text(e)", source)
        self.assertNotIn('"Что-то пошло не так: %s" % e', source)

    def test_startup_note_uses_hint(self):
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn('"text": NO_API_KEY_HINT', source)



class ConditionalStopTests(unittest.TestCase):
    def test_start_skips_stop_when_nothing_runs(self):
        """Остановка прежней копии — только когда есть что останавливать.

        stop_kara.ps1 перебирает процессы через WMI и стоит около 2,5 с; на каждом
        обычном запуске это была почти половина времени старта (замер 27.11.2026:
        лаунчер → ответ моста 4,78 с, из них остановка 2,49 с). Проверяем, что
        перед вызовом есть дешёвая проверка «наша копия жива», а сам вызов остался.
        """
        stands = (
            ("поставка", APP_SCRIPTS / "start_kara.ps1"),
            ("дерево разработки", PROJECT / "scripts" / "start_kara.ps1"),
        )
        for label, path in stands:
            source = path.read_text(encoding="utf-8-sig")
            with self.subTest(script=label):
                self.assertIn("Test-KaraPort", source)
                self.assertIn("Get-Process -Name 'Kara'", source)
                call = "& (Join-Path $PSScriptRoot 'stop_kara.ps1')"
                self.assertIn(call, source, "пропал сам вызов остановки")
                before = source.split(call)[0]
                self.assertIn("if ($ours)", before,
                              "остановка вызывается безусловно — старт снова платит 2,5 с")

if __name__ == "__main__":
    unittest.main()
