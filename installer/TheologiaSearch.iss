#define AppName "Theologia Search"
#ifndef AppVersion
  #error Run build_installer.ps1 to read the release version
#endif
#define AppPublisher "Theologia Search"
#define AppExeName "TheologiaSearch.exe"
#ifndef DistDir
#define DistDir "..\\dist\\TheologiaSearch"
#endif
#ifndef LicenseDir
#define LicenseDir "..\\license"
#endif
#ifndef QwenDownloads
  #error Run build_installer.ps1 to generate the verified Qwen download list
#endif
#ifndef InstalledBytes
  #error Run build_installer.ps1 to calculate the space required by the application
#endif

[Setup]
AppId={{8E35C7A4-9DBA-4A75-8EA8-1A4B07A7A1C5}
AppName={#AppName}
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
VersionInfoProductVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Theologia Search
DefaultGroupName={#AppName}
DisableProgramGroupPage=no
PrivilegesRequired=lowest
OutputDir=..\release
OutputBaseFilename=Theologia Search Setup {#AppVersion}
Compression=zip/1
SolidCompression=no
DiskSpanning=yes
DiskSliceSize=2100000000
SlicesPerDisk=26
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#AppExeName}
LicenseFile={#LicenseDir}\LICENSE.txt

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#DistDir}\_internal\README.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#DistDir}\_internal\CATALOG.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#DistDir}\_internal\license\*"; DestDir: "{app}\license"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked
Name: "qwen"; Description: "Download Qwen semantic search (about 2.4 GB from Hugging Face)"; GroupDescription: "Search options:"; Flags: unchecked

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{group}\Licenses\Theologia Search License"; Filename: "{app}\license\LICENSE.txt"
Name: "{group}\Licenses\Third-Party Notices"; Filename: "{app}\license\THIRD-PARTY-NOTICES.txt"
Name: "{group}\Licenses\Cinzel OFL License"; Filename: "{app}\license\OFL-Cinzel.txt"
Name: "{group}\Licenses\EB Garamond OFL License"; Filename: "{app}\license\OFL-EBGaramond.txt"
Name: "{group}\Licenses\CCEL Copyright Policy"; Filename: "{app}\license\CCEL-Copyright-Policy.txt"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\qwen-models"

[Code]
type
  TModelFile = record
    Url, TempName, RelativeName, Sha256: String;
    Size: Int64;
  end;

var
  ModelFiles: array of TModelFile;
  ModelPage: TDownloadWizardPage;
  DownloadedModels: Boolean;

procedure AddModelFile(Url, TempName, RelativeName, Sha256: String; Size: Int64);
var
  I: Integer;
begin
  I := GetArrayLength(ModelFiles);
  SetArrayLength(ModelFiles, I + 1);
  StringChangeEx(RelativeName, '/', '\', True);
  ModelFiles[I].Url := Url;
  ModelFiles[I].TempName := TempName;
  ModelFiles[I].RelativeName := RelativeName;
  ModelFiles[I].Sha256 := Sha256;
  ModelFiles[I].Size := Size;
end;

procedure InitializeWizard;
begin
  ModelPage := CreateDownloadPage('Downloading Qwen models',
    'The models will stay on this computer for offline search.', nil);
  ModelPage.ShowBaseNameInsteadOfUrl := True;
#include QwenDownloads
end;

function ModelPairVerified(const Directory: String): Boolean;
var
  I: Integer;
  FileName: String;
begin
  Result := False;
  try
    for I := 0 to GetArrayLength(ModelFiles) - 1 do begin
      FileName := AddBackslash(Directory) + ModelFiles[I].RelativeName;
      if not FileExists(FileName) then
        Exit;
      if CompareText(GetSHA256OfFile(FileName), ModelFiles[I].Sha256) <> 0 then
        Exit;
    end;
    Result := True;
  except
    Log('Unable to verify the installed Qwen models.');
  end;
end;

procedure CheckDownloadSpace;
var
  I: Integer;
  Need, TempFree, AppFree, Total: Int64;
  AppDirectory, TempDirectory: String;
begin
  Need := 0;
  for I := 0 to GetArrayLength(ModelFiles) - 1 do
    Need := Need + ModelFiles[I].Size;
  TempDirectory := ExpandConstant('{tmp}');
  AppDirectory := ExtractFileDrive(WizardDirValue) + '\';
  if GetSpaceOnDisk64(TempDirectory, TempFree, Total) and
     GetSpaceOnDisk64(AppDirectory, AppFree, Total) then begin
    if CompareText(ExtractFileDrive(TempDirectory), ExtractFileDrive(AppDirectory)) = 0 then
      TempFree := TempFree - Need - {#InstalledBytes};
    if (TempFree < Need) or (AppFree < Need + {#InstalledBytes}) then
      RaiseException('There is insufficient free space to download and install Qwen.');
  end;
end;

function TryDownloadModels: Boolean;
var
  I: Integer;
begin
  ModelPage.Clear;
  for I := 0 to GetArrayLength(ModelFiles) - 1 do
    if ModelFiles[I].Url <> '' then
      ModelPage.Add(ModelFiles[I].Url, ModelFiles[I].TempName, ModelFiles[I].Sha256);
  Result := False;
  ModelPage.Show;
  try
    try
      CheckDownloadSpace;
      ModelPage.Download;
      Result := True;
    except
      Log('Qwen download did not complete: ' + GetExceptionMessage);
    end;
  finally
    ModelPage.Hide;
  end;
end;

function SilentModelDownloadRequested: Boolean;
var
  I: Integer;
  Option: String;
begin
  Result := False;
  for I := 1 to ParamCount do begin
    Option := Lowercase(ParamStr(I));
    if (Pos('/tasks=', Option) = 1) and
       (Pos(',qwen,', ',' + Copy(Option, 8, Length(Option)) + ',') > 0) then begin
      Result := True;
      Exit;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Choice: Integer;
begin
  Result := '';
  DownloadedModels := False;
  if not WizardIsTaskSelected('qwen') or (WizardSilent and not SilentModelDownloadRequested) then
    Exit;
  if ModelPairVerified(ExpandConstant('{app}\qwen-models')) then begin
    Log('Reusing the verified Qwen models already installed.');
    Exit;
  end;
  repeat
    DownloadedModels := TryDownloadModels;
    if DownloadedModels or WizardSilent then
      Exit;
    Choice := MsgBox('The Qwen models could not be downloaded. Choose Retry to try again, or Cancel to continue with regular search.',
      mbConfirmation, MB_RETRYCANCEL);
  until Choice <> IDRETRY;
end;

procedure InstallModelPair;
var
  I: Integer;
  Root, Pending, Previous, SourceName, TargetName: String;
begin
  Root := ExpandConstant('{app}\qwen-models');
  Pending := Root + '.pending-' + IntToStr(Random(2147483647));
  Previous := Pending + '.previous';
  if DirExists(Previous) or FileExists(Previous) or not CreateDir(Pending) then
    RaiseException('Unable to create the Qwen staging directory.');
  try
    for I := 0 to GetArrayLength(ModelFiles) - 1 do begin
      if ModelFiles[I].Url = '' then
        SourceName := ExpandConstant('{app}\_internal\model-receipts\') + ModelFiles[I].TempName
      else
        SourceName := ExpandConstant('{tmp}\') + ModelFiles[I].TempName;
      TargetName := AddBackslash(Pending) + ModelFiles[I].RelativeName;
      if not ForceDirectories(ExtractFileDir(TargetName)) or not CopyFile(SourceName, TargetName, True) then
        RaiseException('Unable to copy a verified Qwen file into the installation.');
    end;
    if not ModelPairVerified(Pending) then
      RaiseException('Qwen file verification failed.');
    if DirExists(Root) then begin
      if not RenameFile(Root, Previous) then
        RaiseException('Unable to move the previous Qwen models.');
    end;
    if not RenameFile(Pending, Root) then begin
      if DirExists(Previous) then
        RenameFile(Previous, Root);
      RaiseException('Unable to activate the Qwen models.');
    end;
    if DirExists(Previous) then
      DelTree(Previous, True, True, True);
  finally
    if DirExists(Pending) then
      DelTree(Pending, True, True, True);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep <> ssPostInstall) or not DownloadedModels then
    Exit;
  try
    InstallModelPair;
  except
    Log('Qwen model installation failed: ' + GetExceptionMessage);
    if not WizardSilent then
      MsgBox('Theologia Search was installed. Rerun setup to repair Qwen. Regular search is available.',
        mbInformation, MB_OK);
  end;
end;
