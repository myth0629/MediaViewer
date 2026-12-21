; MediaViewer Windows Installer (Inno Setup 6)
; 빌드 예시:
;   pyinstaller --noconfirm MangaViewer.spec
;   iscc /DAppVersion=0.1.0 installer\MangaViewer.iss

#ifndef AppVersion
  #define AppVersion "0.4.0"
#endif

#define MyAppName "MediaViewer"
#define MyAppExeName "MangaViewer.exe"
#define MyAppURL "https://github.com/myth0629/MediaViewer"

[Setup]
AppId={{8F9C6E42-3A71-4B8E-9D15-7C2F5A8E1B40}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppVerName={#MyAppName} {#AppVersion}
AppPublisher={#MyAppName}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
; 사용자 권한으로 %LOCALAPPDATA%\Programs\MediaViewer 에 설치 → 앱 내 자동 업데이트 시 UAC 창 불필요
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
OutputDir=..
OutputBaseFilename=MangaViewer-Setup-v{#AppVersion}
SetupIconFile=..\mangaviewer\assets\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\MangaViewer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; 대화형 설치에서는 완료 화면 체크박스, /SILENT 자동 업데이트에서는 설치 후 자동 재실행
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall
