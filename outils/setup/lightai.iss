; Light AI Setup (Inno Setup 6.4 or newer). Built by outils/setup/build_setup.py, which gives:
;   AppVersion, StageDir (the files of Light AI), RuntimeId, OutDir, and RuntimeDir for the full Setup only.
; No administrator rights: Light AI writes in its own folder, so it must not be in Program Files.

#ifdef RuntimeDir
  #define OutName "LightAI-Setup-" + AppVersion
#else
  #define OutName "LightAI-Update-" + AppVersion + "-" + RuntimeId
#endif

[Setup]
AppId={{7B0E5B0C-6D0B-4C59-9B53-2C8B7E2B7A16}
AppName=Light AI
AppVersion={#AppVersion}
AppPublisher=Axiom
AppPublisherURL=https://github.com/axiomgitt/LightAI
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Light AI
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=2
WizardStyle=modern
SetupIconFile={#StageDir}\agent\assets\light_logo.ico
UninstallDisplayIcon={app}\LightAI.exe
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
OutputDir={#OutDir}
OutputBaseFilename={#OutName}

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"

[CustomMessages]
en.OldTitle=Do you already have Light AI?
fr.OldTitle=Avez-vous déjà Light AI ?
en.OldSub=Your models, battles and settings can come with you.
fr.OldSub=Vos modèles, combats et réglages peuvent être repris.
en.OldNo=No, this is my first installation
fr.OldNo=Non, c'est ma première installation
en.OldYes=Yes, copy my models, battles and settings from my old folder
fr.OldYes=Oui, copier mes modèles, combats et réglages depuis mon ancien dossier
en.OldAsk=Choose the old Light AI folder (the one that contains LightAI.exe). It is not changed or deleted.
fr.OldAsk=Choisissez l'ancien dossier de Light AI (celui qui contient LightAI.exe). Il n'est ni modifié ni supprimé.
en.OldBad=Light AI was not found in this folder. Choose the folder that contains LightAI.exe.
fr.OldBad=Light AI n'a pas été trouvé dans ce dossier. Choisissez le dossier qui contient LightAI.exe.
en.OneDrive=This folder is inside OneDrive, which can lock or upload the files of Light AI. Use it anyway?
fr.OneDrive=Ce dossier est dans OneDrive, qui peut bloquer ou envoyer en ligne les fichiers de Light AI. L'utiliser quand même ?
en.StillOpen=Light AI is still open. Close it, then start this Setup again.
fr.StillOpen=Light AI est encore ouvert. Fermez-le, puis relancez ce Setup.
en.NeedFull=This small update needs a Light AI installed with LightAI-Setup. Download LightAI-Setup.exe instead.
fr.NeedFull=Cette petite mise à jour a besoin d'un Light AI installé avec LightAI-Setup. Téléchargez plutôt LightAI-Setup.exe.
en.KeepData=Also delete your models, recorded battles and settings?%n%nChoose No to keep them for a later installation.
fr.KeepData=Supprimer aussi vos modèles, vos combats enregistrés et vos réglages ?%n%nChoisissez Non pour les garder pour une prochaine installation.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
#ifdef RuntimeDir
Type: filesandordirs; Name: "{app}\runtime"
#endif

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Excludes: "\LightAI.exe,\outils\adb\adb.exe,\outils\adb\AdbWinApi.dll,\outils\adb\AdbWinUsbApi.dll"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef RuntimeDir
Source: "{#RuntimeDir}\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif
; What the player already had: copied, never overwritten, and left in place by the uninstaller unless they ask.
Source: "{code:OldDir}\modele\*.pt"; DestDir: "{app}\modele"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall; Check: HasOld
Source: "{code:OldDir}\modele\*.onnx"; DestDir: "{app}\modele"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall; Check: HasOld
Source: "{code:OldDir}\recordings\replays.db*"; DestDir: "{app}\recordings"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall; Check: HasOld
Source: "{code:OldDir}\agent\runs\*"; DestDir: "{app}\agent\runs"; Excludes: "\webview,\update"; Flags: external skipifsourcedoesntexist onlyifdoesntexist recursesubdirs uninsneveruninstall; Check: HasOld
Source: "{code:OldDir}\agent\launcher_prefs.json"; DestDir: "{app}\agent"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall; Check: HasOld
Source: "{code:OldDir}\agent\local_account.json"; DestDir: "{app}\agent"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall; Check: HasOld
; adb can be running (Light AI, a script, another program) and then locks these: only replaced when they changed.
Source: "{#StageDir}\outils\adb\adb.exe"; DestDir: "{app}\outils\adb"; Flags: ignoreversion; Check: IsOther('adb.exe', '{#GetSHA256OfFile(StageDir + "\outils\adb\adb.exe")}')
Source: "{#StageDir}\outils\adb\AdbWinApi.dll"; DestDir: "{app}\outils\adb"; Flags: ignoreversion; Check: IsOther('AdbWinApi.dll', '{#GetSHA256OfFile(StageDir + "\outils\adb\AdbWinApi.dll")}')
Source: "{#StageDir}\outils\adb\AdbWinUsbApi.dll"; DestDir: "{app}\outils\adb"; Flags: ignoreversion; Check: IsOther('AdbWinUsbApi.dll', '{#GetSHA256OfFile(StageDir + "\outils\adb\AdbWinUsbApi.dll")}')
; Last: if a file above could not be replaced, Light AI keeps its old number and offers the update again.
Source: "{#StageDir}\LightAI.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Light AI"; Filename: "{app}\LightAI.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Light AI"; Filename: "{app}\LightAI.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\LightAI.exe"; Description: "{cm:LaunchProgram,Light AI}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime"
; The graphics card pack the player downloaded from the window (agent/gpu_pack.py). Never installed or deleted by a Setup:
; a pack made for another runtime is left unused by Light AI itself, and the player removes or downloads it again.
Type: filesandordirs; Name: "{app}\runtime-gpu"
Type: filesandordirs; Name: "{app}\runtime-gpu.part"
Type: filesandordirs; Name: "{app}\runtime-gpu.old"
Type: filesandordirs; Name: "{app}\runtime-gpu-dml"
Type: filesandordirs; Name: "{app}\runtime-gpu-dml.part"
Type: filesandordirs; Name: "{app}\runtime-gpu-dml.old"
Type: filesandordirs; Name: "{app}\agent\runs\webview"
Type: filesandordirs; Name: "{app}\agent\runs\update"
Type: files; Name: "{app}\agent\light_app.log"

[Code]
var
  OldChoice: TInputOptionWizardPage;
  OldPage: TInputDirWizardPage;
  Installed: Boolean;

{ Started by Light AI itself (agent/updater.py). }
function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

{ The folder of Light AI inside the one the player chose: the zip has it one level down. }
function LightIn(Dir: String): String;
begin
  Result := '';
  Dir := RemoveBackslashUnlessRoot(Dir);
  if Dir = '' then Exit;
  if FileExists(Dir + '\agent\light_bridge.py') then Result := Dir
  else if FileExists(Dir + '\Light_probev1\agent\light_bridge.py') then Result := Dir + '\Light_probev1'
  else if FileExists(ExtractFileDir(Dir) + '\agent\light_bridge.py') then Result := ExtractFileDir(Dir);
end;

function OldDir(Param: String): String;
begin
  Result := ExpandConstant('{param:OLDDIR|}');
  if (Result = '') and (OldChoice <> nil) and (OldChoice.SelectedValueIndex = 1) then Result := OldPage.Values[0];
  Result := LightIn(Result);
end;

function HasOld: Boolean;
begin
  Result := (OldDir('') <> '') and (CompareText(OldDir(''), ExpandConstant('{app}')) <> 0);
end;

procedure InitializeWizard;
begin
  OldChoice := CreateInputOptionPage(wpSelectDir, CustomMessage('OldTitle'), CustomMessage('OldSub'), '', True, False);
  OldChoice.Add(CustomMessage('OldNo'));
  OldChoice.Add(CustomMessage('OldYes'));
  OldChoice.SelectedValueIndex := 0;
  OldPage := CreateInputDirPage(OldChoice.ID, CustomMessage('OldTitle'), CustomMessage('OldSub'), CustomMessage('OldAsk'), False, '');
  OldPage.Add('');
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if PageID = OldChoice.ID then Result := LightIn(WizardDirValue) <> '';       { already installed there: nothing to copy }
  if PageID = OldPage.ID then Result := (LightIn(WizardDirValue) <> '') or (OldChoice.SelectedValueIndex <> 1);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and (Pos('onedrive', Lowercase(WizardDirValue)) > 0) then
    Result := SuppressibleMsgBox(CustomMessage('OneDrive'), mbConfirmation, MB_YESNO, IDYES) = IDYES;
  if (CurPageID = OldPage.ID) and (LightIn(OldPage.Values[0]) = '') then begin
    MsgBox(CustomMessage('OldBad'), mbError, MB_OK);
    Result := False;
  end;
end;

function IsOther(Name, Sha: String): Boolean;
var
  Path: String;
begin
  Path := ExpandConstant('{app}\outils\adb\') + Name;
  Result := True;
  if not FileExists(Path) then Exit;
  try
    Result := CompareText(GetSHA256OfFile(Path), Sha) <> 0;
  except
  end;
end;

{ LightAI.exe can be replaced once nobody has it open any more. }
function ExeIsFree: Boolean;
var
  F: TFileStream;
begin
  Result := True;
  if not FileExists(ExpandConstant('{app}\LightAI.exe')) then Exit;
  try
    F := TFileStream.Create(ExpandConstant('{app}\LightAI.exe'), $0012);        { read and write, for us alone }
    F.Free;
  except
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  I, Code: Integer;
  Id: AnsiString;
begin
  Result := '';
#ifndef RuntimeDir
  if not LoadStringFromFile(ExpandConstant('{app}\runtime\RUNTIME_ID'), Id) then Id := '';
  if Trim(String(Id)) <> '{#RuntimeId}' then begin
    Result := CustomMessage('NeedFull');
    Exit;
  end;
#endif
  for I := 1 to 80 do begin
    if ExeIsFree then Break;
    Sleep(500);
  end;
  if not ExeIsFree then begin
    Result := CustomMessage('StillOpen');
    Exit;
  end;
  { adb.exe stays open in the background and would lock its own files }
  if FileExists(ExpandConstant('{app}\outils\adb\adb.exe')) then
    Exec(ExpandConstant('{app}\outils\adb\adb.exe'), 'kill-server', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then Installed := True;
end;

function SetEnvironmentVariable(Name, Value: String): Boolean;
external 'SetEnvironmentVariableW@kernel32.dll stdcall';

{ After an update from the app, Light AI opens again, also when the update could not be installed. }
procedure DeinitializeSetup;
var
  Code: Integer;
  Dir: String;
begin
  if not IsUpdate then Exit;
  Dir := ExpandConstant('{param:DIR|}');
  if Installed then Dir := ExpandConstant('{app}');
  { Light AI 1.6.1 and older hand down their temporary folder, deleted since: the new one must make its own. }
  SetEnvironmentVariable('PYINSTALLER_RESET_ENVIRONMENT', '1');
  if FileExists(Dir + '\LightAI.exe') then
    Exec(Dir + '\LightAI.exe', '', Dir, SW_SHOWNORMAL, ewNoWait, Code);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usPostUninstall then Exit;
  if SuppressibleMsgBox(CustomMessage('KeepData'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then begin
    DelTree(ExpandConstant('{app}\modele'), True, True, True);
    DelTree(ExpandConstant('{app}\recordings'), True, True, True);
    DelTree(ExpandConstant('{app}\agent\runs'), True, True, True);
    DeleteFile(ExpandConstant('{app}\agent\launcher_prefs.json'));
    DeleteFile(ExpandConstant('{app}\agent\local_account.json'));
    RemoveDir(ExpandConstant('{app}\agent'));
    RemoveDir(ExpandConstant('{app}'));
  end;
end;
