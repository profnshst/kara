# Проверка целостности стенда установщика: исходники ядра в stage должны
# побайтно совпадать с рабочим деревом. Падает с ненулевым кодом при расхождении.
#
#   pwsh -File scripts\verify_stage.ps1
$ErrorActionPreference = 'Stop'
# Проверка запускает комплектный Python (tkinter, библиотеки документов). Без этого
# запрета он оставляет в стенде .pyc с путями нашей машины — и следующая сборка
# уносит их в установщик (живая находка 10.11.2026: 416 файлов с путём F:\Кара).
$env:PYTHONDONTWRITEBYTECODE = '1'
$root = Split-Path -Parent $PSScriptRoot
$stage = Join-Path $root 'installer\stage\Kara'
$problems = @()

if (-not (Test-Path -LiteralPath $stage)) {
  Write-Error "Нет стенда: $stage (сначала build.ps1)"
  exit 1
}

# 1. Ядро: хеши файлов
$srcFiles = Get-ChildItem (Join-Path $root 'core') -File | Where-Object { $_.Extension -in '.py', '.ps1' }
foreach ($f in $srcFiles) {
  $dst = Join-Path $stage ('core\' + $f.Name)
  if (-not (Test-Path -LiteralPath $dst)) {
    $problems += "нет в стенде: core\$($f.Name)"
    continue
  }
  $a = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
  $b = (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash
  if ($a -ne $b) { $problems += "расходится: core\$($f.Name)" }
}

# 2. Лишние файлы ядра в стенде (старьё)
foreach ($f in (Get-ChildItem (Join-Path $stage 'core') -File | Where-Object { $_.Extension -in '.py', '.ps1' } -ErrorAction SilentlyContinue)) {
  if (-not (Test-Path -LiteralPath (Join-Path $root ('core\' + $f.Name)))) {
    $problems += "лишний файл в стенде: core\$($f.Name)"
  }
}
if (Test-Path -LiteralPath (Join-Path $stage 'core\__pycache__')) {
  $problems += 'в стенде остался core\__pycache__ (старый байткод)'
}

# 3. Обязательные артефакты
$required = @(
  'preview\Kara.exe',
  'python\python.exe',
  'python\pythonw.exe',
  'scripts\start_kara.ps1',
  'scripts\stop_kara.ps1',
  'scripts\watchdog_core.py',
'scripts\kara_launch.vbs',
  'scripts\set_key.py',
  'scripts\prepare_office.py',
  # uv — обязателен: у комплектного Python нет модуля venv, и без uv локальный
  # голос не встаёт на машине без своего Python (жалоба владельца 02.12.2026).
  'tools\uv.exe',
  'VERSION',
  'assets\icon\tray_icon.png',
  'assets\icon\kara.ico'
)
foreach ($rel in $required) {
  if (-not (Test-Path -LiteralPath (Join-Path $stage $rel))) { $problems += "нет обязательного файла: $rel" }
}

# 3.5. tkinter: без него в установленной сборке молча не открывались
# «Настройка…» и «API-ключ…» (embeddable-сборка Python идёт без него).
$stagePy = Join-Path $stage 'python\python.exe'
foreach ($rel in 'python\Lib\tkinter\__init__.py', 'python\tcl\tcl8.6', 'python\_tkinter.pyd') {
  if (-not (Test-Path -LiteralPath (Join-Path $stage $rel))) { $problems += "нет файла tkinter: $rel" }
}
if (Test-Path -LiteralPath $stagePy) {
  & $stagePy -c "import tkinter" 2>$null
  if ($LASTEXITCODE -ne 0) { $problems += 'tkinter не импортируется в комплектном Python — диалоги настроек не откроются' }
  & $stagePy -c "import _tkinter" 2>$null
  if ($LASTEXITCODE -ne 0) { $problems += '_tkinter не импортируется в комплектном Python' }
  # 3.6. Документы: без этих библиотек Кара не читает и не создаёт документы,
  # а кнопка «Добавить файл» молча отвечает «формат не читаю».
  & $stagePy -c "import docx, openpyxl, pypdf" 2>$null
  if ($LASTEXITCODE -ne 0) { $problems += 'нет библиотек документов (python-docx/openpyxl/pypdf) — вложения не читаются' }
}

# 4. Версия стенда = версия проекта
$vSrc = (Get-Content (Join-Path $root 'VERSION') -Raw).Trim()
$vStageFile = Join-Path $stage 'VERSION'
$vStage = if (Test-Path -LiteralPath $vStageFile) { (Get-Content $vStageFile -Raw).Trim() } else { '' }
if ($vSrc -ne $vStage) { $problems += "версия стенда '$vStage' != версии проекта '$vSrc'" }

# 5. В стенде не должно быть открытого .env с ключом
$envFile = Join-Path $stage '.env'
if (Test-Path -LiteralPath $envFile) {
  if (Select-String -LiteralPath $envFile -Pattern 'sk-[A-Za-z0-9_\-]{20,}' -Quiet) {
    $problems += 'в стенде .env содержит ключ в открытом виде'
  }
}

# 6. Настройки окна должны быть упакованы в PCK (иначе в сборке теряются)
$exe = Join-Path $stage 'preview\Kara.exe'
if (Test-Path -LiteralPath $exe) {
  $len = (Get-Item -LiteralPath $exe).Length
  $tail = [Math]::Min(8MB, $len)
  # Читаем ТОЛЬКО хвост потоком: весь Kara.exe (~140 МБ) в память не тянем —
  # ищем подпись упакованных настроек в конце PCK.
  $stream = [System.IO.File]::OpenRead($exe)
  try {
    [void]$stream.Seek($len - $tail, [System.IO.SeekOrigin]::Begin)
    $buffer = [byte[]]::new($tail)
    # FileStream вправе вернуть меньше запрошенного, поэтому добираем в цикле:
    # одиночный Read мог оставить подпись за пределами прочитанного и дать
    # ложное «в PCK нет preview/settings.cfg» (нашлось инспекцией 11.11.2026).
    $read = 0
    while ($read -lt $tail) {
      $got = $stream.Read($buffer, $read, $tail - $read)
      if ($got -le 0) { break }
      $read += $got
    }
  } finally {
    $stream.Dispose()
  }
  $text = [System.Text.Encoding]::ASCII.GetString($buffer, 0, $read)
  if (-not $text.Contains('settings.cfg')) {
    $problems += 'в PCK нет preview/settings.cfg — настройки окна не сохранятся в сборке'
  }
}

if ($problems.Count -gt 0) {
  Write-Host 'СТЕНД НЕ ГОТОВ:' -ForegroundColor Red
  $problems | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
  exit 1
}

Write-Host "Стенд проверен: ядро совпадает с исходниками, версия $vSrc, обязательные файлы на месте." -ForegroundColor Green
exit 0
