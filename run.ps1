$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"

if (Test-Path $VenvPython) {
    $Python = $VenvPython
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $Python = (Get-Command python).Source
} else {
    throw "Python 3 was not found. Run .\setup-dev.ps1 first."
}

Push-Location $Root
try {
    & $Python (Join-Path $Root "app.py")
    if ($LASTEXITCODE -ne 0) { throw "Kryllix Trade exited with code $LASTEXITCODE." }
} finally {
    Pop-Location
}
