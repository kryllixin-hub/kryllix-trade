# Kryllix Trade

A local options-planning workspace based on `req\option sell.xlsx`. It uses
Python's standard library for the web server and SQLite storage; PyInstaller is
used only when creating the Windows executable. It runs on Windows (installer
or portable) and on macOS/Linux (portable zip, Python 3.10+).

## Dashboard, alerts and trade rules

- **Desktop alerts.** Once today's session exists (saved or preview), the app
  monitors both setups through market hours by itself, even if the browser tab
  is closed, and shows a native Windows notification titled with the strategy
  name when an entry, target or stop loss is hit. Turn it off or send a test
  under **Settings & data → Alerts**. Alerts appear in the bell menu and on the
  Live test tab. The day is replayed from the 9:15 open when monitoring starts,
  so earlier events are recorded without a popup.
- **Entry start time.** Entries are only taken from a configurable time
  (default 09:30 IST), set under **Strategy rules → Start times**
  (09:15–15:29). It applies to the backtest, the live test, desktop alerts and
  Make Entry; run the backtest again to apply a new value to saved sessions.
  The same section sets when each Dhan order action runs: First-15-minute gap
  regeneration (default 09:31, 09:30–15:29), Set recalculated minimum (TSL / SL)
  (default 09:16, 09:15–15:29) and Set Holding Gap-up and Gap-down (default
  09:31, 09:30–15:29).
- **Clearing alerts.** Each alert has a ✕ (bell menu and Live test tab) and both
  places have **Clear all**. Clearing also removes the matching notifications
  from the Windows notification center, and a cleared event is never announced
  again.
- **No sessions on holidays.** Sessions cannot be created, saved or live-tested
  for NSE holidays or weekends; the Overview page shows a warning and the API
  returns a clear error. Generation for a closed day rolls to the next trading
  day.
- **Session date picker.** The top-bar calendar disables weekends, holidays,
  and future dates beyond the next NSE trading day. Selecting a past trading day
  with no saved session shows an alert and preserves the current dashboard rather
  than substituting stale quotes. The next trading day can be selected before a
  session exists; it is labeled as upcoming and does not show cached option quotes.
- **NIFTY quote chip.** It shows the live value while the market is open and the
  latest market-close value otherwise, with its change versus the previous close
  and an up/down icon.
- **Entries, re-entries and P&L.** The sell order rests at the entry level.
  An entry requires price to cross the level after the configured start time;
  being above the level by itself does not trigger a fill. Entries close on
  their own target or stop loss. Fills are at the planned levels (entry,
  target, stop loss) with no slippage, so a gap through a level still books
  that level.
  After an exit, price must trade back below the entry level before another
  entry triggers. Open entries are closed at the session close (backtest) or
  marked to the live quote (live test). P&L is per lot, gross of fees; the
  Backtest and Live Test pages list every entry with its own P&L and a total.
- **Dhan order automation.** Under **Strategy rules → Start times**,
  **Make Entry**, **First-15-minute gap regeneration**, **Set Holding Gap-up and
  Gap-down**, and **Set recalculated minimum (TSL / SL)** are locked off and
  cannot be enabled from the page or
  API (`ORDER_AUTOMATION_AVAILABLE = False` in `app.py`); no order calls are
  sent while locked. Each call runs only from its own configured start time and
  only while the market is open. When released, the recalculated-stop switch
  will update linked, open Dhan orders' STOP_LOSS_LEG at its time (default 09:16)
  to min(TSL, current stop loss), only when that tightens the stop; the TSL
  itself is recalculated when the session is created at the cutoff. It will
  never widen a stop.
  **Make Entry:** from the entry start time, each saved setup is placed once as
  a SELL LIMIT super order (`POST /v2/super/orders`: entry, target, stop loss,
  one lot, product type MARGIN, NSE_FNO) — only while the live price is below
  the entry level. **First-15-minute gap regeneration (fresh entries only, not
  holdings):** once both 09:15–09:30 gap checks are final, a side whose trigger
  fired has its normal Make Entry call aborted and its regenerated entry, target
  and stop loss are sent as one super order at the gap regeneration time
  (logged as `gap_entry`). Make Entry waits for the gap check while this switch
  is on, and still places a side whose trigger did not fire. **Set Holding
  Gap-up and Gap-down:** from its time (default 09:31) modifies the order made
  by Make Entry or the gap entry (`PUT /v2/super/orders/{orderId}`): the
  STOP_LOSS_LEG to the new gap-up stop, or the TARGET_LEG to the market open
  after a gap-down.
  Every order call is listed under **Dhan API calls** with its status
  (Successful / Failed), Dhan order ID and message, and is stored in
  `dhan_api_calls` / `dhan_orders`. An entry is never retried automatically;
  failed modifications are retried up to 3 times. Dhan order APIs need a
  Trading API plan and, for your account, a whitelisted static IP.
