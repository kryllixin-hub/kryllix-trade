/* Gainzalgo Stock Intraday: pages for stock selection, paper trades, backtest and rules.
   Loaded after app.js and relies on its globals (state, request, h, money, notify, ...). */

const STOCK_STRATEGY_ID = "gainzalgo-stock-intraday";
const STOCK_PHASES = {
  pre_open: ["Pre-open", "wait"],
  selecting: ["Selecting", "wait"],
  ranking: ["Ranking", "wait"],
  trading: ["Trading", "match"],
  finished: ["Day complete", ""],
  closed: ["Market closed", ""],
  history: ["Past session", ""],
  no_data: ["No data", ""],
};
const STOCK_SOURCES = { auto: "Auto pick", manual: "Manual", both: "Auto + manual" };
const STOCK_FILTERS = [["all", "All"], ["long", "Long"], ["short", "Short"], ["win", "Wins"], ["loss", "Losses"], ["open", "Open"]];
const compactNumber = new Intl.NumberFormat("en-IN", { notation: "compact", maximumFractionDigits: 2 });

const stockState = {
  overview: null,
  picksView: null,
  settings: null,
  defaults: null,
  explorers: {
    paper: { data: null, filter: "all", selected: null, chart: null, equity: null },
    backtest: { data: null, filter: "all", selected: null, chart: null, equity: null },
  },
  backtestRun: null,
  backtestTimer: null,
  backtestLimit: 31,
  backtestThrough: "",
  paperLoading: false,
  backtestPolling: false,
};

function stockSidePill(side) {
  return `<span class="leg-pill ${side === "long" ? "long" : "short"}">${side === "long" ? "LONG" : "SHORT"}</span>`;
}

function stockTone(trade) {
  if (trade.status === "open") return "open";
  return trade.pnl > 0 ? "win" : trade.pnl < 0 ? "loss" : "idle";
}

function stockOutcome(trade) {
  return trade.status === "open" ? "Open" : trade.exit_reason || "Closed";
}

function stockTime(value) {
  return value ? clockTime(value).slice(0, 5) : "—";
}

function stockTradeKey(kind, trade) {
  return `${kind}|${trade.session_date}|${trade.symbol}|${trade.sequence}`;
}

function stockBusy(button, work) {
  button.disabled = true;
  return work().finally(() => { button.disabled = false; });
}

function stockPost(path, body) {
  return request(path, { method: "POST", body: JSON.stringify(body) });
}

function stockFail(error) {
  notify(error.message, "error");
}

/* ───────── Overview ───────── */

async function refreshStockOverview(date) {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  const data = await request(`/api/stock/overview${query}`);
  if (date) {
    stockState.picksView = data;
    renderStockPicks();
    return data;
  }
  stockState.overview = data;
  stockState.picksView = null;
  stockState.settings = data.settings;
  renderStockOverview();
  renderStockPicks();
  return data;
}

function stockPhaseNote(overview) {
  const { phase, settings, status } = overview;
  const notes = {
    pre_open: `The market opens at 09:15 IST. Stocks are ranked at ${settings.selection_time}.`,
    selecting: `Collecting opening candles. Stocks are ranked at ${settings.selection_time}.`,
    ranking: "Ranking is due. If this persists, check the Dhan connection under Settings & data.",
    trading: "Live quotes and paper P&L refresh about every 10 seconds. Entries/exits use completed strategy candles.",
    finished: `Day complete. Open paper trades were squared off at ${settings.square_off_time}.`,
    closed: `${overview.calendar_reason || "NSE is closed"}; showing the latest session.`,
    history: "A past session, read-only.",
    no_data: "No stock data was recorded for this session.",
  };
  let note = notes[phase] || "";
  if (status.last_error) note += ` Last error: ${status.last_error}`;
  else if (!status.dhan_connected) note += " Dhan is not connected: add credentials under Settings & data.";
  return note;
}

function renderStockOverview() {
  const overview = stockState.overview;
  if (!overview) return;
  const { summary, active, trades, settings } = overview;
  const [phaseLabel] = STOCK_PHASES[overview.phase] || ["—"];
  setText("#stock-overview-sub", `Session ${dateLabel(overview.session_date)} · ${stockPhaseNote(overview)}`);
  const manual = active.filter((item) => item.source !== "auto").length;
  setHtml("#stock-overview-kpis", [
    kpi("Status", phaseLabel, overview.status.auto_run ? "Automatic paper trading is on" : "Automatic paper trading is off"),
    kpi("Stocks in play", integer(active.length), `${active.length - manual} auto · ${manual} manual`),
    kpi("Trades", integer(summary.trades), `${summary.open} open · ${summary.closed} closed`),
    kpi("Win rate", summary.win_rate == null ? "—" : `${summary.win_rate}%`, `${summary.wins} wins · ${summary.losses} losses`),
    kpi("Gross P&L", money(summary.gross_pnl), `${integer(settings.quantity)} shares per trade`, pnlClass(summary.gross_pnl)),
  ].join(""));
  setText("#stock-active-count", `${active.length} stock${active.length === 1 ? "" : "s"}`);
  setText("#stock-active-sub", `Top ${settings.top_n} ranked at ${settings.selection_time} plus your manual watchlist.`);
  setHtml("#stock-active-body", active.length
    ? active.map((item) => `<tr>
      <td><strong>${h(item.symbol)}</strong></td>
      <td>${h(STOCK_SOURCES[item.source] || item.source)}</td>
      <td class="num">${item.rank ?? "—"}</td>
      <td class="num">${item.turnover == null ? "—" : `₹${compactNumber.format(item.turnover)}`}</td>
      <td class="num">${item.volatility_pct == null ? "—" : `${item.volatility_pct.toFixed(2)}%`}</td>
      <td class="num">${amount(item.last_price)}</td>
      <td class="num">${integer(item.trades)}</td>
      <td>${item.open ? '<i class="tone open">Open</i>' : "Flat"}</td>
      <td class="num ${pnlClass(item.pnl)}">${money(item.pnl)}</td>
      <td><button class="link-button" type="button" data-stock-chart="${h(item.symbol)}">View chart</button></td>
    </tr>`).join("")
    : '<tr><td colspan="10" class="empty-cell">No stocks are selected yet. They are ranked at the selection time on trading days.</td></tr>');
  setText("#stock-trades-count", `${trades.length} trade${trades.length === 1 ? "" : "s"}`);
  setHtml("#stock-overview-trades", trades.length
    ? trades.map((trade) => `<tr>
      <td>${h(stockTime(trade.entry_time))}</td>
      <td><strong>${h(trade.symbol)}</strong></td>
      <td>${stockSidePill(trade.side)}</td>
      <td class="num">${amount(trade.entry_price)}</td>
      <td class="num">${amount(trade.stop)}</td>
      <td class="num">${amount(trade.target)}</td>
      <td>${trade.status === "open" ? "—" : h(stockTime(trade.exit_time))}</td>
      <td class="num">${trade.status === "open" ? `${amount(trade.last_price)} <small>mark</small>` : amount(trade.exit_price)}</td>
      <td><i class="tone ${stockTone(trade)}">${h(stockOutcome(trade))}</i></td>
      <td class="num ${pnlClass(trade.pnl)}">${money(trade.pnl)}</td>
    </tr>`).join("")
    : '<tr><td colspan="10" class="empty-cell">No paper trades yet for this session.</td></tr>');
}

