"""Границы доступа для инструментов Кары: пути, команды, разрушительность.

Все проверки собраны в одном месте, и диспетчер (core/tools/dispatch.py)
вызывает их ДО исполнения: инструмент не может «забыть» проверить путь или
команду, потому что сам ничего не проверяет.

Что именно проверяется:

* путь-аргумент — рабочая папка, системные места Windows, пути к устройствам,
  имена CON/NUL, «..» и симлинки/джанкшены (check_path);
* команда — стоп-лист из core/tools/limits.py (подъём прав, системные команды)
  и, если известна рабочая папка, пути ВНУТРИ строки команды: иначе песочница
  обходилась бы аргументом (`dir C:\\Windows`, `cd /`) — check_command;
* разрушительность — отдельными предикатами is_destructive/needs_confirm:
  разрушительное не запрещается, а требует подтверждения пользователя.

Лимиты и стоп-листы здесь не дублируются, а берутся из core/tools/limits.py;
режимы доступа — из core/tools/registry.py.
"""

import ntpath
import os
import re
import shlex
from pathlib import Path

from .limits import DENY_COMMANDS, DESTRUCTIVE_MARKERS
from .registry import MODE_ORDER, MODE_READ


class GuardError(RuntimeError):
    """Отказ границ доступа: понятный текст читают и модель, и пользователь."""


#: Имена устройств DOS: файл с таким именем на Windows означает устройство.
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + ["COM%d" % i for i in range(1, 10)]
    + ["LPT%d" % i for i in range(1, 10)]
)

#: Пути к устройствам и «длинные» пути в обход нормализации.
_DEVICE_PREFIXES = ("\\\\.\\", "\\\\?\\", "//./", "//?/")

#: Подъём прав — отказ всегда, независимо от режима доступа.
_PRIVILEGE_PATTERNS = (
    r"(?:\A|\s)sudo\b",
    r"(?:\A|\s)start\s+[^\r\n]*/high\b",
    r"(?:\A|\s)/admin\b",
    r"-verb\s+runas\b",
)

#: Установка, сеть, реестр, службы — только с подтверждением пользователя.
_OUTWARD_MARKERS = (
    "install", "pip install", "npm i", "winget", "choco", "curl", "wget",
    "invoke-webrequest", "reg", "sc", "schtasks", "netsh", "git push",
    "git clone", "ssh", "telnet",
)

#: Разрушительное, чего нет в DESTRUCTIVE_MARKERS.
#: «form» и «format» — форматирование диска (в limits.py их нет), а
#: «format-volume» — единственный командлет с глаголом Format, который реально
#: форматирует том; остальные Format-* (Table, List, Wide, Custom, Hex, Default)
#: только оформляют вывод и подтверждения не требуют.
_EXTRA_DESTRUCTIVE = ("form", "format", "format-volume")


def _collapse(text) -> str:
    """Пробелы/переводы строк схлопнуты: по такой строке ищем стоп-лист."""
    return " ".join(str(text if text is not None else "").split())


def _word_re(markers) -> re.Pattern:
    """Регулярка «любой из маркеров как отдельное слово/фраза»."""
    parts = []
    for marker in markers:
        token = _collapse(marker)
        if not token or not token.strip(">"):
            continue  # «>» и «>>» ловятся отдельно: границ слова у них нет
        parts.append(r"\s+".join(re.escape(part) for part in token.split()))
    return re.compile(r"\b(?:%s)\b" % "|".join(parts), re.IGNORECASE)


_DENY_RE = _word_re(DENY_COMMANDS)
_OUTWARD_RE = _word_re(_OUTWARD_MARKERS)
_DESTRUCTIVE_RE = _word_re(list(DESTRUCTIVE_MARKERS) + list(_EXTRA_DESTRUCTIVE))
_PRIVILEGE_RE = re.compile("|".join(_PRIVILEGE_PATTERNS), re.IGNORECASE)

