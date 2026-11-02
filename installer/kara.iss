#define MyAppName "Kara"
#define MyAppVersion "1.0.0"

[Setup]
AppId={{D4A91C0E-8B7F-4E52-9C3A-1F6B5E0A2D77}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
PrivilegesRequired=lowest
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

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\scripts\start_kara.ps1"""; IconFilename: "{app}\assets\icon\kara.ico"; Comment: "Кара — голосовой ассистент"
Name: "{autodesktop}\{#MyAppName}"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\scripts\start_kara.ps1"""; IconFilename: "{app}\assets\icon\kara.ico"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#MyAppName}"; ValueData: "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\scripts\start_kara.ps1"""; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\scripts\start_kara.ps1"""; Description: "Запустить Кара"; Flags: postinstall skipifsilent runasoriginaluser nowait

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
var
  KeyPage: TInputQueryWizardPage;

const
  EnvKeyPrefix = 'ZVENOAI_API_KEY=';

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
    'Кара использует нейросеть ZvenoAI (DeepSeek) для ответов.',
    'Вставьте ваш API-ключ с zveno.ai (формат sk-...). Ключ хранится только на этом компьютере, в файле .env');
  KeyPage.Add('API-ключ ZvenoAI:', False);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = KeyPage.ID then
    if Trim(KeyPage.Edits[0].Text) = '' then
    begin
      KeyPage.Edits[0].Text := Trim(ExpandConstant('{param:key}'));
      if KeyPage.Edits[0].Text = '' then
        KeyPage.Edits[0].Text := ReadEnvKey(WizardDirValue() + '\.env');
    end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = KeyPage.ID then
    if (Trim(KeyPage.Edits[0].Text) = '') and (not WizardSilent()) then
    begin
      MsgBox('Введите API-ключ ZvenoAI. Получить ключ: https://zveno.ai', mbCriticalError, MB_OK);
      Result := False;
    end;
end;

function BuildEnvLines(const AKey: String): TArrayOfString;
begin
  SetArrayLength(Result, 10);
  Result[0] := EnvKeyPrefix + AKey;
  Result[1] := 'ZVENOAI_BASE_URL=https://api.zveno.ai/v1';
  Result[2] := 'ZVENOAI_MODEL=deepseek/deepseek-v4.1-flash';
  Result[3] := 'WHISPER_MODEL=small';
  Result[4] := 'WHISPER_DEVICE=cuda';
  Result[5] := 'WHISPER_COMPUTE=int8';
  Result[6] := 'TTS_VOICE=ru-RU-SvetlanaNeural';
  Result[7] := 'BRIDGE_HOST=127.0.0.1';
  Result[8] := 'BRIDGE_PORT=9876';
  Result[9] := 'PTT_KEY=f9';
end;

procedure ApplyEnv(const AKey: String);
var
  Path: String;
  Lines: TArrayOfString;
  I, N: Integer;
  Found: Boolean;
begin
  Path := ExpandConstant('{app}\.env');
  if FileExists(Path) then
  begin
    if AKey = '' then
      Exit;
    LoadStringsFromFile(Path, Lines);
    Found := False;
    for I := 0 to GetArrayLength(Lines) - 1 do
      if Pos(EnvKeyPrefix, Trim(Lines[I])) = 1 then
      begin
        Lines[I] := EnvKeyPrefix + AKey;
        Found := True;
      end;
    if not Found then
    begin
      N := GetArrayLength(Lines);
      SetArrayLength(Lines, N + 1);
      Lines[N] := EnvKeyPrefix + AKey;
    end;
  end
  else
    Lines := BuildEnvLines(AKey);
  SaveStringsToFile(Path, Lines, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Key: String;
begin
  if CurStep = ssPostInstall then
  begin
    Key := Trim(ExpandConstant('{param:key}'));
    if Key = '' then
      if not WizardSilent() then
        Key := Trim(KeyPage.Edits[0].Text);
    ApplyEnv(Key);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  R: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}') + '\scripts\stop_kara.ps1"', '', SW_HIDE, ewWaitUntilTerminated, R);
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#MyAppName}');
  end;
end;
