; BDF Studio Windows x64 Per-User Installer (Inno Setup 7 / 6.7+)
; Replaces Tauri's legacy NSIS bundle with modern Win11 dynamic light/dark UI,
; seamless in-place upgrades, and clean migration from older NSIS installs.

#ifndef MyAppVersion
  #define MyAppVersion "0.3.0"
#endif

#ifndef MyAppNumericVersion
  #define MyAppNumericVersion "0.3.0.0"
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
DirExistsWarning=no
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
chinesesimplified.StoppingProcesses=正在关闭正在运行的 BDF Studio 进程...
english.StoppingProcesses=Stopping running BDF Studio processes...
chinesesimplified.CleaningOldRuntime=正在清理旧版运行时文件...
english.CleaningOldRuntime=Cleaning up previous runtime files...
chinesesimplified.UninstallAiPrompt=是否同时删除已下载的模型与依赖？%n%n选择“是”将删除独立运行环境以及 SoulX、ACE-Step 模型文件；工程、音频和 DiffSinger 声库会保留。%n选择“否”将保留上述文件，重新安装后可直接使用。
english.UninstallAiPrompt=Delete downloaded models and dependencies as well?%n%nChoose Yes to remove the isolated Python environment and SoulX/ACE-Step model files; projects, rendered audio, and DiffSinger voicebanks will be kept.%nChoose No to keep them for immediate reuse after reinstalling.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Keep the pre-install helper at chunk 0 with solidbreak on the next entry so
; ExtractTemporaryFile in PrepareToInstall never seeks through the full solid runtime stream.
; MergeDuplicateFiles (default yes) lets the installed copy below reuse chunk 0.
Source: "stop-processes.ps1"; Flags: dontcopy noencryption
Source: "{#MyMainExe}"; DestDir: "{app}"; DestName: "bdf-studio.exe"; Flags: ignoreversion solidbreak
Source: "{#MyRuntimeDir}\*"; DestDir: "{app}\resources\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "stop-processes.ps1"; DestDir: "{app}\resources"; Flags: ignoreversion
Source: "cleanup-ai-root.ps1"; DestDir: "{app}\resources"; Flags: ignoreversion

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

