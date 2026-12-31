const state = {
  dashboard: null,
  niftyLiveQuote: null,
  niftyLiveError: "",
  niftyLiveLoading: false,
  niftyLiveMode: "close",
  niftyLiveFetchedAt: 0,
  home: null,
  automation: null,
  integrationSettings: null,
  strategySettings: null,
  license: null,
  backtest: null,
  backtestAvailability: null,
  backtestTimer: null,
  backtestTradeKey: null,
  tradeFilter: "all",
  liveTest: null,
  liveChartType: "PUT",
  holdings: null,
  holdingsFilter: "all",
  holdingsSelected: null,
  holdingsLoading: false,
  report: null,
  reportFilter: "all",
  generating: false,
  alerts: [],
  alertsLoaded: false,
  charts: {},
};
const currency = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });
const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 });
const quantity = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const SHORT_DATE = { day: "2-digit", month: "short" };

// Every strategy listed here appears in the sidebar and on the Dashboard.
// `views` are the pages that belong to the strategy: [view id, label].
const STRATEGIES = [
  {
    id: "nifty-two-day-premium",
    name: "NIFTY 2-Day Premium SELL",
    icon: "S",
    tagline: "Weekly option selling",
    description: "Sells weekly NIFTY puts and calls from the two-day high and low, filtered by premium and open interest.",
    views: [
      ["sessions", "Session history", "history"],
      ["overview", "Overview", "layers"],
      ["holdings", "Market & Holdings", "chart"],
      ["market", "Market Data", "database"],
      ["chain", "Option chain", "grid"],
      ["backtest", "Backtest / Live Test", "flask"],
      ["report", "Market Report", "trend-up"],
      ["rules", "Strategy rules", "sliders"],
      ["docs", "Docs", "info"],
    ],
  },
  {
    id: "nifty-two-day-premium-buying",
    name: "NIFTY 2-Day Premium BUY",
    icon: "B",
    tagline: "Weekly option buying",
    description: "Buys weekly NIFTY calls and puts on a breakout above the contract's own two-day premium high, with the contract week chosen by weekday.",
    views: [
      ["buy-sessions", "Session history", "history"],
      ["buy-overview", "Overview", "layers"],
      ["buy-holdings", "Market & Holdings", "chart"],
      ["buy-market", "Market Data", "database"],
      ["buy-chain", "Option chain", "grid"],
      ["buy-backtest", "Backtest / Live Test", "flask"],
      ["buy-report", "Market Report", "trend-up"],
      ["buy-rules", "Strategy rules", "sliders"],
      ["buy-docs", "Docs", "info"],
    ],
  },
  {
    id: "silver-mcx-three-day-breakout",
    name: "Silver MCX 3-Day Breakout",
    icon: "Ag",
    tagline: "MCX commodity futures",
    description: "Trades SILVER, SILVERM and SILVERMIC futures on a breakout beyond the contract's last-three-session high or low, with the contract rolled 6 trading days before expiry.",
    views: [
      ["silver-sessions", "Session history", "history"],
      ["silver-overview", "Overview", "layers"],
      ["silver-holdings", "Market & Holdings", "chart"],
      ["silver-market", "Market Data", "database"],
      ["silver-contracts", "Contracts & expiry", "grid"],
      ["silver-backtest", "Backtest / Live Test", "flask"],
      ["silver-report", "Market Report", "trend-up"],
      ["silver-rules", "Strategy rules", "sliders"],
      ["silver-docs", "Docs", "info"],
    ],
  },
];

function icon(name, extra = "") {
  return `<svg class="icon ${extra}"><use href="#i-${name}"/></svg>`;
}

function h(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function amount(value) {
  return value == null ? "—" : currency.format(Number(value));
}

function money(value) {
  return value == null ? "—" : inr.format(Number(value));
}

function integer(value) {
  return value == null ? "—" : quantity.format(Number(value));
}

function dateLabel(value, options = { day: "2-digit", month: "short", year: "numeric" }) {
  if (!value) return "—";
  const [year, month, day] = value.slice(0, 10).split("-").map(Number);
  return new Intl.DateTimeFormat("en-IN", options).format(new Date(year, month - 1, day));
}

function isoDate(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function todayString() {
  return isoDate(new Date());
}

function previousDayString() {
  const previous = new Date();
  previous.setDate(previous.getDate() - 1);
  return isoDate(previous);
}

let sessionCalendarMonth = "";

function sessionDateContext() {
  const today = state.automation?.current_ist?.slice(0, 10) || todayString();
  const holidayEntries = state.dashboard?.holidays || [];
  const holidays = new Map(holidayEntries.map((holiday) => [holiday.date, holiday.description]));
  const next = new Date(`${today}T12:00:00`);
  do {
    next.setDate(next.getDate() + 1);
  } while (next.getDay() === 0 || next.getDay() === 6 || holidays.has(isoDate(next)));
  const sessions = new Set(
    (isBuyingView() ? buy.dashboard?.session_history : state.dashboard?.session_history)
      ?.map((session) => session.session_date) || [],
  );
  return { today, next: isoDate(next), holidays, sessions };
}

function setSessionDate(value) {
  document.querySelector("#session-date").value = value;
  setText("#session-date-label", value ? dateLabel(value) : "Choose date");
  if (value) sessionCalendarMonth = value.slice(0, 7);
  updateBreadcrumb();
  renderSessionCalendar();
}

function initialSessionDate(status) {
  const today = status.current_ist?.slice(0, 10) || todayString();
  const preferred = status.preferred_session_date;
  const futureSessionReady = ["complete", "preview"].includes(status.session_for_next?.status);
  if (preferred > today && !futureSessionReady) {
    if (status.latest_session?.status === "complete") {
      return status.latest_session.session_date;
    }
    if (status.is_market_day) return today;
  }
  return preferred;
}

function renderSessionCalendar() {
  const grid = document.querySelector("#session-calendar-days");
  if (!grid) return;
  const { today, next, holidays, sessions } = sessionDateContext();
  const selected = document.querySelector("#session-date").value;
  const monthDate = sessionCalendarMonth
    ? new Date(`${sessionCalendarMonth}-01T12:00:00`)
    : new Date(`${today}T12:00:00`);
  sessionCalendarMonth = isoDate(monthDate).slice(0, 7);
  setText(
    "#session-calendar-month",
    new Intl.DateTimeFormat("en-IN", { month: "long", year: "numeric" }).format(monthDate),
  );
  const nextButton = document.querySelector("#session-calendar-next");
  nextButton.disabled = sessionCalendarMonth >= next.slice(0, 7);
  const firstDay = new Date(monthDate.getFullYear(), monthDate.getMonth(), 1, 12);
  const offset = (firstDay.getDay() + 6) % 7;
  const daysInMonth = new Date(monthDate.getFullYear(), monthDate.getMonth() + 1, 0).getDate();
  const cells = Array.from({ length: offset }, () => '<span class="session-calendar-empty" aria-hidden="true"></span>');
  for (let day = 1; day <= daysInMonth; day += 1) {
    const value = isoDate(new Date(monthDate.getFullYear(), monthDate.getMonth(), day, 12));
    const weekday = new Date(`${value}T12:00:00`).getDay();
    const holidayDescription = holidays.get(value);
    const tradingDay = weekday !== 0 && weekday !== 6 && !holidays.has(value);
    const isNextSession = value === next;
    const enabled = tradingDay && (value <= today || isNextSession);
    const hasSession = sessions.has(value);
    const classes = [
      "session-calendar-day",
      value === today ? "is-today" : "",
      value === selected ? "is-selected" : "",
      hasSession ? "has-session" : "",
      value < today && tradingDay && !hasSession ? "missing-session" : "",
    ].filter(Boolean).join(" ");
    const title = !tradingDay
      ? holidayDescription
        ? `NSE holiday: ${holidayDescription}`
        : "Weekend — NSE is closed"
      : value > today && !isNextSession
        ? "Only the next NSE trading day can be selected in the future"
        : value < today && !hasSession
          ? "No saved session; selecting this date will show an alert"
          : isNextSession && !hasSession
            ? "Next NSE trading day; a session may not have been created yet"
            : hasSession ? "Session available" : "Today's market snapshot";
    const accessibleLabel = `${dateLabel(value)}, ${title}`;
    cells.push(
      `<button class="${classes}" type="button" data-session-date="${value}" ` +
      `aria-label="${h(accessibleLabel)}" title="${h(title)}"${enabled ? "" : " disabled"}>${day}</button>`,
    );
  }
  setHtml(grid, cells.join(""));
}

function toggleSessionCalendar(show) {
  const calendar = document.querySelector("#session-calendar");
  const trigger = document.querySelector("#session-date-trigger");
  const open = show ?? calendar.hidden;
  calendar.hidden = !open;
  trigger.setAttribute("aria-expanded", String(open));
  if (open) {
    const selected = document.querySelector("#session-date").value;
    const { today } = sessionDateContext();
    sessionCalendarMonth = (selected || today).slice(0, 7);
    renderSessionCalendar();
  }
}

function shiftSessionCalendarMonth(offset) {
  const [year, month] = sessionCalendarMonth.split("-").map(Number);
  const shifted = new Date(year, month - 1 + offset, 1, 12);
  sessionCalendarMonth = isoDate(shifted).slice(0, 7);
  renderSessionCalendar();
}

function pnlClass(value) {
  return value > 0 ? "positive-pnl" : value < 0 ? "negative-pnl" : "neutral-pnl";
}

function setText(selector, value) {
  document.querySelector(selector).textContent = value;
}

function setHtml(selector, html) {
  const element = typeof selector === "string" ? document.querySelector(selector) : selector;
  if (element.__html === html) return;
  element.__html = html;
  element.innerHTML = html;
}

function notify(message, type = "success") {
  // While the app restarts for an update, lost-connection errors are expected; the
  // update banner explains what is happening instead.
  if (state.upgrading && type === "error") return;
  const notice = document.querySelector("#notice");
  notice.textContent = message;
  notice.className = `notice ${type}`;
  notice.hidden = false;
  window.clearTimeout(notify.timeout);
  notify.timeout = window.setTimeout(() => { notice.hidden = true; }, 5000);
}

// Background refreshes retry on their own; their failures go to the browser console
// (and the server log) instead of interrupting the user with a notice.
function quietError(error) {
  console.warn("[Kryllix]", error?.message || error);
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
  } catch {
    throw new Error("Kryllix Trade is not reachable. Check that the app is still running, then try again.");
  }
  let result;
  try {
    result = await response.json();
  } catch {
    throw new Error(`Unexpected server response (${response.status}).`);
  }
  if (!response.ok) {
    if (response.status === 401 && result.signin_required) {
      window.location.reload();
      throw new Error(result.error || "Sign in again.");
    }
    if (response.status === 403 && result.license_required) {
      applyLicenseStatus({ active: false, message: result.error });
    }
    throw new Error(result.error || `Request failed (${response.status}).`);
  }
  return result;
}

/* ───────── Navigation ───────── */

function strategyForView(view) {
  return STRATEGIES.find((strategy) => strategy.views.some(([id]) => id === view));
}

// Settings → Strategies switches; a switched-off strategy is hidden everywhere.
const STRATEGY_SWITCHES = {
  "nifty-two-day-premium": "sell_enabled",
  "nifty-two-day-premium-buying": "buy_enabled",
  "silver-mcx-three-day-breakout": "silver_enabled",
};

function strategyEnabled(strategy) {
  return state.integrationSettings?.[STRATEGY_SWITCHES[strategy.id]] !== false;
}

function enabledStrategies() {
  return STRATEGIES.filter(strategyEnabled);
}

function applyStrategySwitches() {
  const current = document.querySelector(".view.active")?.id.replace("view-", "");
  renderNavigation();
  document.querySelector("#strategy-sell-toggle").checked = state.integrationSettings?.sell_enabled !== false;
  document.querySelector("#strategy-buy-toggle").checked = state.integrationSettings?.buy_enabled !== false;
  document.querySelector("#strategy-silver-toggle").checked = state.integrationSettings?.silver_enabled !== false;
  if (!current) return;
  const owner = strategyForView(current);
  if (owner && !strategyEnabled(owner)) {
    navigate("dashboard");
    return;
  }
  // Keep the open page highlighted without scrolling or reloading it.
  document.querySelectorAll("#sidebar [data-view]").forEach((button) => button.classList.toggle("active", button.dataset.view === current));
  const group = owner && document.querySelector(`[data-strategy="${owner.id}"]`);
  if (group) {
    group.classList.add("current");
    group.querySelector("[data-strategy-toggle]").setAttribute("aria-expanded", "true");
    group.querySelector(".strategy-subnav").hidden = false;
  }
}

function renderNavigation() {
  document.querySelector("#strategy-nav").innerHTML = enabledStrategies().map((strategy) => `
    <div class="nav-group" data-strategy="${h(strategy.id)}">
      <button class="strategy-card" type="button" data-strategy-toggle="${h(strategy.id)}" aria-expanded="false">
        <span class="strategy-icon">${h(strategy.icon)}</span>
        <span><strong>${h(strategy.name)}</strong><small>${h(strategy.tagline)}</small></span>
        ${icon("chevron", "strategy-arrow")}
      </button>
      <div class="strategy-subnav" aria-label="${h(strategy.name)} pages" hidden>
        ${strategy.views.map(([view, label, glyph]) =>
          `<button class="nav-subitem" data-view="${h(view)}" type="button">${icon(glyph)}${h(label)}</button>`).join("")}
      </div>
    </div>`).join("");
}

function viewTitle(view) {
  if (view === "dashboard") return "Dashboard";
  if (view === "settings") return "Settings & data";
  const strategy = strategyForView(view);
  const label = strategy?.views.find(([id]) => id === view)?.[1] || "";
  // Silver MCX keeps its own session date, because MCX has its own trading calendar.
  const sessionDate = isSilverView(view) ? sv.date : document.querySelector("#session-date")?.value;
  return strategy
    ? `${strategy.name} › ${label}${sessionDate ? ` › ${dateLabel(sessionDate)}` : ""}`
    : "Dashboard";
}

function updateBreadcrumb(view = document.querySelector(".view.active")?.id.replace("view-", "")) {
  setText("#current-section", viewTitle(view || "dashboard"));
}

function navigate(view) {
  if (!state.license?.active && view !== "settings") view = "settings";
  document.querySelectorAll(".view").forEach((section) => section.classList.toggle("active", section.id === `view-${view}`));
  document.querySelectorAll("#sidebar [data-view]").forEach((button) => button.classList.toggle("active", button.dataset.view === view));
  const owner = strategyForView(view);
  if (owner) {
    const group = document.querySelector(`[data-strategy="${owner.id}"]`);
    group.classList.add("current");
    group.querySelector("[data-strategy-toggle]").setAttribute("aria-expanded", "true");
    group.querySelector(".strategy-subnav").hidden = false;
  }
  // Only the open strategy's pages stay expanded, so the sidebar stays short.
  document.querySelectorAll(".nav-group").forEach((group) => {
    const isOwner = group.dataset.strategy === owner?.id;
    group.classList.toggle("current", isOwner);
    if (owner && !isOwner) {
      group.querySelector("[data-strategy-toggle]").setAttribute("aria-expanded", "false");
      group.querySelector(".strategy-subnav").hidden = true;
    }
  });
  updateBreadcrumb(view);
  document.body.classList.remove("nav-open");
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function showView(view) {
  navigate(view);
  if (isBuyingView(view)) {
    buyingShowView(view);
    return;
  }
  if (isSilverView(view)) {
    silverShowView(view);
    return;
  }
  if (view === "dashboard") {
    refreshAutomation().catch(quietError);
    refreshHome().catch((error) => notify(error.message, "error"));
  }
  if (view === "report") {
    const first = !state.report;
    (first ? applyReportRange("30") : refreshReport()).catch((error) => notify(error.message, "error"));
  }
  if (view === "holdings") {
    refreshHoldings();
    refitCharts();
  }
  if (view === "rules") {
    refreshDhanCalls();
    refreshAutomationHistory().catch(quietError);
  }
  if (view === "backtest") {
    loadBacktestAvailability().catch((error) => notify(error.message, "error"));
    refreshLiveTest().catch((error) => notify(error.message, "error"));
    refitCharts();
  }
}

/* ───────── Top bar: market + Dhan status, alerts bell ───────── */

function istClock() {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
    hour: "2-digit", minute: "2-digit", weekday: "short", hour12: false, timeZone: "Asia/Kolkata",
  }).formatToParts(new Date()).map((part) => [part.type, part.value]));
  return { text: `${parts.hour}:${parts.minute}`, minutes: Number(parts.hour) * 60 + Number(parts.minute), weekend: ["Sat", "Sun"].includes(parts.weekday) };
}

function setChip(selector, tone, text, title) {
  const chip = document.querySelector(selector);
  chip.className = `top-chip ${tone}`;
  if (title) chip.title = title;
  return chip;
}

function updateTopChips() {
  const clock = istClock();
  setText("#market-clock", clock.text);
  const status = state.automation;
  let tone = "bad";
  let label = "Closed";
  if (status) {
    if (!status.is_market_day) label = clock.weekend ? "Weekend" : "Holiday";
    else if (clock.minutes >= 555 && clock.minutes < 930) { tone = "ok"; label = "Open"; }
    else if (clock.minutes < 555) { tone = "wait"; label = "Pre-open"; }
  }
  setChip("#market-chip", tone, `NSE ${label} · ${clock.text} IST`);
  document.querySelector("#market-chip span").textContent = `NSE ${label}`;
  if (!status) return;
  const [dhanTone, dhanText] = status.access_token_valid
    ? ["ok", "Connected"]
    : status.auto_authorization
      ? [status.auto_authorization_error ? "bad" : "wait", status.auto_authorization_error ? "Auth failed" : "Authorizing"]
      : status.credentials_configured ? ["bad", "Re-authorize"] : ["bad", "Not set"];
  setChip("#dhan-chip", dhanTone, "Dhan data connection");
  setText("#dhan-chip-text", dhanText);
}

function renderNseLiveQuote() {
  const chip = document.querySelector("#nse-trend-chip");
  const iconUse = document.querySelector("#nse-trend-icon use");
  const quote = state.niftyLiveQuote;
  chip.classList.remove("is-up", "is-down");
  setText("#nse-live-state", state.niftyLiveMode === "live" ? "Live" : "Market close");
  if (quote) {
    const change = Number(quote.change);
    const direction = change > 0 ? "up" : change < 0 ? "down" : "flat";
    if (direction !== "flat") {
      iconUse.setAttribute("href", direction === "up" ? "#i-trend-up" : "#i-trend-down");
      chip.classList.add(`is-${direction}`);
      document.querySelector("#nse-trend-icon").hidden = false;
    } else {
      document.querySelector("#nse-trend-icon").hidden = true;
    }
    setText("#nse-live-price", amount(quote.last_price));
    const signedChange = change > 0 ? "+" : "";
    const changePct = Number(quote.change_pct);
    setText("#nse-live-change", `${changePct > 0 ? "+" : ""}${changePct.toFixed(2)}%`);
    chip.title = `${state.niftyLiveMode === "live" ? "Live" : "Market close"} NIFTY value ${amount(quote.last_price)}; ${signedChange}${amount(change)} (${changePct.toFixed(2)}%) vs previous close${quote.as_of ? ` · Last trade ${quote.as_of} IST` : ""}`;
  } else {
    document.querySelector("#nse-trend-icon").hidden = true;
    setText("#nse-live-price", "—");
    setText("#nse-live-change", "Value unavailable");
    chip.title = state.niftyLiveError || "NIFTY value unavailable";
  }
}

