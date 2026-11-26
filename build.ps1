param(
    # Release version such as 1.2.0 (or 1.2.0.3). Omit it to reuse the version in version.txt.
    [string]$Version
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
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
& $Python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name KryllixTrade `
    --icon (Join-Path $Root "assets\KryllixTrade.ico") `
    --distpath $Dist `
    --workpath $Work `
    --specpath $Work `
    --add-data "$(Join-Path $Root 'static');static" `
    --add-data "$VersionFile;." `
    (Join-Path $Root "app.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller could not build Kryllix Trade." }

Write-Host "Build complete: $(Join-Path $Dist 'KryllixTrade.exe')"
