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

import os
import shutil
import subprocess
import time

from . import config, log, paths, secret

#: Шлюз и модель — те же, что у Кары: движок работает с её ключом.
BASE_URL = getattr(config, "ZVENOAI_BASE_URL", "") or "https://api.zvenoai.ai/v1"
MODEL = "deepseek/deepseek-v4.1-flash"

_log = log.get("kara.harness")

#: Сколько ждём движок. Прогон бывает длинным, но бесконечным быть не должен.
DEFAULT_TIMEOUT = 900.0
#: Потолок ответа, который отдаём Каре (дальше — в окно, если попросит).
MAX_ANSWER_CHARS = 8000


class HarnessError(Exception):
    """Понятная человеку причина, по которой Harness не отработал."""


def executable() -> str:
    """Путь к `dsh`, если он есть в системе. Пусто — движка нет."""
    found = shutil.which("dsh")
    if found:
        return found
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
        return "движок Harness (dsh) не установлен"
    if not shutil.which("node"):
        return "не найден Node.js, без него Harness не запускается"
    return ""


#: Профиль Harness: обычный headless-профиль CLI.
PROFILE = "headless"
#: Полный доступ: движок работает без песочницы и без подтверждений (решение
#: владельца 04.12.2026). Границы держим свои — рабочая папка и потолок времени.
PERMISSION_MODE = "danger-full-access"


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
    env.setdefault("NO_COLOR", "1")
    return env


def build_command(task: str) -> list:
    """Команда запуска по проверенному рецепту (см. patch_text).

    Флагов каталога и таймаута у headless нет: рабочий каталог — это cwd процесса
    (его задаёт subprocess), а таймаут держим свой.
    """
    exe = executable()
    if not exe:
        raise HarnessError("движок Harness (dsh) не установлен")
    return [exe, "--profile", PROFILE, "--patch", patch_path(), task]


def run(task: str, workdir: str = "", timeout: float = DEFAULT_TIMEOUT) -> str:
    """Отдаёт задачу Harness и возвращает его ответ. Бросает HarnessError."""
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
    command = build_command(body)
    folder = str(workdir or "").strip() or os.getcwd()
    started = time.monotonic()
    try:
        done = subprocess.run(
            command,
            cwd=folder,
            env=_environment(key),
            capture_output=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise HarnessError(
            "Harness не уложился в %.0f с — задача слишком большая для одного прогона."
            % timeout
        )
    except OSError as e:
        raise HarnessError("Harness не запустился: %s" % e.__class__.__name__)
    spent = time.monotonic() - started
    out = (done.stdout or b"").decode("utf-8", "replace").strip()
    err = (done.stderr or b"").decode("utf-8", "replace").strip()
    _log.info("Harness: код %s за %.1f с, ответ %d знаков", done.returncode, spent, len(out))
    if done.returncode != 0 and not out:
        raise HarnessError(_friendly(err or out))
    if not out:
        raise HarnessError("Harness ответил пусто. Причина: %s" % (_friendly(err) or "неизвестна"))
    if len(out) > MAX_ANSWER_CHARS:
        out = out[:MAX_ANSWER_CHARS] + "\n… (ответ обрезан)"
    return out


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