async function refreshNseLiveQuote() {
  const status = state.automation;
  const { minutes } = istClock();
  const marketOpen = status?.is_market_day && minutes >= 555 && minutes < 930;
  if (!status) return;
  const mode = marketOpen ? "live" : "close";
  const modeChanged = state.niftyLiveMode !== mode;
  state.niftyLiveMode = mode;
  const refreshInterval = marketOpen ? 30000 : 300000;
  if (!modeChanged && Date.now() - state.niftyLiveFetchedAt < refreshInterval) {
    renderNseLiveQuote();
    return;
  }
  if (!status.access_token_valid && !status.auto_authorization) {
    state.niftyLiveQuote = null;
    state.niftyLiveError = "Connect and authorize Dhan to show the NIFTY value.";
    renderNseLiveQuote();
    return;
  }
  if (state.niftyLiveLoading) return;
  state.niftyLiveLoading = true;
  const requestMode = mode;
  let outdated = false;
  try {
    const quote = await request("/api/nifty-live");
    if (state.niftyLiveMode !== requestMode) {
      outdated = true;
      state.niftyLiveQuote = null;
      state.niftyLiveError = "";
    } else {
      state.niftyLiveQuote = quote;
      state.niftyLiveError = "";
    }
  } catch (error) {
    state.niftyLiveQuote = null;
    state.niftyLiveError = `NIFTY value unavailable: ${error.message}`;
    outdated = state.niftyLiveMode !== requestMode;
  } finally {
    state.niftyLiveLoading = false;
    state.niftyLiveFetchedAt = outdated ? 0 : Date.now();
    renderNseLiveQuote();
  }
}

const ALERTS_SEEN_KEY = "kryllix-alerts-seen";
const ALERT_ICONS = { entry: "bell", target: "target", stop_loss: "alert", close: "check" };

function alertMarkup(alert) {
  return `<div class="alert-item ${h(alert.kind)}">
    <span class="alert-icon">${icon(ALERT_ICONS[alert.kind] || "bell")}</span>
    <div><strong>${h(alert.title)}</strong><small>${h(alert.message)}</small></div>
    <span class="alert-side"><time>${h(clockTime(alert.event_time).slice(0, 5))}</time>
      <button class="alert-dismiss" type="button" data-alert-dismiss="${h(alert.alert_id)}" aria-label="Clear this alert" title="Clear this alert">${icon("x")}</button></span>
  </div>`;
}

function renderLiveAlerts() {
  const alerts = state.liveTest?.alerts || [];
  setText("#live-alert-count", String(alerts.length));
  document.querySelectorAll("#view-backtest [data-alerts-clear]").forEach((button) => { button.disabled = !alerts.length; });
  setHtml("#live-alerts", alerts.length
    ? alerts.map(alertMarkup).join("")
    : '<p class="empty-state compact">No alerts yet today.</p>');
}

async function clearAlerts(alertId) {
  await request(alertId == null ? "/api/alerts" : `/api/alerts/${encodeURIComponent(alertId)}`, { method: "DELETE" });
  const gone = (alert) => alertId == null || String(alert.alert_id) === String(alertId);
  state.alerts = state.alerts.filter((alert) => !gone(alert));
  if (state.liveTest?.alerts) state.liveTest.alerts = state.liveTest.alerts.filter((alert) => !gone(alert));
  renderAlerts();
  renderLiveAlerts();
}

function renderAlerts() {
  const alerts = state.alerts;
  const seen = (() => { try { return window.localStorage.getItem(ALERTS_SEEN_KEY) || ""; } catch { return ""; } })();
  const unread = alerts.filter((alert) => alert.event_time > seen && alert.kind !== "close").length;
  const badge = document.querySelector("#alert-badge");
  badge.hidden = !unread;
  badge.textContent = unread > 9 ? "9+" : String(unread);
  setHtml("#alert-list", alerts.length
    ? alerts.slice(0, 20).map(alertMarkup).join("")
    : '<p class="empty-state compact">No alerts yet. You will be notified when a setup hits entry, target or stop loss.</p>');
  document.querySelectorAll("#alert-popover [data-alerts-clear]").forEach((button) => { button.disabled = !alerts.length; });
}

async function pollAlerts() {
  const { alerts } = await request("/api/alerts");
  const known = new Set(state.alerts.map((alert) => alert.event_key));
  const first = state.alertsLoaded;
  state.alerts = alerts;
  state.alertsLoaded = true;
  if (first) {
    alerts
      .filter((alert) => !known.has(alert.event_key) && alert.kind !== "close"
        && Date.now() - Date.parse(alert.event_time) < 10 * 60 * 1000)
      .slice(0, 2)
      .forEach((alert) => notify(`${alert.title} — ${alert.message.split("\n")[0]}`, "alert"));
  }
  renderAlerts();
}

function markAlertsSeen() {
  const latest = state.alerts.reduce((max, alert) => (alert.event_time > max ? alert.event_time : max), "");
  try { window.localStorage.setItem(ALERTS_SEEN_KEY, latest); } catch { /* ignore */ }
  renderAlerts();
}

function toggleAlertPopover(open) {
  const popover = document.querySelector("#alert-popover");
  const show = open ?? popover.hidden;
  popover.hidden = !show;
  document.querySelector("#alert-bell").setAttribute("aria-expanded", String(show));
  if (show) markAlertsSeen();
}

async function refreshLogInfo() {
  const info = await request("/api/logs");
  setText("#log-folder", info.folder);
  const kb = Math.max(1, Math.round(info.size_bytes / 1024));
  setText("#log-size", info.files ? `${integer(info.files)} file${info.files === 1 ? "" : "s"} · ${integer(kb)} KB` : "No log yet");
  const open = document.querySelector("#open-log-folder");
  open.disabled = !info.can_open;
  open.title = info.can_open ? "" : "Available on the PC that runs Kryllix Trade";
}

function remoteUrlRow(label, url, note = "") {
  const row = document.createElement("div");
  const title = document.createElement("span");
  title.textContent = label;
  const value = document.createElement("strong");
  const link = document.createElement("span");
  link.textContent = url;
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "secondary-button";
  copy.textContent = "Copy";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(url);
      notify("Address copied.");
    } catch {
      notify(`Copy this address: ${url}`, "alert");
    }
  });
  value.append(link, copy);
  row.append(title, value);
  if (note) {
    const small = document.createElement("small");
    small.textContent = note;
    row.append(small);
  }
  return row;
}

function renderRemoteAccess(info) {
  state.remoteAccess = info;
  const thisPc = info.is_this_pc;
  setText("#remote-badge", !info.network_access ? "This PC only" : info.password_set ? "On · password set" : "On · no password");
  const urls = document.querySelector("#remote-urls");
  urls.replaceChildren();
  urls.append(remoteUrlRow("On this PC", info.urls.this_pc));
  info.urls.tailscale.forEach((url) => urls.append(remoteUrlRow("From anywhere with Tailscale", url, "Open this on a phone or PC signed in to the same Tailscale account, with Tailscale switched on.")));
  info.urls.lan.forEach((url) => urls.append(remoteUrlRow("On your home Wi-Fi", url, "Works only on the same network as this PC.")));
  if (info.network_access && !info.urls.tailscale.length) {
    const row = document.createElement("div");
    row.innerHTML = "<span>From anywhere with Tailscale</span><small>No Tailscale address found on this PC. Install Tailscale, sign in and switch it on, then reopen this tab.</small>";
    urls.append(row);
  }
  const warnings = [];
  if (info.network_access && !info.password_set) warnings.push("No password is set, so anyone who can reach this PC can open the app. Set a password before you use it from outside.");
  if (info.port_fallback) warnings.push(`Port ${info.app_port} was busy, so the app is using ${info.active_port} for now. Choose another port or close the program that uses it, then restart Kryllix Trade.`);
  if (info.restart_needed) warnings.push("Restart Kryllix Trade to use the new setting.");
  const warning = document.querySelector("#remote-warning");
  warning.textContent = warnings.join(" ");
  warning.hidden = !warnings.length;
  const form = document.querySelector("#remote-form");
  document.querySelector("#remote-network").checked = info.network_access;
  form.querySelector("#remote-port").value = info.app_port;
  form.querySelector("#remote-password").value = "";
  form.querySelector("#remote-password").placeholder = info.password_set ? "Leave blank to keep the current password" : "At least 8 characters";
  form.querySelectorAll("input, button").forEach((control) => { control.disabled = !thisPc; });
  document.querySelector("#remote-network").disabled = !thisPc;
  form.querySelector("#remote-clear-password").hidden = !info.password_set;
  setText("#remote-help", thisPc
    ? "Set a password before you open the app from outside. Other devices are asked for it once, then stay signed in for 30 days on that browser. Changing the password signs every other device out. This PC never needs it. Switching off refuses other devices straight away. Switching on, or a new port, takes effect after you restart Kryllix Trade."
    : "These settings can be changed only on the PC that runs Kryllix Trade.");
  document.querySelector("#remote-signout-row").hidden = thisPc || !info.password_set;
}

async function refreshRemoteAccess() {
  renderRemoteAccess(await request("/api/remote-access"));
}

async function saveRemoteAccess(payload, message) {
  try {
    renderRemoteAccess(await request("/api/remote-access", { method: "POST", body: JSON.stringify(payload) }));
    notify(state.remoteAccess.restart_needed ? `${message} Restart Kryllix Trade to apply it.` : message);
  } catch (error) {
    notify(error.message, "error");
  }
}

/* ───────── App updates ───────── */

function checkedLabel(value) {
  if (!value) return "Not yet";
  return `${dateLabel(value, { day: "2-digit", month: "short" })} ${clockTime(value).slice(0, 5)}`;
}

function renderUpdate(info) {
  state.update = info;
  if (state.upgrading) return;
  const latest = info.latest;
  const available = info.available;
  const version = latest?.version;
  setText("#update-current", `v${info.current_version}`);
  setText("#update-latest", version ? `v${version}` : info.checked_at && !info.error ? "None published yet" : "—");
  setText("#update-checked", checkedLabel(info.checked_at));
  setText("#update-badge", available ? "Update ready" : info.error ? "Not checked" : info.checked_at ? "Up to date" : "—");
  const warnings = [];
  if (info.error) warnings.push(info.error);
  if (info.install_error) warnings.push(info.install_error);
  const warning = document.querySelector("#update-warning");
  warning.textContent = warnings.join(" ");
  warning.hidden = !warnings.length;
  const notes = document.querySelector("#update-notes");
  notes.textContent = available ? (latest.notes || latest.title) : "";
  notes.hidden = !available;
  const canInstallHere = info.can_install && info.is_this_pc !== false;
  const label = info.installing ? "Installing…" : `Install v${version || ""}`;
  for (const button of [document.querySelector("#update-install"), document.querySelector("#update-banner-install")]) {
    button.hidden = !available || !canInstallHere;
    button.disabled = info.installing;
  }
  document.querySelector("#update-install").lastChild.textContent = label;
  document.querySelector("#update-banner-install").textContent = info.installing ? "Installing…" : "Install now";
  document.querySelector("#update-banner").hidden = !available;
  setText("#update-banner-title", `Kryllix Trade ${version || ""} is ready to install`);
  setText("#update-banner-detail", info.installing
    ? "Downloading. The app closes, upgrades and opens again by itself."
    : canInstallHere ? "Your sessions, settings and market data are kept." : "Install it on the PC that runs Kryllix Trade.");
  const pill = document.querySelector("#app-update-pill");
  pill.hidden = !available;
  pill.title = available ? `Version ${version} is available` : "";
}

async function refreshUpdate() {
  renderUpdate(await request("/api/update"));
}

async function installUpdate() {
  const info = state.update;
  if (!info?.available) return;
  if (!(info.can_install && info.is_this_pc !== false)) {
    notify("Install the update on the PC that runs Kryllix Trade.", "alert");
    return;
  }
  try {
    renderUpdate(await request("/api/update/install", { method: "POST", body: "{}" }));
    waitForUpgrade(info.current_version, info.latest.version);
  } catch (error) {
    notify(error.message, "error");
  }
}

// Shows progress while the installer replaces the app, then reloads the page on the
// new version. Works from another device too, as long as it can reach this PC.
function waitForUpgrade(fromVersion, toVersion) {
  state.upgrading = true;
  const banner = document.querySelector("#update-banner");
  banner.hidden = false;
  document.querySelector("#update-banner-more").hidden = true;
  document.querySelector("#update-banner-install").hidden = true;
  setText("#update-banner-title", `Upgrading to Kryllix Trade ${toVersion}…`);
  setText("#update-banner-detail", "Downloading, then the app closes and opens again by itself. This page reloads when it is back. Windows may ask for permission on the PC.");
  const started = Date.now();
  let sawRestart = false;
  const timer = window.setInterval(async () => {
    try {
      const response = await fetch("/api/version", { cache: "no-store" });
      const { version } = await response.json();
      if (version !== fromVersion) {
        window.clearInterval(timer);
        setText("#update-banner-title", `Updated to ${version}. Reloading…`);
        window.setTimeout(() => window.location.reload(), 800);
        return;
      }
      if (sawRestart) {
        // Back on the old version: the installer did not finish.
        window.clearInterval(timer);
        state.upgrading = false;
        await refreshUpdate().catch(quietError);
        notify("The update did not finish. See Settings → Updates for the reason.", "error");
        return;
      }
      const status = await (await fetch("/api/update", { cache: "no-store" })).json();
      if (!status.installing && status.install_error) {
        window.clearInterval(timer);
        state.upgrading = false;
        renderUpdate(status);
        notify(status.install_error, "error");
      }
    } catch {
      sawRestart = true; // the app is closed while the installer runs
    }
    if (Date.now() - started > 4 * 60 * 1000) {
      window.clearInterval(timer);
      state.upgrading = false;
      setText("#update-banner-title", "The update is taking longer than expected");
      setText("#update-banner-detail", "Check the PC: Windows may be waiting for permission. Reload this page when Kryllix Trade is running again.");
    }
  }, 2000);
}

function openUpdates() {
  showView("settings");
  selectSettingsTab("updates");
}

function selectSettingsTab(name) {
  if (name === "logs") refreshLogInfo().catch((error) => notify(error.message, "error"));
  if (name === "updates") refreshUpdate().catch((error) => notify(error.message, "error"));
  if (name === "remote") refreshRemoteAccess().catch((error) => notify(error.message, "error"));
  document.querySelectorAll("[data-settings-tab]").forEach((button) =>
    button.classList.toggle("active", button.dataset.settingsTab === name));
  document.querySelectorAll("[data-settings-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.settingsPanel !== name;
  });
}

/* ───────── License ───────── */

function renderLicense(status) {
  state.license = status;
  const badge = document.querySelector("#license-status-badge");
  badge.textContent = status.active ? "Active" : "Activation required";
  badge.className = `count-badge ${status.active ? "license-active" : "license-inactive"}`;
  document.querySelector("#license-status-message").textContent =
    status.active
      ? `${status.name ? `${status.name} · ` : ""}${status.message}`
      : status.message || "Activate a valid license to unlock Kryllix Trade.";
  const expirySummary = document.querySelector("#license-expiry-summary");
  expirySummary.hidden = !status.end_date;
  if (status.end_date) {
    const days = Number.isInteger(status.days_remaining) ? status.days_remaining : null;
    const remaining = !status.active
      ? "Not active"
      : days === null
        ? "Expiry unavailable"
        : days < 0
          ? `Expired ${integer(Math.abs(days))} days ago`
          : days === 0
            ? "Expires today"
            : `${integer(days)} ${days === 1 ? "day" : "days"} remaining`;
    expirySummary.className = `license-expiry-summary${status.active && days !== null && days <= 7 ? " near-expiry" : ""}`;
    document.querySelector("#license-days-remaining").textContent = remaining;
    document.querySelector("#license-expiry-date").textContent =
      `Expiry date: ${dateLabel(status.end_date)}`;
  }
  const form = document.querySelector("#license-form");
  if (document.activeElement !== form.elements.email && status.email) {
    form.elements.email.value = status.email;
  }
  document.querySelector("#deactivate-license").disabled = !status.active;
}

function applyLicenseStatus(status) {
  const wasLocked = document.body.classList.contains("license-required");
  renderLicense(status);
  document.body.classList.toggle("license-required", !status.active);
  if (!status.active) {
    // Only License, Updates and Logs open without a license. A repeat check keeps the open one.
    const tab = document.querySelector("[data-settings-tab].active")?.dataset.settingsTab;
    if (!["license", "updates", "logs"].includes(tab)) selectSettingsTab("license");
    if (!wasLocked || !document.querySelector("#view-settings").classList.contains("active")) navigate("settings");
  } else if (wasLocked) {
    navigate("dashboard");
  }
}

async function refreshLicenseStatus() {
  const status = await request("/api/license/status");
  applyLicenseStatus(status);
  return status;
}

async function refreshDashboard() {
  const selectedDate = document.querySelector("#session-date").value || todayString();
  state.dashboard = await request(`/api/dashboard?date=${encodeURIComponent(selectedDate)}`);
  renderDashboard();
}

async function refreshHome() {
  const date = state.automation?.preferred_session_date || todayString();
  state.home = await request(`/api/dashboard?date=${encodeURIComponent(date)}`);
  state.liveTest = await request("/api/live-test").catch(() => state.liveTest);
  await refreshBuyingHome();
  await refreshSilverHome();
  renderHome();
}

async function refreshAutomation() {
  state.automation = await request("/api/status");
  renderAutomation();
  renderSessionCalendar();
  renderMarketDataPanel(state.automation);
}

async function refreshIntegrationSettings() {
  state.integrationSettings = await request("/api/integration-settings");
  const holidayForm = document.querySelector("#holiday-source-form");
  if (document.activeElement !== holidayForm.elements.holiday_source_url) {
    holidayForm.elements.holiday_source_url.value =
      state.integrationSettings.holiday_source_url;
  }
  const syncedAt = state.integrationSettings.holiday_last_sync_at;
  document.querySelector("#holiday-sync-status").textContent = syncedAt
    ? `Last refreshed ${syncedAt.replace("T", " ")} IST.`
    : "The calendar will refresh automatically within an hour.";
  const alertsOn = state.integrationSettings.desktop_alerts !== false;
  document.querySelector("#alerts-toggle").checked = alertsOn;
  setText("#alerts-state-badge", alertsOn ? "On" : "Off");
  applyStrategySwitches();
}

function syncSessionAutomationToggles() {
  const settings = state.strategySettings;
  const generate = document.querySelector("#auto-generate-session");
  const save = document.querySelector("#auto-save-session");
  generate.checked = settings.auto_generate_session !== false;
  save.checked = settings.auto_save_session === true;
  save.disabled = !generate.checked;
}

async function refreshStrategySettings() {
  state.strategySettings = await request("/api/strategy-settings");
  document.querySelector("#session-cutoff-time").value =
    state.strategySettings.session_cutoff_time;
  document.querySelector("#entry-start-time").value =
    state.strategySettings.entry_start_time || "09:30";
  for (const [id, key, fallback] of [
    ["#gap-regeneration-time", "gap_regeneration_time", "09:31"],
    ["#recalculated-stop-time", "recalculated_stop_time", "09:16"],
    ["#holding-gap-actions-time", "holding_gap_actions_time", "09:31"],
  ]) {
    document.querySelector(id).value = state.strategySettings[key] || fallback;
  }
  for (const [id, key] of ORDER_TOGGLES) {
    const control = document.querySelector(id);
    control.checked = state.strategySettings[key] === true;
    control.disabled = state.strategySettings.order_automation_available !== true;
  }
  syncSessionAutomationToggles();
}

const ORDER_TOGGLES = [
  ["#make-entry-toggle", "make_entry_enabled"],
  ["#gap-regeneration-toggle", "gap_regeneration_enabled"],
  ["#gap-actions-toggle", "holding_gap_actions_enabled"],
  ["#recalculated-stop-toggle", "recalculated_stop_enabled"],
];

const DHAN_STATUS = { success: ["Successful", "win"], failed: ["Failed", "loss"] };

function dhanCallRow(call) {
  const [label, tone] = DHAN_STATUS[call.status] || [call.status, "idle"];
  const request = JSON.stringify(call.request, null, 1);
  return `<tr title="${h(`${call.endpoint}\n${request}`)}">
    <td>${h(stampLabel(call.created_at))}</td>
    <td>${h(call.action_label)}<small class="sub">${h(dateLabel(call.session_date, SHORT_DATE))}</small></td>
    <td>${h(call.contract)}</td>
    <td><span class="outcome-badge ${tone}">${h(label)}</span></td>
    <td>${call.order_id ? `<code>${h(call.order_id)}</code>${call.order_status ? `<small class="sub">${h(call.order_status)}</small>` : ""}` : "—"}</td>
    <td class="wrap-cell">${h(call.message)}</td>
  </tr>`;
}

