# Проверка отображения УСТАНОВЛЕННОЙ Кары на реальном экране.
#
# Сценарий — тот же, при котором владелец видел артефакт: Кара сама исчезает
# после ответа (автозатухание по простою) и потом появляется снова.
# Видимость меняется не «изнутри», а как в жизни: ядру отправляется сообщение
# в чат, окно получает состояние и через autohide_delay гаснет.
#
# За окно Кары подкладывается окно сплошного цвета (маджента): при скрытой Каре
# любой пиксель, не равный мадженте, — оставшийся на экране мусор.
#
#   pwsh -File scripts\check_installed_visual.ps1
param(
  [string]$AppDir = "$env:LOCALAPPDATA\Programs\Kara",
  [string]$Python = 'F:\Кара\.venv\Scripts\python.exe'
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class KaraWin {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] static extern int GetWindowRgn(IntPtr h, IntPtr hrgn);
  [DllImport("gdi32.dll")] static extern IntPtr CreateRectRgn(int a, int b, int c, int d);
  [DllImport("gdi32.dll")] static extern bool DeleteObject(IntPtr o);
  [DllImport("gdi32.dll")] static extern int GetRgnBox(IntPtr hrgn, out RECT r);
  [DllImport("gdi32.dll")] static extern bool PtInRegion(IntPtr hrgn, int x, int y);
  public delegate bool EnumProc(IntPtr h, IntPtr l);

  static IntPtr Find(uint pid, int wantW, int wantH) {
    IntPtr found = IntPtr.Zero;
    EnumWindows((h, l) => {
      uint p; GetWindowThreadProcessId(h, out p);
      if (p == pid) {
        RECT r; GetWindowRect(h, out r);
        if ((r.Right - r.Left) == wantW && (r.Bottom - r.Top) == wantH) { found = h; return false; }
      }
      return true;
    }, IntPtr.Zero);
    return found;
  }

  public static int[] Rect(uint pid, int wantW, int wantH) {
    IntPtr h = Find(pid, wantW, wantH);
    if (h == IntPtr.Zero) return new int[0];
    RECT r; GetWindowRect(h, out r);
    return new int[] { r.Left, r.Top, r.Right - r.Left, r.Bottom - r.Top };
  }

  // Область окна: по ней Windows решает, попадает ли клик в окно.
  public static string Region(uint pid, int wantW, int wantH, int centerX, int centerY) {
    IntPtr h = Find(pid, wantW, wantH);
    if (h == IntPtr.Zero) return "окно не найдено";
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

function Save-Shot([string]$path, [int[]]$rect) {
  $bmp = New-Object System.Drawing.Bitmap($rect[2], $rect[3])
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($rect[0], $rect[1], 0, 0, (New-Object System.Drawing.Size($rect[2], $rect[3])))
  $g.Dispose()
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $bmp.Dispose()
}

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

$chatScript = Join-Path $env:TEMP 'kara_chat_once.py'
@'
import asyncio, json, os, sys
import websockets

async def main():
    path = os.path.join(os.environ["LOCALAPPDATA"], "Kara", "bridge.token")
    token = open(path, encoding="utf-8").read().strip()
    async with websockets.connect("ws://127.0.0.1:9876", additional_headers={"X-Kara-Token": token}) as ws:
        await ws.send(json.dumps({"type": "chat_user", "text": sys.argv[1], "voice": False}, ensure_ascii=False))
        deadline = asyncio.get_event_loop().time() + 60
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
            except asyncio.TimeoutError:
                continue
            if json.loads(raw).get("type") == "chat_assistant":
                return

asyncio.run(main())
'@ | Set-Content -LiteralPath $chatScript -Encoding UTF8

function Send-Chat([string]$text) { & $Python $chatScript $text | Out-Null }

# --- приложение должно быть запущено ------------------------------------------
$win = Get-Process Kara -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$AppDir*" } | Select-Object -First 1
if (-not $win) {
  Write-Host 'Кара не запущена — стартую'
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $AppDir 'scripts\start_kara.ps1') | Out-Null
  Start-Sleep -Seconds 15
  $win = Get-Process Kara -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$AppDir*" } | Select-Object -First 1
}
if (-not $win) { Write-Error 'окно Кары не найдено'; exit 2 }

$rect = [KaraWin]::Rect([uint32]$win.Id, 600, 900)
if ($rect.Count -eq 0) { Write-Error 'окно 600x900 не найдено'; exit 2 }

# Обрезаем область съёмки по границам виртуального экрана: окно может стоять
# у самого края, и снимок «за экраном» даёт мусорные пиксели.
$vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
$left = [Math]::Max($rect[0], $vs.Left)
$top = [Math]::Max($rect[1], $vs.Top)
$right = [Math]::Min($rect[0] + $rect[2], $vs.Right)
$bottom = [Math]::Min($rect[1] + $rect[3], $vs.Bottom)
$shot = @($left, $top, ($right - $left), ($bottom - $top))
Write-Host ("окно Кары: {0},{1} {2}x{3}; снимаем: {4},{5} {6}x{7}" -f $rect[0], $rect[1], $rect[2], $rect[3], $shot[0], $shot[1], $shot[2], $shot[3])

function Region-Now() { return [KaraWin]::Region([uint32]$win.Id, 600, 900, 300, 500) }
function Wait-Region([string]$want, [int]$timeoutSec) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    $r = Region-Now
    if ($r -match $want) { return $r }
    Start-Sleep -Milliseconds 500
  }
  return (Region-Now)
}

