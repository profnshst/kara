# Установка локального голоса Кары (F5-TTS, клон голоса Светланы).
#
#   .\install.ps1                           обычная установка
#   .\install.ps1 -Python <путь>            свой Python 3.12
#   .\install.ps1 -BundledPython <путь>     комплектный Python Кары (запасной вариант)
#   .\install.ps1 -UvPath <путь>            uv.exe из поставки Кары (основной путь)
#   .\install.ps1 -Reference <путь.wav>     свой эталон голоса
#
# Что делает: берёт uv из поставки Кары (он сам скачает нужный CPython 3.12 и
# создаст окружение), а если uv нет — ищет Python 3.12 (свой, из окружения, uv,
# `py -3.12`, PATH или комплектный Python Кары). Затем ставит torch с CUDA
# (проверяет, что он ДЕЙСТВИТЕЛЬНО видит видеокарту), F5-TTS и модели, готовит
# токен службы и прогоняет пробный синтез.
#
# Почему uv, а не комплектный Python: у него вырезан модуль venv (проверено
# 02.12.2026: `python -m venv` → «No module named venv»), и на машине без своего
# Python установка падала с «нет компонентов Python» — жалоба владельца.
#
# Повторная установка НЕ перезаписывает config.json и не трогает token.txt:
# настройки голоса и токен службы принадлежат владельцу.
param(
    [string]$Python = '',
    [string]$BundledPython = '',
    [string]$UvPath = '',
    [string]$Reference = '',
    # Какую сборку torch ставить: auto — по видеокарте (нет NVIDIA → процессор),
    # cuda — принудительно с CUDA, cpu — принудительно без неё.
    [ValidateSet('auto', 'cuda', 'cpu')][string]$Torch = 'auto'
)
$ErrorActionPreference = 'Stop'
# Пути определяем сами, а потом подхватываем _common.ps1, если он читается.
# Так установка не зависит от шелла: под Windows PowerShell 5.1 файлы компонента
# без BOM разбираются как cp1251 и падают на кириллице, а установщик Кары может
# запустить этот скрипт именно им.
$script:VoiceVenv = Join-Path $PSScriptRoot 'venv'
$script:VoiceTokenFile = Join-Path $PSScriptRoot 'token.txt'
$script:VoicePython = if ($env:KARA_LOCAL_VOICE_PYTHON) {
    $env:KARA_LOCAL_VOICE_PYTHON
} else {
    Join-Path $script:VoiceVenv 'Scripts\python.exe'
}
try {
    . "$PSScriptRoot\_common.ps1"
} catch {
    Write-Host 'Общие функции не подключились — работаю со своими путями.' -ForegroundColor Yellow
}

$Dir = $PSScriptRoot
Write-Host ''
Write-Host '=== Установка локального голоса Кары (F5-TTS) ===' -ForegroundColor Cyan
Write-Host "Папка компонента: $Dir"
Write-Host ''

# --- 1. Python ---------------------------------------------------------------
function Find-Uv {
    <# uv из поставки Кары, из PATH или из winget-папки. Пусто — нет uv. #>
    param([string]$Hint)
    $candidates = @()
    if ($Hint) { $candidates += $Hint }
    if ($env:KARA_LOCAL_VOICE_UV) { $candidates += $env:KARA_LOCAL_VOICE_UV }
    try {
        $cmd = Get-Command uv -ErrorAction Stop
        if ($cmd.Source) { $candidates += $cmd.Source }
    } catch { }
    $winget = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path -LiteralPath $winget) {
        Get-ChildItem -LiteralPath $winget -Directory -Filter 'astral-sh.uv*' -ErrorAction SilentlyContinue |
            ForEach-Object {
                $exe = Get-ChildItem -LiteralPath $_.FullName -Recurse -Filter 'uv.exe' -ErrorAction SilentlyContinue |
                    Select-Object -First 1
                if ($exe) { $candidates += $exe.FullName }
            }
    }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    return ''
}