async function refreshDhanCalls() {
  const { calls } = await request("/api/dhan-orders");
  setHtml("#dhan-calls-body", calls.length
    ? calls.map(dhanCallRow).join("")
    : '<tr><td colspan="6"><p class="empty-state compact">No Dhan order calls yet. Recalculated stop updates are off by default; order placement and gap actions remain locked.</p></td></tr>');
}

const CUTOFF_EVENTS = {
  session_generated: "Session generated",
  session_saved: "Session saved",
  holdings_recalculated: "Holdings min(TSL, SL)",
};
const HISTORY_RESULTS = {
  success: ["Done", "win"],
  failed: ["Failed", "loss"],
  skipped: ["Skipped", "idle"],
  triggered: ["Triggered", "gap"],
  not_triggered: ["Not triggered", "idle"],
  unavailable: ["Triggered · no setup", "loss"],
  no_normal_setup: ["No normal setup", "idle"],
};

function historyResult(outcome) {
  const [label, tone] = HISTORY_RESULTS[outcome] || [outcome, "idle"];
  return `<span class="outcome-badge ${tone}">${h(label)}</span>`;
}

function cutoffHistoryRow(event) {
  return `<tr>
    <td>${h(stampLabel(event.created_at))}</td>
    <td>${h(CUTOFF_EVENTS[event.action] || event.action)}</td>
    <td>${event.session_date ? h(dateLabel(event.session_date, SHORT_DATE)) : "—"}</td>
    <td>${event.trigger === "automatic" ? "Automatic" : "Manual"}</td>
    <td>${historyResult(event.outcome)}</td>
    <td class="wrap-cell">${h(event.message)}</td>
  </tr>`;
}

function gapHistoryRow(event) {
  return `<tr>
    <td>${h(stampLabel(event.created_at))}</td>
    <td>${event.session_date ? h(dateLabel(event.session_date, SHORT_DATE)) : "—"}</td>
    <td>${h(event.option_type || "Both")}</td>
    <td>${historyResult(event.outcome)}</td>
    <td class="wrap-cell">${h(event.message)}</td>
  </tr>`;
}

async function refreshAutomationHistory() {
  const history = await request("/api/automation-history");
  setHtml("#cutoff-history-body", history.cutoff.length
    ? history.cutoff.map(cutoffHistoryRow).join("")
    : '<tr><td colspan="6"><p class="empty-state compact">No cutoff runs recorded yet. Generation, saving and holdings recalculation appear here.</p></td></tr>');
  setHtml("#gap-history-body", history.gap.length
    ? history.gap.map(gapHistoryRow).join("")
    : '<tr><td colspan="5"><p class="empty-state compact">No gap checks recorded yet. Each check appears here after the gap regeneration time.</p></td></tr>');
}

/* ───────── Charts ───────── */

function chartsAvailable() {
  return Boolean(window.KryllixCharts && window.LightweightCharts);
}

// Charts are created on first use so hidden tabs cost nothing.
function chart(name) {
  if (!state.charts[name]) {
    const hosts = {
      backtest: ["#backtest-candle-chart", KryllixCharts.TradeChart],
      equity: ["#backtest-chart", KryllixCharts.PnlChart],
      live: ["#live-test-candle-chart", KryllixCharts.TradeChart],
      livePnl: ["#live-test-chart", KryllixCharts.PnlChart],
      holdingsPUT: ["#holdings-put-chart", KryllixCharts.TradeChart],
      holdingsCALL: ["#holdings-call-chart", KryllixCharts.TradeChart],
    };
    const [selector, ChartClass] = hosts[name];
    state.charts[name] = new ChartClass(document.querySelector(selector));
  }
  return state.charts[name];
}

function refitCharts() {
  window.requestAnimationFrame(() => {
    Object.values(state.charts).forEach((item) => item.fit?.());
  });
}

function clockTime(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-IN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
    timeZone: "Asia/Kolkata",
  }).format(new Date(value));
}

function tradeOutcome(trade) {
  if (trade.status === "missing_data") return "Data gap";
  if (trade.status === "not_entered") return "Entry not reached";
  return trade.exit_reason || trade.status;
}

function outcomeTone(trade) {
  if (trade.status === "missing_data") return "gap";
  if (trade.status === "not_entered" || trade.status === "waiting") return "idle";
  if (trade.status === "open") return "open";
  return trade.pnl > 0 ? "win" : trade.pnl < 0 ? "loss" : "idle";
}

function contractLabel(trade) {
  const symbol = state.dashboard?.settings?.symbol || "NIFTY";
  return `${symbol} ${dateLabel(trade.expiry, SHORT_DATE).toUpperCase()} ${amount(trade.strike)} ${trade.option_type === "PUT" ? "PE" : "CE"}`;
}

function legPill(optionType) {
  return `<span class="leg-pill ${optionType === "PUT" ? "put" : "call"}">${h(optionType)}</span>`;
}

function entriesOf(trade) {
  if (Array.isArray(trade.entries)) return trade.entries;
  if (!trade.entry_time) return [];
  // Runs saved before re-entries existed hold a single entry on the trade itself.
  return [{
    sequence: 1,
    status: trade.status === "open" ? "open" : "closed",
    entry_time: trade.entry_time,
    entry_price: trade.entry_price,
    exit_time: trade.exit_time,
    exit_price: trade.exit_price,
    exit_reason: trade.exit_reason,
    pnl_points: trade.pnl_points,
    pnl: trade.pnl,
    lot_size: trade.lot_size,
  }];
}

function renderEntries(blockSelector, bodySelector, summarySelector, trade) {
  const entries = entriesOf(trade);
  document.querySelector(blockSelector).hidden = !entries.length;
  if (!entries.length) return;
  const totalPnl = entries.reduce((sum, entry) => sum + Number(entry.pnl || 0), 0);
  const totalPoints = entries.reduce((sum, entry) => sum + Number(entry.pnl_points || 0), 0);
  const rows = entries.map((entry) => {
    const open = entry.status === "open";
    const tone = open ? "open" : entry.pnl > 0 ? "win" : entry.pnl < 0 ? "loss" : "idle";
    return `<tr>
      <td><span class="seq-pill">${h(entry.sequence)}</span></td>
      <td>${h(clockTime(entry.entry_time))}</td><td class="num">${amount(entry.entry_price)}</td>
      <td>${open ? "—" : h(clockTime(entry.exit_time))}</td>
      <td class="num">${open ? `${amount(trade.last_price)} <small>mark</small>` : amount(entry.exit_price)}</td>
      <td><i class="tone ${tone}">${h(open ? "Open" : entry.exit_reason)}</i></td>
      <td class="num ${pnlClass(entry.pnl_points)}">${entry.pnl_points > 0 ? "+" : ""}${amount(entry.pnl_points)}</td>
      <td class="num ${pnlClass(entry.pnl)}">${money(entry.pnl)}</td>
    </tr>`;
  });
  rows.push(`<tr class="total"><td colspan="6">Total · ${entries.length} entr${entries.length === 1 ? "y" : "ies"}</td>
    <td class="num ${pnlClass(totalPoints)}">${totalPoints > 0 ? "+" : ""}${amount(totalPoints)}</td>
    <td class="num ${pnlClass(totalPnl)}">${money(totalPnl)}</td></tr>`);
  document.querySelector(bodySelector).innerHTML = rows.join("");
  setText(summarySelector, `${entries.length} entr${entries.length === 1 ? "y" : "ies"} · net ${money(totalPnl)} (1 lot, gross)`);
}

function chipRow(trade, live = false) {
  const count = entriesOf(trade).length;
  const items = [
    ["Entries", count ? `${count}${count > 1 ? " (re-entries)" : ""}` : "None"],
    [live ? "Current quote" : "Last close", amount(trade.last_price)],
    ["P&L points", amount(trade.pnl_points)],
    ["Gross P&L", `<b class="${pnlClass(trade.pnl)}">${money(trade.pnl)}</b>`, true],
    ["Lot size", integer(trade.lot_size)],
    ["Security ID", trade.security_id || "—"],
  ];
  return items.map(([label, value, raw]) =>
    `<div class="chip"><span>${h(label)}</span><strong>${raw ? value : h(value)}</strong></div>`).join("");
}

function kpi(label, value, sub = "", tone = "") {
  return `<div class="kpi"><span>${h(label)}</span><strong class="${tone}">${h(value)}</strong><small>${h(sub)}</small></div>`;
}

/* ───────── Backtest ───────── */

function renderBacktest(run) {
  state.backtest = run;
  const running = run.status === "running";
  const note = document.querySelector("#backtest-progress");
  const bar = document.querySelector("#backtest-progress-bar");
  bar.hidden = !running;
  document.querySelector("#backtest-progress-fill").style.width =
    `${run.total ? Math.min(100, Math.round((run.progress / run.total) * 100)) : 5}%`;
  note.textContent = running
    ? `Loading Dhan candles for saved option contracts: ${run.progress} of ${run.total}.`
    : run.status === "failed"
      ? run.error_message
      : `Backtest ${run.status} · ${dateLabel(run.from_date)} – ${dateLabel(run.to_date)}${run.result?.summary?.entry_start_time ? ` · entries from ${run.result.summary.entry_start_time} IST` : ""}.${run.result?.trades?.some((trade) => trade.candles_count == null) ? " This is an older daily-candle run; run it again for 1-minute charts and event times." : ""}`;
  const runButton = document.querySelector("#run-backtest");
  runButton.disabled = running;
  runButton.textContent = running ? "Running…" : "▶ Run backtest";
  if (run.status !== "complete" || !run.result) return;

  const { summary, equity_curve: curve, trades } = run.result;
  const entryTotal = summary.entries ?? summary.closed;
  const losses = summary.losses ?? Math.max(0, summary.closed - summary.wins);
  const reentries = summary.reentries || 0;
  document.querySelector("#backtest-metrics").innerHTML = [
    kpi("Net P&L", money(summary.gross_pnl), summary.lot_basis, pnlClass(summary.gross_pnl)),
    kpi("Win rate", `${entryTotal ? ((summary.wins / entryTotal) * 100).toFixed(1) : "0.0"}%`, `${summary.wins} win${summary.wins === 1 ? "" : "s"} · ${losses} loss${losses === 1 ? "" : "es"}`),
    kpi("Entries", integer(entryTotal), `${reentries ? `${reentries} re-entr${reentries === 1 ? "y" : "ies"} · ` : ""}${integer(summary.missing_data)} data gaps · ${integer(summary.not_entered)} not entered`),
    kpi("Avg win / loss", summary.avg_win != null ? `${money(summary.avg_win)} / ${money(summary.avg_loss)}` : "—", summary.profit_factor != null ? `Profit factor ${summary.profit_factor}` : "Per entry, 1 lot"),
    kpi("Max drawdown", money(summary.max_drawdown), "Peak-to-trough, gross", "negative-pnl"),
  ].join("");
  if (chartsAvailable()) {
    chart("equity").setPoints(
      curve.map((point) => ({ time: point.date, value: Number(point.equity) })),
      "No P&L data is available yet.",
    );
  }
  document.querySelector("#export-trades").disabled = !trades.length;
  renderTradeList();
  if (!trades.length) {
    document.querySelector("#backtest-trade-details").replaceChildren();
    document.querySelector("#backtest-entries-block").hidden = true;
    setText("#backtest-candle-status", "No trades");
    if (chartsAvailable()) chart("backtest").setTrade([], null, { title: "", emptyMessage: "No qualifying setups were found for this range." });
    return;
  }
  const selected = trades.find((trade) => tradeKey(run, trade) === state.backtestTradeKey) || trades[0];
  loadBacktestTradeChart(run, selected);
}

function tradeKey(run, trade) {
  return `${run.run_id}|${trade.session_date}|${trade.option_type}`;
}

function filteredTrades(trades) {
  const filter = state.tradeFilter;
  return trades
    .map((trade, index) => ({ trade, index }))
    .filter(({ trade }) =>
      filter === "all"
      || (filter === "PUT" || filter === "CALL" ? trade.option_type === filter : false)
      || (filter === "win" && trade.pnl > 0)
      || (filter === "loss" && trade.pnl < 0));
}

function renderTradeList() {
  const run = state.backtest;
  const trades = run?.result?.trades || [];
  const rows = filteredTrades(trades);
  setText("#backtest-trade-count", `${rows.length}${rows.length === trades.length ? "" : ` of ${trades.length}`} trade${trades.length === 1 ? "" : "s"}`);
  document.querySelectorAll("#trade-filters [data-filter]").forEach((button) =>
    button.classList.toggle("active", button.dataset.filter === state.tradeFilter));
  document.querySelector("#backtest-trades").innerHTML = rows.length
    ? rows.map(({ trade, index }) => `
      <button type="button" class="trade-row${tradeKey(run, trade) === state.backtestTradeKey ? " selected" : ""}" data-trade-index="${index}">
        ${legPill(trade.option_type)}
        <span class="trade-main"><strong>${h(amount(trade.strike))} · ${h(dateLabel(trade.expiry, SHORT_DATE))}</strong><small>${h(dateLabel(trade.session_date, SHORT_DATE))} · ${entriesOf(trade).length} entr${entriesOf(trade).length === 1 ? "y" : "ies"} · <i class="tone ${outcomeTone(trade)}">${h(tradeOutcome(trade))}</i></small></span>
        <span class="trade-pnl ${pnlClass(trade.pnl)}">${trade.pnl == null ? "—" : h(money(trade.pnl))}<small>${trade.pnl_points == null ? "" : `${trade.pnl_points > 0 ? "+" : ""}${h(amount(trade.pnl_points))} pts`}</small></span>
      </button>`).join("")
    : `<p class="empty-state">${trades.length ? "No trades match this filter." : "No results yet."}</p>`;
}

async function loadBacktestTradeChart(run, trade) {
  const key = tradeKey(run, trade);
  state.backtestTradeKey = key;
  renderTradeList();
  setText("#backtest-candle-title", contractLabel(trade));
  setText("#backtest-candle-subtitle", `Session ${dateLabel(trade.session_date)} · exact saved contract · 1-minute candles${trade.status === "missing_data" && trade.exit_reason ? ` · ${trade.exit_reason}` : ""}`);
  setText("#backtest-candle-status", "Loading…");
  document.querySelector("#backtest-trade-details").innerHTML = chipRow(trade);
  renderEntries("#backtest-entries-block", "#backtest-entries", "#backtest-entries-summary", trade);
  if (!chartsAvailable()) return;
  const view = chart("backtest");
  view.showMessage("Loading Dhan candle data…", "loading");
  const query = new URLSearchParams({
    run_id: run.run_id,
    session_date: trade.session_date,
    option_type: trade.option_type,
  });
  try {
    const result = await request(`/api/backtest/candles?${query.toString()}`);
    if (state.backtestTradeKey !== key) return;
    const badge = document.querySelector("#backtest-candle-status");
    badge.textContent = result.legacy ? "Older daily-candle run" : tradeOutcome(result.trade);
    badge.className = `outcome-badge ${outcomeTone(result.trade)}`;
    document.querySelector("#backtest-trade-details").innerHTML = chipRow(result.trade);
    if (result.legacy) {
      view.setTrade([], result.trade, {
        title: contractLabel(trade),
        emptyMessage: "This saved run predates intraday detail. Run the backtest again to fetch 1-minute candles and event times.",
      });
      return;
    }
    view.setTrade(result.candles, result.trade, {
      key,
      title: contractLabel(trade),
      emptyMessage: result.trade?.status === "missing_data"
        ? "Dhan has no 1-minute history for this exact contract. This trade is recorded as a data gap."
        : "No 1-minute candles are available for this contract.",
    });
  } catch (error) {
    if (state.backtestTradeKey !== key) return;
    setText("#backtest-candle-status", "Chart unavailable");
    view.showMessage(h(error.message), "error");
  }
}

async function pollBacktest(runId) {
  const run = await request(`/api/backtest?run_id=${encodeURIComponent(runId)}`);
  renderBacktest(run);
  if (run.status !== "running" && state.backtestTimer) {
    window.clearInterval(state.backtestTimer);
    state.backtestTimer = null;
  }
  return run;
}

function failBacktestPolling(error) {
  if (state.backtestTimer) window.clearInterval(state.backtestTimer);
  state.backtestTimer = null;
  document.querySelector("#backtest-progress").textContent =
    `Progress updates stopped: ${error.message}`;
  notify(error.message, "error");
}

async function loadBacktestAvailability() {
  const availability = await request("/api/backtest");
  state.backtestAvailability = availability;
  setText("#backtest-availability", `${integer(availability.sessions)} saved session${availability.sessions === 1 ? "" : "s"}`);
  if (availability.first_date) document.querySelector("#backtest-from").value = availability.first_date;
  if (availability.last_date) document.querySelector("#backtest-to").value = availability.last_date;
  if (availability.latest_run_id) {
    const run = await pollBacktest(availability.latest_run_id);
    if (run.status === "running" && !state.backtestTimer) {
      state.backtestTimer = window.setInterval(() => {
        pollBacktest(run.run_id).catch(failBacktestPolling);
      }, 2000);
    }
  }
}

function applyRangeChip(range) {
  const availability = state.backtestAvailability;
  if (!availability?.last_date) return;
  const last = new Date(`${availability.last_date}T00:00:00`);
  let from = availability.first_date;
  if (range !== "all") {
    const start = new Date(last);
    start.setDate(start.getDate() - (Number(range) - 1));
    from = isoDate(start);
    if (availability.first_date && from < availability.first_date) from = availability.first_date;
  }
  document.querySelector("#backtest-from").value = from;
  document.querySelector("#backtest-to").value = availability.last_date;
}

