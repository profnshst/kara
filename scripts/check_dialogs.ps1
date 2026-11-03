# Проверка, что диалоги Кары собираются в той сборке Python, которая реально
# поставляется: раньше в комплектном Python не было tkinter, и «Настройка…»
# молча не открывалась. Окно строится, но в mainloop не входит.
#
#   pwsh -File scripts\check_dialogs.ps1
#   pwsh -File scripts\check_dialogs.ps1 -AppDir "F:\Кара"     # dev-дерево
param(
  [string]$AppDir = "$env:LOCALAPPDATA\Programs\Kara"
)
$ErrorActionPreference = 'Stop'

$candidates = @(
  (Join-Path $AppDir 'python\python.exe'),          # установленная копия
  (Join-Path $AppDir '.venv\Scripts\python.exe')    # дерево разработки
)
$py = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $py) { Write-Error "Не найден Python ни в $AppDir\python, ни в $AppDir\.venv"; exit 1 }
Write-Host "Python: $py"

$probe = @'
import sys
import tkinter as tk

# Строим окно целиком, но не входим в цикл событий.
tk.Tk.mainloop = lambda self: None

from core import tray


class FakeKara:
    settings = {
        "ptt_key": "f9",
        "see_hotkey": "f10",
        "clip_hotkey": "f8",
        "chat_key": "v",
        "tts_volume": 0.8,
        "ptt_mouse": 4,
    }


tray.open_settings(FakeKara(), None)
print("диалог настроек собран без ошибок")

from core import apikey

try:
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    root.destroy()
    print("Tk-окно создаётся: ок")
except Exception as e:  # noqa: BLE001
    print("Tk-окно не создаётся:", e)
    sys.exit(2)
'@

Push-Location $AppDir
try {
  & $py -c $probe
  $code = $LASTEXITCODE
} finally {
  Pop-Location
}
if ($code -ne 0) { Write-Error "Диалоги не собираются (код $code)"; exit 1 }
Write-Host 'Диалоги настроек и ключа работоспособны' -ForegroundColor Green
exit 0
