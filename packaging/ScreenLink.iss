; ScreenLink installer (Inno Setup 6). Build with:  python packaging/build_exe.py --installer
; which builds dist\ScreenLink.exe first and then writes dist\ScreenLink-Setup.exe.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "ScreenLink"
#define AppExe "ScreenLink.exe"
#define AppPublisher "Chekuri Satyanarayana Raja Varma"
#define AppUrl "https://github.com/chsrajavarma8/screenlink"

[Setup]
AppId={{9C3F6A2E-7B41-4D8A-A6E5-2F1B8C0D4E73}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
AppUpdatesURL={#AppUrl}/releases
AppCopyright=Copyright (C) 2026 {#AppPublisher}
VersionInfoVersion={#AppVersion}
VersionInfoCompany={#AppPublisher}
VersionInfoCopyright=Copyright (C) 2026 {#AppPublisher}
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}
VersionInfoDescription={#AppName} Setup
LicenseFile=..\LICENSE
; Installs for the current user by default (no administrator prompt); the user can choose all users.
; ScreenLink asks for administrator rights itself only when it needs to open its port in the firewall.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename=ScreenLink-Setup
SetupIconFile=screenlink.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; A running ScreenLink is closed (after asking) before files are replaced or removed.
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\TERMS.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\PRIVACY.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Share this screen with a device on the same Wi-Fi"
Name: "{group}\{#AppName} (view only)"; Filename: "{app}\{#AppExe}"; Parameters: "share --view-only"; Comment: "Share this screen without allowing control"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

; Settings, recordings and snapshots live in %USERPROFILE%\.screenlink and are kept on uninstall:
; they are the user's own files.