function Find-UvPython {
    <# uv кладёт интерпретаторы в %APPDATA%\uv\python\cpython-3.12*-windows-*\. #>
    $root = Join-Path $env:APPDATA 'uv\python'
    if (-not (Test-Path -LiteralPath $root)) { return '' }
    $dirs = Get-ChildItem -LiteralPath $root -Directory -Filter 'cpython-3.12*' -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending
    foreach ($dir in $dirs) {
        $exe = Join-Path $dir.FullName 'python.exe'
        if (Test-Path -LiteralPath $exe) { return $exe }
    }
    return ''
}

function Find-Python {
    param([string]$Hint, [string]$Bundled)
    # Порядок по надёжности: явный параметр, переменная окружения, uv,
    # `py -3.12`, python в PATH и только в конце — комплектный Python Кары.
    # Комплектный embeddable: venv для него делаем без pip (см. ниже).
    $candidates = @()
    if ($Hint) { $candidates += $Hint }
    if ($env:KARA_LOCAL_VOICE_PYTHON) { $candidates += $env:KARA_LOCAL_VOICE_PYTHON }
    $uv = Find-UvPython
    if ($uv) { $candidates += $uv }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    try {
        $out = & py -3.12 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return $out.Trim() }
    } catch { }
    try {
        $cmd = Get-Command python -ErrorAction Stop
        if ($cmd.Source -notlike '*WindowsApps*') { return $cmd.Source }
    } catch { }
    if ($Bundled -and (Test-Path -LiteralPath $Bundled)) { return $Bundled }
    return ''
}

function Get-Uv {
    <# Скачивает uv, если его нет ни в поставке, ни в системе.

    Зачем: без uv установка требует СВОЙ Python 3.12 на машине, а у комплектного
    Python Кары вырезан модуль venv. Живой случай 04.12.2026: владелец на другом
    компьютере ставил Python руками — «из коробки» так быть не должно. uv — один
    бинарник (~40 МБ), он сам скачает нужный CPython.
    #>
    param([string]$Into)
    $target = Join-Path $Into 'uv.exe'
    if (Test-Path -LiteralPath $target) { return $target }
    $zip = Join-Path $env:TEMP 'kara-uv-windows.zip'
    $url = 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip'
    Write-Host "Скачиваю uv (один файл, ~40 МБ): $url" -ForegroundColor Cyan
    try {
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        Expand-Archive -LiteralPath $zip -DestinationPath $Into -Force
    } catch {
        Write-Host "uv скачать не удалось: $($_.Exception.Message)" -ForegroundColor Red
        return ''
    } finally {
        if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue }
    }
    $found = Get-ChildItem -LiteralPath $Into -Recurse -Filter 'uv.exe' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $found) { return '' }
    if ($found.FullName -ne $target) { Move-Item -LiteralPath $found.FullName -Destination $target -Force }
    Write-Host "uv готов: $target" -ForegroundColor Green
    return $target
}

$script:Uv = Find-Uv -Hint $UvPath
if ($script:Uv) {
    Write-Host "uv: $script:Uv" -ForegroundColor Cyan
} else {
    Write-Host 'uv не найден рядом — скачаю его сам, чтобы не требовать Python.' -ForegroundColor Yellow
    $script:Uv = Get-Uv -Into $Dir
    if (-not $script:Uv) {
        Write-Host 'uv скачать не удалось — ищу Python на этой машине.' -ForegroundColor Yellow
    }
}

$python = Find-Python -Hint $Python -Bundled $BundledPython
if (-not $python -and -not $script:Uv) {
    Write-Host 'НЕ НАЙДЕН Python 3.12 и нет uv.' -ForegroundColor Red
    Write-Host 'Поставьте Python 3.12 или укажите путь: .\install.ps1 -Python "C:\...\python.exe"'
    Write-Host 'Если ставит установщик Кары — сообщите ему путь комплектного Python:'
    Write-Host '  .\install.ps1 -BundledPython "C:\...\Programs\Kara\python\python.exe"'
    exit 2
}
if ($python) {
    $ver = & $python -c "import sys; print('%d.%d' % sys.version_info[:2])"
    Write-Host "Python: $python (версия $ver)"
    if ($ver -ne '3.12') {
        Write-Host "ВНИМАНИЕ: проверялось на 3.12, у вас $ver — может не установиться." -ForegroundColor Yellow
    }
}

