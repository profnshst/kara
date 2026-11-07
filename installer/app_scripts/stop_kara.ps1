# Остановка Kara (установленная копия).
#
# Сторож в поставке — это pythonw.exe: -u <root>\scripts\watchdog_core.py
# --root <root> ... (переписан с PowerShell на Python в 1.7.2+). Старые сборки
# держали powershell-сторож watchdog_core.ps1, поэтому поддерживаем оба вида.
# Раньше здесь гасился только ps1-вариант, и python-сторож переживал остановку:
# «Выход» оставлял живой процесс, на следующем старте их могло стать два.
# Дефект найден на репетиции «новой машины» (task-39, исправление — task-40).
$ErrorActionPreference = 'SilentlyContinue'
$root = (Split-Path -Parent $PSScriptRoot).ToLowerInvariant()

# Процессы Кары, относящиеся ИМЕННО к этому дереву установки: чужую копию
# (второй стенд, соседняя версия) не трогаем.
function Get-KaraProcesses {
  Get-CimInstance Win32_Process -Filter "Name='Kara.exe' OR Name='pythonw.exe' OR Name='python.exe' OR Name='powershell.exe' OR Name='pwsh.exe'" |
    Where-Object {
      $cmd = "$($_.CommandLine)".ToLowerInvariant()
      $exe = "$($_.ExecutablePath)".ToLowerInvariant()
      $ours = $cmd.Contains($root) -or $exe.StartsWith($root)
      $ours -and (
        $cmd.Contains('watchdog_core') -or
        $cmd -match 'core\.main|core[\\/]main\.py' -or
        $exe.EndsWith('\preview\kara.exe')
      )
    }
}

# Понятная строка в лог: молчаливое «остановлено» при живом стороже — то, из-за
# чего дефект долго не замечали. Командные строки не пишем: в них бывает
# одноразовый токен моста, ему в логе не место.
function Write-StopProblem([string]$message) {
  Write-Warning $message
  $data = if ($env:KARA_DATA_DIR) { $env:KARA_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'Kara' }
  $dir = Join-Path $data 'logs'
  try {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    Add-Content -LiteralPath (Join-Path $dir 'watchdog.err.log') -Value "$stamp stop_kara.ps1: $message" -Encoding UTF8
  } catch { }
}

# 1. Сторож — первым: иначе он поднимет ядро заново, пока мы его останавливаем.
Get-KaraProcesses |
  Where-Object { "$($_.CommandLine)".ToLowerInvariant().Contains('watchdog_core') } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Milliseconds 400

# 2. Ядро и окно.
Get-KaraProcesses | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Milliseconds 600

# 3. Контроль с одной повторной попыткой: процесс мог быть в момент завершения.
$left = @(Get-KaraProcesses)
if ($left.Count -gt 0) {
  $left | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
  Start-Sleep -Milliseconds 600
  $left = @(Get-KaraProcesses)
}
if ($left.Count -gt 0) {
  $names = ($left | ForEach-Object { "$($_.Name) (PID $($_.ProcessId))" }) -join ', '
  Write-StopProblem "не удалось остановить процессы Кары: $names — останови их вручную"
}
