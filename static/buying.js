"use strict";

/* NIFTY 2-Day Premium BUY: pages, rendering and events.
   Loaded before app.js, so the top level only creates markup; app.js helpers (h, amount,
   request, kpi, ...) are used from functions that run later. */

const BUYING_ID = "nifty-two-day-premium-buying";
const BUY_SIDES = ["CALL", "PUT"];
const BUY_LABEL = { CALL: "CALL BUY", PUT: "PUT BUY" };
const BUY_OUTCOMES = {
  open: ["Open", "open"],
  target: ["Target", "win"],
  stop_loss: ["Stop loss", "loss"],
  expired: ["Expired", "idle"],
};
const buy = {
  dashboard: null,
  live: null,
  holdings: null,
  holdingsSelected: null,
  holdingsFilter: "all",
  holdingsLoading: false,
  report: null,
  reportFilter: "all",
  backtest: null,
  backtestAvailability: null,
  backtestTimer: null,
  tradeFilter: "all",
  tradeKey: null,
  chain: null,
  liveSide: "CALL",
  liveTab: false,
  generating: false,
  events: null,
  dayCache: new Map(),
};

function buyIcon(name) {
  return `<svg class="icon"><use href="#i-${name}"/></svg>`;
}

function buyHeading(glyph, eyebrow, title, text, actions = "") {
  return `<div class="page-heading"><div class="heading-main"><span class="heading-icon">${buyIcon(glyph)}</span><div><div class="eyebrow">${eyebrow}</div><h1>${title}</h1><p>${text}</p></div></div>${actions ? `<div class="heading-actions">${actions}</div>` : ""}</div>`;
}

const BUY_EYEBROW = "NIFTY 2-DAY PREMIUM BUY";
const BUY_DISCLAIMER = '<p class="disclaimer">For research and planning only. This tool does not provide financial advice or place orders.</p>';