#: Стоп-лист разложен по форме: одно слово — имя команды, два слова — фраза
#: («net user», «reg add», «powershell -enc»). Оба набора строятся из
#: DENY_COMMANDS, чтобы правило оставалось в одном месте.
_DENY_SINGLE = frozenset(
    _collapse(item) for item in DENY_COMMANDS if " " not in _collapse(item)
)
_DENY_PHRASES = frozenset(
    _collapse(item) for item in DENY_COMMANDS if " " in _collapse(item)
)

#: Оболочки, которые выполняют свой аргумент как отдельную команду.
_SHELL_NAMES = frozenset(("powershell", "pwsh", "cmd"))
_SHELL_FLAGS = frozenset(("-command", "-c", "/c", "-k", "/k",
                          "-encodedcommand", "-enc"))

#: Разрушительные маркеры тоже разложены по форме (слово/фраза): параметр
#: `-Format` или `-Filter` командой не является и подтверждения не требует.
#: `>` и `>>` остаются отдельным признаком: у них нет границ слова.
_DESTRUCTIVE_SINGLE = frozenset(
    _collapse(item)
    for item in (list(DESTRUCTIVE_MARKERS) + list(_EXTRA_DESTRUCTIVE))
    if " " not in _collapse(item) and _collapse(item).strip(">")
)
_DESTRUCTIVE_PHRASES = frozenset(
    _collapse(item)
    for item in (list(DESTRUCTIVE_MARKERS) + list(_EXTRA_DESTRUCTIVE))
    if " " in _collapse(item) and _collapse(item).strip(">")
)
#: Командлеты вида «Copy-Item», «Move-Item», «Remove-Item»: глагол до дефиса —
#: тот же маркер. «form»/«format» сюда НЕ входят: Format-Table, Format-List,
#: Format-Hex — безобидное форматирование вывода, а не форматирование диска.
_DESTRUCTIVE_PREFIX_RE = re.compile(
    r"^(?:%s)-" % "|".join(
        re.escape(word) for word in sorted(_DESTRUCTIVE_SINGLE - {"form", "format"})
    ),
    re.IGNORECASE,
)

#: «Наружу» (установка, сеть, реестр, службы) — по тем же правилам: имя команды,
#: а не слово в параметре (`Get-ChildItem -Filter install` ничего не ставит).
_OUTWARD_SINGLE = frozenset(
    _collapse(item) for item in _OUTWARD_MARKERS if " " not in _collapse(item)
)
_OUTWARD_PHRASES = frozenset(
    _collapse(item) for item in _OUTWARD_MARKERS if " " in _collapse(item)
)

#: Слова вне позиции команды, но всё ещё команда/подкоманда: `npm install`,
#: `python -m pip install` (у «наружу» такого маркера иначе не поймать), а также
#: системные слова и файловые глаголы в конструкциях вида
#: `for %f in (*) do del %f`. Значение параметра командой не считается: перед
#: словом стоит флаг (`-Filter install`, `-Pattern move`).
#: «format»/«form» в эти наборы НЕ входят — они и были источником ложных
#: срабатываний (`-Format`, Format-Table, Format-List).
_OUTWARD_ANYWHERE = frozenset(("install",))
_DENY_ANYWHERE = frozenset(word for word in _DENY_SINGLE if word != "format")
_DESTRUCTIVE_ANYWHERE = frozenset(
    word for word in _DESTRUCTIVE_SINGLE if word not in ("form", "format")
)


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _system_roots() -> tuple:
    """Системные каталоги Windows: закрыты всегда, даже с разрешением."""
    roots = [
        r"C:\Windows",
        r"C:\Program Files",
        r"C:\Program Files (x86)",
        r"C:\ProgramData",
    ]
    for name in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)",
                 "ProgramData", "ProgramW6432"):
        value = os.environ.get(name, "").strip()
        if value:
            roots.append(value)
    unique = []
    for root in roots:
        key = _norm(root)
        if key not in unique:
            unique.append(key)
    return tuple(unique)


def _is_system_path(path: Path) -> bool:
    target = _norm(path)
    for root in _system_roots():
        if target == root or target.startswith(root + os.sep):
            return True
    return False


#: Папки, в которые писать нельзя ни при каком разрешении (в любом диске).
_WRITE_FORBIDDEN_NAMES = ("$recycle.bin", "system volume information")


