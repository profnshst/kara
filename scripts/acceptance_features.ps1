# Проверка новых возможностей версии 1.2.0 на живом приложении:
#   1) микрофон по кнопке мыши 4 (настройка + реальный вброс XBUTTON1);
#   2) Кара сама открывает окно диалога, когда показывает ссылку.
#
#   pwsh -File scripts\acceptance_features.ps1
#   pwsh -File scripts\acceptance_features.ps1 -AppDir "F:\Кара"   # dev-дерево
#
# Настройки пользователя сохраняются и возвращаются на место.
param(
  [string]$AppDir = "$env:LOCALAPPDATA\Programs\Kara"
)
$ErrorActionPreference = 'Stop'
$data = Join-Path $env:LOCALAPPDATA 'Kara'
$settings = Join-Path $data 'settings.json'
$logfile = Join-Path $data 'logs\core.log'
$results = [System.Collections.Generic.List[object]]::new()

function Check($name, $ok, $detail = '') {
  $results.Add([pscustomobject]@{ Проверка = $name; Результат = $(if ($ok) { 'OK' } else { 'ПРОВАЛ' }); Детали = $detail })
  Write-Host ("[{0}] {1} {2}" -f $(if ($ok) { 'OK' } else { 'ПРОВАЛ' }), $name, $detail)
}

Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
using System.Collections.Generic;
public class KaraWin {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int dx, dy; public uint mouseData, dwFlags, time; public IntPtr extra; }
  [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public MOUSEINPUT mi; }
  [DllImport("user32.dll")] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
  public const uint XDOWN = 0x0080, XUP = 0x0100;
  public static void XButton(ushort which, bool down) {
    var inp = new INPUT[1];
    inp[0].type = 0; // INPUT_MOUSE
    inp[0].mi.mouseData = which;
    inp[0].mi.dwFlags = down ? XDOWN : XUP;
    SendInput(1, inp, Marshal.SizeOf(typeof(INPUT)));
  }
  public static List<string> Titles(uint pid) {
    var list = new List<string>();
    EnumWindows((h, l) => {
      uint p; GetWindowThreadProcessId(h, out p);
      if (p == pid) {
        var sb = new StringBuilder(512);
        GetWindowTextW(h, sb, 512);
        if (sb.Length > 0) list.Add(sb.ToString() + "|" + (IsWindowVisible(h) ? "visible" : "hidden"));
      }
      return true;
    }, IntPtr.Zero);
    return list;
  }
  public static IntPtr FindMain(uint pid, string titlePart) {
    IntPtr found = IntPtr.Zero;
    EnumWindows((h, l) => {
      uint p; GetWindowThreadProcessId(h, out p);
      if (p == pid) {
        var sb = new StringBuilder(512);
        GetWindowTextW(h, sb, 512);
        if (sb.ToString().Contains(titlePart)) { found = h; return false; }
      }
      return true;
    }, IntPtr.Zero);
    return found;
  }
}
'@ -ErrorAction SilentlyContinue

# --- состояние пользователя ---------------------------------------------------
$saved = if (Test-Path $settings) { Get-Content $settings -Raw } else { $null }
function Restore-Settings {
  if ($saved) { Set-Content -LiteralPath $settings -Value $saved -Encoding UTF8 }
}

function Start-App {
  $script = Join-Path $AppDir 'scripts\start_kara.ps1'
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script | Out-Null
  Start-Sleep -Seconds 18
}

function Stop-App {
  $script = Join-Path $AppDir 'scripts\stop_kara.ps1'
  if (Test-Path $script) { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script | Out-Null }
  Get-Process Kara -ErrorAction SilentlyContinue | Stop-Process -Force
  Start-Sleep -Seconds 2
}

function Log-Tail([int]$skip) {
  if (-not (Test-Path $logfile)) { return @() }
  $all = Get-Content $logfile -Encoding UTF8
  if ($all.Count -le $skip) { return @() }
  return $all[$skip..($all.Count - 1)]
}

