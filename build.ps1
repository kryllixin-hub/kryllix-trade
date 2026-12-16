param(
    # Release version such as 1.2.0 (or 1.2.0.3). Omit it to reuse the version in version.txt.
    [string]$Version
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
. (Join-Path $Root "sign.ps1")
$VersionFile = Join-Path $Root "version.txt"
if ($Version) {
    if ($Version -notmatch '^\d+\.\d+\.\d+(\.\d+)?$') {
        throw "Version '$Version' is not valid. Use the form 1.2.0 (or 1.2.0.3)."
    }
    Set-Content -LiteralPath $VersionFile -Value $Version -Encoding ascii
}
if (-not (Test-Path -LiteralPath $VersionFile)) {
    throw "version.txt is missing. Run .\build.ps1 -Version 1.0.0 once to create it."
}
$AppVersion = (Get-Content -LiteralPath $VersionFile -TotalCount 1).Trim()
Write-Host "Building Kryllix Trade $AppVersion"
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"

if (Test-Path $VenvPython) {
    $Python = $VenvPython
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $Python = (Get-Command python).Source
} else {
    throw "Python 3 was not found. Run .\setup-dev.ps1 first."
}

& $Python -c "import PyInstaller"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is missing. Run .\setup-dev.ps1 to install build requirements."
}

$Dist = Join-Path $Root "build\app"
$Work = Join-Path $Root "build\pyinstaller"
New-Item -ItemType Directory -Force -Path $Dist, $Work | Out-Null

# Windows "Details" tab (publisher, product, version). Unlabelled executables look
# suspicious to SmartScreen and antivirus scanners.
$Company = $(if ($env:KRYLLIX_PUBLISHER) { $env:KRYLLIX_PUBLISHER } else { "Kryllix" }) -replace "'", ""
$Parts = @($AppVersion.Split('.')) + @('0', '0', '0', '0') | Select-Object -First 4
$VersionTuple = ($Parts | ForEach-Object { [int]$_ }) -join ', '
$VersionDotted = $Parts -join '.'
$Year = (Get-Date).Year
$VersionInfoFile = Join-Path $Work "version-info.txt"
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($VersionTuple), prodvers=($VersionTuple), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', '$Company'),
      StringStruct('FileDescription', 'Kryllix Trade - NIFTY options planning workspace'),
      StringStruct('FileVersion', '$VersionDotted'),
      StringStruct('InternalName', 'KryllixTrade'),
      StringStruct('LegalCopyright', 'Copyright (c) $Year $Company'),
      StringStruct('OriginalFilename', 'KryllixTrade.exe'),
      StringStruct('ProductName', 'Kryllix Trade'),
      StringStruct('ProductVersion', '$AppVersion')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -LiteralPath $VersionInfoFile -Encoding utf8

# --noupx: UPX-packed executables are a common antivirus false-positive trigger.
& $Python -m PyInstaller --noconfirm --clean --onefile --windowed --noupx `
    --name KryllixTrade `
    --icon (Join-Path $Root "assets\KryllixTrade.ico") `
    --version-file $VersionInfoFile `
    --distpath $Dist `
    --workpath $Work `
    --specpath $Work `
    --add-data "$(Join-Path $Root 'static');static" `
    --add-data "$VersionFile;." `
    (Join-Path $Root "app.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller could not build Kryllix Trade." }

# Sign the app itself (the installer and uninstaller are signed by bundle.ps1).
$null = Invoke-CodeSign (Join-Path $Dist "KryllixTrade.exe") "Kryllix Trade"

Write-Host "Build complete: $(Join-Path $Dist 'KryllixTrade.exe')"
