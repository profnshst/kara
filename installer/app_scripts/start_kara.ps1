# Запуск Kara из установленной копии.
# Все пути считаются от расположения скрипта: {app}\scripts\start_kara.ps1
# Без переносов строк через обратный апостроф: скрипт запускает powershell.exe 5.1.
$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$rootlc = $root.ToLowerInvariant()
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
# Tcl/Tk ищет свои библиотеки рядом с интерпретатором: указываем явно, иначе
# диалоги «Настройка…» и «API-ключ…» не смогут создать окно.
$tclDir = Join-Path $root 'python\tcl\tcl8.6'
$tkDir = Join-Path $root 'python\tcl\tk8.6'
if (Test-Path -LiteralPath $tclDir) { $env:TCL_LIBRARY = $tclDir }
if (Test-Path -LiteralPath $tkDir) { $env:TK_LIBRARY = $tkDir }

# Логи. У pythonw нет консоли, поэтому stderr обязательно в файл: иначе трейсбек
# Python теряется и падение выглядит как «Кара просто пропала». Окно и сторож тоже
# получают файлы, чтобы не наследовать чужие дескрипторы вывода.
$logDir = Join-Path $env:LOCALAPPDATA 'Kara\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$coreOut = Join-Path $logDir 'stdout.log'
$coreErr = Join-Path $logDir 'stderr.log'
$winOut = Join-Path $logDir 'window.out.log'
$winErr = Join-Path $logDir 'window.err.log'

# Проверка порта через сокет: Get-NetTCPConnection на этой машине занимает ~0.6 с
# на вызов, из-за чего ожидания в лаунчере растягивались на десятки секунд.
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

# Порт берём из окружения: ядро и окно читают KARA_BRIDGE_PORT (и BRIDGE_PORT как
# историческое имя). При жёстком 9876 с нестандартным портом лаунчер ждал бы
# впустую и поднимал окно раньше ядра.
$bridgePort = if ($env:KARA_BRIDGE_PORT) { [int]$env:KARA_BRIDGE_PORT } elseif ($env:BRIDGE_PORT) { [int]$env:BRIDGE_PORT } else { 9876 }

# Гасим прежнюю копию ТОЛЬКО если она действительно жива. Сторож остановки
# перебирает процессы через WMI и стоит около 2,5 с — а это почти половина всего
# времени запуска, даже когда гасить нечего (замер 27.11.2026: лаунчер → ответ
# моста 4,78 с, из них остановка 2,49 с). Признаки дешёвые: отвечает порт моста
# или запущено окно Kara.exe. Если жива лишь одна часть (окно без ядра или ядро
# без окна), условие всё равно срабатывает, и прежний путь остаётся тем же.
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

$pyw = Join-Path $root 'python\pythonw.exe'
if (-not (Test-Path -LiteralPath $pyw)) { $pyw = Join-Path $root 'python\python.exe' }
$exe = Join-Path $root 'preview\Kara.exe'

Start-Process -FilePath $pyw -ArgumentList '-u', '-m', 'core.main' -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $coreOut -RedirectStandardError $coreErr
foreach ($i in 1..20) {
  if (Test-KaraPort $bridgePort) { break }
  Start-Sleep -Milliseconds 200
}
if (Test-Path -LiteralPath $exe) { Start-Process -FilePath $exe -WorkingDirectory (Split-Path -Parent $exe) -RedirectStandardOutput $winOut -RedirectStandardError $winErr }

# Сторож: если ядро упадёт (нативный крах в C-библиотеке), оно поднимется само,
# а не оставит окно без ответов. Завершается вместе с окном.
#
# Сторож — это pythonw.exe: у него НЕТ консоли, поэтому окно командной строки
# появиться не может. Раньше здесь запускался powershell.exe через WMI, и в
# Windows 11 его консоль отдавалась Windows Terminal — «-WindowStyle Hidden»
# такое окно не скрывает, поэтому рядом с Карой висело окно «powershell.exe»
# (жалоба владельца 06.11.2026). Заодно ушёл и WMI: Start-Process с pythonw
# возвращает управление сразу.
$watchdog = Join-Path $PSScriptRoot 'watchdog_core.py'
if (Test-Path -LiteralPath $watchdog) {
  # Токен НЕ передаём аргументом: командную строку любого процесса того же
  # пользователя видно снаружи, а сторож берёт его из окружения (оно наследуется).
  Start-Process -FilePath $pyw -ArgumentList '-u', $watchdog, '--root', $root, '--port', $bridgePort -WorkingDirectory $root -WindowStyle Hidden
} else {
  "сторож не найден: $watchdog" | Add-Content -LiteralPath (Join-Path $logDir 'watchdog.err.log') -Encoding UTF8
}
