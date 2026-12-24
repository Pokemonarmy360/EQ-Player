; EQ Player v5.5 — Inno Setup 6 Per-User Windows Installer
; Installs to %LocalAppData%\Programs\EQ Player\ (no admin UAC required, instant startup)

#define MyAppName "EQ Player"
#define MyAppVersion "5.5.0"
#define MyAppPublisher "Pokemonarmy360"
#define MyAppURL "https://github.com/Pokemonarmy360/EQ-Player"
#define MyAppExeName "EQPlayer.exe"

[Setup]
; Fixed permanent AppId GUID — DO NOT CHANGE across future versions so upgrades overwrite cleanly
AppId={{B7D5A3E1-8C44-4F92-9A1D-5E2C8B6A4401}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
VersionInfoVersion=5.5.0.0
VersionInfoTextVersion=5.5.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=EQ Player - High-Res Desktop Audio Player Setup
VersionInfoCopyright=Copyright (c) 2026 Pokemonarmy360 (MIT License)
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoProductTextVersion=5.5.0
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=installer_out
OutputBaseFilename=EQPlayer-Setup-{#MyAppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Start {#MyAppName} with Windows (minimized to tray)"; GroupDescription: "Startup:"

[Files]
Source: "dist\EQPlayer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Optional auto-start entry — removed automatically during uninstall
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "EQPlayer"; ValueData: """{app}\{#MyAppExeName}"" --minimized"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserDataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    UserDataDir := ExpandConstant('{userappdata}\EQPlayer');
    if DirExists(UserDataDir) then
    begin
      if MsgBox('Also delete saved EQ Player settings, library cache, custom artwork, and lyrics cache?' + #13#10 + #13#10 + UserDataDir, mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(UserDataDir, True, True, True);
      end;
    end;
  end;
end;