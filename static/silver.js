"use strict";

/* Silver MCX 3-Day Breakout: pages, rendering and events.
   Loaded before app.js, like buying.js: the top level only creates markup; app.js helpers
   (h, amount, money, request, notify, dateLabel, kpi, setHtml ...) are used from functions
   that run later. Holidays are MCX's own calendar (silver.py), plus dates added by hand in Settings.
   These pages keep their own session date because MCX trades until late evening. */

const SILVER_ID = "silver-mcx-three-day-breakout";
const SILVER_SIDES = ["BUY", "SELL"];
const SILVER_EYEBROW = "SILVER MCX 3-DAY BREAKOUT";
const SILVER_DISCLAIMER = '<p class="disclaimer">For research and planning only. Commodity futures are leveraged and high risk. This tool does not provide financial advice or place orders.</p>';
const SILVER_OUTCOMES = {
  open: ["Open", "open"],
  target: ["Target", "win"],
  stop_loss: ["Stop loss", "loss"],
  session_close: ["Session close", "idle"],
};
const SILVER_STATUS = {
  upcoming: ["Not started", "idle"],
  waiting: ["Waiting for entry", "idle"],
  open: ["Open", "open"],
  no_entry: ["No entry", "idle"],
  missing_data: ["No candles yet", "idle"],
};
const sv = {
  date: "",
  dashboard: null,
  live: null,
  liveKey: "",
  holdings: null,
  report: null,
  backtest: null,
  contracts: null,
  events: null,
  busy: false,
};

// BUY is green and SELL is red everywhere in Silver, matching the setup cards.
function svSide(side, badge = false) {
  // Runs while the page markup is built, before app.js defines h(); the label is a fixed word.
  const tone = side === "BUY" ? "buy" : "sell";
  const label = side === "BUY" ? "BUY" : "SELL";
  return badge
    ? `<span class="side-badge ${tone}">${label[0]}</span> <span class="sv-side-text ${tone}">${label}</span>`
    : `<span class="sv-side-text ${tone}">${label}</span>`;
}

function svIcon(name) {
  return `<svg class="icon"><use href="#i-${name}"/></svg>`;
}

function svHeading(glyph, eyebrow, title, text, actions = "") {
  return `<div class="page-heading"><div class="heading-main"><span class="heading-icon">${svIcon(glyph)}</span><div><div class="eyebrow">${eyebrow}</div><h1>${title}</h1><p>${text}</p></div></div>${actions ? `<div class="heading-actions">${actions}</div>` : ""}</div>`;
}

function svTable(head, bodyId, extraClass = "holdings-table") {
  return `<div class="table-wrap"><table class="${extraClass}"><thead><tr>${head.map((cell) => {
    const numeric = cell.startsWith("#");
    return `<th${numeric ? ' class="num"' : ""}>${numeric ? cell.slice(1) : cell}</th>`;
  }).join("")}</tr></thead><tbody id="${bodyId}"></tbody></table></div>`;
}

