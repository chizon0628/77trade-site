; Inno Setup script — X & TikTok 批量下载助手 V1.0.0
; Per-user install (no administrator rights, no system-wide changes).
; Build:  ISCC.exe /DSourceDir=..\dist\XTTDownloader packaging\installer.iss

#define AppName "X & TikTok 批量下载助手"
#define AppVersion "1.0.0"
#define AppExe "XTTDownloader.exe"
#ifndef SourceDir
  #define SourceDir "..\dist\XTTDownloader"
#endif

[Setup]
AppId={{6F0D2B5E-8C1A-4E7B-9A43-1D2C3B4A5E61}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} V{#AppVersion}
AppPublisher=XTT
DefaultDirName={localappdata}\Programs\XTTDownloader
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\installer_out
OutputBaseFilename=XTTDownloader_Setup_V{#AppVersion}
SetupIconFile=..\xttdl_gui\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes

[Languages]
#if FileExists(CompilerPath + "Languages\ChineseSimplified.isl")
Name: "chs"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#else
; translation from the Inno Setup project (jrsoftware/issrc), fetched by the build
Name: "chs"; MessagesFile: "ChineseSimplified.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加快捷方式："

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "立即启动 {#AppName}"; Flags: nowait postinstall skipifsilent

; User data (database, settings, login state) lives in %LOCALAPPDATA%\XTTDownloader
; and downloaded files in the chosen download folder; the uninstaller leaves both
; untouched so nothing of the user's is deleted.