function exportTradesCsv() {
  const trades = state.backtest?.result?.trades || [];
  if (!trades.length) return;
  const header = ["Session", "Leg", "Expiry", "Strike", "Entry time", "Entry price", "Exit time", "Exit price", "Outcome", "P&L points", "Gross P&L (INR)"];
  const rows = trades.map((trade) => [
    trade.session_date, trade.option_type, trade.expiry, trade.strike,
    trade.entry_time || "", trade.entry_price ?? "", trade.exit_time || "", trade.exit_price ?? "",
    tradeOutcome(trade), trade.pnl_points ?? "", trade.pnl ?? "",
  ]);
  const csv = [header, ...rows]
    .map((row) => row.map((cell) => `"${String(cell).replace(/"/g, '""')}"`).join(","))
    .join("\r\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  link.download = `backtest-${state.backtest.from_date}-to-${state.backtest.to_date}.csv`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

/* ───────── Live test ───────── */

function renderLiveTest(test) {
  const marketOpen = test.market_open === true;
  const sessionIsToday = test.session_date === test.today;
  const showLiveData = marketOpen && sessionIsToday;
  state.liveTest = showLiveData ? test : {
    ...test,
    legs: [],
    snapshots: [],
    pnl_series: [],
    alerts: [],
    candles: {},
  };
  const warning = document.querySelector("#live-test-chart-warning");
  const problem = showLiveData && (test.refresh_error || test.monitor_error
    || (test.chart_error
      ? `Contract chart warning: ${test.chart_error}`
      : ""));
  warning.hidden = !problem;
  warning.textContent = problem || "";
  const label = !marketOpen ? "Market closed"
    : test.gap_check_status === "failed" ? "Gap check failed"
      : test.gap_check_status === "waiting" ? "Waiting for gap check"
        : !sessionIsToday ? "Not started"
          : test.status === "running" ? "Running"
    : test.status === "complete" ? "Complete"
      : test.status === "stopped" ? "Stopped"
        : test.can_start === false ? "Market closed" : "Not started";
  setText("#live-test-status", label);
  document.querySelector("#live-test-state").className = `live-state ${showLiveData && test.status === "running" ? "running" : ""}`;
  document.querySelector("#live-tab-dot").hidden = !(showLiveData && test.status === "running");
  document.querySelector("#start-live-test").disabled =
    (showLiveData && test.status === "running") || test.can_start === false;
  document.querySelector("#stop-live-test").disabled =
    !(showLiveData && test.status === "running");
  setText("#live-chart-status", label);
  if (!marketOpen) {
    setText("#live-test-note", "Live test data and charts are available only during NSE market hours (9:15 AM–3:30 PM IST).");
  } else if (test.gap_check_status === "waiting") {
    setText("#live-test-note", "Live Test starts after today's 09:15–09:30 gap check is complete. Until then, no live-test data is shown.");
  } else if (test.gap_check_status === "failed") {
    setText("#live-test-note", "The 09:15–09:30 gap check failed. Resolve the data or Dhan connection issue before starting Live Test.");
  } else if (showLiveData && test.entry_start_time) {
    setText("#live-test-note", `Monitoring starts by itself during market hours once today's session exists and replays the day from the open. Entries are taken from ${test.entry_start_time} IST (change it under Strategy rules). Desktop alerts fire on entry, target and stop loss.`);
  } else if (!sessionIsToday) {
    setText("#live-test-note", "Today's live test data will appear once today's paper test starts.");
  }
  renderLiveAlerts();
  document.querySelector("#live-candle-panel").hidden = !showLiveData;
  document.querySelector("#live-pnl-panel").hidden = !showLiveData;

  if (!showLiveData || !test.legs?.length) {
    document.querySelector("#live-test-metrics").replaceChildren();
    document.querySelector("#live-test-details").replaceChildren();
    document.querySelector("#live-entries-block").hidden = true;
    document.querySelector("#live-test-legs").innerHTML = `<p class="empty-state">${!marketOpen ? "Live test data is hidden outside market hours." : "No paper test is active for today."}</p>`;
    setText("#live-chart-title", "Today's option chart");
    setText("#live-chart-subtitle", !marketOpen
      ? "Charts are available only during market hours."
      : "Today's chart will load when today's paper test starts.");
    if (chartsAvailable()) {
      chart("live").setTrade([], null, {
        title: "",
        emptyMessage: !marketOpen
          ? "Live-test charts are available only during market hours."
          : "Start today's paper test to load 1-minute candles.",
      });
      chart("livePnl").setPoints([], !marketOpen
        ? "Live-test P&L is available only during market hours."
        : "Start today's paper test to see live P&L.");
    }
    return;
  }
  if (!chartsAvailable()) return;
  const totalPnl = test.legs.reduce((sum, leg) => sum + Number(leg.pnl || 0), 0);
  const entryTotal = test.legs.reduce((sum, leg) => sum + entriesOf(leg).length, 0);
  document.querySelector("#live-test-metrics").innerHTML = [
    kpi("Today's P&L", money(totalPnl), "One lot per entry · gross before costs", pnlClass(totalPnl)),
    kpi("Entries today", integer(entryTotal), "Every entry and re-entry is recorded"),
    kpi("Open positions", integer(test.legs.reduce((sum, leg) => sum + entriesOf(leg).filter((entry) => entry.status === "open").length, 0)), "Currently in a trade"),
    kpi("Session", dateLabel(test.session_date), test.updated_at ? `Updated ${clockTime(test.updated_at)} IST` : "Saved or previewed setups"),
  ].join("");

  if (!test.legs.some((leg) => leg.option_type === state.liveChartType)) {
    state.liveChartType = test.legs[0].option_type;
  }
  document.querySelector("#live-test-legs").innerHTML = test.legs.map((leg) => `
    <button type="button" class="trade-row${leg.option_type === state.liveChartType ? " selected" : ""}" data-live-leg="${h(leg.option_type)}">
      ${legPill(leg.option_type)}
      <span class="trade-main"><strong>${h(amount(leg.strike))} · ${h(dateLabel(leg.expiry, SHORT_DATE))}</strong><small>${entriesOf(leg).length} entr${entriesOf(leg).length === 1 ? "y" : "ies"} · <i class="tone ${outcomeTone(leg)}">${h(leg.status)}</i> · LTP ${h(amount(leg.last_price))}</small></span>
      <span class="trade-pnl ${pnlClass(leg.pnl)}">${h(money(leg.pnl))}<small>T ${h(amount(leg.target))} · SL ${h(amount(leg.stop))}</small></span>
    </button>`).join("");

  const leg = test.legs.find((item) => item.option_type === state.liveChartType);
  setText("#live-chart-title", contractLabel(leg));
  setText("#live-chart-subtitle", `Session ${dateLabel(test.session_date)} · 1-minute candles · replayed from the 9:15 open, refreshed every minute`);
  document.querySelector("#live-chart-status").className = `outcome-badge ${outcomeTone(leg)}`;
  document.querySelector("#live-test-details").innerHTML = chipRow(leg, true);
  renderEntries("#live-entries-block", "#live-entries", "#live-entries-summary", leg);
  chart("live").setTrade(test.candles?.[leg.option_type] || [], leg, {
    key: `live|${test.session_date}|${leg.option_type}`,
    title: contractLabel(leg),
    emptyMessage: "No 1-minute candles are available for this contract yet.",
  });
  chart("livePnl").setPoints(
    (test.pnl_series?.length ? test.pnl_series : (test.snapshots || [])).map((point) => ({
      time: KryllixCharts.toChartTime(point.recorded_at),
      value: Number(point.pnl),
    })).filter((point) => point.time !== null),
    "No P&L data is available yet.",
  );
}

async function refreshLiveTest() {
  renderLiveTest(await request("/api/live-test"));
}

/* ───────── Market & Holdings ───────── */

const HOLDING_TYPES = {
  open: ["Open", "open"],
  target: ["Target", "win"],
  stop_loss: ["Stop loss", "loss"],
  expired: ["Expired", "idle"],
};

function holdingTone(row) {
  const [, tone] = HOLDING_TYPES[row.outcome || row.status] || ["", "idle"];
  return tone === "idle" ? (row.pnl > 0 ? "win" : row.pnl < 0 ? "loss" : "idle") : tone;
}

function stampLabel(value) {
  return value ? `${dateLabel(value, SHORT_DATE)} ${clockTime(value).slice(0, 5)}` : "—";
}

function renderHoldingsChart(side, leg, data) {
  const key = side.toLowerCase();
  const reason = data.has_sessions === false
    ? "No session for today yet. Generate or save it from Overview."
    : `No qualifying ${side} setup for ${dateLabel(data.chart_date)}.`;
  if (!leg) {
    setText(`#holdings-${key}-title`, side);
    setText(`#holdings-${key}-subtitle`, reason);
    setText(`#holdings-${key}-status`, "No setup");
    document.querySelector(`#holdings-${key}-status`).className = "outcome-badge idle";
    document.querySelector(`#holdings-${key}-details`).replaceChildren();
    if (chartsAvailable()) chart(`holdings${side}`).setTrade([], null, { title: "", emptyMessage: reason });
    return;
  }
  const isToday = data.chart_date === data.today;
  const selected = Boolean(state.holdingsSelected?.data);
  const live = isToday && data.market_open;
  const status = leg.status === "waiting" ? ["Waiting for entry", "idle"]
    : leg.status === "not_entered" ? ["Entry not reached", "idle"]
      : [HOLDING_TYPES[leg.status]?.[0] || leg.status, holdingTone({ ...leg, outcome: leg.status })];
  const span = new Set((leg.candles || []).map((candle) => candle.time.slice(0, 10))).size;
  setText(`#holdings-${key}-title`, contractLabel(leg));
  setText(`#holdings-${key}-subtitle`, `Session ${dateLabel(data.chart_date)}${live ? " · live" : selected ? " · selected" : " · latest session"} · 1-minute candles${span > 1 ? ` across ${span} days` : ""}${live ? ", refreshed every 30 seconds" : ""}`);
  setText(`#holdings-${key}-status`, status[0]);
  document.querySelector(`#holdings-${key}-status`).className = `outcome-badge ${status[1]}`;
  const taken = entriesOf(leg)[0];
  const closedAt = taken?.status === "closed" ? taken : null;
  const chips = [
    ["Entry", amount(leg.entry)],
    ["Target", amount(leg.target)],
    ["Stop loss", (leg.stop_adjustments?.length ? `<mark class="stop-adjusted">${h(amount(leg.stop))}</mark> <small>was <s>${h(amount(leg.planned_stop))}</s></small>` : amount(leg.stop)) + stopReasonNote(leg), Boolean(leg.stop_adjustments?.length)],
    ["Entry taken", taken ? stampLabel(taken.entry_time) : "—"],
    ...(closedAt ? [["Closed", `${closedAt.exit_reason} ${amount(closedAt.exit_price)} · ${stampLabel(closedAt.exit_time)}`]] : []),
    [live ? "Live price (LTP)" : "Last close", amount(leg.last_price)],
    ["Points", `${leg.pnl_points > 0 ? "+" : ""}${amount(leg.pnl_points)}`],
    ["Gross P&L", `<b class="${pnlClass(leg.pnl)}">${money(leg.pnl)}</b>`, true],
  ];
  setHtml(`#holdings-${key}-details`, chips.map(([label, value, raw]) =>
    `<div class="chip"><span>${h(label)}</span><strong>${raw ? value : h(value)}</strong></div>`).join(""));
  if (chartsAvailable()) {
    chart(`holdings${side}`).setTrade(leg.candles || [], leg, {
      key: `holdings|${data.chart_date}|${side}`,
      title: contractLabel(leg),
      emptyMessage: "No 1-minute candles are available for this contract yet.",
    });
  }
}

// Says which rule produced the stop loss. Selling stops sit above the price, buying stops below.
function stopReason(row, buying = false) {
  const same = (value) => typeof value === "number" && Math.abs(value - row.stop) < 0.01;
  const raised = row.stop_adjustments?.at(-1);
  if (raised && same(raised.stop)) {
    const base = buying ? raised.window_low : raised.window_high;
    const percent = Math.round(Math.abs(raised.stop / base - 1) * 1000) / 10;
    return `${dateLabel(raised.date, SHORT_DATE)} 09:15–09:30 ${buying ? "low" : "high"} ${amount(base)} ${buying ? "−" : "+"} ${percent}%`;
  }
  if (same(row.main_stop)) return "MSL";
  if (same(row.trailing_stop)) return "TSL";
  // Beyond MSL only the 09:15-09:30 rule can put a stop there, even if its details were not saved.
  if (buying ? row.stop < row.main_stop : row.stop > row.main_stop) return "09:15–09:30 rule";
  return "Earlier TSL";
}

function stopReasonNote(row, buying = false) {
  return `<small class="stop-reason">${h(stopReason(row, buying))}</small>`;
}

function stopLevel(row) {
  if (!row.stop_adjusted) return `${amount(row.stop)}${stopReasonNote(row)}`;
  const last = row.stop_adjustments?.at(-1);
  const detail = last
    ? (last.reason === "window_high"
      ? `Stop reached in the 09:15–09:30 window on ${dateLabel(last.date, SHORT_DATE)}: high ${amount(last.window_high)} (opened ${amount(last.open)})`
      : `Gap-up on ${dateLabel(last.date, SHORT_DATE)}: opened ${amount(last.open)}, 09:15–09:30 high ${amount(last.window_high)}`)
    : "Raised after a gap-up open";
  return `<mark class="stop-adjusted" title="${h(`${detail}. Original stop loss ${amount(row.planned_stop)}`)}">${amount(row.stop)}</mark><small class="sub">was <s>${amount(row.planned_stop)}</s></small>${stopReasonNote(row)}`;
}

function trailingStopCell(row) {
  return `<span class="tsl-value">${amount(row.trailing_stop)}</span>`;
}

function holdingRow(row) {
  const open = row.outcome === "open";
  const typeLabel = row.market_exit ? "Market exit" : (HOLDING_TYPES[row.outcome] || [row.outcome])[0];
  const tone = holdingTone(row);
  const exit = open
    ? `${amount(row.last_price)} <small>mark</small>`
    : amount(row.exit_price);
  const chosen = state.holdingsSelected;
  const isChosen = chosen?.session_date === row.session_date && chosen.option_type === row.option_type;
  return `<tr class="holding-row${isChosen ? " selected" : ""}" tabindex="0" data-holding-session="${h(row.session_date)}" data-holding-side="${h(row.option_type)}" title="Show this session in the charts">
    <td>${h(dateLabel(row.session_date, SHORT_DATE))}</td>
    <td>${legPill(row.option_type)}</td>
    <td>${h(contractLabel(row))}</td>
    <td class="num">${amount(row.entry_price)}<small class="sub">${h(stampLabel(row.entry_time))}</small></td>
    <td class="num">${amount(row.target)}</td>
    <td class="num">${stopLevel(row)}</td>
    <td class="num">${amount(row.main_stop)}</td>
    <td class="num">${trailingStopCell(row)}</td>
    <td><i class="tone ${tone}">${h(typeLabel)}</i><small class="sub">${open ? `${row.days_held} day${row.days_held === 1 ? "" : "s"} held` : h(stampLabel(row.exit_time))}</small></td>
    <td class="num">${exit}</td>
    <td class="num ${pnlClass(row.pnl_points)}">${row.pnl_points > 0 ? "+" : ""}${amount(row.pnl_points)}</td>
    <td class="num ${pnlClass(row.pnl)}">${money(row.pnl)}</td>
  </tr>`;
}

function renderHoldingsTable() {
  const data = state.holdings;
  if (!data) return;
  const rows = data.holdings.filter((row) => state.holdingsFilter === "all" || row.outcome === state.holdingsFilter);
  document.querySelectorAll("[data-holdings-filter]").forEach((button) =>
    button.classList.toggle("active", button.dataset.holdingsFilter === state.holdingsFilter));
  setText("#holdings-count", `${rows.length} entr${rows.length === 1 ? "y" : "ies"}`);
  const points = rows.reduce((sum, row) => sum + row.pnl_points, 0);
  const pnl = rows.reduce((sum, row) => sum + row.pnl, 0);
  setHtml("#holdings-body", rows.length
    ? rows.map(holdingRow).join("") + `<tr class="total"><td colspan="10">Total · ${rows.length} entr${rows.length === 1 ? "y" : "ies"}</td>
        <td class="num ${pnlClass(points)}">${points > 0 ? "+" : ""}${amount(points)}</td>
        <td class="num ${pnlClass(pnl)}">${money(pnl)}</td></tr>`
    : `<tr><td colspan="12"><p class="empty-state compact">${data.has_sessions
      ? "No entries taken or closed today, and none open."
      : "No saved or previewed session for today yet."}</p></td></tr>`);
}

function holdingsChartData() {
  return state.holdingsSelected?.data || state.holdings;
}

function setHoldingsLoading(text) {
  document.querySelectorAll(".holdings-charts .panel").forEach((panel) => panel.classList.toggle("is-loading", Boolean(text)));
  if (!text) return;
  for (const side of ["PUT", "CALL"]) {
    const key = side.toLowerCase();
    setText(`#holdings-${key}-subtitle`, text);
    setText(`#holdings-${key}-status`, "Loading…");
    document.querySelector(`#holdings-${key}-status`).className = "outcome-badge idle";
    if (chartsAvailable()) chart(`holdings${side}`).showMessage(text, "loading");
  }
}

function renderHoldingsCharts() {
  const chosen = state.holdingsSelected;
  document.querySelector("#holdings-selection").hidden = !chosen;
  if (chosen && !chosen.data) {
    setText("#holdings-selection-text", `Loading the ${dateLabel(chosen.session_date)} session…`);
    setHoldingsLoading(`Loading ${dateLabel(chosen.session_date)} session…`);
    return;
  }
  const data = holdingsChartData();
  if (!data) return;
  setHoldingsLoading(null);
  if (chosen) {
    setText("#holdings-selection-text", `Showing the ${dateLabel(chosen.session_date)} session (selected ${chosen.option_type} entry). Both charts follow that session.`);
  }
  renderHoldingsChart("PUT", data.charts.PUT, data);
  renderHoldingsChart("CALL", data.charts.CALL, data);
}

function renderHoldings(data) {
  state.holdings = data;
  const live = data.market_open && data.chart_date === data.today;
  document.querySelector("#holdings-state").className = `live-state ${live ? "running" : ""}`;
  const waitingForToday = data.market_open && data.chart_date !== data.today;
  setText("#holdings-status", live ? `Live · ${clockTime(data.generated_at)} IST`
    : waitingForToday ? `Today's setups from ${data.entry_start_time || "09:30"} IST` : "Market closed");
  const warning = document.querySelector("#holdings-warning");
  const warnings = [...(data.warnings || []), ...(state.holdingsSelected?.data?.warnings || [])];
  warning.hidden = !warnings.length;
  warning.textContent = warnings.length ? `Some data could not load: ${[...new Set(warnings)].join("; ")}` : "";
  const s = data.summary;
  setHtml("#holdings-metrics", [
    kpi("Open holdings", integer(s.open), `Marked to live price · ${money(s.open_pnl)}`, ""),
    kpi("Taken today", integer(s.taken_today), "First entry per PUT / CALL"),
    kpi("Closed today", integer(s.closed), `${s.targets} target · ${s.stop_losses} stop loss${s.expired ? ` · ${s.expired} expired` : ""}`),
    kpi("Realised P&L", money(s.realized_pnl), "Closed today, one lot each", pnlClass(s.realized_pnl)),
    kpi("Total P&L", money(s.total_pnl), `${s.total_points > 0 ? "+" : ""}${amount(s.total_points)} points · gross before costs`, pnlClass(s.total_pnl)),
  ].join(""));
  renderHoldingsCharts();
  renderHoldingsTable();
}

async function selectHolding(sessionDate, side) {
  const chosen = { session_date: sessionDate, option_type: side, data: null };
  state.holdingsSelected = chosen;
  renderHoldingsCharts();
  renderHoldingsTable();
  document.querySelector(".holdings-charts").scrollIntoView({ behavior: "smooth", block: "start" });
  try {
    const data = await request(`/api/market-holdings/chart?session_date=${encodeURIComponent(sessionDate)}`);
    if (state.holdingsSelected !== chosen) return;
    chosen.data = data;
    renderHoldingsCharts();
    renderHoldings(state.holdings);
  } catch (error) {
    if (state.holdingsSelected === chosen) {
      state.holdingsSelected = null;
      renderHoldingsCharts();
      renderHoldingsTable();
    }
    notify(error.message, "error");
  }
}

function clearHoldingSelection() {
  state.holdingsSelected = null;
  renderHoldingsCharts();
  renderHoldingsTable();
}

async function refreshHoldingSelection() {
  const chosen = state.holdingsSelected;
  if (!chosen?.data || !state.holdings?.market_open) return;
  const stillMoving = chosen.session_date === state.holdings.today
    || state.holdings.holdings.some((row) => row.session_date === chosen.session_date && row.outcome === "open");
  if (!stillMoving) return;
  const data = await request(`/api/market-holdings/chart?session_date=${encodeURIComponent(chosen.session_date)}`);
  if (state.holdingsSelected !== chosen) return;
  chosen.data = data;
  renderHoldingsCharts();
}

async function refreshHoldings(quiet = false) {
  if (state.holdingsLoading) return;
  state.holdingsLoading = true;
  const button = document.querySelector("#holdings-refresh");
  button.disabled = true;
  if (!state.holdings) setHoldingsLoading("Loading live charts…");
  try {
    renderHoldings(await request("/api/market-holdings"));
    await refreshHoldingSelection();
  } catch (error) {
    setText("#holdings-status", "Unavailable");
    document.querySelector("#holdings-state").className = "live-state";
    if (!state.holdings) {
      setHoldingsLoading(null);
      if (chartsAvailable()) {
        ["PUT", "CALL"].forEach((side) => chart(`holdings${side}`).showMessage(h(error.message), "error"));
      }
      const warning = document.querySelector("#holdings-warning");
      warning.hidden = false;
      warning.textContent = error.message;
    }
    if (!quiet) notify(error.message, "error");
  } finally {
    state.holdingsLoading = false;
    button.disabled = false;
  }
}

/* ───────── Market report ───────── */

function reportRange(range) {
  const to = todayString();
  if (range === "all") return { from: "", to: "" };
  const start = new Date();
  start.setDate(start.getDate() - (Number(range) - 1));
  return { from: isoDate(start), to };
}

function reportRows() {
  return (state.report?.entries || []).filter((row) => state.reportFilter === "all" || row.outcome === state.reportFilter);
}

function reportRow(row) {
  const open = row.outcome === "open";
  const typeLabel = row.market_exit ? "Market exit" : (HOLDING_TYPES[row.outcome] || [row.outcome])[0];
  return `<tr>
    <td>${legPill(row.option_type)}</td>
    <td>${h(contractLabel(row))}</td>
    <td>${h(stampLabel(row.entry_time))}</td>
    <td class="num">${amount(row.entry_price)}</td>
    <td class="num">${amount(row.target)}</td>
    <td class="num">${stopLevel(row)}</td>
    <td class="num">${amount(row.main_stop)}</td>
    <td class="num">${trailingStopCell(row)}</td>
    <td><i class="tone ${holdingTone(row)}">${h(typeLabel)}</i>${open ? `<small class="sub">${row.days_held} day${row.days_held === 1 ? "" : "s"} held</small>` : ""}</td>
    <td>${open ? "—" : h(stampLabel(row.exit_time))}</td>
    <td class="num">${open ? `${amount(row.last_price)} <small>last</small>` : amount(row.exit_price)}</td>
    <td class="num ${pnlClass(row.pnl_points)}">${row.pnl_points > 0 ? "+" : ""}${amount(row.pnl_points)}</td>
    <td class="num ${pnlClass(row.pnl)}">${money(row.pnl)}</td>
  </tr>`;
}

function renderReport() {
  const data = state.report;
  if (!data) return;
  const rows = reportRows();
  document.querySelectorAll("[data-report-filter]").forEach((button) =>
    button.classList.toggle("active", button.dataset.reportFilter === state.reportFilter));
  setText("#report-count", `${rows.length} entr${rows.length === 1 ? "y" : "ies"}`);
  document.querySelector("#report-export").disabled = !rows.length;
  document.querySelector("#report-export-xlsx").disabled = !rows.length;
  document.querySelector("#report-export-pdf").disabled = !rows.length;
  const s = data.summary;
  setText("#report-note", data.last_updated
    ? `Last saved ${stampLabel(data.last_updated)} IST. Use Sync from Dhan to rebuild entries from up to 180 days of history.`
    : "No entries saved yet. Entries are saved automatically once a PUT or CALL setup is entered; use Sync from Dhan to rebuild them from past sessions.");
  setHtml("#report-metrics", [
    kpi("Entries", integer(s.entries), `${s.open} open · ${s.closed} closed`),
    kpi("Win rate", s.win_rate == null ? "—" : `${s.win_rate}%`, `${s.targets} target · ${s.stop_losses} stop loss${s.expired ? ` · ${s.expired} expired` : ""}`),
    kpi("Realised P&L", money(s.realized_pnl), "Closed entries, one lot each", pnlClass(s.realized_pnl)),
    kpi("Open P&L", money(s.open_pnl), "At the last saved price", pnlClass(s.open_pnl)),
    kpi("Total P&L", money(s.total_pnl), `${s.total_points > 0 ? "+" : ""}${amount(s.total_points)} points · gross before costs`, pnlClass(s.total_pnl)),
  ].join(""));
  setHtml("#report-daily", data.daily.length
    ? data.daily.map((day) => `<tr>
        <td>${h(dateLabel(day.session_date))}</td><td class="num">${integer(day.entries)}</td><td class="num">${integer(day.open)}</td>
        <td class="num">${integer(day.targets)}</td><td class="num">${integer(day.stop_losses)}</td><td class="num">${integer(day.expired)}</td>
        <td class="num ${pnlClass(day.pnl_points)}">${day.pnl_points > 0 ? "+" : ""}${amount(day.pnl_points)}</td>
        <td class="num ${pnlClass(day.pnl)}">${money(day.pnl)}</td></tr>`).join("")
    : '<tr><td colspan="8"><p class="empty-state compact">No saved entries in this date range.</p></td></tr>');
  const points = rows.reduce((sum, row) => sum + row.pnl_points, 0);
  const pnl = rows.reduce((sum, row) => sum + row.pnl, 0);
  setHtml("#report-body", rows.length
    ? rows.map(reportRow).join("") + `<tr class="total">    <td colspan="11">Total · ${rows.length} entr${rows.length === 1 ? "y" : "ies"}</td>
        <td class="num ${pnlClass(points)}">${points > 0 ? "+" : ""}${amount(points)}</td>
        <td class="num ${pnlClass(pnl)}">${money(pnl)}</td></tr>`
        : '<tr><td colspan="13"><p class="empty-state compact">No entries match these filters.</p></td></tr>');
}

async function refreshReport() {
  const from = document.querySelector("#report-from").value;
  const to = document.querySelector("#report-to").value;
  const query = new URLSearchParams();
  if (from) query.set("from", from);
  if (to) query.set("to", to);
  state.report = await request(`/api/market-report?${query}`);
  renderReport();
}

function applyReportRange(range) {
  const { from, to } = reportRange(range);
  document.querySelector("#report-from").value = from;
  document.querySelector("#report-to").value = to;
  document.querySelectorAll("[data-report-range]").forEach((button) =>
    button.classList.toggle("active", button.dataset.reportRange === range));
  return refreshReport();
}

async function downloadReport(format, button) {
  const query = new URLSearchParams({ format, outcome: state.reportFilter });
  const from = document.querySelector("#report-from").value;
  const to = document.querySelector("#report-to").value;
  if (from) query.set("from", from);
  if (to) query.set("to", to);
  button.disabled = true;
  try {
    const response = await fetch(`/api/market-report/export?${query}`);
    if (!response.ok) {
      const failure = await response.json().catch(() => ({}));
      throw new Error(failure.error || `Export failed (${response.status}).`);
    }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] || `market-report.${format}`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = !reportRows().length;
  }
}

function exportReportCsv() {
  const rows = reportRows();
  if (!rows.length) return;
  const header = ["Session", "Side", "Expiry", "Strike", "Entry time", "Entry price", "Target", "Stop loss", "MSL", "TSL", "Type", "Exit time", "Exit price", "Last price", "Points", "P&L (INR)", "Lot size"];
  const csv = [header, ...rows.map((row) => [
    row.session_date, row.option_type, row.expiry, row.strike, row.entry_time, row.entry_price, row.target, row.stop,
    row.main_stop, row.trailing_stop,
    row.outcome, row.exit_time || "", row.exit_price ?? "", row.last_price ?? "", row.pnl_points, row.pnl, row.lot_size,
  ])].map((row) => row.map((cell) => `"${String(cell).replace(/"/g, '""')}"`).join(",")).join("\r\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  link.download = `market-report-${todayString()}.csv`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

/* ───────── Automation banner ───────── */

function isBuilding() {
  return Boolean(state.generating || state.automation?.session_building);
}

// A preview can come from the page's own dashboard or from the background generator, so the
// button follows whichever one exists and always saves that preview's own date.
function syncSaveButton() {
  const button = document.querySelector("#save-session");
  const shown = state.dashboard?.trade_session;
  const background = state.automation?.session_for_next;
  const target = shown?.status === "preview"
    ? shown.session_date
    : background?.status === "preview" ? background.session_date : null;
  const calendar = state.dashboard?.calendar;
  const notTradingDay = Boolean(
    target && shown?.session_date === target && calendar && !calendar.is_trading_day
  );
  state.savePreviewDate = target;
  button.hidden = !target;
  button.disabled = !target || isBuilding() || notTradingDay;
}

function renderAutomation() {
  const status = state.automation;
  if (!status) return;
  const indicator = document.querySelector("#automation-indicator");
  const button = document.querySelector("#create-session");
  const title = document.querySelector("#automation-title");
  const detail = document.querySelector("#automation-detail");
  const connection = document.querySelector("#dhan-connection-status");
  const session = status.session_for_next;
  const building = isBuilding();
  indicator.className = "automation-indicator";
  indicator.hidden = building;
  document.querySelector("#automation-spinner").hidden = !building;
  document.querySelector("#build-progress").hidden = !building;
  document.querySelector("#view-overview").classList.toggle("is-busy", building);
  button.disabled = !status.can_create_session || building;
  button.textContent = building
    ? "Fetching data…"
    : status.morning_catch_up
    ? "Generate today's preview"
    : session?.status === "preview"
      ? "Refresh preview"
      : status.cutoff_reached
        ? "Generate next session"
        : "Generate today's session";
  if (building) {
    document.querySelector("#export-pdf").disabled = true;
  }
  syncSaveButton();
  connection.textContent = status.access_token_valid
    ? `${status.auto_authorization ? "Auto-authorized" : "Token valid"} · until ${String(status.access_token_expiry).slice(0, 16).replace("T", " ")}`
    : status.auto_authorization
      ? (status.auto_authorization_error ? "Auto-authorization failed" : "Authorizing automatically…")
      : status.credentials_configured ? "Authorization required" : "Not connected";
  if (status.active_credential_set && status.primary_credential_set
      && status.active_credential_set !== status.primary_credential_set) {
    connection.textContent += " · backup account in use";
  }
  renderDhanSets(status);
  renderHome();
  updateTopChips();
  if (building) {
    title.textContent = `Fetching Dhan data · ${dateLabel(status.preferred_session_date)}`;
    detail.textContent = "Downloading NIFTY candles and option-chain data from Dhan. This can take a few minutes; the page updates when it finishes.";
    return;
  }
  if (session?.status === "preview") {
    indicator.classList.add("waiting");
    title.textContent = `Review session preview · ${dateLabel(session.session_date)}`;
    detail.textContent = `Data through ${dateLabel(session.data_as_of)}. Nothing is stored until you confirm Save; PDF export is available now.`;
    return;
  }
  if (session?.status === "complete") {
    indicator.classList.add("ready");
    title.textContent = `Session saved · ${dateLabel(session.session_date)}`;
    detail.textContent = `Saved Dhan market data through ${dateLabel(session.data_as_of)}.`;
    return;
  }
  if (!status.credentials_configured) {
    title.textContent = "Connect Dhan for automatic sessions";
    detail.textContent = "Enter your Dhan client ID, PIN and TOTP secret in Settings & data. The access token is then renewed automatically.";
    return;
  }
  if (!status.access_token_valid && status.auto_authorization) {
    indicator.classList.add("waiting");
    title.textContent = status.auto_authorization_error ? "Automatic Dhan authorization failed" : "Authorizing Dhan automatically";
    detail.textContent = status.auto_authorization_error
      || "The app is generating a fresh access token from the saved PIN and TOTP secret.";
    return;
  }
  if (!status.access_token_valid) {
    title.textContent = "Dhan authorization required";
    detail.textContent = "Save your PIN and TOTP secret in Settings & data for automatic renewal, or use Save & connect to approve in the browser (expires after 24 hours).";
    return;
  }
  if (session?.status === "failed") {
    indicator.classList.add("waiting");
    title.textContent = `Dhan refresh needs attention · ${dateLabel(session.session_date)}`;
    detail.textContent = session.error_message || "Check the Dhan connection and retry.";
    return;
  }
  if (status.session_error) {
    indicator.classList.add("waiting");
    title.textContent = `Waiting for Dhan data · ${dateLabel(status.preferred_session_date)}`;
    detail.textContent = status.session_error;
    return;
  }
  if (session?.status === "running") {
    indicator.classList.add("waiting");
    title.textContent = `Building session · ${dateLabel(session.session_date)}`;
    detail.textContent = "Downloading NIFTY candles and option-chain data from Dhan.";
    return;
  }
  if (status.morning_catch_up) {
    indicator.classList.add("waiting");
    title.textContent = `Today's session · ${dateLabel(status.preferred_session_date)}`;
    detail.textContent = `You can prepare today's session before ${status.session_cutoff_time} IST using the latest completed market candles.`;
    return;
  }
  if (!status.is_market_day) {
    title.textContent = "NSE is closed today";
    detail.textContent = `The next trading session is ${dateLabel(status.preferred_session_date)}.`;
    return;
  }
  if (!status.cutoff_reached) {
    indicator.classList.add("waiting");
    title.textContent = `Today's session · ${dateLabel(status.preferred_session_date)}`;
    detail.textContent = `Before ${status.session_cutoff_time} IST, generated data is assigned to today. ${autoDetail(status)}`;
    return;
  }
  indicator.classList.add("waiting");
  title.textContent = `Next session · ${dateLabel(status.preferred_session_date)}`;
  detail.textContent = autoDetail(status);
}

function autoDetail(status) {
  if (!status.auto_generate_session) return `Automatic generation is off (Strategy rules → Session cutoff). Use Generate preview after ${status.session_cutoff_time} IST.`;
  const save = status.auto_save_session ? "saved automatically" : "saved when you confirm";
  return `Generated automatically after ${status.session_cutoff_time} IST (or as soon as the app is running again if it was off), then ${save}.`;
}

/* ───────── Boot ───────── */

function finishBoot() {
  document.body.classList.remove("app-loading");
  document.querySelector("#boot-screen").hidden = true;
}

async function initializeApp() {
  // The version is public, so it can be shown while the license check is still running.
  fetch("/api/version").then((response) => response.json()).then(({ version }) => {
    setText("#app-version", /^\d/.test(version) ? `v${version}` : version);
    document.querySelector("#app-version-row").title = `Kryllix Trade ${version}`;
  }).catch(quietError);
  refreshUpdate().catch(quietError);
  try {
    // The workspace stays hidden behind the boot screen until the license is known,
    // so a refresh never flashes Settings before the real landing page.
    const license = await refreshLicenseStatus();
    if (license.active) {
      await refreshAutomation();
      await refreshIntegrationSettings();
      await refreshStrategySettings();
      setSessionDate(initialSessionDate(state.automation));
      await refreshDashboard();
      state.home = state.dashboard;
      state.liveTest = await request("/api/live-test").catch(() => null);
      await refreshBuyingHome();
      await refreshSilverHome();
      renderHome();
      // The tray menu opens pages with a #view link.
      const linked = window.location.hash.slice(1);
      if (linked && document.querySelector(`#view-${CSS.escape(linked)}`)) showView(linked);
      else navigate("dashboard");
      pollAlerts().catch(quietError);
      updateTopChips();
      refreshNseLiveQuote();
    }
  } catch (error) {
    notify(error.message, "error");
  } finally {
    finishBoot();
  }
}

/* ───────── Dashboard (landing page) ───────── */

function sessionPill(status, building) {
  if (building) return '<span class="status-pill building"><span class="spinner small"></span>Fetching data</span>';
  const session = status?.session_for_next;
  if (session?.status === "preview") return '<span class="status-pill warn">Preview · not saved</span>';
  if (session?.status === "complete") return '<span class="status-pill match">Saved session</span>';
  return '<span class="status-pill">No session yet</span>';
}

function renderHomeStatus() {
  const status = state.automation;
  const license = state.license;
  if (!status) return "";
  const live = state.liveTest;
  const liveTile = live?.status === "running"
    ? [money(live.legs.reduce((sum, leg) => sum + Number(leg.pnl || 0), 0)), `Live monitor running · ${live.alerts?.length || 0} alert${live.alerts?.length === 1 ? "" : "s"}`, "ok"]
    : status.desktop_alerts
      ? ["Armed", status.is_market_day ? "Starts when today's session exists" : "Market closed today", "idle"]
      : ["Alerts off", "Enable in Settings → Alerts", "idle"];
  const dhan = status.access_token_valid
    ? ["Connected", status.auto_authorization ? "Token renews automatically" : "Browser-approved token", "ok"]
    : status.auto_authorization
      ? [status.auto_authorization_error ? "Authorization failed" : "Authorizing…", status.auto_authorization_error || "Generating a fresh token", status.auto_authorization_error ? "bad" : "wait"]
      : status.credentials_configured
        ? ["Authorization required", "Open Settings & data", "bad"]
        : ["Not connected", "Add Dhan credentials in Settings", "bad"];
  const session = status.session_for_next;
  const sessionTile = isBuilding()
    ? ["Fetching data", `Session ${dateLabel(status.preferred_session_date)}`, "wait"]
    : session?.status === "complete"
      ? [dateLabel(status.preferred_session_date), "Saved session ready", "ok"]
      : session?.status === "preview"
        ? [dateLabel(status.preferred_session_date), "Preview · review and save", "wait"]
        : [dateLabel(status.preferred_session_date), status.is_market_day ? `Data fetched after ${status.session_cutoff_time} IST` : "Market closed today", "idle"];
  const days = license?.days_remaining;
  const licenseTile = license?.active
    ? [Number.isInteger(days) ? `${integer(days)} day${days === 1 ? "" : "s"} left` : "Active", license.end_date ? `Expires ${dateLabel(license.end_date)}` : "License active", Number.isInteger(days) && days <= 7 ? "wait" : "ok"]
    : ["Inactive", "Activate in Settings", "bad"];
  const tile = ([title, detail, tone], label) =>
    `<div class="status-tile ${tone}"><span class="status-dot"></span><div><small>${h(label)}</small><strong>${h(title)}</strong><em>${h(detail)}</em></div></div>`;
  return tile(dhan, "Dhan connection") + tile(sessionTile, "Next trading session") + tile(marketDataTile(status), "Market data · 3 months") + tile(liveTile, "Live monitor") + tile(licenseTile, "License");
}

// The app keeps the last three months of NIFTY 1-minute candles locally and fills gaps in the
// background, so sessions, backtests and charts read from disk instead of calling Dhan again.
function marketDataTile(status) {
  const cache = status.market_cache;
  if (!cache || !Number.isInteger(cache.nifty_expected_days)) return ["—", "Status unavailable", "idle"];
  const { nifty_complete_days: done, nifty_expected_days: total } = cache;
  const summary = `${integer(done)} of ${integer(total)} days`;
  if (total && done >= total) return [summary, `Saved on this PC since ${dateLabel(cache.from_date)}`, "ok"];
  if (!status.access_token_valid) return [summary, "Connect Dhan to download the rest", "bad"];
  if (cache.offline) return [summary, "No internet · retries automatically", "wait"];
  return [summary, cache.last_error ? "Paused · retries automatically" : "Downloading in the background", "wait"];
}

// Full detail lives in Settings & data → Market data; the Overview only shows the tile.
function renderMarketDataPanel(status) {
  const cache = status?.market_cache;
  if (!cache) return;
  const [days, detail] = marketDataTile(status);
  setText("#market-data-days", days);
  setText("#market-data-state", detail);
  setText("#market-data-since", cache.from_date ? dateLabel(cache.from_date) : "—");
  const coverage = cache.coverage;
  setText("#market-data-checked", coverage?.checked_at ? stampLabel(coverage.checked_at) : "Starting…");
  const part = (item, unit, side) => {
    if (!item) return "Checking…";
    if (!item.enabled) return "Strategy switched off";
    // Option candles are only needed for contracts in saved sessions; NIFTY is shared above.
    if (!item.total) return side ? `Nothing due yet · ${side} contracts download from their session day` : "Nothing to download yet";
    const left = item.total - item.saved;
    return left <= 0 ? `All ${integer(item.total)} ${unit} saved` : `${integer(item.saved)} of ${integer(item.total)} ${unit} · ${integer(left)} to go`;
  };
  setText("#market-data-nifty", part(coverage?.nifty, "days"));
  setText("#market-data-sell", part(coverage?.sell, "contract-days", "SELL"));
  setText("#market-data-buy", part(coverage?.buy, "contract-days", "BUY"));
  setText("#market-cache-status", marketCacheMessage(cache));
  const pending = coverage?.pending || [];
  const count = coverage?.pending_count || 0;
  setText("#market-pending-summary", !coverage
    ? "Checking what is missing…"
    : count === 0
      ? "Nothing is missing: every day and contract SELL and BUY need is saved on this PC."
      : `${integer(count)} item${count === 1 ? "" : "s"} not saved yet${count > pending.length ? ` (showing the oldest ${pending.length})` : ""}. They download automatically.`);
  document.querySelector("#market-pending-wrap").hidden = pending.length === 0;
  setHtml("#market-pending-body", pending.map((item) =>
    `<tr><td>${h(dateLabel(item.session_date))}</td><td>${h(item.part)}</td><td>${h(item.contract)}</td><td>${h(item.reason)}</td></tr>`).join(""));
}

function marketCacheMessage(cache) {
  const parts = [];
  const total = cache.nifty_expected_days;
  if (cache.offline) {
    parts.push("No internet connection right now. Downloads pause and start again on their own once the PC is back online; nothing is lost.");
  }
  if (Number.isInteger(total) && cache.nifty_complete_days < total) {
    parts.push(`NIFTY history: ${integer(cache.nifty_complete_days)} of ${integer(total)} trading days since ${dateLabel(cache.from_date)} are saved. The rest download in the background, a few requests at a time, to stay within Dhan's limits.`);
  } else if (Number.isInteger(total)) {
    parts.push("All NIFTY history for the last 3 months is saved.");
  }
  if (cache.failed_attempts) {
    parts.push(`${integer(cache.failed_attempts)} download${cache.failed_attempts === 1 ? "" : "s"} did not complete and will be tried again automatically.`);
    if (cache.latest_failure) parts.push(`Last problem (${dateLabel(cache.latest_failure.session_date)}): ${cache.latest_failure.error_message}`);
  }
  if (cache.last_error && !cache.offline) parts.push(`Background download: ${cache.last_error}`);
  return parts.join(" ");
}

function setupGlossary(side) {
  const direction = side === "buy"
    ? "BUY: profit when the premium rises to Target"
    : "SELL: profit when the premium falls to Target";
  return `<p class="setup-glossary"><b>${direction}.</b> Entry = order price · Stop loss = exit if the trade goes wrong · MSL = main stop loss · TSL = trailing stop loss from the 2-day range.</p>`;
}

function strategyCardMarkup(strategy, data, status) {
  const building = isBuilding();
  const market = data?.market;
  const session = data?.trade_session;
  const meta = data
    ? `Session ${dateLabel(session?.session_date || data.as_of)}${session?.data_as_of ? ` · Data through ${dateLabel(session.data_as_of)}` : ""}`
    : "Loading latest data…";
  const refs = market
    ? [["2-day high", market.highest_high], ["2-day low", market.lowest_low], ["PUT SELL strike", market.put_base], ["CALL SELL strike", market.call_base]]
      .map(([label, value]) => `<div><span>${h(label)}</span><strong>${amount(value)}</strong></div>`).join("")
    : "";
  const gapRefs = data?.gap_market
    ? `<div class="ref-strip gap-ref-strip">${[
      ["15m NIFTY HH", data.gap_market.nifty_high_15m],
      ["15m NIFTY LL", data.gap_market.nifty_low_15m],
      ["Gap PUT base", data.gap_market.put_base],
      ["Gap CALL base", data.gap_market.call_base],
    ].map(([label, value]) => `<div><span>${h(label)}</span><strong>${amount(value)}</strong></div>`).join("")}</div>`
    : "";
  const setups = data
    ? `<div class="setup-grid">
        <article class="setup-card">${setupMarkup("PUT", data.recommendations.PUT, data)}</article>
        <article class="setup-card">${setupMarkup("CALL", data.recommendations.CALL, data)}</article>
      </div>`
    : '<div class="setup-grid"><article class="setup-card skeleton"></article><article class="setup-card skeleton"></article></div>';
  return `
    <section class="strategy-panel${building ? " is-busy" : ""}" data-strategy-card="${h(strategy.id)}">
      <header class="strategy-panel-head">
        <span class="strategy-icon large">${h(strategy.icon)}</span>
        <div class="strategy-title"><h2>${h(strategy.name)}</h2><p>${h(strategy.description)}</p></div>
        <div class="strategy-meta">${sessionPill(status, building)}<small>${h(meta)}</small></div>
      </header>
      ${refs ? `<div class="ref-strip">${refs}</div>` : ""}
      ${gapRefs}
      <div class="section-label">Potential setups</div>
      ${setupGlossary("sell")}
      ${setups}
      <footer class="strategy-actions">
        <button class="primary-button" type="button" data-view="overview">Open strategy →</button>
        <button class="secondary-button" type="button" data-view="chain">Option chain</button>
        <button class="secondary-button" type="button" data-view="backtest">Backtest / Live Test</button>
        <button class="secondary-button" type="button" data-view="sessions">Session history</button>
      </footer>
    </section>`;
}

function renderHome() {
  const status = state.automation;
  setHtml("#dashboard-status", renderHomeStatus());
  setHtml(
    "#dashboard-strategies",
    enabledStrategies().map((strategy) => strategy.id === BUYING_ID
      ? buyingCardMarkup(strategy, state.buyingHome, status)
      : strategy.id === SILVER_ID ? silverCardMarkup(strategy, state.silverHome)
        : strategyCardMarkup(strategy, state.home, status)).join(""),
  );
}

/* ───────── Strategy pages ───────── */

function renderDashboard() {
  const data = state.dashboard;
  const market = data.market;
  const session = data.trade_session;
  renderNseLiveQuote();
  const sessionDate = session?.session_date || data.as_of;
  const dataThrough = session?.data_as_of || market?.bars?.[0]?.date;
  setText(
    "#snapshot-date",
    `Session: ${dateLabel(sessionDate)}${dataThrough ? ` · Data through: ${dateLabel(dataThrough)}` : ""}`,
  );
  setText(
    "#report-status",
    session?.status === "preview"
      ? "Preview · not saved"
      : session?.status === "complete" ? "Saved session"
        : data.as_of > (state.automation?.current_ist?.slice(0, 10) || todayString())
          ? "Upcoming · no session yet" : "Market snapshot",
  );
  setText("#metric-high", market ? amount(market.highest_high) : "—");
  setText("#metric-low", market ? amount(market.lowest_low) : "—");
  setText("#metric-put", market ? amount(market.put_base) : "—");
  setText("#metric-call", market ? amount(market.call_base) : "—");
  document.querySelector("#put-setup").innerHTML = setupMarkup("PUT", data.recommendations.PUT, data);
  document.querySelector("#call-setup").innerHTML = setupMarkup("CALL", data.recommendations.CALL, data);
  document.querySelector("#expiry-list").innerHTML = data.expiries.map((expiry, index) => `
    <div class="expiry-item"><small>WEEK ${String(index + 1).padStart(2, "0")}</small><strong>${h(dateLabel(expiry, SHORT_DATE))}</strong></div>
  `).join("");
  renderMarket(data);
  renderChain(data);
  renderSettings(data.settings);
  renderHolidays(data.holidays);
  renderMcxHolidays(data.mcx_holidays || []);
  renderSessionHistory(data.session_history || []);
  const calendar = data.calendar;
  const notTradingDay = Boolean(calendar && !calendar.is_trading_day);
  document.querySelector("#calendar-warning").hidden = !notTradingDay;
  if (notTradingDay) {
    setText("#calendar-warning-title", `${dateLabel(data.as_of)} is not a trading day`);
    setText("#calendar-warning-detail", `${calendar.reason}. No session can be created, saved or live-tested for this date.`);
  }
  document.querySelector("#export-pdf").disabled = !market || isBuilding();
  const syncedAt = data.holiday_last_sync_at;
  document.querySelector("#holiday-sync-status").textContent = syncedAt
    ? `Last refreshed ${syncedAt.replace("T", " ")} IST.`
    : "The calendar will refresh automatically within an hour.";
  renderAutomation();
  updateBreadcrumb();
  renderSessionCalendar();
}

function renderSessionHistory(sessions) {
  document.querySelector("#session-history-count").textContent =
    `${sessions.length} session${sessions.length === 1 ? "" : "s"}`;
  document.querySelector("#session-history").innerHTML = sessions.length
    ? sessions.map((session) => `
      <tr class="session-row" data-session-open data-session-date="${h(session.session_date)}">
        <td><button class="history-open" type="button" data-session-open data-session-date="${h(session.session_date)}">${h(dateLabel(session.session_date))}</button></td>
        <td>${h(dateLabel(session.data_as_of))}</td>
        <td>${session.status === "preview" ? "Preview · memory only" : "Saved"}</td>
        <td class="history-actions">
          ${session.status === "saved"
            ? `<button class="history-delete" type="button" data-session-delete data-session-date="${h(session.session_date)}">Delete</button>`
            : ""}
        </td>
      </tr>
    `).join("")
    : '<tr><td colspan="4" class="empty-cell">No sessions saved yet. A preview appears here after Dhan data is fetched.</td></tr>';
}

function setupMarkup(optionType, recommendation, data) {
  const isPut = optionType === "PUT";
  const label = isPut ? "PUT SELL" : "CALL SELL";
  const badge = isPut ? "P" : "C";
  const side = isPut ? "put" : "call";
  const settings = data.settings;
  const gapMarkup = gapScenarioMarkup(optionType, data);
  if (!recommendation) {
    const marketReady = Boolean(data.market);
    return `
      <div class="setup-top"><div class="setup-name"><span class="side-badge ${side}">${badge}</span><div><strong>${label}</strong><small>${marketReady ? "Waiting for a qualifying quote" : "Market references not available"}</small></div></div><span class="status-pill">No match</span></div>
      <div class="setup-empty">${marketReady
        ? `No Dhan quote currently meets the ${h(settings.premium_pct)}% premium threshold and ${integer(settings.min_open_interest)} minimum open interest.`
        : "Dhan market sessions are needed to calculate reference strikes."}</div>${gapMarkup}`;
  }
  const levels = recommendation.levels;
  return `
    <div class="setup-top"><div class="setup-name"><span class="side-badge ${side}">${badge}</span><div><strong>${label}</strong><small>Nearest premium above target in earliest expiry</small></div></div><span class="status-pill match">Rule matched</span></div>
    <div class="setup-contract">${h(settings.symbol)} ${h(dateLabel(recommendation.expiry, SHORT_DATE).toUpperCase())} ${h(amount(recommendation.strike))} ${optionType} <span>· ${h(dateLabel(recommendation.expiry))}</span></div>
    <div class="setup-stats">
      <div><span>Entry</span><strong>${amount(levels.entry)}</strong></div>
      <div class="good"><span>Target</span><strong>${amount(levels.target)}</strong></div>
      <div class="bad"><span>Stop loss</span><strong>${amount(levels.stop_loss)}</strong></div>
      <div title="Main stop loss"><span>MSL</span><strong>${amount(levels.main_stop)}</strong></div>
      <div title="Trailing stop loss"><span>TSL</span><strong>${amount(levels.trailing_stop)}</strong></div>
      <div><span>2-day low</span><strong>${amount(recommendation.premium)}</strong></div>
      <div><span>Open interest</span><strong>${integer(recommendation.open_interest)}</strong></div>
    </div>${gapMarkup}`;
}

function gapScenarioMarkup(optionType, data) {
  const scenario = data.gap_scenarios?.[optionType];
  if (!scenario) return "";
  const title = `${optionType === "PUT" ? "PUT" : "CALL"} gap-in scenario`;
  const window = scenario.option_window;
  if (scenario.status === "not_recorded") {
    return `<section class="gap-scenario"><strong>${title}</strong><p>Gap check runs after the 09:15–09:30 market window. The normal setup above is shown for reference.</p></section>`;
  }
  if (scenario.status === "pending") {
    return `<section class="gap-scenario"><strong>${title}</strong><p>Waiting for or calculating the 09:15–09:30 window. No gap-adjusted setup is active yet.</p></section>`;
  }
  if (scenario.status === "failed") {
    return `<section class="gap-scenario is-unavailable"><strong>${title} · unavailable</strong><p>${h(scenario.error_message || "The 15-minute data could not be verified.")} The normal values remain visible, but this side is disabled until the gap check succeeds.</p></section>`;
  }
  if (scenario.status === "no_normal_setup") {
    return `<section class="gap-scenario"><strong>${title}</strong><p>No normal setup exists for this side, so there is no entry to test for a gap.</p></section>`;
  }
  const triggerDetails = window
    ? `<p>Original contract 09:15–09:30 low: <strong>${amount(window.low)}</strong>; entry floor: <strong>${amount(scenario.entry_floor)}</strong>.</p>`
    : "";
  if (scenario.status === "not_triggered") {
    return `<section class="gap-scenario"><strong>${title} · not triggered</strong>${triggerDetails}<p>${h(scenario.message || "The normal setup remains active.")}</p></section>`;
  }
  if (scenario.status === "unavailable") {
    return `<section class="gap-scenario is-unavailable"><strong>${title} · triggered, no valid setup</strong>${triggerDetails}<p>${h(scenario.message || "This side is disabled for trading and tests.")}</p></section>`;
  }
  const recommendation = scenario.recommendation;
  if (!recommendation) return "";
  const levels = recommendation.levels;
  return `<section class="gap-scenario is-active">
    <strong>${title} · active for Holdings and tests</strong>${triggerDetails}
    <div class="gap-contract">${h(data.settings.symbol)} ${h(dateLabel(recommendation.expiry, SHORT_DATE).toUpperCase())} ${h(amount(recommendation.strike))} ${optionType}</div>
    <div class="gap-stats">
      <span>15m low <b>${amount(recommendation.low_15m)}</b></span>
      <span>15m high <b>${amount(recommendation.high_15m)}</b></span>
      <span>2DHH <b>${amount(recommendation.two_day_high)}</b></span>
      <span>Entry <b>${amount(levels.entry)}</b></span>
      <span>Target <b>${amount(levels.target)}</b></span>
      <span>Stop <b>${amount(levels.stop_loss)}</b></span>
      <span>MSL <b>${amount(levels.main_stop)}</b></span>
      <span>TSL <b>${amount(levels.trailing_stop)}</b></span>
      <span>OI <b>${integer(recommendation.open_interest)}</b></span>
    </div>
  </section>`;
}

function renderMarket(data) {
  const bars = data.bars;
  document.querySelector("#bar-count").textContent = `${bars.length} session${bars.length === 1 ? "" : "s"}`;
  document.querySelector("#bars-table").innerHTML = bars.length
    ? bars.map((bar) => `<tr><td>${h(dateLabel(bar.date))}</td><td>${amount(bar.high)}</td><td>${amount(bar.low)}</td><td>${amount(bar.high - bar.low)}</td></tr>`).join("")
    : '<tr><td colspan="4" class="empty-cell">No Dhan market sessions imported yet.</td></tr>';

  const reference = data.market;
  document.querySelector("#reference-levels").innerHTML = reference
    ? `<div class="reference-row"><span>Sessions used</span><strong>${h(dateLabel(reference.bars[0].date, SHORT_DATE))} · ${h(dateLabel(reference.bars[1].date, SHORT_DATE))}</strong></div>
       <div class="reference-row"><span>2-day highest high</span><strong>${amount(reference.highest_high)}</strong></div>
       <div class="reference-row"><span>2-day lowest low</span><strong>${amount(reference.lowest_low)}</strong></div>
       <div class="reference-row"><span>Buffered put reference</span><strong>${amount(reference.put_base)}</strong></div>
       <div class="reference-row"><span>Buffered call reference</span><strong>${amount(reference.call_base)}</strong></div>`
    : '<div class="setup-empty">Dhan market sessions will populate reference levels after the next data refresh.</div>';
  renderGapMarket(data);
}

function renderGapMarket(data) {
  const targets = document.querySelectorAll("[data-gap-reference]");
  if (!targets.length) return;
  const reference = data.gap_market;
  if (!reference) {
    targets.forEach((target) => {
      target.innerHTML = '<div class="setup-empty">The separate gap scenario uses NIFTY data from 09:15–09:30. It appears after that window is checked.</div>';
    });
    return;
  }
  const markup = `
    <div class="reference-row"><span>15-minute NIFTY highest high</span><strong>${amount(reference.nifty_high_15m)}</strong></div>
    <div class="reference-row"><span>15-minute NIFTY lowest low</span><strong>${amount(reference.nifty_low_15m)}</strong></div>
    <div class="reference-row"><span>Buffered gap PUT base</span><strong>${amount(reference.put_base)}</strong></div>
    <div class="reference-row"><span>Buffered gap CALL base</span><strong>${amount(reference.call_base)}</strong></div>`;
  targets.forEach((target) => { target.innerHTML = markup; });
}

function renderChain(data) {
  document.querySelector("#quote-count").textContent = `${data.quotes.length} quote${data.quotes.length === 1 ? "" : "s"}`;
  document.querySelector("#quotes-table").innerHTML = data.quotes.length
    ? [...data.quotes].sort((a, b) => b.updated_at.localeCompare(a.updated_at)).map((quote) => `
      <tr><td>${h(dateLabel(quote.expiry))}</td><td>${h(quote.option_type)}</td><td>${amount(quote.strike)}</td><td>${amount(quote.high_2d)}</td><td>${amount(quote.low_2d)}</td><td>${integer(quote.open_interest)}</td><td>${h(quote.updated_at.replace("T", " ").slice(0, 16))}</td></tr>`).join("")
    : '<tr><td colspan="7" class="empty-cell">No Dhan option quotes imported yet.</td></tr>';
  renderChainSide("PUT", data);
  renderChainSide("CALL", data);
}

function renderChainSide(optionType, data) {
  const rows = data.strikes[optionType] || [];
  const recommendation = data.recommendations[optionType];
  const el = document.querySelector(`#${optionType.toLowerCase()}-table`);
  if (!rows.length) {
    el.innerHTML = '<div class="setup-empty">Dhan market sessions are needed to generate the strike ladder.</div>';
    el.innerHTML += gapChainMarkup(optionType, data);
    return;
  }
  const quoteMap = new Map(data.quotes
    .filter((quote) => quote.option_type === optionType)
    .map((quote) => [`${quote.expiry}|${Number(quote.strike)}`, quote]));
  const head = `<table class="chain-table"><thead><tr><th>Strike</th><th>Target</th>${data.expiries.map((expiry, index) =>
    `<th title="Week ${index + 1} expiry · ${h(dateLabel(expiry))}">${h(dateLabel(expiry, SHORT_DATE))}</th>`).join("")}</tr></thead><tbody>`;
  const body = rows.map((row) => {
    const cells = data.expiries.map((expiry) => {
      const quote = quoteMap.get(`${expiry}|${Number(row.strike)}`);
      if (!quote) return '<td class="muted-cell">—</td>';
      const matched = quote.low_2d > row.target_premium
        && quote.open_interest != null
        && quote.open_interest >= data.settings.min_open_interest;
      const selected = recommendation?.expiry === expiry
        && Number(recommendation.strike) === Number(row.strike);
      const observedPrice = quote.low_2d ?? quote.last_price;
      const priceLabel = quote.low_2d == null ? "LTP" : "2D low";
      const cellClass = selected ? "selected-cell" : matched ? "match-cell" : "";
      const tag = selected
        ? '<br><span class="match-tag selected-tag">SELECTED</span>'
        : matched ? '<br><span class="match-tag">MATCH</span>' : "";
      return `<td class="${cellClass}">${amount(observedPrice)}<br><small>${priceLabel} · ${integer(quote.open_interest)} OI</small>${tag}</td>`;
    }).join("");
    return `<tr><td><strong>${amount(row.strike)}</strong></td><td>${amount(row.target_premium)}</td>${cells}</tr>`;
  }).join("");
  el.innerHTML = `<div class="table-wrap">${head}${body}</tbody></table></div>${gapChainMarkup(optionType, data)}`;
}

function gapChainMarkup(optionType, data) {
  const scenario = data.gap_scenarios?.[optionType];
  if (!scenario || scenario.status === "not_recorded" || scenario.status === "pending") {
    return `<p class="gap-chain-note">The separate 15-minute option chain appears if this side triggers its gap check.</p>`;
  }
  if (scenario.status === "not_triggered") {
    return `<p class="gap-chain-note">Gap check not triggered. The normal option chain above remains active.</p>`;
  }
  if (scenario.status === "no_normal_setup") {
    return `<p class="gap-chain-note">No normal setup exists, so there is no gap chain for this side.</p>`;
  }
  if (scenario.status === "failed") {
    return `<p class="gap-chain-note is-unavailable">Gap check failed: ${h(scenario.error_message || "15-minute data unavailable.")}</p>`;
  }
  const strikes = scenario.strikes || [];
  const quotes = scenario.quotes || [];
  if (!strikes.length) {
    return `<p class="gap-chain-note is-unavailable">${h(scenario.message || "No gap-generated strikes are available.")}</p>`;
  }
  const quoteMap = new Map(quotes.map((quote) => [
    `${quote.expiry}|${Number(quote.strike)}`,
    quote,
  ]));
  const recommendation = scenario.recommendation;
  const header = `<h3 class="docs-subheading">Gap-regenerated option chain · 15-minute data</h3>
    <div class="table-wrap"><table class="chain-table"><thead><tr><th>Strike</th><th>Threshold</th>${data.expiries.map((expiry, index) =>
    `<th title="Week ${index + 1} expiry · ${h(dateLabel(expiry))}">${h(dateLabel(expiry, SHORT_DATE))}</th>`).join("")}</tr></thead><tbody>`;
  const body = strikes.map((row) => {
    const cells = data.expiries.map((expiry) => {
      const quote = quoteMap.get(`${expiry}|${Number(row.strike)}`);
      if (!quote || !quote.security_id) return '<td class="muted-cell">—</td>';
      const matched = quote.low_15m != null
        && quote.low_15m > row.target_premium
        && quote.open_interest != null
        && quote.open_interest >= data.settings.min_open_interest;
      const selected = recommendation?.expiry === expiry
        && Number(recommendation.strike) === Number(row.strike);
      const tag = selected
        ? '<br><span class="match-tag selected-tag">GAP SELECTED</span>'
        : matched ? '<br><span class="match-tag">MATCH</span>' : "";
      return `<td class="${selected ? "selected-cell" : matched ? "match-cell" : ""}">${quote.low_15m == null ? "—" : amount(quote.low_15m)}<br><small>15m low · ${integer(quote.open_interest)} OI</small>${tag}</td>`;
    }).join("");
    return `<tr><td><strong>${amount(row.strike)}</strong></td><td>${amount(row.target_premium)}</td>${cells}</tr>`;
  }).join("");
  return `${header}${body}</tbody></table></div>`;
}

function renderSettings(settings) {
  const rows = [
    ["Underlying", settings.symbol],
    ["Reference buffer", `${settings.buffer_pct}%`],
    ["Strike interval", `${amount(settings.strike_step)} points`],
    ["Premium threshold", `${settings.premium_pct}%`],
    ["Minimum open interest", integer(settings.min_open_interest)],
    ["Entry discount", `${settings.entry_discount_pct}%`],
    ["Target reduction", `${settings.target_pct}%`],
    ["Main stop increase", `${settings.main_stop_pct}%`],
    ["Trailing stop increase", `${settings.trailing_stop_pct}%`],
    ["Holdings gap-up stop loss", `${settings.holdings_gap_stop_pct}%`],
    ["Holdings gap-down target", "Market Exit"],
  ];
  document.querySelector("#playbook-summary").innerHTML = rows
    .map(([label, value]) => `<div><span>${h(label)}</span><strong>${h(value)}</strong></div>`)
    .join("");
}

function renderMcxHolidays(holidays) {
  document.querySelector("#mcx-holiday-count").textContent = `${holidays.length} date${holidays.length === 1 ? "" : "s"}`;
  document.querySelector("#mcx-holidays-table").innerHTML = holidays.length
    ? holidays.map((holiday) => `<tr><td>${h(dateLabel(holiday.date))}</td><td>${h(holiday.description)}</td><td>${h(holiday.morning)}</td><td>${h(holiday.evening)}</td></tr>`).join("")
    : '<tr><td colspan="4" class="empty-cell">No MCX holiday dates are available.</td></tr>';
}

function renderHolidays(holidays) {
  document.querySelector("#holiday-count").textContent = `${holidays.length} date${holidays.length === 1 ? "" : "s"}`;
  document.querySelector("#holidays-table").innerHTML = holidays.length
    ? holidays.map((holiday) => `<tr><td>${h(dateLabel(holiday.date))}</td><td>${h(holiday.description || "—")}</td><td>${h(holiday.source)}</td></tr>`).join("")
    : '<tr><td colspan="3" class="empty-cell">No holiday dates are available yet. Refresh the NSE calendar.</td></tr>';
}

function formValues(form) {
  return Object.fromEntries(new FormData(form).entries());
}

/* ───────── Events ───────── */

renderNavigation();
document.addEventListener("click", (event) => {
  const toggle = event.target.closest("[data-strategy-toggle]");
  if (toggle) {
    const expanded = toggle.getAttribute("aria-expanded") === "true";
    toggle.setAttribute("aria-expanded", String(!expanded));
    toggle.parentElement.querySelector(".strategy-subnav").hidden = expanded;
    return;
  }
  const target = event.target.closest("[data-view], [data-navigate]");
  if (target) {
    event.preventDefault();
    showView(target.dataset.view || target.dataset.navigate);
  }
});
setSessionDate(todayString());
document.querySelector("#backtest-from").value = previousDayString();
document.querySelector("#backtest-to").value = previousDayString();
document.querySelector("#alert-bell").addEventListener("click", (event) => {
  event.stopPropagation();
  toggleAlertPopover();
});
document.addEventListener("click", (event) => {
  if (!event.composedPath().some((node) => node.classList?.contains("popover-host"))) toggleAlertPopover(false);
});
document.addEventListener("click", async (event) => {
  const dismiss = event.target.closest("[data-alert-dismiss]");
  const clearAll = event.target.closest("[data-alerts-clear]");
  if (!dismiss && !clearAll) return;
  try {
    await clearAlerts(dismiss ? dismiss.dataset.alertDismiss : null);
    if (clearAll) notify("All alerts cleared.");
  } catch (error) { notify(error.message, "error"); }
});
document.querySelector("#alert-open-settings").addEventListener("click", () => {
  toggleAlertPopover(false);
  showView("settings");
  selectSettingsTab("alerts");
});
document.querySelector("#settings-tabs").addEventListener("click", (event) => {
  const tab = event.target.closest("[data-settings-tab]");
  if (tab) selectSettingsTab(tab.dataset.settingsTab);
});
document.querySelector("#alerts-toggle").addEventListener("change", async (event) => {
  const toggle = event.currentTarget;
  try {
    state.integrationSettings = await request("/api/integration-settings", {
      method: "POST",
      body: JSON.stringify({ desktop_alerts: toggle.checked }),
    });
    setText("#alerts-state-badge", toggle.checked ? "On" : "Off");
    await refreshAutomation();
    notify(toggle.checked ? "Desktop alerts turned on." : "Desktop alerts turned off.");
  } catch (error) {
    toggle.checked = !toggle.checked;
    notify(error.message, "error");
  }
});
document.querySelectorAll("[data-strategy-switch]").forEach((toggle) => toggle.addEventListener("change", async () => {
  const key = toggle.dataset.strategySwitch;
  try {
    state.integrationSettings = await request("/api/integration-settings", {
      method: "POST",
      body: JSON.stringify({ [key]: toggle.checked }),
    });
    applyStrategySwitches();
    if (state.license?.active) {
      if (key === "buy_enabled" && toggle.checked) await refreshBuyingHome();
      if (key === "silver_enabled" && toggle.checked) await refreshSilverHome();
      renderHome();
    }
    const name = { sell_enabled: "SELL", buy_enabled: "BUY", silver_enabled: "Silver MCX" }[key];
    notify(toggle.checked ? `${name} strategy turned on.` : `${name} strategy turned off. It creates no sessions and makes no Dhan calls.`);
  } catch (error) {
    toggle.checked = !toggle.checked;
    notify(error.message, "error");
  }
}));
document.querySelector("#remote-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = {
    network_access: document.querySelector("#remote-network").checked,
    app_port: Number(form.querySelector("#remote-port").value),
  };
  const password = form.querySelector("#remote-password").value;
  if (password) payload.password = password;
  saveRemoteAccess(payload, password ? "Saved. Other devices now need the new password." : "Saved.");
});
// Like every other switch, this one saves as soon as it changes.
document.querySelector("#remote-network").addEventListener("change", async (event) => {
  const toggle = event.currentTarget;
  try {
    renderRemoteAccess(await request("/api/remote-access", {
      method: "POST",
      body: JSON.stringify({ network_access: toggle.checked }),
    }));
    notify(toggle.checked
      ? (state.remoteAccess.restart_needed ? "Other devices allowed. Restart Kryllix Trade to apply it." : "Other devices allowed.")
      : "Only this PC can open the app now. Other devices are refused straight away.");
  } catch (error) {
    toggle.checked = !toggle.checked;
    notify(error.message, "error");
  }
});
document.querySelector("#update-check").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const info = await request("/api/update/check", { method: "POST", body: "{}" });
    renderUpdate(info);
    notify(info.available ? `Version ${info.latest.version} is ready to install.` : info.error || "You have the latest version.", info.error ? "alert" : undefined);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
document.querySelector("#update-install").addEventListener("click", installUpdate);
document.querySelector("#update-banner-install").addEventListener("click", installUpdate);
document.querySelector("#update-banner-more").addEventListener("click", openUpdates);
document.querySelector("#app-update-pill").addEventListener("click", openUpdates);
// Check what the app found every 10 minutes (the app itself asks GitHub every 6 hours).
window.setInterval(() => { if (!document.hidden) refreshUpdate().catch(quietError); }, 10 * 60 * 1000);
document.querySelector("#remote-clear-password").addEventListener("click", () => {
  saveRemoteAccess({ password: "" }, "Password removed.");
});
document.querySelector("#remote-signout").addEventListener("click", async () => {
  try {
    await request("/api/remote/logout", { method: "POST", body: "{}" });
  } finally {
    window.location.reload();
  }
});
document.querySelector("#open-log-folder").addEventListener("click", async () => {
  try {
    const result = await request("/api/logs/open", { method: "POST", body: "{}" });
    notify(`Opened ${result.folder}`);
  } catch (error) {
    notify(error.message, "error");
  }
});
document.querySelector("#copy-log-path").addEventListener("click", async () => {
  const folder = document.querySelector("#log-folder").textContent;
  try {
    await navigator.clipboard.writeText(folder);
    notify("Log folder path copied.");
  } catch {
    notify(`Copy this path: ${folder}`, "alert");
  }
});
document.querySelector("#test-alert").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await request("/api/alerts/test", { method: "POST", body: "{}" });
    notify("Test notification sent. Check the bottom-right corner of your screen.");
  } catch (error) { notify(error.message, "error"); }
  finally { button.disabled = false; }
});
document.querySelector("#dashboard-refresh").addEventListener("click", async () => {
  try {
    await refreshAutomation();
    await refreshHome();
  } catch (error) { notify(error.message, "error"); }
});