function silverPagesMarkup() {
  const sessions = `
    <section class="view" id="view-silver-sessions">
      ${svHeading("history", SILVER_EYEBROW, "Session history", "Open any saved session to load its contracts, levels and results. Deleting a saved session requires confirmation.")}
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Saved sessions</h2><p>Saved snapshots and previews created during this app run.</p></div></div><span class="count-badge" id="sv-session-count">0 sessions</span></div>
        ${svTable(["Session date", "Data through", "Status", "Action"], "sv-session-history", "")}
      </article>
    </section>`;

  const overview = `
    <section class="view" id="view-silver-overview">
      <div class="page-heading strategy-page-heading">
        <div class="heading-main">
          <span class="heading-icon">${svIcon("layers")}</span>
          <div>
            <div class="eyebrow"><span class="eyebrow-dot"></span>ACTIVE STRATEGY · MCX COMMODITY FUTURES</div>
            <h1>Silver MCX 3-Day Breakout</h1>
            <p>The chosen silver futures contract for each instrument, its last-three-session high and low, and the BUY and SELL entry, target and stop-loss levels.</p>
          </div>
        </div>
        <div class="heading-actions"><label class="run-field"><span class="subtle">Session date</span><input id="sv-date" type="date"></label></div>
      </div>
      <div class="calendar-warning" id="sv-calendar-warning" role="alert" hidden>
        ${svIcon("calendar")}
        <div><strong id="sv-calendar-title">MCX closed</strong><small id="sv-calendar-detail"></small></div>
      </div>
      <div class="automation-banner">
        <div class="automation-copy"><span class="automation-indicator" id="sv-indicator"></span><span class="spinner" id="sv-spinner" aria-hidden="true" hidden></span><div><strong id="sv-auto-title">No session yet</strong><small id="sv-auto-detail"></small></div></div>
        <div class="automation-actions">
          <button id="sv-generate" class="primary-button" type="button">Generate session</button>
          <button id="sv-save" class="secondary-button" type="button" hidden>Confirm &amp; save</button>
          <button id="sv-export-pdf" class="secondary-button" type="button" disabled>${svIcon("download")}Export PDF</button>
        </div>
      </div>
      <div class="section-heading">
        <div><div class="eyebrow">MCX SNAPSHOT</div><h2>Session at a glance</h2><span class="report-status" id="sv-status-label"></span></div>
        <span class="subtle" id="sv-snapshot-date"></span>
      </div>
      <div class="metric-grid" id="sv-metrics"></div>
      <div class="section-heading setup-heading">
        <div><div class="eyebrow">RULE 02 · CONTRACT · RULE 04 · LEVELS</div><h2>Potential setups</h2></div>
        <button class="text-button" data-navigate="silver-contracts">Contracts &amp; expiry →</button>
      </div>
      <div class="setup-grid silver-setup-grid" id="sv-setups"></div>
      <div class="expiry-panel">
        <div class="expiry-title"><div><div class="eyebrow">CALENDAR</div><h3>Upcoming holidays</h3></div><button class="text-button" type="button" data-sv-holidays>Settings &amp; data → Holiday calendar</button></div>
        <div class="expiry-list" id="sv-holiday-list"></div>
      </div>
      ${SILVER_DISCLAIMER}
    </section>`;

  const holdings = `
    <section class="view" id="view-silver-holdings">
      ${svHeading("chart", `${SILVER_EYEBROW} · LIVE`, "Market &amp; Holdings", "Today's session followed on 1-minute MCX candles: every BUY and SELL setup, its entry and exit, and your current holdings. One entry per side per session; an entry still open at the MCX close stays in Holding and its TSL is updated every day.", `<span class="live-state" id="sv-h-state"><i></i><span id="sv-h-status">Loading…</span></span><button id="sv-h-refresh" class="secondary-button" type="button">${svIcon("refresh")}Refresh</button>`)}
      <p class="chart-warning" id="sv-h-warning" role="status" hidden></p>
      <div class="kpi-strip" id="sv-h-metrics"></div>
      <article class="panel terminal-chart">
        <div class="terminal-head">
          <div><h2 id="sv-h-title">Setup chart</h2><p id="sv-h-subtitle">Choose a setup below.</p></div>
          <span class="outcome-badge" id="sv-h-badge">—</span>
        </div>
        <div class="chip-group" id="sv-h-pick" role="group" aria-label="Choose a setup"></div>
        <div class="chart-host" id="sv-h-chart"></div>
      </article>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Today's setups</h2><p>Planned levels and their live state. Fills are at the planned levels with no slippage.</p></div></div></div>
        ${svTable(["Instrument", "Side", "Contract", "#Lots", "#Entry", "#Target", "#Stop loss", "Status", "Entry time", "#Exit / last", "#Points", "#P&amp;L · INR"], "sv-h-setups")}
      </article>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Holding</h2><p>Open holdings and the ones completed today, newest first. Earlier completed records are in Market Report. TSL is updated every day: BUY 3DLL − 0.12%, SELL 3DHH + 0.12%; the stop loss only tightens. P&amp;L is gross before charges.</p></div></div><span class="count-badge" id="sv-h-count">0 holdings</span></div>
        ${svTable(["Session", "Instrument", "Side", "Contract", "#Lots", "#Entry", "#Target", "#TSL", "#Stop loss", "Outcome", "#Exit / last", "#Points", "#P&amp;L · INR"], "sv-h-body")}
      </article>
      ${SILVER_DISCLAIMER}
    </section>`;

  const market = `
    <section class="view" id="view-silver-market">
      ${svHeading("database", "DHAN MARKET DATA · MCX", "Market Data", "MCX trading hours and the last three completed sessions of each chosen contract, read from Dhan when the session is created.")}
      <div class="content-grid">
        <article class="panel">
          <div class="panel-heading"><div><span class="panel-icon blue">${svIcon("calendar")}</span><div><h2>MCX market status</h2><p>Times are IST. Morning session 09:00–17:00, evening session from 17:00 to 23:30 while the USA observes daylight saving time and to 23:55 otherwise. A holiday can close either or both.</p></div></div></div>
          <div class="reference-list" id="sv-market-status"></div>
        </article>
        <article class="panel">
          <div class="panel-heading"><div><span class="panel-icon mint">${svIcon("info")}</span><div><h2>3-day reference levels</h2><p>Rule 3 for the selected session.</p></div></div></div>
          <div class="reference-list" id="sv-reference-levels"></div>
        </article>
      </div>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Last three sessions</h2><p>Daily high and low of each chosen contract.</p></div></div></div>
        ${svTable(["Instrument", "Contract", "Session", "#High", "#Low"], "sv-bars-body", "")}
      </article>
      ${SILVER_DISCLAIMER}
    </section>`;

  const contracts = `
    <section class="view" id="view-silver-contracts">
      ${svHeading("grid", "MCX CONTRACTS", "Contracts &amp; expiry", "Every silver futures contract with its expiry (end) date, fetched automatically from Dhan's instrument master once a day. The current contract rolls to the next one when 6 or fewer MCX trading days remain.", `<button id="sv-contracts-refresh" class="secondary-button" type="button">${svIcon("refresh")}Refresh from Dhan</button>`)}
      <p class="run-note" id="sv-contracts-note" role="status"></p>
      <div id="sv-contracts"></div>
      ${SILVER_DISCLAIMER}
    </section>`;

  const backtest = `
    <section class="view" id="view-silver-backtest">
      ${svHeading("flask", `${SILVER_EYEBROW} · PAPER PERFORMANCE`, "Backtest / Live Test", "Replay the rules over past MCX sessions from Dhan's daily and 1-minute candles, or follow today's session. No orders are placed.")}
      <article class="panel run-bar">
        <form id="sv-backtest-form" class="run-form">
          <div class="run-field"><label for="sv-bt-from">From</label><input id="sv-bt-from" name="from" type="date" required></div>
          <div class="run-field"><label for="sv-bt-to">To</label><input id="sv-bt-to" name="to" type="date" required></div>
          <div class="chip-group" role="group" aria-label="Quick date ranges">
            <button type="button" data-sv-range="7">Last 7 days</button>
            <button type="button" data-sv-range="30">Last 30 days</button>
            <button type="button" data-sv-range="60">Last 60 days</button>
          </div>
          <button class="primary-button" type="submit" id="sv-run-backtest">${svIcon("play")}Run backtest</button>
          <button class="secondary-button" type="button" id="sv-run-live">${svIcon("refresh")}Live test · today</button>
        </form>
        <p class="run-note" id="sv-bt-note" role="status">Up to 60 days. Each session is rebuilt from the contract that was current then (with the 6-trading-day roll) and replayed on 1-minute candles. A contract Dhan no longer lists is reported as a data gap, never estimated.</p>
      </article>
      <div class="kpi-strip" id="sv-bt-metrics"></div>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>By instrument</h2><p>Gross P&amp;L with the lots set in Strategy rules.</p></div></div></div>
        ${svTable(["Instrument", "#Setups", "#Entries", "#Wins", "#Losses", "#Win rate", "#P&amp;L · INR"], "sv-bt-symbols", "")}
      </article>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Trades</h2><p>Every entry with its exit and P&amp;L.</p></div></div><span class="count-badge" id="sv-bt-count">0 trades</span></div>
        ${svTable(["Session", "Instrument", "Side", "Contract", "#Lots", "#Entry", "#Target", "#Stop loss", "Entry time", "Result", "#Exit", "#Points", "#P&amp;L · INR"], "sv-bt-trades")}
      </article>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Sessions</h2><p>Contract and data status per session.</p></div></div></div>
        ${svTable(["Session", "Instruments", "#P&amp;L · INR"], "sv-bt-sessions", "")}
      </article>
      ${SILVER_DISCLAIMER}
    </section>`;

  const report = `
    <section class="view" id="view-silver-report">
      ${svHeading("trend-up", SILVER_EYEBROW, "Market Report", "Entries recorded from saved sessions, with totals by instrument and day.", `<a class="secondary-button" id="sv-report-export" href="/api/silver/report/export">${svIcon("download")}Export CSV</a>`)}
      <article class="panel run-bar">
        <form id="sv-report-form" class="run-form">
          <div class="run-field"><label for="sv-rp-from">From</label><input id="sv-rp-from" name="from" type="date"></div>
          <div class="run-field"><label for="sv-rp-to">To</label><input id="sv-rp-to" name="to" type="date"></div>
          <button class="primary-button" type="submit">Show report</button>
        </form>
      </article>
      <div class="kpi-strip" id="sv-rp-metrics"></div>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>By instrument</h2></div></div></div>
        ${svTable(["Instrument", "#Entries", "#Wins", "#Losses", "#P&amp;L · INR"], "sv-rp-symbols", "")}
      </article>
      <article class="panel table-panel">
        <div class="panel-heading"><div><div><h2>Entries</h2></div></div><span class="count-badge" id="sv-rp-count">0 entries</span></div>
        ${svTable(["Session", "Instrument", "Side", "Contract", "#Lots", "#Entry", "#Target", "#TSL", "#Stop loss", "Outcome", "#Exit / last", "#Points", "#P&amp;L · INR"], "sv-rp-body")}
      </article>
      ${SILVER_DISCLAIMER}
    </section>`;

  const rules = `
    <section class="view" id="view-silver-rules">
      ${svHeading("sliders", SILVER_EYEBROW, "Strategy rules", "MCX timings, holidays, session creation and the calculation rules used only by this strategy.")}
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon blue">${svIcon("calendar")}</span><div><h2>Session creation and start time</h2><p>All times are IST.</p></div></div></div>
        <form id="sv-settings-form" class="cutoff-form">
          <label for="sv-window-start">Session creation window <span>after the previous MCX session closes</span></label>
          <div class="cutoff-controls">
            <input id="sv-window-start" name="session_window_start" type="time" min="00:00" max="09:00" required>
            <input id="sv-window-end" name="session_window_end" type="time" min="00:00" max="09:00" required>
          </div>
          <label for="sv-entry-start">Entry start time <span>backtest · live test · alerts</span></label>
          <div class="cutoff-controls">
            <input id="sv-entry-start" name="entry_start_time" type="time" min="09:00" max="23:29" required>
            <button class="primary-button" type="submit">Save times</button>
          </div>
          <p class="form-help">Defaults from the workbook: sessions are created between 00:00 and 08:00 and entries are taken from 09:01. If the app was not running in the window, the session is created as soon as it is (until that day's MCX close). Sessions are never created for weekends or for days in the holiday list under Settings &amp; data → Holiday calendar.</p>
          <label class="switch-row"><input type="checkbox" id="sv-auto-generate" name="auto_generate_session"><span class="switch"></span><span><strong>Generate the session automatically</strong><small>From the start of the creation window on each MCX trading day, once Dhan is connected.</small></span></label>
          <label class="switch-row"><input type="checkbox" id="sv-auto-save" name="auto_save_session"><span class="switch"></span><span><strong>Save the generated session automatically</strong><small>Off: the preview waits for you to choose Confirm &amp; save in Overview.</small></span></label>
          <div class="chip-group" id="sv-symbols" role="group" aria-label="Instruments"></div>
        </form>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon mint">${svIcon("layers")}</span><div><h2>Lots per order</h2><p>Set for each instrument, separately for BUY and SELL. Each generated session keeps the lots it was created with.</p></div></div></div>
        <form id="sv-lots-form" class="sv-lots-form">
          ${[["SILVER", "Silver · 30 kg lot"], ["SILVERM", "Silver Mini · 5 kg lot"], ["SILVERMIC", "Silver Micro · 1 kg lot"]].map(([symbol, label]) => `
          <div class="sv-lots-instrument">
          <h3>${symbol} <span>${label}</span></h3>
          <div class="sv-lots-grid">
            ${["BUY", "SELL"].map((side) => `
            <fieldset class="sv-lots-side" data-sv-lots-symbol="${symbol}" data-sv-lots-side="${side}">
              <legend>${svSide(side, true)}</legend>
              <label>Lots to order<input type="number" min="1" max="100" step="1" required data-sv-lots="lots"></label>
              <label>Lots with entry, target &amp; stop loss<input type="number" min="0" max="100" step="1" required data-sv-lots="target_and_stop"></label>
              <label>Lots with only stop loss<input type="number" min="0" max="100" step="1" required data-sv-lots="stop_only"></label>
              <small class="sv-lots-check" data-sv-lots-check></small>
            </fieldset>`).join("")}
          </div>
          </div>`).join("")}
          <p class="form-help">Lots with entry, target &amp; stop loss exit at the target or the stop loss. Lots with only a stop loss have no target: they stay open until the stop loss or the contract's expiry. The two must add up to the lots ordered. Changes apply to the next generated session; sessions already generated keep their lots. P&amp;L everywhere uses these lots.</p>
          <div class="cutoff-controls"><button class="primary-button" type="submit">Save lots</button></div>
        </form>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon blue">${svIcon("target")}</span><div><h2>Calculation rules</h2><p>From req\\Silver MCX.xlsx. These values cannot be edited.</p></div></div></div>
        <div id="sv-playbook" class="settings-summary"></div>
        <ul class="rule-list">
          <li>3DHH / 3DLL: highest high and lowest low of the chosen contract over its last three completed MCX sessions.</li>
          <li>BUY: entry = 3DHH + 0.12%, target = entry + 2%, MSL = entry − 2%, TSL = 3DLL − 0.12%, stop loss = the higher of MSL and TSL.</li>
          <li>SELL: entry = 3DLL − 0.12%, target = entry − 2%, MSL = entry + 2%, TSL = 3DHH + 0.12%, stop loss = the lower of MSL and TSL.</li>
          <li>Contract: the current contract, or the next one once 6 or fewer MCX trading days remain until the current contract's expiry.</li>
          <li>One entry per side per instrument per session, from the entry start time. An order fills when price crosses through the entry; an entry still open at the MCX close stays a holding until its target, stop loss or contract expiry. Every day its TSL is recalculated from the last three completed sessions (BUY 3DLL − 0.12%, SELL 3DHH + 0.12%) and the stop loss only tightens. Backtests square off at the MCX close. P&amp;L uses the lots set above (lot sizes: SILVER 30 kg, SILVERM 5 kg, SILVERMIC 1 kg), gross of charges.</li>
        </ul>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon mint">${svIcon("calendar")}</span><div><h2>MCX timings and holidays</h2><p>MCX's own holiday calendar, by session. Dates you add under Settings &amp; data → Holiday calendar close the whole day.</p></div></div><button class="secondary-button" type="button" data-sv-holidays>${svIcon("calendar")}Open holiday calendar</button></div>
        <div class="settings-summary" id="sv-timings"></div>
      </article>
      <article class="panel">
        <div class="panel-heading"><div><span class="panel-icon mint">${svIcon("history")}</span><div><h2>Automation history</h2><p>Session creation and saving, and contract refreshes.</p></div></div></div>
        ${svTable(["Time", "Event", "Session", "Run", "Result", "Details"], "sv-events-body")}
      </article>
      ${SILVER_DISCLAIMER}
    </section>`;

  const docs = `
    <section class="view" id="view-silver-docs">
      ${svHeading("info", SILVER_EYEBROW, "Docs", "How the Silver MCX strategy works, from the workbook to the screen.")}
      <article class="panel docs-panel">
        <h2>Daily cycle</h2>
        <ol class="rule-list">
          <li><strong>After the MCX close</strong> (23:30 or 23:55 IST) the day's candles are final.</li>
          <li><strong>00:00–08:00</strong>: the session for the coming MCX trading day is created. For each instrument the app picks the contract (rolling to the next contract within 6 trading days of expiry), reads its last three sessions from Dhan and calculates the BUY and SELL levels.</li>
          <li><strong>From 09:01</strong>: BUY triggers when price crosses up through the BUY entry, SELL when it crosses down through the SELL entry. Each exits at its target or stop loss; one still open at the MCX close is held, with a new TSL every day, until its target, stop loss or contract expiry.</li>
        </ol>
        <h2>Worked example (from the workbook)</h2>
        <p>SILVER MAR FUT with a 3-day high of 153,021 and low of 146,979:</p>
        <ul class="rule-list">
          <li>BUY entry 153,021 × 1.0012 = <strong>153,204.63</strong>; target <strong>156,268.72</strong>; MSL <strong>150,140.53</strong>; TSL 146,979 × 0.9988 = <strong>146,802.63</strong>; stop loss = max = <strong>150,140.53</strong>.</li>
          <li>SELL entry <strong>146,802.63</strong>; target <strong>143,866.57</strong>; MSL <strong>149,738.68</strong>; TSL <strong>153,204.63</strong>; stop loss = min = <strong>149,738.68</strong>.</li>
          <li>One SILVER lot is 30 kg, so a 2% target on the BUY side is about (156,268.72 − 153,204.63) × 30 = ₹91,923 gross.</li>
        </ul>
        <h2>Lots per order</h2>
        <p>Strategy rules sets, for each of SILVER, SILVERM and SILVERMIC and separately for BUY and SELL, the lots to order and how they are split: lots with an entry, target and stop loss exit at the target or the stop loss; lots with only a stop loss have no target and stay open until the stop loss or the contract's expiry. The split must add up to the lots ordered (default: 1 lot with target and stop loss). The lots are saved into each session when it is generated, so changing them later does not change sessions already generated. Example: BUY 3 lots, 2 with target and stop loss and 1 with only stop loss; if the target is hit, 2 lots exit there and the third lot runs until the stop loss or the expiry. P&amp;L = points × lot size × lots for each part.</p>
        <h2>Contract expiry dates</h2>
        <p>Expiry dates are read from Dhan's instrument master (the same file the app uses for lot sizes) once a day and kept after the contract expires. If Dhan cannot be reached, the exchange rule is shown instead: SILVER expires on the 5th of its contract month (Mar, May, Jul, Sep, Dec) and SILVERM / SILVERMIC on the last day of theirs (Feb, Apr, Jun, Aug, Nov), each moved back to the previous MCX trading day. A contract that only the rule knows cannot be traded or tested because its Dhan security ID is unknown.</p>
        <h2>MCX timings and holidays</h2>
        <p>MCX trades Monday to Friday from 09:00 to 23:30 IST while the USA observes daylight saving time (second Sunday of March to first Sunday of November) and to 23:55 otherwise. MCX has a morning session (09:00–17:00) and an evening session (from 17:00), and a holiday can close either or both. The app carries MCX's 2026 holiday calendar; on a half holiday the open session is traded and followed, and no session is created when both are closed. NSE holidays do not apply. Dates you add under Settings &amp; data → Holiday calendar close the whole day, and a year without an MCX calendar follows that list.</p>
        <h2>Data caveats</h2>
        <ul class="rule-list">
          <li>Fills are at the planned levels with no slippage. When one 1-minute candle reaches both target and stop loss, the stop loss is assumed.</li>
          <li>Backtests need the contract's Dhan security ID; contracts that expired before the app first recorded them are reported as data gaps.</li>
          <li>The workbook lists the next SilverM contract as "SILVER APR FUT"; the app uses the SilverM (and SilverMic) contract of the next listed month instead.</li>
        </ul>
      </article>
      ${SILVER_DISCLAIMER}
    </section>`;

  return sessions + overview + holdings + market + contracts + backtest + report + rules + docs;
}

