"""Инструменты этапа 1: команды и файлы — с лимитами и понятными отказами.

Каждый инструмент зарегистрирован в общем реестре, поэтому схема для модели и
раздел «что я умею» собираются автоматически. Проверки путей/команд и
подтверждения делает диспетчер (dispatch.py) — здесь только сама работа.
"""

from __future__ import annotations

import fnmatch
import os
import ntpath
import re
import shutil
import string
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import log
from . import guard, limits
from .dispatch import ToolContext
from .registry import MODE_READ, MODE_SANDBOX, REGISTRY, ToolError, register, ToolSpec

_log = log.get("kara.tools.builtin")

#: Имя команды для рабочей папки: cmd /c понимает и «dir», и «python x.py».
_SHELL = "cmd"

#: Признаки PowerShell-команды. В cmd символа «$» нет — если он есть, это почти
#: наверняка PowerShell. Остальные маркеры — типичные командлеты.
_PS_MARKERS = (
    "$",
    "new-object",
    "get-",
    "set-",
    "write-output",
    "invoke-",
    "import-module",
    "start-process",
    "select-object",
    "where-object",
    "foreach-object",
    "-command",
    "-encodedcommand",
    "[system.",
    "& {",
)


def _looks_like_powershell(command: str) -> bool:
    """Похожа ли команда на PowerShell (а не на cmd).

    Нужно, чтобы не гнать её через cmd /c: cmd съедает «$» и ломает вложенные
    кавычки — живой случай 05.11.2026: «$s = New-Object» доходило до PowerShell
    как «=New-Object», а «-File "путь"» превращалось в «Путь содержит
    недопустимые знаки».
    """
    head = command.lstrip().lower()
    if head.startswith(("powershell", "pwsh")):
        return True
    return any(marker in head for marker in _PS_MARKERS)


#: Системные отказы доступа: их не показываем как есть, а объясняем по-человечески.
_DENIED_MARKERS = (
    "winerror 5",
    "access is denied",
    "permission denied",
    "отказано в доступе",
    "the system cannot find the path",
    "cannot find the file",
    "не удается найти",
    "не удаётся найти",
)


def _looks_denied(text) -> bool:
    """Похоже ли сообщение на отказ Windows в доступе (в том числе к папке)."""
    low = str(text or "").lower()
    return any(marker in low for marker in _DENIED_MARKERS)


def _denied_hint(workdir) -> str:
    """Подсказка вместо системного отказа: дело в папке, а не в команде."""
    return (
        "Windows не разрешает Каре работу в рабочей папке «%s». "
        "Смените папку: «Настройки…» → «Доступ» → «Рабочая папка» → «Выбрать…» "
        "или нажмите «По умолчанию»." % (workdir,)
    )


#: Где искать PowerShell 7 (pwsh), если его нет в PATH. В Windows PowerShell 5.1
#: нет `ForEach-Object -Parallel` и `-SkipCertificateCheck` — именно на этом у
#: владельца ломался параллельный перебор MTProto-прокси (живая проверка: 5.1
#: отвечает «Parameter set cannot be resolved», pwsh 7 — работает).
PWSH_KNOWN_PATHS = (
    r"C:\Program Files\PowerShell\7\pwsh.exe",
    r"C:\Program Files\PowerShell\7-preview\pwsh.exe",
)


def _powershell_exe() -> str:
    """PowerShell для команд: pwsh 7, если есть, иначе Windows PowerShell 5.1.

    Выбираем на каждом запуске (не кэшируем): установка pwsh подхватывается без
    перезапуска Кары, а тесты могут подменить поиск.
    """
    found = shutil.which("pwsh")
    if found:
        return found
    for candidate in PWSH_KNOWN_PATHS:
        try:
            if Path(candidate).exists():
                return candidate
        except OSError:
            continue
    return shutil.which("powershell") or "powershell"


