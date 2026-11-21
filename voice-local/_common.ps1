# Общие функции для скриптов локального голоса Кары.
# Подключается через `. "$PSScriptRoot\_common.ps1"`.

$script:VoiceDir = $PSScriptRoot
$script:VoicePort = if ($env:KARA_LOCAL_VOICE_PORT) { [int]$env:KARA_LOCAL_VOICE_PORT } else { 8756 }
$script:VoiceBase = "http://127.0.0.1:$($script:VoicePort)"
$script:VoiceTokenFile = Join-Path $VoiceDir 'token.txt'
$script:VoiceVenv = Join-Path $VoiceDir 'venv'
#: Окружение можно указать снаружи (KARA_LOCAL_VOICE_PYTHON) — например, чтобы
#: проверить компонент на уже собранном окружении, не ставя 5 ГБ заново.
$script:VoicePython = if ($env:KARA_LOCAL_VOICE_PYTHON) {
    $env:KARA_LOCAL_VOICE_PYTHON
} else {
    Join-Path $script:VoiceVenv 'Scripts\python.exe'
}
$script:VoiceTokenHeader = 'X-Kara-Token'

function Get-VoiceToken {
    if (Test-Path -LiteralPath $script:VoiceTokenFile) {
        return (Get-Content -LiteralPath $script:VoiceTokenFile -Raw).Trim()
    }
    return ''
}

function Get-VoiceHeaders {
    $token = Get-VoiceToken
    if (-not $token) { return @{} }
    return @{ $script:VoiceTokenHeader = $token }
}

function Test-VoiceAlive {
    <# Отвечает ли служба на /health (без токена достаточно). #>
    try {
        $r = Invoke-RestMethod -Uri "$script:VoiceBase/health" -TimeoutSec 3 -ErrorAction Stop
        return [bool]$r.ok
    } catch {
        return $false
    }
}

function Get-VoiceState {
    <# Полное состояние службы (нужен токен). $null, если служба не отвечает. #>
    try {
        return Invoke-RestMethod -Uri "$script:VoiceBase/health" -Headers (Get-VoiceHeaders) -TimeoutSec 5 -ErrorAction Stop
    } catch {
        return $null
    }
}

function Wait-VoiceReady {
    param([int]$Seconds = 120)
    for ($i = 0; $i -lt $Seconds; $i++) {
        if (Test-VoiceAlive) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Format-Mib($bytes) {
    if ($null -eq $bytes) { return '?' }
    return ('{0:N0} МиБ' -f ([double]$bytes / 1MB))
}

function Get-GpuUsedMib {
    <# Сколько видеопамяти занято ВСЕЙ системой (nvidia-smi). #>
    try {
        $line = (& nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
        if ($line) { return [int]($line.Trim()) }
    } catch { }
    return $null
}