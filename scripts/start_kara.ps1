$env:PYTHONIOENCODING = "utf-8"
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { ($_.ExecutablePath -like "F:\Кара\.venv\*") -or ($_.CommandLine -like "*core.main*") } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name = 'godot.exe'" |
    Where-Object { $_.CommandLine -like "*preview.tscn*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
foreach ($i in 1..50) {
    $py = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object { ($_.ExecutablePath -like "F:\Кара\.venv\*") -or ($_.CommandLine -like "*core.main*") }
    $gd = Get-CimInstance Win32_Process -Filter "Name = 'godot.exe'" | Where-Object { $_.CommandLine -like "*preview.tscn*" }
    if (-not $py -and -not $gd) { break }
    Start-Sleep -Milliseconds 200
}
foreach ($i in 1..50) {
    if (-not (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 200
}
Start-Process -FilePath "F:\Кара\.venv\Scripts\python.exe" -ArgumentList "-u", "-m", "core.main" -WorkingDirectory "F:\Кара" -WindowStyle Hidden -RedirectStandardOutput "F:\Кара\core.log" -RedirectStandardError "F:\Кара\core.err.log"
foreach ($i in 1..150) {
    if (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue) { break }
    Start-Sleep -Milliseconds 200
}
Start-Sleep -Seconds 3
Start-Process -FilePath "godot" -ArgumentList "--path", "F:\Кара", "res://preview/preview.tscn"