def _rewrite_powershell_head(command: str, exe: str) -> str:
    """Подменяет ведущий «powershell» на выбранный pwsh, не трогая явный путь.

    «powershell -File x.ps1» → «"C:\\…\\pwsh.exe" -File x.ps1». Если строка
    начинается с пути («C:\\…\\powershell.exe …») — не переписываем: человек
    знал, что звал, и подменять его выбор нельзя.
    """
    if not exe or exe.lower() in ("powershell", "powershell.exe"):
        return command
    stripped = command.lstrip()
    match = re.match(r"(?i)^powershell(?:\.exe)?(?=\s|$)", stripped)
    if not match:
        return command
    tail = stripped[match.end():]
    token = '"%s"' % exe if " " in exe else exe
    prefix = command[: len(command) - len(stripped)]
    return prefix + token + tail


#: Возможности, которые есть только в PowerShell 7. На 5.1 команда с ними падает
#: невнятным «Не удается разрешить набор параметров» — модель не понимает, что
#: делать (живая жалоба владельца 11.11.2026, эмуляция машины без pwsh).
PWSH_ONLY_FEATURES = (
    ("-Parallel", "выполни проверку последовательно, без -Parallel"),
    ("-SkipCertificateCheck", "выполни без -SkipCertificateCheck"),
)


def _is_pwsh7(exe) -> bool:
    """Это PowerShell 7 (pwsh), а не Windows PowerShell 5.1?"""
    try:
        return "pwsh" in os.path.basename(str(exe or "")).lower()
    except Exception:  # noqa: BLE001 — не разобрали имя — считаем, что 5.1
        return False


def _uses_pwsh_feature(command: str, feature: str) -> bool:
    """Есть ли параметр в строке — именно как параметр, а не в тексте.

    «ForEach-Object -Parallel { … }» — да; «Write-Output "-Parallel"» — нет
    (перед параметром не пробел).
    """
    pattern = r"(?i)(?:^|\s)%s(?=\s|$)" % re.escape(feature)
    return bool(re.search(pattern, str(command or "")))


def check_pwsh_features(command: str) -> str:
    """Понятный отказ вместо кракозябр 5.1 на возможностях PowerShell 7.

    Возвращает текст для модели или пустую строку, если команду можно запускать.
    Ничего не устанавливаем сами: только объясняем, что сделать.
    """
    text = str(command or "")
    head = text.lstrip()
    if not head:
        return ""
    first = head.split()[0].strip('"').lower()
    if "pwsh" in first:
        runs_pwsh = True  # модель сама позвала pwsh 7
    elif first.endswith(("powershell", "powershell.exe")):
        runs_pwsh = False  # модель сама позвала 5.1
    elif head.lower().startswith(("powershell", "pwsh")) or _looks_like_powershell(text):
        runs_pwsh = _is_pwsh7(_powershell_exe())
    else:
        return ""  # обычная команда (cmd): её эти параметры не касаются
    if runs_pwsh:
        return ""
    for feature, alternative in PWSH_ONLY_FEATURES:
        if _uses_pwsh_feature(text, feature):
            return (
                "Команда использует %s, но доступен только Windows PowerShell 5.1 — "
                "в нём этого нет. Установи PowerShell 7 "
                "(winget install Microsoft.PowerShell) и повтори, либо %s."
                % (feature, alternative)
            )
    return ""


def command_env() -> dict:
    """Окружение для команд: чтобы ``python`` в них находился.

    Живая просьба владельца 28.11.2026 (через Кару): «команда python в системе
    вообще не находится». Кара живёт на своём Python, но его каталога нет в PATH,
    поэтому ``python script.py`` падал с «команда не найдена».

    Здесь каталог СВОЕГО интерпретатора ставится в начало PATH, а сам путь
    отдаётся переменной ``KARA_PYTHON``. Чужой Python в PATH не отбираем: свой
    ставим первым, остальное остаётся как было.

    Оговорка, которую надо знать: этот Python ИЗОЛИРОВАННЫЙ (рядом с ним
    ``python312._pth``) — сторонних пакетов он не видит, и ``import kara_tools``
    из обычной команды не сработает: клиента подключает только инструмент
    ``run_script``. Для кода, который зовёт инструменты Кары, нужен он.
    """
    env = dict(os.environ)
    try:
        exe = Path(sys.executable)
    except Exception:  # noqa: BLE001 — без своего пути живём как раньше
        return env
    folder = str(exe.parent)
    path = env.get("PATH") or ""
    if folder.lower() not in path.lower():
        env["PATH"] = folder + os.pathsep + path if path else folder
    env["KARA_PYTHON"] = str(exe)
    return env