# --- 1a. Чекпойнт модели -----------------------------------------------------
# Без весов F5 компонент не заговорит. Два случая:
#   * свой дообученный чекпойнт (model_1800_ema.pt) — его кладёт установщик
#     Кары или build.ps1; он есть у владельца Кары;
#   * публичный пользователь: база Misha24-10/F5-TTS_RUSSIAN (CC-BY-NC 4.0)
#     скачивается НИЖЕ (шаг 3b), когда окружение с huggingface_hub уже стоит.
#     Здесь только проверяем vocab: это словарь самой базы, он в поставке.
$checkpoint = Join-Path $Dir 'models\f5-ru\model_1800_ema.pt'
if (-not (Test-Path -LiteralPath $checkpoint)) {
    if (-not (Test-Path -LiteralPath (Join-Path $Dir 'models\f5-ru\vocab.txt'))) {
        Write-Host ''
        Write-Host 'НЕТ словаря модели: models\f5-ru\vocab.txt — поставка неполная.' -ForegroundColor Red
        exit 8
    }
    Write-Host ''
    Write-Host 'Чекпойнта F5 в поставке нет — открытая модель (рус) скачается на шаге 3b (~1,3 ГБ).' -ForegroundColor Cyan
} else {
    Write-Host 'Модель F5 на месте.'
}

# --- 2. Окружение ------------------------------------------------------------
# Комплектный Python Кары — embeddable: у него вырезан ensurepip, поэтому обычный
# `python -m venv` оставит окружение без pip. Тогда venv создаём с
# --without-pip и ставим pip через get-pip.py (свой или скачанный).
function Test-EmbeddablePython {
    param([string]$Path)
    $dir = Split-Path -Parent $Path
    return (Test-Path -LiteralPath (Join-Path $dir 'python312._pth'))
}

function Install-Pip {
    param([string]$VenvPython)
    $getPip = Join-Path $Dir 'get-pip.py'
    if (-not (Test-Path -LiteralPath $getPip)) {
        $near = Join-Path (Split-Path -Parent $python) 'get-pip.py'
        if (Test-Path -LiteralPath $near) { $getPip = $near }
    }
    if (-not (Test-Path -LiteralPath $getPip)) {
        Write-Host 'Скачиваю get-pip.py (у embeddable Python нет ensurepip)…'
        try {
            Invoke-WebRequest -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile $getPip -UseBasicParsing
        } catch {
            Write-Host 'НЕ УДАЛОСЬ скачать get-pip.py — проверьте интернет.' -ForegroundColor Red
            exit 3
        }
    }
    & $VenvPython $getPip --no-warn-script-location
    if ($LASTEXITCODE -ne 0) { Write-Host 'НЕ УДАЛОСЬ поставить pip.' -ForegroundColor Red; exit 3 }
}

function Invoke-Pip {
    <# Ставит пакеты: через uv (быстро и без pip в окружении), иначе — pip. #>
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Packages)
    if ($script:Uv) {
        & $script:Uv pip install --python $script:VoicePython @Packages
    } else {
        & $script:VoicePython -m pip install @Packages
    }
    return $LASTEXITCODE
}