- **Automation history.** **Strategy rules** keeps two audit trails in
  `automation_events` (last 1,000 rows). **Daily cutoff history** records each
  session generation, each session save and each holdings min(TSL, stop loss)
  recalculation, marked Automatic or Manual, with Done / Failed / Skipped.
  **First-15-minute gap regeneration history** records every gap check with the
  time it actually ran, the 09:15–09:30 low against the floored entry, and the
  regenerated contract, entry, target and stop loss when it triggered. A failure
  that repeats with the same message on the same day is recorded once.
- The Dashboard lists every strategy with normal two-day and first-15-minute
  gap-in setup scenarios, plus Dhan, session, live-monitor and license status.
- **Market & Holdings.** Two live TradingView charts (PUT and CALL) for today's
  session, drawn with entry, target, stop loss (plus MSL/TSL) lines and entry /
  exit markers; outside market hours they show the latest session. Only the
  **first entry per PUT/CALL per session** is taken; no re-entry follows an
  exit. The Holdings table shows the entries taken today, the entries that hit
  target or stop loss today, and every earlier entry that is still open, with
  entry, target, stop loss, type (**Open**, **Target**, **Stop loss**, or
  **Expired** if still open at the contract's expiry), exit or live price,
  points and one-lot P&L. Click a row to load that session in both charts
  (an entry carried over several days shows all of its days). An entry still
  open at the close is checked against later days' 1-minute candles until its
  target or stop loss is hit (stop first when one candle touches both). During
  market hours the exact option-chain price (LTP) is folded into the latest
  candle, so the charts, open P&L and target/stop checks use the live quote.
  The page refreshes every 30 seconds. TSL history is stored but its day-by-day
  display is deferred.
- **First-15-minute gap regeneration.** After 09:15–09:30 IST, each normal
  option contract is checked independently. If its window low is strictly
  below the whole-rupee floor of the normal entry, that side is regenerated
  from NIFTY and option 1-minute candles from the same window and fresh option
  chain OI. The normal and gap versions remain separately visible in Dashboard,
  Overview, Market Data and Option chain. A triggered gap setup feeds Holdings,
  Market Report, Backtest and Live Test; if no replacement qualifies, that side
  is disabled rather than silently reverting to normal.
- **Holdings gap-down target (Market Exit).** If a later day opens at or below
  a holding's target, the holding exits at that market open instead of waiting
  for the target level. Example: target 52.45, open 40 → exit at 40. It is
  listed as **Holdings gap-down target: Market Exit** under **Strategy rules →
  Calculation rules**, counted as a target exit, and labelled **Market exit** in
  the Holdings table, chart chips and Market Report.
- **Holdings gap-up stop loss.** If a later day opens above a holding's stop
  loss, or its 09:15–09:30 high reaches the stop loss, the highest price in the
  09:15–09:30 window plus a fixed 10% (listed as
  **Holdings gap-up stop loss** under
  **Strategy rules → Calculation rules**) becomes the new stop loss
  from 09:30 on. Example: stop loss 367.30, open 400, 09:15–09:30 high 450 →
  new stop loss 495; stop loss 287.49, open 255.60, 09:15–09:30 high 295.60 →
  new stop loss 325.16. If the window stays below the stop loss, it is unchanged.
  The new level is highlighted (with the original shown as
  "was") in the Holdings table, the chart chips and the chart (**NEW STOP LOSS**
  line), and in the Market Report.
- **No stop loss in the opening window.** A stop loss is never executed on the
  09:15–09:30 candles, on any day and whether or not the day gapped; it applies
  from 09:30. A target can be executed at any time from 09:15 until the market
  closes. This applies to Holdings, the Backtest, the Live Test and alerts.
- **Saved entries and Market Report.** Every first entry is saved in the local
  SQLite table `market_entries` (one row per session and PUT/CALL) with its
  levels, entry, outcome, exit and P&L. A background job (no page needed)
  checks entry, target and stop-loss triggers every minute during market hours
  and writes the results to the table; outside market hours it settles once a
  day, so a session that ended while the app was off is recorded as soon as the
  app runs again. An entry that has closed is final, an open one keeps following
  the market. **Market Report**
  lists all saved entries, completed and open, with a date range, outcome
  filters, a day-by-day summary, totals and export to **CSV, Excel (.xlsx) and
  PDF** (the exports follow the chosen date range and outcome filter; the Excel
  file has Entries, Day by day and Summary sheets, and the PDF is a landscape
  A4 report; both are generated by the app itself, no Office needed).
  **Sync from Dhan**
  rebuilds entries from up to 180 days of 1-minute history. The table is part of
  the database backup.
- **Docs.** The final item under **NIFTY 2-Day Premium** explains the current
  session, reference-level, option-selection, entry/exit, TSL, gap-handling and
  P&L calculations in detail. It includes parameter defaults, worked examples,
  data sources, where to verify each value in the app, and a map to the
  implementation code and regression tests.
- **System tray icon (Windows).** While the app runs, a notification-area icon
  gives quick control without opening the browser: double-click (or **Open**)
  opens the app, with shortcuts to **Market & Holdings** and **Market Report**;
  two status lines show NSE/Dhan state, open entries and today's P&L; toggles
  for **Desktop alerts**, **Generate session automatically** and **Save
  generated session automatically**; **Generate session now**, **Sync entries
  now**, **Start with Windows** (installed build only; starts hidden in the tray
  with `--background`, so the background jobs and catch-up run after every
  login), and **Quit and Exit**. Quit and Exit stops the app, the web server and
  all background jobs completely. The uninstaller removes the Start-with-Windows entry. macOS
  and Linux run without a tray icon.

## Dhan connection and automatic sessions

1. If your Dhan API credentials were previously stored in plaintext in
   `req\req.md`, revoke them and create replacements.
2. **Recommended: automatic authorization (no daily approval).** In Dhan Web
   open *DhanHQ Trading APIs* and set up **TOTP**; keep the secret key shown
   during setup. Start the app, open **Settings & data**, and enter the Dhan
   client ID, PIN, and TOTP secret, then choose **Save & connect**. These
   values are protected by the operating system (Windows DPAPI, or the macOS
   login Keychain) and only a reference is kept in the local SQLite
   database. The app generates the 24-hour access token itself, checks every
   minute, and renews it automatically (also on app start and before any
   Dhan request), so you never authorize again. If renewal fails the error is
   shown in Settings and the Overview banner, and it is retried every two
   minutes. All token-generation attempts, including forced renewal after an
   invalid token, respect a two-minute cooldown after the previous attempt
   finishes. During that cooldown a still-valid token remains usable for
   ordinary requests. If Dhan invalidates a token early, renewal waits for
   the cooldown; after successful renewal the failed request is retried once.
   Saving unchanged credentials preserves the existing token rather than
   generating another. Leaving the PIN/TOTP fields blank on a later save
   keeps the saved values.
3. **Alternative: browser consent.** Under *Alternative: browser consent with
   API key*, enter an API key/secret registered with the Redirect URL
   `http://127.0.0.1:8765/api/dhan/oauth/callback` and approve in the browser.
   This token expires after 24 hours and must be approved again, unless PIN and
   TOTP are also saved. **Revalidate connection** tests the saved token, while
   **Revoke credentials** removes everything saved.
4. Configure the strategy's session cutoff under **Strategy rules** (default:
   3:45 PM IST). The allowed
   range is 3:00 AM through 2:00 AM the following day. Before the cutoff, a
   generated session is for today and uses the latest completed
   market candles. At or after the cutoff, it is for the next trading day and
   includes today's candle when Dhan has published it. Under **Session
   cutoff** two switches control automation: **Generate the session
   automatically** (default on) builds the preview once the cutoff passes — and
   if the app was off or offline then, as soon as it is running and Dhan is
   connected again, on any trading day — and **Save the generated session
   automatically** (default off) saves it without confirmation; when off, the
   preview waits for **Confirm & save** in Overview. Auto-save needs automatic
   generation. The session page uses the actual
   option expiries reported by Dhan. Option-chain requests are spaced to respect
   Dhan's three-second rate limit.

