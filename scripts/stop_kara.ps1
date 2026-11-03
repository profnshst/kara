# Остановка ядра и окна Kara (дерево разработки).
$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$rootlc = $root.ToLowerInvariant()

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
  Where-Object { $_.CommandLine -and ($_.CommandLine.ToLowerInvariant().Contains($rootlc)) -and ($_.CommandLine -match 'core\.main|core[\\/]main\.py') } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Godot в разработке стоит вне дерева проекта, поэтому ищем по командной строке
# (--path <корень>), а не по пути к исполняемому файлу.
Get-CimInstance Win32_Process -Filter "Name='godot.exe' OR Name='godot_console.exe'" |
  Where-Object { $_.CommandLine -and $_.CommandLine.ToLowerInvariant().Contains($rootlc) } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Собранное окно (установленная копия или локальный экспорт).
Get-Process -Name 'Kara' -ErrorAction SilentlyContinue |
  Where-Object { $_.Path -and ($_.Path.ToLowerInvariant().StartsWith($rootlc)) } |
  Stop-Process -Force

Write-Output 'Kara остановлена'