document.querySelector(".main-area").insertAdjacentHTML("beforeend", silverPagesMarkup());

/* ───────── Helpers ───────── */

function isSilverView(view = document.querySelector(".view.active")?.id.replace("view-", "")) {
  return String(view || "").startsWith("silver-");
}

function svSigned(value) {
  return `${value > 0 ? "+" : ""}${amount(value)}`;
}

function svTone(value) {
  return pnlClass(value);
}

function svEmpty(columns, text) {
  return `<tr><td colspan="${columns}" class="empty-cell">${h(text)}</td></tr>`;
}

function svTradeState(trade) {
  if (trade.status === "closed") {
    const reason = trade.exit_reason || "Closed";
    return [reason, reason === "Target" ? "win" : reason === "Stop loss" ? "loss" : "idle"];
  }
  const legs = Object.values(trade.legs || {});
  if (trade.status === "open" && legs.some((leg) => leg.status === "closed")) {
    const running = legs.filter((leg) => leg.status !== "closed").reduce((sum, leg) => sum + leg.lots, 0);
    return [`Part closed · ${running} lot${running === 1 ? "" : "s"} open`, "open"];
  }
  return SILVER_STATUS[trade.status] || [trade.status, "idle"];
}

function svLots(row) {
  const lots = row.lots ?? 1;
  const stopOnly = row.stop_only_lots ?? 0;
  const legs = Object.entries(row.legs || {}).map(([name, leg]) =>
    `${leg.lots} ${name === "stop_only" ? "SL-only" : "target + SL"}: ${leg.exit_reason || leg.status}${leg.exit_price != null ? ` at ${amount(leg.exit_price)}` : ""}`).join("; ");
  return `<span title="${h(legs || `${lots - stopOnly} with target and stop loss, ${stopOnly} with only stop loss`)}">${integer(lots)}${stopOnly ? ` <small class="muted">(${integer(stopOnly)} SL-only)</small>` : ""}</span>`;
}