function buyingPagesMarkup() {
  const sessions = `
    <section class="view" id="view-buy-sessions">
      ${buyHeading("history", BUY_EYEBROW, "Session history", "Open any saved session to load its levels and results. Deleting a saved session requires confirmation.")}
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Saved sessions</h2><p>Saved snapshots and previews created during this app run.</p></div></div><span class="count-badge" id="bz-session-count">0 sessions</span></div>
        <div class="table-wrap"><table><thead><tr><th>Session date</th><th>Data through</th><th>Contract</th><th>Status</th><th>Action</th></tr></thead><tbody id="bz-session-history"></tbody></table></div>
      </article>
    </section>`;

  const overview = `
    <section class="view" id="view-buy-overview">
      <div class="page-heading strategy-page-heading">
        <div class="heading-main">
          <span class="heading-icon">${buyIcon("layers")}</span>
          <div>
            <div class="eyebrow"><span class="eyebrow-dot"></span>ACTIVE STRATEGY</div>
            <h1>NIFTY 2-Day Premium BUY</h1>
            <p>Review the two-day references, the contract week and the entry, target and stop-loss levels for a selected session.</p>
          </div>
        </div>
      </div>
      <div class="calendar-warning" id="bz-calendar-warning" role="alert" hidden>
        ${buyIcon("calendar")}
        <div><strong id="bz-calendar-title">Market closed</strong><small id="bz-calendar-detail"></small></div>
      </div>
      <div class="automation-banner">
        <div class="automation-copy"><span class="automation-indicator" id="bz-indicator"></span><span class="spinner" id="bz-spinner" aria-hidden="true" hidden></span><div><strong id="bz-auto-title">No session yet</strong><small id="bz-auto-detail"></small></div></div>
        <div class="automation-actions">
          <button id="bz-generate" class="primary-button" type="button">Generate preview</button>
          <button id="bz-save" class="secondary-button" type="button" hidden>Confirm &amp; save</button>
          <button id="bz-print" class="secondary-button" type="button" disabled>${buyIcon("download")}Export PDF</button>
        </div>
      </div>
      <div class="section-heading">
        <div><div class="eyebrow">YOUR MARKET SNAPSHOT</div><h2>Session at a glance</h2><span class="report-status" id="bz-status-label"></span></div>
        <span class="subtle" id="bz-snapshot-date"></span>
      </div>
      <div class="metric-grid" id="bz-metrics"></div>
      <article class="panel gap-reference-panel">
        <div class="panel-heading"><div><span class="panel-icon blue">${buyIcon("history")}</span><div><h2>Gap-in scenario · 09:15–09:30</h2><p>Normal two-day values remain above; this separate reference is used only when a side triggers.</p></div></div></div>
        <div class="reference-list" data-bz-gap-reference></div>
      </article>
      <div class="section-heading setup-heading">
        <div><div class="eyebrow">RULE 04 · CONTRACT WEEK + OPEN INTEREST</div><h2>Potential setups</h2></div>
        <button class="text-button" data-navigate="buy-chain">View option chain →</button>
      </div>
      <div class="setup-grid" id="bz-setups"></div>
      <div class="expiry-panel">
        <div class="expiry-title"><div><div class="eyebrow">UPCOMING CONTRACTS</div><h3>Tuesday expiries</h3></div><span class="subtle">Holiday-adjusted</span></div>
        <div class="expiry-list" id="bz-expiry-list"></div>
      </div>
      ${BUY_DISCLAIMER}
    </section>`;

  const holdings = `
    <section class="view" id="view-buy-holdings">
      ${buyHeading("chart", `${BUY_EYEBROW} · LIVE`, "Market &amp; Holdings", "Charts of the latest session's CALL BUY and PUT BUY setups with entry, target and stop loss, and the entries that are open or completed today. One entry per side per session; an open holding is carried until its target, stop loss or expiry, with the daily TSL, gap-up exit and gap-down stop applied. Click a holding to see its session.", `<span class="live-state" id="bz-h-state"><i></i><span id="bz-h-status">Loading…</span></span><button id="bz-h-refresh" class="secondary-button" type="button">${buyIcon("refresh")}Refresh</button>`)}
      <p class="chart-warning" id="bz-h-warning" role="status" hidden></p>
      <div class="kpi-strip" id="bz-h-metrics"></div>
      <div class="holdings-selection" id="bz-h-selection" hidden>
        <span id="bz-h-selection-text"></span>
        <button class="secondary-button small" id="bz-h-selection-clear" type="button">Back to latest session</button>
      </div>
      <div class="holdings-charts">
        ${BUY_SIDES.map((side) => `
        <article class="panel terminal-chart">
          <div class="terminal-head">
            <div><h2 id="bz-h-${side.toLowerCase()}-title">${BUY_LABEL[side]}</h2><p id="bz-h-${side.toLowerCase()}-subtitle">Loading…</p></div>
            <span class="outcome-badge" id="bz-h-${side.toLowerCase()}-status">—</span>
          </div>
          <div class="chip-row" id="bz-h-${side.toLowerCase()}-details"></div>
          <div class="chart-host" id="bz-h-${side.toLowerCase()}-chart"></div>
        </article>`).join("")}
      </div>
      <article class="panel table-panel">
        <div class="panel-heading">
          <div><div><h2>Holdings</h2><p>Open entries and entries that completed today, newest first. Earlier completed entries are in Market Report. Click a row to load its session in the charts above. One lot per entry, gross before charges.</p></div></div>
          <div class="holdings-controls">
            <div class="chip-group" id="bz-h-filters" role="group" aria-label="Filter holdings">
              <button type="button" class="active" data-bz-holdings-filter="all">All</button>
              <button type="button" data-bz-holdings-filter="open">Open</button>
              <button type="button" data-bz-holdings-filter="target">Target</button>
              <button type="button" data-bz-holdings-filter="stop_loss">Stop loss</button>
              <button type="button" data-bz-holdings-filter="expired">Expired</button>
            </div>
            <span class="count-badge" id="bz-h-count">0 entries</span>
          </div>
        </div>
        <div class="table-wrap"><table class="holdings-table"><thead><tr><th>Session</th><th>Side</th><th>Contract</th><th class="num">Entry</th><th class="num">Target</th><th class="num">Stop loss</th><th class="num">MSL</th><th class="num">TSL</th><th>Type</th><th class="num">Exit / current</th><th class="num">Points</th><th class="num">P&amp;L · INR</th></tr></thead><tbody id="bz-h-body"></tbody></table></div>
      </article>
      <p class="disclaimer">For research and planning only. Fills are at the planned levels with no slippage. Open entries are marked to the latest one-minute close during market hours.</p>
    </section>`;

  const market = `
    <section class="view" id="view-buy-market">
      ${buyHeading("database", "DHAN MARKET DATA", "Reference data", "NIFTY's last two completed sessions and each contract's own premium range, imported from Dhan when a session is prepared after the configured cutoff.")}
      <div class="content-grid">
        <article class="panel">
          <div class="panel-heading"><div><span class="panel-icon blue">${buyIcon("info")}</span><div><h2>NIFTY reference levels</h2><p>Rules 1 to 3 for the selected session.</p></div></div></div>
          <div class="reference-list" id="bz-reference-levels"></div>
        </article>
        <article class="panel">
          <div class="panel-heading"><div><span class="panel-icon mint">${buyIcon("history")}</span><div><h2>Contract premium references</h2><p>The chosen contracts' high and low over the same two sessions.</p></div></div></div>
          <div class="reference-list" id="bz-premium-levels"></div>
        </article>
        <article class="panel">
          <div class="panel-heading"><div><span class="panel-icon mint">${buyIcon("history")}</span><div><h2>Gap-in references</h2><p>NIFTY 09:15–09:30 high/low, kept separate from normal values.</p></div></div></div>
          <div class="reference-list" data-bz-gap-reference></div>
        </article>
      </div>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Reference history</h2><p>The levels each saved or previewed session was built from.</p></div></div><span class="count-badge" id="bz-reference-count">0 sessions</span></div>
        <div class="table-wrap"><table><thead><tr><th>Session date</th><th class="num">2DHH</th><th class="num">2DLL</th><th class="num">CALL BUY strike</th><th class="num">PUT BUY strike</th><th>Contract</th><th>Expiry</th></tr></thead><tbody id="bz-reference-history"></tbody></table></div>
      </article>
    </section>`;

  const chain = `
    <section class="view" id="view-buy-chain">
      ${buyHeading("grid", "DHAN OPTION DATA", "Option chain", "The strikes around each buy strike for the session's contract expiry, as saved when the session was generated. Refresh to read the live chain from Dhan.", `<button id="bz-chain-refresh" class="secondary-button" type="button">${buyIcon("refresh")}Live chain</button>`)}
      <div class="section-heading compact-heading"><div><div class="eyebrow">RULE 04 · CONTRACT WEEK</div><h2 id="bz-chain-title">Strike ladders</h2></div><span class="subtle" id="bz-chain-source"></span></div>
      <div class="chain-grid">
        ${BUY_SIDES.map((side) => `
        <article class="panel chain-panel"><div class="panel-heading"><div><span class="panel-icon ${side === "CALL" ? "blue" : "mint"}">${side === "CALL" ? "C" : "P"}</span><div><h2>${BUY_LABEL[side]} strikes</h2><p>${side === "CALL" ? "Call strikes around the buffered 2-day high, rounded up." : "Put strikes around the buffered 2-day low, rounded down."}</p></div></div></div><div id="bz-chain-${side.toLowerCase()}"></div><div id="bz-gap-chain-${side.toLowerCase()}"></div></article>`).join("")}
      </div>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Imported quotes</h2><p>Latest option observations fetched from Dhan for the session's expiry.</p></div></div><span class="count-badge" id="bz-quote-count">0 quotes</span></div>
        <div class="table-wrap"><table><thead><tr><th>Expiry</th><th>Side</th><th class="num">Strike</th><th class="num">LTP</th><th class="num">Open interest</th><th class="num">Volume</th><th>Source</th></tr></thead><tbody id="bz-quotes-table"></tbody></table></div>
      </article>
    </section>`;

  const backtest = `
    <section class="view" id="view-buy-backtest">
      ${buyHeading("flask", `${BUY_EYEBROW} · PAPER PERFORMANCE`, "Backtest / Live Test", "Replay saved sessions or follow the latest session on a trading-style chart. Every entry, target and stop loss is recorded with its own P&amp;L. No orders are placed.")}
      <div class="test-tabs" role="tablist" aria-label="Test type">
        <button class="test-tab active" id="bz-backtest-tab" type="button" role="tab" aria-selected="true">Backtest</button>
        <button class="test-tab" id="bz-live-tab" type="button" role="tab" aria-selected="false">Live test · Latest session <span class="live-dot" id="bz-live-dot" hidden></span></button>
      </div>
      <div id="bz-backtest-panel" class="test-panel">
        <article class="panel run-bar">
          <form id="bz-backtest-form" class="run-form">
            <div class="run-field"><label for="bz-bt-from">From</label><input id="bz-bt-from" name="from_date" type="date" required></div>
            <div class="run-field"><label for="bz-bt-to">To</label><input id="bz-bt-to" name="to_date" type="date" required></div>
            <div class="chip-group" id="bz-bt-ranges" role="group" aria-label="Quick date ranges">
              <button type="button" data-bz-range="7">Last 7 days</button>
              <button type="button" data-bz-range="30">Last 30 days</button>
              <button type="button" data-bz-range="all">All saved</button>
            </div>
            <button class="primary-button" type="submit" id="bz-run-backtest">${buyIcon("play")}Run backtest</button>
            <span class="count-badge" id="bz-bt-availability">Checking saved history</span>
          </form>
          <div class="run-progress" id="bz-bt-progress-bar" hidden><span id="bz-bt-progress-fill"></span></div>
          <p class="run-note" id="bz-bt-progress" role="status">No backtest run yet. It replays your saved buying setups on Dhan 1-minute candles; missing history is shown as a data gap, never estimated. Today's saved session is available after 3:30 PM IST.</p>
        </article>
        <div class="kpi-strip" id="bz-bt-metrics"></div>
        <div class="terminal">
          <article class="panel terminal-chart">
            <div class="terminal-head">
              <div><h2 id="bz-bt-title">Trade chart</h2><p id="bz-bt-subtitle">Run a backtest, then pick a trade from the list.</p></div>
              <span class="outcome-badge" id="bz-bt-status">No trade selected</span>
            </div>
            <div class="chip-row" id="bz-bt-details"></div>
            <div class="chart-host" id="bz-bt-chart"></div>
            <div class="entries-block" id="bz-bt-entries-block" hidden>
              <div class="entries-head"><h3>Entry &amp; exit</h3><span class="subtle" id="bz-bt-entries-summary"></span></div>
              <div class="table-wrap"><table class="entries-table"><thead><tr><th>#</th><th>Entry</th><th class="num">Entry price</th><th>Exit</th><th class="num">Exit price</th><th>Outcome</th><th class="num">Points</th><th class="num">P&amp;L · INR</th></tr></thead><tbody id="bz-bt-entries"></tbody></table></div>
            </div>
          </article>
          <aside class="panel terminal-list">
            <div class="list-head"><h2>Trades</h2><span class="count-badge" id="bz-bt-count">0 trades</span><button class="secondary-button small" id="bz-bt-export" type="button" disabled>${buyIcon("download")}CSV</button></div>
            <div class="chip-group" id="bz-bt-filters" role="group" aria-label="Filter trades">
              <button type="button" class="active" data-bz-filter="all">All</button>
              <button type="button" data-bz-filter="CALL">Call</button>
              <button type="button" data-bz-filter="PUT">Put</button>
              <button type="button" data-bz-filter="win">Wins</button>
              <button type="button" data-bz-filter="loss">Losses</button>
            </div>
            <div class="trade-list" id="bz-bt-trades"><p class="empty-state">No results yet.</p></div>
          </aside>
        </div>
        <article class="panel">
          <div class="panel-heading"><div><span class="panel-icon mint">${buyIcon("chart")}</span><div><h2>Equity curve</h2><p>Cumulative one-lot gross P&amp;L by saved session.</p></div></div></div>
          <div class="pnl-host" id="bz-equity"></div>
        </article>
      </div>
      <div id="bz-live-panel" class="test-panel" hidden>
        <article class="panel run-bar">
          <div class="live-bar">
            <span class="live-state" id="bz-live-state"><i></i><span id="bz-live-status">Loading…</span></span>
            <button class="secondary-button" id="bz-live-refresh" type="button">${buyIcon("refresh")}Refresh</button>
            <span class="run-note" id="bz-live-note">Entries are saved automatically during market hours, even when this page is closed, and desktop alerts fire on entry, target and stop loss.</span>
          </div>
          <p class="chart-warning" id="bz-live-warning" role="status" hidden></p>
        </article>
        <div class="kpi-strip" id="bz-live-metrics"></div>
        <div class="terminal">
          <article class="panel terminal-chart">
            <div class="terminal-head">
              <div><h2 id="bz-live-title">Option chart</h2><p id="bz-live-subtitle">Loading…</p></div>
              <span class="outcome-badge" id="bz-live-chart-status">—</span>
            </div>
            <div class="chip-row" id="bz-live-details"></div>
            <div class="chart-host" id="bz-live-chart"></div>
            <div class="entries-block" id="bz-live-entries-block" hidden>
              <div class="entries-head"><h3>Entry &amp; exit</h3><span class="subtle" id="bz-live-entries-summary"></span></div>
              <div class="table-wrap"><table class="entries-table"><thead><tr><th>#</th><th>Entry</th><th class="num">Entry price</th><th>Exit</th><th class="num">Exit / mark</th><th>Status</th><th class="num">Points</th><th class="num">P&amp;L · INR</th></tr></thead><tbody id="bz-live-entries"></tbody></table></div>
            </div>
          </article>
          <aside class="panel terminal-list">
            <div class="list-head"><h2>Legs</h2></div>
            <div class="trade-list" id="bz-live-legs"><p class="empty-state">No session to follow yet.</p></div>
          </aside>
        </div>
        <article class="panel">
          <div class="panel-heading"><div><span class="panel-icon mint">${buyIcon("chart")}</span><div><h2>Session P&amp;L</h2><p>Minute-by-minute, one lot per leg, gross before charges.</p></div></div></div>
          <div class="pnl-host" id="bz-live-pnl"></div>
        </article>
      </div>
    </section>`;

  const report = `
    <section class="view" id="view-buy-report">
      ${buyHeading("trend-up", `${BUY_EYEBROW} · SAVED ENTRIES`, "Market Report", "Every entry taken, saved in the local database: completed (target, stop loss, expired) and still open. Entries are saved automatically during market hours, even when this page is closed.", `<button id="bz-report-sync" class="secondary-button" type="button">${buyIcon("refresh")}Rebuild from saved sessions</button>`)}
      <article class="panel run-bar">
        <form id="bz-report-form" class="run-form">
          <div class="run-field"><label for="bz-report-from">From</label><input id="bz-report-from" name="from" type="date"></div>
          <div class="run-field"><label for="bz-report-to">To</label><input id="bz-report-to" name="to" type="date"></div>
          <div class="chip-group" id="bz-report-ranges" role="group" aria-label="Quick date ranges">
            <button type="button" data-bz-report-range="1">Today</button>
            <button type="button" data-bz-report-range="7">Last 7 days</button>
            <button type="button" class="active" data-bz-report-range="30">Last 30 days</button>
            <button type="button" data-bz-report-range="all">All saved</button>
          </div>
          <div class="chip-group" id="bz-report-filters" role="group" aria-label="Filter entries">
            <button type="button" class="active" data-bz-report-filter="all">All</button>
            <button type="button" data-bz-report-filter="open">Open</button>
            <button type="button" data-bz-report-filter="target">Target</button>
            <button type="button" data-bz-report-filter="stop_loss">Stop loss</button>
            <button type="button" data-bz-report-filter="expired">Expired</button>
          </div>
          <span class="count-badge" id="bz-report-count">0 entries</span>
        </form>
        <p class="run-note" id="bz-report-note" role="status">Loading saved entries…</p>
      </article>
      <div class="kpi-strip" id="bz-report-metrics"></div>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Day by day</h2><p>Entries per session with their outcomes and one-lot P&amp;L.</p></div></div></div>
        <div class="table-wrap"><table><thead><tr><th>Session</th><th class="num">Entries</th><th class="num">Open</th><th class="num">Target</th><th class="num">Stop loss</th><th class="num">Expired</th><th class="num">Points</th><th class="num">P&amp;L · INR</th></tr></thead><tbody id="bz-report-daily"></tbody></table></div>
      </article>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>All entries</h2><p>Open entries show their last saved price. Exports follow the date range and outcome filter above.</p></div></div>
          <div class="export-actions" role="group" aria-label="Export entries">
            <button id="bz-report-csv" class="secondary-button small" type="button" disabled>${buyIcon("download")}CSV</button>
            <button id="bz-report-xlsx" class="secondary-button small" type="button" disabled>${buyIcon("download")}Excel</button>
            <button id="bz-report-pdf" class="secondary-button small" type="button" disabled>${buyIcon("download")}PDF</button>
          </div>
        </div>
        <div class="table-wrap"><table class="holdings-table"><thead><tr><th>Side</th><th>Contract</th><th>Entry time</th><th class="num">Entry</th><th class="num">Target</th><th class="num">Stop loss</th><th class="num">MSL</th><th class="num">TSL</th><th>Type</th><th>Exit time</th><th class="num">Exit / last</th><th class="num">Points</th><th class="num">P&amp;L · INR</th></tr></thead><tbody id="bz-report-body"></tbody></table></div>
      </article>
      <p class="disclaimer">For research and planning only. One lot per entry, gross before charges; one entry per CALL/PUT per session.</p>
    </section>`;

  const rules = `
    <section class="view" id="view-buy-rules">
      ${buyHeading("sliders", BUY_EYEBROW, "Strategy rules", "Timing and calculation rules used only by this strategy.")}
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon blue">${buyIcon("calendar")}</span><div><h2>Session cutoff</h2><p>Choose when a generated session changes from today to the next trading day.</p></div></div></div>
        <form id="bz-cutoff-form" class="cutoff-form">
          <label for="bz-cutoff-time">Daily cutoff time <span>IST</span></label>
          <div class="cutoff-controls">
            <input id="bz-cutoff-time" name="session_cutoff_time" type="time" required>
            <button class="primary-button" type="submit">Save session settings</button>
          </div>
          <p class="form-help">Choose 03:00 AM through 02:00 AM the following day (IST). Before the cutoff the session date is today; at or after it, the next trading day uses the latest completed market data. Sessions are never created for NSE holidays or weekends.</p>
          <label class="switch-row"><input type="checkbox" id="bz-auto-generate" name="auto_generate_session"><span class="switch"></span><span><strong>Generate the session automatically</strong><small>Once the cutoff passes. If the app was off or offline then, it generates as soon as it is running and Dhan is connected.</small></span></label>
          <label class="switch-row"><input type="checkbox" id="bz-auto-save" name="auto_save_session"><span class="switch"></span><span><strong>Save the generated session automatically</strong><small>Off: the preview waits for you to choose Confirm &amp; save in Overview.</small></span></label>
        </form>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon mint">${buyIcon("history")}</span><div><h2>Start times</h2><p>When entries are taken and when the gap check runs. All times are IST.</p></div></div></div>
        <form id="bz-start-form" class="cutoff-form">
          <label for="bz-entry-start">Entry start time <span>backtest · live test · alerts</span></label>
          <div class="cutoff-controls">
            <input id="bz-entry-start" name="entry_start_time" type="time" min="09:15" max="15:29" required>
          </div>
          <label for="bz-gap-time">First-15-minute gap regeneration <span>fresh entries only</span></label>
          <div class="cutoff-controls">
            <input id="bz-gap-time" name="gap_regeneration_time" type="time" min="09:30" max="15:29" required>
            <button class="primary-button" type="submit">Save start times</button>
          </div>
          <p class="form-help">Defaults: entry 09:30, gap regeneration 09:31. The buy order rests at the entry level from the entry start time and fills when price rises through it; if price is already above the level, no entry is assumed until it falls back below and crosses up again. The gap check cannot start before 09:30 because the 09:15–09:30 window must be complete, and a regenerated setup can only fill from 09:30. The daily TSL is recalculated when the session is generated at the cutoff.</p>
        </form>
        <div class="order-automation">
          <label class="switch-row is-locked"><input type="checkbox" disabled><span class="switch"></span><span><strong>Make entry</strong><small>Not available. This strategy never places orders with Dhan; entries are planned, tested and alerted only.</small></span></label>
          <label class="switch-row is-locked"><input type="checkbox" disabled><span class="switch"></span><span><strong>First-15-minute gap regeneration</strong><small>Not available. The gap check itself always runs and drives Holdings, Backtest and Live Test; only the Dhan order call is locked.</small></span></label>
          <label class="switch-row is-locked"><input type="checkbox" disabled><span class="switch"></span><span><strong>Set holding gap-up and gap-down</strong><small>Not available. Holdings gap-up exits and gap-down stops are applied in the paper results only.</small></span></label>
          <label class="switch-row is-locked"><input type="checkbox" disabled><span class="switch"></span><span><strong>Set recalculated maximum (TSL / SL)</strong><small>Not available. The daily TSL is recalculated in the paper results when each session is generated.</small></span></label>
        </div>
        <div class="order-automation">
          <div class="panel-heading compact"><div><div><h2>First-15-minute gap regeneration history</h2><p>Every gap check: the 09:15–09:30 high compared with the ceiling of the entry, and the regenerated setup when it triggered.</p></div></div></div>
          <div class="table-wrap"><table class="holdings-table"><thead><tr><th>Time</th><th>Session</th><th>Side</th><th>Result</th><th>Details</th></tr></thead><tbody id="bz-gap-body"></tbody></table></div>
        </div>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon blue">${buyIcon("target")}</span><div><h2>Calculation rules</h2><p>These values come from the strategy workbook and cannot be edited. Mon/Tue sessions use Next Week; Wed–Fri use Current Week. Percentages apply to the selected option premium, not NIFTY.</p></div></div></div>
        <div id="bz-playbook" class="settings-summary"></div>
        <p class="form-help">For a carried holding, the gap-down stop loss is the 09:15–09:30 option low reduced by the percentage for the contract week selected at entry. A favourable gap-up at or above the target exits at the opening price.</p>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon blue">${buyIcon("target")}</span><div><h2>Trade management</h2><p>How backtests, live tests and the report treat each entry.</p></div></div></div>
        <ul class="rule-list">
          <li>The buy order becomes active at the entry start time. It fills at the entry level when price rises through it, including a gap up from below.</li>
          <li>There is one entry per CALL BUY and per PUT BUY per session. It is carried until its target, stop loss or the contract's expiry (then Expired at the last price).</li>
          <li>When the next session is generated, each open holding's TSL is recalculated from its latest two completed sessions; the active stop becomes the highest of the current stop, MSL and the new TSL.</li>
          <li>Gap up: an open at or above the target exits at the open (Market exit). Gap down: an open below the stop, or a 09:15–09:30 low reaching it, sets the stop to that low less the gap percentage from 09:30. Stops are never executed before 09:30.</li>
          <li>P&amp;L is one lot, gross of fees and taxes. Orders are never sent to Dhan.</li>
        </ul>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon mint">${buyIcon("history")}</span><div><h2>Daily cutoff history</h2><p>When the session was generated and saved, and when open holdings had their TSL recalculated.</p></div></div></div>
        <div class="table-wrap"><table class="holdings-table"><thead><tr><th>Time</th><th>Event</th><th>Session</th><th>Run</th><th>Result</th><th>Details</th></tr></thead><tbody id="bz-events-body"></tbody></table></div>
      </article>
      ${BUY_DISCLAIMER}
    </section>`;

  const docs = `
    <section class="view" id="view-buy-docs">
      ${buyHeading("info", `${BUY_EYEBROW} · REFERENCE`, "Docs", "How the buying session, contract week, levels, entries, exits and P&amp;L are calculated.")}
      <article class="panel docs-intro">
        <strong>Scope and settings</strong>
        <p>This guide describes the app's current paper-simulation flow, not a trading recommendation. Times are IST. A session can have at most one entry per side; a setup does not guarantee an entry. Calculation percentages are fixed and displayed read-only in Strategy rules. The strategy shares Dhan data, the holiday calendar and alerts, but has separate sessions and results. It does not place orders.</p>
        <nav class="docs-toc" aria-label="Buying docs contents">
          <a href="#docs-buy-sessions">Sessions &amp; data</a><a href="#docs-buy-rules">Rules &amp; percentages</a><a href="#docs-buy-example">Worked example</a><a href="#docs-buy-oi">Open interest</a><a href="#docs-buy-gap">Gap-in entry</a><a href="#docs-buy-holdings">Carried holdings</a><a href="#docs-buy-simulation">Simulation &amp; P&amp;L</a><a href="#docs-buy-verify">Where to verify</a>
        </nav>
      </article>
      <article class="panel docs-panel" id="docs-buy-sessions">
        <h2>1. Sessions and input data</h2>
        <ul class="rule-list">
          <li>Before the configured cutoff the scheduled session is for the current trading day; at or after cutoff it is for the next trading day. Weekends and configured holidays are skipped. The default cutoff is 15:45.</li>
          <li>Generate a preview, then confirm and save it, or enable automatic generation and saving. The saved snapshot identifies its session date and data-through date. Historical tests use saved sessions.</li>
          <li>NIFTY's latest two completed trading sessions determine the underlying extremes. The selected option contract's own daily candles for those dates determine its premium extremes. The option chain supplies the contract and OI. When a daily candle is missing, the app may aggregate that date's one-minute candles.</li>
          <li>Expiry is the selected week's Tuesday, moved to the previous working day for a holiday. If the expected expiry is not listed, a nearby earlier listed expiry is used where available; otherwise generation reports an error.</li>
        </ul>
      </article>
      <article class="panel docs-panel" id="docs-buy-rules">
        <h2>The five rules</h2>
        <div class="table-wrap docs-table-wrap"><table class="docs-table"><thead><tr><th>Rule</th><th>CALL BUY</th><th>PUT BUY</th></tr></thead><tbody>
          <tr><td>1 · 2-day extreme of NIFTY</td><td><code>2DHH</code> = higher of the last two sessions' highs</td><td><code>2DLL</code> = lower of the last two sessions' lows</td></tr>
          <tr><td>2 · buffer</td><td><code>2DHH × (1 + 0.15%)</code></td><td><code>2DLL × (1 − 0.15%)</code></td></tr>
          <tr><td>3 · strike</td><td>Round <strong>up</strong> to a multiple of 50</td><td>Round <strong>down</strong> to a multiple of 50</td></tr>
          <tr><td>4 · contract</td><td colspan="2">Weekly contracts expire on Tuesday (the previous working day on a holiday). The weekday of the session picks the week: see below.</td></tr>
          <tr><td>5 · levels</td><td colspan="2">Computed on the chosen contract's own premium over the same two sessions: <code>2DHH</code> and <code>2DLL</code> of the option's daily high and low.</td></tr>
        </tbody></table></div>
        <h3 class="docs-subheading">Contract week and percentages</h3>
        <div class="table-wrap docs-table-wrap"><table class="docs-table"><thead><tr><th>Session day</th><th>Contract</th><th>Entry</th><th>Target</th><th>MSL</th><th>TSL</th><th>Holdings gap-down stop loss</th></tr></thead><tbody>
          <tr><td>Monday, Tuesday</td><td>Next Week</td><td>2DHH + 7%</td><td>Entry + 45%</td><td>Entry − 45%</td><td>2DLL − 7%</td><td>Window low − 7%</td></tr>
          <tr><td>Wednesday, Thursday, Friday</td><td>Current Week</td><td>2DHH + 10%</td><td>Entry + 60%</td><td>Entry − 60%</td><td>2DLL − 10%</td><td>Window low − 10%</td></tr>
        </tbody></table></div>
        <p>The percentages come from the workbook and are fixed; Strategy rules shows them read-only. Its <strong>Holdings gap-down stop loss</strong> rows show the percentage deducted from the option's opening-window low for each contract week; <strong>Holdings gap-up target</strong> is a market exit at or above target. <code>Stop loss = max(MSL, TSL)</code>: the workbook labels this "MIN(MSL, TSL)" but its formula takes the higher price, which for a bought option is the smaller loss.</p>
      </article>
      <article class="panel docs-panel" id="docs-buy-example">
        <h2>Worked example (from the workbook)</h2>
        <p>Session Thursday 10 Dec 2026, generated after the cutoff on 9 Dec. NIFTY highs 26,041.85 and 26,142.05; lows 25,840.20 and 25,873.25.</p>
        <ol>
          <li><code>2DHH = 26,142.05</code>, <code>2DLL = 25,840.20</code>.</li>
          <li>Buffered: <code>26,142.05 × 1.0015 = 26,181.26</code> and <code>25,840.20 × 0.9985 = 25,801.44</code>.</li>
          <li>Strikes: CALL BUY <strong>26,200</strong> (up), PUT BUY <strong>25,800</strong> (down).</li>
          <li>Thursday uses the Current Week contract, expiring Tuesday 15 Dec: <code>NIFTY 15 DEC 26200 CE</code> and <code>NIFTY 15 DEC 25800 PE</code>.</li>
          <li>CALL premium 2DHH 212.80 and 2DLL 74.00: entry <code>212.80 × 1.10 = 234.08</code>, target <code>374.53</code>, MSL <code>93.63</code>, TSL <code>74.00 × 0.90 = 66.60</code>, stop loss <code>93.63</code>.</li>
        </ol>
      </article>
      <article class="panel docs-panel" id="docs-buy-oi">
        <h2>Open interest</h2>
        <p>A normal setup requires open interest of at least <strong>32,500</strong>: 32,500 passes; 32,499 or missing OI disables that side. The app does not search for an alternative normal strike. <strong>Important limitation:</strong> gap regeneration currently does not filter replacement contracts on OI, even though the OI is displayed. Do not assume the normal OI filter applies to a gap setup.</p>
      </article>
      <article class="panel docs-panel" id="docs-buy-gap">
        <h2>First-15-minute gap-in regeneration</h2>
        <p>Each ready side is checked independently at the configured time (default 09:31, never before 09:30), using the 09:15–09:29 candles. The normal setup remains visible for comparison.</p>
        <ul class="rule-list">
          <li><strong>Trigger:</strong> the original contract's 09:15–09:30 <strong>high</strong> is above <code>ceil(entry)</code>, so the breakout already happened before entries open. The normal setup is then replaced for that side.</li>
          <li><strong>Strike:</strong> from NIFTY's own 09:15–09:30 high and low: CALL BUY = high × (1 + 0.15%) rounded up to 50; PUT BUY = low × (1 − 0.15%) rounded down to 50, in the same expiry week.</li>
          <li><strong>Levels:</strong> entry = the new contract's 15-minute <strong>high</strong> + the week's entry %; target and MSL use the normal percentages; TSL is always the new contract's own two-day premium low (2DLL) less the week's TSL %; stop loss = max(MSL, TSL).</li>
          <li>A regenerated setup can only fill from 09:30. If the trigger fires but no replacement contract or complete data exists, that side is disabled for Holdings and tests rather than falling back to the normal entry.</li>
          <li><strong>Boundary example:</strong> normal entry 234.08 has ceiling 235. Window high 235 does not trigger; 235.01 does. If the replacement high is 240 and its own two-day low is 80 on a current-week session, entry = 264, target = 422.40, MSL = 105.60, TSL = 72 and stop = 105.60.</li>
          <li><strong>Data caveat:</strong> the current window completeness check verifies that a 09:29 candle exists, not that every minute is present. Historical unresolved checks can also fall back to normal evaluation. Review missing data and gap status before relying on replay results.</li>
        </ul>
      </article>
      <article class="panel docs-panel" id="docs-buy-holdings">
        <h2>Carried holdings: daily TSL and gap rules</h2>
        <ul class="rule-list">
          <li><strong>Carry:</strong> an entered position is held through later sessions until its target, stop loss or the contract's expiry session, where it is closed at the last price as <em>Expired</em>.</li>
          <li><strong>Daily TSL (at session generation):</strong> the new TSL is the lowest low of the contract over its latest two completed sessions less the TSL % of the week it was entered in. The active stop becomes <code>max(active stop, MSL, new TSL)</code>, so it only rises.</li>
          <li><strong>Gap up (favourable):</strong> if a later session opens at or above the target, exit at the open and label it <em>Market exit</em>.</li>
          <li><strong>Gap down (adverse):</strong> if the session opens below the active stop, or the 09:15–09:30 <strong>low</strong> reaches it, the stop becomes <code>round(window low × (1 − gap %), 2)</code> from 09:30 (gap % is 10% for current-week and 7% for next-week contracts). A later daily TSL update can tighten it again.</li>
          <li>A stop loss is never executed on the 09:15–09:30 candles; a target can execute at any time.</li>
          <li><strong>Examples:</strong> an active stop of 100 and later two-day low of 130 gives current-week TSL 117 and tightens the stop to 117. If the next opening window then has low 90, the gap-down stop is 81; this special adjustment can widen the stop. With next-week rules the same low gives 83.70. If target is 374.53 and the next open is 390, the market exit is 390.</li>
          <li>When the opening window reaches both the stop and target, the simulator checks the target during the window; after 09:30 a candle touching both exits at the stop first. Opening-window processing uses available candles, so incomplete data should be reviewed.</li>
        </ul>
      </article>
      <article class="panel docs-panel" id="docs-buy-simulation">
        <h2>Entries, exits, Backtest and P&amp;L</h2>
        <ul class="rule-list">
          <li>The session is generated after the cutoff for the next trading day and must be saved (manually, or automatically if enabled) to be tracked, backtested and reported.</li>
          <li>The buy order is active from the entry start time (default 09:30) and fills at the planned entry when a candle opens below and reaches it, or opens at/above it after a prior close below. Price already above the entry alone is not a fill. A candle crossing mid-candle is not tested for an exit; later candles are, stop loss first after 09:30.</li>
          <li>One entry per side per session. P&amp;L per entry is <code>(exit − entry) × lot size</code> for one lot, before fees and taxes. Lot sizes come from Dhan's instrument master and are saved with the session.</li>
          <li>Backtests require a complete 09:15-15:29 one-minute candle set for the entry session and report anything else as a data gap. Holdings, Live test and the report use whatever candles Dhan returned.</li>
          <li>Entries, gap checks and desktop alerts are processed about once a minute while the app runs.</li>
          <li><strong>Example:</strong> buy at 234.08 and exit at 374.53: +140.45 points. With an illustrative lot of 75, gross P&amp;L is 10,533.75; charges, taxes and slippage are excluded. An open position uses its latest available close as its mark.</li>
        </ul>
      </article>
      <article class="panel docs-panel" id="docs-buy-verify">
        <h2>Where to verify</h2>
        <div class="table-wrap docs-table-wrap"><table class="docs-table"><thead><tr><th>Page</th><th>What to inspect</th></tr></thead><tbody>
          <tr><td>Session history / Overview</td><td>Saved date, contract week, normal levels and each side's gap status.</td></tr>
          <tr><td>Market Data / Option chain</td><td>Underlying and option references, selected strikes, OI and gap ladders.</td></tr>
          <tr><td>Market &amp; Holdings</td><td>Entry, target, active stop, adjustments, open holdings and those completed today; select a holding to inspect its chart.</td></tr>
          <tr><td>Backtest / Live Test</td><td>Replay results, entry and exit, chart and missing-data warnings. Neither tab places orders.</td></tr>
          <tr><td>Market Report</td><td>Saved entries, daily totals, outcome filters and gross one-lot P&amp;L; exports follow the selected filter.</td></tr>
          <tr><td>Strategy rules</td><td>Read-only percentages, configurable times and daily generation / gap histories.</td></tr>
        </tbody></table></div>
      </article>
      ${BUY_DISCLAIMER}
    </section>`;

  return sessions + overview + holdings + market + chain + backtest + report + rules + docs;
}

