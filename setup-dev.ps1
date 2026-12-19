param(
    # Installs Inno Setup 6 with winget when it is missing (needed only by bundle.ps1).
    [switch]$InstallInnoSetup,
    # Skips the unit-test run that verifies the environment at the end.
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"

function Find-InnoSetup {
    $found = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($found) { return $found.Source }
    $candidates = @(
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
        $(if (${env:ProgramFiles(x86)}) { Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe" }),
        $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe" })
    )
    return $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
}

# Project files that the app and the release scripts rely on; a partial copy fails confusingly later.
$Required = @(
    "app.py", "buying.py", "silver.py", "version.txt", "make-portable.py", "build.ps1", "bundle.ps1", "installer.iss",
    "static\index.html", "static\app.js", "static\buying.js", "static\silver.js", "static\app.css", "static\theme.js", "static\trading-chart.js",
    "static\vendor\lightweight-charts.js",
    "portable\run.sh", "portable\run.command", "portable\run.bat", "portable\README-PORTABLE.txt"
)
$Missing = $Required | Where-Object { -not (Test-Path -LiteralPath (Join-Path $Root $_)) }
if ($Missing) {
    throw "Project files are missing: $($Missing -join ', '). Copy the complete src folder."
}

function Test-PythonRuns([string]$Exe, [string[]]$PrefixArgs = @()) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @PrefixArgs -c "import sys; raise SystemExit(sys.version_info < (3, 10))" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $previous
    }
}

# Find a working Python 3.10+ (skips the Microsoft Store stub and broken installs).
$BaseExe = $null
$BasePrefix = @()
$python = Get-Command python -ErrorAction SilentlyContinue | Where-Object { Test-PythonRuns $_.Source } | Select-Object -First 1
if ($python) {
    $BaseExe = $python.Source
} elseif ((Get-Command py -ErrorAction SilentlyContinue) -and (Test-PythonRuns "py" @("-3"))) {
    $BaseExe = "py"
    $BasePrefix = @("-3")
} else {
    throw "Python 3.10 or later is required. Install Python and ensure 'python' or 'py' works from PowerShell."
}
& $BaseExe @BasePrefix -c "import sys; print('Using Python', sys.version.split()[0], sys.executable)"

# A .venv copied from another machine/user points at a missing base Python; recreate it.
if ((Test-Path $VenvPython) -and -not (Test-PythonRuns $VenvPython)) {
    Write-Host "Existing .venv is broken (its base Python is missing). Recreating it."
    Remove-Item -Recurse -Force (Join-Path $Root ".venv")
}

if (-not (Test-Path $VenvPython)) {
    & $BaseExe @BasePrefix -m venv (Join-Path $Root ".venv")
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
}

& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Could not update pip." }

& $VenvPython -m pip install -r (Join-Path $Root "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Could not install development requirements." }

# PyInstaller must import cleanly or build.ps1 fails late.
& $VenvPython -c "import PyInstaller"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller did not install correctly." }

# Inno Setup builds the Windows installer (bundle.ps1). The portable zip does not need it.
$Iscc = Find-InnoSetup
if (-not $Iscc -and $InstallInnoSetup) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget is not available. Install Inno Setup 6.6+ from https://jrsoftware.org/isdl.php"
    }
    winget install --id JRSoftware.InnoSetup -e --accept-package-agreements --accept-source-agreements
    $Iscc = Find-InnoSetup
}
if ($Iscc) {
    Write-Host "Inno Setup found: $Iscc"
} else {
    Write-Warning "Inno Setup 6 was not found. bundle.ps1 needs it for the installer. Rerun .\setup-dev.ps1 -InstallInnoSetup or install it from https://jrsoftware.org/isdl.php"
}

# Quick check that the environment is healthy (the tests use temporary data, never your real database).
if (-not $SkipTests) {
    Push-Location $Root
    try {
        $previous = $ErrorActionPreference
        $ErrorActionPreference = "Continue"  # unittest writes its progress to stderr
        & $VenvPython -m unittest 2>&1 | Select-Object -Last 4 | ForEach-Object { Write-Host "$_" }
        $testExit = $LASTEXITCODE
        $ErrorActionPreference = $previous
        if ($testExit -ne 0) { throw "The unit tests failed. See the output above." }
    } finally {
        Pop-Location
    }
}

$Version = (Get-Content -LiteralPath (Join-Path $Root "version.txt") -TotalCount 1).Trim()
Write-Host "Development environment ready (Kryllix Trade $Version)."
Write-Host "  Run the app:        .\run.ps1"
Write-Host "  Build the release:  .\bundle.ps1 -Version <x.y.z>   (installer + portable zip in dist\)"
