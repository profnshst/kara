# Сборка Kara: стенд установщика + Godot-экспорт + Inno Setup.
#
#   pwsh -File build.ps1                     # полная сборка
#   pwsh -File build.ps1 -SkipInstaller      # только стенд и экспорт
#   pwsh -File build.ps1 -RefreshPython      # дополнительно обновить зависимости в комплектном Python
#
# Заменяет ручную сборку: раньше стенд собирался руками и отставал от исходников
# (в dist попадала версия без чата и чтения ссылок).
param(
  [string]$Godot = '',
  [string]$Iscc = '',
  [switch]$SkipExport,
  [switch]$SkipInstaller,
  [switch]$RefreshPython,
  # CUDA-библиотеки для ускорения распознавания на NVIDIA (~2 ГБ). По умолчанию
  # их нет: на машинах без NVIDIA это мёртвый груз, а ctranslate2 откатывается на CPU.
  [switch]$WithCuda,
  # Требовать модель распознавания говорящего. По умолчанию её отсутствие — только
  # предупреждение: голос это необязательная надстройка, без модели Кара тихо
  # работает как раньше. Для релиза с голосом собирайте с -RequireVoiceModel.
  [switch]$RequireVoiceModel,
  # Компонент локального голоса (F5-TTS, папка voice-local): чекпойнт 1,3 ГБ.
  # Без него Кара работает, но локальный голос недоступен — остаётся облако.
  [switch]$RequireVoiceTts,
  # Публичный релиз: из voice-local в поставку НЕ попадает личное — эталоны
  # голоса (*.wav, биометрия владельца), его личный словарь ударений
  # (models\stress-dict\personal.tsv) и чекпойнт F5, дообученный на голосе
  # владельца (model_1800_ema.pt). Компонент работает «из коробки»: без личного
  # он просто использует общий голос F5 (см. core/tts.py, LocalVoice.available).
  [switch]$PublicRelease,
  # Откуда взять чекпойнт F5, если он не лежит в репозитории (в git его нет).
  # По умолчанию — из установленного компонента на машине сборки.
  [string]$VoiceTtsModelDir = '',
  # Базовый Python с tkinter (папка, где лежат Lib\tkinter и tcl). Нужен, если
  # автопоиск не нашёл: embeddable-сборка идёт без tkinter, а диалоги «Настройка…»
  # и «API-ключ…» написаны на нём. Раньше подсказка звала этот ключ, а параметра
  # не существовало — теперь он есть.
  [string]$TkSource = ''
)

$ErrorActionPreference = 'Stop'
# Ни один дочерний Python в сборке не должен писать байткод: .pyc помнит пути
# сборочной машины (co_filename), а в поставке ему делать нечего.
$env:PYTHONDONTWRITEBYTECODE = '1'
$root = $PSScriptRoot
$stage = Join-Path $root 'installer\stage\Kara'
$version = (Get-Content (Join-Path $root 'VERSION') -Raw).Trim()

function Step($text) { Write-Host "`n=== $text" -ForegroundColor Cyan }

# --- инструменты ---
if (-not $Godot) {
  $cmd = Get-Command godot -ErrorAction SilentlyContinue
  if ($cmd) { $Godot = $cmd.Source }
  elseif (Test-Path 'D:\Tools\Godot\godot.exe') { $Godot = 'D:\Tools\Godot\godot.exe' }
}
if (-not $SkipExport) {
  if (-not $Godot -or -not (Test-Path -LiteralPath $Godot)) { throw "Не найден Godot (параметр -Godot)" }
}

if (-not $Iscc -and -not $SkipInstaller) {
  $candidates = @()
  $reg = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
                          'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
                          'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
          Where-Object { $_.DisplayName -like '*Inno Setup*' }
  foreach ($r in $reg) { if ($r.InstallLocation) { $candidates += (Join-Path $r.InstallLocation 'ISCC.exe') } }
  $candidates += "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
  $candidates += 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
  $candidates += 'C:\Program Files\Inno Setup 6\ISCC.exe'
  $Iscc = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
  if (-not $Iscc) { throw "Не найден ISCC.exe (Inno Setup 6). Укажите -Iscc" }
}

