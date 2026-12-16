#define MyAppName "Kara"
#ifndef MyAppVersion
  #define MyAppVersion "1.1.0"
#endif

[Setup]
AppId={{D4A91C0E-8B7F-4E52-9C3A-1F6B5E0A2D77}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
PrivilegesRequired=lowest
; Поставка 64-битная (внутри комплектный Python x64) и требует Windows 10+.
; Без этих строк установка «пройдёт» и на 32-битной Windows, а приложение не
; запустится: человек получит непонятную ошибку вместо честного отказа.
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=KaraSetup-{#MyAppVersion}
SetupIconFile=..\assets\icon\kara.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\preview\Kara.exe
CloseApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
russian.AutostartDesc=Запускать Кара при входе в Windows
english.AutostartDesc=Start Kara when Windows starts
russian.AdditionalGroup=Дополнительно:
english.AdditionalGroup=Additional:
russian.RunKara=Запустить Кара
english.RunKara=Launch Kara
russian.RunVoiceLocal=Установить локальный голос (скачивание ~10 ГБ, 10–20 минут)
english.RunVoiceLocal=Install local voice (~10 GB download, 10–20 minutes)
russian.RunOffice=Подготовить офисный движок для Word/Excel (скачивание ~300 МБ, один раз)
english.RunOffice=Prepare the office engine for Word/Excel (~300 MB download, once)
russian.RunStt=Подготовить распознавание речи (скачивание ~500 МБ, один раз)
english.RunStt=Prepare speech recognition (~500 MB download, once)
russian.StatusHarness=Ставлю движок Harness...
english.StatusHarness=Installing the Harness engine...
russian.KeyPageTitle=API-ключ ZvenoAI
english.KeyPageTitle=ZvenoAI API key
russian.KeyPageSubtitle=Кара отвечает через нейросеть ZvenoAI (сейчас — DeepSeek V4.1 Flash).
english.KeyPageSubtitle=Kara answers through the ZvenoAI neural network (currently DeepSeek V4.1 Flash).
russian.KeyPageDesc=Вставьте ваш API-ключ с zveno.ai (формат sk-...). Ключ будет зашифрован средствами Windows и сохранён только в вашей учётной записи (%LOCALAPPDATA%\Kara\key.bin). Если ключ уже введён ранее, поле можно оставить пустым.
english.KeyPageDesc=Paste your API key from zveno.ai (format sk-...). The key is encrypted with Windows tools and stored only in your account (%LOCALAPPDATA%\Kara\key.bin). If you already entered a key before, you may leave this field empty.
russian.KeyPageField=API-ключ ZvenoAI:
english.KeyPageField=ZvenoAI API key:
russian.AlreadyInstalled=Установлена версия Кары %1. Этот установщик — версия %2: она не новее, обновлять нечего. Если нужно переустановить, сначала удалите Кару («Параметры → Приложения»).
english.AlreadyInstalled=Kara version %1 is already installed. This installer is version %2: it is not newer, so there is nothing to update. To reinstall, uninstall Kara first (Settings → Apps).
russian.KeySaveFailed=Не удалось сохранить API-ключ в защищённое хранилище Windows. Кара установится, но отвечать не сможет. Введите ключ вручную: правый клик по значку Кары возле часов → «API-ключ…». Файл с ключом лежит здесь: %1
english.KeySaveFailed=Could not save the API key to the Windows secure storage. Kara will be installed but will not be able to answer. Enter the key manually: right-click the Kara icon near the clock → "API key…". The key file is here: %1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "{cm:AutostartDesc}"; GroupDescription: "{cm:AdditionalGroup}"; Flags: unchecked

[Files]
Source: "stage\Kara\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
; Помощник остановки живёт во временном каталоге установщика и в {app} не попадает.
Source: "update_stop.ps1"; DestDir: "{tmp}"; Flags: dontcopy
; --- Компонент локального голоса (F5-TTS) ---------------------------------
; Ставится НЕ в {app}, а в данные пользователя: папка переживает переустановку
; Кары, как память и настройки. Чекпойнт F5 (1,3 ГБ) кладёт build.ps1 в
; stage\VoiceLocal\models; если его там нет, установщик всё равно собирается
; (skipifsourcedoesntexist), а install.ps1 затем честно скажет, чего не хватает.
; config.json владельца и веса моделей (*.pt), токен службы и личный словарь
; ударений personal.tsv НЕ перезаписываем: настройки голоса и словарь владельца
; не должны слетать при обновлении, а 1,3 ГБ — качаться заново.
Source: "stage\VoiceLocal\*"; DestDir: "{localappdata}\Kara\voice-local"; Excludes: "config.json,token.txt,*.pt,personal.tsv"; Flags: recursesubdirs createallsubdirs ignoreversion skipifsourcedoesntexist
Source: "stage\VoiceLocal\config.json"; DestDir: "{localappdata}\Kara\voice-local"; Flags: onlyifdoesntexist skipifsourcedoesntexist
; Сжатие чекпойнта F5 (*.pt) оставлено общим (lzma2/max): файл уже сжат, выигрыш
; от сжатия всего ~8%, зато сборка дороже на ~5 минут. Пробовали отключать сжатие
; точечно (nocompression) — установщик вырос с 1401 до 1566 МБ, а размер важнее
; скорости сборки: его отдают людям. Нужна быстрая сборка — верни в строку ниже
; `nocompression solidbreak` (одна правка).
Source: "stage\VoiceLocal\models\*.pt"; DestDir: "{localappdata}\Kara\voice-local\models"; Flags: recursesubdirs createallsubdirs onlyifdoesntexist skipifsourcedoesntexist

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "wscript.exe"; Parameters: "//B //Nologo ""{app}\scripts\kara_launch.vbs"" ""{app}\scripts\start_kara.ps1"""; IconFilename: "{app}\assets\icon\kara.ico"; Comment: "Кара — голосовой ассистент"
Name: "{autodesktop}\{#MyAppName}"; Filename: "wscript.exe"; Parameters: "//B //Nologo ""{app}\scripts\kara_launch.vbs"" ""{app}\scripts\start_kara.ps1"""; IconFilename: "{app}\assets\icon\kara.ico"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#MyAppName}"; ValueData: "wscript.exe //B //Nologo ""{app}\scripts\kara_launch.vbs"" ""{app}\scripts\start_kara.ps1"""; Flags: uninsdeletevalue; Tasks: autostart
; Служба локального голоса поднимается при входе в Windows — всегда, без галочки:
; без неё Кара на новом компьютере ответит встроенным голосом вместо клона.
; Файл запуска лежит в папке компонента, загрузка окружения — в его start.ps1.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "KaraVoiceLocal"; ValueData: "wscript.exe //B //Nologo ""{localappdata}\Kara\voice-local\voice_launch.vbs"""; Flags: uninsdeletevalue

[Run]
Filename: "wscript.exe"; Parameters: "//B //Nologo ""{app}\scripts\kara_launch.vbs"" ""{app}\scripts\start_kara.ps1"""; Description: "{cm:RunKara}"; Flags: postinstall skipifsilent runasoriginaluser nowait
; Зависимости компонента голоса (torch с CUDA, coqui-tts, f5-tts, ruaccent —
; около 10 ГБ) ставятся ПОСЛЕ установки и отдельным окном: визард не должен
; висеть 10–20 минут. Ставит uv из поставки Кары: он сам скачает нужный
; CPython 3.12, поэтому свой Python на машине НЕ нужен — иначе у людей без
; Python локальный голос не поднимался («нет компонентов Python», 02.12.2026).
; Комплектный Python оставлен запасным вариантом. runasoriginaluser — окружение
; и автозапуск службы живут в профиле пользователя, а не в администратора.
; Шелл выбираем в [Code]: pwsh 7, а если его нет — Windows PowerShell.
Filename: "pwsh.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{localappdata}\Kara\voice-local\install.ps1"" -UvPath ""{app}\tools\uv.exe"" -BundledPython ""{app}\python\python.exe"""; Description: "{cm:RunVoiceLocal}"; Flags: postinstall skipifsilent runasoriginaluser nowait skipifdoesntexist; Check: HasPowerShellSeven
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{localappdata}\Kara\voice-local\install.ps1"" -UvPath ""{app}\tools\uv.exe"" -BundledPython ""{app}\python\python.exe"""; Description: "{cm:RunVoiceLocal}"; Flags: postinstall skipifsilent runasoriginaluser nowait; Check: HasNoPowerShellSeven
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\scripts\install_harness.ps1"" -InstallDir ""{app}"" -DataDir ""{localappdata}\Kara"""; StatusMsg: "{cm:StatusHarness}"; Flags: runhidden
; Локальный офисный движок (Word/Excel: формулы, PDF, страницы) скачивается при
; ПЕРВОМ обращении, и это выглядело как «Кара зависла» (жалоба владельца
; 30.11.2026: «тупит в Word и Excel»). Готовим заранее, отдельной задачей: отказ
; ничего не ломает — движок скачается при первом обращении, как раньше.
Filename: "{app}\python\python.exe"; Parameters: """{app}\scripts\prepare_office.py"""; Description: "{cm:RunOffice}"; Flags: postinstall skipifsilent runasoriginaluser nowait skipifdoesntexist
; Модель распознавания речи (~500 МБ) качалась при ПЕРВОМ обращении к Каре, и
; первый разговор начинался с ожидания. Готовим заранее, отдельной задачей;
; отказ ничего не ломает — модель скачается при первом обращении, как раньше.
Filename: "{app}\python\python.exe"; Parameters: """{app}\scripts\prepare_stt.py"""; Description: "{cm:RunStt}"; Flags: postinstall skipifsilent runasoriginaluser nowait skipifdoesntexist

[InstallDelete]
; Модель аватара раньше лежала и в {app} (90 МБ) — теперь она только внутри PCK
; preview\Kara.exe. Файлы прежних установок установщик сам не убирает (он копирует
; поверх, а [UninstallDelete] при обновлении не срабатывает), поэтому чистим явно:
; иначе лишние 90 МБ остались бы на каждой уже установленной копии.
Type: filesandordirs; Name: "{app}\assets\models"
; Байткод компонента локального голоса. В __pycache__ после переименований и
; удалённых модулей остаётся СТАРЫЙ код, и Python может подхватить именно его.
; Каталоги с байткодом удалять безопасно — они создаются заново при запуске.
; Ни config.json, ни token.txt, ни эталоны голоса (*.wav) здесь нет: это данные
; владельца, они не должны исчезать при обновлении.
Type: filesandordirs; Name: "{localappdata}\Kara\voice-local\__pycache__"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
; {localappdata}\Kara\voice-local здесь НЕТ намеренно: это данные пользователя
; (настройки голоса, эталоны, веса моделей 1,3 ГБ), как и %LOCALAPPDATA%\Kara.
; Удаление Кары не должно их уносить: переустановка идёт поверх, а модель не
; качается заново.

[Code]
var
  KeyPage: TInputQueryWizardPage;
  { Автозапуск: трогал ли владелец галочку в мастере и где она в списке задач. }
  AutostartTouched: Boolean;
  AutostartIndex: Integer;

const
  EnvKeyPrefix = 'ZVENOAI_API_KEY=';
  RunKeyPath = 'Software\Microsoft\Windows\CurrentVersion\Run';
  AutostartMarkerName = 'autostart.state';

function PythonExe(): String;
begin
  Result := ExpandConstant('{app}\python\pythonw.exe');
  if not FileExists(Result) then
    Result := ExpandConstant('{app}\python\python.exe');
end;

{ --- версия и обновление поверх работающей Кары -------------------------- }

function VersionPart(var S: String): Integer;
var
  I: Integer;
  Tok: String;
begin
  { Отрезает от S ведущее число и возвращает его (пустая позиция — 0). }
  Result := 0;
  Tok := '';
  I := 1;
  while (I <= Length(S)) and (Pos(S[I], '0123456789') > 0) do
  begin
    Tok := Tok + S[I];
    Inc(I);
  end;
  if I <= Length(S) then
    Delete(S, 1, I)
  else
    S := '';
  { Разделитель между компонентами («.») пропускаем один за раз. }
  if (S <> '') and (Pos(S[1], '0123456789') = 0) then
    Delete(S, 1, 1);
  if Tok <> '' then
    Result := StrToIntDef(Tok, 0);
end;

function CompareVersions(const A, B: String): Integer;
var
  A1, B1: String;
  I, PA, PB: Integer;
begin
  { <0 — A старее, 0 — равны, >0 — A новее. Первые 4 числовых компонента;
    «1.9» против «1.9.0» считаются равными. }
  Result := 0;
  A1 := Trim(A);
  B1 := Trim(B);
  for I := 1 to 4 do
  begin
    PA := VersionPart(A1);
    PB := VersionPart(B1);
    if PA < PB then
    begin
      Result := -1;
      Exit;
    end;
    if PA > PB then
    begin
      Result := 1;
      Exit;
    end;
  end;
end;

function UninstallKey(): String;
begin
  Result := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' +
    ExpandConstant('{#SetupSetting("AppId")}') + '_is1';
end;

function GetInstalledVersion(): String;
var
  Ver: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, UninstallKey(), 'DisplayVersion', Ver) then
    Result := Trim(Ver);
end;

function GetAppDir(): String;
var
  Dir: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, UninstallKey(), 'InstallLocation', Dir) then
    Result := Trim(Dir);
  if Result = '' then
    Result := ExpandConstant('{app}');