## Appearance

The interface follows the Azure portal layout with a light and a dark theme.
Switch with the Light / Dark / Auto control in the top bar (or **Settings &
data → Appearance**). Auto follows the Windows theme; the choice is remembered
in the browser.

The app opens on the **Dashboard**, which lists every strategy with its latest
potential Put-sell and Call-sell setups. While the license is being checked a
loading screen is shown, then the Dashboard (or Settings if the license is not
active). Add future strategies to the `STRATEGIES` list at the top of
`static\app.js` to show them in the sidebar and on the Dashboard.

Backtest and live-test charts use TradingView Lightweight Charts™ (Apache-2.0,
bundled in `static\vendor\`, so no internet access is needed): candles and
volume, crosshair with OHLC legend, 1/3/5/15-minute timeframes, entry / target /
stop / MSL / TSL levels, entry and exit markers, zoom and pan, full screen, and
PNG export. Backtest trades can be exported to CSV.

Generated data is shown as a reviewable preview and is not written to SQLite
until you choose **Confirm & save**. Unsaved previews exist only in memory and
are lost when the app exits. Session history lists saved sessions and previews
created during the current app run. Open a row to review it in Overview.
**Export PDF** opens the browser's print dialog and is available for both
previews and saved sessions.

Selecting **NIFTY 2-Day Premium** opens its session history. Open a row to load
that session in Overview. Deleting a saved session requires confirmation and
removes its saved option quotes; shared market candles and completed backtest
results are retained. The Overview date label shows both the selected session
and the latest market-data date used.

If the app is not running at the configured cutoff, starting it later that day
or before 9:15 AM on the next trading day will retry the missed session. Dhan
Data API access must be active; without it the app reports the broker error and
does not create a partial preview. If Dhan has not returned the completed NIFTY
candle yet, the app reports the latest candle date it did return and retries
every five minutes while running with valid Dhan authorization. No
order-placement endpoints are called.

The app does not read Dhan credentials from a Markdown file. API credentials
and the resulting access token are entered/generated through **Settings &
data** and stored encrypted in SQLite.
Packaged installations do not require the request markdown file.

The holiday calendar is shared by every strategy and uses the NSE
trading-holiday API by default. It refreshes automatically once per day while
the app is running; a different HTTPS API or calendar URL can be saved under
**Settings & data** and refreshed on demand. Only dates returned by the
configured source are used; static holiday dates are not bundled in the source
code. Market bars and option quotes come from Dhan.

## Required app license

Kryllix Trade requires an active license. In your private Google Sheet, use the
headers `Name`, `Email`, `License`, `StartDate`, `EndDate`, `Status`, and
`MachineID` (`ACTIVE` or `INACTIVE` in the `Status` column). Add the `Status`
and `MachineID` columns if they are not present. The app fills in `MachineID`
when a license is first activated. Apps Script adds `LastCheck` and
`currentVersion` columns if needed. Each matched license check records the
validation date/time using the spreadsheet's time zone and the running app
version from `version.txt`, including activation and periodic rechecks.
Older clients that omit the version do not erase the existing `currentVersion`.

1. Paste the updated `static\license-service.gs` into the Sheet's Apps Script
   editor.
2. Deploy a new Web App version that executes as you, with access set to anyone.
   Keep the Sheet itself private; the Web App returns only validation results.
3. In **Settings & data → App license**, enter the matching email and license
   key. The deployed Apps Script URL is configured with the app.

StartDate and EndDate can be actual Google Sheets dates or text in `YYYY-MM-DD`
format. The script also accepts slash-separated dates using the Sheet locale.

The app rechecks the license with Google while running and provides no offline
access when validation cannot be reached. A license can be active on one
machine at a time. Activating it on another machine transfers it there; the
previous machine is locked the next time it checks the license (within about
one minute while the app is running), with a message that the license was used
on another machine. **Remove license** clears the saved key from this device;
set the Sheet's `Status` to `INACTIVE` to deactivate it centrally. License data,
like Dhan credentials, is machine-bound and excluded from backups. Activate
again after restoring to another device.
The Settings screen shows the license expiry date and the number of calendar
days remaining, based on the app's India time zone.

Use **Download backup** in **Settings & data** to export saved sessions,
strategy settings, and the shared holiday calendar. Restore replaces the
current database. Backups exclude machine-protected Dhan credentials, access
tokens, and license keys.

## Backtest and live paper test

Open **Backtest / Live Test** under **Strategies → NIFTY 2-Day Premium**. The
backtest uses saved sessions before today, plus today's saved session after
3:30 PM IST, and their exact saved option
contracts, then requests Dhan 1-minute OHLC candles (in request windows of up
to 90 days). The chart shows volume, strategy levels, entry/exit times, fills,
and per-trade P&L. Use the chart buttons or mouse wheel to zoom, drag to pan,
and Reset to show the full session. Entry/exit times are minute-candle timestamps, not exchange
tick timestamps. Ambiguous candles use conservative stop-first handling, and
the entry candle cannot claim a target reached before the entry. If Dhan has no
intraday history for an exact saved contract, that trade is reported as a data
gap rather than estimated from daily candles.

## Strategy master switches

**Settings & data → Strategies** independently enables or disables each
strategy. Both default to On, preserving existing behavior; the switches are
stored in SQLite and included in backups. They are separate from automatic
paper trading, desktop alerts and the options strategy's individual order switches.

When Off, that strategy's navigation/actions, browser polling, background data
requests and manual API routes are blocked. Disabled routes return HTTP 409.
Shared licensing, holiday/calendar and connection checks remain available;
automatic Dhan token renewal pauses when every strategy is Off. Re-enabling
does not change saved trading rules and lets normal processing resume.

Switching Off is refused while requests/backtests are active or locally recorded
stock, holdings or live-test positions are open. For the options strategy's
tracked Dhan contracts/orders, the app also checks live net positions and pending
orders **before** disabling. A failed or malformed broker check leaves it On.
Untracked, externally placed positions cannot be attributed to this strategy.
No position is closed and no broker order is placed/cancelled by a master switch.
The app refuses the change instead; resolve positions/orders and retry.

## Gainzalgo Stock Intraday (paper trading)

A second strategy in the sidebar, for NSE **stocks, intraday, paper trading
only**; it never sends an order. It is an **independent approximation**: the
proprietary GainzAlgo V2 Alpha indicator publishes neither its rules nor an
API, so it is not reproduced and results will differ from it. Pages:

- **Overview** – the day's stocks, status, paper trades and gross P&L, with
  *Refresh now* and *Re-rank now*.
- **Stock selection** – the ranked universe for any session, the **manual
  watchlist** (always traded in addition to the automatic picks; symbols are
  checked against Dhan's NSE EQ list) and the **universe** (default Nifty 50,
  editable; load the current list from NSE or reset to the built-in one).
- **Paper trades** – every trade over a date range with a trade chart, entry
  and exit markers, totals by session and by stock, an equity curve and CSV.
- **Backtest** – replays up to 31 calendar days on Dhan 1-minute candles,
  ranking the universe each day at the selection time, using today's rules.
- **Strategy rules** and **Docs**.

How it works, with the defaults (all configurable under **Strategy rules**):

- At the **selection time (09:30 IST)** each universe stock is ranked by the
  average of its liquidity rank (traded value, close × volume, since 09:15) and
  its volatility rank (day range ÷ open). The top **5** and the manual
  watchlist are paper-traded for the session.
- Candles are **1 minute** (1, 3, 5 or 15). A **9/21 EMA crossover** on a
  closed candle opens a long or short paper trade of **10 shares** at that
  candle's close, with the stop at **1× ATR(14)** and the target at **2× ATR**.
  A candle touching both levels books the stop; an opposite crossover reverses;
  open trades are squared off at **15:15**. The previous trading day warms up
  the indicators. P&L is gross of fees and slippage.
- While the app runs, it refreshes about every 30 seconds, shows desktop alerts
  for entries, targets and stop losses, and catches up from candle history if
  it starts late. Rule changes re-apply to the current session on save.

It needs an authorized Dhan token with a Data API plan. Paper trades, picks and
backtest runs (the latest 10) are stored in the local database and included in
backups.

### Improved stock research mode

This is opt-in under **Strategy rules**; existing settings remain in baseline
mode. Backtests automatically compare baseline and improved mode on the same
downloaded data without changing live rules. The trade inspector can switch
between both results, including their separate picks and quantities.
Choose **Preview: 09:35 · 3-minute · both directions** to compare the research
profile without saving it (top 5, 1.5× ATR stop, 2.5× ATR target and the starting
risk defaults). **Fill research profile** on Strategy rules only edits the form;
it requires an explicit Save to affect paper trading.

Automatic paper trading must be On under **Strategy rules** (in addition to
the strategy master switch). During market hours, selected stocks share one
batched quote request about every 10 seconds. Open-position P&L and the chart's
**LIVE MARK** line use that quote; received/last-trade times are displayed.
Confirmed entries, stops, targets and daily cutoffs still use completed
strategy candles, not quote ticks. A selected stock's live chart is available
even before its first qualifying entry. Delayed quote updates are reported,
not substituted with a zero price.

Historical stock candles are stored locally and reused for ranking, paper
replay, backtests and chart inspection. Today's candles refresh at most once
per minute per stock; they are fetched again after market close before being
treated as complete. Backtests include zero-trade sessions and report
candidate, qualification and selection counts plus rejection reasons.
Picks carry the settings used to rank them; automatic trading reranks when
those settings change instead of treating stale picks as current.
No stocks passing the filters is a valid result, not an API failure; use the
research preview to investigate earlier selection without altering live rules.

Dhan reads are paced across all app threads: charts at most four requests
per second, quote endpoints just under one per second, and option-chain
requests at least 3.05 seconds apart. Rate-limit responses defer all
market-data requests through shared backoff; exhausted retries leave a
30-second cooldown. Order requests are never retried by this mechanism.
Other apps using the same Dhan account may still consume its limits.

- Ranking screens for at least 5 closed minutes, ₹1 crore turnover, 0.3–4%
  opening range, directional efficiency at least 0.25 and relative volume
  at least 0.8 against the previous available session's same opening window.
  Missing prior volume fails this screen. Rank weights are liquidity 30%,
  volatility 20%, efficiency 30%, relative volume 20%; direction-only settings
  also require matching opening momentum. Fewer than `top_n` may qualify.
- Entries require a crossover aligned with EMA50 and its 5-bar slope, session
  VWAP within 2 ATR, volume at least 1.2 times the previous 20 session bars'
  average, ATR/price 0.1–2%, directional body at least 0.25 ATR, and 10-bar
  directional efficiency at least 0.3. The next candle's open fills the entry;
  only completed candles are replayed, so live reporting can lag that entry.
- Shares are sized using the actual rounded stop distance plus estimated
  costs, with no leverage. Starting defaults are ₹100,000 paper capital,
  ₹250 risk/trade, ₹750 daily loss cutoff and ₹1,000 daily profit lock.
  Capital and outstanding stop risk are shared across automatic and manual
  stocks, with at most 25% capital per position and six entries per day.
  Entries also require estimated net reward at least 1.2 times cost-buffered risk.
- Estimated net marked P&L triggers daily cutoffs, closing positions and
  blocking later entries. Stop gaps fill at the open; both-level candles
  use the stop. After a 1R favorable close, the stop tightens to a
  cost-buffered entry level for subsequent candles only. Slippage is 0.02%
  adverse per side, estimated fees 0.05% per side, not actual broker charges.
- Comparison includes estimated net P&L, net win rate, end-of-day net
  drawdown and target-hit days over **all** requested trading sessions.
  Baseline net estimates deduct the same fee/slippage assumptions; improved
  fills already include slippage. Gross figures still exclude estimated fees.

These are research hypotheses, not proven performance improvements. Larger
positions can increase both profit and loss. ₹700–₹1,000 is not a guaranteed
daily minimum, cutoffs may overshoot on gaps or delayed data, and fewer trades
may mean zero-profit days. Validate several date ranges, especially a later
out-of-sample period, before explicitly enabling improved mode. Saving rules
replays today's session; it does not preserve an immutable live execution log.

The **Live test · Today** tab tracks the current saved or previewed PUT/CALL
setups using Dhan option quotes and 1-minute candles while the page is open. It
starts only during market hours (9:15 AM–3:30 PM IST), refreshes once per
minute while the page is open, and reports one-lot mark-to-
market P&L. Events use the matching 1-minute candle when available; otherwise
fresh consecutive quotes can identify a crossing, but the previous candle
close is not reused as a quote. Quote-only event times can be up to one poll
interval later than the exchange event. A failed candle request shows its Dhan
endpoint and HTTP status while live quote and P&L refreshes continue. Use
Backtest for a saved session after market close. It is a paper test only and
never places orders.

## Access from another device on the same network

The application listens on all IPv4 interfaces and opens a LAN-IP URL, for
example `http://192.168.29.32:43210/`, rather than a localhost URL. Start or
restart the app, then copy the exact URL (including its port) from the browser
to another device on the same Wi-Fi or Ethernet network. The automatically
assigned port may change when the app restarts, and DHCP may change the IP.
If no LAN address is available, the app logs a warning and opens locally.

Windows Firewall must allow the app's executable (or the virtual environment's
Python executable when running from source) on **Private networks**. If the
other device cannot connect, check the firewall and whether guest Wi-Fi or
router client isolation blocks communication between devices. The host PC
must remain running. No firewall rules are changed automatically.

