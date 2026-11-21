# Состояние локального голоса Кары: установлен ли, запущен ли, сколько памяти
# занимает и с какой скоростью синтезирует.
. "$PSScriptRoot\_common.ps1"

$Dir = $PSScriptRoot
Write-Host ''
Write-Host '=== Локальный голос Кары ===' -ForegroundColor Cyan

$installed = Test-Path -LiteralPath $script:VoicePython
$hasRef = Test-Path -LiteralPath (Join-Path $Dir 'voice\reference.wav')
$hasToken = [bool](Get-VoiceToken)

if ($installed) {
    Write-Host ("Установлен: да  (окружение: {0})" -f $script:VoiceVenv)
} else {
    Write-Host 'Установлен: НЕТ — запустите .\install.ps1' -ForegroundColor Red
}
Write-Host ("Эталон голоса: {0}" -f $(if ($hasRef) { 'есть' } else { 'НЕТ' }))
Write-Host ("Токен: {0}" -f $(if ($hasToken) { $script:VoiceTokenFile } else { 'НЕТ' }))

if (-not (Test-VoiceAlive)) {
    Write-Host 'Запущен: НЕТ' -ForegroundColor Yellow
    Write-Host '  Запуск: .\start.ps1'
    $gpu = Get-GpuUsedMib
    if ($null -ne $gpu) { Write-Host ("  Видеопамять занята системой: {0} МиБ" -f $gpu) }
    exit 0
}

$state = Get-VoiceState
if (-not $state) {
    Write-Host 'Запущен: да (но /health без токена не отдаёт подробности)' -ForegroundColor Yellow
    exit 0
}

Write-Host 'Запущен: да' -ForegroundColor Green
Write-Host ("  адрес:        {0}" -f $script:VoiceBase)
Write-Host ("  процесс:      PID {0}, версия {1}" -f $state.pid, $state.version)
Write-Host ("  модель:       {0} ({1})" -f $state.model, $state.voice)
Write-Host ("  устройство:   {0}    torch: {1}" -f $state.device, $state.torch)
if ($state.gpu) { Write-Host ("  видеокарта:   {0}" -f $state.gpu) }
Write-Host ("  частота:      {0} Гц, моно, pcm = float32 little-endian" -f $state.sample_rate)
Write-Host ("  модель в памяти: {0}" -f $(if ($state.loaded) { 'да' } else { 'нет (загрузится по запросу)' }))
Write-Host ("  автовыгрузка: после {0:N0} с простоя (сейчас простой {1} с)" -f $state.unload_after_seconds, $state.idle_seconds)

if ($state.loaded) {
    if ($null -ne $state.vram_allocated_mib) {
        Write-Host ("  видеопамять под моделью: {0} МиБ" -f $state.vram_allocated_mib)
    }
    Write-Host ("  загрузка модели: {0} с" -f $state.last_load_seconds)
    if ($null -ne $state.last_synth_seconds) {
        $speed = ''
        if ($state.last_audio_seconds -and $state.last_audio_seconds -gt 0) {
            $speed = (' (RTF {0:N2}: во сколько раз быстрее реального времени)' -f
                ($state.last_synth_seconds / $state.last_audio_seconds))
        }
        Write-Host ("  последний синтез: {0} с на {1} с речи, {2} знаков{3}" -f
            $state.last_synth_seconds, $state.last_audio_seconds, $state.last_text_chars, $speed)
    } else {
        Write-Host '  последний синтез: ещё не было'
    }
}

$gpu = Get-GpuUsedMib
if ($null -ne $gpu) {
    Write-Host ("  видеопамять занята системой: {0} МиБ" -f $gpu)
}