def is_write_forbidden_path(raw) -> bool:
    """Место, куда писать нельзя ни при каком подтверждении.

    Системные каталоги Windows, корень любого диска и служебные папки диска
    (`$Recycle.Bin`, `System Volume Information`). ЧИТАТЬ оттуда можно — по
    требованию владельца чтение свободно везде; запрет касается только записи.
    """
    text = str(raw or "").strip()
    if not text:
        return False
    try:
        resolved = Path(os.path.expandvars(text)).resolve()
    except OSError:
        return False
    if _is_system_path(resolved):
        return True
    if resolved.parent == resolved:
        return True  # корень диска
    if resolved.parent.parent == resolved.parent:
        return True  # файл прямо в корне диска — тоже туда писать нельзя
    for part in resolved.parts[1:]:
        if part.lower() in _WRITE_FORBIDDEN_NAMES:
            return True
    return False


#: Служебные файлы Кары в её каталоге данных: память, история, настройки, ключ.
#: Их не читаем инструментами (владелец просил не трогать память, а ключ и
#: настройки модели знать незачем) и не пишем в них. `bridge.token` — это
#: одноразовый токен моста: читать его инструментами нельзя ни в каком режиме,
#: иначе он уедет модели (и в журнал). `.welcomed`, `usertag`, `prefix` — тоже
#: служебные метки, а не файлы пользователя.
_SERVICE_FILES = frozenset(
    {
        "memory.md",
        "history.json",
        "settings.json",
        "key.bin",
        "problems.md",
        "journal.log",
        "journal.md",
        "faults.log",
        "bridge.token",
        ".welcomed",
        "usertag",
        "prefix",
    }
)
#: Служебные подпапки каталога данных (профили голоса, журналы, временные файлы).
#: `edge-profile` — профиль Edge владельца с его входами в сайты (cookie и сессии),
#: `edge-headless` — служебный профиль печати, `plugins` — код, который ядро
#: загружает при старте: писать туда инструментами нельзя (иначе внедрение кода
#: переживёт перезапуск), а читать — незачем.
_SERVICE_DIRS = ("voice", "logs", "temp", "edge-profile", "edge-headless", "plugins")


def _is_service_path(path: Path) -> bool:
    """Служебный файл или папка Кары (а не просто «что-то рядом»).

    Граница точная: `voice2` рядом с `voice` — обычная папка, её не закрываем
    (проверяется тестом).
    """
    try:
        from .. import paths

        data = Path(paths.DATA_DIR)
    except Exception:  # noqa: BLE001 — без ядра проверка просто не сработает
        return False
    if not _is_inside(path, data):
        return False
    if path.name.lower() in _SERVICE_FILES:
        return True
    for name in _SERVICE_DIRS:
        if _is_inside(path, data / name):
            return True
    return False


def _is_inside(path: Path, root) -> bool:
    """Путь внутри корня: с учётом регистра Windows и симлинков/джанкшенов."""
    child = _norm(os.path.realpath(str(path)))
    base = _norm(os.path.realpath(str(root)))
    return child == base or child.startswith(base + os.sep)


def is_inside(path, root) -> bool:
    """Публичная проверка «путь внутри корня» (нужна диспетчеру для подтверждений)."""
    try:
        return _is_inside(Path(str(path)), root)
    except Exception:  # noqa: BLE001 — не разобрали путь — считаем, что снаружи
        return False


def _is_biometry_path(path: Path) -> bool:
    """Профили голоса: биометрия, её не открывает даже разрешение пользователя.

    Владелец просил не отправлять отпечатки голоса никуда. Файл профиля,
    прочитанный инструментом, уехал бы модели — то есть на сервер. Поэтому
    каталог профилей закрыт так же, как системные папки (нашла core-security:
    профиль утекал через вложение в чате; здесь второй рубеж).
    """
    try:
        from .. import paths

        root = Path(paths.DATA_DIR) / "voice"
    except Exception:  # noqa: BLE001 — без ядра проверка просто не сработает
        return False
    return _is_inside(path, root)