**Trusted networks only:** the app has no separate LAN-user login; connected
devices can access its data and controls, not just a read-only dashboard.
Do not expose or port-forward it to the internet, or allow it on public
networks. HTTP is not encrypted. Dhan's OAuth callback remains loopback-only;
complete Dhan authorization in a browser on the PC running the app.
The isolated PowerShell mock demo remains local-only.

## Development

1. Install Python 3.10 or later and PowerShell.
2. From this folder, run `.\setup-dev.ps1`. It checks the project files (including the vendored
   chart library), creates/repairs `.venv`, installs PyInstaller, looks for Inno Setup 6
   (`-InstallInnoSetup` installs it with winget) and runs the unit tests (`-SkipTests` skips them).
3. Run `.\run.ps1`. The app opens in your browser and stores its database under
   `%LOCALAPPDATA%\KryllixTrade\kryllix.sqlite3`.

To open the isolated synthetic-data demo in Chrome, run `.\mockrun.ps1`.
It serves the static UI and `mockdata.json` on `127.0.0.1:64769`; it does not
open the app database, use Dhan credentials, or place orders. Press Ctrl+C in
the PowerShell window to stop it. Use `.\mockrun.ps1 -Port 64771` for another
local port, or add `-NoBrowser` to start the server without opening Chrome.
If script execution is disabled, use
`powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\mockrun.ps1`.

