; Download Sorter Inno Setup Script
; Local-first automated file organizer for Windows

#define MyAppName "Download Sorter"
#define MyAppVersion "4.4.0"
#define MyAppPublisher "Devyn Fidel"
#define MyAppURL "https://github.com/The-Osprey1/Download-Sorter"
#define MyAppExeName "DownloadSorter.exe"

[Setup]
AppId={{E14A89E2-7634-4C3D-8824-A821946DF944}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\DownloadSorter
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=DownloadSorter-Setup-v{#MyAppVersion}-windows-x64
SetupIconFile=DownloadSorter.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
WizardImageFile=packaging\wizard-large.bmp
WizardSmallImageFile=packaging\wizard-small.bmp
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
DisableWelcomePage=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WelcomeLabel2=This installs [name/ver] for you only. No administrator password is needed.%n%nIt keeps your Downloads folder tidy on its own. New downloads go to the right folder, you design your folders on one screen, and every move can be undone. Nothing is ever deleted, and everything stays on this PC.
FinishedLabel=[name] is installed. When it opens, Sorty shows you around in two short steps. Then open the Folders screen and press + to make your first folder.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "chromeext"; Description: "Add the Download Sorter extension to Google Chrome (opens Chrome when setup finishes)"; GroupDescription: "Browser:"

[Files]
Source: "dist\DownloadSorter\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\DownloadSorter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--home"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent; Tasks: not chromeext
; With the Chrome task ticked, the app opens and goes straight to "Add to Chrome".
Filename: "{app}\{#MyAppExeName}"; Parameters: "--home --setup-chrome"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}} and add it to Chrome"; Flags: nowait postinstall skipifsilent; Tasks: chromeext

[UninstallRun]
; Stop the tray app and remove the startup entries and Explorer right-click menus
; before the files are deleted. Personal rules in %LOCALAPPDATA%\download-sorter are kept.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\uninstall.ps1"" -Silent -KeepUserData"; Flags: runhidden waituntilterminated; RunOnceId: "DownloadSorterCleanup"

[Code]
const
  OldUninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\DownloadSorter';

function SameFolder(A, B: String): Boolean;
begin
  Result := CompareText(RemoveBackslashUnlessRoot(A), RemoveBackslashUnlessRoot(B)) = 0;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Location: String;
begin
  if CurStep = ssPostInstall then
  begin
    { The single-file setup lists the app under its own entry. When that entry points at
      the folder this setup just filled, Settings > Apps would show a second, out-of-date
      Download Sorter, so it is removed. Files are untouched. }
    if RegQueryStringValue(HKCU, OldUninstallKey, 'InstallLocation', Location) and
       SameFolder(Location, ExpandConstant('{app}')) then
      RegDeleteKeyIncludingSubkeys(HKCU, OldUninstallKey);
  end;
end;
