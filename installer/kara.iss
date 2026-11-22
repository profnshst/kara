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

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Запускать Кара при входе в Windows"; GroupDescription: "Дополнительно:"; Flags: unchecked

[Files]
Source: "stage\Kara\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
; Помощник остановки живёт во временном каталоге установщика и в {app} не попадает.
Source: "update_stop.ps1"; DestDir: "{tmp}"; Flags: dontcopy
; --- Компонент локального голоса (F5-TTS) ---------------------------------
; Ставится НЕ в {app}, а в данные пользователя: папка переживает переустановку
; Кары, как память и настройки. Чекпойнт F5 (1,3 ГБ) кладёт build.ps1 в
; stage\VoiceLocal\models; если его там нет, установщик всё равно собирается
; (skipifsourcedoesntexist), а install.ps1 затем честно скажет, чего не хватает.
; config.json владельца и веса моделей (*.pt) и токен службы НЕ перезаписываем:
; настройки голоса не должны слетать при обновлении, а 1,3 ГБ — качаться заново.
Source: "stage\VoiceLocal\*"; DestDir: "{localappdata}\Kara\voice-local"; Excludes: "config.json,token.txt,*.pt"; Flags: recursesubdirs createallsubdirs ignoreversion skipifsourcedoesntexist
Source: "stage\VoiceLocal\config.json"; DestDir: "{localappdata}\Kara\voice-local"; Flags: onlyifdoesntexist skipifsourcedoesntexist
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
Filename: "wscript.exe"; Parameters: "//B //Nologo ""{app}\scripts\kara_launch.vbs"" ""{app}\scripts\start_kara.ps1"""; Description: "Запустить Кара"; Flags: postinstall skipifsilent runasoriginaluser nowait
; Зависимости компонента голоса (torch с CUDA, coqui-tts, f5-tts, ruaccent —
; около 10 ГБ) ставятся ПОСЛЕ установки и отдельным окном: визард не должен
; висеть 10–20 минут. Скрипт сам найдёт Python (в конце — комплектный Python
; Кары) и честно скажет, если не нашёл. runasoriginaluser — окружение и
; автозапуск службы живут в профиле пользователя, а не в администратора.
; Шелл выбираем в [Code]: pwsh 7, а если его нет — Windows PowerShell.
Filename: "pwsh.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{localappdata}\Kara\voice-local\install.ps1"" -BundledPython ""{app}\python\python.exe"""; Description: "Установить локальный голос (скачивание ~10 ГБ, 10–20 минут)"; Flags: postinstall skipifsilent runasoriginaluser nowait skipifdoesntexist; Check: HasPowerShellSeven
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{localappdata}\Kara\voice-local\install.ps1"" -BundledPython ""{app}\python\python.exe"""; Description: "Установить локальный голос (скачивание ~10 ГБ, 10–20 минут)"; Flags: postinstall skipifsilent runasoriginaluser nowait; Check: HasNoPowerShellSeven

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
; {localappdata}\Kara\voice-local здесь НЕТ намеренно: это данные пользователя
; (настройки голоса, эталоны, веса моделей 1,3 ГБ), как и %LOCALAPPDATA%\Kara.
; Удаление Кары не должно их уносить: переустановка идёт поверх, а модель не
; качается заново.

[Code]
var
  KeyPage: TInputQueryWizardPage;

const
  EnvKeyPrefix = 'ZVENOAI_API_KEY=';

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
    { Та же или более новая версия уже стоит: ставить поверх нечего. }
    MsgBox('Установлена версия Кары ' + Installed + '. Этот установщик — версия '
      + '{#MyAppVersion}' + ': она не новее, обновлять нечего. '
      + 'Если нужно переустановить, сначала удалите Кару («Параметры → Приложения»).',
      mbCriticalError, MB_OK);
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
begin
  if AKey = '' then
    Exit;
  if not FileExists(KeyHelperScript()) then
    Exit;
  TempFile := ExpandConstant('{tmp}\kara_key.txt');
  SaveStringToFile(TempFile, AKey, False);
  Exec('icacls.exe',
    '"' + TempFile + '" /inheritance:r /grant:r "' + GetUserNameString() + ':(F)"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(PythonExe(), '"' + KeyHelperScript() + '" "' + TempFile + '"',
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if FileExists(TempFile) then
    DeleteFile(TempFile);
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

procedure InitializeWizard();
begin
  KeyPage := CreateInputQueryPage(wpSelectTasks,
    'API-ключ ZvenoAI',
    'Кара отвечает через нейросеть ZvenoAI (сейчас — DeepSeek V4.1 Flash).',
    'Вставьте ваш API-ключ с zveno.ai (формат sk-...). Ключ будет зашифрован ' +
    'средствами Windows и сохранён только в вашей учётной записи ' +
    '(%LOCALAPPDATA%\Kara\key.bin). Если ключ уже введён ранее, поле можно оставить пустым.');
  KeyPage.Add('API-ключ ZvenoAI:', False);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  { Переносим ключ из старого .env, если он есть: без параметров командной строки. }
  if CurPageID = KeyPage.ID then
    if Trim(KeyPage.Edits[0].Text) = '' then
      KeyPage.Edits[0].Text := ReadEnvKey(WizardDirValue() + '\.env');
end;

function BuildEnvLines(): TArrayOfString;
begin
  SetArrayLength(Result, 13);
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
end;

procedure ApplyEnv();
var
  Path: String;
  Lines: TArrayOfString;
begin
  Path := ExpandConstant('{app}\.env');
  if FileExists(Path) then
    Exit;  { не перезаписываем настройки существующей установки }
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
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}') + '\scripts\stop_kara.ps1"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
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