Step "Kara ${version}: подготовка"
# Остановку делают наши же скрипты. Они не гасят себя и вызывающего — иначе
# сборка обрывалась прямо на этом шаге с кодом -1 (нашлась беда на репетиции
# «новой машины», task-39/40). Свой PID передаём явно, а ошибку шага показываем
# строкой, а не молчаливым падением.
# Дерево разработки — своим скриптом (dev-ядро, окно, Godot); установленную
# копию — её же скриптом: её сторож живёт в другом корне, скрипт дерева его не
# видит, а он поднимал ядро прямо во время сборки.
$stopProblems = @()
$stopScripts = @(Join-Path $root 'scripts\stop_kara.ps1')
$installedStop = Join-Path $env:LOCALAPPDATA 'Programs\Kara\scripts\stop_kara.ps1'
if (Test-Path -LiteralPath $installedStop) { $stopScripts += $installedStop }
foreach ($stopScript in $stopScripts) {
  try {
    & $stopScript -CallerPid $PID | Out-Null
  } catch {
    $stopProblems += "$([IO.Path]::GetFileName($stopScript)): $($_.Exception.Message)"
  }
}
Start-Sleep -Milliseconds 500
if ($stopProblems.Count -gt 0) {
  Write-Warning ("Шаг остановки завершился с ошибкой: " + ($stopProblems -join '; '))
} else {
  # Будь мы погашены скриптом остановки, этой строки в build.log не было бы.
  Write-Host "Остановка выполнена, продолжаю сборку (PID $PID)" -ForegroundColor DarkGray
}

# --- стенд: чистим всё, кроме комплектного Python (это окружение, не исходники) ---
Step "Очистка стенда (python/ сохраняется)"
if (Test-Path -LiteralPath $stage) {
  Get-ChildItem -LiteralPath $stage -Force | Where-Object { $_.Name -ne 'python' } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
} else {
  New-Item -ItemType Directory -Force -Path $stage | Out-Null
}
New-Item -ItemType Directory -Force -Path (Join-Path $stage 'preview') | Out-Null

# --- исходники ---
Step "Копирование исходников ядра, скриптов и ресурсов"
Copy-Item (Join-Path $root 'core') $stage -Recurse -Force
Get-ChildItem (Join-Path $stage 'core') -Recurse -Directory -Filter '__pycache__' |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
Get-ChildItem (Join-Path $stage 'core') -Recurse -Include '*.pyc' |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
# В поставку идёт ТОЛЬКО assets\icon: ядру из assets нужна одна иконка трея
# (core/tray.py: assets/icon/tray_icon.png), а модель аватара (assets\models,
# 90 МБ) уже внутри PCK preview\Kara.exe — отдельной копией она ехала в {app}
# мёртвым грузом и раздувала установщик на ~90 МБ.
New-Item -ItemType Directory -Force -Path (Join-Path $stage 'assets') | Out-Null
Copy-Item (Join-Path $root 'assets\icon') (Join-Path $stage 'assets\icon') -Recurse -Force
Copy-Item (Join-Path $root 'VERSION') $stage -Force
Copy-Item (Join-Path $root '.env.example') $stage -Force
New-Item -ItemType Directory -Force -Path (Join-Path $stage 'scripts') | Out-Null
# Копируем прикладные скрипты поштучно, исключая питон-кэш: `Copy-Item
# app_scripts\*` тащил в поставку `__pycache__\watchdog_core.cpython-312.pyc`
# (он появляется от импортов на машине сборки, получателю не нужен).
Get-ChildItem -LiteralPath (Join-Path $root 'installer\app_scripts') -Force |
  Where-Object { $_.Name -ne '__pycache__' -and $_.Extension -notin '.pyc', '.pyo' } |
  ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $stage 'scripts') -Recurse -Force }