function svLotsText(plan) {
  if (!plan) plan = { lots: 1, target_and_stop: 1, stop_only: 0 }; // sessions generated before lot settings
  return `${integer(plan.lots)}${plan.stop_only ? ` (${integer(plan.stop_only)} SL-only)` : ""}`;
}

function svTime(value) {
  if (!value) return "—";
  return String(value).slice(11, 16);
}

/* ───────── Dashboard card (landing page) ───────── */

function silverSetupMarkup(item, orderLots) {
  const top = (note, pill) => `<div class="setup-top"><div class="setup-name"><span class="side-badge call">${h({ SILVER: "S", SILVERM: "M", SILVERMIC: "MC" }[item.symbol] || "S")}</span><div><strong>${h(item.description)} · ${h(item.symbol)}</strong><small>${h(note)}</small></div></div>${pill}</div>`;
  if (!item.levels) {
    return `${top(item.contract ? item.contract.label : "Contract not resolved", '<span class="status-pill warn">Not ready</span>')}<div class="setup-empty">${h(item.note || "Setup not ready.")}</div>`;
  }
  const roll = item.rolled
    ? `Rolled to next: ${item.current?.label} has ${item.trading_days_left} trading days left`
    : `${item.trading_days_left} MCX trading days to expiry`;
  const side = (name, levels, buy) => `
    <div class="sv-side ${buy ? "buy" : "sell"}">
    <div class="sv-side-head"><span class="sv-side-tag">${buy ? "▲" : "▼"} ${name}</span><small>${buy ? "Breakout above 3DHH" : "Breakdown below 3DLL"}</small></div>
    <div class="setup-stats cols-3">
      <div class="${buy ? "good" : "bad"}"><span>${name} Entry</span><strong>${amount(levels.entry)}</strong></div>
      <div class="good"><span>Target</span><strong>${amount(levels.target)}</strong></div>
      <div class="bad"><span>Stop loss</span><strong>${amount(levels.stop_loss)}</strong></div>
      <div title="Main stop loss"><span>MSL</span><strong>${amount(levels.main_stop)}</strong></div>
      <div title="Trailing stop loss"><span>TSL</span><strong>${amount(levels.trailing_stop)}</strong></div>
      <div title="Lots ordered (lots with only a stop loss)"><span>Lots</span><strong>${h(svLotsText(orderLots?.[item.symbol]?.[name] ?? orderLots?.[name]))}</strong></div>
    </div>
    </div>`;
  return `${top(roll, `<span class="status-pill match">Lot ${integer(item.lot_size)} kg</span>`)}
    <div class="setup-contract">${h(item.contract.label)} <span>· expires ${h(dateLabel(item.contract.expiry))}${item.contract.source === "rule" ? " (exchange rule)" : ""}</span></div>
    <div class="setup-stats"><div><span>3DHH</span><strong>${amount(item.high_3d)}</strong></div><div><span>3DLL</span><strong>${amount(item.low_3d)}</strong></div><div><span>Range</span><strong>${amount(item.high_3d - item.low_3d)}</strong></div><div><span>Days to expiry</span><strong>${integer(item.calendar_days_left)}</strong></div></div>
    ${side("BUY", item.levels.BUY, true)}
    ${side("SELL", item.levels.SELL, false)}
    ${item.note ? `<p class="form-help">${h(item.note)}</p>` : ""}`;
}

function silverCardMarkup(strategy, data) {
  const plan = data?.session;
  const status = data?.session_status;
  const pill = sv.busy
    ? '<span class="status-pill building"><span class="spinner small"></span>Fetching data</span>'
    : status === "preview" ? '<span class="status-pill warn">Preview · not saved</span>'
      : status === "complete" ? '<span class="status-pill match">Saved session</span>'
        : '<span class="status-pill">No session yet</span>';
  const market = data?.market;
  const meta = data
    ? `Session ${dateLabel(data.as_of)}${plan?.data_as_of ? ` · Data through ${dateLabel(plan.data_as_of)}` : ""}${market ? ` · MCX ${market.is_open ? "open" : "closed"}` : ""}`
    : "Loading latest data…";
  const setups = plan
    ? `<div class="setup-grid silver-setup-grid">${plan.instruments.map((item) => `<article class="setup-card">${silverSetupMarkup(item, plan.order_lots)}</article>`).join("")}</div>`
    : `<div class="setup-empty">${data ? "Generate the session (00:00–08:00 IST) to see the levels." : ""}</div>`;
  return `
    <section class="strategy-panel" data-strategy-card="${h(strategy.id)}">
      <header class="strategy-panel-head">
        <span class="strategy-icon large">${h(strategy.icon)}</span>
        <div class="strategy-title"><h2>${h(strategy.name)}</h2><p>${h(strategy.description)}</p></div>
        <div class="strategy-meta">${pill}<small>${h(meta)}</small></div>
      </header>
      <div class="section-label">Potential setups</div>
      ${setups}
      <footer class="strategy-actions">
        <button class="primary-button" type="button" data-view="silver-overview">Open strategy →</button>
        <button class="secondary-button" type="button" data-view="silver-contracts">Contracts &amp; expiry</button>
        <button class="secondary-button" type="button" data-view="silver-backtest">Backtest / Live Test</button>
        <button class="secondary-button" type="button" data-view="silver-sessions">Session history</button>
      </footer>
    </section>`;
}

async function refreshSilverHome() {
  if (state.integrationSettings?.silver_enabled === false) return;
  state.silverHome = await request("/api/silver/dashboard").catch(() => state.silverHome || null);
}

/* ───────── Navigation ───────── */

function silverShowView(view) {
  const run = (promise) => promise.catch((error) => notify(error.message, "error"));
  if (view === "silver-holdings") run(refreshSilverHoldings());
  else if (view === "silver-contracts") run(refreshSilverContracts());
  else if (view === "silver-backtest") run(refreshSilverBacktest());
  else if (view === "silver-report") run(refreshSilverReport());
  else if (view === "silver-rules") {
    renderSilverTimings();
    run(refreshSilverEvents());
  }
  if (["silver-overview", "silver-sessions", "silver-market", "silver-rules"].includes(view) || !sv.dashboard) {
    run(refreshSilverDashboard());
  }
}

/* ───────── Overview, sessions, market data ───────── */

async function refreshSilverDashboard() {
  sv.dashboard = await request(`/api/silver/dashboard${sv.date ? `?date=${encodeURIComponent(sv.date)}` : ""}`);
  if (!sv.date) sv.date = sv.dashboard.as_of;
  renderSilverDashboard();
}

function renderSilverDashboard() {
  const data = sv.dashboard;
  if (!data) return;
  document.querySelector("#sv-date").value = data.as_of;
  renderSilverOverview(data);
  renderSilverSessions(data);
  renderSilverMarket(data);
  renderSilverSettings(data.settings);
  updateBreadcrumb();
}

