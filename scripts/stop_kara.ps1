# Остановка ядра, окна и сторожа Kara в дереве разработки (F:\Кара).
#
# Тот же дефект, что был в поставке (task-40): скрипт гасил только pythonw с
# core.main, а сторож — отдельный процесс (`…\scripts\watchdog_core.py`, в
# старых сборках watchdog_core.ps1). Он поднимал ядро заново прямо во время
# сборки/рестарта, поэтому сторожа приходилось гасить руками. Теперь сторож
# гасится первым, а после остановки идёт контроль: если что-то осталось живо —
# понятная строка в лог.
#
# Этот скрипт зовут build.ps1, core_restart.ps1 и acceptance_live.ps1.
#
# Себя и вызывающего не гасим НИКОГДА: в командной строке вызывающего есть наш
# корень (а иногда и слова вроде core.main), поэтому отбор «всё, что под корнем»
# убивал сам вызов — сборка обрывалась с кодом -1 сразу после шага «подготовка».
param(
  #: PID вызывающего (передаёт build.ps1): его и его предков не трогаем.
  [int]$CallerPid = 0
)
$ErrorActionPreference = 'SilentlyContinue'
$root = (Split-Path -Parent $PSScriptRoot).ToLowerInvariant()

# Кого гасить нельзя: себя, всех своих предков и того, кто нас позвал.
function Get-ProtectedPids {
  $protected = @{}
  $current = [int]$PID
  while ($current -gt 0 -and -not $protected.ContainsKey($current)) {
    $protected[$current] = $true
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$current" -ErrorAction SilentlyContinue
    if (-not $parent) { break }
    $current = [int]$parent.ParentProcessId
  }
  if ($CallerPid -gt 0) { $protected[[int]$CallerPid] = $true }
  return $protected
}

# Процессы Кары, относящиеся ИМЕННО к дереву разработки: чужие копии
# (установленная Кара, второй стенд) не трогаем — у них свой корень.
function Get-KaraProcesses {
  $guard = Get-ProtectedPids
  Get-CimInstance Win32_Process -Filter "Name='Kara.exe' OR Name='godot.exe' OR Name='godot_console.exe' OR Name='pythonw.exe' OR Name='python.exe' OR Name='powershell.exe' OR Name='pwsh.exe'" |
    Where-Object {
      $cmd = "$($_.CommandLine)".ToLowerInvariant()
      $exe = "$($_.ExecutablePath)".ToLowerInvariant()
      # Себя/предков и любой процесс, который сам запускает этот скрипт, — мимо.
      $own = $guard.ContainsKey([int]$_.ProcessId) -or $cmd.Contains('stop_kara.ps1')
      if ($own) {
        $false
      } else {
        $ours = $cmd.Contains($root) -or $exe.StartsWith($root)
        $ours -and (
          $cmd.Contains('watchdog_core') -or
          $cmd -match 'core\.main|core[\\/]main\.py' -or
          $cmd.Contains('godot') -or
          $exe.EndsWith('\preview\kara.exe')
        )
      }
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
    Add-Content -LiteralPath (Join-Path $dir 'watchdog.err.log') -Value "$stamp stop_kara.ps1 (dev): $message" -Encoding UTF8
  } catch { }
}

# 1. Сторож — первым: иначе он поднимет ядро заново, пока мы его останавливаем.
Get-KaraProcesses |
  Where-Object { "$($_.CommandLine)".ToLowerInvariant().Contains('watchdog_core') } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Milliseconds 400

# 2. Ядро, окно и Godot дерева разработки.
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
} else {
  Write-Output 'Kara остановлена'
}

# 4. Служба локального голоса — ОТДЕЛЬНЫЙ процесс со своим кодом.
# Обновление копирует новые server.py/normalize.py в компонент, но работающая
# служба держит старый код в памяти: правки вступают в силу только после
# перезапуска (так 03.12.2026 исправление числительных не доехало до владельца).
# Гасим её здесь; следующий запуск Кары поднимет службу с новым кодом.
$voiceStop = Join-Path $env:LOCALAPPDATA 'Kara\voice-local\stop.ps1'
if (Test-Path -LiteralPath $voiceStop) {
  try {
    & pwsh -NoProfile -ExecutionPolicy Bypass -File $voiceStop *> $null
    Write-Output 'Служба локального голоса остановлена (код обновится при следующем запуске)'
  } catch {
    Write-Warning "Службу локального голоса остановить не удалось: $($_.Exception.Message)"
  }
}
