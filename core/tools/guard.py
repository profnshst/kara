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

#: Разрушительное, чего нет в DESTRUCTIVE_MARKERS (форматирование диска).
_EXTRA_DESTRUCTIVE = ("form", "format")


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


def _is_inside(path: Path, root) -> bool:
    """Путь внутри корня: с учётом регистра Windows и симлинков/джанкшенов."""
    child = _norm(os.path.realpath(str(path)))
    base = _norm(os.path.realpath(str(root)))
    return child == base or child.startswith(base + os.sep)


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

    Системные места Windows и каталог профилей голоса (биометрия). Нужен тем, кто
    разбирает отказ guard сам: диспетчер иначе считал любую жалобу guard просто
    выходом из рабочей папки — и после подтверждения открывал то, что закрыто
    навсегда. Именно так утекал профиль голоса (нашла qa-verify, 06.11.2026).
    """
    text = str(raw or "").strip()
    if not text:
        return False
    try:
        candidate = Path(os.path.expandvars(text))
        if not candidate.is_absolute():
            return False
        resolved = candidate.resolve()
    except OSError:
        return False
    return _is_system_path(resolved) or _is_biometry_path(resolved)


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
        raise GuardError(
            "«%s» — это корень диска: нужен файл или папка внутри рабочей папки." % text
        )
    if drive and not tail.startswith(("\\", "/")):
        raise GuardError(
            "Путь «%s» задан от диска без «\\»: используй полный путь или имя файла "
            "в рабочей папке." % text
        )

    if write and mode == MODE_READ:
        raise GuardError(
            "Режим «только чтение»: запись файлов запрещена. "
            "Попроси пользователя включить песочницу, если нужно записать файл."
        )

    base = Path(text) if ntpath.isabs(text) else Path(str(workdir)) / text
    try:
        resolved = base.resolve()
        root = Path(str(workdir)).resolve()
    except OSError as exc:
        raise GuardError("Не смогла разобрать путь «%s»: %s" % (text, exc))

    if _is_system_path(resolved):
        raise GuardError(
            "«%s» — системная папка Windows, она закрыта даже с разрешением. "
            "Работай внутри рабочей папки." % resolved
        )
    if _is_biometry_path(resolved):
        raise GuardError(
            "«%s» — профиль голоса (биометрия): его не открываю ни в каком режиме. "
            "Отпечатки голоса хранятся только на этом компьютере." % resolved
        )
    if not _is_inside(resolved, root) and not allow_outside:
        raise GuardError(
            "«%s» лежит вне рабочей папки (%s). Выйти за неё можно только "
            "с разрешением пользователя." % (resolved, root)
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
    match = _DENY_RE.search(flat) or _PRIVILEGE_RE.search(flat)
    if match:
        raise GuardError(
            "Не выполняю: подъём прав/системная команда («%s»). "
            "Попроси пользователя сделать это вручную." % match.group(0).strip()
        )
    for token in _command_tokens(text):
        if _is_drive_root(token):
            raise GuardError(
                "Не выполняю: «%s» — это корень диска, то есть путь вне рабочей "
                "папки целиком. Корень диска закрыт даже с разрешением "
                "пользователя — назови конкретную папку или файл." % token
            )
        if not str(workdir or "").strip():
            continue
        if not _looks_like_path(token):
            continue
        try:
            check_path(token, MODE_READ, workdir, allow_outside=allow_outside)
        except GuardError as exc:
            raise GuardError(
                "Не выполняю: в команде путь «%s» вне разрешённой области. %s "
                "Работать можно только с файлами внутри рабочей папки."
                % (token, exc)
            )
    return text


def is_destructive(command) -> bool:
    """Может ли команда удалить/перезаписать/переместить данные или файлы."""
    flat = _collapse(command)
    if not flat:
        return False
    if ">" in flat:  # перенаправление вывода перезаписывает файл
        return True
    return bool(_DESTRUCTIVE_RE.search(flat))


def needs_confirm(command) -> bool:
    """Нужно ли подтверждение пользователя: разрушительное или «наружу»."""
    flat = _collapse(command)
    if not flat:
        return False
    if is_destructive(flat):
        return True
    return bool(_OUTWARD_RE.search(flat))