[UninstallDelete]
; Remove runtime bytecode caches (__pycache__/*.nbc/*.nbi) created after install, then drop the
; now-empty parents without recursively deleting {app} so user files beside the app survive.
Type: filesandordirs; Name: "{app}\resources\runtime"
Type: dirifempty; Name: "{app}\resources"
Type: dirifempty; Name: "{app}"

[Run]
Filename: "{app}\bdf-studio.exe"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent; Check: ShouldShowInteractiveLaunchCheckbox
Filename: "{app}\bdf-studio.exe"; Flags: nowait; Check: ShouldAutoStartAfterUpdate

[Code]
const
  INNO_UNINST_KEY = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{9B7F5C42-3F81-4B6E-A3E4-6C1D8F2A9014}_is1';
  LEGACY_NSIS_UNINST_KEY = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\BDF Studio';
  LEGACY_NSIS_PRODUCT_KEY = 'Software\bdf\BDF Studio';
  LEGACY_NSIS_MANU_KEY = 'Software\bdf';
  ASSOC_BACKUP_VALUE = 'BDFStudio_backup';
  WEBVIEW2_CLIENT_GUID = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WEBVIEW2_DOWNLOAD_URL = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';
  BM_CLICK = $00F5;
  PM_REMOVE = $0001;
  WM_QUIT = $0012;
  SEE_MASK_NOCLOSEPROCESS = $00000040;
  SEE_MASK_FLAG_NO_UI = $00000400;
  WAIT_OBJECT_0 = $00000000;
  WAIT_TIMEOUT = $00000102;
  TH32CS_SNAPPROCESS = $00000002;
  PROCESS_QUERY_LIMITED_INFORMATION = $00001000;
  INVALID_HANDLE_VALUE = $FFFFFFFF;
  STAGED_RUNTIME_PREFIX = '.bdf-runtime-old-';

type
  TWndMsg = record
    hwnd: HWND;
    message: UINT;
    wParam: WPARAM;
    lParam: LPARAM;
    time: DWORD;
    ptX: LongInt;
    ptY: LongInt;
  end;

  { Matches Win32 SHELLEXECUTEINFOW / PROCESSENTRY32W for the 32-bit Setup.e32 stub (60 / 556 bytes). }
  TShellExecuteInfoW = record
    cbSize: DWORD;
    fMask: Cardinal;
    Wnd: HWND;
    lpVerb: string;
    lpFile: string;
    lpParameters: string;
    lpDirectory: string;
    nShow: Integer;
    hInstApp: THandle;
    lpIDList: DWORD_PTR;
    lpClass: string;
    hkeyClass: THandle;
    dwHotKey: DWORD;
    hMonitor: THandle;
    hProcess: THandle;
  end;

  TProcessEntry32W = record
    dwSize: DWORD;
    cntUsage: DWORD;
    th32ProcessID: DWORD;
    th32DefaultHeapID: DWORD_PTR;
    th32ModuleID: DWORD;
    cntThreads: DWORD;
    th32ParentProcessID: DWORD;
    pcPriClassBase: LongInt;
    dwFlags: DWORD;
    szExeFile: array[0..259] of Char;
  end;

var
  IsLegacyNsisMigration: Boolean;
  IsLegacyPassiveUpdate: Boolean;
  LegacyDesktopShortcutExisted: Boolean;
  AppliedMigrationTaskDefault: Boolean;
  IsBlockingHelperRunning: Boolean;
  StagedOldRuntimeDir: string;
  StagedRuntimeTargetDir: string;

function SetEnvironmentVariableW(lpName, lpValue: string): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function ClearEnvironmentVariableW(lpName: string; lpValue: DWORD_PTR): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function ShellExecuteExW(var lpExecInfo: TShellExecuteInfoW): BOOL;
  external 'ShellExecuteExW@shell32.dll stdcall';

function WaitForSingleObject(hHandle: THandle; dwMilliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';

function GetExitCodeProcess(hProcess: THandle; var lpExitCode: DWORD): BOOL;
  external 'GetExitCodeProcess@kernel32.dll stdcall';

function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

function GetCurrentProcessId: DWORD;
  external 'GetCurrentProcessId@kernel32.dll stdcall';

function CreateToolhelp32Snapshot(dwFlags, th32ProcessID: DWORD): THandle;
  external 'CreateToolhelp32Snapshot@kernel32.dll stdcall';

function Process32FirstW(hSnapshot: THandle; var lppe: TProcessEntry32W): BOOL;
  external 'Process32FirstW@kernel32.dll stdcall';

function Process32NextW(hSnapshot: THandle; var lppe: TProcessEntry32W): BOOL;
  external 'Process32NextW@kernel32.dll stdcall';

function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: BOOL; dwProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';

function QueryFullProcessImageNameW(hProcess: THandle; dwFlags: DWORD; lpExeName: string; var lpdwSize: DWORD): BOOL;
  external 'QueryFullProcessImageNameW@kernel32.dll stdcall';

function SetFileAttributesW(lpFileName: string; dwFileAttributes: DWORD): BOOL;
  external 'SetFileAttributesW@kernel32.dll stdcall';

function GetTickCount: DWORD;
  external 'GetTickCount@kernel32.dll stdcall';

function PeekMessageW(var lpMsg: TWndMsg; hWnd: HWND; wMsgFilterMin, wMsgFilterMax, wRemoveMsg: UINT): BOOL;
  external 'PeekMessageW@user32.dll stdcall';

function TranslateMessage(var lpMsg: TWndMsg): BOOL;
  external 'TranslateMessage@user32.dll stdcall';

function DispatchMessageW(var lpMsg: TWndMsg): LongInt;
  external 'DispatchMessageW@user32.dll stdcall';

procedure PostQuitMessage(nExitCode: Integer);
  external 'PostQuitMessage@user32.dll stdcall';

procedure AppProcessMessage();
var
  Msg: TWndMsg;
begin
  while PeekMessageW(Msg, 0, 0, 0, PM_REMOVE) do
  begin
    if Msg.message = WM_QUIT then
    begin
      PostQuitMessage(Integer(Msg.wParam));
      Exit;
    end;
    TranslateMessage(Msg);
    DispatchMessageW(Msg);
  end;
end;

function StartsWithPathPrefix(const Path, Prefix: string): Boolean;
begin
  Result := (Length(Path) >= Length(Prefix)) and
            (CompareText(Copy(Path, 1, Length(Prefix)), Prefix) = 0);
end;

function IsPotentialBdfExeName(const ExeName: string): Boolean;
begin
  Result :=
    (CompareText(ExeName, 'bdf-studio.exe') = 0) or
    (CompareText(ExeName, 'python.exe') = 0) or
    (CompareText(ExeName, 'pythonw.exe') = 0) or
    (CompareText(ExeName, 'python3.exe') = 0) or
    (CompareText(ExeName, 'ffmpeg.exe') = 0) or
    (CompareText(ExeName, 'ffplay.exe') = 0) or
    (CompareText(ExeName, 'ffprobe.exe') = 0) or
    (CompareText(ExeName, 'bdf-server.exe') = 0) or
    (CompareText(ExeName, 'bdf-mcp.exe') = 0) or
    (CompareText(ExeName, 'bdf-tool.exe') = 0) or
    (CompareText(ExeName, 'uvicorn.exe') = 0) or
    (CompareText(ExeName, 'piper.exe') = 0) or
    (CompareText(ExeName, 'piper-tts.exe') = 0);
end;

function ProcessEntryExeName(const Pe: TProcessEntry32W): string;
var
  I: Integer;
begin
  Result := '';
  for I := 0 to 259 do
  begin
    if Pe.szExeFile[I] = #0 then
      Break;
    Result := Result + Pe.szExeFile[I];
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

function HasPotentiallyRunningBdfProcess(const TargetDir: string): Boolean;
var
  Root: string;
  ShellExe: string;
  RuntimeRoot: string;
  SelfPid: DWORD;
  Snap: THandle;
  Pe: TProcessEntry32W;
  ExeName: string;
  ProcHandle: THandle;
  PathBuf: string;
  PathLen: DWORD;
begin
  Result := False;
  if (TargetDir = '') or (not DirExists(TargetDir)) then
    Exit;

  Root := AddBackslash(NormalizePath(TargetDir));
  // Short (8.3), relative, or extended-length paths may not text-match QueryFullProcessImageNameW;
  // fall back to stop-processes.ps1, which canonicalizes via System.IO.Path.GetFullPath.
  if (Pos('~', Root) > 0) or (Pos('..', Root) > 0) or StartsWithPathPrefix(Root, '\\?\') then
  begin
    Result := True;
    Exit;
  end;
  ShellExe := Root + 'bdf-studio.exe';
  RuntimeRoot := Root + 'resources\runtime\';
  SelfPid := GetCurrentProcessId();

  Snap := CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
  if (Snap = 0) or (Snap = INVALID_HANDLE_VALUE) then
  begin
    Result := True;
    Exit;
  end;
  try
    Pe.dwSize := SizeOf(Pe);
    if not Process32FirstW(Snap, Pe) then
    begin
      Result := True;
      Exit;
    end;
    repeat
      if Pe.th32ProcessID <> SelfPid then
      begin
        ExeName := ProcessEntryExeName(Pe);
        if IsPotentialBdfExeName(ExeName) then
        begin
          ProcHandle := OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, Pe.th32ProcessID);
          if ProcHandle = 0 then
          begin
            // Cannot inspect image path; conservatively run stop-processes.ps1.
            Result := True;
            Exit;
          end;
          try
            PathLen := 1024;
            PathBuf := StringOfChar(#0, PathLen);
            if QueryFullProcessImageNameW(ProcHandle, 0, PathBuf, PathLen) then
            begin
              PathBuf := Copy(PathBuf, 1, PathLen);
              if StartsWithPathPrefix(PathBuf, '\\?\') then
                PathBuf := Copy(PathBuf, 5, Length(PathBuf) - 4);
              if (CompareText(PathBuf, ShellExe) = 0) or StartsWithPathPrefix(PathBuf, RuntimeRoot) then
              begin
                Result := True;
                Exit;
              end;
            end
            else
            begin
              Result := True;
              Exit;
            end;
          finally
            CloseHandle(ProcHandle);
          end;
        end;
      end;
    until not Process32NextW(Snap, Pe);
  finally
    CloseHandle(Snap);
  end;
end;

function ExecHiddenWithPump(const Filename, Params: string; const AllowPump: Boolean; var ResultCode: Integer): Boolean;
var
  Sei: TShellExecuteInfoW;
  ExitCode: DWORD;
  WaitRes: DWORD;
  PrevBackEnabled: Boolean;
  PrevNextEnabled: Boolean;
  PrevCancelEnabled: Boolean;
  SavedButtons: Boolean;
begin
  Result := False;
  ResultCode := -1;
  if not AllowPump then
  begin
    Result := Exec(Filename, Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Exit;
  end;

  Sei.cbSize := SizeOf(Sei);
  Sei.fMask := SEE_MASK_NOCLOSEPROCESS or SEE_MASK_FLAG_NO_UI;
  Sei.Wnd := 0;
  Sei.lpVerb := 'open';
  Sei.lpFile := Filename;
  Sei.lpParameters := Params;
  Sei.lpDirectory := '';
  Sei.nShow := SW_HIDE;
  Sei.hInstApp := 0;
  Sei.lpIDList := 0;
  Sei.lpClass := '';
  Sei.hkeyClass := 0;
  Sei.dwHotKey := 0;
  Sei.hMonitor := 0;
  Sei.hProcess := 0;

  if not ShellExecuteExW(Sei) then
    Exit;

  if Sei.hProcess = 0 then
  begin
    ResultCode := 0;
    Result := True;
    Exit;
  end;

  SavedButtons := (not IsUninstaller) and (not WizardSilent);
  PrevBackEnabled := False;
  PrevNextEnabled := False;
  PrevCancelEnabled := False;
  IsBlockingHelperRunning := True;
  if SavedButtons then
  begin
    PrevBackEnabled := WizardForm.BackButton.Enabled;
    PrevNextEnabled := WizardForm.NextButton.Enabled;
    PrevCancelEnabled := WizardForm.CancelButton.Enabled;
    WizardForm.BackButton.Enabled := False;
    WizardForm.NextButton.Enabled := False;
    WizardForm.CancelButton.Enabled := False;
  end;
  try
    repeat
      WaitRes := WaitForSingleObject(Sei.hProcess, 50);
      AppProcessMessage();
    until WaitRes <> WAIT_TIMEOUT;
    if WaitRes = WAIT_OBJECT_0 then
    begin
      ExitCode := 0;
      if GetExitCodeProcess(Sei.hProcess, ExitCode) then
        ResultCode := Integer(ExitCode);
      Result := True;
    end
    else
      Log('ExecHiddenWithPump WaitForSingleObject returned ' + IntToStr(WaitRes));
  finally
    CloseHandle(Sei.hProcess);
    if SavedButtons then
    begin
      WizardForm.BackButton.Enabled := PrevBackEnabled;
      WizardForm.NextButton.Enabled := PrevNextEnabled;
      WizardForm.CancelButton.Enabled := PrevCancelEnabled;
    end;
    IsBlockingHelperRunning := False;
  end;
end;

procedure PumpIfDue(const AllowPump: Boolean; var LastPumpTick: DWORD);
var
  NowTick: DWORD;
begin
  if not AllowPump then
    Exit;
  NowTick := GetTickCount();
  if (NowTick - LastPumpTick) >= 30 then
  begin
    AppProcessMessage();
    LastPumpTick := NowTick;
  end;
end;

function DelTreeWithPumpRecursive(const DirPath: string; const AllowPump: Boolean; var LastPumpTick: DWORD): Boolean;
var
  FindRec: TFindRec;
  ChildPath: string;
  SubOk: Boolean;
begin
  Result := True;
  if not DirExists(DirPath) then
    Exit;
  if FindFirst(AddBackslash(DirPath) + '*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        begin
          ChildPath := AddBackslash(DirPath) + FindRec.Name;
          if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
          begin
            // Never traverse symlinks/junctions when clearing the runtime tree.
            if (FindRec.Attributes and FILE_ATTRIBUTE_REPARSE_POINT) = 0 then
            begin
              SubOk := DelTreeWithPumpRecursive(ChildPath, AllowPump, LastPumpTick);
              if not SubOk then
                Result := False;
            end;
            if (FindRec.Attributes and FILE_ATTRIBUTE_READONLY) <> 0 then
              SetFileAttributesW(ChildPath, FindRec.Attributes and (not FILE_ATTRIBUTE_READONLY));
            if not RemoveDir(ChildPath) then
              Result := False;
          end
          else
          begin
            if (FindRec.Attributes and FILE_ATTRIBUTE_READONLY) <> 0 then
              SetFileAttributesW(ChildPath, FindRec.Attributes and (not FILE_ATTRIBUTE_READONLY));
            if not DeleteFile(ChildPath) then
              Result := False;
          end;
          PumpIfDue(AllowPump, LastPumpTick);
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
  if not RemoveDir(DirPath) then
    Result := False;
  PumpIfDue(AllowPump, LastPumpTick);
end;

function DelTreeWithPump(const DirPath: string; const AllowPump: Boolean): Boolean;
var
  LastPumpTick: DWORD;
  PrevBackEnabled: Boolean;
  PrevNextEnabled: Boolean;
  PrevCancelEnabled: Boolean;
  SavedButtons: Boolean;
begin
  LastPumpTick := GetTickCount();
  SavedButtons := AllowPump and (not IsUninstaller) and (not WizardSilent);
  PrevBackEnabled := False;
  PrevNextEnabled := False;
  PrevCancelEnabled := False;
  if SavedButtons then
  begin
    IsBlockingHelperRunning := True;
    PrevBackEnabled := WizardForm.BackButton.Enabled;
    PrevNextEnabled := WizardForm.NextButton.Enabled;
    PrevCancelEnabled := WizardForm.CancelButton.Enabled;
    WizardForm.BackButton.Enabled := False;
    WizardForm.NextButton.Enabled := False;
    WizardForm.CancelButton.Enabled := False;
  end;
  try
    Result := DelTreeWithPumpRecursive(DirPath, AllowPump, LastPumpTick);
  finally
    if SavedButtons then
    begin
      WizardForm.BackButton.Enabled := PrevBackEnabled;
      WizardForm.NextButton.Enabled := PrevNextEnabled;
      WizardForm.CancelButton.Enabled := PrevCancelEnabled;
      IsBlockingHelperRunning := False;
    end;
  end;
end;

function GetUniqueStagedRuntimeDir(const ResourcesDir: string): string;
var
  BaseName: string;
  Candidate: string;
  Suffix: Integer;
begin
  BaseName := STAGED_RUNTIME_PREFIX + IntToStr(GetTickCount());
  Candidate := AddBackslash(ResourcesDir) + BaseName;
  Suffix := 1;
  while FileOrDirExists(Candidate) do
  begin
    Candidate := AddBackslash(ResourcesDir) + BaseName + '_' + IntToStr(Suffix);
    Inc(Suffix);
  end;
  Result := Candidate;
end;

procedure CleanupStagedOldRuntimes(const ResourcesDir: string; const AllowPump: Boolean);
var
  FindRec: TFindRec;
  Candidate: string;
  DirsToRemove: array of string;
  Count: Integer;
  I: Integer;
begin
  if not DirExists(ResourcesDir) then
    Exit;
  Count := 0;
  if FindFirst(AddBackslash(ResourcesDir) + STAGED_RUNTIME_PREFIX + '*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Name <> '.') and (FindRec.Name <> '..') and
           ((FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and
           (CompareText(Copy(FindRec.Name, 1, Length(STAGED_RUNTIME_PREFIX)), STAGED_RUNTIME_PREFIX) = 0) then
        begin
          Candidate := AddBackslash(ResourcesDir) + FindRec.Name;
          SetArrayLength(DirsToRemove, Count + 1);
          DirsToRemove[Count] := Candidate;
          Inc(Count);
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
  if (Count > 0) and AllowPump and (not IsUninstaller) and (not WizardSilent) then
  begin
    WizardForm.StatusLabel.Caption := CustomMessage('CleaningOldRuntime');
    WizardForm.FilenameLabel.Caption := '';
    WizardForm.StatusLabel.Update;
  end;
  for I := 0 to Count - 1 do
  begin
    if not DelTreeWithPump(DirsToRemove[I], AllowPump) then
      Log('Failed to remove stale runtime staging directory: ' + DirsToRemove[I]);
  end;
end;

procedure StageOldRuntimeForCleanup(const AppDir: string; const AllowPump: Boolean);
var
  ResourcesDir: string;
  RuntimeDir: string;
  Candidate: string;
  Attempt: Integer;
  LastPumpTick: DWORD;
  PrevBackEnabled: Boolean;
  PrevNextEnabled: Boolean;
  PrevCancelEnabled: Boolean;
  SavedButtons: Boolean;
begin
  StagedOldRuntimeDir := '';
  StagedRuntimeTargetDir := '';
  ResourcesDir := AddBackslash(AppDir) + 'resources';
  RuntimeDir := AddBackslash(ResourcesDir) + 'runtime';
  if not DirExists(ResourcesDir) then
    Exit;

  // Sweep any leftover staging dirs from an interrupted prior install.
  CleanupStagedOldRuntimes(ResourcesDir, AllowPump);

  if not DirExists(RuntimeDir) then
    Exit;

  // Atomically rename the old runtime aside so extraction starts immediately;
  // delete the staged directory in ssPostInstall with periodic message pumping.
  Candidate := GetUniqueStagedRuntimeDir(ResourcesDir);
  LastPumpTick := GetTickCount();
  SavedButtons := AllowPump and (not IsUninstaller) and (not WizardSilent);
  PrevBackEnabled := False;
  PrevNextEnabled := False;
  PrevCancelEnabled := False;
  if SavedButtons then
  begin
    IsBlockingHelperRunning := True;
    PrevBackEnabled := WizardForm.BackButton.Enabled;
    PrevNextEnabled := WizardForm.NextButton.Enabled;
    PrevCancelEnabled := WizardForm.CancelButton.Enabled;
    WizardForm.BackButton.Enabled := False;
    WizardForm.NextButton.Enabled := False;
    WizardForm.CancelButton.Enabled := False;
  end;
  try
    for Attempt := 1 to 6 do
    begin
      if RenameFile(RuntimeDir, Candidate) then
      begin
        StagedOldRuntimeDir := Candidate;
        StagedRuntimeTargetDir := RuntimeDir;
        Exit;
      end;
      if Attempt < 6 then
      begin
        PumpIfDue(AllowPump, LastPumpTick);
        Sleep(150);
      end;
    end;
  finally
    if SavedButtons then
    begin
      WizardForm.BackButton.Enabled := PrevBackEnabled;
      WizardForm.NextButton.Enabled := PrevNextEnabled;
      WizardForm.CancelButton.Enabled := PrevCancelEnabled;
      IsBlockingHelperRunning := False;
    end;
  end;

  Log('Could not rename old runtime directory aside; falling back to in-place cleanup: ' + RuntimeDir);
  if AllowPump and (not WizardSilent) then
  begin
    WizardForm.StatusLabel.Caption := CustomMessage('CleaningOldRuntime');
    WizardForm.FilenameLabel.Caption := '';
    WizardForm.StatusLabel.Update;
  end;
  DelTreeWithPump(RuntimeDir, AllowPump);
end;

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

function SamePath(const A, B: string): Boolean;
var
  NormA, NormB: string;
begin
  NormA := NormalizePath(A);
  NormB := NormalizePath(B);
  Result := (NormA <> '') and (NormB <> '') and (CompareText(NormA, NormB) = 0);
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

function ShouldShowInteractiveLaunchCheckbox(): Boolean;
begin
  Result := (not WizardSilent) and (not IsLegacyPassiveUpdate);
end;

function ShouldAutoStartAfterUpdate(): Boolean;
begin
  Result := (WizardSilent or IsLegacyPassiveUpdate) and (HasCmdSwitch('/BDF_AUTOSTART') or HasCmdSwitch('/R'));
end;

procedure StopBdfProcesses(const TargetDir, ScriptPath: string);
var
  ResultCode: Integer;
  Params: string;
  ExecOk: Boolean;
  AllowPump: Boolean;
  ShowPreparingText: Boolean;
begin
  if (TargetDir = '') or (not FileExists(ScriptPath)) then
    Exit;
  if not HasPotentiallyRunningBdfProcess(TargetDir) then
  begin
    Log('StopBdfProcesses skipped: no running BDF Studio processes detected.');
    Exit;
  end;

  AllowPump := (not IsUninstaller) and (not WizardSilent);
  ShowPreparingText := AllowPump and (not WizardForm.PreparingLabel.Visible);
  if AllowPump then
  begin
    WizardForm.PreparingLabel.Caption := CustomMessage('StoppingProcesses');
    WizardForm.PreparingLabel.Visible := True;
    WizardForm.PreparingLabel.Update;
  end;

  SetEnvironmentVariableW('BDF_INSTALL_DIR', TargetDir);
  SetEnvironmentVariableW('BDF_NSIS_INSTDIR', TargetDir);
  try
    Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ScriptPath + '"';
    ExecOk := ExecHiddenWithPump(
      ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      Params,
      AllowPump,
      ResultCode
    );
    if not ExecOk then
      Log('StopBdfProcesses failed to launch powershell.exe (code ' + IntToStr(ResultCode) + ')')
    else if ResultCode <> 0 then
      Log('StopBdfProcesses exited with code ' + IntToStr(ResultCode));
  finally
    ClearEnvironmentVariableW('BDF_INSTALL_DIR', 0);
    ClearEnvironmentVariableW('BDF_NSIS_INSTDIR', 0);
    if ShowPreparingText then
      WizardForm.PreparingLabel.Visible := False;
  end;
end;

function InitializeSetup(): Boolean;
var
  LegacyDir: string;
begin
  Result := True;
  LegacyDir := GetLegacyNsisInstallDir();
  IsLegacyNsisMigration := (not HasExistingInnoInstall()) and (LegacyDir <> '');
  // Legacy v0.1.0-v0.1.3 NSIS clients launch updates with "/P /R /UPDATE".
  // Run passive mode in-process (Inno Setup 7 denies Exec/ShellExec on {srcexe} with ERROR_ACCESS_DENIED).
  IsLegacyPassiveUpdate := HasCmdSwitch('/P') and HasCmdSwitch('/UPDATE') and (not WizardSilent);
  LegacyDesktopShortcutExisted := FileExists(ExpandConstant('{autodesktop}\BDF Studio.lnk'));
  AppliedMigrationTaskDefault := False;
  IsBlockingHelperRunning := False;
  StagedOldRuntimeDir := '';
  StagedRuntimeTargetDir := '';
end;

procedure CancelButtonClick(CurPageID: Integer; var Cancel, Confirm: Boolean);
begin
  if IsBlockingHelperRunning then
  begin
    Cancel := False;
    Confirm := False;
  end;
end;

procedure DeinitializeSetup();
begin
  if (StagedOldRuntimeDir <> '') and DirExists(StagedOldRuntimeDir) then
  begin
    // Restore the previous runtime immediately if install aborted before replacing it
    // (RemoveDir only succeeds if rollback left an empty directory behind).
    if (StagedRuntimeTargetDir <> '') and
       ((not DirExists(StagedRuntimeTargetDir)) or RemoveDir(StagedRuntimeTargetDir)) then
    begin
      if RenameFile(StagedOldRuntimeDir, StagedRuntimeTargetDir) then
      begin
        StagedOldRuntimeDir := '';
        StagedRuntimeTargetDir := '';
        Exit;
      end;
    end;
    DelTreeWithPump(StagedOldRuntimeDir, False);
    StagedOldRuntimeDir := '';
    StagedRuntimeTargetDir := '';
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if IsLegacyPassiveUpdate then
  begin
    if (PageID = wpSelectDir) or (PageID = wpSelectTasks) or (PageID = wpReady) then
      Result := True;
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  // Inno Setup populates WizardForm.TasksList after InitializeWizard (before wpSelectTasks/wpReady).
  // Apply the preserved desktop-shortcut default once here so interactive, passive, and silent
  // migrations from legacy NSIS all keep the user's prior shortcut state.
  if (not AppliedMigrationTaskDefault) and
     (((CurPageID = wpSelectTasks) or (CurPageID = wpReady)) or (CurPageID = wpPreparing)) then
  begin
    AppliedMigrationTaskDefault := True;
    if IsLegacyNsisMigration and (not LegacyDesktopShortcutExisted) and
       (not HasCmdSwitchPrefix('/TASKS=')) and (not HasCmdSwitchPrefix('/MERGETASKS=')) then
    begin
      WizardSelectTasks('!desktopicon');
    end;
  end;

  if IsLegacyPassiveUpdate then
  begin
    if (CurPageID = wpReady) or (CurPageID = wpFinished) then
      PostMessage(WizardForm.NextButton.Handle, BM_CLICK, 0, 0);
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
  if CurStep = ssInstall then
  begin
    StageOldRuntimeForCleanup(ExpandConstant('{app}'), not WizardSilent);
  end
  else if CurStep = ssPostInstall then
  begin
    if (StagedOldRuntimeDir <> '') and DirExists(StagedOldRuntimeDir) then
    begin
      if not WizardSilent then
      begin
        WizardForm.StatusLabel.Caption := CustomMessage('CleaningOldRuntime');
        WizardForm.FilenameLabel.Caption := '';
        WizardForm.StatusLabel.Update;
      end;
      if not DelTreeWithPump(StagedOldRuntimeDir, not WizardSilent) then
        Log('Failed to remove staged old runtime directory: ' + StagedOldRuntimeDir);
    end;
    StagedOldRuntimeDir := '';
    StagedRuntimeTargetDir := '';

    // Register default file associations with third-party backup BEFORE cleaning up legacy NSIS
    // keys so any existing NSIS backup value is preserved first.
    AssociateExtension('bdfproj', 'BDFStudio.Project', 'BDF Studio Project');
    AssociateExtension('ustx', 'BDFStudio.OpenUtauProject', 'OpenUtau Project');
    AssociateExtension('svp', 'BDFStudio.SynthVProject', 'Synthesizer V Project');

    CleanupLegacyNsisArtifacts(ExpandConstant('{app}'));

    if (not WizardSilent) and (not IsLegacyPassiveUpdate) and (not IsWebView2Installed()) then
    begin
      if SuppressibleMsgBox(CustomMessage('WebView2Missing'), mbConfirmation, MB_YESNO, IDNO) = IDYES then
        ShellExec('open', WEBVIEW2_DOWNLOAD_URL, '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
    end;
  end;
end;

function RunAiRootCleanupScript(const ScriptPath, Action: string): Integer;
var
  Params: string;
  ExecOk: Boolean;
begin
  Result := 0;
  if (ScriptPath = '') or (not FileExists(ScriptPath)) then
    Exit;
  Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ScriptPath + '" -Action ' + Action;
  ExecOk := Exec(
    ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    Params,
    '',
    SW_HIDE,
    ewWaitUntilTerminated,
    Result
  );
  if not ExecOk then
    Result := 0;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  InstalledScript: string;
  TempScript: string;
  InstalledCleanup: string;
  TempCleanup: string;
  HasAiData: Boolean;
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
    InstalledCleanup := ExpandConstant('{app}\resources\cleanup-ai-root.ps1');
    TempCleanup := ExpandConstant('{tmp}\bdf-cleanup-ai-root.ps1');
    if FileExists(InstalledCleanup) then
      CopyFile(InstalledCleanup, TempCleanup, False);
    CleanupStagedOldRuntimes(ExpandConstant('{app}\resources'), not UninstallSilent);
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    UnassociateExtension('bdfproj', 'BDFStudio.Project');
    UnassociateExtension('ustx', 'BDFStudio.OpenUtauProject');
    UnassociateExtension('svp', 'BDFStudio.SynthVProject');

    TempCleanup := ExpandConstant('{tmp}\bdf-cleanup-ai-root.ps1');
    if FileExists(TempCleanup) then
    begin
      if UninstallSilent then
      begin
        if HasCmdSwitch('/CLEAN_ENGINES') then
          RunAiRootCleanupScript(TempCleanup, 'clean');
      end
      else
      begin
        HasAiData := RunAiRootCleanupScript(TempCleanup, 'check') = 10;
        if HasAiData and (MsgBox(CustomMessage('UninstallAiPrompt'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES) then
          RunAiRootCleanupScript(TempCleanup, 'clean');
      end;
      DeleteFile(TempCleanup);
    end;
  end;
end;
