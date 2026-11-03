# Остановка Kara (установленная копия).
$ErrorActionPreference = 'SilentlyContinue'
$root = (Split-Path -Parent $PSScriptRoot).ToLowerInvariant()

# Сторож первым: иначе он поднимет ядро заново, пока мы его останавливаем.
Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" |
  Where-Object { $_.CommandLine -and ($_.CommandLine.ToLowerInvariant().Contains('watchdog_core.ps1')) -and ($_.CommandLine.ToLowerInvariant().Contains($root)) } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
  Where-Object { $_.CommandLine -and ($_.CommandLine.ToLowerInvariant().Contains($root)) -and ($_.CommandLine -match 'core\.main|core[\\/]main\.py') } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

Get-Process -Name 'Kara' -ErrorAction SilentlyContinue |
  Where-Object { $_.Path -and ($_.Path.ToLowerInvariant().StartsWith($root)) } |
  Stop-Process -Force
