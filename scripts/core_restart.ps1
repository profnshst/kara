$ErrorActionPreference = 'SilentlyContinue'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -match 'core\.main' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
foreach ($i in 1..50) {
  if (-not (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 200
}
Start-Process -FilePath "F:\Кара\.venv\Scripts\python.exe" -ArgumentList "-u", "-m", "core.main" -WorkingDirectory "F:\Кара" -WindowStyle Hidden -RedirectStandardOutput "F:\Кара\core.log" -RedirectStandardError "F:\Кара\core.err.log"
foreach ($i in 1..150) {
  if (Get-NetTCPConnection -LocalPort 9876 -State Listen -ErrorAction SilentlyContinue) { break }
  Start-Sleep -Milliseconds 200
}
Write-Output "core up"
