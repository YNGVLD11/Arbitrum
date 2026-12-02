; Установщик «Арбитрум» (Inno Setup 6)
; Пути относительные: сборка работает из любого каталога, а не только из E:\.
; Установка — в профиль пользователя, без прав администратора.

#define MyAppName "Арбитрум"
#define MyAppVersion "1.6.2"
#define MyAppPublisher "YNGVLD11"
#define MyAppURL "https://github.com/YNGVLD11/Arbitrum"
#define MyAppExeName "Arbitrum.exe"
#define MyAppSourceDir SourcePath + "\dist\ArbitrumApp"

[Setup]
AppId={{D88EA924-4F0E-4243-B0CF-6D1E11F9722B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\Arbitrum
DisableDirPage=yes
DisableProgramGroupPage=yes
AlwaysShowComponentsList=no
AlwaysShowDirOnReadyPage=no
AlwaysShowGroupOnReadyPage=no
OutputBaseFilename=ArbitrumSetup
OutputDir={#SourcePath}\dist
SetupIconFile={#SourcePath}\assets\app_icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
CloseApplications=yes
RestartApplications=no
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
; Не даём запускать установку/обновление при работающем приложении: оно пишет в базу.
AppMutex=ArbitrumSingleInstanceMutex

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#MyAppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall

[Code]
{ При удалении спрашиваем, удалять ли базу должников: в ней персональные данные.
  Молча стирать их нельзя, но и оставлять «забытые» папки с паспортами — тоже. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\Arbitrum');
    if DirExists(DataDir) then
    begin
      if MsgBox('Удалить базу данных должников и настройки?' + #13#10 +
                'Они находятся в: ' + DataDir + #13#10#13#10 +
                'Если планируете установить программу снова, ответьте «Нет».',
                mbConfirmation, MB_YESNO) = IDYES then
        DelTree(DataDir, True, True, True);
    end;
  end;
end;