function selectTestTab(live) {
  document.querySelector("#backtest-tab").classList.toggle("active", !live);
  document.querySelector("#backtest-tab").setAttribute("aria-selected", String(!live));
  document.querySelector("#live-test-tab").classList.toggle("active", live);
  document.querySelector("#live-test-tab").setAttribute("aria-selected", String(live));
  document.querySelector("#backtest-panel").hidden = live;
  document.querySelector("#live-test-panel").hidden = !live;
  refitCharts();
}
document.querySelector("#backtest-tab").addEventListener("click", () => selectTestTab(false));
document.querySelector("#live-test-tab").addEventListener("click", () => {
  selectTestTab(true);
  refreshLiveTest().catch((error) => notify(error.message, "error"));
});
document.querySelector("#backtest-ranges").addEventListener("click", (event) => {
  const button = event.target.closest("[data-range]");
  if (button) applyRangeChip(button.dataset.range);
});
document.querySelector("#trade-filters").addEventListener("click", (event) => {
  const button = event.target.closest("[data-filter]");
  if (!button) return;
  state.tradeFilter = button.dataset.filter;
  renderTradeList();
});
document.querySelector("#export-trades").addEventListener("click", exportTradesCsv);
document.querySelector("#backtest-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = document.querySelector("#run-backtest");
  button.disabled = true;
  state.backtestTradeKey = null;
  try {
    const run = await request("/api/backtest", {
      method: "POST",
      body: JSON.stringify(formValues(event.currentTarget)),
    });
    renderBacktest(run);
    if (state.backtestTimer) window.clearInterval(state.backtestTimer);
    state.backtestTimer = window.setInterval(() => {
      pollBacktest(run.run_id).catch(failBacktestPolling);
    }, 2000);
  } catch (error) {
    document.querySelector("#backtest-progress").textContent = error.message;
    notify(error.message, "error");
  } finally {
    button.disabled = state.backtest?.status === "running";
  }
});
document.querySelector("#backtest-trades").addEventListener("click", (event) => {
  const row = event.target.closest("[data-trade-index]");
  if (!row || !state.backtest?.result) return;
  const trade = state.backtest.result.trades[Number(row.dataset.tradeIndex)];
  if (trade) loadBacktestTradeChart(state.backtest, trade);
});
document.querySelector("#live-test-legs").addEventListener("click", (event) => {
  const row = event.target.closest("[data-live-leg]");
  if (!row) return;
  state.liveChartType = row.dataset.liveLeg;
  if (state.liveTest) renderLiveTest(state.liveTest);
});
document.querySelector("#start-live-test").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    renderLiveTest(await request("/api/live-test", { method: "POST", body: "{}" }));
    await refreshLiveTest();
    notify("Today's paper test started. No orders were placed.");
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = state.liveTest?.status === "running";
  }
});
document.querySelector("#stop-live-test").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    renderLiveTest(await request("/api/live-test", { method: "DELETE" }));
    notify("Paper test stopped. No orders were placed.");
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = state.liveTest?.status !== "running";
  }
});
document.querySelector("#license-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const license = await request("/api/license/activate", {
      method: "POST",
      body: JSON.stringify(formValues(form)),
    });
    form.elements.license.value = "";
    applyLicenseStatus(license);
    await refreshAutomation();
    await refreshIntegrationSettings();
    await refreshStrategySettings();
    setSessionDate(initialSessionDate(state.automation));
    await refreshDashboard();
    state.home = state.dashboard;
    renderHome();
    notify("License activated. Kryllix Trade is now unlocked.");
  } catch (error) {
    document.querySelector("#license-status-message").textContent = error.message;
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
document.querySelector("#deactivate-license").addEventListener("click", async (event) => {
  if (!window.confirm("Remove the saved license from this device? The Sheet row will remain unchanged.")) return;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const status = await request("/api/license", { method: "DELETE" });
    document.querySelector("#license-form").elements.license.value = "";
    applyLicenseStatus(status);
    notify("License removed from this device.");
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
document.querySelector("#session-date-trigger").addEventListener("click", () => {
  toggleSessionCalendar();
});
document.querySelector("#session-calendar-prev").addEventListener("click", () => {
  shiftSessionCalendarMonth(-1);
});
document.querySelector("#session-calendar-next").addEventListener("click", () => {
  shiftSessionCalendarMonth(1);
});
document.querySelector("#session-calendar-days").addEventListener("click", async (event) => {
  const day = event.target.closest("[data-session-date]");
  if (!day || day.disabled) return;
  const previous = document.querySelector("#session-date").value;
  setSessionDate(day.dataset.sessionDate);
  toggleSessionCalendar(false);
  try {
    if (isBuyingView()) await refreshBuyingDashboard();
    else await refreshDashboard();
  } catch (error) {
    setSessionDate(previous);
    notify(error.message, "error");
  }
});
document.addEventListener("click", (event) => {
  if (!document.querySelector("#session-picker").contains(event.target)) {
    toggleSessionCalendar(false);
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") toggleSessionCalendar(false);
});
document.querySelector("#refresh-button").addEventListener("click", () =>
  (isSilverView() ? refreshSilverDashboard() : isBuyingView() ? refreshBuyingDashboard() : refreshDashboard())
    .catch((error) => notify(error.message, "error")));
document.querySelector("#export-pdf").addEventListener("click", () => window.print());
document.querySelector("#session-history").addEventListener("click", async (event) => {
  const deleteButton = event.target.closest("[data-session-delete]");
  if (deleteButton) {
    const sessionDate = deleteButton.dataset.sessionDate;
    if (!window.confirm(
      `Delete the saved session for ${dateLabel(sessionDate)}? Its saved option quotes will be removed. Shared market candles and completed backtest results will remain.`,
    )) return;
    deleteButton.disabled = true;
    try {
      await request(`/api/sessions/${encodeURIComponent(sessionDate)}`, {
        method: "DELETE",
      });
      if (document.querySelector("#session-date").value === sessionDate) {
        await refreshAutomation();
        setSessionDate(initialSessionDate(state.automation));
      }
      await refreshDashboard();
      notify(`Saved session for ${dateLabel(sessionDate)} deleted.`);
    } catch (error) {
      notify(error.message, "error");
    }
    return;
  }
  const openButton = event.target.closest("[data-session-open]");
  if (!openButton) return;
  setSessionDate(openButton.dataset.sessionDate);
  navigate("overview");
  try { await refreshDashboard(); }
  catch (error) { notify(error.message, "error"); }
});
document.querySelector("#create-session").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  state.generating = true;
  renderAutomation();
  try {
    const result = await request("/api/dhan/create-session", { method: "POST", body: "{}" });
    state.generating = false;
    setSessionDate(result.session_date);
    await refreshAutomation();
    await refreshDashboard();
    await refreshHome();
    const message = result.status === "complete"
      ? `Session for ${dateLabel(result.session_date)} is already saved.`
      : `Preview ready for ${dateLabel(result.session_date)}. Nothing has been saved yet.`;
    notify(result.holding_stop_warning
      ? `${message} Holding stop refresh needs attention: ${result.holding_stop_warning}`
      : message, result.holding_stop_warning ? "error" : "success");
  } catch (error) {
    state.generating = false;
    notify(error.message, "error");
    try { await refreshAutomation(); }
    catch (refreshError) { notify(refreshError.message, "error"); }
  } finally {
    state.generating = false;
    renderAutomation();
  }
});
document.querySelector("#save-session").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const sessionDate = state.savePreviewDate || document.querySelector("#session-date").value;
  if (!window.confirm(`Save the generated Dhan data for ${dateLabel(sessionDate)} to this app's database?`)) return;
  button.disabled = true;
  try {
    const result = await request("/api/dhan/save-session", {
      method: "POST",
      body: JSON.stringify({ session_date: sessionDate }),
    });
    await refreshDashboard();
    await refreshAutomation();
    await refreshHome();
    notify(result.already_exists
      ? `Session for ${dateLabel(result.session_date)} was already saved.`
      : `Session for ${dateLabel(result.session_date)} saved.`);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
document.querySelector("#exit-app").addEventListener("click", async () => {
  try {
    await request("/api/shutdown", { method: "POST", body: "{}" });
    notify("Local app stopped. You can close this tab.");
  } catch (error) { notify(error.message, "error"); }
});
document.querySelector("#holiday-source-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    state.integrationSettings = await request("/api/integration-settings", {
      method: "POST",
      body: JSON.stringify(formValues(event.currentTarget)),
    });
    await refreshIntegrationSettings();
    notify("Holiday data source saved. Refresh now to fetch its calendar.");
  } catch (error) { notify(error.message, "error"); }
});
window.setInterval(() => {
  if (!document.hidden && document.querySelector("#view-rules").classList.contains("active")) {
    refreshDhanCalls().catch(quietError);
    refreshAutomationHistory().catch(quietError);
  }
}, 15000);
document.querySelector("#entry-start-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    state.strategySettings = await request("/api/strategy-settings", {
      method: "POST",
      body: JSON.stringify(formValues(form)),
    });
    form.elements.entry_start_time.value = state.strategySettings.entry_start_time;
    notify(`Start times saved: entry ${state.strategySettings.entry_start_time}, gap regeneration ${state.strategySettings.gap_regeneration_time}, recalculated minimum ${state.strategySettings.recalculated_stop_time}, holding gap-up/gap-down ${state.strategySettings.holding_gap_actions_time} IST. Run the backtest again to apply the entry time to saved sessions.`);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