document.querySelector(".main-area").insertAdjacentHTML("beforeend", buyingPagesMarkup());

/* ───────── Helpers ───────── */

function isBuyingView(view = document.querySelector(".view.active")?.id.replace("view-", "")) {
  return String(view || "").startsWith("buy-");
}

function buySelectedDate() {
  return document.querySelector("#session-date").value || "";
}

function buyOutcome(row) {
  if (row.market_exit && row.outcome !== "open") return ["Market exit", "win"];
  return BUY_OUTCOMES[row.outcome || row.status] || [row.outcome || row.status || "—", "idle"];
}

function buyStopLevel(row) {
  if (!row.stop_adjusted) return `${amount(row.stop)}${stopReasonNote(row, true)}`;
  const last = row.stop_adjustments?.at(-1);
  const detail = last
    ? `${last.reason === "gap_down" ? "Gap down" : "Opening-window low reached the stop"} on ${dateLabel(last.date, SHORT_DATE)}: opened ${amount(last.open)}, 09:15–09:30 low ${amount(last.window_low)}`
    : "Recalculated by the daily TSL update";
  return `<mark class="stop-adjusted" title="${h(`${detail}. Planned stop loss ${amount(row.planned_stop)}`)}">${amount(row.stop)}</mark><small class="sub">was <s>${amount(row.planned_stop)}</s></small>${stopReasonNote(row, true)}`;
}