if (-not (Test-Path -LiteralPath $script:VoicePython)) {
    Write-Host 'Создаю отдельное окружение (venv)…'
    if ($script:Uv) {
        # Главный путь: uv сам скачает нужный CPython 3.12 и поставит pip в
        # окружение. Машине НЕ нужен свой Python — это и есть «из коробки».
        & $script:Uv venv --python 3.12 --seed $script:VoiceVenv
        if ($LASTEXITCODE -ne 0) {
            Write-Host 'uv не смог создать окружение.' -ForegroundColor Red
            exit 3
        }
    } elseif (Test-EmbeddablePython -Path $python) {
        Write-Host 'Python Кары — embeddable: venv без pip, затем get-pip.py…'
        & $python -m venv --without-pip $script:VoiceVenv
        if ($LASTEXITCODE -eq 0) {
            Install-Pip -VenvPython $script:VoicePython
        } else {
            # У embeddable-сборки Python модуля venv нет вовсе (проверено
            # 02.12.2026) — поэтому в поставку Кары идёт uv.
            Write-Host 'У комплектного Python нет модуля venv.' -ForegroundColor Red
            Write-Host 'Нужен uv из поставки Кары или свой Python 3.12:'
            Write-Host '  .\install.ps1 -UvPath "C:\...\Programs\Kara\tools\uv.exe"'
            exit 3
        }
    } else {
        & $python -m venv $script:VoiceVenv
    }
    if (-not (Test-Path -LiteralPath $script:VoicePython)) {
        Write-Host 'НЕ УДАЛОСЬ создать venv.' -ForegroundColor Red
        Write-Host 'Укажите свой Python 3.12: .\install.ps1 -Python "C:\...\python.exe"'
        exit 3
    }
} else {
    Write-Host 'Окружение уже есть, обновляю зависимости.'
}
if (-not $script:Uv) {
    & $script:VoicePython -m pip install --upgrade pip --quiet
}

# --- 3. torch: CUDA или процессор -------------------------------------------
# ВАЖНО: torch ставим первым. Если поставить coqui-tts/обычный PyPI первым, pip
# может подменить CUDA-сборку на CPU-сборку (так и было в эксперименте) — тогда
# голос будет считаться на процессоре в 10 раз медленнее.
#
# Видеокарту проверяем ДО скачивания (жалоба владельца 02.12.2026: «из коробки»):
# на машине без NVIDIA CUDA-сборка — это 2,5 ГБ впустую. Тогда ставим сборку для
# процессора (в разы меньше) и честно предупреждаем, что клон будет медленным.
function Test-NvidiaGpu {
    <# Имя видеокарты NVIDIA или пусто. Сначала nvidia-smi, потом список устройств. #>
    try {
        $out = & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ("$($out | Select-Object -First 1)").Trim() }
    } catch { }
    try {
        $card = Get-CimInstance Win32_VideoController -ErrorAction Stop |
            Where-Object { $_.Name -like '*NVIDIA*' } | Select-Object -First 1
        if ($card) { return $card.Name }
    } catch { }
    return ''
}

$gpu = ''
$useCuda = $false
if ($Torch -eq 'cuda') {
    $useCuda = $true
    $gpu = 'задано параметром -Torch cuda'
} elseif ($Torch -eq 'cpu') {
    Write-Host 'Сборка без CUDA: задано параметром -Torch cpu.' -ForegroundColor Yellow
} else {
    $gpu = Test-NvidiaGpu
    $useCuda = [bool]$gpu
}
if ($useCuda) {
    Write-Host ("Видеокарта NVIDIA: " + $gpu) -ForegroundColor Green
} else {
    Write-Host 'Видеокарта NVIDIA не найдена — ставлю сборку torch для процессора.' -ForegroundColor Yellow
    Write-Host 'Локальный голос заработает, но будет медленным (речь считается в разы дольше).' -ForegroundColor Yellow
    Write-Host 'Облачный голос и встроенный голос Windows работают как обычно.' -ForegroundColor Yellow
}

$torchIndex = if ($useCuda) { 'https://download.pytorch.org/whl/cu126' } else { '' }
$torchSize = if ($useCuda) { '~2,5 ГБ — это долго' } else { '~200 МБ' }
Write-Host ''
Write-Host ("Ставлю torch ({0}, {1})…" -f $(if ($useCuda) { 'CUDA cu126' } else { 'процессор' }), $torchSize) -ForegroundColor Cyan
$torchArgs = @('torch==2.9.1', 'torchaudio==2.9.1')
if ($torchIndex) { $torchArgs += @('--index-url', $torchIndex) }
$code = Invoke-Pip @torchArgs
if ($code -ne 0) { Write-Host 'НЕ УДАЛОСЬ поставить torch.' -ForegroundColor Red; exit 4 }