for (const [id, key] of ORDER_TOGGLES) {
  document.querySelector(id).addEventListener("change", async (event) => {
    const control = event.currentTarget;
    control.disabled = true;
    try {
      state.strategySettings = await request("/api/strategy-settings", {
        method: "POST",
        body: JSON.stringify({ [key]: control.checked }),
      });
      control.checked = state.strategySettings[key] === true;
      notify(`${control.closest("label").querySelector("strong").textContent} is ${control.checked ? "on" : "off"}.`);
    } catch (error) {
      control.checked = state.strategySettings[key] === true;
      notify(error.message, "error");
    } finally {
      control.disabled = state.strategySettings.order_automation_available !== true;
    }
  });
}
// The two session switches save the moment they are flipped (stored in the database,
// so they survive restarts, upgrades and reinstalls that keep data). Before, they only
// saved with the "Save session settings" button, so a flipped switch was easy to lose.
async function saveSessionSwitches() {
  const generate = document.querySelector("#auto-generate-session");
  const save = document.querySelector("#auto-save-session");
  save.disabled = !generate.checked;
  if (save.disabled) save.checked = false;
  try {
    state.strategySettings = await request("/api/strategy-settings", {
      method: "POST",
      body: JSON.stringify({ auto_generate_session: generate.checked, auto_save_session: generate.checked && save.checked }),
    });
    notify(`Saved: sessions are ${state.strategySettings.auto_generate_session
      ? (state.strategySettings.auto_save_session ? "generated and saved automatically" : "generated automatically, saved on your confirmation")
      : "generated manually"}.`);
    await refreshAutomation();
  } catch (error) {
    notify(error.message, "error");
  } finally {
    if (state.strategySettings) syncSessionAutomationToggles();
  }
}
document.querySelector("#auto-generate-session").addEventListener("change", saveSessionSwitches);
document.querySelector("#auto-save-session").addEventListener("change", saveSessionSwitches);
document.querySelector("#session-cutoff-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    state.strategySettings = await request("/api/strategy-settings", {
      method: "POST",
      body: JSON.stringify({
        session_cutoff_time: form.elements.session_cutoff_time.value,
        auto_generate_session: form.elements.auto_generate_session.checked,
        auto_save_session: form.elements.auto_generate_session.checked && form.elements.auto_save_session.checked,
      }),
    });
    syncSessionAutomationToggles();
    await refreshAutomation();
    const settings = state.strategySettings;
    notify(`Session settings saved: cutoff ${settings.session_cutoff_time} IST, ${settings.auto_generate_session
      ? (settings.auto_save_session ? "generated and saved automatically" : "generated automatically, saved on your confirmation")
      : "generated manually"}.`);
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
document.querySelector("#restore-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const file = form.elements.backup.files[0];
  if (!file) return;
  if (file.size > 100_000_000) {
    notify("Choose a backup file smaller than 100 MB.", "error");
    return;
  }
  if (!window.confirm("Restore this backup? It will replace this app's saved sessions and settings. Dhan credentials will not be restored.")) return;
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    await request("/api/restore", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
    await refreshAutomation();
    await refreshIntegrationSettings();
    await refreshStrategySettings();
    setSessionDate(initialSessionDate(state.automation));
    await refreshDashboard();
    state.home = state.dashboard;
    renderHome();
    form.reset();
    notify("Backup restored. Reauthorize Dhan if this is a new machine.");
  } catch (error) {
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
});
const dhanTesting = new Set();