function stockStrategyCardMarkup(strategy) {
  const overview = stockState.overview;
  const [phaseLabel, phaseTone] = overview ? STOCK_PHASES[overview.phase] || ["—", ""] : ["Loading…", ""];
  const refs = overview
    ? [
      ["Status", phaseLabel],
      ["Stocks in play", integer(overview.active.length)],
      ["Trades", integer(overview.summary.trades)],
      ["Gross P&L", money(overview.summary.gross_pnl)],
    ].map(([label, value]) => `<div><span>${h(label)}</span><strong>${h(value)}</strong></div>`).join("")
    : "";
  const chips = overview?.active.length
    ? `<div class="stock-chips">${overview.active.map((item) =>
      `<span class="stock-chip${item.open ? " open" : ""}" title="${h(STOCK_SOURCES[item.source] || "")}">${h(item.symbol)}</span>`).join("")}</div>`
    : '<p class="form-help">Stocks are ranked at the selection time on trading days; none are selected yet.</p>';
  return `
    <section class="strategy-panel" data-strategy-card="${h(strategy.id)}">
      <header class="strategy-panel-head">
        <span class="strategy-icon large">${h(strategy.icon)}</span>
        <div class="strategy-title"><h2>${h(strategy.name)}</h2><p>${h(strategy.description)}</p></div>
        <div class="strategy-meta"><span class="status-pill ${phaseTone}">${h(phaseLabel)}</span><small>${overview ? `Session ${h(dateLabel(overview.session_date))} · paper trading` : "Loading latest data…"}</small></div>
      </header>
      ${refs ? `<div class="ref-strip">${refs}</div>` : ""}
      <div class="section-label">Stocks in play</div>
      ${chips}
      <footer class="strategy-actions">
        <button class="primary-button" type="button" data-view="stock-overview">Open strategy →</button>
        <button class="secondary-button" type="button" data-view="stock-picks">Stock selection</button>
        <button class="secondary-button" type="button" data-view="stock-trades">Paper trades</button>
        <button class="secondary-button" type="button" data-view="stock-backtest">Backtest</button>
      </footer>
    </section>`;
}

/* ───────── Stock selection ───────── */

async function loadStockPicks() {
  const input = document.querySelector("#stock-picks-date");
  await refreshStockOverview();
  if (!input.value) input.value = stockState.overview.session_date;
  if (input.value !== stockState.overview.session_date) await refreshStockOverview(input.value);
}

function renderStockPicks() {
  const view = stockState.picksView || stockState.overview;
  const settings = stockState.settings;
  if (!view || !settings) return;
  const dateInput = document.querySelector("#stock-picks-date");
  if (!dateInput.value) dateInput.value = view.session_date;
  const active = new Map(view.active.map((item) => [item.symbol, item.source]));
  setText("#stock-picks-count", `${view.picks.length} ranked`);
  setText("#stock-picks-sub", view.picks.length
    ? `Ranked ${dateLabel(view.session_date)} from candles before ${settings.selection_time}; the average of the liquidity and volatility ranks decides the order.`
    : "No ranking exists for this session yet. Stocks are ranked at the selection time on trading days.");
  setHtml("#stock-picks-body", view.picks.length
    ? view.picks.map((pick) => {
      const source = active.get(pick.symbol);
      return `<tr class="${pick.picked ? "holding-row selected" : ""}">
        <td class="num"><strong>${pick.pick_rank}</strong></td>
        <td><strong>${h(pick.symbol)}</strong>${pick.rejection_reasons?.length ? `<small class="sub">${h(pick.rejection_reasons.join("; "))}</small>` : ""}</td>
        <td>${source ? `<span class="status-pill match">${h(STOCK_SOURCES[source])}</span>` : '<span class="status-pill">Not picked</span>'}</td>
        <td class="num">${pick.liquidity_rank}</td>
        <td class="num">${pick.volatility_rank}</td>
        <td class="num">₹${compactNumber.format(pick.turnover)}</td>
        <td class="num">${pick.volatility_pct.toFixed(2)}%</td>
        <td class="num">${amount(pick.last_price)}</td>
      </tr>`;
    }).join("")
    : '<tr><td colspan="8" class="empty-cell">Nothing ranked for this session.</td></tr>');
  const manual = settings.manual_symbols;
  setText("#stock-manual-count", `${manual.length} stock${manual.length === 1 ? "" : "s"}`);
  setHtml("#stock-manual-list", manual.length
    ? manual.map((symbol) => `<span class="stock-chip">${h(symbol)}<button type="button" data-stock-remove="${h(symbol)}" aria-label="Remove ${h(symbol)}" title="Remove ${h(symbol)}">${icon("x")}</button></span>`).join("")
    : '<p class="form-help">No manual stocks. Add a symbol above to paper-trade it every session.</p>');
  const missing = stockState.overview?.status.missing_symbols || [];
  const note = document.querySelector("#stock-missing-note");
  note.hidden = !missing.length;
  note.textContent = missing.length ? `Not found in Dhan's NSE equity list, so skipped: ${missing.join(", ")}.` : "";
  setText("#stock-universe-count", `${settings.universe_symbols.length} symbols`);
  const universe = document.querySelector("#stock-universe-symbols");
  if (document.activeElement !== universe) universe.value = settings.universe_symbols.join(", ");
}