try {
  Write-Host "`n=== 1. Микрофон по кнопке мыши 4 ==="
  Stop-App
  # Включаем кнопку мыши в настройках пользователя (вернём в конце).
  $cfg = if ($saved) { $saved | ConvertFrom-Json } else { [pscustomobject]@{} }
  $cfg | Add-Member -NotePropertyName ptt_mouse -NotePropertyValue 4 -Force
  $cfg | ConvertTo-Json | Set-Content -LiteralPath $settings -Encoding UTF8

  $offset = if (Test-Path $logfile) { (Get-Content $logfile).Count } else { 0 }
  Start-App
  $lines = Log-Tail $offset
  Check 'настройка применилась при запуске' ([bool]($lines | Select-String -Pattern 'Микрофон по кнопке мыши 4')) (($lines | Select-String 'Микрофон по кнопке мыши' | Select-Object -First 1).Line)

  $kara = Get-Process Kara -ErrorAction SilentlyContinue | Select-Object -First 1
  Check 'окно аватара запущено' ([bool]$kara) ''
  if ($kara) {
    # Фокус на аватар: кнопка 4 не должна улетать в браузер как «назад».
    $hwnd = [KaraWin]::FindMain($kara.Id, 'Kara')
    if ($hwnd -ne [IntPtr]::Zero) { [void][KaraWin]::SetForegroundWindow($hwnd) }
    Start-Sleep -Milliseconds 400
    $offset2 = (Get-Content $logfile).Count
    [KaraWin]::XButton(0x0001, $true)     # XBUTTON1 = кнопка 4
    Start-Sleep -Milliseconds 150
    [KaraWin]::XButton(0x0001, $false)
    Start-Sleep -Seconds 4
    $lines2 = Log-Tail $offset2
    $heard = ($lines2 | Select-String -Pattern 'Слишком короткое нажатие').Count
    Check 'кнопка мыши управляет микрофоном' ($heard -ge 1) (($lines2 | Select-String 'Слишком короткое' | Select-Object -First 1).Line)
  }

  Write-Host "`n=== 2. Кара сама открывает окно со ссылкой ==="
  $token = (Get-Content (Join-Path $data 'bridge.token') -Raw).Trim()
  $offset3 = (Get-Content $logfile).Count
  $ask = @'
import asyncio, json, os, sys
sys.path.insert(0, r"F:\Кара")
import websockets

async def main():
    token = open(os.path.join(os.environ["LOCALAPPDATA"], "Kara", "bridge.token"), encoding="utf-8").read().strip()
    async with websockets.connect("ws://127.0.0.1:9876", additional_headers={"X-Kara-Token": token}) as ws:
        await ws.send(json.dumps({
            "type": "chat_user",
            "text": "Покажи в окне ссылку на русскую Википедию и коротко скажи, что показала.",
            "files": [], "voice": False,
        }, ensure_ascii=False))
        deadline = asyncio.get_event_loop().time() + 90
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
            except asyncio.TimeoutError:
                continue
            msg = json.loads(raw)
            if msg.get("type") == "chat_assistant":
                print("CLIENT_ANSWER:", (msg.get("text") or "")[:160])
                return 0
        print("CLIENT_TIMEOUT")
        return 1

sys.exit(asyncio.run(main()))
'@
  $ask | Set-Content -LiteralPath (Join-Path $env:TEMP 'kara_ask_link.py') -Encoding UTF8
  $answer = & 'F:\Кара\.venv\Scripts\python.exe' (Join-Path $env:TEMP 'kara_ask_link.py') 2>&1
  Check 'модель ответила в чат' ([bool]($answer | Select-String 'CLIENT_ANSWER')) (($answer | Select-String 'CLIENT_ANSWER' | Select-Object -First 1).Line)

  Start-Sleep -Seconds 2
  $titles = [KaraWin]::Titles($kara.Id)
  $dialog = $titles | Where-Object { $_ -like '*диалог*' }
  Check 'окно диалога открылось само' ([bool]($dialog | Where-Object { $_ -like '*visible*' })) ($(if ($dialog) { $dialog -join '; ' } else { 'нет окна диалога' }))
  $lines3 = Log-Tail $offset3
  $shown = $lines3 | Select-String -Pattern 'Показываю в окне'
  Check 'ссылки действительно показаны' ([bool]$shown) (($shown | Select-Object -First 1).Line)

  Write-Host "`n=== 3. Возврат настроек ==="
  Stop-App
} finally {
  Stop-App
  Restore-Settings
  Remove-Item (Join-Path $env:TEMP 'kara_ask_link.py') -Force -ErrorAction SilentlyContinue
  Write-Host 'Настройки пользователя восстановлены'
}

Write-Host "`n=== ИТОГ ==="
$results | Format-Table -AutoSize
$failed = ($results | Where-Object { $_.Результат -ne 'OK' }).Count
if ($failed -gt 0) { Write-Host "ПРОВАЛОВ: $failed" -ForegroundColor Red; exit 1 }
Write-Host 'Новые возможности проверены' -ForegroundColor Green
exit 0
