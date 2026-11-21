# Гасит процессы установленной Кары перед обновлением поверх (зовёт kara.iss).
#
# Убирает ТОЛЬКО то, что живёт в папке установки (-InstallDir): стенд
# разработки и чужие копии не трогаем — у них свои корни. Данные
# %LOCALAPPDATA%\Kara и ключ DPAPI здесь не читаются и не пишутся.
#
# Себя и всех своих предков не гасим никогда: вызывающий — установщик,
# его PowerShell пришёл из временной папки, но перестраховка дешевле.
param(
  [string]$InstallDir = ""
)
$ErrorActionPreference = 'SilentlyContinue'
if ([string]::IsNullOrWhiteSpace($InstallDir)) { exit 0 }
# Установщик берёт путь из реестра, а там он с обратным слэшем на конце.
# В кавычках такой хвост Windows считает экранированием кавычки и обрезает
# путь, поэтому нормализуем: без хвостовых кавычек и обратных слэшей.
$InstallDir = $InstallDir.Trim().Trim('"')
if ($InstallDir.Length -gt 3) {
    $InstallDir = $InstallDir.TrimEnd('\')
}
$root = $InstallDir.ToLowerInvariant()
if (-not (Test-Path -LiteralPath $root)) { exit 0 }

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

# Свой процесс: по исполняемому файлу (pythonw, Kara.exe из папки установки)
# или по командной строке с нашим лаунчером (wscript → start_kara.ps1).
function Get-InstalledKaraProcesses {
  Get-CimInstance Win32_Process -Filter $filter |
    Where-Object {
      if ($guard.ContainsKey([int]$_.ProcessId)) { return $false }
      $exe = "$($_.ExecutablePath)".ToLowerInvariant()
      $cmd = "$($_.CommandLine)".ToLowerInvariant()
      $exe.StartsWith($root) -or $cmd.Contains(($root + '\scripts\'))
    }
}

$procs = @(Get-InstalledKaraProcesses)
foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force }
Start-Sleep -Milliseconds 700

# Контроль с одной повторной попыткой: процесс мог доуходить в момент завершения.
$left = @(Get-InstalledKaraProcesses)
foreach ($p in $left) { Stop-Process -Id $p.ProcessId -Force }
Start-Sleep -Milliseconds 500
$left = @(Get-InstalledKaraProcesses)
if ($left.Count -gt 0) { exit 1 }
exit 0