/* ───────── Strategy rules ───────── */

async function loadStockSettings() {
  const result = await request("/api/stock/settings");
  stockState.settings = result.settings;
  stockState.defaults = result.defaults;
  stockState.researchProfile = result.research_profile;
  const select = document.querySelector("#stock-timeframe");
  select.innerHTML = result.timeframes.map((minutes) => `<option value="${minutes}">${minutes} minute${minutes === 1 ? "" : "s"}</option>`).join("");
  applyStockSettings(result.settings);
}

function applyStockSettings(settings) {
  const form = document.querySelector("#stock-rules-form");
  for (const element of form.elements) {
    if (!element.name || !(element.name in settings)) continue;
    if (element.type === "checkbox") element.checked = settings[element.name] === true;
    else element.value = settings[element.name];
  }
}

function stockRulesPayload(form) {
  const payload = {};
  for (const element of form.elements) {
    if (!element.name) continue;
    if (element.type === "checkbox") payload[element.name] = element.checked;
    else if (element.type === "number") payload[element.name] = Number(element.value);
    else if (element.name === "timeframe_minutes") payload[element.name] = Number(element.value);
    else payload[element.name] = element.value;
  }
  return payload;
}

async function saveStockRules(payload, success) {
  const result = await stockPost("/api/stock/settings", payload);
  stockState.settings = result.settings;
  applyStockSettings(result.settings);
  notify(success);
  if (result.refresh_error) notify(`Saved, but today's session could not be refreshed: ${result.refresh_error}`, "error");
  await refreshStockOverview().catch(() => {});
}

/* ───────── Trade explorer (paper trades and backtest) ───────── */

function stockExplorerMarkup(kind) {
  return `
    <div class="kpi-strip" id="stock-${kind}-kpis"></div>
    <div class="terminal">
      <article class="panel terminal-chart">
        <div class="terminal-head">
          <div><h2 id="stock-${kind}-title">Trade chart</h2><p id="stock-${kind}-subtitle">Pick a trade from the list.</p></div>
          <span class="outcome-badge" id="stock-${kind}-badge">No trade selected</span>
        </div>
        <div class="chip-row" id="stock-${kind}-chips"></div>
        <div class="chart-host" id="stock-${kind}-chart"></div>
        <div class="entries-block" id="stock-${kind}-entries-block" hidden>
          <div class="entries-head"><h3>Trades for this stock and day</h3><span class="subtle" id="stock-${kind}-entries-summary"></span></div>
          <div class="table-wrap"><table class="entries-table"><thead><tr><th>#</th><th>Side</th><th>Entry</th><th class="num">Entry price</th><th>Exit</th><th class="num">Exit / mark</th><th>Outcome</th><th class="num">Points</th><th class="num">P&amp;L · INR</th></tr></thead><tbody id="stock-${kind}-entries"></tbody></table></div>
        </div>
      </article>
      <aside class="panel terminal-list">
        <div class="list-head"><h2>Trades</h2><span class="count-badge" id="stock-${kind}-count">0 trades</span><button class="secondary-button small" id="stock-${kind}-export" type="button" disabled><svg class="icon"><use href="#i-download"/></svg>CSV</button></div>
        <div class="chip-group" id="stock-${kind}-filters" role="group" aria-label="Filter trades">${STOCK_FILTERS.map(([value, label]) => `<button type="button" data-stock-filter="${value}"${value === "all" ? ' class="active"' : ""}>${label}</button>`).join("")}</div>
        <div class="trade-list" id="stock-${kind}-list"><p class="empty-state">No trades yet.</p></div>
      </aside>
    </div>
    <article class="panel">
      <div class="panel-heading"><div><span class="panel-icon mint"><svg class="icon"><use href="#i-chart"/></svg></span><div><h2>Equity curve</h2><p>Cumulative gross P&amp;L by session.</p></div></div></div>
      <div class="pnl-host" id="stock-${kind}-equity"></div>
    </article>
    <div class="stock-two-col">
      <article class="panel"><div class="panel-heading"><div><div><h2>By session</h2><p id="stock-${kind}-daily-sub">Totals for each trading day.</p></div></div></div>
        <div class="table-wrap"><table class="holdings-table"><thead><tr><th>Session</th><th class="num">Trades</th><th class="num">Wins</th><th class="num">Losses</th><th class="num">P&amp;L · INR</th><th class="num">Equity · INR</th></tr></thead><tbody id="stock-${kind}-daily"></tbody></table></div></article>
      <article class="panel"><div class="panel-heading"><div><div><h2>By stock</h2><p>Which stocks contributed the P&amp;L.</p></div></div></div>
        <div class="table-wrap"><table class="holdings-table"><thead><tr><th>Stock</th><th class="num">Trades</th><th class="num">Wins</th><th class="num">Losses</th><th class="num">P&amp;L · INR</th></tr></thead><tbody id="stock-${kind}-symbols"></tbody></table></div></article>
    </div>`;
}

