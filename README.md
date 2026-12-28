# Kryllix Trade

A local options-planning workspace based on `req\option sell.xlsx` (option selling),
`req\option-buying.xlsx` (option buying) and `req\Silver MCX.xlsx` (MCX silver futures). It uses
Python's standard library for the web server and SQLite storage; PyInstaller is
used only when creating the Windows executable. It runs on Windows (installer
or portable) and on macOS/Linux (portable zip, Python 3.10+).

## NIFTY 2-Day Premium BUY

A second strategy in the sidebar, with the same nine pages as the selling strategy
(Session history, Overview, Market & Holdings, Market Data, Option chain,
Backtest / Live Test, Market Report, Strategy rules, Docs). Its code is in
`buying.py` and `static\buying.js`; it shares Dhan access, the holiday calendar,
the market-data cache, the alert bell and the license with the selling strategy and
keeps its own sessions, entries, backtests and settings (tables `buy_*`, settings
under the strategy id `nifty-two-day-premium-buying`). It never places orders.

- **Rules** (from the workbook, read-only in the app): CALL BUY = 2DHH + 0.15% rounded up to 50; PUT BUY =
  2DLL − 0.15% rounded down to 50. Mon/Tue sessions use the next week's Tuesday
  expiry, Wed–Fri the current week's. On that contract's own two-day premium range:
  entry = premium 2DHH + 10% (7% Mon/Tue), target = entry + 60% (45%), MSL = entry
  − 60% (45%), TSL = premium 2DLL − 10% (7%), stop loss = the higher of MSL and
  TSL. A side is generated only when its strike's open interest is at least 32,500.
  Strategy rules use the same terminology as selling (entry, target, main stop,
  trailing stop and holdings gap rules), with separate Current Week and Next Week
  values and buying-specific increase/reduction directions.
- **Sessions** are generated after the cutoff (default 15:45) for the next trading
  day, previewed in Overview and saved manually or automatically.
- **Entries and holdings** are a buy order resting from the entry start time (default
  09:30) that fills at the entry level when price rises through it; one entry per side
  per session. An open holding is carried until target, stop loss or expiry (*Expired*).
  Market & Holdings lists open entries and those that completed today (IST); from the
  next day a completed entry is shown only in the Market Report.
  When the next session is generated, each open holding's TSL is recalculated from its
  latest two sessions' lowest low and the stop becomes max(stop, MSL, TSL). On a later
  session, an open at or above the target exits at the open (*Market exit*); an open
  below the stop, or a 09:15–09:30 low that reaches it, sets the stop to window low
  × (1 − 10% / 7%) from 09:30. Stops are never executed before 09:30.
- **Gap in entry** (default 09:31, editable): if the original contract's 09:15–09:30
  high is above ceil(entry), the side is regenerated from NIFTY's 15-minute high/low
  (same expiry week), with entry = the new contract's 15-minute high + the entry %
  and TSL from its own 2DLL. It can only fill from 09:30. The open-interest filter is
  not applied to gap regeneration yet (`GAP_REQUIRES_OPEN_INTEREST` in `buying.py`).
  Entries, gap checks and desktop alerts are processed about once a minute while the
  app runs; Backtest needs complete 1-minute candles for the entry session.
- **Docs and mock scenarios.** The buying Docs menu contains worked examples and
  data caveats. `req\optionbuying\index.html` is an offline illustrated guide
  using synthetic fixtures. The isolated mock server reads `buying-mockdata.json`
  for buying screens; its buying endpoints are read-only and its chart candles are
  illustrative, not complete replay history.

## Silver MCX 3-Day Breakout

A third strategy in the sidebar, for MCX silver futures, from `req\Silver MCX.xlsx`.
It has the same nine-page layout as the option strategies, with **Contracts & expiry**
in place of the option chain (Session history, Overview, Market & Holdings, Market
Data, Contracts & expiry, Backtest / Live Test, Market Report, Strategy rules, Docs).
Its code is in `silver.py` and `static\silver.js`; it shares Dhan access, the alert
bell and the license, and keeps its own sessions, entries, backtests and
settings (tables `silver_*`, settings under the strategy id
`silver-mcx-three-day-breakout`). It never places orders.

