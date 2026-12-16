# Code signing for Kryllix Trade (used by build.ps1 and bundle.ps1).
#
# Nothing secret is stored in this repository. Signing is configured only through
# environment variables on the build PC; see SIGNING.md for which certificate to buy.
#
# Choose ONE of these:
#   A) Certificate installed in Windows (USB token / EV certificate, or an imported .pfx):
#        $env:KRYLLIX_SIGN_THUMBPRINT = "<certificate SHA1 thumbprint>"
#   B) A .pfx file (OV certificate):
#        $env:KRYLLIX_SIGN_PFX          = "C:\certs\kryllix.pfx"   (keep it outside this folder)
#        $env:KRYLLIX_SIGN_PFX_PASSWORD = "<password>"             (set per session, never in a file here)
#   C) Azure Trusted Signing:
#        $env:KRYLLIX_SIGN_AZURE_DLIB     = "C:\tools\TrustedSigning\bin\x64\Azure.CodeSigning.Dlib.dll"
#        $env:KRYLLIX_SIGN_AZURE_METADATA = "C:\certs\trusted-signing.json"
#
# Optional:
#   $env:KRYLLIX_SIGN_TIMESTAMP = timestamp server (default: DigiCert, or Microsoft's for Azure)
#   $env:KRYLLIX_SIGNTOOL       = full path to signtool.exe if it is not found automatically
#
# With none of these set, the build still works and prints a warning that the files are
# unsigned. Pass -RequireSigning to bundle.ps1 to make a missing certificate an error.

function Find-SignTool {
    if ($env:KRYLLIX_SIGNTOOL) {
        if (-not (Test-Path -LiteralPath $env:KRYLLIX_SIGNTOOL)) {
            throw "KRYLLIX_SIGNTOOL points to '$env:KRYLLIX_SIGNTOOL', which does not exist."
        }
        return $env:KRYLLIX_SIGNTOOL
    }
    $OnPath = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($OnPath) { return $OnPath.Source }
    $Kits = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
    if (Test-Path -LiteralPath $Kits) {
        $Found = Get-ChildItem -LiteralPath $Kits -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match '\\x64\\' } |
            Sort-Object FullName -Descending | Select-Object -First 1
        if ($Found) { return $Found.FullName }
    }
    throw "signtool.exe was not found. Install the Windows SDK 'Signing Tools' component, or set KRYLLIX_SIGNTOOL."
}

# Returns $null when no certificate is configured, otherwise the signtool arguments
# (everything after 'sign' except the file name).
function Get-SigningArguments {
    $Arguments = @("/fd", "SHA256", "/td", "SHA256")
    if ($env:KRYLLIX_SIGN_AZURE_DLIB -or $env:KRYLLIX_SIGN_AZURE_METADATA) {
        foreach ($Path in $env:KRYLLIX_SIGN_AZURE_DLIB, $env:KRYLLIX_SIGN_AZURE_METADATA) {
            if (-not $Path -or -not (Test-Path -LiteralPath $Path)) {
                throw "Azure Trusted Signing needs both KRYLLIX_SIGN_AZURE_DLIB and KRYLLIX_SIGN_AZURE_METADATA set to existing files."
            }
        }
        $Timestamp = if ($env:KRYLLIX_SIGN_TIMESTAMP) { $env:KRYLLIX_SIGN_TIMESTAMP } else { "http://timestamp.acs.microsoft.com" }
        return $Arguments + @("/tr", $Timestamp, "/dlib", $env:KRYLLIX_SIGN_AZURE_DLIB, "/dmdf", $env:KRYLLIX_SIGN_AZURE_METADATA)
    }
    $Timestamp = if ($env:KRYLLIX_SIGN_TIMESTAMP) { $env:KRYLLIX_SIGN_TIMESTAMP } else { "http://timestamp.digicert.com" }
    if ($env:KRYLLIX_SIGN_THUMBPRINT) {
        $Thumbprint = $env:KRYLLIX_SIGN_THUMBPRINT -replace '[^0-9A-Fa-f]', ''
        return $Arguments + @("/tr", $Timestamp, "/sha1", $Thumbprint)
    }
    if ($env:KRYLLIX_SIGN_PFX) {
        if (-not (Test-Path -LiteralPath $env:KRYLLIX_SIGN_PFX)) {
            throw "KRYLLIX_SIGN_PFX points to '$env:KRYLLIX_SIGN_PFX', which does not exist."
        }
        $PfxArguments = $Arguments + @("/tr", $Timestamp, "/f", $env:KRYLLIX_SIGN_PFX)
        if ($env:KRYLLIX_SIGN_PFX_PASSWORD) { $PfxArguments += @("/p", $env:KRYLLIX_SIGN_PFX_PASSWORD) }
        return $PfxArguments
    }
    return $null
}

function Test-SigningConfigured { return $null -ne (Get-SigningArguments) }

function Write-UnsignedWarning([string]$What) {
    Write-Warning ("$What is NOT code-signed. Windows SmartScreen will show 'Unknown publisher' " +
        "on other PCs. Set a certificate as described in sign.ps1 / SIGNING.md to sign it.")
}

# Signs one file (exe/dll) with an RFC 3161 timestamp, then verifies the signature.
# The timestamp keeps the signature valid after the certificate itself expires.
function Invoke-CodeSign([string]$File, [string]$Description = "Kryllix Trade") {
    $SignArguments = Get-SigningArguments
    if ($null -eq $SignArguments) {
        Write-UnsignedWarning (Split-Path -Leaf $File)
        return $false
    }
    $SignTool = Find-SignTool
    $Display = ($SignArguments | ForEach-Object { if ($_ -eq $env:KRYLLIX_SIGN_PFX_PASSWORD) { "****" } else { $_ } }) -join " "
    Write-Host "Signing $(Split-Path -Leaf $File)  ($Display)"
    # Timestamp servers are sometimes briefly unavailable; retry a few times.
    for ($Attempt = 1; $Attempt -le 3; $Attempt++) {
        & $SignTool sign @SignArguments /d $Description $File | Out-Host
        if ($LASTEXITCODE -eq 0) { break }
        if ($Attempt -eq 3) { throw "Signing $File failed (signtool exit code $LASTEXITCODE)." }
        Start-Sleep -Seconds (5 * $Attempt)
    }
    & $SignTool verify /pa /q $File | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "The signature on $File did not verify." }
    return $true
}

# The command Inno Setup runs to sign the installer and the uninstaller ($f = file).
function Get-InnoSignCommand {
    $SignArguments = Get-SigningArguments
    if ($null -eq $SignArguments) { return $null }
    $SignTool = Find-SignTool
    # Inno Setup treats '$' specially, so it is doubled; values with spaces get $q quotes.
    # Inno prints this command while it builds, so a .pfx password would show in the console:
    # prefer importing the certificate into Windows and using KRYLLIX_SIGN_THUMBPRINT.
    $Quoted = $SignArguments | ForEach-Object {
        $Value = $_.Replace('$', '$$')
        if ($Value -match '\s') { '$q' + $Value + '$q' } else { $Value }
    }
    return ('$q' + $SignTool + '$q sign ' + ($Quoted -join ' ') + ' /d $qKryllix Trade Setup$q $f')
}
