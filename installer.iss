#define AppName "Kryllix Trade"
; bundle.ps1 passes the real version with /DAppVersion=... (see version.txt).
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef AppVersionInfo
  #define AppVersionInfo "1.0.0.0"
#endif
; Must match the name on the code-signing certificate once you have one
; (bundle.ps1 passes KRYLLIX_PUBLISHER here).
#ifndef AppPublisherName
  #define AppPublisherName "Kryllix"
#endif

[Setup]
AppId={{B1EBD3C5-5732-4FD7-9DD9-63398877D35D}
AppName={#AppName}
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersionInfo}
VersionInfoProductVersion={#AppVersionInfo}
VersionInfoProductName={#AppName}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoCompany={#AppPublisherName}
VersionInfoDescription={#AppName} Setup
VersionInfoCopyright=Copyright (c) {#AppPublisherName}
AppPublisher={#AppPublisherName}
AppVerName={#AppName} {#AppVersion}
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
#ifdef SignBuild
; Signs Setup and the uninstaller (bundle.ps1 defines the "kryllixsign" command from
; sign.ps1; no certificate details are stored in this file).
SignTool=kryllixsign
SignedUninstaller=yes
#endif
; Branded artwork (assets\installer, regenerate with care). Several sizes so it stays sharp
; at 100%, 150% and 200% display scaling; Inno Setup picks the closest one.
WizardImageFile=assets\installer\wizard-side-100.bmp,assets\installer\wizard-side-150.bmp,assets\installer\wizard-side-200.bmp
WizardSmallImageFile=assets\installer\wizard-small-100.bmp,assets\installer\wizard-small-150.bmp,assets\installer\wizard-small-200.bmp
DisableWelcomePage=no
AppComments=NIFTY options planning workspace. Your data stays on this PC.

[Messages]
WelcomeLabel1=Welcome to [name]
WelcomeLabel2=This will install [name/ver] on your computer.%n%nUpgrading from an earlier version? Your saved sessions, holdings, settings and Dhan connection are kept. The first time the new version starts, it upgrades its database automatically and saves a copy of the old one first.%n%nClick Next to continue.
FinishedHeadingLabel=You're all set
FinishedLabel=[name] is installed and ready.%n%nOpen it any time from the Start menu or the desktop shortcut.
FinishedLabelNoIcons=[name] is installed and ready.
ConfirmUninstall=Remove %1 from this computer?
UninstalledAll=%1 was removed from your computer.%n%nYour trading data was kept unless you chose to delete it, so reinstalling brings it back.

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "build\app\KryllixTrade.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "build\app\KryllixTrade.exe"; Flags: dontcopy
; Shown at the top of the uninstall data-options window.
Source: "assets\installer\uninstall-banner-100.bmp"; DestDir: "{app}"; Flags: ignoreversion
Source: "assets\installer\uninstall-banner-150.bmp"; DestDir: "{app}"; Flags: ignoreversion
Source: "assets\installer\uninstall-banner-200.bmp"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; Older builds shipped one banner under this name; the new ones are sized per display scale.
Type: files; Name: "{app}\uninstall-banner.bmp"

[Icons]
Name: "{group}\Kryllix Trade"; Filename: "{app}\KryllixTrade.exe"; IconFilename: "{app}\KryllixTrade.exe"; IconIndex: 0
Name: "{autodesktop}\Kryllix Trade"; Filename: "{app}\KryllixTrade.exe"; IconFilename: "{app}\KryllixTrade.exe"; IconIndex: 0; Tasks: desktopicon

[Run]
; Windows Firewall: let other devices reach the app only when it is switched on in
; Settings > Remote access (the app itself listens on this PC only otherwise).
; Any older or auto-created rule for this program (including a "Block" from a past
; firewall prompt) is removed first, then: devices on the same local network, plus the
; Tailscale range 100.64.0.0/10, on any network type, because Windows often marks a home
; Wi-Fi or the Tailscale adapter as Public. The password in Remote access still protects every request.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=all program=""{app}\KryllixTrade.exe"""; Flags: runhidden; StatusMsg: "Setting up Windows Firewall..."
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Kryllix Trade"" dir=in action=allow program=""{app}\KryllixTrade.exe"" protocol=TCP remoteip=localsubnet profile=any enable=yes"; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Kryllix Trade (Tailscale)"" dir=in action=allow program=""{app}\KryllixTrade.exe"" protocol=TCP remoteip=100.64.0.0/10 profile=any enable=yes"; Flags: runhidden
Filename: "{app}\KryllixTrade.exe"; Description: "Launch Kryllix Trade"; Flags: postinstall nowait skipifsilent
; An in-app update runs this installer silently with /RELAUNCH=1, so start the app again after it.
Filename: "{app}\KryllixTrade.exe"; Flags: nowait; Check: RelaunchAfterUpdate

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=all program=""{app}\KryllixTrade.exe"""; Flags: runhidden; RunOnceId: "RemoveFirewallRules"

[Code]
function SetEnvironmentVariable(Name, Value: String): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

{ Versions up to 0.1.20 start this installer with their own PyInstaller variables, which
  the relaunched app would inherit and then stop with "invalid originating onefile parent
  process (PID not found)". This makes it start as a fresh app. }
function InitializeSetup: Boolean;
begin
  SetEnvironmentVariable('PYINSTALLER_RESET_ENVIRONMENT', '1');
  Result := True;
end;

function RelaunchAfterUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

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
  Banner: TBitmapImage;
  BannerPath: String;
  Offset: Integer;
  Margin: Integer;
  ContentWidth: Integer;
  DpiPercent: Integer;
  IntroText: TNewStaticText;
  HelpText: TNewStaticText;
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

  // KeepSize = True: the window stays exactly the size laid out below, so the
  // banner and the text under it always line up (the window used to grow wider
  // than the banner on some display scales).
  OptionsForm := CreateCustomForm(440, 266, True, True);
  try
    OptionsForm.Caption := 'Uninstall Kryllix Trade';
    OptionsForm.Position := poScreenCenter;
    OptionsForm.ClientWidth := ScaleX(440);
    Margin := ScaleX(20);
    ContentWidth := OptionsForm.ClientWidth - 2 * Margin;

    // Banner across the full width, with a sharp image for 100/150/200% scaling.
    // The window still works if the image is missing.
    Offset := 0;
    DpiPercent := ScaleX(100);
    if DpiPercent >= 175 then
      BannerPath := ExpandConstant('{app}\uninstall-banner-200.bmp')
    else if DpiPercent >= 125 then
      BannerPath := ExpandConstant('{app}\uninstall-banner-150.bmp')
    else
      BannerPath := ExpandConstant('{app}\uninstall-banner-100.bmp');
    if not FileExists(BannerPath) then
      BannerPath := ExpandConstant('{app}\uninstall-banner-100.bmp');
    if FileExists(BannerPath) then
    begin
      Banner := TBitmapImage.Create(OptionsForm);
      Banner.Parent := OptionsForm;
      Banner.Left := 0;
      Banner.Top := 0;
      Banner.Width := OptionsForm.ClientWidth;
      // Same 440 x 64 shape as the artwork, so it is never squashed.
      Banner.Height := OptionsForm.ClientWidth * 64 div 440;
      Banner.Stretch := True;
      Banner.Anchors := [akLeft, akTop, akRight];
      Banner.Bitmap.LoadFromFile(BannerPath);
      Offset := Banner.Height;
    end;
    OptionsForm.ClientHeight := Offset + ScaleY(184);

    IntroText := TNewStaticText.Create(OptionsForm);
    IntroText.Parent := OptionsForm;
    IntroText.Left := Margin;
    IntroText.Top := Offset + ScaleY(18);
    IntroText.Width := ContentWidth;
    IntroText.Height := ScaleY(20);
    IntroText.Anchors := [akLeft, akTop, akRight];
    IntroText.Font.Style := [fsBold];
    IntroText.Caption := 'What should happen to your trading data?';

    HelpText := TNewStaticText.Create(OptionsForm);
    HelpText.Parent := OptionsForm;
    HelpText.Left := Margin;
    HelpText.Top := Offset + ScaleY(40);
    HelpText.AutoSize := False;
    HelpText.Width := ContentWidth;
    HelpText.Height := ScaleY(32);
    HelpText.Anchors := [akLeft, akTop, akRight];
    HelpText.WordWrap := True;
    HelpText.Caption := 'Keep it if you may reinstall or update later: your sessions, holdings and settings come back automatically.';

    KeepDataCheckBox := TNewCheckBox.Create(OptionsForm);
    KeepDataCheckBox.Parent := OptionsForm;
    KeepDataCheckBox.Left := Margin;
    KeepDataCheckBox.Top := Offset + ScaleY(80);
    KeepDataCheckBox.Width := ContentWidth;
    KeepDataCheckBox.Height := ScaleY(22);
    KeepDataCheckBox.Anchors := [akLeft, akTop, akRight];
    KeepDataCheckBox.Caption := 'Keep the local database and saved sessions';
    KeepDataCheckBox.Checked := True;

    ClearCredentialsCheckBox := TNewCheckBox.Create(OptionsForm);
    ClearCredentialsCheckBox.Parent := OptionsForm;
    ClearCredentialsCheckBox.Left := Margin;
    ClearCredentialsCheckBox.Top := Offset + ScaleY(106);
    ClearCredentialsCheckBox.Width := ContentWidth;
    ClearCredentialsCheckBox.Height := ScaleY(22);
    ClearCredentialsCheckBox.Anchors := [akLeft, akTop, akRight];
    ClearCredentialsCheckBox.Caption := 'Also clear Dhan credentials while keeping sessions';
    ClearCredentialsCheckBox.Checked := False;

    // Buttons line up with the right edge of the text above.
    CancelButton := TNewButton.Create(OptionsForm);
    CancelButton.Parent := OptionsForm;
    CancelButton.Width := ScaleX(88);
    CancelButton.Height := ScaleY(28);
    CancelButton.Left := OptionsForm.ClientWidth - Margin - CancelButton.Width;
    CancelButton.Top := OptionsForm.ClientHeight - ScaleY(16) - CancelButton.Height;
    CancelButton.Anchors := [akRight, akBottom];
    CancelButton.Caption := 'Cancel';
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;

    ContinueButton := TNewButton.Create(OptionsForm);
    ContinueButton.Parent := OptionsForm;
    ContinueButton.Width := ScaleX(88);
    ContinueButton.Height := ScaleY(28);
    ContinueButton.Left := CancelButton.Left - ScaleX(8) - ContinueButton.Width;
    ContinueButton.Top := CancelButton.Top;
    ContinueButton.Anchors := [akRight, akBottom];
    ContinueButton.Caption := 'Continue';
    ContinueButton.ModalResult := mrOk;
    ContinueButton.Default := True;
    ContinueButton.TabOrder := CancelButton.TabOrder;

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