function stockFilteredTrades(kind) {
  const explorer = stockState.explorers[kind];
  const filter = explorer.filter;
  return (explorer.data?.trades || []).filter((trade) =>
    filter === "all"
    || (filter === "long" || filter === "short" ? trade.side === filter : false)
    || (filter === "win" && trade.status === "closed" && trade.pnl > 0)
    || (filter === "loss" && trade.status === "closed" && trade.pnl < 0)
    || (filter === "open" && trade.status === "open"));
}

function stockChart(kind) {
  const explorer = stockState.explorers[kind];
  if (!explorer.chart && chartsAvailable()) {
    explorer.chart = new KryllixCharts.TradeChart(document.querySelector(`#stock-${kind}-chart`));
    state.charts[`stock_${kind}`] = explorer.chart;
  }
  return explorer.chart;
}

function stockEquityChart(kind) {
  const explorer = stockState.explorers[kind];
  if (!explorer.equity && chartsAvailable()) {
    explorer.equity = new KryllixCharts.PnlChart(document.querySelector(`#stock-${kind}-equity`));
    state.charts[`stock_${kind}_equity`] = explorer.equity;
  }
  return explorer.equity;
}

function renderStockTradeList(kind) {
  const explorer = stockState.explorers[kind];
  const all = explorer.data?.trades || [];
  const rows = stockFilteredTrades(kind);
  setText(`#stock-${kind}-count`, `${rows.length}${rows.length === all.length ? "" : ` of ${all.length}`} trade${all.length === 1 ? "" : "s"}`);
  document.querySelectorAll(`#stock-${kind}-filters [data-stock-filter]`).forEach((button) =>
    button.classList.toggle("active", button.dataset.stockFilter === explorer.filter));
  document.querySelector(`#stock-${kind}-export`).disabled = !all.length;
  document.querySelector(`#stock-${kind}-list`).innerHTML = rows.length
    ? rows.map((trade) => `
      <button type="button" class="trade-row${stockTradeKey(kind, trade) === explorer.selected ? " selected" : ""}" data-stock-trade="${h(stockTradeKey(kind, trade))}">
        ${stockSidePill(trade.side)}
        <span class="trade-main"><strong>${h(trade.symbol)}</strong><small>${h(dateLabel(trade.session_date, SHORT_DATE))} · ${h(stockTime(trade.entry_time))} · <i class="tone ${stockTone(trade)}">${h(stockOutcome(trade))}</i></small></span>
        <span class="trade-pnl ${pnlClass(trade.pnl)}">${money(trade.pnl)}<small>${trade.pnl_points > 0 ? "+" : ""}${amount(trade.pnl_points)} pts</small></span>
      </button>`).join("")
    : `<p class="empty-state">${all.length ? "No trades match this filter." : "No trades yet."}</p>`;
}

function renderStockExplorer(kind, data) {
  const explorer = stockState.explorers[kind];
  explorer.data = data;
  const summary = data.summary;
  setHtml(`#stock-${kind}-kpis`, [
    kpi("Gross P&L", money(summary.gross_pnl), `${summary.trades} trade${summary.trades === 1 ? "" : "s"} · ${summary.open} open`, pnlClass(summary.gross_pnl)),
    kpi("Win rate", summary.win_rate == null ? "—" : `${summary.win_rate}%`, `${summary.wins} win${summary.wins === 1 ? "" : "s"} · ${summary.losses} loss${summary.losses === 1 ? "" : "es"}`),
    kpi("Avg win / loss", summary.avg_win != null || summary.avg_loss != null ? `${summary.avg_win != null ? money(summary.avg_win) : "—"} / ${summary.avg_loss != null ? money(summary.avg_loss) : "—"}` : "—", summary.profit_factor != null ? `Profit factor ${summary.profit_factor}` : "Per closed trade"),
    kpi("Best / worst", summary.best != null ? `${money(summary.best)} / ${money(summary.worst)}` : "—", "Single trade"),
    kpi("Max drawdown", money(summary.max_drawdown), "Peak-to-trough, gross", "negative-pnl"),
  ].join(""));
  const equity = stockEquityChart(kind);
  if (equity) equity.setPoints(data.daily.map((day) => ({ time: day.date, value: Number(day.equity) })), "No P&L data yet.");
  const picks = new Map((data.sessions || []).map((session) => [session.date, session]));
  document.querySelector(`#stock-${kind}-daily`).innerHTML = data.daily.length
    ? data.daily.slice().reverse().map((day) => {
      const session = picks.get(day.date);
      const names = session ? session.picks.map((pick) => pick.symbol).join(", ") : "";
      return `<tr><td>${h(dateLabel(day.date))}${names ? `<small class="sub">${h(names)}</small>` : ""}</td><td class="num">${day.trades}</td><td class="num">${day.wins}</td><td class="num">${day.losses}</td><td class="num ${pnlClass(day.pnl)}">${money(day.pnl)}</td><td class="num ${pnlClass(day.equity)}">${money(day.equity)}</td></tr>`;
    }).join("")
    : '<tr><td colspan="6" class="empty-cell">No sessions with trades.</td></tr>';
  document.querySelector(`#stock-${kind}-symbols`).innerHTML = data.by_symbol.length
    ? data.by_symbol.map((item) => `<tr><td><strong>${h(item.symbol)}</strong></td><td class="num">${item.trades}</td><td class="num">${item.wins}</td><td class="num">${item.losses}</td><td class="num ${pnlClass(item.pnl)}">${money(item.pnl)}</td></tr>`).join("")
    : '<tr><td colspan="5" class="empty-cell">No trades yet.</td></tr>';
  const trades = data.trades;
  const selected = trades.find((trade) => stockTradeKey(kind, trade) === explorer.selected) || trades[0];
  if (!selected) {
    explorer.selected = null;
    renderStockTradeList(kind);
    setText(`#stock-${kind}-badge`, "No trades");
    setText(`#stock-${kind}-title`, "Trade chart");
    setText(`#stock-${kind}-subtitle`, "No trades in this range.");
    document.querySelector(`#stock-${kind}-chips`).replaceChildren();
    document.querySelector(`#stock-${kind}-entries-block`).hidden = true;
    const live = kind === "paper" ? data.live : null;
    const todayInRange = live && data.from_date <= live.session_date && live.session_date <= data.to_date;
    const active = todayInRange ? live.active : [];
    if (active.length) {
      setText(`#stock-${kind}-subtitle`, "No qualifying entry yet. Following the selected stock live.");
      setHtml(`#stock-${kind}-list`, active.map((item) => `<button type="button" class="trade-row" data-stock-live-symbol="${h(item.symbol)}">
        <span class="trade-main"><strong>${h(item.symbol)}</strong><small>Waiting for a qualifying paper entry</small></span>
        <span>${amount(item.last_price)}<small>mark</small></span></button>`).join(""));
      const symbol = active.find((item) => explorer.liveSymbol === item.symbol)?.symbol || active[0].symbol;
      loadStockLiveChart(symbol, live.session_date).catch(stockFail);
    } else {
      stockChart(kind)?.setTrade([], null, { title: "", emptyMessage: "No paper trades in this range yet." });
    }
    return;
  }
  loadStockChart(kind, selected).catch(stockFail);
}

