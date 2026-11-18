"""Локальное распознавание текста (Windows.Media.Ocr) — без новых зависимостей.

Зачем: скан без текстового слоя Кара уже показывает зрению, но КАЖДАЯ страница
стоит токенов, и длинный скан так не прочитать. Локальный OCR даёт текст вместо
картинки: 20 страниц стоят примерно как одна картинка. Просьба владельца
18.11.2026 — «добавить локальный Windows.Media.Ocr», при этом «Кара должна
работать из коробки».

ПОЧЕМУ POWERSHELL, А НЕ ПИТОН-ПАКЕТ
WinRT доступен из Windows PowerShell 5.1, а он есть в КАЖДОЙ Windows 10/11.
Значит Каре не нужна ни одна новая зависимость — «из коробки» соблюдается
буквально. PowerShell 7 WinRT не умеет вовсе (проверено 18.11.2026:
«Не удалось найти тип [Windows.Media.Ocr.OcrEngine…]»), поэтому зовём именно
powershell.exe из System32.

ОБМЕН ЧЕРЕЗ ФАЙЛ, А НЕ ЧЕРЕЗ КОНСОЛЬ
Кириллица в stdout PowerShell 5.1 едет в кодовой странице консоли, и проект уже
дважды ловил на этом кракозябры. Поэтому скрипт пишет результат ФАЙЛОМ в UTF-8,
а Python читает файл — кодировка консоли вообще не участвует. Сам скрипт — только
ASCII: ни одного русского символа внутри, чтобы не зависеть от BOM и cp1251.

Язык: сначала русский, потом языки профиля пользователя. Если движка нет (нет
языкового пакета OCR) — честно говорим «недоступно», и вызывающий откатывается на
зрение: скан всё равно будет прочитан.
"""

import json
import os
import re
import subprocess
import threading
from pathlib import Path

from . import log, paths

_log = log.get("kara.ocr")

#: Сколько ждём распознавание одной пачки страниц. Локально это быстро, но
#: первый запуск PowerShell сам по себе занимает около секунды.
OCR_TIMEOUT = 60.0
#: Язык по умолчанию: русский, иначе — языки профиля пользователя.
OCR_LANGUAGE = "ru"

#: Скрипт ТОЛЬКО на ASCII (см. пояснение в docstring): ни комментариев, ни
#: подписей по-русски — иначе PowerShell 5.1 прочитает файл в cp1251.
OCR_SCRIPT = r"""
param([string]$List, [string]$Out, [string]$Lang = 'ru')
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.StorageFile, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($operation, $type) {
    $asTask = $asTaskGeneric.MakeGenericMethod($type)
    $task = $asTask.Invoke($null, @($operation))
    $task.Wait(-1) | Out-Null
    $task.Result
}

function New-Engine($tag) {
    $engine = $null
    if ($tag) {
        try {
            $language = New-Object Windows.Globalization.Language $tag
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
        } catch { $engine = $null }
    }
    if ($null -eq $engine) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    }
    return $engine
}

$engine = New-Engine $Lang
if ($null -eq $engine) {
    [System.IO.File]::WriteAllText($Out, '{"error":"no-engine"}', $utf8)
    exit 3
}

$texts = New-Object System.Collections.ArrayList
foreach ($image in [System.IO.File]::ReadAllLines($List)) {
    if (-not $image) { continue }
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($image)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        [void]$texts.Add([string]$result.Text)
        $stream.Dispose()
    } catch {
        [void]$texts.Add('')
    }
}
[System.IO.File]::WriteAllText($Out, (ConvertTo-Json -InputObject @($texts) -Compress), $utf8)
exit 0
"""

#: Языки и наличие движка проверяем один раз за сессию.
_LOCK = threading.RLock()
_LANGUAGES = None

#: Знак номера «№» OCR читает как «NQ», «No» или «N°» — в русских документах это
#: номер, а не текст (живая проверка 18.11.2026: Кара сама заметила — «знак номера
#: превратился в NQ»). Правим ТОЛЬКО перед цифрой: настоящее «No» в английском
#: тексте («No thanks») остаётся как было.
_NUMBER_SIGN_RE = re.compile(r"\bN[QqOo°]\s*(?=\d)")


