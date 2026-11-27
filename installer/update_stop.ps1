# Гасит процессы установленной Кары и службы локального голоса перед обновлением
# поверх (зовёт kara.iss).
#
# Кара: убираем ТОЛЬКО то, что живёт в папке установки (-InstallDir) — стенд
# разработки и чужие копии не трогаем, у них свои корни.
# Голос: служба живёт в данных владельца (%LOCALAPPDATA%\Kara\voice-local) и к
# папке установки не относится. Раньше обновление её не трогало: файлы на диске
# заменялись, а работающий процесс продолжал жить старым кодом до выхода из
# системы. Гасим её и запоминаем факт запуска в voice.state рядом с данными —
# установщик поднимет её снова, уже новым кодом.
#
# Данные владельца (память, история, настройки, эталоны голоса) здесь не читаются
# и не меняются: voice.state — служебная метка рядом с autostart.state.
#
# Себя и всех своих предков не гасим никогда: вызывающий — установщик.
param(
  [string]$InstallDir = "",
  [string]$VoiceDir = ""
)
$ErrorActionPreference = 'SilentlyContinue'

# Установщик берёт путь из реестра, а там он с обратным слэшем на конце.
# В кавычках такой хвост Windows считает экранированием кавычки и обрезает
# путь, поэтому нормализуем: без хвостовых кавычек и обратных слэшей.
$InstallDir = $InstallDir.Trim().Trim('"')
if ($InstallDir.Length -gt 3) { $InstallDir = $InstallDir.TrimEnd('\') }
$root = $InstallDir.ToLowerInvariant()

if ([string]::IsNullOrWhiteSpace($VoiceDir)) {
  $VoiceDir = Join-Path $env:LOCALAPPDATA 'Kara\voice-local'
}
$VoiceDir = $VoiceDir.Trim().Trim('"')
if ($VoiceDir.Length -gt 3) { $VoiceDir = $VoiceDir.TrimEnd('\') }
$voiceRoot = $VoiceDir.ToLowerInvariant()
$voiceState = Join-Path (Split-Path -Parent $VoiceDir) 'voice.state'

function Get-ProtectedPids {
  $protected = @{}
  $current = [int]$PID
  while ($current -gt 0 -and -not $protected.ContainsKey($current)) {
    $protected[$current] = $true
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$current" -ErrorAction SilentlyContinue
    if (-not $parent) { break }
    $current = [int]$parent.ParentProcessId
  }
  return $protected
}

$list = 'pythonw.exe', 'python.exe', 'Kara.exe', 'godot.exe', 'godot_console.exe', 'pwsh.exe', 'powershell.exe', 'wscript.exe'
$filter = ($list | ForEach-Object { "Name='$_'" }) -join ' OR '
$guard = Get-ProtectedPids

# Свои процессы: по исполняемому файлу внутри папки или по командной строке с
# этой папкой. Для голоса дополнительно требуем server.py: так под фильтр не
# попадут посторонние python, случайно упомянувшие путь.
# Себя и предков пропускаем, чужие копии Кары не трогаем.
function Get-MatchingProcesses([string]$needle, [bool]$needsServerPy) {
  if ([string]::IsNullOrWhiteSpace($needle)) { return @() }
  Get-CimInstance Win32_Process -Filter $filter |
    Where-Object {
      if ($guard.ContainsKey([int]$_.ProcessId)) { return $false }
      $exe = "$($_.ExecutablePath)".ToLowerInvariant()
      $cmd = "$($_.CommandLine)".ToLowerInvariant()
      if ($exe.StartsWith($needle)) { return $true }
      if ($cmd.Contains($needle)) {
        if ($needsServerPy) { return $cmd.Contains('server.py') }
        return $cmd.Contains($needle + '\scripts\')
      }
      return $false
    }
}

function Stop-All([string]$needle, [bool]$needsServerPy) {
  $procs = @(Get-MatchingProcesses $needle $needsServerPy)
  foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force }
  if ($procs.Count -gt 0) { Start-Sleep -Milliseconds 700 }
  # Контроль с одной повторной попыткой: процесс мог доуходить в момент завершения.
  $left = @(Get-MatchingProcesses $needle $needsServerPy)
  foreach ($p in $left) { Stop-Process -Id $p.ProcessId -Force }
  if ($left.Count -gt 0) { Start-Sleep -Milliseconds 500 }
  return @(Get-MatchingProcesses $needle $needsServerPy)
}

# --- 1. Служба локального голоса (данные владельца) ---
$wasRunning = @(Get-MatchingProcesses $voiceRoot $true).Count -gt 0
$leftVoice = @(Stop-All $voiceRoot $true)
if ($wasRunning -and $leftVoice.Count -eq 0) {
  # Метка для установщика: поднять службу заново после копирования файлов.
  Set-Content -LiteralPath $voiceState -Value '1' -Encoding ASCII
} elseif ($leftVoice.Count -eq 0) {
  Remove-Item -LiteralPath $voiceState -Force -ErrorAction SilentlyContinue
}

# --- 2. Ядро и окно Кары (папка установки) ---
if ([string]::IsNullOrWhiteSpace($root) -or -not (Test-Path -LiteralPath $root)) { exit 0 }
$leftKara = @(Stop-All $root $false)
if ($leftKara.Count -gt 0) { exit 1 }
exit 0
