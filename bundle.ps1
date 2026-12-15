param(
    # Release version such as 1.2.0 (or 1.2.0.3). Omit it to reuse the version in version.txt.
    [string]$Version,
    # Stop with an error instead of a warning when no code-signing certificate is set.
    [switch]$RequireSigning
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
. (Join-Path $Root "sign.ps1")
if ($RequireSigning -and -not (Test-SigningConfigured)) {
    throw "No code-signing certificate is configured (see SIGNING.md). Set one, or run without -RequireSigning for a test build."
}

if ($Version) {
    & (Join-Path $Root "build.ps1") -Version $Version
} else {
    & (Join-Path $Root "build.ps1")
}
if ($LASTEXITCODE -ne 0) { throw "Application build failed." }
$AppVersion = (Get-Content -LiteralPath (Join-Path $Root "version.txt") -TotalCount 1).Trim()
# Windows file properties need four numeric parts, e.g. 1.2.0 becomes 1.2.0.0.
$VersionInfo = (@($AppVersion.Split('.')) + @('0', '0', '0', '0') | Select-Object -First 4) -join '.'

$Compiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($Compiler) {
    $IsccPath = $Compiler.Source
} else {
    $Candidates = @(
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
        $(if (${env:ProgramFiles(x86)}) { Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe" }),
        $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe" })
    )
    $Candidates = @($Candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) })
    if ($Candidates.Count -eq 0) {
        throw "Inno Setup 6 was not found. Install it, then rerun .\bundle.ps1."
    }
    $IsccPath = $Candidates[0]
}

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    $Python = $VenvPython
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $Python = (Get-Command python).Source
} else {
    throw "Python 3 was not found. Run .\setup-dev.ps1 first."
}

$Dist = Join-Path $Root "dist"
New-Item -ItemType Directory -Force -Path $Dist | Out-Null
# Older builds used unversioned names; remove them so only versioned artifacts remain.
foreach ($Legacy in "KryllixTrade-Setup.exe", "KryllixTrade-Setup.zip") {
    Remove-Item -LiteralPath (Join-Path $Dist $Legacy) -ErrorAction SilentlyContinue
}

Push-Location $Root
try {
    $IsccArguments = @("/Qp", "/DAppVersion=$AppVersion", "/DAppVersionInfo=$VersionInfo")
    if ($env:KRYLLIX_PUBLISHER) { $IsccArguments += "/DAppPublisherName=$env:KRYLLIX_PUBLISHER" }
    $InnoSign = Get-InnoSignCommand
    if ($InnoSign) {
        # Inno Setup signs the installer and its uninstaller with this command.
        $IsccArguments += @("/DSignBuild", "/Skryllixsign=$InnoSign")
    } else {
        Write-UnsignedWarning "The installer"
    }
    & $IsccPath @IsccArguments (Join-Path $Root "installer.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup could not create the installer." }
    $Portable = & $Python (Join-Path $Root "make-portable.py") --version $AppVersion --out $Dist
    if ($LASTEXITCODE -ne 0) { throw "The portable zip could not be created." }
} finally {
    Pop-Location
}
Write-Host ""
Write-Host "Version $AppVersion artifacts in ${Dist}:"
Write-Host "  Installer (Windows): $(Join-Path $Dist "KryllixTrade-Setup-$AppVersion.exe")"
Write-Host "  Portable (macOS / Linux / Windows, needs Python 3.10+): $Portable"
if (-not (Test-SigningConfigured)) {
    Write-Host ""
    Write-UnsignedWarning "This build"
}