async function loadStockChart(kind, trade) {
  const explorer = stockState.explorers[kind];
  const requestId = explorer.chartRequestId = (explorer.chartRequestId || 0) + 1;
  const key = stockTradeKey(kind, trade);
  explorer.selected = key;
  renderStockTradeList(kind);
  const sameDay = (explorer.data?.trades || []).filter((item) => item.symbol === trade.symbol && item.session_date === trade.session_date);
  const title = `${trade.symbol} · ${dateLabel(trade.session_date, SHORT_DATE)}`;
  setText(`#stock-${kind}-title`, title);
  setText(`#stock-${kind}-subtitle`, `NSE equity · 1-minute candles · ${sameDay.length} paper trade${sameDay.length === 1 ? "" : "s"} marked`);
  const badge = document.querySelector(`#stock-${kind}-badge`);
  badge.textContent = stockOutcome(trade);
  badge.className = `outcome-badge ${stockTone(trade)}`;
  document.querySelector(`#stock-${kind}-chips`).innerHTML = [
    ["Side", trade.side === "long" ? "Long" : "Short"],
    ["Quantity", integer(trade.quantity)],
    ["Entry", `${amount(trade.entry_price)} · ${stockTime(trade.entry_time)}`],
    ["Stop loss", amount(trade.stop)],
    ["Target", amount(trade.target)],
    ["ATR at signal", amount(trade.atr)],
    ...(trade.status === "open" ? [
      ["Current mark", amount(trade.last_price)],
      ["Mark updated", stockTime(trade.updated_at)],
    ] : []),
    ["Gross P&L", `<b class="${pnlClass(trade.pnl)}">${money(trade.pnl)}</b>`, true],
  ].map(([label, value, raw]) => `<div class="chip"><span>${h(label)}</span><strong>${raw ? value : h(value)}</strong></div>`).join("");
  const total = sameDay.reduce((sum, item) => sum + Number(item.pnl || 0), 0);
  document.querySelector(`#stock-${kind}-entries-block`).hidden = false;
  setText(`#stock-${kind}-entries-summary`, `${sameDay.length} trade${sameDay.length === 1 ? "" : "s"} · net ${money(total)} (gross)`);
  document.querySelector(`#stock-${kind}-entries`).innerHTML = sameDay.map((item) => `<tr>
    <td><span class="seq-pill">${item.sequence}</span></td><td>${stockSidePill(item.side)}</td>
    <td>${h(stockTime(item.entry_time))}</td><td class="num">${amount(item.entry_price)}</td>
    <td>${item.status === "open" ? "—" : h(stockTime(item.exit_time))}</td>
    <td class="num">${item.status === "open" ? `${amount(item.last_price)} <small>mark</small>` : amount(item.exit_price)}</td>
    <td><i class="tone ${stockTone(item)}">${h(stockOutcome(item))}</i></td>
    <td class="num ${pnlClass(item.pnl_points)}">${item.pnl_points > 0 ? "+" : ""}${amount(item.pnl_points)}</td>
    <td class="num ${pnlClass(item.pnl)}">${money(item.pnl)}</td></tr>`).join("");
  const view = stockChart(kind);
  if (!view) return;
  view.showMessage("Loading Dhan candle data…", "loading");
  const query = new URLSearchParams({ symbol: trade.symbol, date: trade.session_date });
  if (kind === "backtest" && stockState.backtestRun) query.set("run_id", stockState.backtestRun.run_id);
  try {
    const result = await request(`/api/stock/candles?${query.toString()}`);
    if (explorer.selected !== key || explorer.chartRequestId !== requestId) return;
    view.setTrade(result.candles, {
      mark_price: kind === "paper" ? result.quote?.last_price : null,
      entry: trade.entry_price,
      target: trade.target,
      stop: trade.stop,
      side: trade.side,
      entries: sameDay.map((item) => ({
        sequence: item.sequence, side: item.side, entry_time: item.entry_time, entry_price: item.entry_price,
        exit_time: item.exit_time, exit_price: item.exit_price, exit_reason: item.exit_reason,
        pnl: item.pnl, status: item.status,
      })),
    }, { key, title, emptyMessage: "Dhan returned no 1-minute candles for this stock and day." });
  } catch (error) {
    if (explorer.selected !== key || explorer.chartRequestId !== requestId) return;
    view.showMessage(h(error.message), "error");
  }
}