function buyTone(row) {
  const [, tone] = buyOutcome(row);
  return tone === "idle" ? (row.pnl > 0 ? "win" : row.pnl < 0 ? "loss" : "idle") : tone;
}

function buyChart(name) {
  if (!state.charts[name]) {
    const hosts = {
      buyBacktest: ["#bz-bt-chart", KryllixCharts.TradeChart],
      buyEquity: ["#bz-equity", KryllixCharts.PnlChart],
      buyLive: ["#bz-live-chart", KryllixCharts.TradeChart],
      buyLivePnl: ["#bz-live-pnl", KryllixCharts.PnlChart],
      buyHoldingsCALL: ["#bz-h-call-chart", KryllixCharts.TradeChart],
      buyHoldingsPUT: ["#bz-h-put-chart", KryllixCharts.TradeChart],
    };
    const [selector, ChartClass] = hosts[name];
    state.charts[name] = new ChartClass(document.querySelector(selector));
  }
  return state.charts[name];
}

function buySigned(value) {
  return `${value > 0 ? "+" : ""}${amount(value)}`;
}

function buyPlanLabel(side, plan) {
  return plan?.legs?.[side]?.label || BUY_LABEL[side];
}

/* ───────── Dashboard card (landing page) ───────── */

function buyGapMarkup(side, gap) {
  const title = `${side} gap-in scenario`;
  const row = gap?.[side];
  if (!row) {
    return `<section class="gap-scenario"><strong>${title}</strong><p>The gap check runs after the 09:15–09:30 market window. The normal setup above is shown for reference.</p></section>`;
  }
  const result = row.result || {};
  const window = result.window;
  const details = window
    ? `<p>Original contract 09:15–09:30 high: <strong>${amount(window.high)}</strong>; entry ceiling: <strong>${amount(result.entry_ceiling)}</strong>.</p>`
    : "";
  if (row.status === "pending") {
    return `<section class="gap-scenario"><strong>${title}</strong><p>Waiting for or calculating the 09:15–09:30 window. No gap-adjusted setup is active yet.</p></section>`;
  }
  if (row.status === "failed") {
    return `<section class="gap-scenario is-unavailable"><strong>${title} · unavailable</strong><p>${h(row.error || "The 15-minute data could not be verified.")} The check is retried automatically.</p></section>`;
  }
  if (row.status === "no_normal_setup") {
    return `<section class="gap-scenario"><strong>${title}</strong><p>No normal setup exists for this side, so there is no entry to test for a gap.</p></section>`;
  }
  if (row.status === "not_triggered") {
    return `<section class="gap-scenario"><strong>${title} · not triggered</strong>${details}<p>${h(result.message || "The normal setup remains active.")}</p></section>`;
  }
  if (row.status === "unavailable") {
    return `<section class="gap-scenario is-unavailable"><strong>${title} · triggered, no valid setup</strong>${details}<p>${h(result.message || "This side is disabled for trading and tests.")}</p></section>`;
  }
  const leg = result.leg;
  if (!leg) return "";
  const levels = leg.levels;
  return `<section class="gap-scenario is-active">
    <strong>${title} · active for Holdings and tests</strong>${details}
    <div class="gap-contract">${h(leg.label)}</div>
    <div class="gap-stats">
      <span>15m high <b>${amount(leg.high_15m)}</b></span>
      <span>15m low <b>${amount(leg.low_15m)}</b></span>
      <span>2DLL <b>${amount(leg.low_2d)}</b></span>
      <span>Entry <b>${amount(levels.entry)}</b></span>
      <span>Target <b>${amount(levels.target)}</b></span>
      <span>Stop <b>${amount(levels.stop_loss)}</b></span>
      <span>MSL <b>${amount(levels.main_stop)}</b></span>
      <span>TSL <b>${amount(levels.trailing_stop)}</b></span>
      <span>OI <b>${integer(leg.open_interest)}</b></span>
    </div>
  </section>`;
}

function buySetupMarkup(side, plan, gap) {
  const call = side === "CALL";
  const name = BUY_LABEL[side];
  const top = (note, pill) => `<div class="setup-top"><div class="setup-name"><span class="side-badge ${call ? "call" : "put"}">${call ? "C" : "P"}</span><div><strong>${name}</strong><small>${h(note)}</small></div></div>${pill}</div>`;
  if (!plan) {
    return `${top("Waiting for a session", '<span class="status-pill">No session</span>')}<div class="setup-empty">Generate the session after the cutoff to see the levels.</div>`;
  }
  const leg = plan.legs?.[side];
  if (!leg?.levels) {
    const low = leg?.status === "low_open_interest";
    return `${top(low ? "Open interest below the minimum" : "Setup not ready", `<span class="status-pill${low ? "" : " warn"}">${low ? "No setup" : "Incomplete"}</span>`)}<div class="setup-empty">${h(leg?.note || "The contract could not be resolved.")}</div>`;
  }
  const levels = leg.levels;
  return `${top(`Breakout above the 2-day premium high · ${plan.contract_week_label}`, '<span class="status-pill match">Rule matched</span>')}
    <div class="setup-contract">${h(leg.label)} <span>· ${h(dateLabel(leg.expiry))}</span></div>
    <div class="setup-stats">
      <div><span>Entry</span><strong>${amount(levels.entry)}</strong></div>
      <div class="good"><span>Target</span><strong>${amount(levels.target)}</strong></div>
      <div class="bad"><span>Stop loss</span><strong>${amount(levels.stop_loss)}</strong></div>
      <div title="Main stop loss"><span>MSL</span><strong>${amount(levels.main_stop)}</strong></div>
      <div title="Trailing stop loss"><span>TSL</span><strong>${amount(levels.trailing_stop)}</strong></div>
      <div><span>2-day high</span><strong>${amount(leg.high_2d)}</strong></div>
      <div><span>2-day low</span><strong>${amount(leg.low_2d)}</strong></div>
      <div><span>Open interest</span><strong>${integer(leg.open_interest)}</strong></div>
    </div>${gap ? buyGapMarkup(side, gap) : ""}`;
}

function buyingCardMarkup(strategy, data, status) {
  const plan = data?.session;
  const sessionStatus = data?.session_status;
  const pill = buy.generating
    ? '<span class="status-pill building"><span class="spinner small"></span>Fetching data</span>'
    : sessionStatus === "preview" ? '<span class="status-pill warn">Preview · not saved</span>'
      : sessionStatus === "complete" ? '<span class="status-pill match">Saved session</span>'
        : '<span class="status-pill">No session yet</span>';
  const meta = data
    ? `Session ${dateLabel(plan?.session_date || data.as_of)}${plan?.data_as_of ? ` · Data through ${dateLabel(plan.data_as_of)}` : ""}`
    : "Loading latest data…";
  const refs = plan
    ? [["2DHH", plan.reference.high], ["2DLL", plan.reference.low], ["CALL BUY strike", plan.strikes.CALL], ["PUT BUY strike", plan.strikes.PUT]]
      .map(([label, value]) => `<div><span>${h(label)}</span><strong>${amount(value)}</strong></div>`).join("")
    : "";
  const contract = plan
    ? `<div class="ref-strip gap-ref-strip">${[
      ["Session day", plan.weekday], ["Contract", plan.contract_week_label], ["Expiry", dateLabel(plan.expiry, SHORT_DATE)],
    ].map(([label, value]) => `<div><span>${h(label)}</span><strong>${h(value)}</strong></div>`).join("")}</div>`
    : "";
  const setups = data
    ? `<div class="setup-grid">${BUY_SIDES.map((side) => `<article class="setup-card">${buySetupMarkup(side, plan, data.gap)}</article>`).join("")}</div>`
    : '<div class="setup-grid"><article class="setup-card skeleton"></article><article class="setup-card skeleton"></article></div>';
  return `
    <section class="strategy-panel${buy.generating ? " is-busy" : ""}" data-strategy-card="${h(strategy.id)}">
      <header class="strategy-panel-head">
        <span class="strategy-icon large">${h(strategy.icon)}</span>
        <div class="strategy-title"><h2>${h(strategy.name)}</h2><p>${h(strategy.description)}</p></div>
        <div class="strategy-meta">${pill}<small>${h(meta)}</small></div>
      </header>
      ${refs ? `<div class="ref-strip">${refs}</div>` : ""}
      ${contract}
      <div class="section-label">Potential setups</div>
      ${setupGlossary("buy")}
      ${setups}
      <footer class="strategy-actions">
        <button class="primary-button" type="button" data-view="buy-overview">Open strategy →</button>
        <button class="secondary-button" type="button" data-view="buy-chain">Option chain</button>
        <button class="secondary-button" type="button" data-view="buy-backtest">Backtest / Live Test</button>
        <button class="secondary-button" type="button" data-view="buy-sessions">Session history</button>
      </footer>
    </section>`;
}

async function refreshBuyingHome() {
  if (state.integrationSettings?.buy_enabled === false) return;
  state.buyingHome = await request("/api/buying/dashboard").catch(() => state.buyingHome || null);
}

/* ───────── Navigation ───────── */

function buyingShowView(view) {
  const run = (promise) => promise.catch((error) => notify(error.message, "error"));
  if (view === "buy-chain") run(refreshBuyingChain(false));
  else if (view === "buy-holdings") {
    run(refreshBuyingHoldings());
    refitCharts();
  } else if (view === "buy-report") run(buy.report ? refreshBuyReport() : applyBuyReportRange("30"));
  else if (view === "buy-backtest") {
    run(loadBuyBacktestAvailability());
    if (buy.liveTab) run(refreshBuyLive());
    refitCharts();
  } else if (view === "buy-rules") run(refreshBuyEvents());
  if (["buy-overview", "buy-sessions", "buy-market", "buy-rules"].includes(view) || !buy.dashboard) {
    run(refreshBuyingDashboard());
  }
}

/* ───────── Dashboard: overview, sessions, market data, rules ───────── */

async function refreshBuyingDashboard() {
  const date = buySelectedDate();
  buy.dashboard = await request(`/api/buying/dashboard${date ? `?date=${encodeURIComponent(date)}` : ""}`);
  renderBuyingDashboard();
}

function renderBuyingDashboard() {
  const data = buy.dashboard;
  renderBuyOverview(data);
  renderBuySessions(data);
  renderBuyMarket(data);
  renderBuyRules(data.settings);
  updateBreadcrumb();
  renderSessionCalendar();
}

function buyMetric(label, glyph, value, note, accent = false) {
  return `<article class="metric-card${accent ? " accent-card" : ""}"><div class="metric-label">${h(label)} ${glyph}</div><strong>${value}</strong><small>${h(note)}</small></article>`;
}

function buyGapMarket(data) {
  const rows = Object.values(data.gap || {});
  return rows.map((row) => row.result?.gap_market).find(Boolean) || null;
}

function renderBuyGapReference(data) {
  const reference = buyGapMarket(data);
  const markup = reference
    ? `<div class="reference-row"><span>15-minute NIFTY highest high</span><strong>${amount(reference.nifty_high_15m)}</strong></div>
       <div class="reference-row"><span>15-minute NIFTY lowest low</span><strong>${amount(reference.nifty_low_15m)}</strong></div>
       <div class="reference-row"><span>Buffered gap CALL BUY base</span><strong>${amount(reference.CALL)}</strong></div>
       <div class="reference-row"><span>Buffered gap PUT BUY base</span><strong>${amount(reference.PUT)}</strong></div>`
    : '<div class="setup-empty">The separate gap scenario uses NIFTY data from 09:15–09:30. It appears after a side triggers its gap check.</div>';
  document.querySelectorAll("[data-bz-gap-reference]").forEach((target) => setHtml(target, markup));
}

