# Сторож ядра: если ядро (pythonw.exe -m core.main) умерло, а окно ещё живо,
# поднимает его заново. Нужен потому, что крах в C-библиотеке (например, в
# звуковом стеке PortAudio) убивает процесс целиком: окно остаётся на экране,
# но Кара не отвечает.
#
# Запускается из start_kara.ps1 скрыто. Завершается, когда закрылось окно
# (пользователь вышел) или когда исчерпан лимит перезапусков.
#
# ВАЖНО: без переносов строк через обратный апостроф — скрипт запускается
# powershell.exe 5.1, а он ломается на таких переносах в файлах с LF.
param(
  [Parameter(Mandatory = $true)][string]$Root,
  [string]$Token = '',
  [int]$MaxRestarts = 5,
  [int]$IntervalSeconds = 5
)
$ErrorActionPreference = 'SilentlyContinue'
$logDir = Join-Path $env:LOCALAPPDATA 'Kara\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'watchdog.log'
$coreOut = Join-Path $logDir 'stdout.log'
$coreErr = Join-Path $logDir 'stderr.log'

function Write-Log([string]$message) {
  "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $message" | Add-Content -LiteralPath $log -Encoding UTF8
}

$rootlc = $Root.ToLowerInvariant()
$restarts = 0
Write-Log "сторож запущен (root=$Root, токен есть: $([bool]$Token))"

while ($true) {
  Start-Sleep -Seconds $IntervalSeconds

  $window = Get-Process -Name 'Kara' -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.ToLowerInvariant().StartsWith($rootlc) }
  if (-not $window) {
    Write-Log 'окно закрыто — сторож завершает работу'
    break
  }

  $core = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" | Where-Object { $_.CommandLine -and ($_.CommandLine.ToLowerInvariant().Contains($rootlc)) -and ($_.CommandLine -match 'core\.main|core[\\/]main\.py') }
  if ($core) { continue }

  if ($restarts -ge $MaxRestarts) {
    Write-Log "ядро не поднимается после $MaxRestarts попыток — сторож останавливается"
    break
  }
  $restarts++
  Write-Log "ядро не найдено — перезапускаю (попытка $restarts из $MaxRestarts)"

  if ($Token) { $env:KARA_BRIDGE_TOKEN = $Token }
  $pyw = Join-Path $Root 'python\pythonw.exe'
  if (-not (Test-Path -LiteralPath $pyw)) { $pyw = Join-Path $Root 'python\python.exe' }
  Start-Process -FilePath $pyw -ArgumentList '-u', '-m', 'core.main' -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput $coreOut -RedirectStandardError $coreErr
  Start-Sleep -Seconds 10
}