def is_forbidden_path(raw) -> bool:
    """Путь, который не открывает даже разрешение пользователя.

    Устройства, служебные имена Windows, каталог профилей голоса (биометрия) и
    служебные файлы Кары. Системные ПАПКИ сюда больше не входят: владелец
    14.11.2026 разрешил читать везде — их закрывает только запись
    (`is_write_forbidden_path`). Нужен тем, кто разбирает отказ guard сам:
    диспетчер иначе считал любую жалобу guard просто выходом из рабочей папки —
    и после подтверждения открывал то, что закрыто навсегда (так утекал профиль
    голоса, нашла qa-verify, 06.11.2026).
    """
    text = str(raw or "").strip()
    if not text:
        return False
    plain = text.replace("/", "\\")
    lowered = plain.lower()
    if any(lowered.startswith(prefix.lower()) for prefix in _DEVICE_PREFIXES):
        return True
    if _reserved_name(plain):
        return True
    try:
        candidate = Path(os.path.expandvars(text))
        if not candidate.is_absolute():
            return False
        resolved = candidate.resolve()
    except OSError:
        return False
    return _is_biometry_path(resolved) or _is_service_path(resolved)


def _reserved_name(raw: str) -> str:
    """Возвращает служебное имя (CON, NUL, COM1…) или пустую строку."""
    name = ntpath.basename(raw.rstrip("\\/")) if raw.strip("\\/") else raw
    stem = name.split(".")[0].strip().upper()
    return stem if stem in _RESERVED_NAMES else ""


def _command_tokens(command: str) -> list:
    """Токены команды: кавычки снимаются, сломанные кавычки не роняют разбор."""
    try:
        raw = shlex.split(command, posix=False)
    except ValueError:
        raw = command.split()
    return [token.strip("\"'") for token in raw if token.strip("\"'")]


def _segments(command: str) -> list:
    """Куски команды по разделителям ; && || | & и переводам строк — ВНЕ кавычек.

    Внутри кавычек разделитель не делит: `echo "a; format b"` — это одна команда
    echo, а `cmd /c "a & format c:"` разберётся уже внутри payload оболочки.
    """
    chunks = []
    current = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "\"'":
            quote = char
            current.append(char)
            index += 1
            continue
        if command[index:index + 2] in ("&&", "||"):
            chunks.append("".join(current))
            current = []
            index += 2
            continue
        if char in ";|&\n":
            chunks.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    chunks.append("".join(current))
    return [chunk for chunk in chunks if chunk.strip()]


def _command_name(token: str) -> str:
    """Имя команды из токена: без кавычек, ведущего «&», пути и расширения.

    `& "C:\\Windows\\System32\\format.com"` → `format`. Параметр `-Format` даёт
    `-format` и в стоп-лист не попадает: имени `-format` там нет.
    """
    text = token.strip().strip("\"'").strip()
    while text[:1] == "&":
        text = text[1:].strip().strip("\"'")
    text = text.rstrip(";|&")
    name = ntpath.basename(text.replace("/", "\\"))
    stem, extension = ntpath.splitext(name)
    if extension.lower() in (".exe", ".com", ".bat", ".cmd", ".ps1"):
        name = stem
    return name.strip().lower()


def _shell_payload(tokens: list) -> str:
    """Аргумент оболочки, который она выполнит как команду (иначе пусто)."""
    for position, token in enumerate(tokens[1:], start=1):
        if token.lower() in _SHELL_FLAGS:
            return " ".join(tokens[position + 1:])
    return ""


def _as_written(name: str, command: str) -> str:
    """Слово стоп-листа в том виде, как его написали — для понятного отказа."""
    index = command.lower().find(name.lower())
    return command[index:index + len(name)] if index >= 0 else name