$MAGENTA = [System.Drawing.Color]::FromArgb(255, 0, 255)
$form = New-Object System.Windows.Forms.Form
$form.FormBorderStyle = 'None'
$form.StartPosition = 'Manual'
$form.Location = New-Object System.Drawing.Point($shot[0], $shot[1])
$form.Size = New-Object System.Drawing.Size($shot[2], $shot[3])
$form.BackColor = $MAGENTA
$form.ShowInTaskbar = $false
$form.Show()
[System.Windows.Forms.Application]::DoEvents()
Start-Sleep -Seconds 1

$dir = Join-Path $env:TEMP ('kara_inst_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$fail = 0
try {
  # --- видимая Кара -------------------------------------------------------
  $rgnVis = Wait-Region 'центр=в окне' 20
  Save-Shot (Join-Path $dir 'visible.png') $shot
  $vis = Count-Foreign (Join-Path $dir 'visible.png')
  if ($vis.Count -gt 500) {
    Write-Host ("[OK] Кара видна: {0} пикселей поверх подкладки (область {1})" -f $vis.Count, $vis.Box)
  } else { Write-Host ("[ПРОВАЛ] Кара не видна: {0} пикселей" -f $vis.Count); $fail++ }
  $okVis = $rgnVis -match 'центр=в окне' -and $rgnVis -match 'угол=сквозь'
  Write-Host ("[{0}] область видимой Кары — {1}" -f $(if ($okVis) { 'OK' } else { 'ПРОВАЛ' }), $rgnVis)
  if (-not $okVis) { $fail++ }

  # --- Кара гаснет сама после ответа (как в жизни) -------------------------
  Write-Host 'отправляю сообщение в чат — окно получит состояние и погаснет по простою'
  Send-Chat 'Скажи одно слово: проверка.'
  $rgnHid = Wait-Region 'центр=сквозь' 40
  Start-Sleep -Seconds 2
  [System.Windows.Forms.Application]::DoEvents()
  Save-Shot (Join-Path $dir 'hidden.png') $shot
  $hid = Count-Foreign (Join-Path $dir 'hidden.png')
  Write-Host ("[{0}] скрытая Кара: {1} пикселей поверх подкладки (область {2})" -f $(if ($hid.Count -le 500) { 'OK' } else { 'ПРОВАЛ' }), $hid.Count, $hid.Box)
  if ($hid.Count -gt 500) { $fail++ }
  Write-Host ("[{0}] скрытая Кара: мышь проходит сквозь — {1}" -f $(if ($rgnHid -match 'центр=сквозь') { 'OK' } else { 'ПРОВАЛ' }), $rgnHid)
  if ($rgnHid -notmatch 'центр=сквозь') { $fail++ }

  # --- возвращается после нового события ----------------------------------
  Send-Chat 'Привет, покажись.'
  $rgnShown = Wait-Region 'центр=в окне' 40
  Start-Sleep -Seconds 1
  Save-Shot (Join-Path $dir 'shown.png') $shot
  $sh = Count-Foreign (Join-Path $dir 'shown.png')
  Write-Host ("[{0}] Кара вернулась: {1} пикселей поверх подкладки" -f $(if ($sh.Count -gt 500) { 'OK' } else { 'ПРОВАЛ' }), $sh.Count)
  if ($sh.Count -le 500) { $fail++ }
  Write-Host ("[{0}] область после возврата — {1}" -f $(if ($rgnShown -match 'центр=в окне') { 'OK' } else { 'ПРОВАЛ' }), $rgnShown)
  if ($rgnShown -notmatch 'центр=в окне') { $fail++ }
} finally {
  $form.Close(); $form.Dispose()
  Remove-Item $chatScript -Force -ErrorAction SilentlyContinue
}

Write-Host "снимки: $dir"
if ($fail -gt 0) { Write-Host "ПРОВАЛОВ: $fail" -ForegroundColor Red; exit 1 }
Write-Host 'Установленная Кара: обрезки и артефактов нет' -ForegroundColor Green
exit 0
