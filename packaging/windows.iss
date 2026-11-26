#ifndef MsiPath
  #error MsiPath is required
#endif
#ifndef ProductCode
  #error ProductCode is required
#endif
#ifndef AppVersion
  #error AppVersion is required
#endif
#ifndef OutputDir
  #error OutputDir is required
#endif
#define StudioExe "{localappdata}\Programs\AudioLyricVideoStudio\AudioLyricVideoStudio.exe"

[Setup]
AppId=AudioLyricVideoStudioSetup
AppName=Audio & Lyric Video Studio
AppVersion={#AppVersion}
PrivilegesRequired=lowest
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
DisableStartupPrompt=yes
ShowLanguageDialog=no
DisableDirPage=yes
DisableProgramGroupPage=yes
CloseApplications=no
CreateAppDir=no
Uninstallable=no
OutputDir={#OutputDir}
OutputBaseFilename=AudioLyricVideoStudio-{#AppVersion}-win-x64-setup
SetupIconFile=..\lyric_studio\assets\studio-icon.ico

[Files]
Source: "{#MsiPath}"; DestName: "Studio.msi"; Flags: dontcopy nocompression

[Run]
Filename: "{#StudioExe}"; Description: "Launch Studio"; Check: CanLaunchStudio; Flags: postinstall nowait skipifsilent

[Code]
const
  InstallStateDefault = 5;
  MsiRestartRequired = 3010;

var
  InstallProgress: TOutputMarqueeProgressWizardPage;
  RestartRequired: Boolean;

function MsiQueryProductState(ProductCode: String): Integer;
  external 'MsiQueryProductStateW@{sys}\msi.dll stdcall';

procedure InitializeWizard;
begin
  InstallProgress := CreateOutputMarqueeProgressPage(
    'Installing Studio', 'Setting up the offline application and its bundled tools.');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ExitCode: Integer;
  Options, LogFile: String;
begin
  Result := '';
  InstallProgress.Show;
  try
    InstallProgress.SetText('Preparing the offline setup files...', '');
    InstallProgress.Animate;
    try
      ExtractTemporaryFile('Studio.msi');
    except
      Result := 'Setup could not unpack the offline installation files. ' + GetExceptionMessage;
      Exit;
    end;

    Options := '/i "' + ExpandConstant('{tmp}\Studio.msi') +
      '" /qn /norestart MSIRESTARTMANAGERCONTROL=Disable';
    if MsiQueryProductState('{#ProductCode}') = InstallStateDefault then
      Options := Options + ' REINSTALL=ALL REINSTALLMODE=vomus';
    LogFile := ExpandConstant('{log}');
    if LogFile <> '' then
      Options := Options + ' /L*v "' + LogFile + '.msi.log"';

    InstallProgress.SetText('Installing application files...', '');
    if not Exec(ExpandConstant('{sys}\msiexec.exe'), Options, '', SW_HIDE,
        ewWaitUntilTerminated, ExitCode) then
    begin
      Result := 'Setup could not start Windows Installer. ' + SysErrorMessage(ExitCode);
      Exit;
    end;

    Log('Windows Installer returned ' + IntToStr(ExitCode));
    case ExitCode of
      0: ;
      MsiRestartRequired: RestartRequired := True;
      1618: Result := 'Another installation is in progress. Finish it and run Studio Setup again.';
      else Result := 'Windows Installer could not complete Studio setup (error ' +
        IntToStr(ExitCode) + ').';
    end;
  finally
    InstallProgress.Hide;
  end;
end;

function CanLaunchStudio: Boolean;
begin
  Result := not RestartRequired and FileExists(ExpandConstant('{#StudioExe}'));
end;

function NeedRestart: Boolean;
begin
  Result := RestartRequired and not WizardSilent;
end;

function GetCustomSetupExitCode: Integer;
begin
  Result := 0;
  if RestartRequired and WizardSilent then
    Result := MsiRestartRequired;
end;