async function loadStockLiveChart(symbol, date) {
  const explorer = stockState.explorers.paper;
  const requestId = explorer.chartRequestId = (explorer.chartRequestId || 0) + 1;
  explorer.liveSymbol = symbol;
  const key = `live|${date}|${symbol}`;
  explorer.selected = key;
  setText("#stock-paper-title", `${symbol} · ${dateLabel(date, SHORT_DATE)}`);
  const result = await request(`/api/stock/candles?${new URLSearchParams({ symbol, date })}`);
  if (explorer.selected !== key || explorer.chartRequestId !== requestId) return;
  const quote = result.quote;
  setText("#stock-paper-badge", quote ? `Mark ${amount(quote.last_price)}` : "Waiting for quote");
  setText("#stock-paper-subtitle", quote
    ? `Quote received ${clockTime(quote.received_at)} · last trade ${quote.quoted_at || "time unavailable"} · no qualifying entry yet`
    : "No qualifying entry yet. Waiting for the next automatic quote update.");
  stockChart("paper")?.setTrade(result.candles, { mark_price: quote?.last_price }, {
    key, title: symbol, emptyMessage: "No stock candles available yet.",
  });
}

function stockExportCsv(kind) {
  const trades = stockState.explorers[kind].data?.trades || [];
  if (!trades.length) return;
  const header = ["Session", "Stock", "Side", "Quantity", "Entry time", "Entry price", "Stop", "Target", "Exit time", "Exit price", "Outcome", "P&L points", "Gross P&L (INR)"];
  const rows = trades.map((trade) => [
    trade.session_date, trade.symbol, trade.side, trade.quantity, trade.entry_time, trade.entry_price, trade.stop,
    trade.target, trade.exit_time || "", trade.exit_price ?? "", stockOutcome(trade), trade.pnl_points, trade.pnl,
  ]);
  const csv = [header, ...rows].map((row) => row.map((cell) => `"${String(cell).replace(/"/g, '""')}"`).join(",")).join("\r\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  const range = kind === "backtest" && stockState.backtestRun
    ? `${stockState.backtestRun.from_date}-to-${stockState.backtestRun.to_date}`
    : `${document.querySelector("#stock-paper-from").value}-to-${document.querySelector("#stock-paper-to").value}`;
  link.download = `stock-${kind}-${range}.csv`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

/* ───────── Paper trades ───────── */

function stockToday() {
  return stockState.overview?.is_today ? stockState.overview.session_date : state.automation?.current_ist?.slice(0, 10) || todayString();
}

function stockSetRange(prefix, days, end) {
  const to = new Date(`${end}T12:00:00`);
  const from = new Date(to);
  from.setDate(from.getDate() - (days - 1));
  document.querySelector(`#stock-${prefix}-from`).value = isoDate(from);
  document.querySelector(`#stock-${prefix}-to`).value = end;
}

async function loadPaperTrades() {
  if (stockState.paperLoading) return;
  stockState.paperLoading = true;
  try {
    const from = document.querySelector("#stock-paper-from").value;
    const to = document.querySelector("#stock-paper-to").value;
    const data = await request(`/api/stock/trades?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`);
    renderStockExplorer("paper", data);
    const live = data.live;
    const status = live?.status;
    setText("#stock-paper-live-note", !status ? "" : status.last_error
      ? `Updates delayed: ${status.last_error}`
      : !status.auto_run ? "Automatic paper trading is Off. Enable it under Strategy rules."
      : `Automatic paper trading On · ${live.market_open ? "quotes refresh about every 10 seconds" : "market closed"}.
        Last successful update: ${status.last_run ? clockTime(status.last_run) : "waiting"}.
        Entries/exits use completed strategy candles.${live.rejected ? ` ${live.rejected} stocks rejected by selection filters.` : ""}`);
  } finally {
    stockState.paperLoading = false;
  }
}

async function initPaperExplorer() {
  if (!document.querySelector("#stock-paper-from").value) stockSetRange("paper", 7, stockToday());
  await loadPaperTrades();
  refitCharts();
}

function stockOpenSymbol(symbol) {
  const date = stockState.overview.session_date;
  document.querySelector("#stock-paper-from").value = date;
  document.querySelector("#stock-paper-to").value = date;
  const known = (stockState.explorers.paper.data?.trades || []).find((trade) => trade.symbol === symbol && trade.session_date === date);
  stockState.explorers.paper.selected = known ? stockTradeKey("paper", known) : null;
  showView("stock-trades");
}

/* ───────── Backtest ───────── */

async function initBacktestView() {
  const info = await request("/api/stock/backtest");
  stockState.backtestLimit = info.max_days;
  stockState.backtestThrough = info.through_date;
  setText("#stock-backtest-limit", `Up to ${info.max_days} days · latest ${dateLabel(info.through_date)}`);
  for (const id of ["#stock-backtest-from", "#stock-backtest-to"]) document.querySelector(id).max = info.through_date;
  if (!document.querySelector("#stock-backtest-to").value) stockSetRange("backtest", 5, info.through_date);
  if (!stockState.backtestRun && info.runs.length) {
    const latest = await pollStockBacktest(info.runs[0].run_id);
    if (latest.status === "running") startStockBacktestPolling(latest.run_id);
  }
  refitCharts();
}

async function pollStockBacktest(runId) {
  if (stockState.backtestPolling) return stockState.backtestRun;
  stockState.backtestPolling = true;
  try {
    const run = await request(`/api/stock/backtest?run_id=${encodeURIComponent(runId)}`);
    renderStockBacktest(run);
    if (run.status !== "running" && stockState.backtestTimer) {
      window.clearInterval(stockState.backtestTimer);
      stockState.backtestTimer = null;
    }
    return run;
  } finally {
    stockState.backtestPolling = false;
  }
}

function startStockBacktestPolling(runId) {
  window.clearInterval(stockState.backtestTimer);
  stockState.backtestTimer = window.setInterval(() => {
    pollStockBacktest(runId).catch((error) => {
      window.clearInterval(stockState.backtestTimer);
      stockState.backtestTimer = null;
      stockFail(error);
    });
  }, 2000);
}

function renderStockBacktestDiagnostics(data) {
  setHtml("#stock-backtest-diagnostics", (data?.sessions || []).map((session) =>
    `<p><strong>${h(dateLabel(session.date))}</strong>: ${session.candidates ?? "—"} candidates, ${session.qualified ?? session.picks.length} qualified, ${session.picks.length} selected, ${session.trades} trades.
    ${h(session.note || "")}${Object.keys(session.rejections || {}).length
      ? ` Rejected: ${h(Object.entries(session.rejections).map(([reason, count]) => `${reason} (${count})`).join("; "))}.` : ""}</p>`
  ).join(""));
}

function renderStockBacktest(run) {
  stockState.backtestRun = run;
  const running = run.status === "running";
  document.querySelector("#stock-backtest-explorer").hidden = run.status !== "complete";
  document.querySelector("#stock-backtest-bar").hidden = !running;
  document.querySelector("#stock-backtest-fill").style.width = `${run.total ? Math.min(100, Math.round((run.progress / run.total) * 100)) : 5}%`;
  const button = document.querySelector("#stock-run-backtest");
  button.disabled = running;
  const missing = run.result?.missing_symbols?.length ? ` Skipped (not in Dhan's list): ${run.result.missing_symbols.join(", ")}.` : "";
  setText("#stock-backtest-note", running
    ? `Downloading Dhan candles for the stock universe: ${run.progress} of ${run.total || "…"} stocks.`
    : run.status === "failed"
      ? run.error_message
      : `Backtest complete · ${dateLabel(run.from_date)} – ${dateLabel(run.to_date)} · ${run.result.settings.timeframe_minutes}-minute candles, ${integer(run.result.settings.quantity)} shares, top ${run.result.settings.top_n} stocks.${missing}`);
  const comparison = run.status === "complete" ? run.result?.comparison : null;
  renderStockBacktestDiagnostics(run.status === "complete" ? run.result : null);
  document.querySelector("#stock-comparison").hidden = !comparison;
  if (comparison) {
    setHtml("#stock-comparison-body", Object.entries(comparison).map(([mode, data]) => {
      const evaluation = data.evaluation;
      return `<tr><td>${mode === "improved" ? "Improved · risk-sized" : "Baseline · fixed shares"}</td>
        <td class="num">${integer(data.summary.trades)}</td>
        <td class="num">${evaluation.net_win_rate == null ? "—" : `${evaluation.net_win_rate}%`}</td>
        <td class="num ${pnlClass(evaluation.estimated_net_pnl)}">${money(evaluation.estimated_net_pnl)}</td>
        <td class="num">${money(evaluation.net_daily_drawdown)}</td>
        <td class="num">${evaluation.target_days} / ${evaluation.sessions}</td></tr>`;
    }).join(""));
    document.querySelector("#stock-backtest-mode").value = run.result.settings.improved_mode ? "improved" : "baseline";
  }
  if (run.status === "complete" && run.result) renderStockExplorer("backtest", run.result);
}

/* ───────── View loading ───────── */

function stockShowView(view) {
  const run = (promise) => promise.catch(stockFail);
  if (view === "stock-overview") run(refreshStockOverview());
  if (view === "stock-picks") run(loadStockPicks());
  if (view === "stock-trades") run(initPaperExplorer());
  if (view === "stock-backtest") run(initBacktestView());
  if (view === "stock-rules") run(loadStockSettings());
  refitCharts();
}

function stockViewActive(view) {
  return document.querySelector(`#view-${view}.active`) !== null;
}

/* ───────── Events ───────── */

document.querySelector("#stock-paper-explorer").innerHTML = stockExplorerMarkup("paper");
document.querySelector("#stock-backtest-explorer").innerHTML = stockExplorerMarkup("backtest");
document.querySelector("#stock-backtest-mode").addEventListener("change", (event) => {
  const data = stockState.backtestRun?.result?.comparison?.[event.currentTarget.value];
  if (data) {
    renderStockExplorer("backtest", data);
    renderStockBacktestDiagnostics(data);
  }
});
document.querySelector("#stock-rules-preview").addEventListener("click", () => {
  if (stockState.researchProfile) applyStockSettings({ ...stockState.settings, ...stockState.researchProfile });
});

document.addEventListener("click", (event) => {
  const liveSymbol = event.target.closest("[data-stock-live-symbol]");
  if (liveSymbol) loadStockLiveChart(liveSymbol.dataset.stockLiveSymbol, stockState.explorers.paper.data.live.session_date).catch(stockFail);
  const chart = event.target.closest("[data-stock-chart]");
  if (chart) stockOpenSymbol(chart.dataset.stockChart);
  const remove = event.target.closest("[data-stock-remove]");
  if (remove) {
    stockBusy(remove, async () => {
      const result = await stockPost("/api/stock/watchlist", { action: "remove", symbol: remove.dataset.stockRemove });
      stockState.settings = result.settings;
      notify(`${remove.dataset.stockRemove} removed from the watchlist.`);
      await refreshStockOverview();
    }).catch(stockFail);
  }
  for (const kind of ["paper", "backtest"]) {
    const root = document.querySelector(`#stock-${kind}-explorer`);
    if (!root.contains(event.target)) continue;
    const trade = event.target.closest("[data-stock-trade]");
    if (trade) {
      const selected = stockState.explorers[kind].data.trades.find((item) => stockTradeKey(kind, item) === trade.dataset.stockTrade);
      if (selected) loadStockChart(kind, selected).catch(stockFail);
    }
    const filter = event.target.closest("[data-stock-filter]");
    if (filter) {
      stockState.explorers[kind].filter = filter.dataset.stockFilter;
      renderStockTradeList(kind);
    }
    if (event.target.closest(`#stock-${kind}-export`)) stockExportCsv(kind);
  }
});

document.querySelector("#stock-refresh").addEventListener("click", (event) => {
  stockBusy(event.currentTarget, async () => {
    const { result } = await stockPost("/api/stock/refresh", { rerank: false });
    const messages = { waiting: "Waiting for the selection time.", closed: "NSE is closed today.", finished: "Session refreshed and finalized.", running: "Session refreshed." };
    notify(messages[result.state] || "Refreshed.");
    await refreshStockOverview();
  }).catch(stockFail);
});

document.querySelector("#stock-rerank").addEventListener("click", (event) => {
  if (!window.confirm("Rank the stock universe again now? Today's picks are replaced, and open paper trades of any stock that drops out are closed at their last price.")) return;
  stockBusy(event.currentTarget, async () => {
    const { result } = await stockPost("/api/stock/refresh", { rerank: true });
    notify(result.state === "waiting" ? "The selection time has not been reached yet." : result.state === "closed" ? "NSE is closed today." : "Stocks ranked again.");
    await refreshStockOverview();
  }).catch(stockFail);
});

document.querySelector("#stock-picks-date").addEventListener("change", (event) => {
  const value = event.target.value;
  refreshStockOverview(value && value !== stockState.overview?.session_date ? value : undefined).catch(stockFail);
});

document.querySelector("#stock-watchlist-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  stockBusy(form.querySelector("button"), async () => {
    const result = await stockPost("/api/stock/watchlist", { action: "add", symbol: form.elements.symbol.value });
    stockState.settings = result.settings;
    form.reset();
    notify("Stock added to the watchlist.");
    if (result.refresh_error) notify(`Added, but today's session could not be refreshed: ${result.refresh_error}`, "error");
    await refreshStockOverview();
  }).catch(stockFail);
});