def _list_hit(command: str, single, phrases, prefilter=None, prefix_re=None,
              anywhere=None, depth: int = 0) -> str:
    """Слово из набора, стоящее на месте КОМАНДЫ. Пустая строка — чисто.

    Подстрочный поиск здесь нельзя: `Get-Date -Format 'HH:mm'` и
    `Get-ChildItem -Filter *.log` — это параметры, а не форматирование диска и не
    команда из стоп-листа (реальный ложный отказ из журнала действий, task-44;
    тот же класс — лишнее подтверждение на чтение времени). Опасное слово
    считается командой, если стоит в начале сегмента (после ; && || | & вне
    кавычек), это имя исполняемого файла или (``anywhere``) слово-подкоманда
    вроде `npm install` — но не значение параметра. Внутрь оболочки
    (`powershell -Command "…"`, `cmd /c …`) заглядываем отдельно: там своя команда.
    ``prefix_re`` нужен для командлетов вида «Copy-Item»: у них маркер — глагол.
    """
    if not command:
        return ""
    if prefilter is not None and not prefilter.search(command):
        return ""  # быстрый путь: слов из набора в строке нет вовсе
    for segment in _segments(command):
        tokens = _command_tokens(segment)
        if not tokens:
            continue
        name = _command_name(tokens[0])
        if name in single:
            return _as_written(name, command)
        if prefix_re is not None and prefix_re.match(name):
            return _as_written(name, command)
        if len(tokens) > 1:
            phrase = "%s %s" % (name, _command_name(tokens[1]))
            if phrase in phrases:
                return _as_written(phrase, command)
        if anywhere:
            for position, token in enumerate(tokens):
                word = _command_name(token)
                if word not in anywhere:
                    continue
                previous = tokens[position - 1] if position else ""
                if previous[:1] in ("-", "/"):
                    continue  # это значение параметра, а не команда
                return _as_written(word, command)
        if depth < 2 and name in _SHELL_NAMES:
            payload = _shell_payload(tokens)
            if payload:
                inner = _list_hit(payload, single, phrases, prefilter, prefix_re,
                                  anywhere, depth + 1)
                if inner:
                    return inner
    return ""


def _deny_hit(command: str, depth: int = 0) -> str:
    """Слово стоп-листа на месте команды (обёртка над общим сопоставителем)."""
    return _list_hit(command, _DENY_SINGLE, _DENY_PHRASES, _DENY_RE, None,
                     _DENY_ANYWHERE, depth)


def _destructive_hit(command: str, depth: int = 0) -> str:
    """Слово-маркер разрушительного на месте команды."""
    return _list_hit(command, _DESTRUCTIVE_SINGLE, _DESTRUCTIVE_PHRASES,
                     _DESTRUCTIVE_RE, _DESTRUCTIVE_PREFIX_RE,
                     _DESTRUCTIVE_ANYWHERE, depth)


def _outward_hit(command: str, depth: int = 0) -> str:
    """Маркер «наружу» (установка/сеть/реестр/службы) на месте команды."""
    return _list_hit(command, _OUTWARD_SINGLE, _OUTWARD_PHRASES, _OUTWARD_RE,
                     None, _OUTWARD_ANYWHERE, depth)


def _looks_like_path(token: str) -> bool:
    """Похож ли токен на путь к файлу, а не на слово, URL или ключ команды.

    Ключи (`-rf`, `/s`, `/q`, `/all`) и адреса (`http://…`) путями не считаем:
    иначе `dir /s` и `curl http://…` упирались бы в проверку путей.
    """
    if not token or "://" in token:
        return False
    if token in ("/", "\\"):
        return True
    if token.startswith("-") or token.startswith("/"):
        return False
    if ntpath.splitdrive(token)[0]:
        return True
    return "\\" in token or "/" in token


def _is_drive_root(token: str) -> bool:
    """Токен указывает на корень диска: «C:», «C:\\», «C:/», «C:\\*», «/», «\\».

    Корень диска — это область системы целиком, а не файл внутри рабочей папки,
    поэтому он закрыт ВСЕГДА, даже с разрешением пользователя на выход из папки
    (то же правило `check_path` уже применяет к пути-аргументу).
    """
    token = str(token or "").strip("\"'")
    if not token:
        return False
    if token in ("/", "\\"):
        return True
    drive, tail = ntpath.splitdrive(token)
    if not drive:
        return False
    return not tail.strip("\\/ .*")