- **Instruments** (from the workbook): SILVER (30 kg lot), SILVERM (Silver Mini, 5 kg)
  and SILVERMIC (Silver Micro, 1 kg) futures; each can be switched off under
  **Strategy rules**. Prices are per kg, so one lot's P&L is points × lot size.
- **Lots per order** (Strategy rules, for each of SILVER, SILVERM and SILVERMIC, separately for BUY and SELL): lots to order,
  lots with entry, target and stop loss, and lots with only a stop loss (no target:
  they run until the stop loss or the contract's expiry). The two parts must add up to the
  lots ordered; the default is 1 lot with target and stop loss. Each session keeps
  the lots it was generated with, and P&L is points × lot size × lots for each part.
  Older databases gain the `lots`, `stop_only_lots` and `legs_json` columns on
  `silver_entries` automatically.
- **Rules** (read-only): 3DHH / 3DLL = highest high and lowest low of the chosen
  contract over its last three completed MCX sessions. BUY entry = 3DHH + 0.12%,
  target = entry + 2%, MSL = entry − 2%, TSL = 3DLL − 0.12%, stop loss = max(MSL, TSL).
  SELL entry = 3DLL − 0.12%, target = entry − 2%, MSL = entry + 2%, TSL = 3DHH + 0.12%,
  stop loss = min(MSL, TSL). The workbook's worked example is a unit test.
- **Contract and expiry (auto-fetched).** Every SILVER / SILVERM / SILVERMIC futures
  contract and its expiry date is read once a day from Dhan's instrument master
  (`SEM_EXPIRY_DATE`) and kept after it expires, so past sessions and backtests can
  still find their security IDs. **Refresh from Dhan** on Contracts & expiry reloads it
  on demand. The current contract rolls to the next one when 6 or fewer MCX trading
  days remain until its expiry (the workbook's "6 trading days"; its formula counts
  calendar days, the app counts MCX trading days). If Dhan cannot be reached, the
  exchange rule fills in the dates: SILVER expires on the 5th of Mar/May/Jul/Sep/Dec,
  SILVERM and SILVERMIC on the last day of Feb/Apr/Jun/Aug/Nov, each moved back to the
  previous MCX trading day. A rule-only contract cannot be traded or tested (its
  security ID is unknown) and the screen says so.
- **MCX timings.** Monday to Friday from 09:00 IST to 23:30 while the USA observes
  daylight saving time (second Sunday of March to first Sunday of November) and to
  23:55 otherwise.
- **Holidays.** Silver uses the same holiday list as the option strategies
  (**Settings & data → Holiday calendar**); no silver session is created for a listed
  day. MCX sometimes trades an evening session on an NSE holiday; to follow one,
  remove that day from the list.
- **Sessions** for an MCX trading day are created from 00:00 IST (window 00:00–08:00,
  editable), after the previous MCX session has closed; if the app was not running
  then, it catches up later that day. The preview is saved manually or automatically.
  Silver pages have their own session date picker (on Overview) because an MCX
  session runs until late evening.
- **Entries** from 09:01 (editable): BUY fills when price crosses up through its entry,
  SELL when it crosses down through its entry; a market that opens beyond the entry
  waits for a retest. One entry per side per instrument per session, exiting at the
  target or stop loss (the stop is assumed when one 1-minute candle reaches both).
  The backtest squares off what is still open at the MCX close. Saved sessions are followed once a minute, entries are
  recorded and desktop alerts raised like the other strategies.
- **Holding and daily TSL.** An entry still open at the MCX close stays a holding until
  its target, stop loss or contract expiry. After every completed session its TSL is
  recalculated from the last three completed sessions of its own contract (BUY 3DLL −
  0.12%, SELL 3DHH + 0.12%); the stop loss only tightens. A day that opens beyond the
  stop loss or target exits at that open. Market & Holdings → **Holding** lists open
  holdings of any age and the ones completed today (IST); earlier completed records
  are in Market Report. Entries closed at the MCX close by
  earlier versions keep that result. `silver_entries` gains `active_stop`, `daily_tsl`
  and `tsl_as_of` automatically.
- **Backtest** replays up to 60 days from Dhan's daily and 1-minute MCX candles,
  choosing the contract that was current on each day.

## Upgrading an existing install (database migration)

Installing a new build over an existing one never touches the data folder. The
first time the new version starts, `initialize_db()` upgrades the database:

- The schema version is kept in SQLite's `PRAGMA user_version` (`SCHEMA_VERSION`
  in `app.py`). Databases from 0.1.18 and earlier (SELL only) are version 0;
  version 1 adds the BUY tables (`buy_*`) and `market_daily_cache`; version 2 adds the
  Silver MCX tables (`silver_*`). Each upgrade is additive: no existing table or column
  is changed or dropped.
