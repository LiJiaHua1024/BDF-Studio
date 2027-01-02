; BDF Studio Windows x64 Per-User Installer (Inno Setup 7 / 6.7+)
; Replaces Tauri's legacy NSIS bundle with modern Win11 dynamic light/dark UI,
; seamless in-place upgrades, and clean migration from older NSIS installs.

#ifndef MyAppVersion
  #define MyAppVersion "0.1.3"
#endif

#ifndef MyAppNumericVersion
  #define MyAppNumericVersion "0.1.3.0"
#endif

#ifndef MyMainExe
  #define MyMainExe "..\target\release\bdf-studio.exe"
#endif

#ifndef MyRuntimeDir
  #define MyRuntimeDir "..\resources\runtime"
#endif

#ifndef MyOutputDir
  #define MyOutputDir "..\..\dist_tauri"
#endif

#ifndef MyOutputBaseFilename
  #define MyOutputBaseFilename "BDFStudio-Setup-x64"
#endif

[Setup]
; Permanent AppId so Inno Setup always recognizes subsequent versions as in-place upgrades.
AppId={{9B7F5C42-3F81-4B6E-A3E4-6C1D8F2A9014}
AppName=BDF Studio
AppVersion={#MyAppVersion}
AppVerName=BDF Studio {#MyAppVersion}
AppPublisher=BDF Studio
AppPublisherURL=https://github.com/LiJiaHua1024/BDF-Studio
AppSupportURL=https://github.com/LiJiaHua1024/BDF-Studio/issues
AppUpdatesURL=https://github.com/LiJiaHua1024/BDF-Studio/releases
DefaultDirName={code:GetDefaultInstallDir}
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableWelcomePage=yes
DisableDirPage=no
DisableProgramGroupPage=yes
DisableReadyPage=no
WizardStyle=modern dynamic windows11
SetupIconFile=..\icons\icon.ico
UninstallDisplayIcon={app}\bdf-studio.exe
UninstallDisplayName=BDF Studio
OutputDir={#MyOutputDir}
OutputBaseFilename={#MyOutputBaseFilename}
Compression=lzma2/normal
SolidCompression=yes
LZMANumBlockThreads=2
ChangesAssociations=yes
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage
MinVersion=10.0
VersionInfoVersion={#MyAppNumericVersion}
VersionInfoProductName=BDF Studio
VersionInfoProductVersion={#MyAppVersion}

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
chinesesimplified.CreateDesktopIcon=创建桌面快捷方式
english.CreateDesktopIcon=Create a desktop shortcut
chinesesimplified.LaunchApp=启动 BDF Studio
english.LaunchApp=Launch BDF Studio
chinesesimplified.WebView2Missing=检测到系统缺少 Microsoft Edge WebView2 运行时，BDF Studio 桌面端需要它才能正常运行。是否立即打开微软官方下载链接？
english.WebView2Missing=Microsoft Edge WebView2 Runtime is required for BDF Studio Desktop. Open Microsoft's official download link now?

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#MyMainExe}"; DestDir: "{app}"; DestName: "bdf-studio.exe"; Flags: ignoreversion
Source: "{#MyRuntimeDir}\*"; DestDir: "{app}\resources\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "stop-processes.ps1"; DestDir: "{app}\resources"; Flags: ignoreversion
Source: "stop-processes.ps1"; Flags: dontcopy

[Icons]
Name: "{autoprograms}\BDF Studio"; Filename: "{app}\bdf-studio.exe"
Name: "{autodesktop}\BDF Studio"; Filename: "{app}\bdf-studio.exe"; Tasks: desktopicon

[Registry]
; ProgID definitions and OpenWithProgids under HKCU (HKA maps to HKCU when PrivilegesRequired=lowest).
; Default (.ext -> ProgID) values are backed up and restored in [Code] so prior third-party
; associations (such as OpenUtau or Synthesizer V Studio) are restored cleanly on uninstall.
Root: HKA; Subkey: "Software\Classes\.bdfproj"; Flags: uninsdeletekeyifempty
Root: HKA; Subkey: "Software\Classes\.bdfproj\OpenWithProgids"; ValueType: string; ValueName: "BDFStudio.Project"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKA; Subkey: "Software\Classes\BDFStudio.Project"; ValueType: string; ValueName: ""; ValueData: "BDF Studio Workstation Project"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\BDFStudio.Project\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\bdf-studio.exe,0"
Root: HKA; Subkey: "Software\Classes\BDFStudio.Project\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\bdf-studio.exe"" ""%1"""

Root: HKA; Subkey: "Software\Classes\.ustx"; Flags: uninsdeletekeyifempty
Root: HKA; Subkey: "Software\Classes\.ustx\OpenWithProgids"; ValueType: string; ValueName: "BDFStudio.OpenUtauProject"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKA; Subkey: "Software\Classes\BDFStudio.OpenUtauProject"; ValueType: string; ValueName: ""; ValueData: "OpenUtau Project (.ustx)"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\BDFStudio.OpenUtauProject\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\bdf-studio.exe,0"
Root: HKA; Subkey: "Software\Classes\BDFStudio.OpenUtauProject\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\bdf-studio.exe"" ""%1"""

Root: HKA; Subkey: "Software\Classes\.svp"; Flags: uninsdeletekeyifempty
Root: HKA; Subkey: "Software\Classes\.svp\OpenWithProgids"; ValueType: string; ValueName: "BDFStudio.SynthVProject"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKA; Subkey: "Software\Classes\BDFStudio.SynthVProject"; ValueType: string; ValueName: ""; ValueData: "Synthesizer V Project (.svp)"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\BDFStudio.SynthVProject\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\bdf-studio.exe,0"
Root: HKA; Subkey: "Software\Classes\BDFStudio.SynthVProject\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\bdf-studio.exe"" ""%1"""

[InstallDelete]
; Clear only the bundled runtime tree on upgrade so removed/renamed Python modules and bytecode
; caches never linger, while keeping any user files placed beside bdf-studio.exe untouched.
Type: filesandordirs; Name: "{app}\resources\runtime"

[UninstallDelete]
; Remove runtime bytecode caches (__pycache__/*.nbc/*.nbi) created after install, then drop the
; now-empty parents without recursively deleting {app} so user files beside the app survive.
Type: filesandordirs; Name: "{app}\resources\runtime"
Type: dirifempty; Name: "{app}\resources"
Type: dirifempty; Name: "{app}"

[Run]
Filename: "{app}\bdf-studio.exe"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\bdf-studio.exe"; Flags: nowait; Check: ShouldAutoStartAfterSilentUpdate

[Code]
const
  INNO_UNINST_KEY = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{9B7F5C42-3F81-4B6E-A3E4-6C1D8F2A9014}_is1';
  LEGACY_NSIS_UNINST_KEY = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\BDF Studio';
  LEGACY_NSIS_PRODUCT_KEY = 'Software\bdf\BDF Studio';
  LEGACY_NSIS_MANU_KEY = 'Software\bdf';
  ASSOC_BACKUP_VALUE = 'BDFStudio_backup';
  WEBVIEW2_CLIENT_GUID = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WEBVIEW2_DOWNLOAD_URL = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';

var
  IsLegacyNsisMigration: Boolean;
  LegacyDesktopShortcutExisted: Boolean;

function SetEnvironmentVariableW(lpName, lpValue: string): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function ClearEnvironmentVariableW(lpName: string; lpValue: DWORD_PTR): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function HasCmdSwitch(const SwitchName: string): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    if CompareText(ParamStr(I), SwitchName) = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function HasCmdSwitchPrefix(const Prefix: string): Boolean;
var
  I: Integer;
  Arg: string;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    Arg := ParamStr(I);
    if (Length(Arg) >= Length(Prefix)) and (CompareText(Copy(Arg, 1, Length(Prefix)), Prefix) = 0) then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function StripWrappingQuotes(const S: string): string;
begin
  Result := Trim(S);
  if (Length(Result) >= 2) and (Result[1] = '"') and (Result[Length(Result)] = '"') then
    Result := Copy(Result, 2, Length(Result) - 2);
end;

function NormalizePath(const S: string): string;
begin
  Result := RemoveBackslashUnlessRoot(StripWrappingQuotes(S));
end;

function SamePath(const A, B: string): Boolean;
var
  NormA, NormB: string;
begin
  NormA := NormalizePath(A);
  NormB := NormalizePath(B);
  Result := (NormA <> '') and (NormB <> '') and (CompareText(NormA, NormB) = 0);
end;

function FormatDirSwitch(const Dir: string): string;
var
  Norm: string;
begin
  Norm := NormalizePath(Dir);
  if Norm = '' then
  begin
    Result := '';
    Exit;
  end;
  // Drive roots like "D:\" end with a backslash and never contain spaces; leave them
  // unquoted so a trailing backslash can never escape the closing quote.
  if (Norm[Length(Norm)] = '\') and (Pos(' ', Norm) = 0) then
    Result := '/DIR=' + Norm
  else
    Result := '/DIR="' + Norm + '"';
end;

function HasExistingInnoInstall(): Boolean;
begin
  Result := RegKeyExists(HKCU, INNO_UNINST_KEY);
end;

function GetLegacyNsisInstallDir(): string;
var
  Candidate: string;
begin
  Result := '';
  if RegQueryStringValue(HKCU, LEGACY_NSIS_PRODUCT_KEY, '', Candidate) then
  begin
    Candidate := NormalizePath(Candidate);
    if (Candidate <> '') and DirExists(Candidate) then
    begin
      Result := Candidate;
      Exit;
    end;
  end;
  if RegQueryStringValue(HKCU, LEGACY_NSIS_UNINST_KEY, 'InstallLocation', Candidate) then
  begin
    Candidate := NormalizePath(Candidate);
    if (Candidate <> '') and DirExists(Candidate) then
    begin
      Result := Candidate;
      Exit;
    end;
  end;
end;

function GetDefaultInstallDir(Param: string): string;
var
  LegacyDir: string;
begin
  LegacyDir := GetLegacyNsisInstallDir();
  if LegacyDir <> '' then
    Result := LegacyDir
  else
    Result := ExpandConstant('{autopf}\BDF Studio');
end;

function ShouldAutoStartAfterSilentUpdate(): Boolean;
begin
  Result := WizardSilent and (HasCmdSwitch('/BDF_AUTOSTART') or HasCmdSwitch('/R'));
end;

procedure StopBdfProcesses(const TargetDir, ScriptPath: string);
var
  ResultCode: Integer;
  Params: string;
  ExecOk: Boolean;
begin
  if (TargetDir = '') or (not FileExists(ScriptPath)) then
    Exit;
  SetEnvironmentVariableW('BDF_INSTALL_DIR', TargetDir);
  SetEnvironmentVariableW('BDF_NSIS_INSTDIR', TargetDir);
  try
    Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ScriptPath + '"';
    ExecOk := Exec(
      ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      Params,
      '',
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode
    );
    if not ExecOk then
      Log('StopBdfProcesses failed to launch powershell.exe (code ' + IntToStr(ResultCode) + ')')
    else if ResultCode <> 0 then
      Log('StopBdfProcesses exited with code ' + IntToStr(ResultCode));
  finally
    ClearEnvironmentVariableW('BDF_INSTALL_DIR', 0);
    ClearEnvironmentVariableW('BDF_NSIS_INSTDIR', 0);
  end;
end;

function InitializeSetup(): Boolean;
var
  ForwardArgs: string;
  LegacyDir: string;
  DirArg: string;
  ResultCode: Integer;
begin
  Result := True;
  LegacyDir := GetLegacyNsisInstallDir();
  IsLegacyNsisMigration := (not HasExistingInnoInstall()) and (LegacyDir <> '');
  LegacyDesktopShortcutExisted := FileExists(ExpandConstant('{autodesktop}\BDF Studio.lnk'));

  // Backward-compatible bridge for legacy v0.1.0-v0.1.3 NSIS clients whose in-app updater
  // launches the installer with NSIS flags "/P /R /UPDATE".
  if HasCmdSwitch('/P') and HasCmdSwitch('/UPDATE') and (not HasCmdSwitch('/SILENT')) and (not HasCmdSwitch('/VERYSILENT')) then
  begin
    ForwardArgs := '/SILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /FORCECLOSEAPPLICATIONS';
    if HasCmdSwitch('/R') then
      ForwardArgs := ForwardArgs + ' /BDF_AUTOSTART';
    if IsLegacyNsisMigration and (not HasCmdSwitchPrefix('/TASKS=')) and (not HasCmdSwitchPrefix('/MERGETASKS=')) then
    begin
      if LegacyDesktopShortcutExisted then
        ForwardArgs := ForwardArgs + ' /MERGETASKS="desktopicon"'
      else
        ForwardArgs := ForwardArgs + ' /MERGETASKS="!desktopicon"';
    end;
    if LegacyDir <> '' then
    begin
      DirArg := FormatDirSwitch(LegacyDir);
      if DirArg <> '' then
        ForwardArgs := ForwardArgs + ' ' + DirArg;
    end;
    if Exec(ExpandConstant('{srcexe}'), ForwardArgs, '', SW_SHOWNORMAL, ewNoWait, ResultCode) then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

procedure InitializeWizard();
begin
  // Preserve desktop shortcut state on first migration from a legacy NSIS installation
  // (works for both interactive wizards and silent /SILENT or /VERYSILENT upgrades).
  if IsLegacyNsisMigration and (not LegacyDesktopShortcutExisted) and
     (not HasCmdSwitchPrefix('/TASKS=')) and (not HasCmdSwitchPrefix('/MERGETASKS=')) then
  begin
    WizardSelectTasks('!desktopicon');
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ScriptPath: string;
begin
  Result := '';
  ExtractTemporaryFile('stop-processes.ps1');
  ScriptPath := ExpandConstant('{tmp}\stop-processes.ps1');
  StopBdfProcesses(ExpandConstant('{app}'), ScriptPath);
end;

procedure AssociateExtension(const Ext, NewProgId, LegacyNsisProgId: string);
var
  ExtKey: string;
  CurrentDefault: string;
  LegacyBackup: string;
  ExistingBackup: string;
begin
  ExtKey := 'Software\Classes\.' + Ext;
  if not RegQueryStringValue(HKCU, ExtKey, ASSOC_BACKUP_VALUE, ExistingBackup) then
  begin
    // Preserve any prior third-party association backed up by legacy NSIS, or back up the
    // current default ProgID if it belongs to another application (e.g. OpenUtau / SynthV).
    if RegQueryStringValue(HKCU, ExtKey, LegacyNsisProgId + '_backup', LegacyBackup) and
       (LegacyBackup <> '') and
       (CompareText(LegacyBackup, NewProgId) <> 0) and
       (CompareText(LegacyBackup, LegacyNsisProgId) <> 0) then
    begin
      RegWriteStringValue(HKCU, ExtKey, ASSOC_BACKUP_VALUE, LegacyBackup);
    end
    else if RegQueryStringValue(HKCU, ExtKey, '', CurrentDefault) and
            (CurrentDefault <> '') and
            (CompareText(CurrentDefault, NewProgId) <> 0) and
            (CompareText(CurrentDefault, LegacyNsisProgId) <> 0) then
    begin
      RegWriteStringValue(HKCU, ExtKey, ASSOC_BACKUP_VALUE, CurrentDefault);
    end;
  end;
  RegWriteStringValue(HKCU, ExtKey, '', NewProgId);
end;

procedure UnassociateExtension(const Ext, OurProgId: string);
var
  ExtKey: string;
  CurrentDefault: string;
  BackupProgId: string;
  HasBackup: Boolean;
begin
  ExtKey := 'Software\Classes\.' + Ext;
  HasBackup := RegQueryStringValue(HKCU, ExtKey, ASSOC_BACKUP_VALUE, BackupProgId);
  RegDeleteValue(HKCU, ExtKey, ASSOC_BACKUP_VALUE);

  if RegQueryStringValue(HKCU, ExtKey, '', CurrentDefault) then
  begin
    if CompareText(CurrentDefault, OurProgId) = 0 then
    begin
      if HasBackup and (BackupProgId <> '') and (CompareText(BackupProgId, OurProgId) <> 0) then
        RegWriteStringValue(HKCU, ExtKey, '', BackupProgId)
      else
        RegDeleteValue(HKCU, ExtKey, '');
    end;
  end;

  RegDeleteKeyIfEmpty(HKCU, ExtKey + '\OpenWithProgids');
  RegDeleteKeyIfEmpty(HKCU, ExtKey);
end;

procedure CleanupLegacyNsisFileAssoc(const Ext, LegacyProgId: string);
var
  CurrentProgId: string;
begin
  RegDeleteValue(HKCU, 'Software\Classes\.' + Ext, LegacyProgId + '_backup');
  if RegQueryStringValue(HKCU, 'Software\Classes\.' + Ext, '', CurrentProgId) then
  begin
    if CompareText(CurrentProgId, LegacyProgId) = 0 then
      RegDeleteValue(HKCU, 'Software\Classes\.' + Ext, '');
  end;
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\' + LegacyProgId);
end;

procedure CleanupLegacyNsisArtifacts(const AppDir: string);
var
  LegacyDir: string;
  OldUninstExe: string;
  OldUninstCmd: string;
  UninstExeDir: string;
  MatchesLegacyDir: Boolean;
  MatchesUninstDir: Boolean;
begin
  LegacyDir := GetLegacyNsisInstallDir();
  MatchesLegacyDir := (LegacyDir <> '') and SamePath(LegacyDir, AppDir);

  OldUninstCmd := '';
  UninstExeDir := '';
  MatchesUninstDir := False;
  if RegQueryStringValue(HKCU, LEGACY_NSIS_UNINST_KEY, 'UninstallString', OldUninstCmd) then
  begin
    UninstExeDir := ExtractFileDir(StripWrappingQuotes(OldUninstCmd));
    MatchesUninstDir := (UninstExeDir <> '') and SamePath(UninstExeDir, AppDir);
  end;

  // Only remove the legacy NSIS uninstall entry and registry keys when we actually overwrote
  // the legacy NSIS installation directory. If the user picked a new directory interactively,
  // keep the legacy uninstall entry intact so the old copy can still be removed cleanly.
  if MatchesLegacyDir or MatchesUninstDir then
  begin
    OldUninstExe := AddBackslash(AppDir) + 'uninstall.exe';
    if FileExists(OldUninstExe) then
      DeleteFile(OldUninstExe);

    if (OldUninstCmd <> '') and
       (Pos('uninstall.exe', LowerCase(OldUninstCmd)) > 0) and
       (Pos('unins000.exe', LowerCase(OldUninstCmd)) = 0) then
    begin
      RegDeleteKeyIncludingSubkeys(HKCU, LEGACY_NSIS_UNINST_KEY);
    end;

    RegDeleteKeyIncludingSubkeys(HKCU, LEGACY_NSIS_PRODUCT_KEY);
    RegDeleteKeyIfEmpty(HKCU, LEGACY_NSIS_MANU_KEY);

    CleanupLegacyNsisFileAssoc('bdfproj', 'BDF Studio Project');
    CleanupLegacyNsisFileAssoc('ustx', 'OpenUtau Project');
    CleanupLegacyNsisFileAssoc('svp', 'Synthesizer V Project');
  end;
end;

function IsWebView2Installed(): Boolean;
var
  Ver: string;
begin
  Result := False;
  if RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WEBVIEW2_CLIENT_GUID, 'pv', Ver) then
    if (Ver <> '') and (Ver <> '0.0.0.0') then
    begin
      Result := True;
      Exit;
    end;
  if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WEBVIEW2_CLIENT_GUID, 'pv', Ver) then
    if (Ver <> '') and (Ver <> '0.0.0.0') then
    begin
      Result := True;
      Exit;
    end;
  if RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WEBVIEW2_CLIENT_GUID, 'pv', Ver) then
    if (Ver <> '') and (Ver <> '0.0.0.0') then
    begin
      Result := True;
      Exit;
    end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ErrorCode: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    // Register default file associations with third-party backup BEFORE cleaning up legacy NSIS
    // keys so any existing NSIS backup value is preserved first.
    AssociateExtension('bdfproj', 'BDFStudio.Project', 'BDF Studio Project');
    AssociateExtension('ustx', 'BDFStudio.OpenUtauProject', 'OpenUtau Project');
    AssociateExtension('svp', 'BDFStudio.SynthVProject', 'Synthesizer V Project');

    CleanupLegacyNsisArtifacts(ExpandConstant('{app}'));

    if (not WizardSilent) and (not IsWebView2Installed()) then
    begin
      if SuppressibleMsgBox(CustomMessage('WebView2Missing'), mbConfirmation, MB_YESNO, IDNO) = IDYES then
        ShellExec('open', WEBVIEW2_DOWNLOAD_URL, '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  InstalledScript: string;
  TempScript: string;
begin
  if CurUninstallStep = usUninstall then
  begin
    InstalledScript := ExpandConstant('{app}\resources\stop-processes.ps1');
    TempScript := ExpandConstant('{tmp}\bdf-stop-processes.ps1');
    if FileExists(InstalledScript) then
    begin
      if CopyFile(InstalledScript, TempScript, False) then
        StopBdfProcesses(ExpandConstant('{app}'), TempScript)
      else
        StopBdfProcesses(ExpandConstant('{app}'), InstalledScript);
    end;
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    UnassociateExtension('bdfproj', 'BDFStudio.Project');
    UnassociateExtension('ustx', 'BDFStudio.OpenUtauProject');
    UnassociateExtension('svp', 'BDFStudio.SynthVProject');
  end;
end;