# Проверка: питон-кэша в поставке быть не должно.
$strayCache = @(Get-ChildItem -LiteralPath (Join-Path $stage 'scripts') -Recurse -Force -ErrorAction SilentlyContinue |
  Where-Object { $_.Name -eq '__pycache__' -or $_.Extension -in '.pyc', '.pyo' })
if ($strayCache.Count -gt 0) {
  throw ("В поставку попал питон-кэш: " + (($strayCache | ForEach-Object { $_.Name }) -join ', '))
}

# --- модель распознавания говорящего (ONNX, без PyTorch) ---
# Голос — необязательная надстройка: SpeechBrain-модель ECAPA лежит в поставке
# одним ONNX-файлом (сетевых вызовов в работе нет вообще). Если файла нет, Кара
# просто работает как раньше: core/voice_id.py сам сообщает «модуль не готов».
# Файл тянется скриптом scripts\fetch_voice_model.py и в git не коммитится.
Step "Модель распознавания говорящего"
$voiceSrc = Join-Path $root 'voice'
$voiceDst = Join-Path $stage 'voice'
New-Item -ItemType Directory -Force -Path $voiceDst | Out-Null
$voiceModel = Join-Path $voiceSrc 'ecapa.onnx'
if (Test-Path -LiteralPath $voiceModel) {
  Copy-Item -LiteralPath $voiceModel -Destination $voiceDst -Force
  foreach ($side in 'ecapa.onnx.sha256', 'model.json') {
    $from = Join-Path $voiceSrc $side
    if (Test-Path -LiteralPath $from) { Copy-Item -LiteralPath $from -Destination $voiceDst -Force }
  }
  $modelMb = (Get-Item -LiteralPath $voiceModel).Length / 1MB
  Write-Host ("Модель голоса в стенде: ecapa.onnx, {0:N1} МБ" -f $modelMb) -ForegroundColor Green
} elseif ($RequireVoiceModel) {
  throw "Нет модели распознавания говорящего: $voiceModel. Получите её командой: .venv\Scripts\python.exe scripts\fetch_voice_model.py --out voice\ecapa.onnx"
} else {
  Write-Warning "Модели распознавания говорящего нет — поставка выйдет без него (модуль тихо выключится)"
}

# --- компонент локального голоса (F5-TTS) ---
# --- uv для локального голоса ---
# У комплектного Python Кары вырезан модуль venv (проверено 02.12.2026:
# `python -m venv` → «No module named venv»), поэтому на машине без своего Python
# установка локального голоса падала с «нет компонентов Python» — живая жалоба
# владельца. Кладём в поставку uv: он сам скачает нужный CPython 3.12, создаст
# окружение и поставит пакеты — быстрее pip и без зависимостей от машины.
Step "uv для локального голоса"
$uvStage = Join-Path $stage 'tools'
New-Item -ItemType Directory -Force -Path $uvStage | Out-Null
$uvTarget = Join-Path $uvStage 'uv.exe'
$uvSource = ''
$localUv = Get-Command uv -ErrorAction SilentlyContinue
if ($localUv) { $uvSource = $localUv.Source }
if (-not $uvSource) {
  $wingetRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
  if (Test-Path -LiteralPath $wingetRoot) {
    $found = Get-ChildItem -LiteralPath $wingetRoot -Directory -Filter 'astral-sh.uv*' -ErrorAction SilentlyContinue |
      ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -Recurse -Filter 'uv.exe' -ErrorAction SilentlyContinue } |
      Select-Object -First 1
    if ($found) { $uvSource = $found.FullName }
  }
}
if ($uvSource -and (Test-Path -LiteralPath $uvSource)) {
  Copy-Item -LiteralPath $uvSource -Destination $uvTarget -Force
  Write-Host ("uv из этой машины: {0:N1} МБ" -f ((Get-Item -LiteralPath $uvTarget).Length / 1MB)) -ForegroundColor Green
} else {
  # На машине сборки uv может не стоять — скачиваем официальную сборку.
  $uvZip = Join-Path $env:TEMP 'kara-uv-windows.zip'
  $uvUrl = 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip'
  Write-Host "Скачиваю uv: $uvUrl"
  Invoke-WebRequest -Uri $uvUrl -OutFile $uvZip -UseBasicParsing
  Expand-Archive -LiteralPath $uvZip -DestinationPath $uvStage -Force
  $unpacked = Get-ChildItem -LiteralPath $uvStage -Recurse -Filter 'uv.exe' -ErrorAction SilentlyContinue |
    Select-Object -First 1
  if (-not $unpacked) { throw "В архиве uv нет uv.exe: $uvZip" }
  if ($unpacked.FullName -ne $uvTarget) { Move-Item -LiteralPath $unpacked.FullName -Destination $uvTarget -Force }
  Write-Host ("uv скачан: {0:N1} МБ" -f ((Get-Item -LiteralPath $uvTarget).Length / 1MB)) -ForegroundColor Green
}
if (-not (Test-Path -LiteralPath $uvTarget)) { throw 'uv.exe не попал в поставку — локальный голос не встанет «из коробки»' }

