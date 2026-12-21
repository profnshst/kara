# -*- coding: utf-8 -*-
"""Скрытое окружение DeepSeek Harness: Кара отдаёт ему сложные задачи.

Зачем: на многошаговых задачах (разобрать файлы, собрать сводку, пройти по папкам)
Кара спотыкается — не хватает ни шагов, ни терпения. Harness — движок с оркестрацией
вроде моей: он сам планирует, читает, правит и проверяет. Здесь только запуск:
Кара зовёт `dsh headless "<задача>"`, он отвечает одной задачей и выходит.

Правила, которые соблюдаем:

* **Скрыто** — никакого окна: headless-режим, вывод забираем текстом.
* **Ключ Кары, не новый** — берём из её хранилища (core/secret.py) и передаём
  дочернему процессу переменной окружения. В журнал и в ответы ключ не попадает
  НИКОГДА, даже частями.
* **Полный доступ** — владелец разрешил движку работать без песочницы; границы
  держим свои: рабочая папка и потолок времени, чтобы зависший прогон не висел вечно.
* **Только по включённой галочке** — «Подключить Harness» в настройках.
* **Честно, если движка нет** — на машине без Harness инструмент говорит об этом
  словами, а не молчит и не падает.
"""

import json
import os
import pathlib
import shutil
import sys
import subprocess
import tempfile
import threading
import time

from . import config, log, paths, secret

#: Шлюз и модель — те же, что у Кары: движок работает с её ключом.
BASE_URL = getattr(config, "ZVENOAI_BASE_URL", "") or "https://api.zvenoai.ai/v1"
#: Модель движения Harness. 1214 — потому что Computer Use (управление экраном)
#: обучен именно на ней и на будущих релизах; для 1017 и V4-Pro он не рекомендован
#: (разбор 15.12.2026). Harness у Кары как раз работает с экраном и документами.
MODEL = "deepseek/deepseek-v4.1-flash-1214"

_log = log.get("kara.harness")

#: Сколько ждём движок. Прогон бывает длинным, но бесконечным быть не должен.
#: Владелец 21.12.2026: «увеличь ограничения для работы её Харнесса в три раза» —
#: было 900 с → 2700 с (45 мин).
DEFAULT_TIMEOUT = 2700.0
#: Потолок ответа, который отдаём Каре (дальше — в окно, если попросит).
#: ×3 (было 8000) — длинный отчёт Harness не должен терять хвост.
MAX_ANSWER_CHARS = 24000


class HarnessError(Exception):
    """Понятная человеку причина, по которой Harness не отработал."""


def app_dir() -> str:
    """Папка приложения Кары: там же лежит Harness, поставленный установщиком."""
    return str(pathlib.Path(__file__).resolve().parents[1])


def local_node_home() -> str:
    """Портативный Node из установки Кары (нужен, чтобы работал dsh.cmd)."""
    base = os.path.join(app_dir(), "harness")
    try:
        for name in sorted(os.listdir(base)):
            candidate = os.path.join(base, name)
            if name.startswith("node-") and os.path.isfile(os.path.join(candidate, "node.exe")):
                return candidate
    except OSError:
        return ""
    return ""