end;

{ InstallLocation в реестре пишется с обратным слэшем на конце. Если передать
  такой путь в кавычках, Windows считает "\" перед кавычкой экранированием и
  обрезает путь до "...\Kara" — помощник его не находит и молча ничего не
  гасит, а установка падает на заблокированном файле. Поэтому хвостовые
  обратные слэши и кавычки срезаем до передачи. }
function NormalizeDir(const S: String): String;
var
  T: String;
begin
  T := Trim(S);
  while (Length(T) > 0) and ((T[Length(T)] = '\') or (T[Length(T)] = '"')) do
    Delete(T, Length(T), 1);
  if (Length(T) = 2) and (T[2] = ':') then
    T := T + '\';
  Result := T;
end;
procedure StopInstalledKara();
var
  ResultCode: Integer;
  AppDir: String;
begin
  AppDir := NormalizeDir(GetAppDir());
  if not DirExists(AppDir) then
    Exit;
  if not FileExists(ExpandConstant('{tmp}') + '\update_stop.ps1') then
    try
      ExtractTemporaryFile('update_stop.ps1');
    except
      Exit;  { Помощник не достался — установка всё равно продолжится. }
    end;
  Exec('powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}') +
    '\update_stop.ps1" -InstallDir "' + AppDir + '"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function InitializeSetup(): Boolean;
var
  Installed: String;
begin
  Result := True;
  Installed := GetInstalledVersion();
  if Installed = '' then
    Exit;  { Первой установки проверять нечего. }
  if CompareVersions(Installed, '{#MyAppVersion}') >= 0 then
  begin
    { В тихом режиме окно показать некому: раньше установка ждала клика
      невидимого диалога и висела до снятия процесса (живой случай 25.11.2026).
      Пишем в журнал и выходим сразу — тем же кодом отказа, что и мастер. }
    if WizardSilent() then
    begin
      Log('Отказ: установлена версия ' + Installed + ', установщик {#MyAppVersion}'
        + ' — не новее. Тихий режим: выходим без окна.');
      Result := False;
      Exit;
    end;
    { Та же или более новая версия уже стоит: ставить поверх нечего. }
    { Строка одна: Inno принимает «[» в начале строки за тег секции. }
    MsgBox(FmtMessage(CustomMessage('AlreadyInstalled'), [Installed, '{#MyAppVersion}']), mbCriticalError, MB_OK);
    Result := False;
    Exit;
  end;
  { Обновление поверх работающей Кары: гасим только её процессы из папки
    установки. Данные %LOCALAPPDATA%\Kara и ключ DPAPI не трогаем. }
  StopInstalledKara();
end;

function KeyHelperScript(): String;
begin
  Result := ExpandConstant('{app}\scripts\set_key.py');
end;

{ Ключ шифруется Windows DPAPI. Ключ никогда не передаётся аргументом
  командной строки: он пишется во временный файл, а помощник читает его сам. }
procedure StoreKeyViaDpapi(const AKey: String);
var
  ResultCode: Integer;
  TempFile: String;
  KeyFile: String;
begin
  if AKey = '' then
    Exit;
  if not FileExists(KeyHelperScript()) then
    Exit;
  TempFile := ExpandConstant('{tmp}\kara_key.txt');
  KeyFile := ExpandConstant('{localappdata}\Kara\key.bin');
  SaveStringToFile(TempFile, AKey, False);
  Exec('icacls.exe',
    '"' + TempFile + '" /inheritance:r /grant:r "' + GetUserNameString() + ':(F)"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  ResultCode := -1;
  Exec(PythonExe(), '"' + KeyHelperScript() + '" "' + TempFile + '"',
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
  { Раньше код возврата помощника не проверялся, а временный файл удалялся
    всегда: при сбое DPAPI ключ исчезал МОЛЧА, мастер писал «готово», а Кара
    потом не отвечала. Теперь проверяем и код, и появление key.bin, и при
    неудаче честно говорим человеку, что делать. }
  if (ResultCode = 0) and FileExists(KeyFile) then
  begin
    if FileExists(TempFile) then
      DeleteFile(TempFile);
    Log('Ключ сохранён в защищённое хранилище: ' + KeyFile);
    Exit;
  end;
  Log('Ключ НЕ сохранён (код помощника ' + IntToStr(ResultCode) + '), файл: ' + KeyFile);
  { Временный файл с ключом не удаляем: его прочитает сам человек по подсказке
    ниже — временная папка установщика уходит вместе с установкой. }
  MsgBox(FmtMessage(CustomMessage('KeySaveFailed'), [TempFile]), mbError, MB_OK);
end;

function ReadEnvKey(const EnvPath: String): String;
var
  Lines: TArrayOfString;
  I: Integer;
  L: String;
begin
  Result := '';
  if LoadStringsFromFile(EnvPath, Lines) then
  begin
    for I := 0 to GetArrayLength(Lines) - 1 do
    begin
      L := Trim(Lines[I]);
      if Pos(EnvKeyPrefix, L) = 1 then
      begin
        Result := Trim(Copy(L, Length(EnvKeyPrefix) + 1, MaxInt));
        Break;
      end;
    end;
  end;
end;

{ --- Автозапуск Кары, переживающий переустановку ------------------------- }
{ Деинсталлятор удаляет значение Run (RegDeleteValue плюс uninsdeletevalue), а
  новая установка создаёт его только при отмеченном пункте autostart, который
  в мастере по умолчанию снят. Из-за этого 23.11.2026 после переустановки
  Кара не поднялась при входе в Windows: служба голоса стартовала — её запись
  в Run безусловная, — а ядро нет. Поэтому состояние автозапуска запоминаем в
  маркере рядом с данными пользователя: папка переживает удаление. Маркер
  обновляет и само приложение, когда владелец переключает галочку автозапуска
  (см. core/tray.py, константа AUTOSTART_MARKER). }

function AutostartCommand(): String;
begin
  Result := 'wscript.exe //B //Nologo "' +
    ExpandConstant('{app}\scripts\kara_launch.vbs') + '" "' +
    ExpandConstant('{app}\scripts\start_kara.ps1') + '"';
end;

function AutostartMarkerPath(): String;
begin
  Result := ExpandConstant('{localappdata}\Kara\' + AutostartMarkerName);
end;

procedure RememberAutostart();
var
  Value: String;
  Marker: String;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, RunKeyPath, '{#MyAppName}', Value) then
    Exit;
  if Trim(Value) = '' then
    Exit;
  Marker := AutostartMarkerPath();
  ForceDirectories(ExtractFileDir(Marker));
  if not SaveStringToFile(Marker, '1', False) then
    Log('Автозапуск: маркер не записан');
end;

procedure RestoreAutostart();
var
  Marker: String;
begin
  Marker := AutostartMarkerPath();
  if not FileExists(Marker) then
    Exit;
  if RegWriteStringValue(HKEY_CURRENT_USER, RunKeyPath, '{#MyAppName}',
    AutostartCommand()) then
    Log('Автозапуск: запись Run восстановлена по маркеру')
  else
    Log('Автозапуск: запись Run восстановить не удалось');
end;

{ Галочка автозапуска в списке задач. Пункт по умолчанию СНЯТ, поэтому «снята»
  сама по себе ещё ничего не значит — она такая у всех. Различаем: если владелец
  трогал именно эту строку (AutostartTouched), его выбор уважаем; если нет —
  работает маркер, иначе переустановка молча выключала автозапуск (23.11.2026). }
procedure AutostartTaskClicked(Sender: TObject);
begin
  if (AutostartIndex >= 0) and (WizardForm.TasksList.ItemIndex = AutostartIndex) then
    AutostartTouched := True;
end;

procedure ApplyAutostart();
var
  Forced: String;
begin
  { Тихая установка: галочка мастера снята по умолчанию, а маркера на новой
    машине нет — автозапуск не включался вообще (тот же симптом 23.11.2026, но
    для розданных копий). Разрешаем задать его явно ключом командной строки:
      KaraSetup-1.12.44.exe /VERYSILENT /AUTOSTART=1 }
  Forced := Lowercase(Trim(ExpandConstant('{param:AUTOSTART|}')));
  if (Forced = '1') or (Forced = 'yes') or (Forced = 'true') or (Forced = 'on') then
  begin
    if RegWriteStringValue(HKEY_CURRENT_USER, RunKeyPath, '{#MyAppName}',
      AutostartCommand()) then
    begin
      ForceDirectories(ExtractFileDir(AutostartMarkerPath()));
      SaveStringToFile(AutostartMarkerPath(), '1', False);
      Log('Автозапуск: включён по ключу /AUTOSTART=' + Forced);
    end
    else
      Log('Автозапуск: запись Run по ключу /AUTOSTART не удалась');
    Exit;
  end;
  if not FileExists(AutostartMarkerPath()) then
    Exit;  { автозапуска не было — выключать нечего, задачу мастера не трогаем }
  if (not WizardSilent()) and AutostartTouched
    and (not WizardIsTaskSelected('autostart')) then
  begin
    { Владелец снял галочку сам: не восстанавливаем и стираем маркер, чтобы и
      следующая переустановка не вернула автозапуск. }
    RegDeleteValue(HKEY_CURRENT_USER, RunKeyPath, '{#MyAppName}');
    DeleteFile(AutostartMarkerPath());
    Log('Автозапуск: владелец снял галочку — не восстанавливаю');
    Exit;
  end;
  RestoreAutostart();
end;

{ Служба локального голоса после обновления.

  Файлы компонента лежат в данных владельца, а работающая служба держала их
  открытыми и продолжала жить СТАРЫМ кодом до выхода из системы. Перед
  копированием её гасит update_stop.ps1 и, если она была запущена, оставляет
  метку voice.state — здесь поднимаем её снова, уже с новым кодом.

  Метку убираем ТОЛЬКО когда служба действительно ответила. Раньше её стирали
  сразу после запуска запускалки, а та стартует службу с задержкой 30 с: если
  подъём не удавался, метки уже не было и клон молчал до входа в Windows —
  живая жалоба владельца 28.11.2026 («отвечает голосом от виндовс»). }
function VoiceServiceAnswers(): Boolean;
var
  ResultCode: Integer;
begin
  ResultCode := 1;  { если процесс не запустился, считаем «не ответила» }
  { /health у службы открыт (токен не нужен) и отвечает мгновенно. }
  Result := Exec(
    'powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -Command ' +
    '"try { $r = Invoke-RestMethod -Uri http://127.0.0.1:8756/health -TimeoutSec 3; ' +
    'if ($r.ok) { exit 0 } else { exit 1 } } catch { exit 1 }"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

function RestartVoiceService(): Boolean;
var
  State: String;
  Launcher: String;
  Starter: String;
  ResultCode: Integer;
  Attempt: Integer;
begin
  Result := False;
  State := ExpandConstant('{localappdata}\Kara\voice.state');
  if not FileExists(State) then
    Exit;
  Starter := ExpandConstant('{localappdata}\Kara\voice-local\start.ps1');
  Launcher := ExpandConstant('{localappdata}\Kara\voice-local\voice_launch.vbs');
  if FileExists(Starter) then
  begin
    { start.ps1 поднимает службу сразу и сам ждёт её ответа — задержка в 30 с
      нужна только при входе в Windows, здесь она ни к чему. }
    Exec('powershell.exe',
      '-NoProfile -ExecutionPolicy Bypass -File "' + Starter + '"', '',
      SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Log('Служба локального голоса: запуск start.ps1 после обновления, код ' +
      IntToStr(ResultCode));
  end
  else if FileExists(Launcher) then
  begin
    Exec('wscript.exe', '//B //Nologo "' + Launcher + '"', '',
      SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Log('Служба локального голоса: запуск запускалки после обновления, код ' +
      IntToStr(ResultCode));
  end
  else
  begin
    Log('Служба локального голоса: нет ни start.ps1, ни запускалки — поднимать нечего');
    Exit;
  end;

  { Служба грузит модель (до минуты) — ждём ответа и только тогда снимаем метку. }
  for Attempt := 1 to 20 do
  begin
    if VoiceServiceAnswers() then
    begin
      Result := True;
      Break;
    end;
    Sleep(3000);
  end;

  if Result then
  begin
    Log('Служба локального голоса: поднята и отвечает — метку снимаю');
    DeleteFile(State);
  end
  else
    Log('Служба локального голоса: не ответила за минуту — метку ОСТАВЛЯЮ, ' +
      'поднимет ядро Кары');
end;

procedure InitializeWizard();
var
  I: Integer;
begin
  KeyPage := CreateInputQueryPage(wpSelectTasks,
    CustomMessage('KeyPageTitle'),
    CustomMessage('KeyPageSubtitle'),
    CustomMessage('KeyPageDesc'));
  { Второй параметр Add — это APassword: True скрывает ввод. Ключ не должен
    светиться на экране (скриншоты, запись экрана, взгляд через плечо). }
  KeyPage.Add(CustomMessage('KeyPageField'), True);

  { Автозапуск: находим его пункт в списке задач и, если он был включён раньше
    (маркер от удаления), показываем пункт ОТМЕЧЕННЫМ. Так владелец видит, что
    автозапуск вернётся, и может снять галочку осознанно. Пункт не нашли —
    не беда: тогда работает прежнее поведение по маркеру. }
  AutostartIndex := -1;
  for I := 0 to WizardForm.TasksList.Items.Count - 1 do
    if Pos('Запускать', WizardForm.TasksList.ItemCaption[I]) = 1 then
      AutostartIndex := I;
  if (AutostartIndex >= 0) and FileExists(AutostartMarkerPath()) then
    WizardForm.TasksList.Checked[AutostartIndex] := True;
  WizardForm.TasksList.OnClickCheck := @AutostartTaskClicked;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  { Переносим ключ из старого .env, если он есть: без параметров командной строки. }
  if CurPageID = KeyPage.ID then
    if Trim(KeyPage.Edits[0].Text) = '' then
      KeyPage.Edits[0].Text := ReadEnvKey(WizardDirValue() + '\.env');
end;

function EnvLanguageLine(): String;
begin
  { Язык установки: english → en, иначе ru. Ядро читает KARA_LANGUAGE как язык
    по умолчанию, пока владелец не выбрал язык в настройках Кары. }
  if ExpandConstant('{language}') = 'english' then
    Result := 'KARA_LANGUAGE=en'
  else
    Result := 'KARA_LANGUAGE=ru';
end;

function BuildEnvLines(): TArrayOfString;
begin
  SetArrayLength(Result, 14);
  Result[0] := '# Настройки Kara. API-ключ хранится зашифрованным в DPAPI,';
  Result[1] := '# см. %LOCALAPPDATA%\Kara\key.bin (меню «API-ключ…» в трее).';
  Result[2] := 'ZVENOAI_BASE_URL=https://api.zveno.ai/v1';
  Result[3] := 'ZVENOAI_MODEL=deepseek/deepseek-v4.1-flash';
  Result[4] := 'WHISPER_MODEL=small';
  Result[5] := 'WHISPER_DEVICE=cpu';
  Result[6] := 'WHISPER_COMPUTE=int8';
  Result[7] := 'TTS_VOICE=ru-RU-SvetlanaNeural';
  Result[8] := 'BRIDGE_HOST=127.0.0.1';
  Result[9] := 'BRIDGE_PORT=9876';
  Result[10] := 'PTT_KEY=f9';
  Result[11] := 'SEARCH_MODEL=perplexity/sonar';
  Result[12] := 'ZVENOAI_MODEL_FALLBACK=anthropic/claude-haiku-5.5';
  Result[13] := EnvLanguageLine();
end;

{ Обновляет модель в .env СУЩЕСТВУЮЩЕЙ установки.

  Настройки владельца установщик не перезаписывает (см. ApplyEnv ниже), и из-за
  этого копия, поставленная сборкой до 1.12.37, навсегда оставалась на прежней
  модели: владелец 25.11.2026 заметил, что у розданных людям Кары «осталась
  джипет Луна», хотя в его собственной модель уже DeepSeek. Меняем ТОЛЬКО
  известное прежнее значение по умолчанию — собственный выбор владельца
  (например, anthropic/claude-haiku-5.5) не трогаем.
  Читаем через LoadStringsFromFile: наш .env лежит в UTF-8 с BOM, Inno 6.7
  распознаёт BOM — кириллица в комментариях не портится (проверено живьём
  25.11.2026: 13 строк на входе, 13 на выходе, изменилась только строка модели). }
function RefreshEnvModel(const Path: String): Boolean;
var
  Lines: TArrayOfString;
  I: Integer;
begin
  Result := False;
  if not FileExists(Path) then
    Exit;
  if not LoadStringsFromFile(Path, Lines) then
    Exit;
  for I := 0 to GetArrayLength(Lines) - 1 do
    if (Pos('ZVENOAI_MODEL=', Lines[I]) = 1) and
       (Pos('openai/gpt-6-luna', Lines[I]) > 0) then
    begin
      Lines[I] := 'ZVENOAI_MODEL=deepseek/deepseek-v4.1-flash';
      Result := True;
    end;
  if Result then
    SaveStringsToUTF8File(Path, Lines, False);
end;

function RefreshEnvLanguage(const Path: String): Boolean;
var
  Lines: TArrayOfString;
  I: Integer;
  Found: Boolean;
begin
  Result := False;
  if not FileExists(Path) then
    Exit;
  if not LoadStringsFromFile(Path, Lines) then
    Exit;
  Found := False;
  for I := 0 to GetArrayLength(Lines) - 1 do
    if Pos('KARA_LANGUAGE=', Lines[I]) = 1 then
    begin
      Lines[I] := EnvLanguageLine();
      Found := True;
    end;
  if not Found then
  begin
    SetArrayLength(Lines, GetArrayLength(Lines) + 1);
    Lines[GetArrayLength(Lines) - 1] := EnvLanguageLine();
  end;
  Result := SaveStringsToUTF8File(Path, Lines, False);
end;

procedure ApplyEnv();
var
  Path: String;
  Lines: TArrayOfString;
begin
  Path := ExpandConstant('{app}\.env');
  if FileExists(Path) then
  begin
    if RefreshEnvModel(Path) then
      Log('Модель в .env обновлена: openai/gpt-6-luna -> deepseek/deepseek-v4.1-flash');
    if RefreshEnvLanguage(Path) then
      Log('Язык в .env: ' + EnvLanguageLine());
    Exit;  { остальные настройки существующей установки не трогаем }
  end;
  Lines := BuildEnvLines();
  { SaveStringsToUTF8File, а не SaveStringsToFile: Inno пишет ANSI/cp1251,
    а python-dotenv читает UTF-8 — на кириллице в комментариях импорт ядра
    падал и приложение не стартовало. }
  SaveStringsToUTF8File(Path, Lines, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Key: String;
begin
  if CurStep = ssPostInstall then
  begin
    ApplyEnv();
    { Ключ принимаем только из поля визарда: в командной строке он недопустим
      (значение аргумента видно другим локальным процессам). }
    if not WizardSilent() then
      Key := Trim(KeyPage.Edits[0].Text)
    else
      Key := '';
    StoreKeyViaDpapi(Key);
    { Автозапуск: если владелец включал его раньше (в мастере или галочкой в
      приложении), возвращаем запись Run — иначе переустановка молча выключает
      автозапуск, и Кара не поднимается при входе. Явно снятую в мастере
      галочку уважаем: тогда не восстанавливаем и стираем маркер. }
    ApplyAutostart();
    RestartVoiceService();
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}') + '\scripts\stop_kara.ps1"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    { Запоминаем факт автозапуска ДО удаления значения: usUninstall вызывается
      раньше, чем Inno убирает значения реестра. }
    RememberAutostart();
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#MyAppName}');
    { Ключ API и данные пользователя НЕ удаляем. Раньше здесь вызывался
      RemoveStoredKey(), и при обновлении поверх старой версии Inno запускает
      прежний деинсталлятор — ключ пропадал, а Кара после этого молча не
      отвечала. Историю и настройки мы и так сохраняем, ключ ведём так же.
      Удалить ключ вручную можно так:
        <app>\python\python.exe <app>\scripts\set_key.py --clear }
  end;
end;

{ --- Какой PowerShell звать для установки зависимостей голоса ------------- }
{ Скрипты компонента лежат в UTF-8 без BOM, а Windows PowerShell 5.1 читает их
  как cp1251 и падает на кириллице. Поэтому сначала пробуем pwsh 7 и только
  если его нет — Windows PowerShell: install.ps1 сам умеет работать без общих
  функций компонента, поэтому 5.1 тоже справится. }
function ExecPowerShell(const Exe: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  try
    Result := Exec(Exe, '-NoProfile -Command "exit 0"', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
  except
    Result := False;
  end;
end;

function HasPowerShellSeven(): Boolean;
begin
  Result := ExecPowerShell('pwsh.exe');
end;

function HasNoPowerShellSeven(): Boolean;
begin
  Result := not HasPowerShellSeven();
end;
