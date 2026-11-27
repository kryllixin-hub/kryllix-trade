#define AppName "Kryllix Trade"
; bundle.ps1 passes the real version with /DAppVersion=... (see version.txt).
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef AppVersionInfo
  #define AppVersionInfo "1.0.0.0"
#endif

[Setup]
AppId={{B1EBD3C5-5732-4FD7-9DD9-63398877D35D}
AppName={#AppName}
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersionInfo}
AppPublisher=Kryllix
DefaultDirName={autopf}\Kryllix Trade
DefaultGroupName=Kryllix Trade
UninstallDisplayIcon={app}\KryllixTrade.exe
SetupIconFile=assets\KryllixTrade.ico
OutputDir=dist
OutputBaseFilename=KryllixTrade-Setup-{#AppVersion}
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
CloseApplications=no
RestartApplications=no
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "build\app\KryllixTrade.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "build\app\KryllixTrade.exe"; Flags: dontcopy

[Icons]
Name: "{group}\Kryllix Trade"; Filename: "{app}\KryllixTrade.exe"; IconFilename: "{app}\KryllixTrade.exe"; IconIndex: 0
Name: "{autodesktop}\Kryllix Trade"; Filename: "{app}\KryllixTrade.exe"; IconFilename: "{app}\KryllixTrade.exe"; IconIndex: 0; Tasks: desktopicon

[Run]
Filename: "{app}\KryllixTrade.exe"; Description: "Launch Kryllix Trade"; Flags: postinstall nowait skipifsilent

[Code]
var
  KeepApplicationData: Boolean;
  ClearDhanCredentials: Boolean;

function StopInstalledApp(UseTemporaryExecutable: Boolean): Boolean;
var
  ResultCode: Integer;
  ExecutablePath: String;
  Attempt: Integer;
begin
  Result := True;
  if UseTemporaryExecutable then
  begin
    if not FileExists(ExpandConstant('{app}\KryllixTrade.exe')) and
       not CheckForMutexes('Local\KryllixTradeRunning') then
      Exit;
    ExtractTemporaryFile('KryllixTrade.exe');
    ExecutablePath := ExpandConstant('{tmp}\KryllixTrade.exe');
  end
  else
  begin
    ExecutablePath := ExpandConstant('{app}\KryllixTrade.exe');
    if not FileExists(ExecutablePath) then
      Exit;
  end;
  if not Exec(ExecutablePath, '--shutdown', '',
     SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    Result := False;
    Exit;
  end;
  if ResultCode <> 0 then
  begin
    Result := False;
    Exit;
  end;
  Result := True;
  for Attempt := 1 to 150 do
  begin
    if not CheckForMutexes('Local\KryllixTradeRunning') then
      Exit;
    Sleep(100);
  end;
  Result := not CheckForMutexes('Local\KryllixTradeRunning');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if StopInstalledApp(True) then
    Result := ''
  else
    Result := 'Kryllix Trade could not close automatically. Retry the installation.';
end;

function InitializeUninstall: Boolean;
var
  OptionsForm: TSetupForm;
  IntroText: TNewStaticText;
  KeepDataCheckBox: TNewCheckBox;
  ClearCredentialsCheckBox: TNewCheckBox;
  ContinueButton: TNewButton;
  CancelButton: TNewButton;
begin
  Result := True;
  if not StopInstalledApp(False) then
  begin
    MsgBox('Kryllix Trade could not close automatically. Please retry uninstalling.',
      mbError, MB_OK);
    Result := False;
    Exit;
  end;
  KeepApplicationData := True;
  ClearDhanCredentials := False;
  if UninstallSilent then
    Exit;

  OptionsForm := CreateCustomForm(440, 190, False, False);
  try
    OptionsForm.Caption := 'Kryllix Trade data options';
    OptionsForm.Position := poScreenCenter;

    IntroText := TNewStaticText.Create(OptionsForm);
    IntroText.Parent := OptionsForm;
    IntroText.Left := ScaleX(16);
    IntroText.Top := ScaleY(16);
    IntroText.Width := ScaleX(408);
    IntroText.Height := ScaleY(34);
    IntroText.Caption := 'Choose what to do with your local data during uninstall:';

    KeepDataCheckBox := TNewCheckBox.Create(OptionsForm);
    KeepDataCheckBox.Parent := OptionsForm;
    KeepDataCheckBox.Left := ScaleX(16);
    KeepDataCheckBox.Top := ScaleY(58);
    KeepDataCheckBox.Width := ScaleX(408);
    KeepDataCheckBox.Height := ScaleY(24);
    KeepDataCheckBox.Caption := 'Keep the local database and saved sessions';
    KeepDataCheckBox.Checked := True;

    ClearCredentialsCheckBox := TNewCheckBox.Create(OptionsForm);
    ClearCredentialsCheckBox.Parent := OptionsForm;
    ClearCredentialsCheckBox.Left := ScaleX(16);
    ClearCredentialsCheckBox.Top := ScaleY(88);
    ClearCredentialsCheckBox.Width := ScaleX(408);
    ClearCredentialsCheckBox.Height := ScaleY(42);
    ClearCredentialsCheckBox.Caption := 'Also clear Dhan credentials while keeping sessions';
    ClearCredentialsCheckBox.Checked := False;

    ContinueButton := TNewButton.Create(OptionsForm);
    ContinueButton.Parent := OptionsForm;
    ContinueButton.Left := ScaleX(244);
    ContinueButton.Top := ScaleY(148);
    ContinueButton.Width := ScaleX(88);
    ContinueButton.Height := ScaleY(28);
    ContinueButton.Caption := 'Continue';
    ContinueButton.ModalResult := mrOk;
    ContinueButton.Default := True;

    CancelButton := TNewButton.Create(OptionsForm);
    CancelButton.Parent := OptionsForm;
    CancelButton.Left := ScaleX(340);
    CancelButton.Top := ScaleY(148);
    CancelButton.Width := ScaleX(84);
    CancelButton.Height := ScaleY(28);
    CancelButton.Caption := 'Cancel';
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;

    Result := OptionsForm.ShowModal = mrOk;
    if Result then
    begin
      KeepApplicationData := KeepDataCheckBox.Checked;
      ClearDhanCredentials := ClearCredentialsCheckBox.Checked;
    end;
  finally
    OptionsForm.Free;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
  Parameters: String;
begin
  if CurUninstallStep = usPostUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'KryllixTrade');
  if CurUninstallStep = usUninstall then
  begin
    Parameters := '';
    if not KeepApplicationData then
      Parameters := '--uninstall-clear-data'
    else if ClearDhanCredentials then
      Parameters := '--uninstall-clear-dhan-credentials';

    if Parameters <> '' then
    begin
      if not Exec(ExpandConstant('{app}\KryllixTrade.exe'), Parameters, '',
         SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      begin
        MsgBox('Could not apply the selected data cleanup. Close Kryllix Trade and try uninstalling again.' #13#10 +
          SysErrorMessage(ResultCode), mbError, MB_OK);
        Abort;
      end;
      if ResultCode <> 0 then
      begin
        MsgBox('Could not apply the selected data cleanup. Close Kryllix Trade and try uninstalling again.',
          mbError, MB_OK);
        Abort;
      end;
    end;
  end;
end;
