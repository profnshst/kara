# Живая приёмка Kara на реальном приложении: поднимает ядро и окно, дёргает
# горячие клавиши через Win32 и проверяет, что всё действительно сработало.
#
#   pwsh -File scripts\acceptance_live.ps1
#
# Что проверяет: запуск ядра и окна, видимость визуализации (регион окна),
# снимок экрана по F10, сообщение при коротком нажатии F9, объяснение буфера
# по F8 (реальный запрос к модели) и чистые логи без трейсбеков.
# Буфер обмена пользователя сохраняется и возвращается.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$logfile = Join-Path $env:LOCALAPPDATA 'Kara\logs\core.log'

$results = [System.Collections.Generic.List[object]]::new()
function Check($name, $ok, $detail = '') {
  $results.Add([pscustomobject]@{ Проверка = $name; Результат = $(if ($ok) { 'OK' } else { 'ПРОВАЛ' }); Детали = $detail })
  Write-Host ("[{0}] {1} {2}" -f $(if ($ok) { 'OK' } else { 'ПРОВАЛ' }), $name, $detail)
}

$code = @'
using System;
using System.Runtime.InteropServices;
public class Acc {
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern int GetWindowRgn(IntPtr h, IntPtr rgn);
  [DllImport("gdi32.dll")] public static extern IntPtr CreateRectRgn(int a,int b,int c,int d);
  [DllImport("gdi32.dll")] public static extern int GetRgnBox(IntPtr rgn, out RECT r);
  [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr o);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@
Add-Type -TypeDefinition $code -ErrorAction SilentlyContinue

function Send-Key([byte]$vk, [double]$holdSeconds = 0.06) {
  [Acc]::keybd_event($vk, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds ([int]($holdSeconds * 1000))
  [Acc]::keybd_event($vk, 0, 2, [UIntPtr]::Zero)
}

function Region-Width($handle) {
  $rgn = [Acc]::CreateRectRgn(0, 0, 1, 1)
  [void][Acc]::GetWindowRgn($handle, $rgn)
  $box = New-Object Acc+RECT
  [void][Acc]::GetRgnBox($rgn, [ref]$box)
  [void][Acc]::DeleteObject($rgn)
  return ($box.Right - $box.Left)
}

function New-LogLines($from) {
  if (-not (Test-Path $logfile)) { return @() }
  $all = Get-Content $logfile -Encoding UTF8
  if ($all.Count -le $from) { return @() }
  return $all[$from..($all.Count - 1)]
}

# --- сохраняем буфер обмена пользователя -------------------------------------
$savedClip = $null
try { $savedClip = Get-Clipboard -Raw -ErrorAction SilentlyContinue } catch { }
$hadImage = $false
try {
  Add-Type -AssemblyName System.Windows.Forms
  $hadImage = [System.Windows.Forms.Clipboard]::ContainsImage()
} catch { }

$logOffset = if (Test-Path $logfile) { (Get-Content $logfile -Encoding UTF8).Count } else { 0 }

Write-Host "`n=== 1. Запуск приложения ==="
& (Join-Path $PSScriptRoot 'stop_kara.ps1') | Out-Null
Start-Sleep -Seconds 2
& (Join-Path $PSScriptRoot 'start_kara.ps1') | Out-Null
Start-Sleep -Seconds 14

$core = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
  Where-Object { $_.CommandLine -like "*$root*" -and $_.CommandLine -match 'core\.main' }
$window = Get-Process godot -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -like 'Kara*' } | Select-Object -First 1
Check 'ядро запущено' ([bool]$core) ("pid " + ($core.ProcessId -join ','))
Check 'окно запущено' ([bool]$window) $(if ($window) { $window.MainWindowTitle } else { 'нет' })

$regionWidth = 0
if ($window) {
  $regionWidth = Region-Width $window.MainWindowHandle
  Check 'визуализация есть (область окна)' ($regionWidth -ge 100) ("область ${regionWidth}px")
}

Write-Host "`n=== 2. Снимок экрана по F10 ==="
Send-Key 0x79 0.08
Start-Sleep -Seconds 3
$lines = New-LogLines $logOffset
Check 'F10 сделал скриншот' ([bool]($lines | Select-String -Pattern 'Скриншот')) (($lines | Select-String -Pattern 'Скриншот' | Select-Object -First 1).Line)

Write-Host "`n=== 3. Короткое нажатие F9 ==="
$before = if (Test-Path $logfile) { (Get-Content $logfile -Encoding UTF8).Count } else { 0 }
Send-Key 0x78 0.10
Start-Sleep -Seconds 3
$lines = New-LogLines $before
Check 'короткое нажатие замечено' ([bool]($lines | Select-String -Pattern 'Слишком короткое нажатие')) (($lines | Select-String -Pattern 'Слишком короткое' | Select-Object -First 1).Line)

Write-Host "`n=== 4. Объяснение буфера по F8 (реальный запрос к модели) ==="
Set-Clipboard -Value 'Кара, это проверка буфера обмена: ответь одним словом.'
Start-Sleep -Milliseconds 500
$before = if (Test-Path $logfile) { (Get-Content $logfile -Encoding UTF8).Count } else { 0 }
Send-Key 0x77 0.08
$deadline = (Get-Date).AddSeconds(90)
$answered = $false
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 2
  $lines = New-LogLines $before
  if ($lines | Select-String -Pattern 'Ответ получен') { $answered = $true; break }
  if ($lines | Select-String -Pattern 'Ошибка (ответа|LLM)') { break }
}
$lines = New-LogLines $before
Check 'F8 прочитал буфер' ([bool]($lines | Select-String -Pattern 'Буфер: текст')) (($lines | Select-String -Pattern 'Буфер: текст' | Select-Object -First 1).Line)
Check 'модель ответила на буфер' $answered (($lines | Select-String -Pattern 'Ответ получен' | Select-Object -First 1).Line)

Write-Host "`n=== 5. Логи без ошибок ==="
$all = New-LogLines $logOffset
$tracebacks = ($all | Select-String -Pattern 'Traceback|Критическая ошибка').Count
$rejected = ($all | Select-String -Pattern 'Клиент моста отклонён').Count
Check 'нет трейсбеков в логе' ($tracebacks -eq 0) ("найдено: $tracebacks")
Check 'окно не отклонялось мостом' ($rejected -eq 0) ("найдено: $rejected")

Write-Host "`n=== 6. Остановка ==="
& (Join-Path $PSScriptRoot 'stop_kara.ps1') | Out-Null
Start-Sleep -Seconds 3
$left = (Get-Process godot -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -like 'Kara*' } | Measure-Object).Count
Check 'приложение остановлено' ($left -eq 0) ("осталось окон: $left")

# --- возвращаем буфер обмена -------------------------------------------------
try {
  if ($hadImage) {
    Write-Host 'Буфер обмена содержал картинку — текстом не восстановить, пропускаю'
  } elseif ($savedClip) {
    Set-Clipboard -Value $savedClip
  }
} catch { }

Write-Host "`n=== ИТОГ ==="
$results | Format-Table -AutoSize
$failed = ($results | Where-Object { $_.Результат -ne 'OK' }).Count
if ($failed -gt 0) { Write-Host "ПРОВАЛОВ: $failed" -ForegroundColor Red; exit 1 }
Write-Host 'Все живые проверки пройдены' -ForegroundColor Green
exit 0