function dhanAccountName(item) {
  return item.nickname || item.label || `Account ${item.credential_set}`;
}

function dhanAccountStatus(item) {
  if (dhanTesting.has(item.credential_set)) return ["wait", "Testing connection…"];
  const test = item.last_test;
  const tested = test?.at ? ` · tested ${test.at.slice(0, 16).replace("T", " ")}` : "";
  if (test && !test.ok) return ["bad", `Test failed: ${test.message}${tested}`];
  if (item.last_error && !item.access_token_valid) return ["bad", item.last_error];
  if (test?.ok) return ["ok", `${test.message}${test.name ? ` · ${test.name}` : ""}${tested}`];
  if (item.access_token_valid) return ["ok", `Token valid until ${item.access_token_expiry.slice(0, 16).replace("T", " ")} · not tested yet`];
  return item.auto_authorization
    ? ["wait", "Not tested yet · token is generated when needed"]
    : ["bad", "Needs browser approval (API key)"];
}

function renderDhanSets(status) {
  const list = document.querySelector("#dhan-account-list");
  if (!list) return;
  const sets = status.credential_sets || [];
  const max = status.max_credential_sets || 20;
  document.querySelector("#dhan-add-account").disabled = sets.length >= max;
  document.querySelector("#test-dhan").hidden = !sets.length;
  document.querySelector("#revoke-dhan").hidden = !sets.length;
  list.replaceChildren();
  if (!sets.length) {
    const empty = document.createElement("div");
    empty.className = "dhan-account-empty";
    empty.textContent = "No Dhan account yet. Add your first account; it becomes the primary.";
    list.append(empty);
  }
  for (const item of sets) {
    const card = document.createElement("div");
    card.className = `dhan-account${item.primary ? " is-primary" : ""}${item.active ? " is-active" : ""}`;
    const main = document.createElement("div");
    main.className = "dhan-account-main";
    const title = document.createElement("div");
    title.className = "dhan-account-title";
    const name = document.createElement("strong");
    name.textContent = dhanAccountName(item);
    title.append(name);
    const pill = (text, tone = "") => {
      const span = document.createElement("span");
      span.className = `status-pill ${tone}`.trim();
      span.textContent = text;
      title.append(span);
    };
    if (item.primary) pill("Primary", "building");
    else pill(`Backup ${item.failover_position}`);
    if (item.active) pill("In use", "match");
    const meta = document.createElement("div");
    meta.className = "dhan-account-meta";
    meta.textContent = `Client ${item.client_id_masked || "—"} · ${item.auto_authorization ? "PIN + TOTP, renews automatically" : "Browser approval with API key"}`;
    const [tone, text] = dhanAccountStatus(item);
    const line = document.createElement("div");
    line.className = `dhan-account-status ${tone}`;
    const dot = document.createElement("i");
    dot.className = "dot";
    const label = document.createElement("span");
    label.textContent = text;
    line.append(dot, label);
    main.append(title, meta, line);
    const actions = document.createElement("div");
    actions.className = "dhan-account-actions";
    const button = (text, action) => {
      const element = document.createElement("button");
      element.type = "button";
      element.className = "secondary-button";
      element.textContent = text;
      element.dataset.dhanAction = action;
      element.dataset.credentialSet = String(item.credential_set);
      if (action === "test") element.disabled = dhanTesting.has(item.credential_set);
      actions.append(element);
    };
    button("Test connection", "test");
    if (!item.primary) button("Make primary", "primary");
    if (!item.auto_authorization) button("Approve in browser", "consent");
    button("Edit", "edit");
    button("Remove", "remove");
    card.append(main, actions);
    list.append(card);
  }
  const banner = document.querySelector("#dhan-failover-note");
  const primary = sets.find((item) => item.primary);
  const active = sets.find((item) => item.active);
  banner.hidden = !(primary && active && primary !== active);
  if (!banner.hidden) {
    const failover = status.last_failover;
    const reason = failover && failover.to_set === active.credential_set ? ` Reason: ${failover.reason}` : "";
    document.querySelector("#dhan-failover-text").textContent =
      `Dhan calls are using ${dhanAccountName(active)} instead of the primary ${dhanAccountName(primary)}.${reason}`;
  }
}

