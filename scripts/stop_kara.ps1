# Остановка ядра и окна Kara (дерево разработки).
$ErrorActionPreference = 'SilentlyContinue'
$root = (Split-Path -Parent $PSScriptRoot).ToLowerInvariant()

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
  Where-Object { $_.CommandLine -and ($_.CommandLine.ToLowerInvariant().Contains($root)) -and ($_.CommandLine -match 'core\.main|core[\\/]main\.py') } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

Get-Process -Name 'godot' -ErrorAction SilentlyContinue |
  Where-Object { $_.Path -and ($_.Path.ToLowerInvariant().StartsWith($root.ToLowerInvariant())) } |
  Stop-Process -Force

Write-Output 'Kara остановлена'