function renderSilverOverview(data) {
  const plan = data.session;
  const day = data.selected_day;
  const warning = document.querySelector("#sv-calendar-warning");
  warning.hidden = day.is_trading_day && !day.special;
  if (!day.is_trading_day) {
    setText("#sv-calendar-title", "MCX is closed on this day");
    setText("#sv-calendar-detail", `${day.reason}. Next trading day: ${dateLabel(data.market.next_trading_day)}.`);
  } else if (day.special) {
    setText("#sv-calendar-title", "Special MCX session");
    setText("#sv-calendar-detail", `MCX trades ${day.open}–${day.close} IST on ${dateLabel(day.date)}.${day.note ? ` ${day.note}.` : ""}`);
  }
  const status = data.session_status;
  // Same states, wording and dot colours as the option strategies' Overview banner.
  setText("#sv-auto-title", sv.busy ? `Fetching MCX data from Dhan · ${dateLabel(data.as_of)}`
    : status === "complete" ? `Session saved · ${dateLabel(data.as_of)}`
      : status === "preview" ? `Review session preview · ${dateLabel(data.as_of)}`
        : data.last_error ? `Dhan refresh needs attention · ${dateLabel(data.as_of)}`
          : !day.is_trading_day ? "MCX is closed on this day" : `No session yet · ${dateLabel(data.as_of)}`);
  setText("#sv-auto-detail", sv.busy
    ? "Downloading MCX candles and contract data from Dhan. The page updates when it finishes."
    : status === "complete" ? `Saved Dhan market data through ${dateLabel(plan.data_as_of)}.`
      : status === "preview" ? `Data through ${dateLabel(plan.data_as_of)}. Nothing is stored until you confirm Save.`
        : data.last_error
          || (!day.is_trading_day
            ? `The next trading session is ${dateLabel(data.market.next_trading_day)}.`
            : `Created automatically from ${data.settings.session_window_start} IST${data.settings.auto_generate_session ? "" : " (automatic creation is off)"} once the previous MCX session has closed.`));
  document.querySelector("#sv-indicator").className = `automation-indicator ${
    status === "complete" ? "ready" : status === "preview" || data.last_error ? "waiting" : ""}`;
  document.querySelector("#sv-indicator").hidden = sv.busy;
  document.querySelector("#sv-spinner").hidden = !sv.busy;
  document.querySelector("#sv-generate").disabled = sv.busy || !day.is_trading_day || status === "complete";
  document.querySelector("#sv-generate").textContent = sv.busy ? "Fetching data…"
    : status === "preview" ? "Refresh preview" : "Generate session";
  // Same as the option Overview: the browser's print dialog saves this page as a PDF.
  document.querySelector("#sv-export-pdf").disabled = sv.busy || !plan;
  document.querySelector("#sv-save").hidden = status !== "preview";
  setText("#sv-status-label", status === "complete" ? "Saved session" : status === "preview" ? "Preview · not saved" : "");
  setText("#sv-snapshot-date", `Session: ${dateLabel(data.as_of)}${plan?.data_as_of ? ` · Data through: ${dateLabel(plan.data_as_of)}` : ""}`);
  const market = data.market;
  const metric = (label, glyph, value, note) => `<article class="metric-card"><div class="metric-label">${h(label)} ${svIcon(glyph)}</div><strong>${value}</strong><small>${h(note)}</small></article>`;
  setHtml("#sv-metrics", [
    metric("MCX now", "calendar", market.is_open ? "Open" : "Closed",
      market.is_trading_day ? `Today ${market.open}–${market.close} IST${market.special ? " (special)" : ""}` : market.note),
    metric("Session hours", "history", day.is_trading_day ? `${day.open}–${day.close}` : "Closed", `${dateLabel(data.as_of)} · IST`),
    metric("Entry start", "play", h(data.settings.entry_start_time), "Entries from this time"),
    metric("Next trading day", "calendar", h(dateLabel(market.next_trading_day, SHORT_DATE)), market.next_open ? `${market.next_open}–${market.next_close} IST` : ""),
  ].join(""));
  setHtml("#sv-setups", plan
    ? plan.instruments.map((item) => `<article class="setup-card">${silverSetupMarkup(item, plan.order_lots)}</article>`).join("")
    : `<article class="setup-card"><div class="setup-empty">${h(day.is_trading_day ? "Generate the session to see the contract and levels." : "No session on a day MCX is closed.")}</div></article>`);
  setHtml("#sv-holiday-list", data.upcoming_holidays.length
    ? data.upcoming_holidays.map((row) => `<div class="expiry-item"><strong>${h(dateLabel(row.date, SHORT_DATE))}</strong><small>${h(row.description || "Holiday")}</small></div>`).join("")
    : '<div class="expiry-item"><small>No upcoming holidays. Add or refresh them under Settings &amp; data → Holiday calendar.</small></div>');
}

function renderSilverSessions(data) {
  const rows = data.session_history || [];
  setText("#sv-session-count", `${rows.length} session${rows.length === 1 ? "" : "s"}`);
  setHtml("#sv-session-history", rows.length ? rows.map((row) => `
      <tr class="session-row" data-sv-open="${h(row.session_date)}">
        <td><button class="history-open" type="button" data-sv-open="${h(row.session_date)}">${h(dateLabel(row.session_date))}</button></td>
        <td>${h(dateLabel(row.data_as_of))}</td>
        <td>${row.status === "complete" ? "Saved" : "Preview · memory only"}</td>
        <td class="history-actions">
          ${row.status === "complete"
            ? `<button class="history-delete" type="button" data-sv-delete="${h(row.session_date)}">Delete</button>`
            : ""}
        </td>
      </tr>`).join("") : svEmpty(4, "No sessions saved yet. A preview appears here after Dhan data is fetched."));
}

function renderSilverMarket(data) {
  const market = data.market;
  const rows = [
    ["Today", market.is_trading_day ? `${market.open}–${market.close} IST${market.special ? ` · ${market.note}` : ""}` : market.note],
    ["Market now", market.is_open ? "Open" : "Closed"],
    ["US daylight saving", market.us_dst ? "Yes · MCX closes 23:30" : "No · MCX closes 23:55"],
    ["Next trading day", `${dateLabel(market.next_trading_day)} · ${market.next_open || "—"}–${market.next_close || "—"}`],
  ];
  setHtml("#sv-market-status", rows.map(([label, value]) => `<div class="reference-row"><span>${h(label)}</span><strong>${h(value)}</strong></div>`).join(""));
  const plan = data.session;
  const ready = (plan?.instruments || []).filter((item) => item.levels);
  setHtml("#sv-reference-levels", ready.length
    ? ready.map((item) => `<div class="reference-row"><span>${h(item.symbol)} · ${h(item.contract.label)}</span><strong>3DHH ${amount(item.high_3d)} · 3DLL ${amount(item.low_3d)}</strong></div>`).join("")
    : '<div class="reference-row"><span>No session</span><strong>Generate the session first</strong></div>');
  const bars = ready.flatMap((item) => (item.bars || []).map((bar) => ({ ...bar, symbol: item.symbol, contract: item.contract.label })));
  setHtml("#sv-bars-body", bars.length ? bars.map((bar) => `<tr><td>${h(bar.symbol)}</td><td>${h(bar.contract)}</td><td>${h(dateLabel(bar.date))}</td><td class="num">${amount(bar.high)}</td><td class="num">${amount(bar.low)}</td></tr>`).join("") : svEmpty(5, "No session data yet."));
}

async function silverGenerate() {
  sv.busy = true;
  renderSilverDashboard();
  try {
    await request("/api/silver/session/generate", { method: "POST", body: JSON.stringify({ session_date: sv.date || null }) });
    notify("Silver preview created. Review it, then Confirm & save.");
  } catch (error) {
    notify(error.message, "error");
  } finally {
    sv.busy = false;
    await refreshSilverDashboard().catch(quietError);
  }
}

async function silverSave() {
  try {
    const result = await request("/api/silver/session/save", { method: "POST", body: JSON.stringify({ session_date: sv.date }) });
    notify(result.already_exists ? "This session was already saved." : "Silver session saved.");
    await refreshSilverDashboard();
  } catch (error) {
    notify(error.message, "error");
  }
}

/* ───────── Contracts ───────── */

async function refreshSilverContracts() {
  sv.contracts = await request("/api/silver/contracts");
  renderSilverContracts();
}

