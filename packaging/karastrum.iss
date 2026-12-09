; KaraStrum Windows installer (Inno Setup 6.7). Built by packaging\build.ps1, which stages the files:
;   {#StageDir}\python\                  CPython 3.11 (python-build-standalone, unmodified; *.pdb, include\, libs\ removed)
;   {#StageDir}\app\                     server.py, analyze.py, launcher.pyw, pages, karastrum\, tools\,
;                                        packaging\ (hash-locked requirements, components.json, karastrum.ico), LICENSE.md,
;                                        vendor\ (third-party files the pages and the score export load - Signalsmith
;                                        Stretch, OpenSheetMusicDisplay - unmodified, with their LICENSE.txt)
;   {#StageDir}\LICENSE.md, THIRD-PARTY-NOTICES.txt
; Per-user install without administrator rights ({localappdata}\Programs\KaraStrum by default).
; Uninstalling removes the program and %LOCALAPPDATA%\KaraStrum (Python packages, models, logs, settings);
; the song library (Documents\KaraStrum\library) is kept unless the user says otherwise.
; KARASTRUM_LOCAL / KARASTRUM_DATA / KARASTRUM_LIBRARY (karastrum\paths.py) are honoured here too, so the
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
  #define IconFile "karastrum.ico"
#endif

[Setup]
AppId={{8C1B3E52-6F4A-4C1E-9B7A-2D5E7A1F0C43}
AppName=KaraStrum
AppVersion={#AppVersion}
AppVerName=KaraStrum {#AppVersion}
AppPublisher=ChouYangEn0401
AppPublisherURL=https://github.com/ChouYangEn/KaraStrum
AppSupportURL=https://github.com/ChouYangEn/KaraStrum/issues
AppUpdatesURL=https://github.com/ChouYangEn/KaraStrum/releases
AppCopyright=Copyright 2026 ChouYangEn0401
VersionInfoVersion={#AppVersion}
VersionInfoDescription=KaraStrum 安裝程式
DefaultDirName={autopf}\KaraStrum
DefaultGroupName=KaraStrum
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile={#StageDir}\LICENSE.md
OutputDir={#OutDir}
OutputBaseFilename=KaraStrum-Setup-{#AppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\app\packaging\karastrum.ico
UninstallDisplayName=KaraStrum {#AppVersion}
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
zhtw.FinishedLabel=KaraStrum 已安裝完成。%n%n第一次啟動時，請在「設定」頁下載分析需要的元件與模型（沒有 NVIDIA 顯示卡約 4 GB，NVIDIA 顯示卡版約 7 GB，只要做一次）。

[CustomMessages]
zhtw.LaunchKaraStrum=啟動 KaraStrum
zhtw.ShortcutComment=KaraStrum：YouTube 歌曲的和弦、拍點與逐字歌詞分析
zhtw.AskDeleteLibrary=要一併刪除曲庫（下載的歌曲與分析結果）嗎？%n%n%1%n%n建議選「否」保留，日後重新安裝可以直接使用。
zhtw.LibraryKept=你的歌曲仍保留在：%n%1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; an upgrade replaces the program files completely (env, models and the library are elsewhere)
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
; shortcuts of the legacy name (an update from AutoStrum <= 0.2.x): replaced by the KaraStrum ones
Type: files; Name: "{autoprograms}\AutoStrum.lnk"
Type: files; Name: "{autodesktop}\AutoStrum.lnk"

[Files]
Source: "{#StageDir}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\LICENSE.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\KaraStrum"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\launcher.pyw"""; \
  WorkingDir: "{app}\app"; IconFilename: "{app}\app\packaging\karastrum.ico"; Comment: "{cm:ShortcutComment}"
Name: "{autodesktop}\KaraStrum"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\launcher.pyw"""; \
  WorkingDir: "{app}\app"; IconFilename: "{app}\app\packaging\karastrum.ico"; Comment: "{cm:ShortcutComment}"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\launcher.pyw"""; WorkingDir: "{app}\app"; \
  Description: "{cm:LaunchKaraStrum}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; files Python writes at run time (__pycache__ ...)
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
Type: dirifempty; Name: "{app}"

[Code]
{ Before the rename (up to 0.2.x) the program was AutoStrum (legacy name): like karastrum\paths.py,
  KARASTRUM_<X> falls back to the legacy AUTOSTRUM_<X>, and a legacy ...\AutoStrum folder is still
  used while there is no ...\KaraStrum folder (nothing is moved). }
function NewOrLegacyEnv(X: String): String;
begin
  Result := GetEnv('KARASTRUM_' + X);
  if Trim(Result) = '' then
    Result := GetEnv('AUTOSTRUM_' + X); { legacy }
end;

function AppFolder(Parent: String): String;
begin
  Result := Parent + '\KaraStrum';
  if (not DirExists(Result)) and DirExists(Parent + '\AutoStrum') then { legacy }
    Result := Parent + '\AutoStrum'; { legacy }
end;

function IsAppFolderName(D: String): Boolean;
var
  N: String;
begin
  N := ExtractFileName(RemoveBackslashUnlessRoot(D));
  Result := (CompareText(N, 'KaraStrum') = 0) or (CompareText(N, 'AutoStrum') = 0); { legacy }
end;

function LocalDir(): String;
begin
  Result := NewOrLegacyEnv('LOCAL');
  if Result = '' then
    Result := AppFolder(ExpandConstant('{localappdata}'));
end;

function DefaultLibraryDir(): String;
begin
  Result := NewOrLegacyEnv('LIBRARY');
  if Result = '' then begin
    Result := NewOrLegacyEnv('DATA');
    if Result = '' then
      Result := AppFolder(ExpandConstant('{userdocs}'));
    Result := Result + '\library';
  end;
end;

{ Ask a running KaraStrum (launcher.pyw writes its port, token and PIDs into LocalDir\run) to quit. }
procedure StopKaraStrum(AppDir: String);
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
  StopKaraStrum(ExpandConstant('{app}'));
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  StopKaraStrum(ExpandConstant('{app}'));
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
  C:\ProgramData\KaraStrum\<12 hex digits> (karastrum\setup_api.py torch_home()); models-location.txt
  names it. Only a folder of exactly that shape is removed. }
procedure DeleteAsciiModels(D: String);
var
  S: AnsiString;
  P: String;
begin
  if LoadStringFromFile(D + '\models-location.txt', S) then begin
    P := Trim(String(S));
    if (P <> '') and (Length(ExtractFileName(P)) = 12) and
       IsAppFolderName(ExtractFileDir(P)) then begin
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
  { KARASTRUM_LOCAL pointing at some other folder (e.g. D:\): leave it alone }
  if not IsAppFolderName(D) then begin
    Log('not removing ' + D + ': the folder is not named KaraStrum (or the legacy AutoStrum)');
    exit;
  end;
  DeleteAsciiModels(D);
  { only what KaraStrum itself creates there - never the whole folder blindly }
  RemoveTree(D + '\env');
  RemoveTree(D + '\models');
  RemoveTree(D + '\cache');
  RemoveTree(D + '\logs');
  RemoveTree(D + '\run');
  DeleteFile(D + '\settings.json');
  DeleteFile(D + '\settings.json.tmp');
  DeleteFile(D + '\selfcheck.json');
  DeleteFile(D + '\selfcheck.json.tmp');
  DeleteFile(D + '\update.json');
  { backups and leftovers of data migrations (karastrum/migrate.py): settings.json.bak-v1, *.migrate-tmp }
  DelTree(D + '\settings.json.bak-v*', False, True, False);
  DelTree(D + '\*.migrate-tmp', False, True, False);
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