document.querySelector("#stock-universe-form").addEventListener("submit", (event) => {
  event.preventDefault();
  stockBusy(event.submitter || event.currentTarget.querySelector("button"), async () => {
    const result = await stockPost("/api/stock/universe", { action: "set", symbols: document.querySelector("#stock-universe-symbols").value });
    stockState.settings = result.settings;
    notify(`Universe saved: ${result.settings.universe_symbols.length} symbols.`);
    await refreshStockOverview();
  }).catch(stockFail);
});

for (const [selector, action, message] of [
  ["#stock-universe-nse", "nse", "Loaded the current Nifty 50 from NSE."],
  ["#stock-universe-default", "default", "Reset to the built-in Nifty 50 list."],
]) {
  document.querySelector(selector).addEventListener("click", (event) => {
    stockBusy(event.currentTarget, async () => {
      const result = await stockPost("/api/stock/universe", { action });
      stockState.settings = result.settings;
      document.querySelector("#stock-universe-symbols").value = result.settings.universe_symbols.join(", ");
      notify(message);
      await refreshStockOverview();
    }).catch(stockFail);
  });
}

document.querySelector("#stock-rules-form").addEventListener("submit", (event) => {
  event.preventDefault();
  stockBusy(event.submitter || event.currentTarget.querySelector("button"), () =>
    saveStockRules(stockRulesPayload(event.currentTarget), "Strategy rules saved.")).catch(stockFail);
});