If PowerShell reports that script execution is disabled, invoke the script in a
temporary PowerShell process with a process-scoped bypass. For example, to build
the standalone executable:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

For the installer, substitute `bundle.ps1`; for development setup, substitute
`setup-dev.ps1`. This does not change the execution policy for your account or
machine.

Use the **Stop app** button in the header to stop its local web server.
Launching Kryllix Trade again from the Start Menu or desktop shortcut opens the
already-running LAN URL instead of starting another server. Install and
uninstall request a graceful app shutdown before replacing or removing files;
the installer does not prompt Restart Manager to close or relaunch the app.

The database location can be overridden with the `KRYLLIX_DATA_DIR` environment
variable. Run the focused backend tests with
`.\.venv\Scripts\python.exe -m unittest -v`.

## Release artifacts (installer and portable zip)

Install Inno Setup 6.6 or later, run `.\setup-dev.ps1`, then run `.\bundle.ps1`.
If script execution is restricted, use the process-scoped PowerShell invocation
shown above (with `-File .\bundle.ps1`).
Pass the release version with `-Version`, for example
`.\bundle.ps1 -Version 1.2.0` (also accepted by `.\build.ps1`). The version is
stored in `version.txt`, so later runs without `-Version` reuse it. It is used
in the file names, the Windows file properties, and the **version badge at the
bottom of the app's left panel**. `version.txt` is bundled into every artifact.
One run produces both files in `dist\`:

- `KryllixTrade-Setup-<version>.exe` — the Windows installer (contains the
  application executable).
- `KryllixTrade-Portable-<version>.zip` — the portable edition for **macOS,
  Linux and Windows**. It holds the Python sources plus `run.command` / `run.sh`
  / `run.bat` launchers and `README-PORTABLE.txt`; it needs only Python 3.10+
  and installs nothing. Its database lives in a `data` folder beside the
  launcher.

`build.ps1` alone creates the standalone executable at
`build\app\KryllixTrade.exe`. Installers and app executables are separate
artifacts, so install only the `*-Setup-*.exe` file.

### macOS

Unzip `KryllixTrade-Portable-<version>.zip`, then double-click `run.command`
(or run `bash run.sh` in Terminal). If macOS blocks it, right-click → Open, or
run `xattr -dr com.apple.quarantine <folder>`. Differences from Windows:
Dhan credentials and the license key are kept in the login Keychain instead of
DPAPI; desktop alerts use Notification Center (allow *Script Editor* in System
Settings → Notifications; the Windows notification-center clean-up on *Clear
all* does not apply); and the app uses a lock file for its single-instance
check. The macOS code paths are unit-tested with mocks but have not been run
on a real Mac yet, so please report anything unexpected.

The Windows uninstaller offers separate choices to keep the local database or
clear encrypted Dhan credentials while preserving saved sessions. Clearing all
app data also removes the credentials. Silent uninstall keeps data by default.
The installer and executable are currently unsigned. Windows Smart App Control
may block locally built unsigned applications; do not disable Windows security
to install this build. The supported release path is to sign both files with a
trusted Authenticode code-signing certificate; Smart App Control may still
apply its reputation checks. This project does not bypass those protections.

## Playbook behavior

- Normal session generation continues to use the two most recent NIFTY trading
  days and two-session option ranges. Its values remain visible as the normal
  scenario even if a separate morning gap scenario is evaluated.
- After the first 15 minutes, compare each selected normal contract's 09:15–09:30
  option low with `floor(normal entry)`. Regenerate only if the low is strictly
  below that floor; for example, an entry of 216.95 has a trigger floor of 216.
- A triggered side uses NIFTY's 09:15–09:30 high for the PUT reference or low
  for the CALL reference, then the workbook buffer and strike-step rounding.
  Candidate option contracts use their own 15-minute low/high and fresh OI:
  the low must strictly exceed the premium threshold, and OI must meet the
  minimum. The earliest expiry with a qualifying quote wins.
- Gap entry uses the selected contract's 15-minute low and the configured entry
  discount; target and MSL use the same percentages as the normal setup. Gap
  TSL uses the newly selected contract's own saved two-day highest high (2DHH)
  plus the configured trailing percentage (default 10%), not the original
  contract's high or the 15-minute high. Missing two-day data is fetched for that
  same contract through the session's data-as-of date; an incomplete response
  fails the check explicitly so it can retry without using a substitute high.
  For example, 2DHH 530.25 gives TSL 583.28; stop loss is min(MSL, TSL).
  Existing saved gap levels are corrected on startup, preserving contract,
  entry and target, and affected holdings are replayed with the corrected stops.
  If a triggered side has no qualifying replacement, that side is
  unavailable to Holdings and tests; normal values remain for comparison only.
- A regenerated setup can only fill from 09:30 onward in Holdings, Backtest,
  Live Test, and Make entry, even when the configured entry start is earlier,
  because its levels are derived from the 09:15–09:29 candles.
- Live Test waits until both 09:15–09:30 checks finish. Backtest replays the
  same trigger independently for every historical session, including sessions
  saved before gap scenarios were added. It uses each session's saved option
  chain OI and contract IDs with historical 1-minute NIFTY/option candles;
  when the trigger fires, only that side is replaced. A missing required
  historical window is reported as an error rather than silently using normal
  values. If the triggered side has no qualifying saved-chain contract, it is
  disabled for that session.
- For a saved or preview session, uses the two most recent trading-day bars
  through its `data_as_of` date (the trading day before that session). Without
  a session snapshot, uses bars through the selected date.
- Applies the workbook's buffer to the two-day high/low, then rounds the put
  reference up and call reference down to the strike interval.
- Lists six upcoming Tuesday expiries; an expiry on a configured holiday or
  weekend is moved back to the previous working day.
- Builds ten put strikes below the put reference and ten call strikes above
  the call reference.
- A quote qualifies when its two-day low is above the workbook's percentage of
  strike and its open interest meets the minimum. The earliest expiry with
  qualifying quotes is shown; within that expiry, the quote with the smallest
  premium excess over its target is selected.
- Entry, target, main stop, trailing stop, and stop loss follow the spreadsheet's
  percentages. When 2-day high is absent, only the main stop is used.
- When a new session snapshot is created, open holdings refresh their TSL from the
  latest two completed contract-candle sessions. The active stop cannot widen and
  is capped by the lower of the main stop and refreshed TSL.

The workbook strategy values are read-only in the app. For automated sessions,
the underlying high/low comes from Dhan daily candles; if today's NIFTY daily
candle is not yet available, the app requests Dhan 1-minute index candles and
aggregates that exact date's high/low. It will not substitute another date.
Option OI and current premium come from Dhan's option chain. Daily option
candles provide the two-session premium range; if a day is missing, the app
aggregates that exact contract's 1-minute candles for the missing date. The app
does not submit orders unless you turn on the Dhan order switches in Strategy
rules, and gives no financial advice. Dates from the shared
holiday source are used to choose trading sessions and expiries; refresh the
calendar regularly.

Official API references:

- [Dhan authentication](https://dhanhq.co/docs/v2/authentication/)
- [Dhan historical data](https://dhanhq.co/docs/v2/historical-data/)
- [Dhan option chain](https://dhanhq.co/docs/v2/option-chain/)
