# Запуск Kara из установленной копии.
# Все пути считаются от расположения скрипта: {app}\scripts\start_kara.ps1
$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$rootlc = $root.ToLowerInvariant()
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
# Tcl/Tk ищет свои библиотеки рядом с интерпретатором: указываем явно, иначе
# диалоги «Настройка…» и «API-ключ…» не смогут создать окно.
$tclDir = Join-Path $root 'python\tcl\tcl8.6'
$tkDir = Join-Path $root 'python\tcl\tk8.6'
if (Test-Path -LiteralPath $tclDir) { $env:TCL_LIBRARY = $tclDir }
if (Test-Path -LiteralPath $tkDir) { $env:TK_LIBRARY = $tkDir }

# Логи ядра: stderr обязательно в файл, иначе трейсбек Python (у pythonw нет
# консоли) теряется, и падение выглядит как «Кара просто пропала».
$logDir = Join-Path $env:LOCALAPPDATA 'Kara\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

& (Join-Path $PSScriptRoot 'stop_kara.ps1')
foreach ($i in 1..50) {
  if (-not (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 200
}

# Одноразовый токен моста: ядро и окно получают его через окружение.
if (-not $env:KARA_BRIDGE_TOKEN) {
  $env:KARA_BRIDGE_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
}

$pyw = Join-Path $root 'python\pythonw.exe'
if (-not (Test-Path -LiteralPath $pyw)) { $pyw = Join-Path $root 'python\python.exe' }
$exe = Join-Path $root 'preview\Kara.exe'

Start-Process -FilePath $pyw -ArgumentList '-u', '-m', 'core.main' -WorkingDirectory $root -WindowStyle Hidden `
  -RedirectStandardOutput (Join-Path $logDir 'stdout.log') `
  -RedirectStandardError (Join-Path $logDir 'stderr.log')
foreach ($i in 1..50) {
  if (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue) { break }
  Start-Sleep -Milliseconds 200
}
Start-Sleep -Seconds 2
if (Test-Path -LiteralPath $exe) { Start-Process -FilePath $exe -WorkingDirectory (Split-Path -Parent $exe) }

# Сторож: если ядро упадёт (нативный крах в C-библиотеке), оно поднимется само,
# а не оставит окно без ответов. Завершается вместе с окном.
Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -ArgumentList @(
  '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
  '-File', (Join-Path $PSScriptRoot 'watchdog_core.ps1'),
  '-Root', $root, '-Token', $env:KARA_BRIDGE_TOKEN
)