function renderBuyOverview(data) {
  const plan = data.session;
  const status = data.session_status;
  const today = state.automation?.current_ist?.slice(0, 10) || todayString();
  setText("#bz-snapshot-date", plan
    ? `Session: ${dateLabel(plan.session_date)} · Data through: ${dateLabel(plan.data_as_of)}`
    : `Session: ${dateLabel(data.as_of)}`);
  setText("#bz-status-label", status === "preview" ? "Preview · not saved"
    : status === "complete" ? "Saved session"
      : data.as_of > today ? "Upcoming · no session yet" : "No session for this date");
  setHtml("#bz-metrics", plan
    ? [
      buyMetric("2-day high", buyIcon("trend-up").replace('class="icon"', 'class="icon metric-symbol"'), amount(plan.reference.high), "2DHH · highest high of the last 2 sessions"),
      buyMetric("2-day low", buyIcon("trend-down").replace('class="icon"', 'class="icon metric-symbol"'), amount(plan.reference.low), "2DLL · lowest low of the last 2 sessions"),
      buyMetric("CALL BUY strike", '<span class="metric-symbol">C</span>', amount(plan.strikes.CALL), `Buffered ${amount(plan.buffered.CALL)}, rounded up to ${plan.strike_step}`, true),
      buyMetric("PUT BUY strike", '<span class="metric-symbol">P</span>', amount(plan.strikes.PUT), `Buffered ${amount(plan.buffered.PUT)}, rounded down to ${plan.strike_step}`),
    ].join("")
    : ["2-day high", "2-day low", "CALL BUY strike", "PUT BUY strike"].map((label) => buyMetric(label, "", "—", "Generate the session to calculate")).join(""));
  setHtml("#bz-setups", BUY_SIDES.map((side) => `<article class="setup-card">${buySetupMarkup(side, plan, data.gap)}</article>`).join(""));
  renderBuyGapReference(data);
  setHtml("#bz-expiry-list", (plan?.expiries || []).map((expiry, index) => `
    <div class="expiry-item${expiry === plan.expiry ? " selected" : ""}"><small>WEEK ${String(index + 1).padStart(2, "0")}${expiry === plan.expiry ? ` · ${h(plan.contract_week_label.toUpperCase())}` : ""}</small><strong>${h(dateLabel(expiry, SHORT_DATE))}</strong></div>`).join("")
    || '<p class="empty-state compact">Expiries appear with the session.</p>');
  const warning = document.querySelector("#bz-calendar-warning");
  const closed = Boolean(data.calendar && !data.calendar.is_trading_day);
  warning.hidden = !closed;
  if (closed) {
    setText("#bz-calendar-title", `${dateLabel(data.as_of)} is not a trading day`);
    setText("#bz-calendar-detail", `${data.calendar.reason}. No session can be created for this date.`);
  }
  renderBuyAutomation(data);
}

function renderBuyAutomation(data) {
  const schedule = data.schedule;
  const nextSaved = data.session_history.some((item) => item.session_date === schedule.next_session_date && item.status === "saved");
  const generating = buy.generating || schedule.generating;
  const preview = data.session_status === "preview";
  // Same colours as SELL: green = saved, orange = working or waiting for you, grey = nothing yet.
  const tone = generating || preview ? "waiting" : data.session_status === "complete" ? "ready" : schedule.last_error ? "waiting" : "";
  document.querySelector("#bz-indicator").className = `automation-indicator ${tone}`.trim();
  document.querySelector("#bz-spinner").hidden = !generating;
  document.querySelector("#bz-indicator").hidden = generating;
  setText("#bz-auto-title", generating ? "Fetching data from Dhan…"
    : preview ? `Preview ready for ${dateLabel(data.session.session_date)} · not saved`
      : data.session_status === "complete" ? `Session saved · ${dateLabel(data.session.session_date)}`
        : `Next session: ${dateLabel(schedule.next_session_date)}`);
  setText("#bz-auto-detail", generating ? "Reading NIFTY, the option chain and the contracts' daily candles."
    : schedule.last_error ? `Last automatic attempt failed: ${schedule.last_error}`
      : preview ? "Review the levels, then choose Confirm & save to keep this session."
        : data.session_status === "complete" ? "Saved sessions are tracked in Holdings, Backtest and the Market Report."
          : `Generated after ${schedule.cutoff} IST for ${schedule.weekday} (${CONTRACT_WEEK_LABELS[schedule.contract_week]} contract). Dhan connection is shared across strategies.`);
  const generate = document.querySelector("#bz-generate");
  generate.disabled = generating || nextSaved;
  generate.textContent = preview && data.session.session_date === schedule.next_session_date ? "Regenerate preview" : "Generate preview";
  generate.title = nextSaved ? `The ${dateLabel(schedule.next_session_date)} session is already saved.` : `Prepares the session for ${dateLabel(schedule.next_session_date)}.`;
  document.querySelector("#bz-save").hidden = !preview;
  document.querySelector("#bz-save").disabled = generating;
  document.querySelector("#bz-print").disabled = !data.session;
}

const CONTRACT_WEEK_LABELS = { current: "Current Week", next: "Next Week" };

function renderBuySessions(data) {
  const sessions = data.session_history;
  const references = new Map(data.reference_history.map((item) => [item.session_date, item]));
  setText("#bz-session-count", `${sessions.length} session${sessions.length === 1 ? "" : "s"}`);
  setHtml("#bz-session-history", sessions.length
    ? sessions.map((session) => {
      const ref = references.get(session.session_date);
      return `<tr class="session-row" data-bz-open="${h(session.session_date)}">
        <td><button class="history-open" type="button" data-bz-open="${h(session.session_date)}">${h(dateLabel(session.session_date))}</button></td>
        <td>${h(dateLabel(session.data_as_of))}</td>
        <td>${ref ? `${h(ref.contract_week_label)} · ${h(dateLabel(ref.expiry, SHORT_DATE))}` : "—"}</td>
        <td>${session.status === "preview" ? "Preview · memory only" : "Saved"}</td>
        <td class="history-actions">${session.status === "saved"
    ? `<button class="history-delete" type="button" data-bz-delete="${h(session.session_date)}">Delete</button>` : ""}</td>
      </tr>`;
    }).join("")
    : '<tr><td colspan="5" class="empty-cell">No sessions yet. A preview appears here after Dhan data is fetched.</td></tr>');
}

function renderBuyMarket(data) {
  const plan = data.session;
  setHtml("#bz-reference-levels", plan
    ? `<div class="reference-row"><span>Sessions used</span><strong>${plan.reference.bars.map((bar) => h(dateLabel(bar.date, SHORT_DATE))).join(" · ")}</strong></div>
       <div class="reference-row"><span>2DHH · 2-day highest high</span><strong>${amount(plan.reference.high)}</strong></div>
       <div class="reference-row"><span>2DLL · 2-day lowest low</span><strong>${amount(plan.reference.low)}</strong></div>
       <div class="reference-row"><span>CALL BUY buffered (+${h(plan.buffer_pct)}%)</span><strong>${amount(plan.buffered.CALL)}</strong></div>
       <div class="reference-row"><span>PUT BUY buffered (−${h(plan.buffer_pct)}%)</span><strong>${amount(plan.buffered.PUT)}</strong></div>
       <div class="reference-row"><span>Strikes (${h(plan.strike_step)}-point steps)</span><strong>${amount(plan.strikes.CALL)} CE · ${amount(plan.strikes.PUT)} PE</strong></div>`
    : '<div class="setup-empty">No session exists for this date. Generate it from Overview.</div>');
  setHtml("#bz-premium-levels", plan
    ? BUY_SIDES.map((side) => {
      const leg = plan.legs[side];
      return `<div class="reference-row"><span>${h(BUY_LABEL[side])} · ${h(leg.label)}</span><strong>${leg.high_2d == null ? h(leg.note || "—") : `${amount(leg.high_2d)} high · ${amount(leg.low_2d)} low`}</strong></div>`;
    }).join("") + `<div class="reference-row"><span>Contract week</span><strong>${h(plan.weekday)} → ${h(plan.contract_week_label)} · ${h(dateLabel(plan.expiry))}</strong></div>`
    : '<div class="setup-empty">Contract references appear with the session.</div>');
  renderBuyGapReference(data);
  const history = data.reference_history;
  setText("#bz-reference-count", `${history.length} session${history.length === 1 ? "" : "s"}`);
  setHtml("#bz-reference-history", history.length
    ? history.map((item) => `<tr><td>${h(dateLabel(item.session_date))}</td><td class="num">${amount(item.high)}</td><td class="num">${amount(item.low)}</td>
        <td class="num">${amount(item.call_strike)}</td><td class="num">${amount(item.put_strike)}</td><td>${h(item.contract_week_label)}</td><td>${h(dateLabel(item.expiry))}</td></tr>`).join("")
    : '<tr><td colspan="7" class="empty-cell">No sessions yet.</td></tr>');
}

function renderBuyRules(settings) {
  const form = (id) => document.querySelector(id);
  if (document.activeElement?.form?.id !== "bz-cutoff-form") {
    form("#bz-cutoff-time").value = settings.session_cutoff_time;
    form("#bz-auto-generate").checked = settings.auto_generate_session;
    form("#bz-auto-save").checked = settings.auto_save_session;
    form("#bz-auto-save").disabled = !settings.auto_generate_session;
  }
  if (document.activeElement?.form?.id !== "bz-start-form") {
    form("#bz-entry-start").value = settings.entry_start_time;
    form("#bz-gap-time").value = settings.gap_regeneration_time;
  }
  setHtml("#bz-playbook", [
    ["Underlying", "NIFTY"],
    ["Reference buffer", `${settings.buffer_pct}%`],
    ["Strike interval", `${amount(settings.strike_step)} points`],
    ["Minimum open interest", integer(settings.min_open_interest)],
    ["Entry increase · Current Week", `${settings.current_entry_pct}% of option 2DHH`],
    ["Entry increase · Next Week", `${settings.next_entry_pct}% of option 2DHH`],
    ["Target increase · Current Week", `${settings.current_target_pct}% of entry`],
    ["Target increase · Next Week", `${settings.next_target_pct}% of entry`],
    ["Main stop reduction · Current Week", `${settings.current_msl_pct}% of entry`],
    ["Main stop reduction · Next Week", `${settings.next_msl_pct}% of entry`],
    ["Trailing stop reduction · Current Week", `${settings.current_tsl_pct}% of option 2DLL`],
    ["Trailing stop reduction · Next Week", `${settings.next_tsl_pct}% of option 2DLL`],
    ["Holdings gap-down stop loss · Current Week", `${settings.current_gap_pct}% below window low`],
    ["Holdings gap-down stop loss · Next Week", `${settings.next_gap_pct}% below window low`],
    ["Initial stop loss", "max(MSL, TSL)"],
    ["Holdings gap-up target", "Market exit at or above target"],
  ].map(([label, value]) => `<div><span>${h(label)}</span><strong>${h(value)}</strong></div>`).join(""));
}

async function refreshBuyEvents() {
  const { events, gap_history: gap } = await request("/api/buying/events");
  buy.events = events;
  const actions = {
    session_saved: "Session saved", session_generated: "Session generated",
    holdings_recalculated: "Holdings TSL recalculated",
  };
  const outcomes = { success: ["win", "Successful"], failed: ["loss", "Failed"], skipped: ["idle", "Skipped"] };
  setHtml("#bz-events-body", events.length
    ? events.map((event) => `<tr><td>${h(stampLabel(event.created_at))}</td>
        <td>${h(actions[event.action] || event.action)}</td>
        <td>${h(event.session_date ? dateLabel(event.session_date, SHORT_DATE) : "—")}</td>
        <td>${h(event.trigger === "automatic" ? "Automatic" : "Manual")}</td>
        <td><i class="tone ${(outcomes[event.outcome] || ["idle"])[0]}">${h((outcomes[event.outcome] || ["", event.outcome])[1])}</i></td>
        <td>${h(event.message)}</td></tr>`).join("")
    : '<tr><td colspan="6" class="empty-cell">Nothing has run yet.</td></tr>');
  const statuses = {
    not_triggered: ["idle", "Not triggered"], triggered: ["win", "Triggered"], unavailable: ["loss", "Triggered · no setup"],
    failed: ["loss", "Failed"], no_normal_setup: ["idle", "No normal setup"],
  };
  setHtml("#bz-gap-body", gap.length
    ? gap.map((row) => `<tr><td>${h(stampLabel(row.updated_at))}</td><td>${h(dateLabel(row.session_date, SHORT_DATE))}</td>
        <td>${legPill(row.option_type)}</td>
        <td><i class="tone ${(statuses[row.status] || ["idle"])[0]}">${h((statuses[row.status] || ["", row.status])[1])}</i></td>
        <td>${h(row.message)}</td></tr>`).join("")
    : '<tr><td colspan="5" class="empty-cell">No gap check has run yet.</td></tr>');
}

/* ───────── Option chain ───────── */

async function refreshBuyingChain(live) {
  const date = buySelectedDate();
  const query = new URLSearchParams();
  if (date) query.set("date", date);
  if (live) query.set("live", "1");
  const button = document.querySelector("#bz-chain-refresh");
  button.disabled = true;
  try {
    buy.chain = await request(`/api/buying/chain?${query}`);
    renderBuyChain();
  } catch (error) {
    buy.chain = null;
    renderBuyChain(error.message);
    if (live) throw error;
  } finally {
    button.disabled = false;
  }
}

