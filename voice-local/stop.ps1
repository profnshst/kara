# Остановка локального голоса Кары.
. "$PSScriptRoot\_common.ps1"

Write-Host ''
Write-Host '=== Остановка локального голоса ===' -ForegroundColor Cyan
if (-not (Test-VoiceAlive)) {
    Write-Host 'Служба и так не запущена.'
    exit 0
}
try {
    $r = Invoke-RestMethod -Uri "$script:VoiceBase/shutdown" -Method Post -Headers (Get-VoiceHeaders) -TimeoutSec 15
    if (-not $r.ok) { throw 'служба отказала' }
} catch {
    Write-Host 'Не удалось попросить службу остановиться (нет токена?).' -ForegroundColor Yellow
    Write-Host "Токен: $script:VoiceTokenFile"
    Write-Host 'Можно закрыть процесс вручную по PID из .\status.ps1'
    exit 2
}
for ($i = 0; $i -lt 30; $i++) {
    if (-not (Test-VoiceAlive)) {
        Write-Host 'Служба остановлена, видеопамять освобождена.' -ForegroundColor Green
        exit 0
    }
    Start-Sleep -Seconds 1
}
Write-Host 'Служба не ответила на остановку за 30 с.' -ForegroundColor Yellow
exit 3