#: Выдуманный чужой профиль: «C:\Users\<имя>\…». Имени пользователя модель не
#: знает — живая жалоба владельца 11.11.2026: она написала «C:\Users\Пользователь\
#: Documents\Kara\проверка-диалога.txt», хотя профиль называется иначе, и команда
#: падала с «[WinError 5] Отказано в доступе» ещё до чтения файлов.
_PROFILE_RE = re.compile(r"(?i)^([a-z]:[\\/]users[\\/])([^\\/]+)([\\/].*)?$")
#: Хвост «…\Documents\Kara\<файл>» (или «Документы\Кара\<файл>») — намерение
#: положить файл в рабочую папку Кары. Хвост может быть и самой папкой.
_KARA_TAIL_RE = re.compile(
    r"(?i)^.*[\\/](?:documents|документы)[\\/](?:kara|кара)(?:[\\/](?P<name>[^\\/]+))?$"
)


def no_such_folder(raw, workdir) -> str:
    """Человеческий отказ вместо системного «Отказано в доступе»."""
    return (
        "Такой папки нет: %s. Твоя рабочая папка — %s: назови файл без пути "
        "(например, «отчёт.txt»)." % (raw, workdir)
    )


def fix_guessed_path(raw, workdir):
    """Разбирает абсолютный путь, который модель могла выдумать.

    Возвращает (путь или None, пояснение):

    * путь не выдуман — (None, "") — вызывающий работает с ним как обычно;
    * выдуманный чужой профиль с хвостом «Documents\\Kara\\<файл>» — это явное
      намерение работать в рабочей папке: берём ТОЛЬКО имя файла (или саму
      папку) и подставляем настоящую рабочую папку; за её пределы не выходим;
    * остальной выдуманный чужой профиль — (None, «чужой профиль»): работать с
      таким путём нельзя, вызывающий скажет человеку понятными словами
      (`no_such_folder`).

    Вызывать только для НЕсуществующих путей: если папка реально есть, путь
    назвали осознанно, и переписывать его нельзя.
    """
    text = str(raw or "").strip().strip('"')
    if not text:
        return None, ""
    match = _PROFILE_RE.match(text)
    if not match:
        return None, ""
    try:
        ours = Path.home().name
    except Exception:  # noqa: BLE001 — без имени профиля считаем путь выдуманным
        ours = ""
    name = match.group(2)
    if ours and name.lower() == ours.lower():
        return None, ""  # наш профиль: путь настоящий, решает вызывающий
    tail = _KARA_TAIL_RE.match(text)
    if tail:
        tail_name = tail.group("name")
        base = Path(str(workdir))
        return (base / tail_name) if tail_name else base, "в рабочую папку"
    return None, "чужой профиль"