document.querySelector("#stock-rules-reset").addEventListener("click", (event) => {
  if (!stockState.defaults) return;
  const { universe_symbols: _universe, manual_symbols: _manual, ...rules } = stockState.defaults;
  stockBusy(event.currentTarget, () => saveStockRules(rules, "Strategy rules restored to their defaults.")).catch(stockFail);
});

document.querySelector("#stock-paper-form").addEventListener("submit", (event) => {
  event.preventDefault();
  stockBusy(event.currentTarget.querySelector("button"), loadPaperTrades).catch(stockFail);
});

document.querySelector("#stock-paper-ranges").addEventListener("click", (event) => {
  const button = event.target.closest("[data-range]");
  if (!button) return;
  stockSetRange("paper", Number(button.dataset.range), stockToday());
  loadPaperTrades().catch(stockFail);
});

document.querySelector("#stock-backtest-ranges").addEventListener("click", (event) => {
  const button = event.target.closest("[data-range]");
  if (!button) return;
  stockSetRange("backtest", Number(button.dataset.range), stockState.backtestThrough || stockToday());
});

document.querySelector("#stock-backtest-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  document.querySelector("#stock-run-backtest").disabled = true;
  try {
    const preview = document.querySelector("#stock-backtest-profile").value === "research"
      ? (await request("/api/stock/settings")).research_profile : null;
    const run = await stockPost("/api/stock/backtest", {
      from_date: document.querySelector("#stock-backtest-from").value,
      to_date: document.querySelector("#stock-backtest-to").value,
      ...(preview ? { settings: preview } : {}),
    });
    renderStockBacktest(run);
    startStockBacktestPolling(run.run_id);
  } catch (error) {
    document.querySelector("#stock-run-backtest").disabled = stockState.backtestRun?.status === "running";
    stockFail(error);
  }
});

window.setInterval(() => {
  if (!strategyEnabled(STOCK_STRATEGY_ID) || document.hidden || !state.license?.active || !stockState.overview?.market_open) return;
  if (stockViewActive("stock-overview")) refreshStockOverview().catch(stockFail);
  if (stockViewActive("stock-trades")) loadPaperTrades().catch(stockFail);
}, 10000);