function renderSilverContracts() {
  const data = sv.contracts;
  setText("#sv-contracts-note", `Session ${dateLabel(data.session_date)} · ${data.last_sync_at ? `Expiry dates fetched from Dhan ${dateLabel(data.last_sync_at)} ${svTime(data.last_sync_at)}` : "Not fetched from Dhan yet: dates shown follow the MCX expiry rule"} · Roll when ${data.rollover_trading_days} or fewer trading days remain.`);
  setHtml("#sv-contracts", data.instruments.map((item) => `
    <article class="panel table-panel">
      <div class="panel-heading"><div><div><h2>${h(item.description)} · ${h(item.symbol)}</h2><p>Lot ${integer(item.lot_size)} kg${item.enabled ? "" : " · switched off in Strategy rules"}${item.error ? ` · ${h(item.error)}` : ""}</p></div></div>${item.chosen ? `<span class="status-pill match">Trading ${h(item.chosen.label)}${item.rolled ? " (rolled)" : ""}</span>` : ""}</div>
      <div class="table-wrap"><table><thead><tr><th>Contract</th><th>Expiry (end) date</th><th class="num">Trading days left</th><th class="num">Calendar days</th><th>Security ID</th><th>Source</th></tr></thead><tbody>
        ${item.contracts.map((row) => `<tr${item.chosen && row.expiry === item.chosen.expiry ? ' class="selected-row"' : ""}><td>${h(row.label)}</td><td>${h(dateLabel(row.expiry))}</td><td class="num">${integer(row.trading_days_left)}</td><td class="num">${integer(row.calendar_days_left)}</td><td>${h(row.security_id || "—")}</td><td>${row.source === "dhan" ? "Dhan instrument master" : "MCX expiry rule"}</td></tr>`).join("") || svEmpty(6, "No contracts.")}
      </tbody></table></div>
    </article>`).join(""));
}

/* ───────── Holdings / live ───────── */

async function refreshSilverHoldings() {
  const [live, holdings] = await Promise.all([request("/api/silver/live"), request("/api/silver/holdings")]);
  sv.live = live;
  sv.holdings = holdings;
  renderSilverHoldings();
}

function silverTradeRow(trade) {
  const [label, tone] = svTradeState(trade);
  const mark = trade.exit_price ?? trade.last_price;
  return `<tr><td>${h(trade.symbol)}</td><td>${svSide(trade.side, true)}</td><td>${h(trade.contract)}</td><td class="num">${svLots(trade)}</td>
    <td class="num">${amount(trade.entry_level)}</td><td class="num">${amount(trade.target)}</td><td class="num">${amount(trade.stop)}</td>
    <td><span class="outcome-badge ${tone}">${h(label)}</span></td><td>${h(svTime(trade.entry_time))}</td>
    <td class="num">${amount(mark)}</td><td class="num ${svTone(trade.pnl_points)}">${trade.entry_time ? svSigned(trade.pnl_points) : "—"}</td><td class="num ${svTone(trade.pnl)}">${trade.entry_time ? money(trade.pnl) : "—"}</td></tr>`;
}

function silverEntryRow(row) {
  const [name, tone] = SILVER_OUTCOMES[row.outcome] || [row.outcome, "idle"];
  const label = row.outcome === "session_close" ? row.outcome_label || name : name; // "Expired" at contract expiry
  const planned = `Planned stop loss ${amount(row.stop)}`;
  const through = row.tsl_as_of ? `Data through ${dateLabel(row.tsl_as_of)}` : "TSL at entry";
  return `<tr><td>${h(dateLabel(row.session_date, SHORT_DATE))}</td><td>${h(row.symbol)}</td><td>${svSide(row.side)}</td><td>${h(row.contract)}</td><td class="num">${svLots(row)}</td>
    <td class="num">${amount(row.entry_level)}</td><td class="num">${amount(row.target)}</td><td class="num" title="${h(through)}">${amount(row.daily_tsl)}</td><td class="num" title="${h(planned)}">${amount(row.active_stop)}</td>
    <td><span class="outcome-badge ${tone}">${h(label)}</span></td><td class="num">${amount(row.exit_price ?? row.last_price)}</td>
    <td class="num ${svTone(row.pnl_points)}">${svSigned(row.pnl_points)}</td><td class="num ${svTone(row.pnl)}">${money(row.pnl)}</td></tr>`;
}

function renderSilverHoldings() {
  const live = sv.live;
  const trades = live.trades || [];
  const market = live.market || {};
  setText("#sv-h-status", market.is_open ? `MCX open · ${dateLabel(live.session_date, SHORT_DATE)}` : `MCX closed · ${dateLabel(live.session_date, SHORT_DATE)}`);
  document.querySelector("#sv-h-state").classList.toggle("is-live", Boolean(market.is_open));
  const warning = document.querySelector("#sv-h-warning");
  const warnings = [...(live.warnings || []), ...(live.message ? [live.message] : [])];
  warning.hidden = !warnings.length;
  warning.textContent = warnings.join(" ");
  const summary = live.summary || {};
  setHtml("#sv-h-metrics", [
    kpi("Setups", integer(summary.setups || 0), dateLabel(live.session_date)),
    kpi("Entries", integer(summary.entries || 0), `${integer(summary.closed || 0)} closed`),
    kpi("Wins / losses", `${summary.wins || 0} / ${summary.losses || 0}`, summary.win_rate == null ? "" : `${summary.win_rate}% win rate`),
    kpi("Session P&L", money(summary.pnl || 0), "Lots from Strategy rules", svTone(summary.pnl || 0)),
  ].join(""));
  setHtml("#sv-h-setups", trades.length ? trades.map(silverTradeRow).join("") : svEmpty(12, live.message || "No setups for this session."));
  const keys = trades.map((trade) => `${trade.symbol}|${trade.side}`);
  if (!keys.includes(sv.liveKey)) sv.liveKey = keys[0] || "";
  setHtml("#sv-h-pick", trades.map((trade) => {
    const key = `${trade.symbol}|${trade.side}`;
    return `<button type="button" class="${key === sv.liveKey ? "active" : ""}" data-sv-pick="${h(key)}">${h(trade.symbol)} ${svSide(trade.side)}</button>`;
  }).join(""));
  renderSilverChart();
  const entries = sv.holdings?.entries || [];
  setText("#sv-h-count", `${entries.length} holding${entries.length === 1 ? "" : "s"}`);
  setHtml("#sv-h-body", entries.length ? entries.map(silverEntryRow).join("") : svEmpty(13, "No open holdings, and none completed today."));
}

function renderSilverChart() {
  const live = sv.live;
  const trade = (live?.trades || []).find((item) => `${item.symbol}|${item.side}` === sv.liveKey);
  const badge = document.querySelector("#sv-h-badge");
  if (!trade) {
    setText("#sv-h-title", "Setup chart");
    setText("#sv-h-subtitle", live?.message || "No setup to chart.");
    badge.textContent = "—";
    badge.className = "outcome-badge";
    if (chartsAvailable() && state.charts.silverLive) state.charts.silverLive.setTrade([], null, { title: "", emptyMessage: "No setup to chart." });
    return;
  }
  const [label, tone] = svTradeState(trade);
  setText("#sv-h-title", `${trade.contract} · ${trade.side}`);
  setText("#sv-h-subtitle", `Session ${dateLabel(trade.session_date)} · 1-minute MCX candles`);
  badge.textContent = label;
  badge.className = `outcome-badge ${tone}`;
  if (!chartsAvailable()) return;
  if (!state.charts.silverLive) state.charts.silverLive = new KryllixCharts.TradeChart(document.querySelector("#sv-h-chart"));
  state.charts.silverLive.setTrade(live.candles?.[trade.security_id] || [], {
    ...trade, entry: trade.entry_level, option_type: trade.side, action: trade.side,
    // One marker pair per lot group, so a target exit shows while stop-only lots still run.
    entries: trade.entry_time && Object.keys(trade.legs || {}).length > 1
      ? Object.entries(trade.legs).map(([name, leg], index) => ({
        sequence: index + 1, entry_time: trade.entry_time, entry_price: trade.entry_price,
        exit_time: leg.exit_time, exit_price: leg.exit_price, pnl: leg.pnl, status: leg.status,
        exit_reason: leg.exit_reason ? `${leg.lots} lot${leg.lots === 1 ? "" : "s"} ${leg.exit_reason}` : null,
      }))
      : undefined,
  }, {
    key: `silver|${trade.session_date}|${sv.liveKey}`,
    title: `${trade.contract} ${trade.side}`,
    emptyMessage: "No 1-minute candles are available for this contract yet.",
  });
}

/* ───────── Backtest ───────── */

async function refreshSilverBacktest() {
  sv.backtest = await request("/api/silver/backtest");
  if (!document.querySelector("#sv-bt-from").value) setSilverRange(30);
  if (sv.backtest.latest) renderSilverBacktest(sv.backtest.latest);
}

