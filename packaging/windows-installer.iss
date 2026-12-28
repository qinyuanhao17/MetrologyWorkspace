; Build only from a verified isolated tag payload. Runtime /NOINTEGRATION=1
; permits install/reinstall/uninstall validation without touching user shortcuts
; or the installed application's Add/Remove Programs entry.
#ifndef PayloadDir
  #error PayloadDir is required
#endif
#ifndef ReleaseOutputDir
  #error ReleaseOutputDir is required
#endif
#ifndef ReleaseVersion
  #define ReleaseVersion "5.7.6"
#endif
#ifndef ReleaseFileVersion
  #define ReleaseFileVersion "5.7.6.0"
#endif

[Setup]
AppId={{7A19E7E1-53A3-4C47-B7E9-A5B44D5D3100}
AppName=Metrology Workspace
AppVersion={#ReleaseVersion}
AppPublisher=qinyuanhao17
AppPublisherURL=https://github.com/qinyuanhao17/MetrologyWorkspace
DefaultDirName={localappdata}\Programs\MetrologyWorkspace
DefaultGroupName=Metrology Workspace
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
VersionInfoVersion={#ReleaseFileVersion}
CreateUninstallRegKey=IntegrationEnabled
UsePreviousAppDir=no
OutputDir={#ReleaseOutputDir}
OutputBaseFilename=MetrologyWorkspace-v{#ReleaseVersion}-Windows-x64-Setup
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\MetrologyWorkspace.exe
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Metrology Workspace"; Filename: "{app}\MetrologyWorkspace.exe"; WorkingDir: "{app}"; Check: IntegrationEnabled

[Code]
var
  RenderingPage: TInputOptionWizardPage;
  RenderingDir: String;

function IntegrationEnabled: Boolean;
begin
  Result := ExpandConstant('{param:NOINTEGRATION|0}') <> '1';
end;

procedure InitializeWizard;
begin
  RenderingPage := CreateInputOptionPage(wpSelectDir,
    'Chart rendering', 'Enable GPU acceleration for charts?',
    'GPU acceleration can speed up dense charts. Unsupported charts use the CPU. ' +
    'You can change this later in Settings.', True, False);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = RenderingPage.ID) and (RenderingDir <> WizardDirValue) then
  begin
    RenderingDir := WizardDirValue;
    RenderingPage.CheckListBox.Items.Clear;
    RenderingPage.Add('Enable GPU acceleration (OpenGL)');
    RenderingPage.Add('Use CPU rendering');
    if FileExists(AddBackslash(RenderingDir) + 'settings.yaml') then
    begin
      RenderingPage.Add('Keep my current setting');
      RenderingPage.SelectedValueIndex := 2;
    end
    else
      RenderingPage.SelectedValueIndex := 1;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Mode: String;
  ExitCode: Integer;
begin
  if CurStep <> ssPostInstall then Exit;
  if WizardSilent then
    Mode := Lowercase(ExpandConstant('{param:RENDERER|keep}'))
  else
    case RenderingPage.SelectedValueIndex of
      0: Mode := 'gpu';
      1: Mode := 'cpu';
    else
      Mode := 'keep';
    end;
  if (Mode <> 'gpu') and (Mode <> 'cpu') then Exit;
  Log('Applying chart rendering choice: ' + Mode);
  if not Exec(ExpandConstant('{app}\MetrologyWorkspace.exe'), '--setup-renderer ' + Mode,
              ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ExitCode)
     or (ExitCode <> 0) then
  begin
    Log('Could not apply chart rendering choice. Exit code: ' + IntToStr(ExitCode));
    SuppressibleMsgBox('Setup could not save your chart rendering choice. ' +
      'Open Settings in Metrology Workspace to select it later.', mbInformation, MB_OK, IDOK);
  end;
end;