function renderBuyChain(problem = "") {
  const data = buy.chain;
  setText("#bz-chain-title", data ? `Strike ladders · expiry ${dateLabel(data.expiry)}` : "Strike ladders");
  setText("#bz-chain-source", data ? `${data.source === "live" ? "Live from Dhan" : "Saved with the session"} · ${stampLabel(data.as_of)} IST` : "");
  for (const side of BUY_SIDES) {
    const rows = data?.ladders?.[side] || [];
    setHtml(`#bz-chain-${side.toLowerCase()}`, rows.length
      ? `<div class="table-wrap"><table class="chain-table"><thead><tr><th>Strike</th><th>${side === "CALL" ? "CE" : "PE"} LTP</th><th>Open interest</th><th>Volume</th><th>IV</th></tr></thead><tbody>${rows.map((row) => {
        const missing = row.security_id == null;
        const cell = row.selected ? "selected-cell" : missing ? "muted-cell" : "";
        return `<tr><td class="${cell}"><strong>${amount(row.strike)}</strong>${row.selected ? '<br><span class="match-tag selected-tag">SELECTED</span>' : ""}</td>
          <td class="${cell}">${missing ? "—" : amount(row.last_price)}</td><td class="${cell}">${missing ? "—" : integer(row.open_interest)}</td>
          <td class="${cell}">${missing ? "—" : integer(row.volume)}</td><td class="${cell}">${missing || row.iv == null ? "—" : amount(row.iv)}</td></tr>`;
      }).join("")}</tbody></table></div>`
      : `<div class="setup-empty">${h(problem || "No session exists for this date. Generate it from Overview.")}</div>`);
    const gapRows = data?.gap_ladders?.[side] || [];
    setHtml(`#bz-gap-chain-${side.toLowerCase()}`, gapRows.length
      ? `<h3 class="docs-subheading">Gap-regenerated option chain · 15-minute data</h3><div class="table-wrap"><table class="chain-table"><thead><tr><th>Strike</th><th>LTP</th><th>Open interest</th></tr></thead><tbody>${gapRows.map((row) => {
        const cell = row.selected ? "selected-cell" : row.security_id == null ? "muted-cell" : "";
        return `<tr><td class="${cell}"><strong>${amount(row.strike)}</strong>${row.selected ? '<br><span class="match-tag selected-tag">GAP SELECTED</span>' : ""}</td><td class="${cell}">${row.security_id == null ? "—" : amount(row.last_price)}</td><td class="${cell}">${row.security_id == null ? "—" : integer(row.open_interest)}</td></tr>`;
      }).join("")}</tbody></table></div>`
      : '<p class="gap-chain-note">The separate 15-minute option chain appears if this side triggers its gap check.</p>');
  }
  const quotes = BUY_SIDES.flatMap((side) => (data?.ladders?.[side] || [])
    .filter((row) => row.security_id != null).map((row) => ({ ...row, side })));
  setText("#bz-quote-count", `${quotes.length} quote${quotes.length === 1 ? "" : "s"}`);
  setHtml("#bz-quotes-table", quotes.length
    ? quotes.map((row) => `<tr><td>${h(dateLabel(data.expiry))}</td><td>${h(row.side)}</td><td class="num">${amount(row.strike)}</td>
        <td class="num">${amount(row.last_price)}</td><td class="num">${integer(row.open_interest)}</td><td class="num">${integer(row.volume)}</td>
        <td>${data.source === "live" ? "Live" : "Session"}</td></tr>`).join("")
    : '<tr><td colspan="7" class="empty-cell">No Dhan option quotes imported yet.</td></tr>');
}

/* ───────── Market & Holdings ───────── */

function buyChips(items) {
  return items.map(([label, value, raw]) => `<div class="chip"><span>${h(label)}</span><strong>${raw ? value : h(value)}</strong></div>`).join("");
}

function renderBuyLegChart(side, data) {
  const key = side.toLowerCase();
  const trade = data?.legs?.find((leg) => leg.option_type === side);
  const reason = !data?.has_session
    ? "No session yet. Generate or save one from Overview."
    : `No ready ${BUY_LABEL[side]} setup for ${dateLabel(data.session_date)}.`;
  if (!trade) {
    setText(`#bz-h-${key}-title`, BUY_LABEL[side]);
    setText(`#bz-h-${key}-subtitle`, reason);
    setText(`#bz-h-${key}-status`, "No setup");
    document.querySelector(`#bz-h-${key}-status`).className = "outcome-badge idle";
    document.querySelector(`#bz-h-${key}-details`).replaceChildren();
    if (chartsAvailable()) buyChart(`buyHoldings${side}`).setTrade([], null, { title: "", emptyMessage: reason });
    return;
  }
  const status = trade.status === "waiting" ? ["Waiting for entry", "idle"]
    : trade.status === "not_entered" ? ["Entry not reached", "idle"]
      : trade.status === "missing_data" ? ["Data gap", "gap"]
        : trade.status === "open" ? ["Open", "open"]
          : [tradeOutcome(trade), outcomeTone(trade)];
  const live = data.market_open && data.session_date === data.today;
  const span = new Set((data.candles?.[side] || []).map((candle) => candle.time.slice(0, 10))).size;
  setText(`#bz-h-${key}-title`, trade.label);
  setText(`#bz-h-${key}-subtitle`, `Session ${dateLabel(data.session_date)}${live ? " · live" : ""}${trade.gap_generated ? " · gap-regenerated" : ""} · 1-minute candles${span > 1 ? ` across ${span} days` : ""}${live ? ", refreshed every 30 seconds" : ""}`);
  setText(`#bz-h-${key}-status`, status[0]);
  document.querySelector(`#bz-h-${key}-status`).className = `outcome-badge ${status[1]}`;
  const taken = entriesOf(trade)[0];
  const adjusted = trade.stop_adjustments?.length;
  setHtml(`#bz-h-${key}-details`, buyChips([
    ["Entry", amount(trade.entry)], ["Target", amount(trade.target)],
    ["Stop loss", (adjusted ? `<mark class="stop-adjusted">${h(amount(trade.stop))}</mark> <small>was <s>${h(amount(trade.planned_stop))}</s></small>` : amount(trade.stop)) + stopReasonNote(trade, true), Boolean(adjusted)],
    ["Entry taken", taken ? stampLabel(taken.entry_time) : "—"],
    ...(taken?.status === "closed" ? [["Closed", `${taken.exit_reason} ${amount(taken.exit_price)} · ${stampLabel(taken.exit_time)}`]] : []),
    [live ? "Live price" : "Last close", amount(trade.last_price)],
    ["Points", buySigned(trade.pnl_points)],
    ["Gross P&L", `<b class="${pnlClass(trade.pnl)}">${money(trade.pnl)}</b>`, true],
  ]));
  if (chartsAvailable()) {
    buyChart(`buyHoldings${side}`).setTrade(data.candles?.[side] || [], trade, {
      key: `buy-holdings|${data.session_date}|${side}`,
      title: trade.label,
      emptyMessage: data.session_date === data.today && (data.generated_at || "").slice(11, 16) < "09:15"
        ? "The market opens at 09:15 IST. The chart fills in from the first 1-minute candle."
        : "No 1-minute candles are available for this contract yet.",
    });
  }
}

function buyHoldingRow(row) {
  const open = row.outcome === "open";
  const [typeLabel] = buyOutcome(row);
  const chosen = buy.holdingsSelected;
  const isChosen = chosen?.session_date === row.session_date && chosen.option_type === row.option_type;
  return `<tr class="holding-row${isChosen ? " selected" : ""}" tabindex="0" data-bz-holding="${h(row.session_date)}" data-bz-side="${h(row.option_type)}" title="Show this session in the charts">
    <td>${h(dateLabel(row.session_date, SHORT_DATE))}</td><td>${legPill(row.option_type)}</td><td>${h(contractLabel(row))}</td>
    <td class="num">${amount(row.entry_price)}<small class="sub">${h(stampLabel(row.entry_time))}</small></td>
    <td class="num">${amount(row.target)}</td><td class="num">${buyStopLevel(row)}</td><td class="num">${amount(row.main_stop)}</td><td class="num">${amount(row.trailing_stop)}</td>
    <td><i class="tone ${buyTone(row)}">${h(typeLabel)}</i>${open ? "" : `<small class="sub">${h(stampLabel(row.exit_time))}</small>`}</td>
    <td class="num">${open ? `${amount(row.last_price)} <small>mark</small>` : amount(row.exit_price)}</td>
    <td class="num ${pnlClass(row.pnl_points)}">${buySigned(row.pnl_points)}</td><td class="num ${pnlClass(row.pnl)}">${money(row.pnl)}</td>
  </tr>`;
}

function renderBuyHoldingsTable() {
  const data = buy.holdings;
  if (!data) return;
  const rows = data.holdings.filter((row) => buy.holdingsFilter === "all" || row.outcome === buy.holdingsFilter);
  document.querySelectorAll("[data-bz-holdings-filter]").forEach((button) =>
    button.classList.toggle("active", button.dataset.bzHoldingsFilter === buy.holdingsFilter));
  setText("#bz-h-count", `${rows.length} entr${rows.length === 1 ? "y" : "ies"}`);
  const points = rows.reduce((sum, row) => sum + row.pnl_points, 0);
  const pnl = rows.reduce((sum, row) => sum + row.pnl, 0);
  setHtml("#bz-h-body", rows.length
    ? rows.map(buyHoldingRow).join("") + `<tr class="total"><td colspan="10">Total · ${rows.length} entr${rows.length === 1 ? "y" : "ies"}</td>
        <td class="num ${pnlClass(points)}">${buySigned(points)}</td><td class="num ${pnlClass(pnl)}">${money(pnl)}</td></tr>`
    : `<tr><td colspan="12"><p class="empty-state compact">${data.has_session ? "No open holdings, and none completed today." : "No saved or previewed session for today yet."}</p></td></tr>`);
}

function renderBuyHoldings(holdings, live) {
  buy.holdings = holdings;
  buy.live = live;
  const isLive = holdings.market_open && live.session_date === holdings.today;
  document.querySelector("#bz-h-state").className = `live-state ${isLive ? "running" : ""}`;
  setText("#bz-h-status", isLive ? `Live · ${clockTime(holdings.generated_at)} IST` : "Market closed");
  const warning = document.querySelector("#bz-h-warning");
  warning.hidden = !live.warnings?.length;
  warning.textContent = live.warnings?.length ? `Some data could not load: ${[...new Set(live.warnings)].join("; ")}` : "";
  const s = holdings.summary;
  setHtml("#bz-h-metrics", [
    kpi("Open holdings", integer(s.open), `Marked to the latest price · ${money(s.open_pnl)}`),
    kpi("Taken today", integer(s.taken_today), "One entry per CALL / PUT"),
    kpi("Closed today", integer(s.closed), `${s.targets} target · ${s.stop_losses} stop loss · ${s.expired} expired`),
    kpi("Realised P&L", money(s.realized_pnl), "Closed today, one lot each", pnlClass(s.realized_pnl)),
    kpi("Total P&L", money(s.total_pnl), `${buySigned(s.total_points)} points · gross before costs`, pnlClass(s.total_pnl)),
  ].join(""));
  const chosen = buy.holdingsSelected;
  document.querySelector("#bz-h-selection").hidden = !chosen;
  if (chosen) setText("#bz-h-selection-text", `Showing the ${dateLabel(chosen.session_date)} session (selected ${chosen.option_type} entry). Both charts follow that session.`);
  BUY_SIDES.forEach((side) => renderBuyLegChart(side, live));
  renderBuyHoldingsTable();
}

async function refreshBuyingHoldings(quiet = false) {
  if (buy.holdingsLoading) return;
  buy.holdingsLoading = true;
  const button = document.querySelector("#bz-h-refresh");
  button.disabled = true;
  try {
    const chosen = buy.holdingsSelected;
    const [holdings, live] = await Promise.all([
      request("/api/buying/holdings"),
      request(`/api/buying/live${chosen ? `?date=${encodeURIComponent(chosen.session_date)}` : ""}`),
    ]);
    renderBuyHoldings(holdings, live);
  } catch (error) {
    setText("#bz-h-status", "Unavailable");
    if (!quiet) notify(error.message, "error");
  } finally {
    buy.holdingsLoading = false;
    button.disabled = false;
  }
}

function buySelectHolding(sessionDate, side) {
  buy.holdingsSelected = { session_date: sessionDate, option_type: side };
  document.querySelector(".holdings-charts").scrollIntoView({ behavior: "smooth", block: "start" });
  refreshBuyingHoldings();
}

/* ───────── Backtest ───────── */

function buyTradeKey(run, trade) {
  return `${run.run_id}|${trade.session_date}|${trade.option_type}`;
}

function renderBuyBacktest(run) {
  buy.backtest = run;
  const running = run.status === "running";
  document.querySelector("#bz-bt-progress-bar").hidden = !running;
  document.querySelector("#bz-bt-progress-fill").style.width =
    `${run.total ? Math.min(100, Math.round((run.progress / run.total) * 100)) : 5}%`;
  setText("#bz-bt-progress", running
    ? `Loading Dhan candles for saved buying setups: ${run.progress} of ${run.total}.`
    : run.status === "failed" ? run.error_message
      : `Backtest ${run.status} · ${dateLabel(run.from_date)} – ${dateLabel(run.to_date)}${run.result?.summary?.entry_start_time ? ` · entries from ${run.result.summary.entry_start_time} IST` : ""}.`);
  const runButton = document.querySelector("#bz-run-backtest");
  runButton.disabled = running;
  runButton.textContent = running ? "Running…" : "▶ Run backtest";
  if (run.status !== "complete" || !run.result?.summary) return;
  const { summary, equity_curve: curve, trades } = run.result;
  const total = summary.entries ?? 0;
  setHtml("#bz-bt-metrics", [
    kpi("Net P&L", money(summary.gross_pnl), summary.lot_basis, pnlClass(summary.gross_pnl)),
    kpi("Win rate", `${total ? ((summary.wins / total) * 100).toFixed(1) : "0.0"}%`, `${summary.wins} win${summary.wins === 1 ? "" : "s"} · ${summary.losses} loss${summary.losses === 1 ? "" : "es"}`),
    kpi("Entries", integer(total), `${integer(summary.missing_data)} data gaps · ${integer(summary.not_entered)} not entered`),
    kpi("Avg win / loss", summary.avg_win != null ? `${money(summary.avg_win)} / ${money(summary.avg_loss)}` : "—", summary.profit_factor != null ? `Profit factor ${summary.profit_factor}` : "Per entry, 1 lot"),
    kpi("Max drawdown", money(summary.max_drawdown), "Peak-to-trough, gross", "negative-pnl"),
  ].join(""));
  if (chartsAvailable()) {
    buyChart("buyEquity").setPoints(curve.map((point) => ({ time: point.date, value: Number(point.equity) })), "No P&L data is available yet.");
  }
  document.querySelector("#bz-bt-export").disabled = !trades.length;
  renderBuyTradeList();
  if (!trades.length) return;
  const selected = trades.find((trade) => buyTradeKey(run, trade) === buy.tradeKey) || trades[0];
  loadBuyBacktestTrade(run, selected);
}