- Before upgrading an existing database to a newer version, the app copies it
  with SQLite's backup API to `<data folder>\backups\kryllix-before-upgrade-v<old>-to-v<new>-<time>.sqlite3`,
  checks the copy's integrity and keeps the newest five copies.
- Every create, alter and repair runs in one transaction. If any step fails, all
  of it is rolled back, the database stays exactly as the old version left it, the
  error is logged and the app does not start on a half-upgraded database. The next
  start tries again.
- `DatabaseUpgradeTests` in `test_app.py` upgrade a real 0.1.18 SELL-only database
  (`test_fixtures/sell-only-v0.1.18.sql`) and check that every row survives, that
  a failed step leaves the database untouched, and that later starts are no-ops.
- When a future change adds a table, column or data repair, bump `SCHEMA_VERSION`.

The installer and uninstaller use the branded artwork in `assets\installer`
(side banner and header icon at 100/150/200% scaling, and the uninstall banner).
Uninstall keeps the data folder, including these backups, unless the user
chooses to delete it.

## Turning strategies on and off

**Settings & data → Strategies** has one switch per strategy (SELL, BUY and Silver
MCX, all on by default; at least one must stay on). The choice is saved in the database
(`sell_enabled` / `buy_enabled` / `silver_enabled`) and survives restarts and updates. A switched-off
strategy is hidden from the menu and Dashboard, and its background work stops:
no session generation, gap checks, live monitor, alerts or entry processing, and
the market-data collector skips its contracts, so it makes no Dhan requests. Its
saved sessions and history are kept and reappear when it is switched on again.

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
- **Docs.** The final item under **NIFTY 2-Day Premium SELL** explains the current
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
   minutes. If Dhan invalidates a token early, the app renews it and retries
   the failed request once. Leaving the PIN/TOTP fields blank on a later save
   keeps the saved values.
3. **Alternative: browser consent.** Under *Alternative: browser consent with
   API key*, enter an API key/secret registered with the Redirect URL
   `http://127.0.0.1:8765/api/dhan/oauth/callback` and approve in the browser.
   This token expires after 24 hours and must be approved again, unless PIN and
   TOTP are also saved. **Revalidate connection** tests the saved token, while
   **Revoke credentials** removes everything saved (primary and backup sets).
4. **Several Dhan accounts with automatic failover.** The Dhan tab lists every
   saved account as a card (up to 20). Choose **+ Add Dhan account** and enter
   an optional name, the client ID, PIN and TOTP secret, then **Save & test**.
   The first account becomes the **Primary**; any other account can be made
   primary with **Make primary**. Each card has **Test connection** (checks
   that account only and remembers the result), **Edit** (blank fields keep
   the saved values) and **Remove**; **Test all accounts** checks them all. If
   the account in use cannot generate its token (wrong PIN/TOTP, Dhan's
   authorization limits, an expired browser-consent token) or Dhan rejects it
   on a call (DH-901, DH-902, DH-903, an invalid token that cannot be renewed,
   or HTTP 401/403), market-data and profile calls move to the next account in
   the list, primary first, and retry. Buying and selling both use this. The
   app stays on that account (also after a restart) and shows a banner with
   the reason and **Switch back to primary**. Offline errors, bad requests,
   missing data and rate limits never switch accounts. Order calls are never
   moved between accounts: an order's later modifies always go to the account
   that placed it. Client IDs are shown with only their last four digits, and
   PINs, TOTP secrets and tokens are never shown or logged.