# Отдельная папка voice-local ставится в %LOCALAPPDATA%\Kara\voice-local, а не в {app}:
# там живут venv, модели и настройки — они переживают переустановку Кары.
# Чекпойнт F5 (1,3 ГБ) в git не хранится, поэтому берём его с машины сборки.
Step "Компонент локального голоса (voice-local)"
$voiceLocalSrc = Join-Path $root 'voice-local'
$voiceLocalStage = Join-Path $root 'installer\stage\VoiceLocal'
if (-not (Test-Path -LiteralPath $voiceLocalSrc)) { throw "Нет папки компонента: $voiceLocalSrc" }
if (Test-Path -LiteralPath $voiceLocalStage) { Remove-Item -LiteralPath $voiceLocalStage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $voiceLocalStage | Out-Null
# Только исходники: venv, логи, токен и кэш Python в поставку не идут.
Copy-Item -Path (Join-Path $voiceLocalSrc '*') -Destination $voiceLocalStage -Recurse -Force `
  -Exclude 'venv', 'logs', 'token.txt', 'config.json.broken', '__pycache__', '*.pyc', '*.pyo'
# Эталоны голоса (*.wav) — бинарные записи, в git их не храним (tests/test_voice_privacy.py).
# На машине сборки они лежат в установленном компоненте, поэтому недостающие берём оттуда:
# иначе чистая копия репозитория собрала бы поставку без эталонов и клон не заговорил бы.
$refDst = Join-Path $voiceLocalStage 'voice'
if ($PublicRelease) {
  # Публичный релиз: эталоны голоса из поставки и с машины сборки не берём.
  # Биометрия владельца (записи его голоса) в публичную поставку не выходит.
  if (Test-Path -LiteralPath $refDst) { Remove-Item -LiteralPath $refDst -Recurse -Force }
  Write-Host "PublicRelease: эталоны голоса (*.wav) в поставку не идут" -ForegroundColor Yellow
} else {
$refCount = @(Get-ChildItem -LiteralPath $refDst -Recurse -File -Filter '*.wav' -ErrorAction SilentlyContinue).Count
if ($refCount -eq 0) {
  $refSrc = Join-Path $env:LOCALAPPDATA 'Kara\voice-local\voice'
  if (Test-Path -LiteralPath $refSrc) {
    $copied = 0
    Get-ChildItem -LiteralPath $refSrc -Recurse -File -Filter '*.wav' | ForEach-Object {
      $rel = $_.FullName.Substring($refSrc.Length).TrimStart('\')
      $dst = Join-Path $refDst $rel
      # Split-Path не принимает -LiteralPath вместе с -Parent, а пути с [ ] ломают -Path.
      New-Item -ItemType Directory -Force -Path ([IO.Path]::GetDirectoryName($dst)) | Out-Null
      Copy-Item -LiteralPath $_.FullName -Destination $dst -Force
      $copied++
    }
    Write-Host ("Эталоны голоса из установленного компонента: {0} файлов" -f $copied) -ForegroundColor Green
  }
}
$refCount = @(Get-ChildItem -LiteralPath $refDst -Recurse -File -Filter '*.wav' -ErrorAction SilentlyContinue).Count
if ($refCount -eq 0) {
  if ($RequireVoiceTts) {
    throw "Нет эталонов голоса (*.wav) для клона. Положите их в voice-local\voice или установите компонент (папка $env:LOCALAPPDATA\Kara\voice-local)."
  }
  Write-Warning "Эталонов голоса нет — локальный клон не сможет подражать тембру"
}
}
$ckptName = 'model_1800_ema.pt'
$ckptDst = Join-Path $voiceLocalStage 'models\f5-ru'
if ($PublicRelease) {
  # Публичный релиз: этот чекпойнт — файнтюн НА ГОЛОСЕ владельца, то есть
  # биометрия. Ставим общий голос F5: пользователь скачает стандартный
  # чекпойнт через install.ps1, кара.iss его не кладёт вовсе.
  # vocab.txt ОСТАЁТСЯ: это словарь открытой модели, без него install.ps1
  # не сможет её скачать и поставить.
  Get-ChildItem -LiteralPath $ckptDst -File -Filter '*.pt' -ErrorAction SilentlyContinue |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
  Write-Host "PublicRelease: чекпойнт F5 (файнтюн владельца) в поставку не идёт" -ForegroundColor Yellow
} else {
$ckptCandidates = @()
if ($VoiceTtsModelDir) { $ckptCandidates += (Join-Path $VoiceTtsModelDir $ckptName) }
$ckptCandidates += (Join-Path $env:LOCALAPPDATA "Kara\voice-local\models\f5-ru\$ckptName")
$ckptCandidates += (Join-Path $voiceLocalSrc "models\f5-ru\$ckptName")
$ckptSrc = $ckptCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
New-Item -ItemType Directory -Force -Path $ckptDst | Out-Null
if ($ckptSrc) {
  Copy-Item -LiteralPath $ckptSrc -Destination (Join-Path $ckptDst $ckptName) -Force
  Write-Host ("Чекпойнт F5 в стенде: {0:N0} МБ" -f ((Get-Item -LiteralPath $ckptSrc).Length / 1MB)) -ForegroundColor Green
} elseif ($RequireVoiceTts) {
  throw "Нет чекпойнта F5 ($ckptName). Укажите -VoiceTtsModelDir или положите файл в voice-local\models\f5-ru\."
} else {
  Write-Warning "Чекпойнта F5 нет — поставка выйдет без локального голоса (останется облако)"
}
}
if ($PublicRelease) {
  # Публичный релиз: личный словарь ударений владельца не выходит (в репо
  # лежит нейтральный пример personal.tsv — он и остаётся в поставке; установленный
  # личный не подтягиваем вообще). На всякий случай убираем и wav-импорт Godot.
  $personalStage = Join-Path $voiceLocalStage 'models\stress-dict\personal.tsv'
  if (Test-Path -LiteralPath $personalStage) { Remove-Item -LiteralPath $personalStage -Force }
  Get-ChildItem -LiteralPath $voiceLocalStage -Recurse -Force -Filter '*.wav.import' -ErrorAction SilentlyContinue |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
  Write-Host "PublicRelease: личный словарь personal.tsv в поставку не идёт" -ForegroundColor Yellow
}
Get-ChildItem -LiteralPath $voiceLocalStage -Recurse -Force -ErrorAction SilentlyContinue |
  Where-Object { $_.Name -eq '__pycache__' -or $_.Extension -in '.pyc', '.pyo' } |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

# --- Godot-экспорт ---
if (-not $SkipExport) {
  Step "Экспорт Godot в стенд ($Godot)"
  $target = Join-Path $stage 'preview\Kara.exe'
  if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Force }
  # Версия — в ресурсы Kara.exe: без неё свойства файла пустые, и сборки не
  # отличить (поддержка, антивирус, скрипты). Источник по-прежнему один — VERSION:
  # подставляем её в export_presets.cfg и возвращаем исходник в finally, чтобы
  # прерванная сборка не оставила файл изменённым.
  $presets = Join-Path $root 'export_presets.cfg'
  $presetsBackup = Join-Path $env:TEMP ('kara_export_presets_{0}.cfg' -f $PID)
  Copy-Item -LiteralPath $presets -Destination $presetsBackup -Force
  $export = $null
  try {
    $presetText = Get-Content -LiteralPath $presets -Raw
    $presetText = $presetText -replace 'application/file_version="[^"]*"', ('application/file_version="{0}"' -f $version)
    $presetText = $presetText -replace 'application/product_version="[^"]*"', ('application/product_version="{0}"' -f $version)
    Set-Content -LiteralPath $presets -Value $presetText -NoNewline -Encoding UTF8
    # Start-Process -Wait -PassThru: код возврата берём у процесса, а не из
    # $LASTEXITCODE (он не выставляется, когда скрипт работает в конвейере).
    # Аргументы — одной строкой с кавычками: массив Start-Process склеивает
    # пробелами и сам кавычек не ставит, а путь с пробелами («C:\Мои документы\Кара»)
    # иначе разваливается на аргументы.
    $exportArgs = '--headless --path "{0}" --export-release "Windows" "{1}"' -f $root, $target
    $export = Start-Process -FilePath $Godot -Wait -PassThru -NoNewWindow -ArgumentList $exportArgs
  } finally {
    Copy-Item -LiteralPath $presetsBackup -Destination $presets -Force
    Remove-Item -LiteralPath $presetsBackup -Force -ErrorAction SilentlyContinue
  }
  if ($null -eq $export -or $export.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $target)) {
    $code = if ($null -eq $export) { 'н/д' } else { $export.ExitCode }
    throw "Экспорт Godot не удался (код $code)"
  }
  Write-Host ("Kara.exe: {0:N0} МБ" -f ((Get-Item -LiteralPath $target).Length / 1MB))
}

# --- комплектный Python ---
Step "Проверка комплектного Python"
$py = Join-Path $stage 'python\python.exe'
if (-not (Test-Path -LiteralPath $py)) { throw "В стенде нет python\python.exe" }
if ($RefreshPython) {
  # В embeddable-сборке Python НЕТ pip (проверено: «No module named pip»), поэтому
  # ставим зависимости pip'ом окружения разработки в site-packages стенда. Так же
  # обновляются и колёса: lxml для python-docx, et-xmlfile для openpyxl и прочее.
  $devPy = Join-Path $root '.venv\Scripts\python.exe'
  if (-not (Test-Path -LiteralPath $devPy)) { throw "Нет окружения разработки: $devPy" }
  & $devPy -m pip install --no-warn-script-location --upgrade --no-compile `
    --target (Join-Path $stage 'python\Lib\site-packages') -r (Join-Path $root 'requirements.txt')
  if ($LASTEXITCODE -ne 0) { throw 'pip install в комплектный Python не удался' }
  if ($WithCuda) {
    Step "CUDA для распознавания (опция -WithCuda, ~2 ГБ)"
    & $devPy -m pip install --no-warn-script-location --upgrade --no-compile `
      --target (Join-Path $stage 'python\Lib\site-packages') nvidia-cublas-cu12 nvidia-cudnn-cu12
    if ($LASTEXITCODE -ne 0) { throw 'pip install CUDA-библиотек не удался' }
  }
  # pip с --target старую версию НЕ удаляет: её метаданные остаются рядом, и
  # `importlib.metadata` показывает СТАРУЮ версию при уже новом коде (проверено
  # 30.11.2026: edge-tts — код 7.4.1, метаданные 7.3.1; таких пакетов было 14).
  # Это и мусор в поставке, и враньё в диагностике, поэтому осиротевшие
  # метаданные убираем: на каждое имя остаётся самая свежая запись.
  $site = Join-Path $stage 'python\Lib\site-packages'
  $orphans = @()
  Get-ChildItem -LiteralPath $site -Directory -Filter '*.dist-info' |
    Group-Object { $_.Name -replace '-\d.*$', '' } |
    Where-Object { $_.Count -gt 1 } |
    ForEach-Object {
      $keep = $_.Group | Sort-Object LastWriteTime -Descending | Select-Object -First 1
      $orphans += ($_.Group | Where-Object { $_.FullName -ne $keep.FullName })
    }
  if ($orphans.Count -gt 0) {
    Write-Host ("Осиротевшие метаданные: убираю {0}" -f $orphans.Count)
    $orphans | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
  }
}
& $py -c "import PIL, pystray, edge_tts, faster_whisper, websockets, openai, sounddevice, docx, openpyxl, pypdf, pypdfium2, onnxruntime, sherpa_onnx, numpy, soundfile, uiautomation, deepseek_harness; print('зависимости ок')"
if ($LASTEXITCODE -ne 0) { throw 'В комплектном Python не хватает зависимостей (запустите build.ps1 -RefreshPython)' }
# Модель голоса — отдельная проверка: файл может отсутствовать (тогда модуль
# распознавания говорящего просто выключен), но если он есть, движок обязан
# импортироваться комплектным Python.
$stageModel = Join-Path $stage 'voice\ecapa.onnx'
if (Test-Path -LiteralPath $stageModel) {
  & $py -c "import sys; sys.path.insert(0, r'$stage'); from core import voice_engine_onnx as e; ep = e.find_model(); assert ep is not None, 'модель не найдена движком'; print('движок голоса видит модель:', ep.name)"
  if ($LASTEXITCODE -ne 0) { throw 'Комплектный Python не видит модель распознавания говорящего' }
}

# Байткод, снятый при сборке, помнит пути сборочной машины (co_filename в .pyc) —
# в поставке ему делать нечего: получатель увидел бы в ней F:\Кара\.venv\...
# (pip тоже компилирует .pyc, поэтому он ставится с --no-compile и подчищается тут).
$pyc = @(Get-ChildItem (Join-Path $stage 'python') -Recurse -File -ErrorAction SilentlyContinue |
  Where-Object { $_.Extension -eq '.pyc' })
foreach ($item in $pyc) { Remove-Item -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue }
Get-ChildItem (Join-Path $stage 'python') -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host ("Байткод в поставке: удалено {0} файлов" -f $pyc.Count)

# --- tkinter в комплектном Python ---
# Embeddable-сборка Python идёт без tkinter, а диалоги «Настройка…» и «API-ключ…»
# написаны на нём: без этих файлов пункт меню молча ничего не делал (ровно так и
# было: настройки «не открывались»).
Step "Комплектация tkinter"
$devPy = Join-Path $root '.venv\Scripts\python.exe'
# Ищем интерпретатор, у которого реально есть Lib\tkinter: у venv sys.prefix
# указывает на сам venv, а tkinter лежит в базовом Python (sys.base_prefix).
$basePrefix = $TkSource
if (-not $basePrefix) {
  $basePrefix = (& $devPy -c "import sys, os; cands=[sys.base_prefix, sys.prefix, os.path.dirname(sys.executable), os.path.dirname(os.path.dirname(sys.executable))]; print(next((c for c in cands if c and os.path.isdir(os.path.join(c, 'Lib', 'tkinter'))), ''))").Trim()
}
if (-not $basePrefix -or -not (Test-Path -LiteralPath $basePrefix)) {
  throw "Не найден Python с tkinter (base_prefix='$basePrefix'). Установите tkinter или укажите -TkSource"
}
$stagePy = Join-Path $stage 'python'
$tkSources = @(
  @{ From = (Join-Path $basePrefix 'Lib\tkinter'); To = (Join-Path $stagePy 'Lib\tkinter'); Dir = $true },
  @{ From = (Join-Path $basePrefix 'tcl');         To = (Join-Path $stagePy 'tcl');         Dir = $true }
)
foreach ($item in $tkSources) {
  if (-not (Test-Path -LiteralPath $item.From)) { throw "Нет исходника tkinter: $($item.From)" }
  # Копируем «начисто»: Copy-Item каталога в существующий каталог вкладывает его
  # внутрь (Lib\tkinter\tkinter), и при повторных сборках вложенность растёт.
  if (Test-Path -LiteralPath $item.To) { Remove-Item -LiteralPath $item.To -Recurse -Force }
  Copy-Item -LiteralPath $item.From -Destination $item.To -Recurse -Force
}
foreach ($dll in '_tkinter.pyd', 'tcl86t.dll', 'tk86t.dll', 'zlib1.dll') {
  $from = Join-Path $basePrefix ('DLLs\' + $dll)
  if (Test-Path -LiteralPath $from) { Copy-Item -LiteralPath $from -Destination (Join-Path $stagePy $dll) -Force }
}
# Каталог Lib должен быть в путях поиска embeddable-сборки, иначе пакет tkinter
# из python312.zip не найдётся (там лежит только урезанная стандартная библиотека).
$pth = Get-ChildItem -LiteralPath $stagePy -Filter 'python*._pth' | Select-Object -First 1
if (-not $pth) { throw 'В комплектном Python нет файла python*._pth' }
$pthLines = @(Get-Content -LiteralPath $pth.FullName)
if ($pthLines -notcontains 'Lib') {
  $pthLines = @($pthLines | Where-Object { $_ -ne 'import site' }) + @('Lib', 'import site')
  Set-Content -LiteralPath $pth.FullName -Value $pthLines -Encoding ASCII
}
& $py -c "import tkinter; print('tkinter ок', tkinter.TkVersion)"
if ($LASTEXITCODE -ne 0) { throw 'tkinter не импортируется в комплектном Python после комплектации' }

# --- проверка стенда ---
Step "Проверка соответствия стенда исходникам"
& (Join-Path $root 'scripts\verify_stage.ps1')
if ($LASTEXITCODE -ne 0) { throw 'Стенд не прошёл проверку' }

# Последняя уборка перед упаковкой: проверки выше тоже запускают Python, а он мог
# оставить байткод (несмотря на PYTHONDONTWRITEBYTECODE у уже собранных пакетов).
$pycLeft = @(Get-ChildItem (Join-Path $stage 'python') -Recurse -File -ErrorAction SilentlyContinue |
  Where-Object { $_.Extension -eq '.pyc' })
foreach ($item in $pycLeft) { Remove-Item -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue }
Get-ChildItem (Join-Path $stage 'python') -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
if ($pycLeft.Count -gt 0) { Write-Host ("Убрано байткода перед упаковкой: {0}" -f $pycLeft.Count) }
# И исходники ядра: тот же смысл — в поставке не должно быть чужих путей.
Get-ChildItem (Join-Path $stage 'core') -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

# --- установщик ---
if (-not $SkipInstaller) {
  Step "Inno Setup: KaraSetup-$version.exe"
  & $Iscc "/DMyAppVersion=$version" (Join-Path $root 'installer\kara.iss')
  if ($LASTEXITCODE -ne 0) { throw "ISCC завершился с кодом $LASTEXITCODE" }
  $setup = Join-Path $root "dist\KaraSetup-$version.exe"
  if (-not (Test-Path -LiteralPath $setup)) { throw "Установщик не создан: $setup" }
  $hash = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash
  Write-Host ("`nГотово: {0}" -f $setup) -ForegroundColor Green
  Write-Host ("Размер: {0:N0} МБ" -f ((Get-Item -LiteralPath $setup).Length / 1MB))
  Write-Host "SHA256: $hash"
  "$hash  KaraSetup-$version.exe" | Set-Content -Path (Join-Path $root "dist\KaraSetup-$version.exe.sha256") -Encoding ASCII
}
Write-Host "`nСборка завершена." -ForegroundColor Green
