[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 64769,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$StaticRoot = Join-Path $PSScriptRoot "static"
$MockDataPath = Join-Path $PSScriptRoot "mockdata.json"
$BuyingMockDataPath = Join-Path $PSScriptRoot "buying-mockdata.json"

if (-not (Test-Path -LiteralPath $MockDataPath -PathType Leaf)) {
    throw "Mock fixture not found: $MockDataPath"
}
if (-not (Test-Path -LiteralPath (Join-Path $StaticRoot "index.html") -PathType Leaf)) {
    throw "Static app files not found: $StaticRoot"
}

$MockData = Get-Content -LiteralPath $MockDataPath -Raw | ConvertFrom-Json
$BuyingMockData = Get-Content -LiteralPath $BuyingMockDataPath -Raw | ConvertFrom-Json
if ($MockData.format -ne "kryllix-mock-fixture" -or $MockData.version -ne 1) {
    throw "Unsupported mock fixture format or version in $MockDataPath"
}

function Send-MockResponse {
    param(
        [Parameter(Mandatory = $true)]$Context,
        [Parameter(Mandatory = $true)][int]$StatusCode,
        [Parameter(Mandatory = $true)][string]$ContentType,
        [Parameter(Mandatory = $true)][byte[]]$Bytes
    )

    $Context.Response.StatusCode = $StatusCode
    $Context.Response.ContentType = $ContentType
    $Context.Response.ContentLength64 = $Bytes.Length
    $Context.Response.Headers["Cache-Control"] = "no-store"
    if ($Context.Request.HttpMethod -ne "HEAD" -and $Bytes.Length -gt 0) {
        $Context.Response.OutputStream.Write($Bytes, 0, $Bytes.Length)
    }
}

function Send-MockJson {
    param(
        [Parameter(Mandatory = $true)]$Context,
        [Parameter(Mandatory = $true)][int]$StatusCode,
        [Parameter(Mandatory = $true)]$Value
    )

    $Json = ConvertTo-Json -InputObject $Value -Depth 100 -Compress
    $Bytes = [System.Text.Encoding]::UTF8.GetBytes($Json)
    Send-MockResponse -Context $Context -StatusCode $StatusCode `
        -ContentType "application/json; charset=utf-8" -Bytes $Bytes
}

function Get-MockContentType {
    param([Parameter(Mandatory = $true)][string]$Path)

    switch ([System.IO.Path]::GetExtension($Path).ToLowerInvariant()) {
        ".css"  { return "text/css; charset=utf-8" }
        ".js"   { return "text/javascript; charset=utf-8" }
        ".json" { return "application/json; charset=utf-8" }
        ".svg"  { return "image/svg+xml" }
        ".png"  { return "image/png" }
        ".jpg"  { return "image/jpeg" }
        ".jpeg" { return "image/jpeg" }
        ".woff" { return "font/woff" }
        ".woff2" { return "font/woff2" }
        ".html" { return "text/html; charset=utf-8" }
        default { return "application/octet-stream" }
    }
}

function Send-MockAsset {
    param(
        [Parameter(Mandatory = $true)]$Context,
        [Parameter(Mandatory = $true)][string]$Path
    )

    $Root = [System.IO.Path]::GetFullPath($StaticRoot).TrimEnd(
        [System.IO.Path]::DirectorySeparatorChar,
        [System.IO.Path]::AltDirectorySeparatorChar
    ) + [System.IO.Path]::DirectorySeparatorChar
    $FullPath = [System.IO.Path]::GetFullPath($Path)
    if (-not $FullPath.StartsWith($Root, [System.StringComparison]::OrdinalIgnoreCase)) {
        Send-MockJson -Context $Context -StatusCode 404 -Value @{ error = "Asset not found." }
        return
    }
    if (-not (Test-Path -LiteralPath $FullPath -PathType Leaf)) {
        Send-MockJson -Context $Context -StatusCode 404 -Value @{ error = "Asset not found." }
        return
    }

    $Bytes = [System.IO.File]::ReadAllBytes($FullPath)
    if ([System.IO.Path]::GetFileName($FullPath) -eq "index.html") {
        $Html = [System.Text.Encoding]::UTF8.GetString($Bytes)
        $Badge = '<div id="mock-demo-label" role="status" style="position:fixed;right:12px;bottom:12px;z-index:10000;padding:8px 12px;border:1px solid #5aa9ff;border-radius:8px;background:#10243a;color:#d9ecff;font:600 12px system-ui,sans-serif;box-shadow:0 4px 16px #0008">MOCK DEMO · Synthetic data only · No orders</div>'
        $Html = $Html.Replace("</body>", "$Badge`n</body>")
        $Bytes = [System.Text.Encoding]::UTF8.GetBytes($Html)
    }
    Send-MockResponse -Context $Context -StatusCode 200 `
        -ContentType (Get-MockContentType -Path $FullPath) -Bytes $Bytes
}

function Handle-MockApi {
    param([Parameter(Mandatory = $true)]$Context)

    $Path = $Context.Request.Url.AbsolutePath
    $Method = $Context.Request.HttpMethod.ToUpperInvariant()
    $Fixture = $script:MockData

    if ($Path.StartsWith("/api/buying/")) {
        if ($Method -ne "GET") {
            Send-MockJson $Context 405 @{ error = "Buying mock is read-only; no sessions or orders are changed." }
            return
        }
        $Buying = $script:BuyingMockData
        switch ($Path) {
            "/api/buying/dashboard" { Send-MockJson $Context 200 $Buying.dashboard; return }
            "/api/buying/settings" { Send-MockJson $Context 200 $Buying.dashboard.settings; return }
            "/api/buying/holdings" { Send-MockJson $Context 200 $Buying.holdings; return }
            "/api/buying/live" {
                $Selected = $Context.Request.QueryString["date"]
                if ($Selected -and $Selected -ne $Buying.live.session_date) {
                    Send-MockJson $Context 200 @{ has_session=$false; session_date=$Selected; today=$Buying.live.today; market_open=$false; generated_at=$Buying.live.generated_at; warnings=@("Historical mock charts are not provided."); legs=@(); candles=@{}; pnl_series=@() }
                } else {
                    Send-MockJson $Context 200 $Buying.live
                }
                return
            }
            "/api/buying/events" { Send-MockJson $Context 200 $Buying.events; return }
            "/api/buying/backtest" { Send-MockJson $Context 200 $Buying.backtest_availability; return }
            "/api/buying/chain" {
                $Call = $Buying.dashboard.session.legs.CALL
                $Put = $Buying.dashboard.session.legs.PUT
                $Gap = $Buying.dashboard.gap.CALL.result.leg
                $Ladders = @{
                    CALL = @(@{ strike=$Call.strike; selected=$true; security_id=$Call.security_id; last_price=210; open_interest=$Call.open_interest; volume=10000; iv=15 })
                    PUT = @(@{ strike=$Put.strike; selected=$true; security_id=$Put.security_id; last_price=200; open_interest=$Put.open_interest; volume=9000; iv=16 })
                }
                Send-MockJson $Context 200 @{ expiry=$Call.expiry; source="session"; as_of=$Buying.dashboard.session.created_at; ladders=$Ladders; gap_ladders=@{ CALL=@(@{ strike=$Gap.strike; selected=$true; security_id=$Gap.security_id; last_price=240; open_interest=$Gap.open_interest }) } }
                return
            }
            "/api/buying/report" {
                $Entries = @($Buying.holdings.holdings | Where-Object {
                    (-not $Context.Request.QueryString["from"] -or $_.session_date -ge $Context.Request.QueryString["from"]) -and
                    (-not $Context.Request.QueryString["to"] -or $_.session_date -le $Context.Request.QueryString["to"])
                })
                $Open = @($Entries | Where-Object { $_.outcome -eq "open" })
                $Closed = @($Entries | Where-Object { $_.outcome -ne "open" })
                $Wins = @($Closed | Where-Object { $_.pnl -gt 0 })
                $Sum = { param($Rows, $Field) $value = ($Rows | Measure-Object -Property $Field -Sum).Sum; if ($null -eq $value) { 0 } else { $value } }
                $Daily = @($Entries | Group-Object session_date | ForEach-Object {
                    $Rows = @($_.Group)
                    @{ session_date=$_.Name; entries=$Rows.Count; open=@($Rows | Where-Object outcome -eq "open").Count; targets=@($Rows | Where-Object outcome -eq "target").Count; stop_losses=@($Rows | Where-Object outcome -eq "stop_loss").Count; expired=@($Rows | Where-Object outcome -eq "expired").Count; pnl_points=(& $Sum $Rows "pnl_points"); pnl=(& $Sum $Rows "pnl") }
                })
                $WinRate = $null
                if ($Closed.Count) { $WinRate = [Math]::Round(100 * $Wins.Count / $Closed.Count, 1) }
                Send-MockJson $Context 200 @{ entries=$Entries; daily=$Daily; last_updated="2026-12-10T15:30:00+05:30"; summary=@{ entries=$Entries.Count; open=$Open.Count; closed=$Closed.Count; targets=@($Entries | Where-Object outcome -eq "target").Count; stop_losses=@($Entries | Where-Object outcome -eq "stop_loss").Count; expired=@($Entries | Where-Object outcome -eq "expired").Count; win_rate=$WinRate; open_pnl=(& $Sum $Open "pnl"); realized_pnl=(& $Sum $Closed "pnl"); total_pnl=(& $Sum $Entries "pnl"); total_points=(& $Sum $Entries "pnl_points") } }
                return
            }
        }
        Send-MockJson $Context 404 @{ error = "Buying mock route not implemented."; path = $Path }
        return
    }

    if ($Path -eq "/api/version" -and $Method -eq "GET") {
        Send-MockJson -Context $Context -StatusCode 200 `
            -Value @{ name = "Kryllix Trade"; version = "MOCK DEMO" }
        return
    }
    if ($Path -eq "/api/license/status" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.license_status
        return
    }
    if ($Path -eq "/api/dashboard" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.dashboard
        return
    }
    if ($Path -eq "/api/live-test") {
        Send-MockJson $Context 200 $Fixture.live_test
        return
    }
    if ($Path -eq "/api/status" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.status
        return
    }
    if ($Path -eq "/api/integration-settings" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.integration_settings
        return
    }
    if ($Path -eq "/api/strategy-settings" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.strategy_settings
        return
    }
    if ($Path -eq "/api/automation-history" -and $Method -eq "GET") {
        $History = @{
            cutoff = @(
                @{ event_id = 3; action = "holdings_recalculated"; session_date = "2026-12-02"; option_type = ""; outcome = "success"; trigger = "automatic"; message = "Recalculated min(TSL, stop loss) for 2 open holding(s)."; created_at = "2026-12-01T16:30:41+05:30" },
                @{ event_id = 2; action = "session_saved"; session_date = "2026-12-02"; option_type = ""; outcome = "success"; trigger = "automatic"; message = "Saved the session with 60 option quotes."; created_at = "2026-12-01T16:30:33+05:30" },
                @{ event_id = 1; action = "session_generated"; session_date = "2026-12-02"; option_type = ""; outcome = "success"; trigger = "automatic"; message = "Generated the preview using market data through 2026-12-01 with 60 option quotes."; created_at = "2026-12-01T16:30:12+05:30" }
            )
            gap = @(
                @{ event_id = 6; action = "gap_check"; session_date = "2026-12-02"; option_type = "PUT"; outcome = "not_triggered"; trigger = "automatic"; message = "Due 09:31. NIFTY 08 DEC 26,150 PUT: 15-minute low 472.55 stayed at or above the floored entry 220 (planned 220.5); the normal setup stays active."; created_at = "2026-12-02T09:31:38+05:30" },
                @{ event_id = 5; action = "gap_check"; session_date = "2026-12-02"; option_type = "CALL"; outcome = "triggered"; trigger = "automatic"; message = "Due 09:31. NIFTY 08 DEC 25,750 CALL: 15-minute low 178.2 broke the floored entry 210 (planned 210.87). Regenerated NIFTY 08 DEC 25,650 CALL: entry 202.50, target 50.62, stop loss 287.49."; created_at = "2026-12-02T09:31:38+05:30" },
                @{ event_id = 4; action = "gap_check"; session_date = "2026-12-02"; option_type = ""; outcome = "failed"; trigger = "automatic"; message = "Due 09:31. Will retry automatically: Dhan POST /charts/intraday failed with HTTP 429: DH-904"; created_at = "2026-12-02T09:31:22+05:30" }
            )
        }
        Send-MockJson $Context 200 $History
        return
    }
    if ($Path -eq "/api/dhan-orders" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.dhan_orders
        return
    }
    if ($Path -eq "/api/nifty-live" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.nifty_live
        return
    }
    if ($Path -eq "/api/alerts" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.alerts
        return
    }
    if ($Path -eq "/api/backtest") {
        if ($Method -eq "POST" -or $Context.Request.QueryString["run_id"]) {
            Send-MockJson $Context 200 $Fixture.backtest_run
        } elseif ($Method -eq "GET") {
            Send-MockJson $Context 200 $Fixture.backtest_availability
        } else {
            Send-MockJson $Context 405 @{ error = "Method not supported by the mock server." }
        }
        return
    }
    if ($Path -eq "/api/backtest/candles" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.backtest_candles
        return
    }
    if ($Path -eq "/api/market-holdings/chart" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.holdings_chart
        return
    }
    if ($Path -eq "/api/market-holdings" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.market_holdings
        return
    }
    if ($Path -eq "/api/market-report" -and $Method -eq "GET") {
        Send-MockJson $Context 200 $Fixture.market_report
        return
    }
    if ($Path -eq "/api/market-report/sync" -and $Method -eq "POST") {
        Send-MockJson $Context 200 @{ ok = $true; mock = $true }
        return
    }
    if ($Path -eq "/api/alerts/test" -and $Method -eq "POST") {
        Send-MockJson $Context 200 @{ ok = $true; mock = $true }
        return
    }
    if ($Path -eq "/api/alerts" -and $Method -eq "DELETE") {
        Send-MockJson $Context 200 $Fixture.alerts
        return
    }
    if ($Path -eq "/api/live-test" -and $Method -eq "DELETE") {
        Send-MockJson $Context 200 $Fixture.live_test
        return
    }

    Send-MockJson $Context 404 @{ error = "Mock API route not implemented."; path = $Path }
}