5. Configure the strategy's session cutoff under **Strategy rules** (default:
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
   option expiries reported by Dhan. Market-data requests share a process-wide
   rate budget, including separate option-chain and quote spacing. Identical
   concurrent candle requests share one response; validated option chains are
   reused for up to three seconds for the same account and expiry. HTTP 429
   causes a shared cooldown and bounded retries, honoring Dhan's `Retry-After`
   header when present. Errors remain visible if retries fail. Order requests
   are not automatically retried. Other apps using the same Dhan account do not
   share this process's limiter and can still contribute to rate limiting.
   If Dhan reports too many automatic authorization attempts, the app pauses
   token generation for at least 15 minutes (longer if Dhan sends Retry-After),
   including across restarts, then retries automatically. This is an app-side
   safety interval, not a guarantee of when Dhan's restriction will end.
   Concurrent rejected-token requests share a renewal, and a newly generated
   token that Dhan rejects is not regenerated repeatedly. Dhan also allows only
   one token generation every 2 minutes; if that interval is hit the error shows
   the time to retry, and a Backtest waits it out once and continues. If Dhan
   keeps rejecting a stored token, another app or device using the same Dhan
   account probably generated a newer token, which invalidates this one. Authorization failures
   stop the holdings fetch and show one error instead of retrying every contract.

## Three-month market cache

The database retains one-minute NIFTY candles and candles fetched for saved
setups, evaluated gap candidates and holdings for the latest three calendar
months. A background collector catches up while the app is running, licensed
and connected to Dhan. It fills each instrument's missing days with one range
request, waits a few seconds between batches while a backlog remains, and
pauses between 09:10 and 09:40 IST to protect opening automation. Failed
requests are retried after a delay. Missing or incomplete historical sessions are
retried at most daily; current sessions are refreshed at most every five
minutes. Saved session and gap-candidate quotes/OI remain in their session
records; selected current setup and open-holding quotes/OI are additionally
snapshotted approximately every five minutes during market hours. Live prices
still require fresh data rather than using old snapshots.

The Overview cache status shows complete and incomplete contract-days, days
Dhan has no data for (usually expired contracts) and real collection failures. A complete day requires all 375 original
09:15–15:29 one-minute candles; sparse trading or unavailable broker history
can leave a day incomplete. New backtests mark incomplete or approximate days
as data gaps rather than calculating P&L. Holdings and Live Test warn when
candles are incomplete. A complete exact opening window can be reused even
when the rest of that day is incomplete. Expired-options recovery is processed data, not proof
of an exact contract match, and is never promoted to complete original data.
Being offline or starting after a contract expires can leave permanent gaps;
the cache cannot recreate data Dhan no longer supplies. A past day Dhan reports
as empty is not requested again for an hour, and Holdings does not warn about
contracts that expired before today because it lists only open or today's entries. Older completed
backtest results are not retroactively recalculated.

