; AutoStrum Windows installer (Inno Setup 6.7). Built by packaging\build.ps1, which stages the files:
;   {#StageDir}\python\                  CPython 3.11 (python-build-standalone, unmodified; *.pdb, include\, libs\ removed)
;   {#StageDir}\app\                     server.py, analyze.py, launcher.pyw, pages, autostrum\, tools\,
;                                        packaging\ (hash-locked requirements, components.json, autostrum.ico), LICENSE.md,
;                                        vendor\ (third-party files the pages and the score export load - Signalsmith
;                                        Stretch, OpenSheetMusicDisplay - unmodified, with their LICENSE.txt)
;   {#StageDir}\LICENSE.md, THIRD-PARTY-NOTICES.txt
; Per-user install without administrator rights ({localappdata}\Programs\AutoStrum by default).
; Uninstalling removes the program and %LOCALAPPDATA%\AutoStrum (Python packages, models, logs, settings);
; the song library (Documents\AutoStrum\library) is kept unless the user says otherwise.
; AUTOSTRUM_LOCAL / AUTOSTRUM_DATA / AUTOSTRUM_LIBRARY (autostrum\paths.py) are honoured here too, so the
; smoke test (packaging\smoke_test.ps1) never touches the real folders.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef StageDir
  #define StageDir "_build\stage"
#endif
#ifndef OutDir
  #define OutDir "dist"
#endif
#ifndef IslDir
  #define IslDir "_build\isl"
#endif
#ifndef IconFile
  #define IconFile "autostrum.ico"
#endif

[Setup]
AppId={{8C1B3E52-6F4A-4C1E-9B7A-2D5E7A1F0C43}
AppName=AutoStrum
AppVersion={#AppVersion}
AppVerName=AutoStrum {#AppVersion}
AppPublisher=ChouYangEn0401
AppPublisherURL=https://github.com/ChouYangEn0401/Auto-Strum
AppSupportURL=https://github.com/ChouYangEn0401/Auto-Strum/issues
AppUpdatesURL=https://github.com/ChouYangEn0401/Auto-Strum/releases
AppCopyright=Copyright 2026 ChouYangEn0401
VersionInfoVersion={#AppVersion}
VersionInfoDescription=AutoStrum 安裝程式
DefaultDirName={autopf}\AutoStrum
DefaultGroupName=AutoStrum
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile={#StageDir}\LICENSE.md
OutputDir={#OutDir}
OutputBaseFilename=AutoStrum-Setup-{#AppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\app\packaging\autostrum.ico
UninstallDisplayName=AutoStrum {#AppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
ShowLanguageDialog=no
; running copies are stopped in PrepareToInstall / InitializeUninstall (launcher.pyw --stop)
CloseApplications=no
RestartApplications=no

[Languages]
Name: "zhtw"; MessagesFile: "{#IslDir}\ChineseTraditional.isl"

[Messages]
; messages newer than the unofficial Traditional Chinese translation (the rest of it is complete)
zhtw.RetryCancelSelectAction=選擇要怎麼做
zhtw.RetryCancelRetry=重試(&T)
zhtw.RetryCancelCancel=取消
zhtw.FinishedLabel=AutoStrum 已安裝完成。%n%n第一次啟動時，請在「設定」頁下載分析需要的元件與模型（沒有 NVIDIA 顯示卡約 4 GB，NVIDIA 顯示卡版約 7 GB，只要做一次）。

[CustomMessages]
zhtw.LaunchAutoStrum=啟動 AutoStrum
zhtw.ShortcutComment=AutoStrum：YouTube 歌曲的和弦、拍點與逐字歌詞分析
zhtw.AskDeleteLibrary=要一併刪除曲庫（下載的歌曲與分析結果）嗎？%n%n%1%n%n建議選「否」保留，日後重新安裝可以直接使用。
zhtw.LibraryKept=你的歌曲仍保留在：%n%1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; an upgrade replaces the program files completely (env, models and the library are elsewhere)
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#StageDir}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\LICENSE.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\AutoStrum"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\launcher.pyw"""; \
  WorkingDir: "{app}\app"; IconFilename: "{app}\app\packaging\autostrum.ico"; Comment: "{cm:ShortcutComment}"
Name: "{autodesktop}\AutoStrum"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\launcher.pyw"""; \
  WorkingDir: "{app}\app"; IconFilename: "{app}\app\packaging\autostrum.ico"; Comment: "{cm:ShortcutComment}"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\launcher.pyw"""; WorkingDir: "{app}\app"; \
  Description: "{cm:LaunchAutoStrum}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; files Python writes at run time (__pycache__ ...)
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
Type: dirifempty; Name: "{app}"

[Code]
function LocalDir(): String;
begin
  Result := GetEnv('AUTOSTRUM_LOCAL');
  if Result = '' then
    Result := ExpandConstant('{localappdata}\AutoStrum');
end;

function DefaultLibraryDir(): String;
begin
  Result := GetEnv('AUTOSTRUM_LIBRARY');
  if Result = '' then begin
    Result := GetEnv('AUTOSTRUM_DATA');
    if Result = '' then
      Result := ExpandConstant('{userdocs}\AutoStrum');
    Result := Result + '\library';
  end;
end;

{ Ask a running AutoStrum (launcher.pyw writes its port, token and PIDs into LocalDir\run) to quit. }
procedure StopAutoStrum(AppDir: String);
var
  Py, Launcher: String;
  Code: Integer;
begin
  Py := AppDir + '\python\pythonw.exe';
  Launcher := AppDir + '\app\launcher.pyw';
  if FileExists(Py) and FileExists(Launcher) and FileExists(LocalDir() + '\run\launcher.json') then begin
    if not Exec(Py, '-I "' + Launcher + '" --stop', AppDir + '\app', SW_HIDE, ewWaitUntilTerminated, Code) then
      Log('launcher --stop could not start');
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  StopAutoStrum(ExpandConstant('{app}'));
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  StopAutoStrum(ExpandConstant('{app}'));
end;

{ Remove a folder tree also when paths in it are longer than MAX_PATH (deep site-packages under a long
  profile path): rd with the \\?\ prefix first, Inno's DelTree for whatever is left. }
procedure RemoveTree(P: String);
var
  Code: Integer;
begin
  if (P = '') or not DirExists(P) then
    exit;
  Exec(ExpandConstant('{cmd}'), '/c rd /s /q "\\?\' + P + '"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  if DirExists(P) then
    DelTree(P, True, True, True);
end;

{ With a non-ASCII user folder the torch hub files live in an ASCII folder such as
  C:\ProgramData\AutoStrum\<12 hex digits> (autostrum\setup_api.py torch_home()); models-location.txt
  names it. Only a folder of exactly that shape is removed. }
procedure DeleteAsciiModels(D: String);
var
  S: AnsiString;
  P: String;
begin
  if LoadStringFromFile(D + '\models-location.txt', S) then begin
    P := Trim(String(S));
    if (P <> '') and (Length(ExtractFileName(P)) = 12) and
       (CompareText(ExtractFileName(ExtractFileDir(P)), 'AutoStrum') = 0) then begin
      RemoveTree(P);
      RemoveDir(ExtractFileDir(P));
    end;
    DeleteFile(D + '\models-location.txt');
  end;
end;

procedure DeleteLocalData();
var
  D: String;
begin
  D := LocalDir();
  { AUTOSTRUM_LOCAL pointing at some other folder (e.g. D:\): leave it alone }
  if CompareText(ExtractFileName(RemoveBackslashUnlessRoot(D)), 'AutoStrum') <> 0 then begin
    Log('not removing ' + D + ': the folder is not named AutoStrum');
    exit;
  end;
  DeleteAsciiModels(D);
  { only what AutoStrum itself creates there - never the whole folder blindly }
  RemoveTree(D + '\env');
  RemoveTree(D + '\models');
  RemoveTree(D + '\cache');
  RemoveTree(D + '\logs');
  RemoveTree(D + '\run');
  DeleteFile(D + '\settings.json');
  DeleteFile(D + '\settings.json.tmp');
  DeleteFile(D + '\selfcheck.json');
  DeleteFile(D + '\selfcheck.json.tmp');
  RemoveDir(D);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Lib: String;
begin
  if CurUninstallStep = usPostUninstall then begin
    DeleteLocalData();
    Lib := DefaultLibraryDir();
    if DirExists(Lib) and not UninstallSilent() then begin
      if SuppressibleMsgBox(FmtMessage(CustomMessage('AskDeleteLibrary'), [Lib]), mbConfirmation,
                            MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then begin
        DelTree(Lib, True, True, True);
        RemoveDir(ExtractFileDir(Lib));
      end else
        MsgBox(FmtMessage(CustomMessage('LibraryKept'), [Lib]), mbInformation, MB_OK);
    end;
  end;
end;