$Listener = [System.Net.HttpListener]::new()
$Listener.Prefixes.Add("http://127.0.0.1:$Port/")
try {
    $Listener.Start()
} catch {
    throw "Could not start the mock server on port $Port. Choose another port with -Port. $($_.Exception.Message)"
}

$ChromePath = $null
try {
    if (-not $NoBrowser) {
        $ChromeCandidates = @()
        $ChromeCommand = Get-Command chrome.exe -ErrorAction SilentlyContinue
        if ($ChromeCommand) { $ChromeCandidates += $ChromeCommand.Source }
        if ($env:ProgramFiles) {
            $ChromeCandidates += (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe")
        }
        if (${env:ProgramFiles(x86)}) {
            $ChromeCandidates += (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe")
        }
        if ($env:LOCALAPPDATA) {
            $ChromeCandidates += (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
        }
        $ChromePath = $ChromeCandidates |
            Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } |
            Select-Object -First 1
        if (-not $ChromePath) {
            throw "Google Chrome was not found. Use -NoBrowser and open the URL manually."
        }
        Start-Process -FilePath $ChromePath -ArgumentList @(
            "--new-window", "--start-maximized", "http://127.0.0.1:$Port/"
        )
    }

    Write-Host "Mock demo loaded at http://127.0.0.1:$Port/"
    Write-Host "Synthetic fixtures only. No app database, Dhan credentials, or orders are used."
    Write-Host "Press Ctrl+C to stop the mock server."

    while ($Listener.IsListening) {
        $Context = $Listener.GetContext()
        try {
            $Path = $Context.Request.Url.AbsolutePath
            if ($Path.StartsWith("/api/", [System.StringComparison]::OrdinalIgnoreCase)) {
                Handle-MockApi -Context $Context
            } elseif ($Path -eq "/") {
                Send-MockAsset -Context $Context -Path (Join-Path $StaticRoot "index.html")
            } elseif ($Path.StartsWith("/static/", [System.StringComparison]::OrdinalIgnoreCase)) {
                $RelativePath = [Uri]::UnescapeDataString($Path.Substring(8)).Replace(
                    [System.IO.Path]::AltDirectorySeparatorChar,
                    [System.IO.Path]::DirectorySeparatorChar
                )
                Send-MockAsset -Context $Context -Path (Join-Path $StaticRoot $RelativePath)
            } else {
                Send-MockJson -Context $Context -StatusCode 404 -Value @{ error = "Not found." }
            }
        } catch {
            try {
                Send-MockJson -Context $Context -StatusCode 500 `
                    -Value @{ error = "Mock server error."; detail = $_.Exception.Message }
            } catch {
                Write-Error "Could not return a mock response: $($_.Exception.Message)"
            }
        } finally {
            $Context.Response.Close()
        }
    }
} finally {
    if ($Listener.IsListening) {
        $Listener.Stop()
    }
    $Listener.Close()
}
