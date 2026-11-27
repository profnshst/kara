# Запуск Kara в дереве разработки (F:\Кара).
# Пути считаются от расположения скрипта — проект переносим.
# Без переносов строк через обратный апостроф: их плохо переваривает powershell 5.1.
$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'

# Порт — из того же окружения, что читает ядро (KARA_BRIDGE_PORT, историческое
# BRIDGE_PORT): с жёстким 9876 при нестандартном порте окно поднималось бы
# раньше ядра и не находило мост.
$bridgePort = if ($env:KARA_BRIDGE_PORT) { [int]$env:KARA_BRIDGE_PORT } elseif ($env:BRIDGE_PORT) { [int]$env:BRIDGE_PORT } else { 9876 }

# Проверка порта сокетом: Get-NetTCPConnection делает ~0.6 с на вызов, из-за чего
# ожидания в скрипте растягивались.
function Test-KaraPort([int]$Port) {
  $client = New-Object System.Net.Sockets.TcpClient
  try {
    $task = $client.ConnectAsync('127.0.0.1', $Port)
    if ($task.Wait(250)) { return $client.Connected }
    return $false
  } catch {
    return $false
  } finally {
    $client.Dispose()
  }
}

# Гасим прежнюю копию только если она жива: stop_kara.ps1 перебирает процессы
# через WMI и стоит около 2,5 с даже когда гасить нечего (замер 27.11.2026).
$ours = (Test-KaraPort $bridgePort) -or [bool](Get-Process -Name 'Kara' -ErrorAction SilentlyContinue)
if ($ours) {
  & (Join-Path $PSScriptRoot 'stop_kara.ps1')
  foreach ($i in 1..20) {
    if (-not (Test-KaraPort $bridgePort)) { break }
    Start-Sleep -Milliseconds 200
  }
}

# Одноразовый токен моста: ядро и окно получают его через окружение.
if (-not $env:KARA_BRIDGE_TOKEN) {
  $env:KARA_BRIDGE_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
}

$py = Join-Path $root '.venv\Scripts\python.exe'
$godot = (Get-Command godot -ErrorAction SilentlyContinue).Source
if (-not $godot) { $godot = 'D:\Tools\Godot\godot.exe' }

Start-Process -FilePath $py -ArgumentList '-u', '-m', 'core.main' -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $root 'core.log') -RedirectStandardError (Join-Path $root 'core.err.log')

foreach ($i in 1..25) {
  if (Test-KaraPort $bridgePort) { break }
  Start-Sleep -Milliseconds 200
}

# Вывод окна — в файлы: и для отладки (там видно «[bridge] OPEN»), и чтобы окно
# не наследовало дескрипторы вызывающей консоли.
Start-Process -FilePath $godot -ArgumentList '--path', $root, 'res://preview/preview.tscn' -WorkingDirectory $root -RedirectStandardOutput (Join-Path $root 'window.log') -RedirectStandardError (Join-Path $root 'window.err.log')