def status() -> dict:
    """Что сказал установщик: ставился ли движок и чем кончилось.

    Нужно, чтобы Кара честно объясняла «движок не установился: причина», а не
    молчала. Файл пишет installer/app_scripts/install_harness.ps1.
    """
    try:
        with open(paths.resolve("harness-status.json"), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def executable() -> str:
    """Путь к `dsh`, если он есть. Ищем и системный, и поставленный установщиком."""
    found = shutil.which("dsh")
    if found:
        return found
    local = os.path.join(app_dir(), "harness", "dsh.cmd")
    if os.path.isfile(local):
        return local
    #: npm-обёртка бывает без расширения — ищем привычные варианты рядом.
    for name in ("dsh.cmd", "dsh.ps1", "dsh.exe"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def available() -> bool:
    """Есть ли чем запускать (движок и node)."""
    return bool(executable()) and bool(shutil.which("node"))


def missing_reason() -> str:
    """Что именно мешает, если движка нет."""
    if not executable():
        info = status()
        if info and not info.get("ok"):
            return "движок Harness не установился: %s" % (info.get("message") or "причина не записана")
        return "движок Harness (dsh) не установлен"
    if not shutil.which("node"):
        return "не найден Node.js, без него Harness не запускается"
    return ""


#: Профиль Harness: обычный headless-профиль CLI.
PROFILE = "headless"
#: Полный доступ: движок работает без песочницы и без подтверждений (решение
#: владельца 04.12.2026). Границы держим свои — рабочая папка и потолок времени.
PERMISSION_MODE = "danger-full-access"
#: Имя MCP-сервера офисных операций (инструменты станут mcp__kara-office__*).
MCP_SERVER_NAME = "kara-office"


def patch_text() -> str:
    """Патч Harness: маршрут шлюза ZvenoAI и выбор модели.

    Почему свой маршрут, а не штатный `llm-deepseek`: штатный говорит на Anthropic
    Messages и ушёл бы в `/v1/messages`, а шлюз Кары — OpenAI-совместимый. Проверено
    живьём 04.12.2026 (восемь прогонов, все с кодом 0).

    Ключ здесь НЕ хранится: `apiKeyEnv` — только ИМЯ переменной окружения, значение
    подставляет наш процесс.
    """
    return (
        "- id: llm-pi-ai\n"
        "  config:\n"
        "    providers:\n"
        "      zvenoai:\n"
        "        displayName: ZvenoAI\n"
        "        apiKeyEnv: ZVENOAI_API_KEY\n"
        "        api: openai-completions\n"
        "        baseURL: %s\n"
        "        models:\n"
        "          - id: %s\n"
        "            name: DeepSeek V4.1 Flash\n"
        "            contextWindow: 1048576\n"
        "- id: agent-default-model\n"
        "  config:\n"
        "    provider: zvenoai\n"
        "    model: %s\n" % (BASE_URL, MODEL, MODEL)
        + mcp_patch_text()
        + cua_patch_text()
    )


def mcp_patch_text() -> str:
    """Строка патча для MCP-сервера офисных операций Кары.

    Зачем (шаг 2 плана владельца 04.12.2026): Harness правит ФАЙЛЫ, но не умеет
    работать с ОТКРЫТЫМ документом — для этого нужен COM, а pywin32 в его Python
    нет. У Кары же есть проверенный COM-слой (`core/live_office.py`), и мы
    выставляем его наружу MCP-сервером (`core/office_mcp.py`). Инструменты у
    движка появятся как `mcp__kara-office__office_write` и подобные.

    Запускаем тем же Python, что у Кары, и из её же папки — тогда ничего не нужно
    ни прописывать, ни доставлять: всё уже в поставке.
    """
    python = sys.executable or "python"
    folder = str(pathlib.Path(__file__).resolve().parents[1])
    #: ВАЖНО: `insert:` обязателен. Патч без него только ПРАВИТ существующую
    #: запись профиля, а запись, которой в профиле нет, «warned about and skipped»
    #: (справочник по диалекту патчей). Плагина MCP-клиента в профиле headless нет —
    #: поэтому мы его ДОБАВЛЯЕМ. Живой случай 04.12.2026: без `insert:` движок
    #: отвечал «23 инструмента», и ни одного mcp__…
    return (
        "- insert:\n"
        "    - id: mcp-kara-office\n"
        "      name: '@deepseek-ai/dsh-mcp-client'\n"
        "      config:\n"
        "        serverName: %s\n"
        "        transport: stdio\n"
        "        command: %s\n"
        "        args: ['-B', '-m', 'core.office_mcp']\n"
        "        cwd: %s\n"
        "        toolCallTimeoutMs: 120000\n"
        "        failOnStartupError: false\n"
        % (MCP_SERVER_NAME, python, folder)
    )


def cua_cli() -> str:
    """CLI DeepSeek Harness 0.3+ (приложения DSH): в нём есть профиль cua-mcp.

    Старый dsh 0.2 (он у Кары в PATH) профиля cua-mcp не знает — Computer Use
    запускаем CLI приложения DSH, если оно установлено.
    """
    env = os.environ.get("KARA_DSH_CUA_CLI", "")
    if env and os.path.isfile(env):
        return env
    candidates = []
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        candidates.append(os.path.join(local, "Programs", "DeepSeek Harness", "resources",
                                       "runtime", "cli", "bin", "dsh.cmd"))
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        if base:
            candidates.append(os.path.join(base, "DeepSeek Harness", "resources",
                                           "runtime", "cli", "bin", "dsh.cmd"))
    for item in candidates:
        if item and os.path.isfile(item):
            return item
    return ""


def cua_patch_text() -> str:
    """MCP-строка патча: Computer Use (cua) — MCP-сервер dsh_cua.

    Владелец 21.12.2026: «по итогу делай» — V4.1-Flash-1214 обучен Computer Use,
    и у DSH он есть (профиль cua-mcp: cua_get_api_reference, cua_run_code,
    cua_reset). Подключаем его к Harness Кары как MCP-клиент: тогда Кара может
    отдать Харнессу «сделай в окне» — тот сам посмотрит на экран и нажмёт.
    Только когда CLI 0.3+ найден; иначе строку не добавляем (старый dsh не знает
    профиля cua-mcp и ругался бы на неизвестный бандл).
    """
    cli = cua_cli()
    if not cli:
        return ""
    return (
        "- insert:\n"
        "    - id: mcp-dsh-cua\n"
        "      name: '@deepseek-ai/dsh-mcp-client'\n"
        "      config:\n"
        "        serverName: dsh_cua\n"
        "        transport: stdio\n"
        "        command: cmd\n"
        "        args: ['/c', '%s', '--profile', 'cua-mcp']\n"
        "        env:\n"
        "          DSH_CUA_CONSENT: allow\n"
        "        toolCallTimeoutMs: 600000\n"
        "        startupTimeoutMs: 60000\n"
        "        failOnStartupError: false\n" % cli
    )


def patch_path() -> str:
    """Файл патча в данных Кары: пишем один раз, содержимое постоянное."""
    folder = paths.resolve("harness")
    target = folder / "zvenoai.yml"
    body = patch_text()
    try:
        if not target.is_file() or target.read_text(encoding="utf-8") != body:
            folder.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
    except OSError as e:
        raise HarnessError("Не удалось подготовить настройку Harness: %s" % e.__class__.__name__)
    return str(target)


def _environment(key: str) -> dict:
    """Окружение дочернего процесса: ключ Кары и полный доступ, без записи на диск."""
    env = dict(os.environ)
    #: Ключ передаём только в память процесса. Ни в файлы, ни в логи он не идёт.
    if key:
        env["ZVENOAI_API_KEY"] = key
    env["DSH_PERMISSION_MODE"] = PERMISSION_MODE
    #: Портативный Node из нашей установки: dsh.cmd без него не запустится.
    node_home = local_node_home()
    if node_home:
        env["PATH"] = node_home + os.pathsep + env.get("PATH", "")
    env.setdefault("NO_COLOR", "1")
    return env


def build_command(task: str, session: str = "") -> list:
    """Команда запуска по проверенному рецепту (см. patch_text).

    Флагов каталога и таймаута у headless нет: рабочий каталог — это cwd процесса
    (его задаёт subprocess), а таймаут держим свой.

    `--json` даёт поток событий: по нему видно, что движок делает, а не только
    финальный ответ (живой замер 04.12.2026: 12 событий за 5,7 с). `--session-id`
    продолжает ТУ ЖЕ сессию — для уточнений вида «теперь добавь столбец».
    """
    exe = executable()
    if not exe:
        raise HarnessError("движок Harness (dsh) не установлен")
    command = [exe, "--profile", PROFILE, "--patch", patch_path(), "--json"]
    if session:
        command += ["--session-id", str(session)]
    return command + [task]


class Report:
    """Что делал движок: шаги, файлы, токены, время и ответ.

    Собирается из потока событий (`--json`), а не из одного финального текста —
    иначе Кара «отдаёт задачу и не понимает, что происходит» (жалоба 04.12.2026).
    """

    def __init__(self) -> None:
        self.session = ""
        self.steps = 0
        self.tools: list = []
        self.files: list = []
        #: Что именно менялось: (инструмент, путь, размер куска). Нужно, чтобы Кара
        #: ВИДЕЛА правки, а не узнавала о них задним числом (симптом 2, 08.12.2026).
        self.changes: list = []
        #: Ошибки движка (stderr): без них «почему упало» не объяснить (симптом 4).
        self.errors: list = []
        self.texts: list = []
        self.answer = ""
        self.tokens = 0
        self.reason = ""
        self.failed: list = []
        self.raw: list = []
        self.seconds = 0.0

    def feed(self, line: str) -> None:
        """Одно событие потока. Незнакомые строки не теряем — кладём в raw."""
        body = str(line or "").strip()
        if not body:
            return
        try:
            event = json.loads(body)
        except ValueError:
            self.raw.append(body)
            return
        if not isinstance(event, dict):
            self.raw.append(body)
            return
        kind = str(event.get("type") or "")
        if kind == "session":
            self.session = str(event.get("sessionId") or self.session)
        elif kind == "tool_call":
            self.steps += 1
            name = str(event.get("tool") or "")
            self.tools.append(name)
            target = _target_of(event.get("input"))
            if target and name in ("write", "edit", "create", "patch"):
                self.files.append(target)
                self.changes.append((name, target, _size_of(event.get("input"))))
        elif kind == "tool_result":
            if str(event.get("status") or "") not in ("", "ok", "success"):
                self.failed.append(str(event.get("result") or "")[:200])
        elif kind == "text":
            self.texts.append(str(event.get("text") or ""))
        elif kind == "final":
            self.answer = str(event.get("text") or self.answer)
        elif kind == "status":
            usage = event.get("usage") or {}
            if isinstance(usage, dict) and usage.get("totalTokens"):
                self.tokens = max(self.tokens, int(usage.get("totalTokens") or 0))
            reason = event.get("reason") or {}
            if isinstance(reason, dict) and reason.get("kind"):
                self.reason = str(reason.get("kind"))

    def changes_text(self) -> str:
        """Что именно менялось: по каждой правке инструмент, путь и размер."""
        if not self.changes:
            return ""
        lines = []
        seen = set()
        for tool, path, size in self.changes:
            mark = "%s|%s" % (tool, path)
            if mark in seen:
                continue
            seen.add(mark)
            tail = (" — %d знаков" % size) if size else ""
            lines.append("- %s: %s%s" % (tool, path, tail))
        return "\n".join(lines[:12])

    def failure_text(self) -> str:
        """Почему не вышло: ошибки инструментов, итог движка и его собственные строки.

        Без этого Кара получала только «не готово» и не могла сформулировать запрос
        точнее (симптом 4, 08.12.2026).
        """
        parts = []
        if self.reason and self.reason != "completed":
            parts.append("итог движка: %s" % self.reason)
        for item in self.failed[:5]:
            parts.append("ошибка инструмента: %s" % str(item).strip()[:200])
        for item in self.errors[-5:]:
            parts.append(str(item).strip()[:200])
        return "\n".join(part for part in parts if part)

    def summary(self) -> str:
        """Короткая сводка для Кары: что сделано и чем продолжить."""
        parts = ["шагов: %d" % self.steps]
        if self.files:
            names = ", ".join(dict.fromkeys(self.files))[:200]
            parts.append("файлов затронуто: %d (%s)" % (len(set(self.files)), names))
        if self.tokens:
            parts.append("токенов: %d" % self.tokens)
        parts.append("время: %.1f с" % self.seconds)
        if self.reason and self.reason != "completed":
            parts.append("итог движка: %s" % self.reason)
        if self.session:
            parts.append("продолжить можно так: session=%s" % self.session)
        return "; ".join(parts)


def _size_of(payload) -> int:
    """Насколько крупная правка: сколько знаков передал движок в вызове."""
    if not isinstance(payload, dict):
        return 0
    total = 0
    for key in ("content", "text", "new_string", "newText", "patch", "diff"):
        value = payload.get(key)
        if isinstance(value, str):
            total += len(value)
    return total


def _target_of(payload) -> str:
    """Путь из аргументов вызова инструмента — для отчёта «что затронуто»."""
    if isinstance(payload, dict):
        for key in ("path", "file", "file_path", "target", "filename"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def run(task: str, workdir: str = "", timeout: float = DEFAULT_TIMEOUT,
        session: str = "", on_start=None, on_done=None) -> Report:
    """Отдаёт задачу Harness, читает поток событий и возвращает отчёт.

    `on_start(process)` / `on_done(process)` нужны ядру: по ним процесс попадает
    в список «останавливаемых», и «стоп» владельца убивает прогон, а не ждёт его.
    """
    body = str(task or "").strip()
    if not body:
        raise HarnessError("Пустая задача — Harness нечего делать.")
    if not available():
        raise HarnessError(
            "Harness не подключён: %s. Скажи владельцу — подключение включается "
            "галочкой в настройках." % (missing_reason() or "нет движка")
        )
    key = ""
    try:
        key = secret.load_key() or ""
    except Exception as e:  # noqa: BLE001 — без ключа движок просто откажет
        _log.warning("Ключ для Harness не прочитался: %s", e.__class__.__name__)
    command = build_command(body, session=session)
    folder = str(workdir or "").strip() or os.getcwd()
    report = Report()
    started = time.monotonic()
    process = None
    #: Ошибки движка пишем в файл: пайп stderr при переполнении блокирует процесс,
    #: а мы в это время ждём stdout (аудит 05.12.2026).
    errors_handle, errors_path = tempfile.mkstemp(prefix="kara_harness_err_", suffix=".log")
    os.close(errors_handle)
    try:
        process = subprocess.Popen(
            command,
            cwd=folder,
            env=_environment(key),
            stdout=subprocess.PIPE,
            stderr=open(errors_path, "wb"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as e:
        raise HarnessError("Harness не запустился: %s" % e.__class__.__name__)
    if on_start is not None:
        try:
            on_start(process)
        except Exception:  # noqa: BLE001 — учёт процесса не важнее прогона
            pass
    errors: list = []
    #: Читаем поток событий отдельным потоком, а в основном ждём с ДЕДЛАЙНОМ: так
    #: ловится и молчаливое зависание (движок ничего не пишет), и обрыв пайпа.
    done = threading.Event()

    def pump() -> None:
        try:
            for raw_line in process.stdout or []:
                report.feed(raw_line.decode("utf-8", "replace"))
        finally:
            done.set()

    threading.Thread(target=pump, daemon=True).start()
    try:
        while not done.is_set():
            if time.monotonic() - started > timeout:
                process.kill()
                raise HarnessError(
                    "Harness не уложился в %.0f с — задача слишком большая для одного прогона "
                    "(или движок молчит)." % timeout
                )
            done.wait(0.1)
        process.wait(timeout=30)
        try:
            with open(errors_path, "r", encoding="utf-8", errors="replace") as stream:
                errors = [line.strip() for line in stream if line.strip()]
        except OSError:
            errors = []
    except HarnessError:
        raise
    except Exception as e:  # noqa: BLE001 — прогон важнее подробностей
        raise HarnessError("Harness оборвался: %s" % e.__class__.__name__)
    finally:
        if os.path.exists(errors_path):
            try:
                os.unlink(errors_path)
            except OSError:
                pass
        if on_done is not None:
            try:
                on_done(process)
            except Exception:  # noqa: BLE001
                pass
    report.errors = list(errors)
    report.seconds = time.monotonic() - started
    _log.info(
        "Harness: код %s за %.1f с, шагов %d, файлов %d, токенов %d",
        process.returncode, report.seconds, report.steps, len(set(report.files)), report.tokens,
    )
    answer = report.answer or "\n".join(report.texts).strip() or "\n".join(report.raw).strip()
    if process.returncode != 0 and not answer:
        raise HarnessError(_friendly("\n".join(errors)))
    if not answer:
        raise HarnessError("Harness ответил пусто. Причина: %s" % (_friendly("\n".join(errors)) or "неизвестна"))
    report.answer = answer
    if len(report.answer) > MAX_ANSWER_CHARS:
        report.answer = report.answer[:MAX_ANSWER_CHARS] + "\n… (ответ обрезан)"
    return report


def _friendly(text: str) -> str:
    """Ошибку движка — в понятную фразу, без простыни."""
    value = str(text or "")
    low = value.lower()
    if "missing_credential" in low or "no api key" in low:
        return ("движок не получил ключ — проверь, что ключ Кары на месте "
                "(«API-ключ…» в настройках)")
    if "econnrefused" in low or "enotfound" in low or "network" in low:
        return "нет связи со шлюзом — проверь интернет"
    if "insufficient" in low or "balance" in low:
        return "на счёте шлюза закончились средства"
    first = next((line.strip() for line in value.splitlines() if line.strip()), "")
    return first[:200] or "неизвестная ошибка"