def check_path(raw, mode, workdir, *, write=False, allow_outside=False) -> Path:
    """Проверяет путь до работы с файлом и возвращает нормализованный Path.

    * ``raw`` — путь от модели: относительный (считается от ``workdir``) или
      абсолютный;
    * ``mode`` — режим доступа из core/tools/registry.py;
    * ``write=True`` — предстоящая запись (в режиме «только чтение» запрещена);
    * ``allow_outside=True`` — пользователь явно разрешил выйти за рабочую
      папку (ставит только диспетчер после подтверждения).

    Системные каталоги Windows, пути к устройствам, имена вида CON/NUL и каталог
    профилей голоса (биометрия) запрещены всегда — разрешение пользователя их не
    открывает.
    """
    if mode not in MODE_ORDER:
        raise GuardError(
            "Неизвестный режим доступа: %r. Доступные: %s."
            % (mode, ", ".join(sorted(MODE_ORDER)))
        )
    text = os.path.expandvars(str(raw if raw is not None else "").strip())
    if not text:
        raise GuardError("Пустой путь: укажи файл или папку внутри рабочей папки.")
    if not str(workdir or "").strip():
        raise GuardError("Не задана рабочая папка: не понимаю, от чего считать путь.")

    plain = text.replace("/", "\\")
    lowered = plain.lower()
    for prefix in _DEVICE_PREFIXES:
        if lowered.startswith(prefix.lower()):
            raise GuardError(
                "Путь «%s» ведёт к устройству, а не к файлу: так нельзя. "
                "Укажи обычный файл в рабочей папке." % text
            )
    reserved = _reserved_name(plain)
    if reserved:
        raise GuardError(
            "«%s» — служебное имя устройства Windows (%s), такой файл не открываю. "
            "Выбери другое имя." % (ntpath.basename(plain), reserved)
        )

    drive, tail = ntpath.splitdrive(text)
    if drive and not tail.strip("\\/ "):
        # Корень диска: читать можно (владелец: «чтение свободно везде»), писать —
        # нельзя ни при каком подтверждении.
        if not write:
            return Path(text).resolve()
        raise GuardError(
            "«%s» — корень диска: писать в него нельзя ни с каким разрешением. "
            "Назови файл или папку на диске." % text
        )
    if drive and not tail.startswith(("\\", "/")):
        raise GuardError(
            "Путь «%s» задан от диска без «\\»: используй полный путь или имя файла "
            "в рабочей папке." % text
        )

    if write and mode == MODE_READ:
        raise GuardError(
            "Режим «только чтение»: запись файлов запрещена. "
            "Попроси пользователя включить запись, если нужно записать файл."
        )

    base = Path(text) if ntpath.isabs(text) else Path(str(workdir)) / text
    try:
        resolved = base.resolve()
    except OSError as exc:
        raise GuardError("Не смогла разобрать путь «%s»: %s" % (text, exc))

    if _is_biometry_path(resolved):
        raise GuardError(
            "«%s» — профиль голоса (биометрия): его не открываю ни в каком режиме. "
            "Отпечатки голоса хранятся только на этом компьютере." % resolved
        )
    if _is_service_path(resolved):
        raise GuardError(
            "«%s» — служебные файлы Кары (память, история, настройки, ключ): "
            "их не читаю и не меняю инструментами." % resolved
        )
    if write and is_write_forbidden_path(resolved):
        raise GuardError(
            "«%s» — системное место: писать туда нельзя ни с каким разрешением. "
            "Выбери папку для своих файлов." % resolved
        )
    if write and resolved.is_dir():
        raise GuardError(
            "«%s» — это папка, а не файл: для записи укажи файл внутри неё."
            % resolved
        )
    return resolved


def check_command(command, *, workdir=None, allow_outside: bool = False) -> str:
    """Проверяет команду по стоп-листу и возвращает строку для исполнения.

    Стоп-лист (DENY_COMMANDS из core/tools/limits.py) не обходится ни режимом
    доступа, ни разрешением пользователя: подъём прав и системные команды не
    выполняются никогда.

    Если известна ``workdir``, дополнительно проверяются пути ВНУТРИ команды
    (``dir C:\\Windows``, ``cd /``, ``rmdir /s /q <папка вне workdir>``):
    песочница не должна обходиться аргументом команды. Проверяются только
    токены, похожие на пути; вольный разбор shell-семантики не делается.

    ``allow_outside=True`` — то же явное разрешение пользователя, что и для
    read_file/write_file: пути вне рабочей папки проходят, но системные места
    Windows, пути к устройствам, имена вида CON/NUL и КОРЕНЬ ДИСКА
    («C:», «C:\\», «C:\\*», «/», «\\») закрыты всегда — разрешение пользователя
    их не открывает. Проверка корня работает и без ``workdir`` (иначе вызывающий
    без рабочей папки тихо пропускал бы «del C:\\* /q»).

    Возвращается исходная команда без крайних пробелов — исполнять нужно ровно
    проверенное, а схлопывание пробелов для проверки не меняет смысл команды.
    """
    text = str(command if command is not None else "").strip()
    if not text:
        raise GuardError("Пустая команда: нечего выполнять.")
    flat = _collapse(text)
    # Стоп-лист — токенный: опасное слово считается командой, только если стоит
    # на месте имени команды (или это исполняемый файл). Параметр `-Format`
    # командой не является (ложный отказ из журнала, task-44). Подъём прав
    # (`sudo`, `start /high`, `/admin`, `-Verb runas`) ловим отдельно, как раньше.
    deny_word = _deny_hit(flat)
    privilege = _PRIVILEGE_RE.search(flat)
    if deny_word or privilege:
        shown = deny_word or privilege.group(0).strip()
        raise GuardError(
            "Не выполняю: подъём прав/системная команда («%s»). "
            "Попроси пользователя сделать это вручную." % shown
        )
    destructive = is_destructive(text)
    for token in _command_tokens(text):
        if _is_drive_root(token):
            # Корень диска: читать можно (`dir D:\`), но НЕ разрушительной
            # командой (`del C:\* /q`, `rm -rf /`) — это отказ, а не вопрос.
            if destructive:
                raise GuardError(
                    "Не выполняю: «%s» — корень диска, а команда может изменить или "
                    "удалить данные. Назови конкретную папку или файл." % token
                )
            continue
        if not str(workdir or "").strip():
            continue
        if not _looks_like_path(token):
            continue
        if destructive and is_write_forbidden_path(token):
            raise GuardError(
                "Не выполняю: «%s» — системное место, а команда может изменить или "
                "удалить данные. С системными файлами не работаю." % token
            )
        try:
            check_path(token, MODE_READ, workdir, allow_outside=allow_outside)
        except GuardError as exc:
            # Отказ остаётся только для того, что закрыто навсегда: устройства,
            # служебные имена, биометрия и файлы самой Кары.
            raise GuardError("Не выполняю: с путём «%s» нельзя. %s" % (token, exc))
    return text


