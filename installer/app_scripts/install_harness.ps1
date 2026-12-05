# Ставит скрытое окружение Harness: портативный Node и пакет @deepseek-ai/dsh.
#
# Зачем именно так: Harness — отдельное приложение на Node. Вкладывать его файлы в
# установщик Кары нельзя (это чужой продукт), а скачать из официальных источников на
# машину пользователя — обычная практика. Node ставим ПОРТАТИВНО в папку Кары: без
# прав администратора, без записи в системный PATH, удаляется вместе с Карой.
#
# Ничего секретного здесь не сохраняется: ключ Кары подставляет сама Кара переменной
# окружения дочернего процесса, а конфигурацию (маршрут шлюза, модель, MCP-сервер)
# она генерирует сама при первом обращении.
#
# Установка Кары НЕ должна падать из-за этой задачи: не вышло — пишем причину в файл
# состояния и выходим с кодом 0, офис продолжит работать своими инструментами.

param(
    [string]$InstallDir = '',
    [string]$DataDir = '',
    # Прибитая версия: на чужих машинах движок не должен уезжать вперёд сам.
    [string]$Version = '0.2.0-rc.2',
    [string]$NodeVersion = 'v24.21.0'
)

$ErrorActionPreference = 'Continue'

if (-not $InstallDir) {
    $InstallDir = Join-Path $env:LOCALAPPDATA 'Programs\Kara'
}
if (-not $DataDir) {
    $DataDir = Join-Path $env:LOCALAPPDATA 'Kara'
}
$Target = Join-Path $InstallDir 'harness'
$StatusFile = Join-Path $DataDir 'harness-status.json'

function Write-KaraHarnessStatus([bool]$Ok, [string]$Message, [string]$Where = '') {
    $body = [ordered]@{
        ok      = $Ok
        message = $Message
        version = $Version
        path    = $Where
        at      = (Get-Date).ToString('s')
    }
    try {
        if (-not (Test-Path -LiteralPath $DataDir)) {
            New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
        }
        [IO.File]::WriteAllText($StatusFile, ($body | ConvertTo-Json -Depth 3),
            [Text.UTF8Encoding]::new($false))
    } catch { }
}

function Find-KaraDsh {
    $direct = Join-Path $Target 'dsh.cmd'
    if (Test-Path -LiteralPath $direct) { return $direct }
    $found = Get-ChildItem -LiteralPath $Target -Recurse -Filter 'dsh.cmd' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($found) { return $found.FullName }
    $onPath = Get-Command 'dsh' -ErrorAction SilentlyContinue
    if ($onPath) { return $onPath.Source }
    return ''
}

Write-Host 'Harness: проверяю, есть ли уже движок...'
$dsh = Find-KaraDsh
if ($dsh) {
    $ver = (& $dsh --version 2>&1 | Select-Object -First 1)
    Write-Host "Harness: движок уже есть: $dsh ($ver)"
    Write-KaraHarnessStatus $true "движок уже был установлен" $dsh
    exit 0
}

# --- Node портативно -------------------------------------------------------
$NodeHome = ''
$existing = Get-ChildItem -LiteralPath $Target -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -like 'node-*' } | Select-Object -First 1
if ($existing) {
    $NodeHome = $existing.FullName
}
if (-not $NodeHome -or -not (Test-Path (Join-Path $NodeHome 'node.exe'))) {
    $url = "https://nodejs.org/dist/$NodeVersion/node-$NodeVersion-win-x64.zip"
    $zip = Join-Path $env:TEMP "kara-node-$NodeVersion.zip"
    Write-Host "Harness: качаю Node ($NodeVersion) с $url"
    try {
        if (-not (Test-Path -LiteralPath $Target)) {
            New-Item -ItemType Directory -Force -Path $Target | Out-Null
        }
        # -TimeoutSec обязателен: установщик ЖДЁТ эту задачу, и без потолка на
        # медленной сети визард висел бы неопределённо долго (аудит 05.12.2026).
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -TimeoutSec 600
        Expand-Archive -LiteralPath $zip -DestinationPath $Target -Force
    } catch {
        Write-Host "Harness: Node скачать не удалось: $($_.Exception.Message)" -ForegroundColor Yellow
        Write-KaraHarnessStatus $false ("не удалось скачать Node: " + $_.Exception.Message)
        exit 0
    } finally {
        if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue }
    }
    $existing = Get-ChildItem -LiteralPath $Target -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like 'node-*' } | Select-Object -First 1
    if ($existing) { $NodeHome = $existing.FullName }
}
if (-not $NodeHome -or -not (Test-Path (Join-Path $NodeHome 'node.exe'))) {
    Write-Host 'Harness: Node не распаковался' -ForegroundColor Yellow
    Write-KaraHarnessStatus $false 'Node не распаковался'
    exit 0
}
Write-Host "Harness: Node готов: $NodeHome"

# --- пакет Harness ---------------------------------------------------------
# npm.cmd внутри себя зовёт node — портативный Node обязан быть в PATH, иначе
# на чистой машине пакет не поставится (это ловится проверкой на отдельной папке).
$env:PATH = $NodeHome + ";" + $env:PATH
$npm = Join-Path $NodeHome 'npm.cmd'
if (-not (Test-Path -LiteralPath $npm)) {
    Write-KaraHarnessStatus $false 'в архиве Node нет npm.cmd'
    Write-Host 'Harness: в архиве Node нет npm.cmd' -ForegroundColor Yellow
    exit 0
}
Write-Host "Harness: ставлю @deepseek-ai/dsh@$Version (это может занять пару минут)"
# npm 11+ запрещает скрипты установки пакетов, а node-pty без них не собирается
# (поймано репетицией на чистой папке 04.12.2026). Разрешаем ровно нужные пакеты.
$allow = '@deepseek-ai/dsh-subprocess-local,koffi,node-pty,@google/genai,protobufjs'
& $npm install --global --prefix $Target "@deepseek-ai/dsh@$Version" --no-audit --no-fund
    "--allow-scripts=$allow" 2>&1 |
    Select-Object -Last 5 | ForEach-Object { Write-Host "  $_" }

$dsh = Find-KaraDsh
if (-not $dsh) {
    Write-Host 'Harness: пакет не установился' -ForegroundColor Yellow
    Write-KaraHarnessStatus $false 'пакет @deepseek-ai/dsh не установился'
    exit 0
}
$ver = (& $dsh --version 2>&1 | Select-Object -First 1)
# Смотрим на ОТВЕТ, а не на код возврата: dsh печатает версию и с кодом 1
# (поймано репетицией 04.12.2026 — задача объявляла рабочий движок нерабочим).
if (-not $ver -or ($ver -notmatch "[0-9]")) {
    Write-Host "Harness: движок не отвечает: $ver" -ForegroundColor Yellow
    Write-KaraHarnessStatus $false ("движок не отвечает: " + $ver) $dsh
    exit 0
}
Write-Host "Harness: готов, версия $ver" -ForegroundColor Green
Write-Host "Harness: портативный Node: $NodeHome"
Write-KaraHarnessStatus $true "движок установлен и отвечает: $ver" $dsh
exit 0