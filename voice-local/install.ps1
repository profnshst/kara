# Установка локального голоса Кары (F5-TTS, клон голоса Светланы).
#
#   .\install.ps1                           обычная установка
#   .\install.ps1 -Python <путь>            свой Python 3.12
#   .\install.ps1 -BundledPython <путь>     комплектный Python Кары (запасной вариант)
#   .\install.ps1 -Reference <путь.wav>     свой эталон голоса
#
# Что делает: находит Python 3.12 (свой, из окружения, uv, `py -3.12`, PATH или
# комплектный Python Кары), создаёт отдельное окружение в папке компонента,
# ставит torch с CUDA (проверяет, что он ДЕЙСТВИТЕЛЬНО видит видеокарту), F5-TTS
# и модели, готовит токен службы и прогоняет пробный синтез.
#
# Повторная установка НЕ перезаписывает config.json и не трогает token.txt:
# настройки голоса и токен службы принадлежат владельцу.
param(
    [string]$Python = '',
    [string]$BundledPython = '',
    [string]$Reference = ''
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

$python = Find-Python -Hint $Python -Bundled $BundledPython
if (-not $python) {
    Write-Host 'НЕ НАЙДЕН Python 3.12.' -ForegroundColor Red
    Write-Host 'Поставьте Python 3.12 или укажите путь: .\install.ps1 -Python "C:\...\python.exe"'
    Write-Host 'Если ставит установщик Кары — сообщите ему путь комплектного Python:'
    Write-Host '  .\install.ps1 -BundledPython "C:\...\Programs\Kara\python\python.exe"'
    exit 2
}
$ver = & $python -c "import sys; print('%d.%d' % sys.version_info[:2])"
Write-Host "Python: $python (версия $ver)"
if ($ver -ne '3.12') {
    Write-Host "ВНИМАНИЕ: проверялось на 3.12, у вас $ver — может не установиться." -ForegroundColor Yellow
}

# --- 1a. Чекпойнт модели -----------------------------------------------------
# Без весов F5 компонент не заговорит; лучше сказать это ДО скачивания 10 ГБ.
$checkpoint = Join-Path $Dir 'models\f5-ru\model_1800_ema.pt'
if (-not (Test-Path -LiteralPath $checkpoint)) {
    Write-Host ''
    Write-Host 'НЕТ модели F5: models\f5-ru\model_1800_ema.pt' -ForegroundColor Red
    Write-Host 'Модель (1,3 ГБ) кладёт установщик Кары (installer\stage\VoiceLocal) или build.ps1.'
    Write-Host 'Без неё локальный голос не заговорит — XTTS больше не используется.'
    exit 8
}
Write-Host 'Модель F5 на месте.'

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

if (-not (Test-Path -LiteralPath $script:VoicePython)) {
    Write-Host 'Создаю отдельное окружение (venv)…'
    if (Test-EmbeddablePython -Path $python) {
        Write-Host 'Python Кары — embeddable: venv без pip, затем get-pip.py…'
        & $python -m venv --without-pip $script:VoiceVenv
        if ($LASTEXITCODE -eq 0) {
            Install-Pip -VenvPython $script:VoicePython
        } else {
            # У части embeddable-сборок модуля venv нет вовсе — сообщаем честно.
            Write-Host 'У комплектного Python нет модуля venv.' -ForegroundColor Red
            Write-Host 'Укажите свой Python 3.12: .\install.ps1 -Python "C:\...\python.exe"'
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
& $script:VoicePython -m pip install --upgrade pip --quiet

# --- 3. torch с CUDA ---------------------------------------------------------
# ВАЖНО: torch ставим первым и с индексом CUDA. Если поставить coqui-tts/обычный
# PyPI первым, pip может подменить CUDA-сборку на CPU-сборку (так и было в
# эксперименте) — тогда голос будет считаться на процессоре в 10 раз медленнее.
Write-Host ''
Write-Host 'Ставлю torch с CUDA (cu126, ~2,5 ГБ — это долго)…' -ForegroundColor Cyan
& $script:VoicePython -m pip install torch==2.9.1 torchaudio==2.9.1 --index-url https://download.pytorch.org/whl/cu126
if ($LASTEXITCODE -ne 0) { Write-Host 'НЕ УДАЛОСЬ поставить torch.' -ForegroundColor Red; exit 4 }

Write-Host 'Ставлю coqui-tts (общие зависимости), F5-TTS и звуковые библиотеки…' -ForegroundColor Cyan
& $script:VoicePython -m pip install coqui-tts==0.28.0 soundfile==0.14.0 "numpy<3"
if ($LASTEXITCODE -eq 0) {
    # f5-tts может подменить CUDA-сборку torch на CPU — после него ставим CUDA снова
    & $script:VoicePython -m pip install f5-tts==1.1.22
    & $script:VoicePython -m pip install ruaccent
    & $script:VoicePython -m pip install --force-reinstall torch==2.9.1 torchaudio==2.9.1 --index-url https://download.pytorch.org/whl/cu126
}
if ($LASTEXITCODE -ne 0) { Write-Host 'НЕ УДАЛОСЬ поставить зависимости голоса.' -ForegroundColor Red; exit 5 }

# --- 4. Проверка, что CUDA реально работает ---------------------------------
Write-Host ''
Write-Host 'Проверяю видеокарту…'
$cuda = & $script:VoicePython -c "import torch; print('1' if torch.cuda.is_available() else '0'); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')" 2>&1
$lines = @($cuda | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
if ($lines[0] -ne '1') {
    Write-Host 'ВНИМАНИЕ: torch НЕ видит CUDA — голос будет считаться на процессоре.' -ForegroundColor Yellow
    Write-Host 'Это работает, но медленно (20 с речи ~1-2 минуты).' -ForegroundColor Yellow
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
    Write-Host "Эталон голоса взят из $Reference"
} elseif (Test-Path -LiteralPath $refTarget) {
    Write-Host 'Эталон голоса уже на месте.'
} else {
    Write-Host 'НЕТ эталона голоса (voice\reference.wav).' -ForegroundColor Red
    Write-Host 'Укажите свой: .\install.ps1 -Reference "C:\путь\голос.wav"'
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
Write-Host 'Модель F5 уже на месте (её кладёт установщик Кары) — скачивать её не нужно.'
Write-Host 'Дальше:  .\start.ps1   (запуск службы)'
Write-Host '         .\status.ps1  (состояние и скорость)'
Write-Host '         .\stop.ps1    (остановка)'
Write-Host ''
Write-Host 'Лицензии моделей и эталонов — в README.md.'