Write-Host 'Ставлю coqui-tts (общие зависимости), F5-TTS и звуковые библиотеки…' -ForegroundColor Cyan
$code = Invoke-Pip coqui-tts==0.28.0 soundfile==0.14.0 "numpy<3"
if ($code -eq 0) {
    # f5-tts может подменить сборку torch — после него ставим нужную снова
    $code = Invoke-Pip f5-tts==1.1.22
    if ($code -eq 0) { $code = Invoke-Pip ruaccent }
    if ($code -eq 0) {
        $again = @('--force-reinstall', 'torch==2.9.1', 'torchaudio==2.9.1')
        if ($torchIndex) { $again += @('--index-url', $torchIndex) }
        $code = Invoke-Pip @again
    }
}
if ($code -ne 0) { Write-Host 'НЕ УДАЛОСЬ поставить зависимости голоса.' -ForegroundColor Red; exit 5 }

# --- 3b. Чекпойнт F5: свой или открытая база ---------------------------------
# Сюда доходим, когда окружение (f5-tts с huggingface_hub) уже стоит.
# Свой файнтюн (model_1800_ema.pt) кладёт установщик Кары; публичному
# пользователю качаем ОТКРЫТУЮ базу Misha24-10/F5-TTS_RUSSIAN (CC-BY-NC 4.0).
# Скачиваем под именем model_1800_ema.pt, чтобы не трогать config.json.
$ckptDownloaded = $false
if (-not (Test-Path -LiteralPath $checkpoint)) {
    Write-Host ''
    Write-Host 'Скачиваю открытую модель F5 (рус): Misha24-10/F5-TTS_RUSSIAN, ~1,3 ГБ…' -ForegroundColor Cyan
    $hubCode = @'
import sys
from pathlib import Path
from huggingface_hub import hf_hub_download
base = Path(sys.argv[1])
src = hf_hub_download(repo_id="Misha24-10/F5-TTS_RUSSIAN",
                      filename="F5TTS_v1_Base/model_240000_inference.safetensors")
print(src)
'@
    $hubPy = Join-Path $env:TEMP ('kara_f5_hub_{0}.py' -f $PID)
    Set-Content -LiteralPath $hubPy -Value $hubCode -Encoding UTF8
    try {
        $downloaded = & $script:VoicePython $hubPy $Dir
        if ($LASTEXITCODE -ne 0 -or -not $downloaded) { throw 'hf_hub_download не отдал файл' }
        Copy-Item -LiteralPath ("$downloaded".Trim()) -Destination $checkpoint -Force
        $ckptDownloaded = $true
        Write-Host 'Открытая модель F5 скачана.' -ForegroundColor Green
        Write-Host 'Это общий русский голос — тембра владельца в нём нет. Свой эталон (шаг 6) даст похожее звучание.' -ForegroundColor Yellow
    } catch {
        Write-Host "Модель F5 не скачалась: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "Проверьте интернет и повторите: .\install.ps1" -ForegroundColor Red
        Write-Host "Или положите готовый чекпойнт в $checkpoint" -ForegroundColor Red
        Remove-Item -LiteralPath $hubPy -Force -ErrorAction SilentlyContinue
        exit 8
    }
    Remove-Item -LiteralPath $hubPy -Force -ErrorAction SilentlyContinue
}

