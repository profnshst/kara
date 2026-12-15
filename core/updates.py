# -*- coding: utf-8 -*-
"""Самообновление Кары с GitHub Releases.

Владелец 15.12.2026: «важно, чтобы новая версия Кары могла обновляться
самостоятельно с репозитория GitHub при наличии свежей версии».

Как это работает:

1. Раз в несколько часов (и через полминуты после запуска) Кара спрашивает у
   GitHub последний релиз: `GET /repos/profnshst/kara/releases/latest`.
2. Если тег новее установленной версии — берём из релиза установщик
   `KaraSetup-<версия>.exe`, скачиваем во временную папку и СВЕРЯЕМ SHA256
   с тем, что указан в описании релиза. Не сошлось — обновление не ставим.
3. Запускаем маленький помощник (PowerShell): он гасит Кару, молча запускает
   установщик и поднимает Кару заново. Помощник живёт отдельным процессом,
   поэтому его не убивает остановка Кары.

Почему помощник, а не «поставить изнутри»: установщик заменяет файлы, из
которых работает само ядро Кары. Если ставить прямо из ядра, оно умрёт
посередине установки (или установщик не сможет заменить занятые файлы).
Помощник же переживает остановку Кары и доводит дело до конца.

Ничего личного при обновлении не отправляется: только публичный запрос к
GitHub за описанием релиза и скачивание установщика.
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from . import log, paths

_log = log.get("kara.updates")

#: Репозиторий и адрес последнего релиза (публичный — токен не нужен).
GITHUB_REPO = "profnshst/kara"
API_LATEST = "https://api.github.com/repos/%s/releases/latest" % GITHUB_REPO

#: Как часто проверять обновления (секунды).
CHECK_INTERVAL = 6 * 3600.0
#: Сколько ждём ответ GitHub (секунды).
REQUEST_TIMEOUT = 20.0
#: Сколько ждём скачивание установщика (секунды). ~300 МБ на медленном канале.
DOWNLOAD_TIMEOUT = 1800.0


class UpdateError(RuntimeError):
    """Обновление невозможно или небезопасно — причина словами."""


def parse_version(text) -> tuple:
    """«1.12.115» или «v1.12.116» → (1, 12, 115). Числа — только первые три."""
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(part) for part in numbers[:3])


def is_newer(candidate, current) -> bool:
    """Строго новее: равная или старая версия — не обновление."""
    return parse_version(candidate) > parse_version(current)


def extract_sha256(body) -> str:
    """SHA256 из описания релиза: строка «SHA256: `...`» (как в наших релизах)."""
    found = re.search(r"SHA256[^0-9a-fA-F]{0,10}([0-9a-fA-F]{64})", str(body or ""))
    return found.group(1).lower() if found else ""


def find_asset(release) -> dict:
    """Установщик из ассетов релиза: KaraSetup-<версия>.exe (иначе первый .exe)."""
    assets = (release or {}).get("assets") or []
    exes = [
        item for item in assets
        if isinstance(item, dict) and str(item.get("name") or "").lower().endswith(".exe")
    ]
    for item in exes:
        if "karasetup" in str(item.get("name") or "").lower():
            return item
    return exes[0] if exes else {}


def release_info(release) -> dict:
    """Разбор релиза GitHub в понятный словарь (или пустой, если нечего ставить)."""
    data = release if isinstance(release, dict) else {}
    tag = str(data.get("tag_name") or "").strip()
    asset = find_asset(data)
    url = str(asset.get("browser_download_url") or "").strip()
    if not tag or not url:
        return {}
    return {
        "tag": tag,
        "version": parse_version(tag),
        "asset": str(asset.get("name") or ""),
        "url": url,
        "size": int(asset.get("size") or 0),
        "sha256": extract_sha256(data.get("body")),
    }


def latest(timeout: float = REQUEST_TIMEOUT) -> dict:
    """Последний релиз с GitHub. Сбой сети — UpdateError (не роняем Кару)."""
    request = urllib.request.Request(
        API_LATEST,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Kara-Updater",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            data = json.loads(answer.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError("GitHub не ответил: %s" % e.__class__.__name__)
    return data if isinstance(data, dict) else {}


def available(current: str = "", release=None) -> dict:
    """Есть ли версия новее установленной. Пустой словарь — обновляться нечем.

    `release` и `current` можно передать — для проверок без сети.
    """
    from .version import VERSION

    now = str(current or VERSION)
    data = release if release is not None else latest()
    info = release_info(data)
    if not info or not is_newer(info["tag"], now):
        return {}
    return info


def updates_dir() -> os.PathLike:
    folder = paths.resolve("updates")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def download(info: dict, folder=None, timeout: float = DOWNLOAD_TIMEOUT) -> str:
    """Скачивает установщик и сверяет SHA256. Возвращает путь к файлу.

    Сверка обязательна: без неё мы бы запускали скачанный из сети файл
    без единой проверки. Нет SHA в описании релиза — тоже отказ.
    """
    if not info or not info.get("url"):
        raise UpdateError("В описании релиза нет установщика")
    expected = str(info.get("sha256") or "").lower()
    if len(expected) != 64:
        raise UpdateError("В описании релиза нет SHA256 — ставить не рискую")
    target = os.path.join(str(folder or updates_dir()), str(info.get("asset") or "KaraSetup.exe"))
    digest = hashlib.sha256()
    size = 0
    try:
        request = urllib.request.Request(info["url"], headers={"User-Agent": "Kara-Updater"})
        with urllib.request.urlopen(request, timeout=timeout) as answer, open(target, "wb") as stream:
            while True:
                chunk = answer.read(1 << 16)
                if not chunk:
                    break
                stream.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError("Установщик не скачался: %s" % e.__class__.__name__)
    if digest.hexdigest().lower() != expected:
        try:
            os.unlink(target)
        except OSError:
            pass
        raise UpdateError("SHA256 не сошёлся — файл удалён")
    _log.info("Обновление скачано: %s (%d байт), SHA256 сошёлся", target, size)
    return target


#: Что делает помощник: погасить Кару, поставить обновление, поднять Кару.
APPLY_SCRIPT = r"""param(
    [string]$Installer = '',
    [string]$Root = '',
    [string]$Log = ''
)
$ErrorActionPreference = 'Continue'
function Write-Upd([string]$m) {
    try {
        Add-Content -LiteralPath $Log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $m) -Encoding UTF8
    } catch { }
}
Write-Upd ('обновление: старт, установщик=' + $Installer)
Start-Sleep -Seconds 2
$stop = Join-Path $Root 'scripts\stop_kara.ps1'
if (Test-Path -LiteralPath $stop) {
    & $stop *> $null
    Write-Upd 'Кара остановлена'
}
Start-Sleep -Seconds 2
$p = Start-Process -FilePath $Installer -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/CLOSEAPPLICATIONS','/AUTOSTART=0' -PassThru -Wait
Write-Upd ('установщик завершён, код ' + $p.ExitCode)
Start-Sleep -Seconds 2
$start = Join-Path $Root 'scripts\start_kara.ps1'
if (Test-Path -LiteralPath $start) {
    & $start *> $null
    Write-Upd 'Кара запущена'
}
Write-Upd 'готово'
"""


def write_apply_script(installer: str, root: str = "", folder=None) -> str:
    """Пишет помощника обновления в данные Кары. Возвращает путь к .ps1."""
    target_dir = str(folder or updates_dir())
    script = os.path.join(target_dir, "apply_update.ps1")
    body = APPLY_SCRIPT.replace("\r\n", "\n").replace("\n", "\r\n")
    with open(script, "w", encoding="utf-8-sig", newline="") as stream:
        stream.write(body)
    return script


def apply(installer: str, root: str = "", folder=None) -> None:
    """Запускает помощника отдельным процессом (он переживёт остановку Кары)."""
    base = str(root or paths.PROJECT_ROOT)
    folder_path = str(folder or updates_dir())
    script = write_apply_script(installer, base, folder_path)
    log_path = os.path.join(folder_path, "apply.log")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", script, "-Installer", installer, "-Root", base, "-Log", log_path,
            ],
            creationflags=flags,
            close_fds=True,
        )
    except OSError as e:
        raise UpdateError("Помощник обновления не запустился: %s" % e.__class__.__name__)
    _log.info("Обновление: помощник запущен (установщик %s)", installer)