**Daily high/low reuse (fewer Dhan calls).** Both strategies read the two-day
NIFTY and contract high/low through `_dhan_daily_candles(..., path=...)`. Each
closed day is answered locally first: from `market_daily_cache` (filled the first
time Dhan returns a closed day, or today's day after 15:35 IST), otherwise from a
complete 375-candle day in the one-minute cache (its max/min is the day's
high/low). Only the days still missing are requested, as one range. A session
that is generated again, or retried after a Dhan rate limit, therefore does not
repeat the requests it already made. The Dashboard's **Market data · 3 months**
tile shows how many closed NIFTY trading days in the window are fully saved; the
Overview note appears only while that history is still downloading or a download
failed.

Only cache candles, daily high/low, coverage, snapshots and collection attempts
older than the three-calendar-month boundary are pruned. Saved sessions, trades and backtest
results are retained. Database backups include the cache and exclude
credentials and the license. If a backup exceeds the existing 100 MB restore
limit, export reports an error instead of producing an unrestorable backup.

## Appearance

The interface follows the Azure portal layout with a light and a dark theme.
Switch with the Light / Dark / Auto control in the top bar (or **Settings &
data → Appearance**). Auto follows the Windows theme; the choice is remembered
in the browser.

The app opens on the **Dashboard**, which lists every strategy with its latest
potential PUT SELL and CALL SELL setups. While the license is being checked a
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

Selecting **NIFTY 2-Day Premium SELL** opens its session history. Open a row to load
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
**Settings & data** and refreshed on demand. NSE's website blocks non-browser
clients (HTTP 403), so when the default NSE source fails the app falls back to
Upstox's public market-holidays calendar, using only days when both NSE and its
F&O segment are closed; a custom URL is never replaced by this fallback. Only
dates returned by the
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

Open **Backtest / Live Test** under **Strategies → NIFTY 2-Day Premium SELL**. The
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

## Access from another device (home Wi-Fi or Tailscale)

Settings → **Remote access** controls this. The app listens on a fixed port,
**47820** by default (changeable there; 8765 is reserved for the Dhan
callback). If that port is busy it falls back to a free one for that run and
says so in the tab. With **Allow other devices** on (the default, as before)
it listens on all IPv4 interfaces; off, it listens on this PC only. Port and
on/off changes apply after a restart.

Set a **password** before opening the app from outside. Other devices then get
a sign-in page; a correct password sets an HttpOnly cookie valid for 30 days.
Five wrong passwords in five minutes lock that device out for a few minutes.
Changing or removing the password signs every other device out. The PC that
runs the app never needs the password, and only that PC can change these
settings. The password is stored as a salted PBKDF2 hash.

The installer adds Windows Firewall rules for `KryllixTrade.exe`: allowed from
the local subnet and from the Tailscale range `100.64.0.0/10`, on any network
type (Windows often marks a home Wi-Fi or the Tailscale adapter Public). It first
removes any older rule for the program, including a "Block" left by a past
firewall prompt. Uninstall removes them.

For use away from home, install Tailscale on both devices, sign in to the same
account, and open `http://<this PC's 100.x Tailscale address>:47820/` — the tab
shows the exact address with a Copy button. See [REMOTE-ACCESS.md](REMOTE-ACCESS.md).
Do not port-forward the app on your router: HTTP is not encrypted, and
Tailscale already encrypts the connection. Dhan's OAuth callback remains
loopback-only; complete Dhan authorization on the PC running the app.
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

GitHub can build these for you on every branch push and every `v*` tag; see
[GITHUB-BUILD.md](GITHUB-BUILD.md).

**Code signing:** to stop the Windows "Unknown publisher" warning on other PCs, sign
releases with a code-signing certificate. See [SIGNING.md](SIGNING.md) for which
certificate to buy and the one-time setup; then run
`.\bundle.ps1 -Version <version> -RequireSigning`. Without a certificate the build
still works and warns that the files are unsigned.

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
  values. Dhan stops serving a contract's intraday candles once it expires, so
  for an expired contract the replay rebuilds the window from Dhan's
  expired-options data (matched by the contract's real strike, expiry rank and
  PUT/CALL). That data is processed and can differ slightly from exchange
  candles, so such a window is marked as approximate in the saved result. A
  later expiry is accepted only when earlier cached Backtest candles confirm the
  match, and cached candles alone are used only if they still hold the 09:15
  candle. If the triggered side has no qualifying saved-chain contract, it is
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