def _launch_command(command: str, workdir: str):
    """Запускает команду, не портя её аргументы.

    Три случая:
    * модель уже написала полную строку PowerShell («powershell -File …») —
      передаём её как есть (только ведущий «powershell» меняем на pwsh 7), без
      cmd /c;
    * строка похожа на PowerShell, но без префикса — запускаем PowerShell,
      передавая команду ОДНИМ аргументом (так «$» и кавычки доходят целыми);
    * обычная команда — cmd через shell, как и раньше.

    Во всех случаях команда выполняется в рабочей папке (`cwd`).
    """
    exe = _powershell_exe()
    env = command_env()
    head = command.lstrip().lower()
    if head.startswith(("powershell", "pwsh")):
        return subprocess.Popen(
            _rewrite_powershell_head(command, exe),
            cwd=workdir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if _looks_like_powershell(command):
        return subprocess.Popen(
            [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            cwd=workdir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return subprocess.Popen(
        command,
        cwd=workdir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


#: Понятные расшифровки частых кодов возврата (чтобы Кара не говорила «код
#: 4294770688» и не пугала пользователя непонятным числом).
_EXIT_NOTES = {
    1: "общая ошибка команды",
    2: "файл или папка не найдены",
    3: "указан несуществующий путь",
    5: "доступ запрещён",
    9009: "команда не найдена",
    0x80070005: "доступ запрещён",
    0x80070002: "файл не найден",
    0xFFFD0000: "PowerShell не приняла путь или параметр",
}


def _explain_code(code: int) -> str:
    """Человеческая расшифровка кода возврата; для неизвестных — просто число."""
    try:
        value = int(code)
    except (TypeError, ValueError):
        return str(code)
    # Windows отдаёт коды как беззнаковые DWORD — приводим к 32-битному виду.
    signed = value - 0x100000000 if value > 0x7FFFFFFF else value
    if value in _EXIT_NOTES:
        if value >= 0x80000000:
            # Крупные коды Windows понятнее в шестнадцатеричном виде.
            return "%d (0x%08X — %s)" % (value, value, _EXIT_NOTES[value])
        return "%d (%s)" % (value, _EXIT_NOTES[value])
    if signed in _EXIT_NOTES:
        return "%d (0x%08X — %s)" % (value, value, _EXIT_NOTES[signed])
    if signed < 0 or value >= 0x80000000:
        return "%d (0x%08X — ошибка Windows/PowerShell)" % (value, value)
    return str(value)



def _journal():
    """Журнал (может быть ещё не готов — тогда просто нет записи о копии)."""
    try:
        from . import journal as journal_module

        return journal_module
    except Exception:  # noqa: BLE001
        return None


def _kill(proc) -> None:
    from .dispatch import _kill_tree

    _kill_tree(proc)


def _decode(data: bytes) -> str:
    """Расшифровывает вывод команды.

    cmd на русской Windows пишет в cp866, а не в UTF-8: без этого «echo привет»
    приходило мусором (нашла qa-verify). Пробуем по очереди — от строгого к
    терпимому.
    """
    for encoding in ("utf-8", "cp866", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _reader(stream, cap: int, box: dict, key: str) -> None:
    """Читает поток с потолком: бесконечный вывод не должен съедать память."""
    parts: list = []
    size = 0
    overflow = False
    while True:
        try:
            chunk = stream.read(4096)
        except Exception:  # noqa: BLE001
            break
        if not chunk:
            break
        size += len(chunk)
        if size > cap:
            parts.append(chunk[: max(0, cap - (size - len(chunk)))])
            overflow = True
            break
        parts.append(chunk)
    box[key] = _decode(b"".join(parts))
    if overflow:
        box["overflow"] = True


def run_command(args: dict, ctx: ToolContext) -> str:
    """Выполняет команду в рабочей папке. Диспетчер уже проверил команду и спросил."""
    command = str(args.get("command") or "").strip()
    if not command:
        raise ToolError("Пустая команда.")
    try:
        timeout = float(args.get("timeout") or limits.COMMAND_TIMEOUT)
    except (TypeError, ValueError):
        timeout = limits.COMMAND_TIMEOUT
    timeout = max(1.0, min(timeout, limits.COMMAND_TIMEOUT_MAX))
    # Возможности PowerShell 7 на 5.1 не работают: не запускаем, а объясняем.
    problem = check_pwsh_features(command)
    if problem:
        _log.info("Команда требует PowerShell 7 — на 5.1 не запускаю")
        raise ToolError(problem)
    cap = limits.COMMAND_OUTPUT_LIMIT * 4  # читаем с запасом, модели отдаём меньше
    try:
        proc = _launch_command(command, str(ctx.workdir))
    except OSError as e:
        # Отказ в доступе к папке объясняем словами: системный текст
        # («(WinError 5) Отказано в доступе») владельцу ничего не говорит.
        if isinstance(e, PermissionError) or _looks_denied(e):
            _log.warning("Команда не смогла работать в папке %s: отказ доступа", ctx.workdir)
            raise ToolError(_denied_hint(ctx.workdir)) from e
        raise ToolError("Не удалось запустить команду (%s)." % e.__class__.__name__) from e
    ctx.register_process(proc)
    box: dict = {}
    readers = [
        threading.Thread(target=_reader, args=(proc.stdout, cap, box, "out"), daemon=True),
        threading.Thread(target=_reader, args=(proc.stderr, cap, box, "err"), daemon=True),
    ]
    for thread in readers:
        thread.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    overflow = False
    while True:
        if proc.poll() is not None:
            break
        if ctx.cancelled() or ctx.extra.get("cancel"):
            _kill(proc)
            ctx.unregister_process(proc)
            raise ToolError("Остановлено пользователем — команда прервана.")
        if box.get("overflow"):
            overflow = True
            _kill(proc)
            break
        if time.monotonic() > deadline:
            timed_out = True
            _kill(proc)
            break
        time.sleep(0.05)
    for thread in readers:
        thread.join(2.0)
    for stream in (proc.stdout, proc.stderr):
        # Потоки чтения закрываем сами: иначе дескрипторы живут до сборки мусора
        # и в тестах это выглядит как ResourceWarning.
        try:
            if stream is not None:
                stream.close()
        except OSError:
            pass
    ctx.unregister_process(proc)
    code = proc.poll()
    out = (box.get("out") or "").strip()
    err = (box.get("err") or "").strip()
    parts = []
    if timed_out:
        parts.append(
            "Команда не успела за %.0f с и была остановлена (таймаут задаётся "
            "параметром timeout, потолок %d с)."
            % (timeout, int(limits.COMMAND_TIMEOUT_MAX))
        )
    if overflow:
        parts.append(
            "Вывод слишком большой — читала только первые %d символов." % limits.COMMAND_OUTPUT_LIMIT
        )
    if out:
        parts.append(out)
    if err:
        if _looks_denied(err):
            # Системный текст отказа не отдаём: он пугает и ничего не объясняет.
            _log.warning("Команда упёрлась в отказ доступа в папке %s", ctx.workdir)
            parts.append(_denied_hint(ctx.workdir))
        else:
            parts.append("Ошибки:\n" + err)
    if code not in (0, None):
        parts.append("Код возврата: %s" % _explain_code(code))
    if not parts:
        parts.append("Команда выполнена, вывода нет (код 0).")
    return "\n".join(parts)


#: Выдуманный путь профиля разбирает guard (то же правило нужно диспетчеру):

#: почему папки нет — человеческим языком.
no_such_folder = guard.no_such_folder
#: подстановка «…\Documents\Kara\<файл>» → рабочая папка (или None + причина).
fix_guessed_path = guard.fix_guessed_path


def resolve_in_workdir(raw, ctx) -> Path:
    """Путь считается от рабочей папки Кары, а не от каталога запуска программы.

    Диспетчер и так переводит переданные пути в абсолютные (через guard), но когда
    аргумент не указан вовсе — а для ``list_dir`` это частый случай, — обработчик
    раньше брал «.», то есть КАТАЛОГ ЗАПУСКА. У установленной Кары это папка
    программы (core, preview, python, unins000.exe), поэтому «покажи список файлов
    в рабочей папке» показывал файлы программы. Живая проверка 06.11.2026: субагент
    заметил расхождение между list_dir и dir и не поверил инструменту.
    """
    base = Path(str(ctx.workdir))
    text = str(raw if raw is not None else "").strip()
    if not text:
        return base
    candidate = Path(text)
    if candidate.is_absolute() and not candidate.exists():
        # Абсолютного пути нет. Если он похож на выдуманный чужой профиль —
        # либо кладём файл в рабочую папку (хвост «Documents\Kara\<файл>»),
        # либо объясняем человеку, что папки нет (вместо WinError 5).
        fixed, note = fix_guessed_path(text, base)
        if fixed is None:
            if note:
                _log.warning("Модель назвала выдуманный путь %s", text)
                raise ToolError(no_such_folder(text, base))
            return candidate
        if note:
            _log.info("Выдуманный путь %s → %s (%s)", text, fixed, note)
        return fixed
    return candidate if candidate.is_absolute() else base / candidate


def read_file(args: dict, ctx: ToolContext) -> str:
    """Читает текстовый файл (частично, если большой)."""
    raw = str(args.get("path") or "").strip()
    if not raw:
        raise ToolError("Не указан путь к файлу.")
    path = resolve_in_workdir(raw, ctx)
    if path.is_dir():
        return list_dir({"path": raw}, ctx)
    try:
        size = path.stat().st_size
    except OSError as e:
        # Показываем, что именно искали: «Файл не читается: FileNotFoundError» без
        # пути сбивало с толку и владельца, и Кару — файл был на месте, а путь до
        # него не тот (живой случай 03.12.2026: читали файл модуля в папке проекта,
        # не тот (живой случай 03.12.2026: читали файл модуля в папке проекта,
        # а рабочая папка Кары — папка документов).
        raise ToolError(
            "Файл не читается: %s. Искала: %s (названо: %s)"
            % (e.__class__.__name__, path, raw)
        ) from e
    limit = limits.READ_MAX_BYTES
    with open(path, "rb") as fh:
        data = fh.read(limit)
    text = data.decode("utf-8", errors="replace")
    note = ""
    if size > limit:
        note = "\n… (файл %d КБ, показаны первые %d КБ)" % (size // 1024, limit // 1024)
    if len(text) > limits.READ_OUTPUT_LIMIT:
        text = text[: limits.READ_OUTPUT_LIMIT]
        note += "\n… (текст обрезан до %d символов)" % limits.READ_OUTPUT_LIMIT
    return "%s (%d байт)\n\n%s%s" % (path.name, size, text, note)


def write_file(args: dict, ctx: ToolContext) -> str:
    """Пишет файл: сначала копия для отката, потом атомарная замена."""
    raw = str(args.get("path") or "").strip()
    content = args.get("content")
    if not raw:
        raise ToolError("Не указан путь к файлу.")
    if content is None:
        raise ToolError("Не указано содержимое файла.")
    data = str(content).encode("utf-8")
    if len(data) > limits.WRITE_MAX_BYTES:
        raise ToolError(
            "Текст больше %d КБ — столько за раз не пишу." % (limits.WRITE_MAX_BYTES // 1024)
        )
    path = resolve_in_workdir(raw, ctx)
    if path.is_dir():
        # Путь указывает на папку: писать туда нечего — просим имя файла.
        raise ToolError("Это папка, а не файл: назови имя файла, например «отчёт.txt».")
    backup = None
    journal = _journal()
    if journal is not None and path.exists():
        try:
            backup = journal.backup(path)
        except Exception as e:  # noqa: BLE001 — копия не должна мешать записи
            _log.warning("Копия для отката не сделана: %s", e.__class__.__name__)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".kara-tmp")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    except OSError as e:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise ToolError("Не удалось записать файл: %s" % e.__class__.__name__) from e
    tail = " Копия для отката: %s." % backup.name if backup else ""
    return "Записала %s (%d байт).%s" % (path, len(data), tail)


def list_dir(args: dict, ctx: ToolContext) -> str:
    """Показывает содержимое папки — чтобы Кара понимала, что рядом.

    Без аргумента показывает РАБОЧУЮ папку Кары (см. ``resolve_in_workdir``): для
    пользователя «покажи файлы» означает его рабочую папку, а не каталог, из
    которого запущена программа.
    """
    path = resolve_in_workdir(args.get("path"), ctx)
    if not path.is_dir():
        raise ToolError("Это не папка: %s" % path)
    try:
        items = sorted(path.iterdir(), key=lambda p: (p.is_dir() is False, p.name.lower()))
    except OSError as e:
        raise ToolError("Папка не читается: %s" % e.__class__.__name__) from e
    lines = []
    for item in items[:200]:
        try:
            if item.is_dir():
                lines.append("[папка] %s" % item.name)
            else:
                lines.append("%s (%d КБ)" % (item.name, item.stat().st_size // 1024))
        except OSError:
            continue
    if len(items) > 200:
        lines.append("… и ещё %d объектов" % (len(items) - 200))
    return "%s\n%s" % (path, "\n".join(lines) or "(пусто)")


# --- поиск файлов по имени --------------------------------------------------

#: Папки, которые при поиске не обходим: системный и просто шумный мусор.
#: Владелец: «поиск по всем дискам, но без служебного хлама».
SKIP_DIR_NAMES = frozenset(
    {
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "$recycle.bin",
        "system volume information",
        "node_modules",
        ".git",
        ".svn",
        ".hg",
        "__pycache__",
        "appdata",
        "application data",
        "onedrive",
        "temp",
        "tmp",
        "cache",
        "caches",
        "packages",
        "installer",
        "recovery",
        "msocache",
        "windowsapps",
        "driverstore",
        "winsxs",
        "karan",  # служебное имя не нужно, но оставим список читаемым
    }
)

#: Потолки поиска: глубина 6–8, до 200 результатов, бюджет ~15 секунд.
FIND_MAX_DEPTH = 8
FIND_DEFAULT_DEPTH = 6
FIND_MAX_RESULTS = 200
FIND_TIME_BUDGET = 15.0


def local_drives() -> list:
    """Локальные фиксированные диски (сетевые и съёмные не трогаем)."""
    drives = []
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        mask = kernel32.GetLogicalDrives()
        for index, letter in enumerate(string.ascii_uppercase):
            if not (mask >> index) & 1:
                continue
            root = "%s:\\" % letter
            if kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3:  # DRIVE_FIXED
                drives.append(root)
    except Exception:  # noqa: BLE001 — не Windows или нет ctypes: ищем по факту
        drives = []
    if drives:
        return drives
    import os as _os

    for letter in string.ascii_uppercase:
        root = "%s:\\" % letter
        try:
            if _os.path.exists(root):
                drives.append(root)
        except OSError:
            continue
    return drives


def _int_arg(value, default: int, low: int, high: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _human_size(size: int) -> str:
    if size >= 1024 * 1024:
        return "%.1f МБ" % (size / (1024.0 * 1024.0))
    if size >= 1024:
        return "%.0f КБ" % (size / 1024.0)
    return "%d Б" % size


def find_files(args: dict, ctx: ToolContext) -> str:
    """Ищет файлы по имени или маске. Содержимое файлов НЕ читает.

    Обходит локальные фиксированные диски (или названную человеком папку),
    ограничен по глубине, числу результатов и времени, шумные и системные папки
    пропускает. Возвращает компактный список: путь, размер, дата.
    """
    raw_name = str(args.get("name") or args.get("mask") or "").strip().strip('"')
    if not raw_name:
        raise ToolError("Назови имя файла или маску — например, «отчёт.docx» или «*.pdf».")
    if any(char in raw_name for char in ("\\", "/")):
        # Модель прислала путь вместо имени: берём последний кусок как имя.
        raw_name = ntpath.basename(raw_name.replace("/", "\\"))
        if not raw_name:
            raise ToolError("Назови имя файла или маску — например, «отчёт.docx».")
    start = str(args.get("path") or "").strip().strip('"')
    depth = _int_arg(args.get("max_depth"), FIND_DEFAULT_DEPTH, 1, FIND_MAX_DEPTH)
    limit = _int_arg(args.get("limit"), FIND_MAX_RESULTS, 1, FIND_MAX_RESULTS)
    pattern = raw_name.lower()
    wildcard = "*" in pattern or "?" in pattern
    roots = [start] if start else local_drives()
    if not roots:
        roots = [str(ctx.workdir)]
    deadline = time.monotonic() + FIND_TIME_BUDGET
    results: list = []
    folders = 0
    truncated = False
    for root in roots:
        base = Path(root)
        if not base.is_dir():
            continue
        for current, dirs, files in os.walk(str(base), topdown=True, onerror=lambda error: None):
            if time.monotonic() > deadline:
                truncated = True
                break
            current_path = Path(current)
            folders += 1
            try:
                level = len(current_path.relative_to(base).parts)
            except ValueError:
                level = depth
            if level >= depth:
                dirs[:] = []
            else:
                dirs[:] = [
                    item
                    for item in dirs
                    if item.lower() not in SKIP_DIR_NAMES and not item.startswith("~$")
                ]
            for name in files:
                if ctx.cancelled():
                    raise ToolError("Остановлено пользователем — поиск прерван.")
                low = name.lower()
                hit = fnmatch.fnmatch(low, pattern) if wildcard else pattern in low
                if not hit:
                    continue
                item = current_path / name
                try:
                    info = item.stat()
                except OSError:
                    continue
                results.append((info.st_mtime, info.st_size, str(item)))
                if len(results) >= limit:
                    truncated = True
                    break
            if len(results) >= limit:
                break
        if len(results) >= limit:
            break
    if not results:
        where = "по всей машине" if not start else "в «%s»" % start
        return "Ничего не нашла по «%s» %s (глубина до %d)." % (raw_name, where, depth)
    results.sort(key=lambda item: item[2].lower())
    lines = ["Нашла по «%s»: %d" % (raw_name, len(results))]
    for moment, size, path in results:
        lines.append("%s (%s, %s)" % (path, _human_size(size), time.strftime("%d.%m.%Y", time.localtime(moment))))
    if truncated:
        lines.append("… (показала первые %d; уточни имя, маску или папку)" % limit)
    lines.append(
        "(поиск: %s; глубина до %d; просмотрено папок: %d)"
        % (", ".join(roots) if start else "все локальные диски", depth, folders)
    )
    _log.info(
        "Поиск «%s»: найдено %d, папок %d (%.1f с бюджета)",
        raw_name,
        len(results),
        folders,
        FIND_TIME_BUDGET,
    )
    return "\n".join(lines)


def register_builtin() -> None:
    """Регистрирует инструменты этапа 1 (повторный вызов безопасен).

    Реестр глобальный, а регистрация вызывается и при старте ядра, и в тестах —
    поэтому повторный вызов просто ничего не делает.
    """
    if REGISTRY.get("run_command") is not None:
        return
    register(
        ToolSpec(
            name="run_command",
            description=(
                "Выполнить команду в рабочей папке Кары и вернуть её вывод. Понимает "
                "и обычные команды Windows (dir, python script.py, git status), и "
                "PowerShell: если в команде есть «$» или командлеты, она запускается "
                "в PowerShell и переменные доходят целыми. Работает в пределах "
                "выданного пользователем доступа; разрушительные команды выполняются "
                "только после подтверждения. Возвращает stdout, stderr и код возврата. "
                "Команда python — это Python самой Кары (её каталог добавлен в PATH, "
                "путь лежит в KARA_PYTHON): он ИЗОЛИРОВАННЫЙ, сторонних пакетов не "
                "видит, а чтобы сценарий звал инструменты Кары, нужен run_script."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": (
                            "Команда: dir, python script.py, git status… "
                            "PowerShell тоже можно: powershell -NoProfile -File \"файл.ps1\" "
                            "или \"$s = New-Object …\" (без обёртки cmd /c)."
                        ),
                    },
                    "timeout": {"type": "number", "description": "Секунды, по умолчанию 30 (потолок 120)"},
                },
                "required": ["command"],
            },
            handler=run_command,
            mode=MODE_SANDBOX,
            timeout=limits.COMMAND_TIMEOUT_MAX,
            max_output=limits.COMMAND_OUTPUT_LIMIT,
            category="system",
            examples=("dir", "python script.py", 'powershell -NoProfile -Command "Get-Date"'),
        )
    )
    register(
        ToolSpec(
            name="read_file",
            description=(
                "Прочитать текстовый файл по пути (внутри разрешённой папки). Большие файлы "
                "читаются частично — с пометкой, сколько показано."
            ),
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Путь к файлу"}},
                "required": ["path"],
            },
            handler=read_file,
            mode=MODE_READ,
            max_output=limits.READ_OUTPUT_LIMIT,
            category="files",
        )
    )
    register(
        ToolSpec(
            name="write_file",
            description=(
                "Записать текстовый файл (создать или перезаписать). Перед перезаписью "
                "делается копия для отката; существующий файл требует подтверждения."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Путь к файлу"},
                    "content": {"type": "string", "description": "Содержимое (текст UTF-8)"},
                },
                "required": ["path", "content"],
            },
            handler=write_file,
            mode=MODE_SANDBOX,
            destructive=False,  # перезапись существующего файла диспетчер спросит сам
            max_output=1000,
            category="files",
        )
    )
    register(
        ToolSpec(
            name="list_dir",
            description="Показать содержимое папки: файлы с размерами и вложенные папки.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Папка (по умолчанию рабочая)"}},
            },
            handler=list_dir,
            mode=MODE_READ,
            max_output=6000,
            category="files",
        )
    )
    register(
        ToolSpec(
            name="find_files",
            description=(
                "Найти файлы по имени или маске («tanki», «*.pdf») на всех локальных "
                "дисках. Содержимое файлов не читает: возвращает пути, размер и дату. "
                "Можно начать поиск с конкретной папки, если человек её назвал."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Имя файла или маска: «отчёт.docx», «*.pdf», «tanki»",
                    },
                    "path": {
                        "type": "string",
                        "description": "Папка, с которой начать (по умолчанию все локальные диски)",
                    },
                    "max_depth": {
                        "type": "number",
                        "description": "Глубина поиска, по умолчанию 6 (потолок 8)",
                    },
                    "limit": {
                        "type": "number",
                        "description": "Сколько результатов вернуть, по умолчанию 200",
                    },
                },
                "required": ["name"],
            },
            handler=find_files,
            mode=MODE_READ,
            timeout=FIND_TIME_BUDGET + 10.0,
            max_output=6000,
            category="files",
            examples=("find_files tanki", "find_files *.pdf"),
        )
    )