function openDhanForm(item = null) {
  const form = document.querySelector("#dhan-form");
  form.reset();
  form.elements.credential_set.value = item ? String(item.credential_set) : "new";
  form.elements.nickname.value = item?.nickname || "";
  form.elements.client_id.value = "";
  form.elements.client_id.required = !item;
  form.elements.client_id.placeholder = item ? `${item.client_id_masked} · leave blank to keep` : "";
  const first = !(state.automation?.credential_sets || []).length;
  form.elements.make_primary.checked = first || Boolean(item?.primary);
  form.elements.make_primary.disabled = first || Boolean(item?.primary);
  form.elements.pin.placeholder = item ? "Leave blank to keep saved" : "4–8 digits";
  form.elements.totp_secret.placeholder = item ? "Leave blank to keep saved" : "From Dhan's TOTP setup";
  document.querySelector("#dhan-form-title").textContent = item ? `Edit ${dhanAccountName(item)}` : "Add Dhan account";
  form.hidden = false;
  form.elements[item ? "nickname" : "client_id"].focus();
}

async function testDhanAccount(credentialSet, { quiet = false } = {}) {
  dhanTesting.add(credentialSet);
  if (state.automation) renderDhanSets(state.automation);
  try {
    const result = await request("/api/dhan/test", {
      method: "POST",
      body: JSON.stringify({ credential_set: credentialSet }),
    });
    if (!quiet) notify(result.ok ? `Connection OK. ${result.message}` : `Connection failed: ${result.message}`, result.ok ? "success" : "error");
    return result;
  } catch (error) {
    if (!quiet) notify(error.message, "error");
    return { ok: false, message: error.message };
  } finally {
    dhanTesting.delete(credentialSet);
    await refreshAutomation();
  }
}

async function startDhanConsent(credentialSet, authWindow = null) {
  const result = await request("/api/dhan/auth/start", {
    method: "POST",
    body: JSON.stringify({ credential_set: credentialSet }),
  });
  if (authWindow) authWindow.location.href = result.authorization_url;
  else window.location.assign(result.authorization_url);
  notify("Complete Dhan approval in the opened browser tab, then choose Test connection.");
}

document.querySelector("#dhan-account-list").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-dhan-action]");
  if (!button) return;
  const credentialSet = Number(button.dataset.credentialSet);
  const item = (state.automation?.credential_sets || []).find((entry) => entry.credential_set === credentialSet);
  const action = button.dataset.dhanAction;
  if (action === "edit") { openDhanForm(item); return; }
  if (action === "test") { await testDhanAccount(credentialSet); return; }
  if (action === "remove" && !window.confirm(`Remove ${item ? dhanAccountName(item) : "this account"} from this app?`)) return;
  const authWindow = action === "consent" ? window.open("about:blank", "_blank") : null;
  if (authWindow) authWindow.opener = null;
  button.disabled = true;
  try {
    if (action === "primary") {
      await request("/api/dhan/credentials/primary", {
        method: "POST",
        body: JSON.stringify({ credential_set: credentialSet }),
      });
      notify(`${item ? dhanAccountName(item) : "The account"} is now the primary Dhan account.`);
    } else if (action === "remove") {
      await request(`/api/dhan/credentials/${credentialSet}`, { method: "DELETE" });
      notify("Dhan account removed.");
    } else if (action === "consent") {
      await startDhanConsent(credentialSet, authWindow);
    }
    await refreshAutomation();
  } catch (error) {
    if (authWindow) authWindow.close();
    notify(error.message, "error");
  } finally { button.disabled = false; }
});

document.querySelector("#dhan-add-account").addEventListener("click", () => openDhanForm());
document.querySelector("#dhan-form-cancel").addEventListener("click", () => {
  const form = document.querySelector("#dhan-form");
  form.reset();
  form.hidden = true;
});
document.querySelector("#dhan-switch-back").addEventListener("click", async (event) => {
  const primary = (state.automation?.credential_sets || []).find((item) => item.primary);
  if (!primary) return;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await request("/api/dhan/credentials/active", {
      method: "POST",
      body: JSON.stringify({ credential_set: primary.credential_set }),
    });
    await refreshAutomation();
    notify(`Dhan calls are back on ${dhanAccountName(primary)}.`);
  } catch (error) { notify(error.message, "error"); }
  finally { button.disabled = false; }
});

document.querySelector("#test-dhan").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const sets = state.automation?.credential_sets || [];
  button.disabled = true;
  try {
    let passed = 0;
    for (const item of sets) {
      const result = await testDhanAccount(item.credential_set, { quiet: true });
      if (result.ok) passed += 1;
    }
    notify(`${passed} of ${sets.length} Dhan account${sets.length === 1 ? "" : "s"} connected.`, passed === sets.length ? "success" : "error");
  } finally { button.disabled = false; }
});
document.querySelector("#revoke-dhan").addEventListener("click", async (event) => {
  if (!window.confirm("Remove all saved Dhan accounts from this app?")) return;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await request("/api/dhan/credentials", { method: "DELETE" });
    const form = document.querySelector("#dhan-form");
    form.reset();
    form.hidden = true;
    document.querySelector("#dhan-connection-status").textContent = "Not connected";
    await refreshAutomation();
    notify("All saved Dhan accounts were removed from local storage.");
  } catch (error) { notify(error.message, "error"); }
  finally { button.disabled = false; }
});
document.querySelector("#dhan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  const { make_primary: makePrimary, ...values } = formValues(form);
  if (values.credential_set !== "new") values.credential_set = Number(values.credential_set);
  const editing = (state.automation?.credential_sets || []).find((item) => item.credential_set === values.credential_set);
  const usesBrowserConsent = !(values.pin && values.totp_secret) && !editing?.auto_authorization
    && Boolean(values.api_key || values.api_secret || editing);
  const authWindow = usesBrowserConsent ? window.open("about:blank", "_blank") : null;
  if (authWindow) authWindow.opener = null;
  button.disabled = true;
  try {
    const saved = await request("/api/dhan/credentials", {
      method: "POST",
      body: JSON.stringify(values),
    });
    if (makePrimary && !editing?.primary) {
      await request("/api/dhan/credentials/primary", {
        method: "POST",
        body: JSON.stringify({ credential_set: saved.credential_set }),
      });
    }
    form.reset();
    form.hidden = true;
    if (saved.auto_authorization) {
      if (authWindow) authWindow.close();
      if (saved.warning) {
        await refreshAutomation();
        notify(`Saved, but Dhan authorization failed: ${saved.warning}`, "error");
        return;
      }
      const result = await testDhanAccount(saved.credential_set, { quiet: true });
      notify(result.ok ? `Dhan account saved and connected. ${result.message}` : `Saved, but the connection test failed: ${result.message}`, result.ok ? "success" : "error");
      return;
    }
    await startDhanConsent(saved.credential_set, authWindow);
    await refreshAutomation();
  } catch (error) {
    if (authWindow) authWindow.close();
    notify(error.message, "error");
  }
  finally { button.disabled = false; }
});
document.querySelector("#menu-toggle").addEventListener("click", (event) => {
  // Wide screens: the button hides or shows the side menu. Narrow screens: it slides the menu over the page.
  if (window.matchMedia("(min-width: 861px)").matches) {
    const collapsed = document.body.classList.toggle("nav-collapsed");
    event.currentTarget.setAttribute("aria-expanded", String(!collapsed));
    return;
  }
  const open = document.body.classList.toggle("nav-open");
  event.currentTarget.setAttribute("aria-expanded", String(open));
});
document.querySelector(".main-area").addEventListener("click", () => {
  document.body.classList.remove("nav-open");
  document.querySelector("#menu-toggle").setAttribute("aria-expanded", "false");
});
let wasBuilding = false;
let lastBackgroundSession = null;
// Today's gap check can finish (or recover from a Dhan error) after the page loaded.
function gapCheckIsOpen(data) {
  const sessionDate = data?.trade_session?.session_date;
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  const nowIst = new Date().toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour12: false });
  if (!sessionDate || sessionDate !== today || nowIst < "09:15:00" || nowIst > "15:30:00") return false;
  return Object.values(data.gap_scenarios || {}).some(
    (scenario) => ["not_recorded", "pending", "failed"].includes(scenario.status)
  );
}
window.setInterval(async () => {
  if (!state.license?.active || document.hidden) return;
  try {
    await refreshAutomation();
    const building = isBuilding();
    // The background generator can finish at any moment, including while this page loads.
    const next = state.automation.session_for_next;
    const sessionKey = next ? `${next.session_date}|${next.status}` : "";
    const sessionChanged = lastBackgroundSession !== null && sessionKey !== lastBackgroundSession;
    lastBackgroundSession = sessionKey;
    if ((wasBuilding && !building) || sessionChanged) {
      await refreshDashboard();
      await refreshHome();
    }
    wasBuilding = building;
  } catch {
    // The slower status poll below reports connection problems.
  }
}, 3000);
window.setInterval(async () => {
  try {
    const license = await refreshLicenseStatus();
    if (!license.active) return;
    await refreshAutomation();
    const session = state.automation.session_for_next;
    const dashboardSession = state.dashboard?.trade_session;
    if (session
      && document.querySelector("#session-date").value === session.session_date
      && dashboardSession?.status !== session.status) {
      await refreshDashboard();
    } else if (gapCheckIsOpen(state.dashboard) && !document.hidden) {
      await refreshDashboard();
    }
  } catch (error) { notify(error.message, "error"); }
}, 30000);
window.setInterval(() => {
  if (state.liveTest?.active
    && document.querySelector("#view-backtest").classList.contains("active")
    && !document.querySelector("#live-test-panel").hidden) {
    refreshLiveTest().catch((error) => notify(error.message, "error"));
  }
}, 15000);
window.setInterval(updateTopChips, 15000);
window.setInterval(refreshNseLiveQuote, 30000);
window.setInterval(() => {
  if (holdingsShouldPoll(state.holdings) && !document.hidden
    && document.querySelector("#view-holdings").classList.contains("active")) {
    refreshHoldings(true);
  }
}, 30000);
// A screen opened before 09:15 keeps polling until the close, or it never moves to today's session.
function holdingsShouldPoll(data) {
  if (!data) return false;
  const stamp = data.generated_at || "";
  return Boolean(data.market_open || (stamp.slice(0, 10) === data.today && stamp.slice(11, 16) < "15:30"));
}
document.querySelector("#holdings-refresh").addEventListener("click", () => refreshHoldings());
document.querySelector("#holdings-filters").addEventListener("click", (event) => {
  const button = event.target.closest("[data-holdings-filter]");
  if (!button) return;
  state.holdingsFilter = button.dataset.holdingsFilter;
  renderHoldingsTable();
});
document.querySelector("#holdings-selection-clear").addEventListener("click", clearHoldingSelection);
document.querySelector("#report-form").addEventListener("submit", (event) => event.preventDefault());
document.querySelectorAll("#report-from, #report-to").forEach((input) => input.addEventListener("change", () => {
  document.querySelectorAll("[data-report-range]").forEach((button) => button.classList.remove("active"));
  refreshReport().catch((error) => notify(error.message, "error"));
}));
document.querySelector("#report-ranges").addEventListener("click", (event) => {
  const button = event.target.closest("[data-report-range]");
  if (button) applyReportRange(button.dataset.reportRange).catch((error) => notify(error.message, "error"));
});
document.querySelector("#report-filters").addEventListener("click", (event) => {
  const button = event.target.closest("[data-report-filter]");
  if (!button) return;
  state.reportFilter = button.dataset.reportFilter;
  renderReport();
});
document.querySelector("#report-export").addEventListener("click", exportReportCsv);
document.querySelector("#report-export-xlsx").addEventListener("click", (event) => downloadReport("xlsx", event.currentTarget));
document.querySelector("#report-export-pdf").addEventListener("click", (event) => downloadReport("pdf", event.currentTarget));
document.querySelector("#report-sync").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  setText("#report-note", "Rebuilding entries from Dhan 1-minute history… this can take a minute.");
  try {
    await request("/api/market-report/sync", { method: "POST", body: "{}" });
    await refreshReport();
    notify("Entries synced from Dhan.");
  } catch (error) {
    notify(error.message, "error");
    renderReport();
  } finally {
    button.disabled = false;
  }
});
function openHoldingRow(event) {
  const row = event.target.closest("[data-holding-session]");
  if (row) selectHolding(row.dataset.holdingSession, row.dataset.holdingSide);
}
document.querySelector("#holdings-body").addEventListener("click", openHoldingRow);
document.querySelector("#holdings-body").addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    openHoldingRow(event);
  }
});
window.setInterval(() => {
  if (state.license?.active && !document.hidden) pollAlerts().catch(quietError);
}, 20000);
document.querySelector("#sync-holidays").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const result = await request("/api/holidays/sync", { method: "POST", body: "{}" });
    notify(`Loaded ${result.count} holidays from ${result.source}.`);
    await refreshDashboard();
  } catch (error) { notify(error.message, "error"); }
  finally { button.disabled = false; }
});

initializeApp();
