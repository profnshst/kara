# Запуск локального голоса Кары (резидентная служба).
#
#   .\start.ps1              запустить (если уже запущена — скажет об этом)
#   .\start.ps1 -NoWarm      запустить и не грузить модель заранее
#
# Служба держит модель в памяти и отдаёт звук по HTTP на 127.0.0.1.
# После простоя модель выгружается сама (освобождает видеопамять).
param(
    [switch]$NoWarm
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\_common.ps1"

$Dir = $PSScriptRoot
Write-Host ''
Write-Host '=== Запуск локального голоса Кары ===' -ForegroundColor Cyan
Write-Host 'ВНИМАНИЕ: перезапуск рвёт текущий ответ владельца — не запускай на боевом порту,'
Write-Host 'пока он разговаривает с Карой (для проверок используй свой порт).' -ForegroundColor DarkYellow

if (-not (Test-Path -LiteralPath $script:VoicePython)) {
    Write-Host 'Компонент не установлен: нет окружения.' -ForegroundColor Red
    Write-Host 'Сначала: .\install.ps1'
    exit 2
}
if (-not (Test-Path -LiteralPath (Join-Path $Dir 'voice\reference.wav'))) {
    Write-Host 'НЕТ эталона голоса (voice\reference.wav) — синтез не заработает.' -ForegroundColor Red
    exit 3
}

# --- уже запущена? -----------------------------------------------------------
if (Test-VoiceAlive) {
    Write-Host 'Служба уже запущена — второй экземпляр не нужен.' -ForegroundColor Yellow
    $state = Get-VoiceState
    if ($state) {
        Write-Host ("  модель в памяти: {0}" -f $(if ($state.loaded) { 'да' } else { 'нет (загрузится по запросу)' }))
        Write-Host ("  адрес: $script:VoiceBase")
    }
    exit 0
}

# --- запуск ------------------------------------------------------------------
$logDir = Join-Path $Dir 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$outFile = Join-Path $logDir 'server.out'
$errFile = Join-Path $logDir 'server.err'

# pythonw — без окна консоли; если его нет, обычный python скрытым окном.
#: pythonw берём из ТОГО ЖЕ окружения, что и VoicePython: если окружение задано
#: снаружи (KARA_LOCAL_VOICE_PYTHON), служба должна стартовать в нём, а не в
#: собственном venv компонента — иначе не найдёт установленные там пакеты.
$pythonw = Join-Path (Split-Path $script:VoicePython -Parent) 'pythonw.exe'
$exe = if (Test-Path -LiteralPath $pythonw) { $pythonw } else { $script:VoicePython }
$server = Join-Path $Dir 'server.py'

Write-Host "Запускаю службу на $script:VoiceBase …"
$proc = Start-Process -FilePath $exe -ArgumentList @($server) `
    -WorkingDirectory $Dir -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $outFile -RedirectStandardError $errFile
Write-Host "  процесс: $($proc.Id)"

if (-not (Wait-VoiceReady -Seconds 120)) {
    Write-Host 'Служба НЕ ответила за 2 минуты.' -ForegroundColor Red
    Write-Host "Смотрите журнал: $errFile и $(Join-Path $logDir 'service.log')"
    exit 4
}
Write-Host 'Служба отвечает.' -ForegroundColor Green

# --- прогрев модели (чтобы первый ответ был быстрым) -------------------------
if (-not $NoWarm) {
    Write-Host 'Гружу модель в память (один раз, ~15 с)…'
    try {
        $r = Invoke-RestMethod -Uri "$script:VoiceBase/warm" -Method Post -Headers (Get-VoiceHeaders) -TimeoutSec 600
        Write-Host ("  загружена за {0} с" -f $r.load_seconds) -ForegroundColor Green
        if ($null -ne $r.probe_synth_seconds) {
            Write-Host ("  пробный синтез: {0} с («{1}»)" -f $r.probe_synth_seconds, $r.probe_text)
        }
    } catch {
        Write-Host '  прогрев не удался, модель загрузится при первом запросе.' -ForegroundColor Yellow
    }
}

$state = Get-VoiceState
if ($state) {
    $gpu = Get-GpuUsedMib
    Write-Host ''
    #: Окружение uv запускает интерпретатор через обёртку, поэтому в диспетчере
    #: задач служба видна ДВУМЯ процессами python: обёртка и сам сервер.
    #: Настоящий PID сервера — тот, что отдаёт /health.
    Write-Host ("PID службы: {0} (в диспетчере видно два python: обёртка + сервер — это норма)" -f $state.pid)
    Write-Host (("Устройство: {0} | частота: {1} Гц | видеопамять занята системой: {2} МиБ" -f
        $state.device, $state.sample_rate, $(if ($null -ne $gpu) { $gpu } else { '?' })))
    if ($null -ne $state.vram_allocated_mib) {
        Write-Host ("  из них под модель: {0} МиБ (выгрузится после {1:N0} с простоя)" -f
            $state.vram_allocated_mib, $state.unload_after_seconds)
    }
}
Write-Host ''
Write-Host 'Готово. Состояние — .\status.ps1, остановка — .\stop.ps1' -ForegroundColor Green


