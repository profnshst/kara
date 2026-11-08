# Проверка артефактов окна Кары на РЕАЛЬНОМ экране.
#
# Зачем: при скрытии Кары на экране оставался «хвост причёски», а при появлении
# он показывался раньше неё. Внутри приложения кадр при этом полностью пуст
# (проверено: used_rect = 0x0), значит мусор остаётся на уровне композитора
# Windows. Увидеть его можно только снятием экрана.
#
# Рабочий стол на этой машине меняется сам (замер шума фона: ~100 тыс. пикселей
# между двумя снимками), поэтому фон не снимаем, а ПОДКЛАДЫВАЕМ: за окно Кары
# ставится окно сплошного цвета (маджента), и при скрытой Каре любой пиксель, не
# равный мадженте, — это оставшийся мусор.
#
#   pwsh -File scripts\check_window_artifacts.ps1
#
# Пробник запускается с ЗАВЕДОМО ПУСТЫМ портом моста (по умолчанию 19999): иначе
# окно подключается к живому ядру владельца, ядро шлёт ему команды и состояние —
# и «скрытая» фаза перестаёт быть скрытой (ложные провалы проверки артефактов).
param(
  [string]$ProjectRoot = 'F:\Кара',
  [string]$Godot = 'D:\Tools\Godot\godot.exe',
  #: Порт моста для пробника. Он обязан быть ПУСТЫМ: если окно пробника
  #: подключится к живому ядру владельца, ядро начнёт слать ему состояние и
  #: команды — «скрытая» фаза перестанет быть скрытой и проверка артефактов
  #: даст ложные провалы (проверено 08.11.2026: те же 3 провала и с правками,
  #: и без них). Если порт занят — берём следующий свободный.
  [int]$ProbeBridgePort = 19999
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class WinRegion {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern int GetWindowRgn(IntPtr h, IntPtr hrgn);
  [DllImport("gdi32.dll")] static extern IntPtr CreateRectRgn(int a, int b, int c, int d);
  [DllImport("gdi32.dll")] static extern bool DeleteObject(IntPtr o);
  [DllImport("gdi32.dll")] static extern int GetRgnBox(IntPtr hrgn, out RECT r);
  [DllImport("gdi32.dll")] static extern bool PtInRegion(IntPtr hrgn, int x, int y);
  public delegate bool EnumProc(IntPtr h, IntPtr l);

  // Окно процесса нужного размера (главное окно Кары — 600x900).
  static IntPtr FindBySize(uint targetPid, int wantW, int wantH) {
    IntPtr found = IntPtr.Zero;
    EnumWindows((h, l) => {
      uint pid; GetWindowThreadProcessId(h, out pid);
      if (pid == targetPid) {
        RECT r; GetWindowRect(h, out r);
        if ((r.Right - r.Left) == wantW && (r.Bottom - r.Top) == wantH) { found = h; return false; }
      }
      return true;
    }, IntPtr.Zero);
    return found;
  }

  // Область окна — ровно то, по чему Windows решает, попадает ли клик в окно.
  public static string Describe(uint targetPid, int wantW, int wantH, int centerX, int centerY) {
    IntPtr h = FindBySize(targetPid, wantW, wantH);
    if (h == IntPtr.Zero) return "окно 600x900 не найдено";
    IntPtr rgn = CreateRectRgn(0, 0, 1, 1);
    int kind = GetWindowRgn(h, rgn);
    RECT box; GetRgnBox(rgn, out box);
    bool center = PtInRegion(rgn, centerX, centerY);
    bool corner = PtInRegion(rgn, 5, wantH - 5);
    DeleteObject(rgn);
    return string.Format("box=({0},{1},{2},{3}) тип={4} центр={5} угол={6}",
      box.Left, box.Top, box.Right, box.Bottom, kind,
      center ? "в окне" : "сквозь", corner ? "в окне" : "сквозь");
  }
}
'@

$ackDir = Join-Path $env:TEMP ('kara_art_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $ackDir | Out-Null
$env:KARA_E2E_ACK_DIR = $ackDir

$MAGENTA = [System.Drawing.Color]::FromArgb(255, 0, 255)

function Save-Shot([string]$path, [int[]]$rect) {
  $bmp = New-Object System.Drawing.Bitmap($rect[2], $rect[3])
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($rect[0], $rect[1], 0, 0, (New-Object System.Drawing.Size($rect[2], $rect[3])))
  $g.Dispose()
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $bmp.Dispose()
}

# Сколько пикселей НЕ равны мадженте (сэмплирование через 2 px).
function Count-Foreign([string]$path) {
  $bmp = [System.Drawing.Bitmap]::FromFile($path)
  $foreign = 0
  $minX = $bmp.Width; $minY = $bmp.Height; $maxX = -1; $maxY = -1
  for ($y = 0; $y -lt $bmp.Height; $y += 2) {
    for ($x = 0; $x -lt $bmp.Width; $x += 2) {
      $p = $bmp.GetPixel($x, $y)
      if ([Math]::Abs($p.R - 255) -gt 10 -or $p.G -gt 10 -or [Math]::Abs($p.B - 255) -gt 10) {
        $foreign++
        if ($x -lt $minX) { $minX = $x }
        if ($y -lt $minY) { $minY = $y }
        if ($x -gt $maxX) { $maxX = $x }
        if ($y -gt $maxY) { $maxY = $y }
      }
    }
  }
  $bmp.Dispose()
  return [pscustomobject]@{ Count = $foreign; Box = if ($maxX -ge 0) { "$minX,$minY - $maxX,$maxY" } else { 'нет' } }
}

$outFile = Join-Path $ackDir 'out.txt'

# Свободен ли порт (занят = к нему можно подключиться).
function Test-PortBusy([int]$port) {
  $client = New-Object System.Net.Sockets.TcpClient
  try {
    $task = $client.ConnectAsync('127.0.0.1', $port)
    if (-not $task.Wait(250)) { return $false }
    return $client.Connected
  } catch {
    return $false   # соединение отвергнуто — порт свободен
  } finally {
    $client.Close()
  }
}

function Get-FreePort([int]$start, [int]$tries = 20) {
  for ($port = $start; $port -lt ($start + $tries); $port++) {
    if (-not (Test-PortBusy $port)) { return $port }
  }
  return 0
}

$bridgePort = Get-FreePort $ProbeBridgePort
if ($bridgePort -le 0) {
  Write-Error ("нет свободного порта для моста пробника, начиная с {0}" -f $ProbeBridgePort)
  exit 3
}
if ($bridgePort -ne $ProbeBridgePort) {
  Write-Host ("порт {0} занят — беру {1}" -f $ProbeBridgePort, $bridgePort)
}
# Порт передаём через окружение: Start-Process наследует его дочернему процессу.
$env:KARA_BRIDGE_HOST = '127.0.0.1'
$env:KARA_BRIDGE_PORT = "$bridgePort"
Write-Host ("мост пробника: 127.0.0.1:{0} — порт пустой, живое ядро владельца не трогаем" -f $bridgePort)

$proc = Start-Process -FilePath $Godot -ArgumentList '--path', $ProjectRoot, '--script', 'preview/test_visibility_probe.gd' -PassThru -RedirectStandardOutput $outFile -RedirectStandardError (Join-Path $ackDir 'err.txt')

function Wait-Line([string]$pattern, [int]$timeoutSec = 60) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 250
    if (Test-Path $outFile) {
      $lines = Get-Content $outFile -ErrorAction SilentlyContinue
      $hit = $lines | Where-Object { $_ -like $pattern } | Select-Object -First 1
      if ($hit) { return $hit }
    }
  }
  return $null
}