#: Команды, которые только читают: за рабочей папкой с ними не спрашиваем
#: (владелец: «чтение свободно везде»).
_READ_ONLY_STARTS = (
    "dir", "type", "more", "tree", "where", "findstr", "find", "cat", "ls", "head",
    "tail", "get-content", "get-childitem", "get-item", "get-clipboard", "get-filehash",
    "select-string", "measure-object", "test-path", "resolve-path", "pwd", "cd", "chdir",
    "echo", "hostname", "whoami", "systeminfo", "tasklist", "ipconfig", "get-date",
    "get-process", "get-service", "get-command", "get-help", "get-location", "get-volume",
    "get-disk", "get-psdrive", "get-computerinfo", "attrib", "vol", "ver", "date", "time",
)
#: Признаки записи: если они есть, команда читающей не считается.
_WRITE_MARKERS = (
    ">", "|", "set-content", "add-content", "out-file", "new-item", "copy", "cp ", "move",
    "mv ", "del ", "erase", "rm ", "rmdir", "rd ", "mkdir", "md ", "ren ", "rename",
    "remove-item", "start-process", "invoke-", "curl", "wget", "git ", "python ", "pip ",
    "tee", "export-", "restore", "backup", "replace", "attrib -", "takeown", "icacls",
)


def looks_read_only(command) -> bool:
    """Только читает и ничего не меняет? Тогда за рабочую папку не спрашиваем.

    «dir D:\\Games», «type D:\\a.txt», «Get-Content D:\\a.txt» — чтение, оно
    свободно. Любое сомнение (перенаправление, конвейер, незнакомая команда) —
    считаем НЕ читающей: подтверждение пользователя лучше, чем пропущенная запись.
    """
    flat = _collapse(command)
    if not flat:
        return False
    low = flat.lower()
    if any(marker in low for marker in _WRITE_MARKERS):
        return False
    tokens = _command_tokens(flat)
    if not tokens:
        return False
    return _command_name(tokens[0]) in _READ_ONLY_STARTS


def is_destructive(command) -> bool:
    """Может ли команда удалить/перезаписать/переместить данные или файлы.

    Слова-маркеры считаются командой (как в стоп-листе): параметр `-Format`,
    `-Filter` или `-Force` сам по себе ничего не разрушает и подтверждения не
    требует. Перенаправление `>`/`>>` остаётся признаком разрушительного.
    """
    flat = _collapse(command)
    if not flat:
        return False
    if ">" in flat:  # перенаправление вывода перезаписывает файл
        return True
    return bool(_destructive_hit(flat))


def needs_confirm(command) -> bool:
    """Нужно ли подтверждение пользователя: разрушительное или «наружу»."""
    flat = _collapse(command)
    if not flat:
        return False
    if is_destructive(flat):
        return True
    return bool(_outward_hit(flat))