function renderBuyTradeList() {
  const run = buy.backtest;
  const trades = run?.result?.trades || [];
  const filter = buy.tradeFilter;
  const rows = trades.map((trade, index) => ({ trade, index })).filter(({ trade }) =>
    filter === "all" || (filter === "CALL" || filter === "PUT" ? trade.option_type === filter : false)
    || (filter === "win" && trade.pnl > 0) || (filter === "loss" && trade.pnl < 0));
  setText("#bz-bt-count", `${rows.length}${rows.length === trades.length ? "" : ` of ${trades.length}`} trade${trades.length === 1 ? "" : "s"}`);
  document.querySelectorAll("[data-bz-filter]").forEach((button) =>
    button.classList.toggle("active", button.dataset.bzFilter === filter));
  setHtml("#bz-bt-trades", rows.length
    ? rows.map(({ trade, index }) => `
      <button type="button" class="trade-row${buyTradeKey(run, trade) === buy.tradeKey ? " selected" : ""}" data-bz-trade="${index}">
        ${legPill(trade.option_type)}
        <span class="trade-main"><strong>${h(amount(trade.strike))} · ${h(dateLabel(trade.expiry, SHORT_DATE))}</strong><small>${h(dateLabel(trade.session_date, SHORT_DATE))} · <i class="tone ${outcomeTone(trade)}">${h(tradeOutcome(trade))}</i></small></span>
        <span class="trade-pnl ${pnlClass(trade.pnl)}">${trade.pnl == null ? "—" : h(money(trade.pnl))}<small>${trade.pnl_points == null ? "" : `${buySigned(trade.pnl_points)} pts`}</small></span>
      </button>`).join("")
    : `<p class="empty-state">${trades.length ? "No trades match this filter." : "No results yet."}</p>`);
}

async function loadBuyBacktestTrade(run, trade) {
  const key = buyTradeKey(run, trade);
  buy.tradeKey = key;
  renderBuyTradeList();
  setText("#bz-bt-title", trade.label);
  setText("#bz-bt-subtitle", `Session ${dateLabel(trade.session_date)} · saved contract · 1-minute candles${trade.status === "missing_data" && trade.exit_reason ? ` · ${trade.exit_reason}` : ""}`);
  const badge = document.querySelector("#bz-bt-status");
  badge.textContent = tradeOutcome(trade);
  badge.className = `outcome-badge ${outcomeTone(trade)}`;
  setHtml("#bz-bt-details", chipRow(trade));
  renderEntries("#bz-bt-entries-block", "#bz-bt-entries", "#bz-bt-entries-summary", trade);
  if (!chartsAvailable()) return;
  const view = buyChart("buyBacktest");
  view.showMessage("Loading Dhan candle data…", "loading");
  try {
    let day = buy.dayCache.get(trade.session_date);
    if (!day) {
      day = await request(`/api/buying/live?date=${encodeURIComponent(trade.session_date)}`);
      buy.dayCache.set(trade.session_date, day);
    }
    if (buy.tradeKey !== key) return;
    view.setTrade(day.candles?.[trade.option_type] || [], trade, {
      key,
      title: trade.label,
      emptyMessage: trade.status === "missing_data"
        ? "Dhan has no 1-minute history for this contract. This trade is recorded as a data gap."
        : "No 1-minute candles are available for this contract.",
    });
  } catch (error) {
    if (buy.tradeKey === key) view.showMessage(h(error.message), "error");
  }
}

async function pollBuyBacktest(runId) {
  const run = await request(`/api/buying/backtest?run_id=${encodeURIComponent(runId)}`);
  renderBuyBacktest(run);
  if (run.status !== "running" && buy.backtestTimer) {
    window.clearInterval(buy.backtestTimer);
    buy.backtestTimer = null;
  }
  return run;
}

function startBuyBacktestPolling(runId) {
  if (buy.backtestTimer) window.clearInterval(buy.backtestTimer);
  buy.backtestTimer = window.setInterval(() => {
    pollBuyBacktest(runId).catch((error) => {
      window.clearInterval(buy.backtestTimer);
      buy.backtestTimer = null;
      setText("#bz-bt-progress", `Progress updates stopped: ${error.message}`);
    });
  }, 2000);
}

async function loadBuyBacktestAvailability() {
  const availability = await request("/api/buying/backtest");
  buy.backtestAvailability = availability;
  setText("#bz-bt-availability", `${integer(availability.sessions)} saved session${availability.sessions === 1 ? "" : "s"}`);
  if (availability.first_date) document.querySelector("#bz-bt-from").value = availability.first_date;
  if (availability.last_date) document.querySelector("#bz-bt-to").value = availability.last_date;
  if (availability.latest_run_id) {
    const run = await pollBuyBacktest(availability.latest_run_id);
    if (run.status === "running" && !buy.backtestTimer) startBuyBacktestPolling(run.run_id);
  }
}

function applyBuyRange(range) {
  const availability = buy.backtestAvailability;
  if (!availability?.last_date) return;
  let from = availability.first_date;
  if (range !== "all") {
    const start = new Date(`${availability.last_date}T00:00:00`);
    start.setDate(start.getDate() - (Number(range) - 1));
    from = isoDate(start);
    if (availability.first_date && from < availability.first_date) from = availability.first_date;
  }
  document.querySelector("#bz-bt-from").value = from;
  document.querySelector("#bz-bt-to").value = availability.last_date;
}

function buyDownloadCsv(filename, header, rows) {
  const csv = [header, ...rows].map((row) => row.map((cell) => `"${String(cell).replace(/"/g, '""')}"`).join(",")).join("\r\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function exportBuyTradesCsv() {
  const trades = buy.backtest?.result?.trades || [];
  if (!trades.length) return;
  buyDownloadCsv(
    `buying-backtest-${buy.backtest.from_date}-to-${buy.backtest.to_date}.csv`,
    ["Session", "Leg", "Expiry", "Strike", "Entry time", "Entry price", "Exit time", "Exit price", "Outcome", "P&L points", "Gross P&L (INR)"],
    trades.map((trade) => [trade.session_date, trade.option_type, trade.expiry, trade.strike, trade.entry_time || "", trade.entry_price ?? "",
      trade.exit_time || "", trade.exit_price ?? "", tradeOutcome(trade), trade.pnl_points ?? "", trade.pnl ?? ""]),
  );
}

/* ───────── Live test ───────── */

function renderBuyLive(test) {
  buy.live = test;
  const isLive = test.market_open && test.session_date === test.today;
  document.querySelector("#bz-live-state").className = `live-state ${isLive ? "running" : ""}`;
  document.querySelector("#bz-live-dot").hidden = !isLive;
  setText("#bz-live-status", !test.has_session ? "No session" : isLive ? `Live · ${clockTime(test.generated_at)} IST` : "Market closed");
  const warning = document.querySelector("#bz-live-warning");
  warning.hidden = !test.warnings?.length;
  warning.textContent = test.warnings?.length ? [...new Set(test.warnings)].join("; ") : "";
  if (!test.legs?.length) {
    setHtml("#bz-live-metrics", "");
    setHtml("#bz-live-details", "");
    document.querySelector("#bz-live-entries-block").hidden = true;
    setHtml("#bz-live-legs", `<p class="empty-state">${test.has_session ? "This session has no ready setup to follow." : "No saved or previewed session to follow yet."}</p>`);
    if (chartsAvailable()) {
      buyChart("buyLive").setTrade([], null, { title: "", emptyMessage: "Generate and save a session to follow it here." });
      buyChart("buyLivePnl").setPoints([], "No P&L data is available yet.");
    }
    return;
  }
  const totalPnl = test.legs.reduce((sum, leg) => sum + Number(leg.pnl || 0), 0);
  const entries = test.legs.reduce((sum, leg) => sum + entriesOf(leg).length, 0);
  setHtml("#bz-live-metrics", [
    kpi("Session P&L", money(totalPnl), "One lot per entry · gross before costs", pnlClass(totalPnl)),
    kpi("Entries", integer(entries), "One per CALL / PUT per session"),
    kpi("Open positions", integer(test.legs.filter((leg) => leg.status === "open").length), "Currently in a trade"),
    kpi("Session", dateLabel(test.session_date), `${test.contract_week_label} · entries from ${test.entry_start_time} IST`),
  ].join(""));
  if (!test.legs.some((leg) => leg.option_type === buy.liveSide)) buy.liveSide = test.legs[0].option_type;
  setHtml("#bz-live-legs", test.legs.map((leg) => `
    <button type="button" class="trade-row${leg.option_type === buy.liveSide ? " selected" : ""}" data-bz-live-leg="${h(leg.option_type)}">
      ${legPill(leg.option_type)}
      <span class="trade-main"><strong>${h(amount(leg.strike))} · ${h(dateLabel(leg.expiry, SHORT_DATE))}</strong><small><i class="tone ${outcomeTone(leg)}">${h(tradeOutcome(leg) || leg.status)}</i> · LTP ${h(amount(leg.last_price))}</small></span>
      <span class="trade-pnl ${pnlClass(leg.pnl)}">${h(money(leg.pnl))}<small>T ${h(amount(leg.target))} · SL ${h(amount(leg.stop))}</small></span>
    </button>`).join(""));
  const leg = test.legs.find((item) => item.option_type === buy.liveSide);
  setText("#bz-live-title", leg.label);
  setText("#bz-live-subtitle", `Session ${dateLabel(test.session_date)} · 1-minute candles${isLive ? ", refreshed every 30 seconds" : ""}`);
  const badge = document.querySelector("#bz-live-chart-status");
  badge.textContent = leg.status === "waiting" ? "Waiting for entry" : tradeOutcome(leg) || leg.status;
  badge.className = `outcome-badge ${outcomeTone(leg)}`;
  setHtml("#bz-live-details", chipRow(leg, isLive));
  renderEntries("#bz-live-entries-block", "#bz-live-entries", "#bz-live-entries-summary", leg);
  if (!chartsAvailable()) return;
  buyChart("buyLive").setTrade(test.candles?.[leg.option_type] || [], leg, {
    key: `buy-live|${test.session_date}|${leg.option_type}`,
    title: leg.label,
    emptyMessage: "No 1-minute candles are available for this contract yet.",
  });
  buyChart("buyLivePnl").setPoints(
    (test.pnl_series || []).map((point) => ({ time: KryllixCharts.toChartTime(point.recorded_at), value: Number(point.pnl) }))
      .filter((point) => point.time !== null),
    "No P&L data is available yet.",
  );
}

async function refreshBuyLive() {
  renderBuyLive(await request("/api/buying/live"));
}

function selectBuyTestTab(live) {
  buy.liveTab = live;
  document.querySelector("#bz-backtest-tab").classList.toggle("active", !live);
  document.querySelector("#bz-backtest-tab").setAttribute("aria-selected", String(!live));
  document.querySelector("#bz-live-tab").classList.toggle("active", live);
  document.querySelector("#bz-live-tab").setAttribute("aria-selected", String(live));
  document.querySelector("#bz-backtest-panel").hidden = live;
  document.querySelector("#bz-live-panel").hidden = !live;
  refitCharts();
}

/* ───────── Market report ───────── */

function buyReportRows() {
  return (buy.report?.entries || []).filter((row) => buy.reportFilter === "all" || row.outcome === buy.reportFilter);
}

function buyReportRow(row) {
  const [typeLabel] = buyOutcome(row);
  const open = row.outcome === "open";
  return `<tr><td>${legPill(row.option_type)}</td><td>${h(contractLabel(row))}</td><td>${h(stampLabel(row.entry_time))}</td>
    <td class="num">${amount(row.entry_price)}</td><td class="num">${amount(row.target)}</td><td class="num">${buyStopLevel(row)}</td>
    <td class="num">${amount(row.main_stop)}</td><td class="num">${amount(row.trailing_stop)}</td>
    <td><i class="tone ${buyTone(row)}">${h(typeLabel)}</i></td><td>${open ? "—" : h(stampLabel(row.exit_time))}</td>
    <td class="num">${open ? `${amount(row.last_price)} <small>last</small>` : amount(row.exit_price)}</td>
    <td class="num ${pnlClass(row.pnl_points)}">${buySigned(row.pnl_points)}</td><td class="num ${pnlClass(row.pnl)}">${money(row.pnl)}</td></tr>`;
}

function renderBuyReport() {
  const data = buy.report;
  if (!data) return;
  const rows = buyReportRows();
  document.querySelectorAll("[data-bz-report-filter]").forEach((button) =>
    button.classList.toggle("active", button.dataset.bzReportFilter === buy.reportFilter));
  setText("#bz-report-count", `${rows.length} entr${rows.length === 1 ? "y" : "ies"}`);
  ["#bz-report-csv", "#bz-report-xlsx", "#bz-report-pdf"].forEach((selector) => { document.querySelector(selector).disabled = !rows.length; });
  const s = data.summary;
  setText("#bz-report-note", data.last_updated
    ? `Last saved ${stampLabel(data.last_updated)} IST. Use Rebuild from saved sessions to recompute entries from up to 180 days of saved sessions.`
    : "No entries saved yet. Entries are saved automatically once a CALL or PUT setup is entered.");
  setHtml("#bz-report-metrics", [
    kpi("Entries", integer(s.entries), `${s.open} open · ${s.closed} closed`),
    kpi("Win rate", s.win_rate == null ? "—" : `${s.win_rate}%`, `${s.targets} target · ${s.stop_losses} stop loss · ${s.expired} expired`),
    kpi("Realised P&L", money(s.realized_pnl), "Closed entries, one lot each", pnlClass(s.realized_pnl)),
    kpi("Open P&L", money(s.open_pnl), "At the last saved price", pnlClass(s.open_pnl)),
    kpi("Total P&L", money(s.total_pnl), `${buySigned(s.total_points)} points · gross before costs`, pnlClass(s.total_pnl)),
  ].join(""));
  setHtml("#bz-report-daily", data.daily.length
    ? data.daily.map((day) => `<tr><td>${h(dateLabel(day.session_date))}</td><td class="num">${integer(day.entries)}</td><td class="num">${integer(day.open)}</td>
        <td class="num">${integer(day.targets)}</td><td class="num">${integer(day.stop_losses)}</td><td class="num">${integer(day.expired)}</td>
        <td class="num ${pnlClass(day.pnl_points)}">${buySigned(day.pnl_points)}</td><td class="num ${pnlClass(day.pnl)}">${money(day.pnl)}</td></tr>`).join("")
    : '<tr><td colspan="8"><p class="empty-state compact">No saved entries in this date range.</p></td></tr>');
  const points = rows.reduce((sum, row) => sum + row.pnl_points, 0);
  const pnl = rows.reduce((sum, row) => sum + row.pnl, 0);
  setHtml("#bz-report-body", rows.length
    ? rows.map(buyReportRow).join("") + `<tr class="total"><td colspan="11">Total · ${rows.length} entr${rows.length === 1 ? "y" : "ies"}</td>
        <td class="num ${pnlClass(points)}">${buySigned(points)}</td><td class="num ${pnlClass(pnl)}">${money(pnl)}</td></tr>`
    : '<tr><td colspan="13"><p class="empty-state compact">No entries match these filters.</p></td></tr>');
}

async function refreshBuyReport() {
  const query = new URLSearchParams();
  const from = document.querySelector("#bz-report-from").value;
  const to = document.querySelector("#bz-report-to").value;
  if (from) query.set("from", from);
  if (to) query.set("to", to);
  buy.report = await request(`/api/buying/report?${query}`);
  renderBuyReport();
}

function applyBuyReportRange(range) {
  const { from, to } = reportRange(range);
  document.querySelector("#bz-report-from").value = from;
  document.querySelector("#bz-report-to").value = to;
  document.querySelectorAll("[data-bz-report-range]").forEach((button) =>
    button.classList.toggle("active", button.dataset.bzReportRange === range));
  return refreshBuyReport();
}

async function downloadBuyReport(format, button) {
  const query = new URLSearchParams({ format, outcome: buy.reportFilter });
  const from = document.querySelector("#bz-report-from").value;
  const to = document.querySelector("#bz-report-to").value;
  if (from) query.set("from", from);
  if (to) query.set("to", to);
  button.disabled = true;
  try {
    const response = await fetch(`/api/buying/report/export?${query}`);
    if (!response.ok) {
      const failure = await response.json().catch(() => ({}));
      throw new Error(failure.error || `Export failed (${response.status}).`);
    }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] || `buying-report.${format}`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = !buyReportRows().length;
  }
}