function Ack([string]$phase) { Set-Content -LiteralPath (Join-Path $ackDir "ack_$phase") -Value 'ok' }

$fail = 0
$form = $null
try {
  $info = Wait-Line 'INFO window_pos=*' 60
  if (-not $info -or $info -notmatch 'window_pos=(-?\d+),(-?\d+) size=(\d+)x(\d+)') {
    Write-Error 'не удалось определить положение окна Кары'; exit 2
  }
  $w = [int]$Matches[3]; $h = [int]$Matches[4]
  $rect = @([int]$Matches[1], [int]$Matches[2], $w, $h)
  Write-Host ("область окна Кары: {0},{1} {2}x{3}" -f $rect[0], $rect[1], $rect[2], $rect[3])

  # Пробник обязан остаться без моста: если он всё-таки подключился (порт оказался
  # чьим-то живым), «скрытая» фаза недостоверна — говорим об этом прямо.
  $bridgeLine = Get-Content $outFile -ErrorAction SilentlyContinue |
    Where-Object { $_ -like '*[bridge] OPEN*' } | Select-Object -First 1
  if ($bridgeLine) {
    Write-Host ("[ПРОВАЛ] пробник подключился к мосту ({0}) — скрытая фаза недостоверна" -f $bridgeLine.Trim())
    $fail++
  } else {
    Write-Host ("[OK] пробник без моста (порт {0} пуст)" -f $bridgePort)
  }

  # Подкладка: сплошная маджента там, где стоит окно Кары.
  $form = New-Object System.Windows.Forms.Form
  $form.FormBorderStyle = 'None'
  $form.StartPosition = 'Manual'
  $form.Location = New-Object System.Drawing.Point($rect[0], $rect[1])
  $form.Size = New-Object System.Drawing.Size($rect[2], $rect[3])
  $form.BackColor = $MAGENTA
  $form.ShowInTaskbar = $false
  $form.TopMost = $false
  $form.Show()
  [System.Windows.Forms.Application]::DoEvents()
  Start-Sleep -Seconds 1

  # --- фаза visible -------------------------------------------------------
  Save-Shot (Join-Path $ackDir 'visible.png') $rect
  $vis = Count-Foreign (Join-Path $ackDir 'visible.png')
  $rgnVis = [WinRegion]::Describe([uint32]$proc.Id, 600, 900, 300, 500)
  Ack 'visible'
  if ($vis.Count -gt 500) {
    Write-Host ("[OK] Кара видна: {0} пикселей поверх подкладки (область {1})" -f $vis.Count, $vis.Box)
  } else {
    Write-Host ("[ПРОВАЛ] Кара не видна: {0} пикселей поверх подкладки" -f $vis.Count); $fail++
  }
  $okVis = $rgnVis -match 'центр=в окне' -and $rgnVis -match 'угол=сквозь'
  Write-Host ("[{0}] видимая Кара: область — {1}" -f $(if ($okVis) { 'OK' } else { 'ПРОВАЛ' }), $rgnVis)
  if (-not $okVis) { $fail++ }

  # --- фаза hidden --------------------------------------------------------
  $null = Wait-Line 'READY hidden' 30
  Start-Sleep -Seconds 2
  [System.Windows.Forms.Application]::DoEvents()
  Save-Shot (Join-Path $ackDir 'hidden.png') $rect
  $hid = Count-Foreign (Join-Path $ackDir 'hidden.png')
  $rgnHid = [WinRegion]::Describe([uint32]$proc.Id, 600, 900, 300, 500)
  Ack 'hidden'
  Write-Host ("[{0}] скрытая Кара: {1} пикселей поверх подкладки (область {2})" -f $(if ($hid.Count -le 500) { 'OK' } else { 'ПРОВАЛ' }), $hid.Count, $hid.Box)
  if ($hid.Count -gt 500) { $fail++ }
  $okHid = $rgnHid -match 'центр=сквозь'
  Write-Host ("[{0}] скрытая Кара: мышь проходит сквозь — {1}" -f $(if ($okHid) { 'OK' } else { 'ПРОВАЛ' }), $rgnHid)
  if (-not $okHid) { $fail++ }

  # --- фаза hidden2 (контроль стабильности) -------------------------------
  $null = Wait-Line 'READY hidden2' 30
  Start-Sleep -Seconds 2
  Save-Shot (Join-Path $ackDir 'hidden2.png') $rect
  $hid2 = Count-Foreign (Join-Path $ackDir 'hidden2.png')
  Ack 'hidden2'
  Write-Host ("[{0}] скрытая Кара (повтор): {1} пикселей поверх подкладки (область {2})" -f $(if ($hid2.Count -le 500) { 'OK' } else { 'ПРОВАЛ' }), $hid2.Count, $hid2.Box)
  if ($hid2.Count -gt 500) { $fail++ }

  # --- фаза shown ---------------------------------------------------------
  $null = Wait-Line 'READY shown' 30
  Start-Sleep -Seconds 1
  Save-Shot (Join-Path $ackDir 'shown.png') $rect
  $sh = Count-Foreign (Join-Path $ackDir 'shown.png')
  $rgnShown = [WinRegion]::Describe([uint32]$proc.Id, 600, 900, 300, 500)
  Ack 'shown'
  Write-Host ("[{0}] Кара снова видна: {1} пикселей поверх подкладки" -f $(if ($sh.Count -gt 500) { 'OK' } else { 'ПРОВАЛ' }), $sh.Count)
  if ($sh.Count -le 500) { $fail++ }
  $okShown = $rgnShown -match 'центр=в окне'
  Write-Host ("[{0}] после возврата: область — {1}" -f $(if ($okShown) { 'OK' } else { 'ПРОВАЛ' }), $rgnShown)
  if (-not $okShown) { $fail++ }
} finally {
  if ($form) { $form.Close(); $form.Dispose() }
  Start-Sleep -Seconds 1
  if (-not $proc.HasExited) { $proc.Kill() }
}

Write-Host "снимки: $ackDir"
if ($fail -gt 0) { Write-Host "ПРОВАЛОВ: $fail" -ForegroundColor Red; exit 1 }
Write-Host 'Артефактов при скрытии нет' -ForegroundColor Green
exit 0