def normalize(text: str) -> str:
    """Мелкие правки после распознавания: устойчивые ослышки знаков."""
    return _NUMBER_SIGN_RE.sub("№ ", str(text or ""))


def powershell() -> str:
    """Путь к Windows PowerShell 5.1: только он умеет WinRT.

    Он лежит в System32 каждой Windows 10/11 — поэтому «из коробки» соблюдается
    буквально: ни пакета, ни настройки. Если файла нет (урезанная система),
    вызывающий получит пустой результат и откатится на зрение.
    """
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def languages() -> list:
    """Доступные языки распознавания. Пусто — OCR на машине недоступен."""
    global _LANGUAGES
    with _LOCK:
        if _LANGUAGES is not None:
            return list(_LANGUAGES)
        script = paths.temp_file(prefix="kara_ocr_langs_", suffix=".ps1")
        script.write_text(
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null\n"
            "[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null\n"
            "$out = New-Object System.Collections.ArrayList\n"
            "foreach ($l in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) "
            "{ [void]$out.Add($l.LanguageTag) }\n"
            "[Console]::Out.Write(($out -join ','))\n",
            encoding="ascii",
        )
        try:
            done = subprocess.run(
                [powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                capture_output=True,
                timeout=30.0,
            )
            raw = done.stdout.decode("utf-8", "replace").strip()
            _LANGUAGES = [item.strip() for item in raw.split(",") if item.strip()]
        except Exception as e:  # noqa: BLE001 — без OCR Кара работает как раньше
            _log.info("Список языков OCR не получен: %s", e.__class__.__name__)
            _LANGUAGES = []
        finally:
            script.unlink(missing_ok=True)
        return list(_LANGUAGES)


def available() -> bool:
    """Есть ли на машине движок распознавания (хотя бы один язык)."""
    return bool(languages())


def recognize_many(images, language: str = OCR_LANGUAGE) -> list:
    """Распознаёт текст на картинках. Возвращает список строк (по одной на файл).

    Один запуск PowerShell на всю пачку: старт процесса стоит около секунды, и
    платить её за каждую страницу незачем. Ошибка любого рода — пустой список, а
    не исключение: скан важнее, чем способ его прочитать.
    """
    files = [str(Path(str(item))) for item in list(images or []) if str(item).strip()]
    if not files:
        return []
    script = paths.temp_file(prefix="kara_ocr_", suffix=".ps1")
    listing = paths.temp_file(prefix="kara_ocr_", suffix=".lst")
    output = paths.temp_file(prefix="kara_ocr_", suffix=".json")
    script.write_text(OCR_SCRIPT, encoding="ascii")
    listing.write_text("\n".join(files), encoding="utf-8")
    try:
        done = subprocess.run(
            [
                powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(script), "-List", str(listing), "-Out", str(output),
                "-Lang", str(language or OCR_LANGUAGE),
            ],
            capture_output=True,
            timeout=OCR_TIMEOUT,
        )
        if not output.is_file():
            _log.info("OCR не оставил результата (код %d)", done.returncode)
            return []
        raw = output.read_text(encoding="utf-8", errors="replace").strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            _log.info("OCR недоступен: %s", data.get("error"))
            return []
        if isinstance(data, str):  # одна страница: ConvertTo-Json отдаёт строку
            data = [data]
        texts = [normalize(str(item or "")) for item in data]
        filled = sum(1 for text in texts if text.strip())
        _log.info("OCR: распознано страниц %d из %d", filled, len(files))
        return texts
    except subprocess.TimeoutExpired:
        _log.info("OCR не ответил за %.0f с", OCR_TIMEOUT)
        return []
    except Exception as e:  # noqa: BLE001 — без OCR скан прочитает зрение
        _log.info("OCR не сработал: %s", e.__class__.__name__)
        return []
    finally:
        for temp in (script, listing, output):
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def recognize(image, language: str = OCR_LANGUAGE) -> str:
    """Текст с одной картинки (пусто — не вышло или текста нет)."""
    texts = recognize_many([image], language)
    return texts[0] if texts else ""