function exportBuyReportCsv() {
  const rows = buyReportRows();
  if (!rows.length) return;
  buyDownloadCsv(
    `buying-report-${todayString()}.csv`,
    ["Session", "Side", "Expiry", "Strike", "Entry time", "Entry price", "Target", "Stop loss", "MSL", "TSL", "Type", "Exit time", "Exit price", "Last price", "Points", "P&L (INR)", "Lot size"],
    rows.map((row) => [row.session_date, row.option_type, row.expiry, row.strike, row.entry_time, row.entry_price, row.target, row.stop,
      row.main_stop, row.trailing_stop, row.outcome, row.exit_time || "", row.exit_price ?? "", row.last_price ?? "", row.pnl_points, row.pnl, row.lot_size]),
  );
}

/* ───────── Events ───────── */

async function buyPost(path, body = {}) {
  return request(path, { method: "POST", body: JSON.stringify(body) });
}

document.querySelector("#bz-generate").addEventListener("click", async () => {
  buy.generating = true;
  renderBuyAutomation(buy.dashboard);
  try {
    const result = await buyPost("/api/buying/session/generate");
    buy.generating = false;
    setSessionDate(result.session_date);
    await refreshBuyingDashboard();
    await refreshBuyingHome();
    renderHome();
    notify(result.status === "complete"
      ? `Session for ${dateLabel(result.session_date)} is already saved.`
      : `Preview ready for ${dateLabel(result.session_date)}. Nothing has been saved yet.`);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    buy.generating = false;
    if (buy.dashboard) renderBuyAutomation(buy.dashboard);
  }
});

document.querySelector("#bz-save").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const sessionDate = buy.dashboard?.session?.session_date;
  if (!sessionDate) return;
  if (!window.confirm(`Save the generated Dhan data for ${dateLabel(sessionDate)} to this app's database?`)) return;
  button.disabled = true;
  try {
    await buyPost("/api/buying/session/save", { session_date: sessionDate });
    await refreshBuyingDashboard();
    await refreshBuyingHome();
    renderHome();
    notify(`Session for ${dateLabel(sessionDate)} saved.`);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#bz-print").addEventListener("click", () => window.print());

document.querySelector("#view-buy-sessions").addEventListener("click", async (event) => {
  const del = event.target.closest("[data-bz-delete]");
  if (del) {
    const sessionDate = del.dataset.bzDelete;
    if (!window.confirm(`Delete the saved session for ${dateLabel(sessionDate)}? Its entries in the Market Report remain.`)) return;
    del.disabled = true;
    try {
      await request(`/api/buying/sessions/${encodeURIComponent(sessionDate)}`, { method: "DELETE" });
      await refreshBuyingDashboard();
      notify(`Saved session for ${dateLabel(sessionDate)} deleted.`);
    } catch (error) {
      notify(error.message, "error");
    }
    return;
  }
  const open = event.target.closest("[data-bz-open]");
  if (!open) return;
  setSessionDate(open.dataset.bzOpen);
  navigate("buy-overview");
  refreshBuyingDashboard().catch((error) => notify(error.message, "error"));
});

document.querySelector("#bz-chain-refresh").addEventListener("click", () =>
  refreshBuyingChain(true).catch((error) => notify(error.message, "error")));

document.querySelector("#bz-h-refresh").addEventListener("click", () => refreshBuyingHoldings());
document.querySelector("#bz-h-filters").addEventListener("click", (event) => {
  const button = event.target.closest("[data-bz-holdings-filter]");
  if (!button) return;
  buy.holdingsFilter = button.dataset.bzHoldingsFilter;
  renderBuyHoldingsTable();
});
document.querySelector("#bz-h-selection-clear").addEventListener("click", () => {
  buy.holdingsSelected = null;
  refreshBuyingHoldings();
});
function openBuyHoldingRow(event) {
  const row = event.target.closest("[data-bz-holding]");
  if (row) buySelectHolding(row.dataset.bzHolding, row.dataset.bzSide);
}
document.querySelector("#bz-h-body").addEventListener("click", openBuyHoldingRow);
document.querySelector("#bz-h-body").addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    openBuyHoldingRow(event);
  }
});

document.querySelector("#bz-backtest-tab").addEventListener("click", () => selectBuyTestTab(false));
document.querySelector("#bz-live-tab").addEventListener("click", () => {
  selectBuyTestTab(true);
  refreshBuyLive().catch((error) => notify(error.message, "error"));
});
document.querySelector("#bz-live-refresh").addEventListener("click", () =>
  refreshBuyLive().catch((error) => notify(error.message, "error")));
document.querySelector("#bz-live-legs").addEventListener("click", (event) => {
  const row = event.target.closest("[data-bz-live-leg]");
  if (!row) return;
  buy.liveSide = row.dataset.bzLiveLeg;
  if (buy.live) renderBuyLive(buy.live);
});
document.querySelector("#bz-bt-ranges").addEventListener("click", (event) => {
  const button = event.target.closest("[data-bz-range]");
  if (button) applyBuyRange(button.dataset.bzRange);
});
document.querySelector("#bz-bt-filters").addEventListener("click", (event) => {
  const button = event.target.closest("[data-bz-filter]");
  if (!button) return;
  buy.tradeFilter = button.dataset.bzFilter;
  renderBuyTradeList();
});
document.querySelector("#bz-bt-trades").addEventListener("click", (event) => {
  const row = event.target.closest("[data-bz-trade]");
  const trade = row && buy.backtest?.result?.trades?.[Number(row.dataset.bzTrade)];
  if (trade) loadBuyBacktestTrade(buy.backtest, trade);
});
document.querySelector("#bz-bt-export").addEventListener("click", exportBuyTradesCsv);
document.querySelector("#bz-backtest-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = document.querySelector("#bz-run-backtest");
  button.disabled = true;
  buy.tradeKey = null;
  try {
    const run = await buyPost("/api/buying/backtest", formValues(event.currentTarget));
    renderBuyBacktest(run);
    startBuyBacktestPolling(run.run_id);
  } catch (error) {
    setText("#bz-bt-progress", error.message);
    notify(error.message, "error");
  } finally {
    button.disabled = buy.backtest?.status === "running";
  }
});

document.querySelector("#bz-report-ranges").addEventListener("click", (event) => {
  const button = event.target.closest("[data-bz-report-range]");
  if (button) applyBuyReportRange(button.dataset.bzReportRange).catch((error) => notify(error.message, "error"));
});
document.querySelector("#bz-report-filters").addEventListener("click", (event) => {
  const button = event.target.closest("[data-bz-report-filter]");
  if (!button) return;
  buy.reportFilter = button.dataset.bzReportFilter;
  renderBuyReport();
});
document.querySelector("#bz-report-form").addEventListener("change", () => {
  document.querySelectorAll("[data-bz-report-range]").forEach((button) => button.classList.remove("active"));
  refreshBuyReport().catch((error) => notify(error.message, "error"));
});
document.querySelector("#bz-report-form").addEventListener("submit", (event) => event.preventDefault());
document.querySelector("#bz-report-csv").addEventListener("click", exportBuyReportCsv);
document.querySelector("#bz-report-xlsx").addEventListener("click", (event) => downloadBuyReport("xlsx", event.currentTarget));
document.querySelector("#bz-report-pdf").addEventListener("click", (event) => downloadBuyReport("pdf", event.currentTarget));
document.querySelector("#bz-report-sync").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  setText("#bz-report-note", "Rebuilding entries from saved sessions and Dhan 1-minute history… this can take a minute.");
  try {
    await buyPost("/api/buying/report/sync");
    await refreshBuyReport();
    notify("Entries rebuilt from saved sessions.");
  } catch (error) {
    notify(error.message, "error");
    renderBuyReport();
  } finally {
    button.disabled = false;
  }
});

async function buySaveSettings(event, collect, message) {
  event.preventDefault();
  const button = event.currentTarget.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const settings = await buyPost("/api/buying/settings", collect(event.currentTarget));
    if (buy.dashboard) buy.dashboard.settings = settings;
    renderBuyRules(settings);
    await refreshBuyingDashboard();
    notify(message);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
}
document.querySelector("#bz-cutoff-form").addEventListener("submit", (event) => buySaveSettings(event, (form) => ({
  session_cutoff_time: form.elements.session_cutoff_time.value,
  auto_generate_session: form.elements.auto_generate_session.checked,
  auto_save_session: form.elements.auto_generate_session.checked && form.elements.auto_save_session.checked,
}), "Session settings saved."));
// Session switches save the moment they are flipped (stored in the database).
async function buySaveSessionSwitches() {
  const generate = document.querySelector("#bz-auto-generate");
  const save = document.querySelector("#bz-auto-save");
  save.disabled = !generate.checked;
  if (!generate.checked) save.checked = false;
  try {
    const settings = await buyPost("/api/buying/settings", {
      auto_generate_session: generate.checked,
      auto_save_session: generate.checked && save.checked,
    });
    if (buy.dashboard) buy.dashboard.settings = settings;
    renderBuyRules(settings);
    notify(`Saved: BUY sessions are ${settings.auto_generate_session
      ? (settings.auto_save_session ? "generated and saved automatically" : "generated automatically, saved on your confirmation")
      : "generated manually"}.`);
  } catch (error) {
    notify(error.message, "error");
    if (buy.dashboard?.settings) renderBuyRules(buy.dashboard.settings);
  }
}
document.querySelector("#bz-auto-generate").addEventListener("change", buySaveSessionSwitches);
document.querySelector("#bz-auto-save").addEventListener("change", buySaveSessionSwitches);
document.querySelector("#bz-start-form").addEventListener("submit", (event) => buySaveSettings(event, (form) => ({
  entry_start_time: form.elements.entry_start_time.value,
  gap_regeneration_time: form.elements.gap_regeneration_time.value,
}), "Start times saved."));

window.setInterval(() => {
  if (document.hidden || !state.license?.active || !isBuyingView()) return;
  const view = document.querySelector(".view.active")?.id;
  if (view === "view-buy-holdings" && (buyShouldPoll(buy.live, buy.holdings?.market_open) || buyHoldingsOutdated())) refreshBuyingHoldings(true);
  if (view === "view-buy-backtest" && buy.liveTab && buyShouldPoll(buy.live, buy.live?.market_open)) refreshBuyLive().catch(quietError);
}, 30000);

// A screen left open overnight must reload once, or yesterday's completed holdings stay listed.
function buyHoldingsOutdated() {
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  return Boolean(buy.holdings && buy.holdings.today !== today);
}

// A screen opened before 09:15 must keep polling, or today's chart stays empty after the open.
function buyShouldPoll(live, marketOpen) {
  return Boolean(marketOpen || (live?.session_date && live.session_date === live.today && !live.session_over));
}
