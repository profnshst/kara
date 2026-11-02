# Запуск Kara в дереве разработки (F:\Кара).
# Пути считаются от расположения скрипта — проект переносим.
$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'

& (Join-Path $PSScriptRoot 'stop_kara.ps1')
foreach ($i in 1..50) {
  if (-not (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 200
}

# Одноразовый токен моста: ядро и окно получают его через окружение.
if (-not $env:KARA_BRIDGE_TOKEN) {
  $env:KARA_BRIDGE_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
}

$py = Join-Path $root '.venv\Scripts\python.exe'
$godot = (Get-Command godot -ErrorAction SilentlyContinue).Source
if (-not $godot) { $godot = 'D:\Tools\Godot\godot.exe' }

Start-Process -FilePath $py -ArgumentList '-u', '-m', 'core.main' `
  -WorkingDirectory $root -WindowStyle Hidden `
  -RedirectStandardOutput (Join-Path $root 'core.log') `
  -RedirectStandardError (Join-Path $root 'core.err.log')

foreach ($i in 1..150) {
  if (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue) { break }
  Start-Sleep -Milliseconds 200
}
Start-Sleep -Seconds 2
Start-Process -FilePath $godot -ArgumentList '--path', $root, 'res://preview/preview.tscn'