function setSilverRange(days) {
  const to = new Date();
  const from = new Date();
  from.setDate(to.getDate() - Number(days));
  const iso = (value) => `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
  document.querySelector("#sv-bt-from").value = iso(from);
  document.querySelector("#sv-bt-to").value = iso(to);
}

function renderSilverBacktest(run, label = "Backtest") {
  const summary = run.summary || {};
  setText("#sv-bt-note", `${label} ${dateLabel(run.from)} – ${dateLabel(run.to)} · run ${dateLabel(run.created_at)} ${svTime(run.created_at)}`);
  setHtml("#sv-bt-metrics", [
    kpi("Sessions", integer((run.sessions || []).length), "MCX trading days"),
    kpi("Entries", integer(summary.entries || 0), `${integer(summary.setups || 0)} setups`),
    kpi("Wins / losses", `${summary.wins || 0} / ${summary.losses || 0}`, summary.win_rate == null ? "" : `${summary.win_rate}% win rate`),
    kpi("Total P&L", money(summary.pnl || 0), "Lots from Strategy rules, gross", svTone(summary.pnl || 0)),
  ].join(""));
  setHtml("#sv-bt-symbols", (run.by_symbol || []).map((row) => `<tr><td>${h(row.symbol)}</td><td class="num">${integer(row.setups)}</td><td class="num">${integer(row.entries)}</td><td class="num">${integer(row.wins)}</td><td class="num">${integer(row.losses)}</td><td class="num">${row.win_rate == null ? "—" : `${row.win_rate}%`}</td><td class="num ${svTone(row.pnl)}">${money(row.pnl)}</td></tr>`).join("") || svEmpty(7, "No instruments."));
  const trades = (run.trades || []).filter((trade) => trade.entry_time);
  setText("#sv-bt-count", `${trades.length} trade${trades.length === 1 ? "" : "s"}`);
  setHtml("#sv-bt-trades", trades.length ? trades.map((trade) => {
    const [result, tone] = svTradeState(trade);
    return `<tr><td>${h(dateLabel(trade.session_date, SHORT_DATE))}</td><td>${h(trade.symbol)}</td><td>${svSide(trade.side)}</td><td>${h(trade.contract)}</td><td class="num">${svLots(trade)}</td><td class="num">${amount(trade.entry_level)}</td><td class="num">${amount(trade.target)}</td><td class="num">${amount(trade.stop)}</td><td>${h(svTime(trade.entry_time))}</td><td><span class="outcome-badge ${tone}">${h(result)}</span></td><td class="num">${amount(trade.exit_price ?? trade.last_price)}</td><td class="num ${svTone(trade.pnl_points)}">${svSigned(trade.pnl_points)}</td><td class="num ${svTone(trade.pnl)}">${money(trade.pnl)}</td></tr>`;
  }).join("") : svEmpty(13, "No entries were triggered in this range."));
  setHtml("#sv-bt-sessions", (run.sessions || []).map((session) => `<tr><td>${h(dateLabel(session.session_date))}</td><td>${(session.instruments || []).map((item) => `${h(item.symbol)}: ${item.levels ? h(item.contract || "") + (item.rolled ? " (rolled)" : "") : `<em>${h(item.note || item.status)}</em>`}`).join("<br>")}</td><td class="num ${svTone(session.pnl)}">${session.pnl == null ? "—" : money(session.pnl)}</td></tr>`).join("") || svEmpty(3, "No sessions."));
}

async function runSilverBacktest(event) {
  event.preventDefault();
  const button = document.querySelector("#sv-run-backtest");
  button.disabled = true;
  setText("#sv-bt-note", "Running the backtest with Dhan candles…");
  try {
    const result = await request("/api/silver/backtest", {
      method: "POST",
      body: JSON.stringify({ from: document.querySelector("#sv-bt-from").value, to: document.querySelector("#sv-bt-to").value }),
    });
    renderSilverBacktest(result);
    notify("Silver backtest complete.");
  } catch (error) {
    setText("#sv-bt-note", error.message);
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function runSilverLiveTest() {
  try {
    const live = await request("/api/silver/live");
    sv.live = live;
    if (!live.trades?.length) {
      notify(live.message || "No setups for today's session yet.", "error");
      return;
    }
    renderSilverBacktest({
      from: live.session_date, to: live.session_date, created_at: new Date().toISOString(),
      sessions: [{ session_date: live.session_date, instruments: live.plan?.instruments || [], pnl: live.summary.pnl }],
      trades: live.trades, summary: live.summary,
      by_symbol: [...new Set(live.trades.map((trade) => trade.symbol))].map((symbol) => {
        const rows = live.trades.filter((trade) => trade.symbol === symbol && trade.entry_time);
        const closed = rows.filter((trade) => trade.status === "closed");
        const wins = closed.filter((trade) => trade.pnl > 0).length;
        return { symbol, setups: live.trades.filter((trade) => trade.symbol === symbol).length, entries: rows.length, wins,
          losses: closed.filter((trade) => trade.pnl < 0).length, win_rate: closed.length ? Math.round(1000 * wins / closed.length) / 10 : null,
          pnl: rows.reduce((total, trade) => total + trade.pnl, 0) };
      }),
    }, "Live test");
  } catch (error) {
    notify(error.message, "error");
  }
}

/* ───────── Report ───────── */

async function refreshSilverReport() {
  const from = document.querySelector("#sv-rp-from").value;
  const to = document.querySelector("#sv-rp-to").value;
  const query = new URLSearchParams();
  if (from) query.set("from", from);
  if (to) query.set("to", to);
  sv.report = await request(`/api/silver/report?${query}`);
  document.querySelector("#sv-report-export").href = `/api/silver/report/export?${query}`;
  const report = sv.report;
  const summary = report.summary;
  setHtml("#sv-rp-metrics", [
    kpi("Entries", integer(summary.entries), `${integer(summary.open)} open`),
    kpi("Wins / losses", `${summary.wins} / ${summary.losses}`, summary.win_rate == null ? "" : `${summary.win_rate}% win rate`),
    kpi("Total P&L", money(summary.pnl), "Lots from Strategy rules, gross", svTone(summary.pnl)),
    kpi("Trading days", integer(report.daily.length), "With at least one entry"),
  ].join(""));
  setHtml("#sv-rp-symbols", report.by_symbol.map((row) => `<tr><td>${h(row.symbol)}</td><td class="num">${integer(row.entries)}</td><td class="num">${integer(row.wins)}</td><td class="num">${integer(row.losses)}</td><td class="num ${svTone(row.pnl)}">${money(row.pnl)}</td></tr>`).join("") || svEmpty(5, "No entries yet."));
  setText("#sv-rp-count", `${report.entries.length} entr${report.entries.length === 1 ? "y" : "ies"}`);
  setHtml("#sv-rp-body", report.entries.length ? report.entries.map(silverEntryRow).join("") : svEmpty(13, "No entries in this range."));
}

/* ───────── Rules: settings, holidays, events ───────── */

function renderSilverSettings(settings) {
  if (!settings || document.querySelector("#sv-settings-form").contains(document.activeElement)) return;
  document.querySelector("#sv-window-start").value = settings.session_window_start;
  document.querySelector("#sv-window-end").value = settings.session_window_end;
  document.querySelector("#sv-entry-start").value = settings.entry_start_time;
  document.querySelector("#sv-auto-generate").checked = settings.auto_generate_session;
  document.querySelector("#sv-auto-save").checked = settings.auto_save_session;
  setHtml("#sv-symbols", Object.entries(settings.instruments).map(([symbol, spec]) =>
    `<button type="button" class="${settings.symbols.includes(symbol) ? "active" : ""}" data-sv-symbol="${h(symbol)}" title="${h(spec.description)} · lot ${spec.lot_size} kg · ${spec.months.join(", ")}">${h(symbol)}</button>`).join(""));
  renderSilverLots(settings.order_lots);
  setHtml("#sv-playbook", [
    ["Entry buffer", `${settings.entry_buffer_pct}% beyond 3DHH / 3DLL`],
    ["Target", `${settings.target_pct}% from entry`],
    ["Main stop loss (MSL)", `${settings.msl_pct}% from entry`],
    ["Trailing stop loss (TSL)", `Opposite 3-day extreme ± ${settings.tsl_buffer_pct}%`],
    ["Look-back", `${settings.lookback_sessions} completed sessions`],
    ["Contract roll", `${settings.rollover_trading_days} or fewer trading days to expiry`],
  ].map(([label, value]) => `<div><span>${h(label)}</span><strong>${h(value)}</strong></div>`).join(""));
}

function renderSilverLots(orderLots) {
  if (!orderLots || document.querySelector("#sv-lots-form").contains(document.activeElement)) return;
  document.querySelectorAll("[data-sv-lots-side]").forEach((box) => {
    const plan = orderLots[box.dataset.svLotsSymbol]?.[box.dataset.svLotsSide];
    if (!plan) return;
    box.querySelectorAll("[data-sv-lots]").forEach((input) => { input.value = plan[input.dataset.svLots]; });
    checkSilverLots(box);
  });
}

function readSilverLots(box) {
  return Object.fromEntries([...box.querySelectorAll("[data-sv-lots]")].map((input) => [input.dataset.svLots, Number(input.value)]));
}

function checkSilverLots(box) {
  const plan = readSilverLots(box);
  const ok = plan.lots >= 1 && plan.target_and_stop + plan.stop_only === plan.lots;
  const note = box.querySelector("[data-sv-lots-check]");
  note.textContent = ok
    ? `${plan.target_and_stop} with target + ${plan.stop_only} stop-only = ${plan.lots} lot${plan.lots === 1 ? "" : "s"}`
    : `${plan.target_and_stop} + ${plan.stop_only} must equal ${plan.lots} lot${plan.lots === 1 ? "" : "s"}`;
  note.classList.toggle("bad", !ok);
  return ok;
}

async function saveSilverSettings(payload, message) {
  try {
    const settings = await request("/api/silver/settings", { method: "POST", body: JSON.stringify(payload) });
    if (sv.dashboard) sv.dashboard.settings = settings;
    document.activeElement?.blur?.();
    renderSilverSettings(settings);
    notify(message);
  } catch (error) {
    notify(error.message, "error");
    if (sv.dashboard) renderSilverSettings(sv.dashboard.settings);
  }
}

function renderSilverTimings() {
  setHtml("#sv-timings", [
    ["Morning session", "Mon–Fri 09:00–17:00 IST"],
    ["Evening session", "Mon–Fri from 17:00 IST"],
    ["Close (US daylight saving)", "23:30 IST · Mar–Nov"],
    ["Close (US standard time)", "23:55 IST · Nov–Mar"],
  ].map(([label, value]) => `<div><span>${h(label)}</span><strong>${h(value)}</strong></div>`).join(""));
}

async function refreshSilverEvents() {
  sv.events = await request("/api/silver/events");
  const labels = { generate: "Session preview", save: "Session saved", contract_sync: "Contract refresh" };
  setHtml("#sv-events-body", sv.events.events.length ? sv.events.events.map((row) => `<tr><td>${h(dateLabel(row.created_at, SHORT_DATE))} ${h(svTime(row.created_at))}</td><td>${h(labels[row.action] || row.action)}</td><td>${h(row.session_date ? dateLabel(row.session_date, SHORT_DATE) : "—")}</td><td>${row.trigger === "automatic" ? "Automatic" : "Manual"}</td><td><span class="outcome-badge ${row.outcome === "done" ? "win" : row.outcome === "failed" ? "loss" : "idle"}">${row.outcome === "done" ? "Done" : row.outcome === "failed" ? "Failed" : h(row.outcome)}</span></td><td>${h(row.message)}</td></tr>`).join("") : svEmpty(6, "No automation events yet."));
}

/* ───────── Events ───────── */

document.querySelector("#sv-date").addEventListener("change", (event) => {
  sv.date = event.currentTarget.value;
  refreshSilverDashboard().catch((error) => notify(error.message, "error"));
});
document.querySelector("#sv-generate").addEventListener("click", silverGenerate);
document.querySelector("#sv-save").addEventListener("click", silverSave);
document.querySelector("#sv-export-pdf").addEventListener("click", () => window.print());
document.querySelector("#sv-session-history").addEventListener("click", async (event) => {
  const remove = event.target.closest("[data-sv-delete]");
  if (remove) {
    const sessionDate = remove.dataset.svDelete;
    if (!window.confirm(
      `Delete the saved session for ${dateLabel(sessionDate)}? Its recorded entries will be removed. Contracts, market candles and completed backtest results will remain.`,
    )) return;
    remove.disabled = true;
    try {
      await request(`/api/silver/sessions/${encodeURIComponent(sessionDate)}`, { method: "DELETE" });
      await refreshSilverDashboard();
      notify(`Saved session for ${dateLabel(sessionDate)} deleted.`);
    } catch (error) {
      remove.disabled = false;
      notify(error.message, "error");
    }
    return;
  }
  const open = event.target.closest("[data-sv-open]");
  if (open) {
    sv.date = open.dataset.svOpen;
    showView("silver-overview");
  }
});
document.querySelector("#sv-contracts-refresh").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const result = await request("/api/silver/contracts/refresh", { method: "POST", body: "{}" });
    notify(`Loaded ${result.count} silver contracts and their expiry dates from Dhan.`);
    await refreshSilverContracts();
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
document.querySelector("#sv-h-refresh").addEventListener("click", () => refreshSilverHoldings().catch((error) => notify(error.message, "error")));
document.querySelector("#sv-h-pick").addEventListener("click", (event) => {
  const button = event.target.closest("[data-sv-pick]");
  if (!button) return;
  sv.liveKey = button.dataset.svPick;
  document.querySelectorAll("#sv-h-pick [data-sv-pick]").forEach((item) => item.classList.toggle("active", item === button));
  renderSilverChart();
});
document.querySelector("#sv-backtest-form").addEventListener("submit", runSilverBacktest);
document.querySelector("#sv-run-live").addEventListener("click", runSilverLiveTest);
document.querySelector("#view-silver-backtest").addEventListener("click", (event) => {
  const button = event.target.closest("[data-sv-range]");
  if (button) setSilverRange(button.dataset.svRange);
});
document.querySelector("#sv-report-form").addEventListener("submit", (event) => {
  event.preventDefault();
  refreshSilverReport().catch((error) => notify(error.message, "error"));
});
document.querySelector("#sv-settings-form").addEventListener("submit", (event) => {
  event.preventDefault();
  saveSilverSettings({
    session_window_start: document.querySelector("#sv-window-start").value,
    session_window_end: document.querySelector("#sv-window-end").value,
    entry_start_time: document.querySelector("#sv-entry-start").value,
  }, "Silver times saved.");
});
document.querySelector("#sv-lots-form").addEventListener("input", (event) => {
  const input = event.target.closest("[data-sv-lots]");
  if (!input) return;
  const box = input.closest("[data-sv-lots-side]");
  const field = (name) => box.querySelector(`[data-sv-lots="${name}"]`);
  const lots = Math.max(0, Number(field("lots").value) || 0);
  // Keep the split adding up: the field not being edited absorbs the difference.
  if (input.dataset.svLots === "stop_only") field("target_and_stop").value = Math.max(0, lots - (Number(input.value) || 0));
  else field("stop_only").value = Math.max(0, lots - (Number(field("target_and_stop").value) || 0));
  checkSilverLots(box);
});
document.querySelector("#sv-lots-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const boxes = [...document.querySelectorAll("[data-sv-lots-side]")];
  if (!boxes.every(checkSilverLots)) {
    notify("For each instrument and side, lots with target and stop loss plus lots with only stop loss must equal the lots ordered.", "error");
    return;
  }
  const orderLots = {};
  boxes.forEach((box) => { (orderLots[box.dataset.svLotsSymbol] ||= {})[box.dataset.svLotsSide] = readSilverLots(box); });
  saveSilverSettings({ order_lots: orderLots }, "Lots saved. They apply to the next generated session.");
});
["sv-auto-generate", "sv-auto-save"].forEach((id) => document.querySelector(`#${id}`).addEventListener("change", (event) => {
  const toggle = event.currentTarget;
  saveSilverSettings({ [toggle.name]: toggle.checked }, toggle.checked ? "Turned on." : "Turned off.");
}));
document.querySelector("#sv-symbols").addEventListener("click", (event) => {
  const button = event.target.closest("[data-sv-symbol]");
  if (!button || !sv.dashboard) return;
  const current = new Set(sv.dashboard.settings.symbols);
  if (current.has(button.dataset.svSymbol)) current.delete(button.dataset.svSymbol);
  else current.add(button.dataset.svSymbol);
  saveSilverSettings({ symbols: [...current] }, "Instruments saved. They apply to the next generated session.");
});
document.addEventListener("click", (event) => {
  if (!event.target.closest("[data-sv-holidays]")) return;
  showView("settings");
  selectSettingsTab("calendar");
});