# --- 4. Проверка, что CUDA реально работает ---------------------------------
Write-Host ''
Write-Host 'Проверяю видеокарту…'
$cuda = & $script:VoicePython -c "import torch; print('1' if torch.cuda.is_available() else '0'); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')" 2>&1
$lines = @($cuda | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
if ($lines[0] -ne '1') {
    if ($useCuda) {
        Write-Host 'ВНИМАНИЕ: torch НЕ видит CUDA — голос будет считаться на процессоре.' -ForegroundColor Yellow
        Write-Host 'Это работает, но медленно (20 с речи ~1-2 минуты).' -ForegroundColor Yellow
    } else {
        # Так и задумано: видеокарты NVIDIA нет, сборка для процессора.
        Write-Host 'Голос будет считаться на процессоре — медленнее, но работает.' -ForegroundColor Yellow
    }
} else {
    Write-Host ("Видеокарта: " + $lines[1]) -ForegroundColor Green
}

# --- 5. Токен ----------------------------------------------------------------
if (-not (Test-Path -LiteralPath $script:VoiceTokenFile)) {
    $token = -join ((1..64) | ForEach-Object { '{0:x}' -f (Get-Random -Max 16) })
    Set-Content -LiteralPath $script:VoiceTokenFile -Value $token -Encoding utf8 -NoNewline
    Write-Host 'Токен службы создан (файл token.txt).'
} else {
    Write-Host 'Токен службы уже есть.'
}

# --- 6. Эталон голоса --------------------------------------------------------
$refTarget = Join-Path $Dir 'voice\reference.wav'
if ($Reference) {
    if (-not (Test-Path -LiteralPath $Reference)) {
        Write-Host "НЕТ файла эталона: $Reference" -ForegroundColor Red; exit 6
    }
    Copy-Item -LiteralPath $Reference -Destination $refTarget -Force
    # Текст эталона нужен модели: ищем .txt с тем же именем рядом.
    $refText = [IO.Path]::ChangeExtension($Reference, '.txt')
    if (Test-Path -LiteralPath $refText) {
        Copy-Item -LiteralPath $refText -Destination (Join-Path $Dir 'voice\reference.txt') -Force
        Write-Host "Эталон голоса взят из $Reference (текст: $refText)"
    } else {
        Write-Host "Эталон голоса взят из $Reference"
        Write-Host "Текст эталона не найден ($refText) — F5 читает то, что в voice\reference.txt."
    }
} elseif (Test-Path -LiteralPath $refTarget) {
    Write-Host 'Эталон голоса уже на месте.'
} else {
    Write-Host 'НЕТ эталона голоса (voice\reference.wav).' -ForegroundColor Red
    Write-Host 'Запишите 4-12 секунд своей речи в wav и укажите: .\install.ps1 -Reference "C:\путь\голос.wav"' -ForegroundColor Yellow
    Write-Host 'Рядом положите такой же .txt с тем, что сказано в записи (модель подражает по нему).' -ForegroundColor Yellow
    exit 6
}

# --- 7. Пробный синтез -------------------------------------------------------
Write-Host ''
Write-Host 'Пробный синтез (загрузка модели ~15 с)…' -ForegroundColor Cyan
& $script:VoicePython (Join-Path $Dir 'server.py') --selftest
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Пробный синтез не удался — смотрите logs\service.log.' -ForegroundColor Red
    exit 7
}

# --- 8. Итог -----------------------------------------------------------------
$size = (Get-ChildItem -LiteralPath $Dir -Recurse -File -ErrorAction SilentlyContinue |
    Measure-Object Length -Sum).Sum
Write-Host ''
Write-Host '=== ГОТОВО ===' -ForegroundColor Green
Write-Host ('Занято на диске: {0:N1} ГБ' -f ($size / 1GB))
if ($ckptDownloaded) {
    Write-Host 'Голос: открытая русская модель F5 (общий тембр). Положите свой эталон голоса (шаг 6) — звучание станет вашим.'
} else {
    Write-Host 'Модель F5 (дообученный клон) уже на месте — её кладёт установщик Кары.'
}
Write-Host 'Дальше:  .\start.ps1   (запуск службы)'
Write-Host '         .\status.ps1  (состояние и скорость)'
Write-Host '         .\stop.ps1    (остановка)'
Write-Host ''
Write-Host 'Лицензии моделей и эталонов — в README.md.'

