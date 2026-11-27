$ErrorActionPreference = 'SilentlyContinue'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$root = Split-Path -Parent $PSScriptRoot
# Порт берём из окружения, как установленный лаунчер: с жёстким 9876 при
# нестандартном порте скрипт ждал бы впустую и рапортовал успех без проверки.
$bridgePort = if ($env:KARA_BRIDGE_PORT) { [int]$env:KARA_BRIDGE_PORT } elseif ($env:BRIDGE_PORT) { [int]$env:BRIDGE_PORT } else { 9876 }

& (Join-Path $PSScriptRoot 'stop_kara.ps1')
foreach ($i in 1..50) {
  if (-not (Get-NetTCPConnection -LocalPort $bridgePort -State Listen -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 200
}

Start-Process -FilePath (Join-Path $root '.venv\Scripts\python.exe') `
  -ArgumentList '-u', '-m', 'core.main' -WorkingDirectory $root -WindowStyle Hidden `
  -RedirectStandardOutput (Join-Path $root 'core.log') `
  -RedirectStandardError (Join-Path $root 'core.err.log')

$up = $false
foreach ($i in 1..150) {
  if (Get-NetTCPConnection -LocalPort $bridgePort -State Listen -ErrorAction SilentlyContinue) { $up = $true; break }
  Start-Sleep -Milliseconds 200
}
# Честный итог: раньше печаталось «core up» всегда, даже когда ядро не встало.
if ($up) { Write-Output ("core up (порт {0})" -f $bridgePort) } else { Write-Output ("core НЕ поднялось (порт {0}) — смотри core.err.log" -f $bridgePort); exit 1 }
