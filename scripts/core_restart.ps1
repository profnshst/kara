$ErrorActionPreference = 'SilentlyContinue'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$root = Split-Path -Parent $PSScriptRoot

& (Join-Path $PSScriptRoot 'stop_kara.ps1')
foreach ($i in 1..50) {
  if (-not (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 200
}

Start-Process -FilePath (Join-Path $root '.venv\Scripts\python.exe') `
  -ArgumentList '-u', '-m', 'core.main' -WorkingDirectory $root -WindowStyle Hidden `
  -RedirectStandardOutput (Join-Path $root 'core.log') `
  -RedirectStandardError (Join-Path $root 'core.err.log')

foreach ($i in 1..150) {
  if (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue) { break }
  Start-Sleep -Milliseconds 200
}
Write-Output 'core up'
