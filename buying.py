"""NIFTY 2-Day Premium BUY: the option-buying strategy from req/option-buying.xlsx.

The module shares the Dhan access, holiday calendar, candle cache, alerts and license
handling of app.py. app.py calls `bind(<its own module>)` once, so everything it needs is
reached through `core` and the module never imports app.py (which may be running as
__main__).

Rules (see the workbook):
  1. 2DHH / 2DLL: highest high and lowest low of NIFTY over the last two completed sessions.
  2. CALL BUY = 2DHH + buffer; PUT BUY = 2DLL - buffer (0.15%).
  3. CALL BUY strike rounds up and PUT BUY strike rounds down to a multiple of 50.
  4. Weekly contracts expire on Tuesday. Mon/Tue trade the next week's contract and
     Wed-Fri the current week's contract.
  5. On the chosen contract's own last-two-session premium range: ENTRY = premium 2DHH + x%,
     TARGET = entry + y%, MSL = entry - z%, TSL = premium 2DLL - w%, STOP LOSS = the higher
     (smaller loss) of MSL and TSL. The percentages differ for the two contract weeks.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, time as datetime_time, timedelta
from pathlib import Path
from typing import Any

core: Any = None


def bind(module: Any) -> None:
    global core
    core = module


STRATEGY_ID = "nifty-two-day-premium-buying"
STRATEGY_NAME = "NIFTY 2-Day Premium BUY"
DEFAULT_CUTOFF = "15:45"
DEFAULT_ENTRY_START = "09:30"
LADDER_SPAN = 5
SIDES = ("CALL", "PUT")
SIDE_LABELS = {"CALL": "CALL BUY", "PUT": "PUT BUY"}
CONTRACT_WEEKS = {"current": "Current Week", "next": "Next Week"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

# Fixed by the workbook; they are shown on Strategy rules but cannot be edited.
RULES: dict[str, float] = {
    "buffer_pct": 0.15,
    "strike_step": 50,
    "current_entry_pct": 10,
    "current_target_pct": 60,
    "current_msl_pct": 60,
    "current_tsl_pct": 10,
    "current_gap_pct": 10,
    "next_entry_pct": 7,
    "next_target_pct": 45,
    "next_msl_pct": 45,
    "next_tsl_pct": 7,
    "next_gap_pct": 7,
}
MIN_OPEN_INTEREST = 32500
# Gap regeneration does not filter on open interest yet; the rule is to be confirmed.
GAP_REQUIRES_OPEN_INTEREST = False
DEFAULT_GAP_TIME = "09:31"
OPEN_WINDOW_START = datetime_time(9, 15)
OPEN_WINDOW_END = datetime_time(9, 30)
OUTCOME_BY_REASON = {"Target": "target", "Market exit": "target", "Stop loss": "stop_loss", "Expired": "expired"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS buy_sessions (
    session_date TEXT PRIMARY KEY,
    data_as_of TEXT NOT NULL,
    created_at TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    finalized INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS buy_entries (
    session_date TEXT NOT NULL,
    option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
    expiry TEXT NOT NULL,
    strike REAL NOT NULL,
    security_id TEXT NOT NULL,
    lot_size INTEGER NOT NULL,
    entry_level REAL NOT NULL,
    target REAL NOT NULL,
    stop REAL NOT NULL,
    main_stop REAL,
    trailing_stop REAL,
    entry_time TEXT NOT NULL,
    entry_price REAL NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('open', 'target', 'stop_loss', 'expired')),
    exit_time TEXT,
    exit_price REAL,
    last_price REAL,
    pnl_points REAL NOT NULL,
    pnl REAL NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    active_stop REAL,
    market_exit INTEGER NOT NULL DEFAULT 0,
    gap_generated INTEGER NOT NULL DEFAULT 0,
    adjustments_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (session_date, option_type)
);
CREATE TABLE IF NOT EXISTS buy_gap_scenarios (
    session_date TEXT NOT NULL,
    option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'not_triggered', 'triggered', 'unavailable', 'failed', 'no_normal_setup')
    ),
    result_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_date, option_type)
);
CREATE TABLE IF NOT EXISTS buy_backtest_runs (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'failed')),
    from_date TEXT NOT NULL,
    to_date TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error_message TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS buy_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    session_date TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    trigger TEXT NOT NULL DEFAULT 'automatic',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def initialize(db: sqlite3.Connection) -> None:
    previous = db.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'buy_entries'"
    ).fetchone()
    if previous and "'expired'" not in previous["sql"]:
        # Entries were intraday-only before holdings were carried; they are rebuilt from saved sessions.
        db.execute("DROP TABLE buy_entries")
        db.execute("UPDATE buy_sessions SET finalized = 0")
    core._run_script(db, SCHEMA)  # stays inside initialize_db's single transaction
    for key, value in (
        ("session_cutoff_time", DEFAULT_CUTOFF),
        ("entry_start_time", DEFAULT_ENTRY_START),
        ("gap_regeneration_time", DEFAULT_GAP_TIME),
    ):
        db.execute(
            "INSERT OR IGNORE INTO strategy_settings (strategy_id, key, value) VALUES (?, ?, ?)",
            (STRATEGY_ID, key, json.dumps(value)),
        )


# ───────────────────────────── Settings ─────────────────────────────


def _parse_gap_time(value: Any) -> datetime_time:
    message = "Choose the gap regeneration time between 09:30 and 15:29."
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise core.RequestError(message)
    chosen = datetime_time.fromisoformat(value)
    if not datetime_time(9, 30) <= chosen <= datetime_time(15, 29):
        raise core.RequestError(message)
    return chosen


def read_settings(db: sqlite3.Connection) -> dict[str, Any]:
    stored = {
        row["key"]: json.loads(row["value"])
        for row in db.execute(
            "SELECT key, value FROM strategy_settings WHERE strategy_id = ?", (STRATEGY_ID,)
        )
    }
    try:
        cutoff = core._parse_session_cutoff(stored.get("session_cutoff_time", DEFAULT_CUTOFF))
    except core.RequestError:
        cutoff = datetime_time.fromisoformat(DEFAULT_CUTOFF)
    try:
        entry_start = core._parse_entry_start(stored.get("entry_start_time", DEFAULT_ENTRY_START))
    except core.RequestError:
        entry_start = datetime_time.fromisoformat(DEFAULT_ENTRY_START)
    try:
        gap_time = _parse_gap_time(stored.get("gap_regeneration_time", DEFAULT_GAP_TIME))
    except core.RequestError:
        gap_time = datetime_time.fromisoformat(DEFAULT_GAP_TIME)
    return {
        "session_cutoff_time": cutoff.strftime("%H:%M"),
        "entry_start_time": entry_start.strftime("%H:%M"),
        "gap_regeneration_time": gap_time.strftime("%H:%M"),
        "auto_generate_session": stored.get("auto_generate_session", True) is not False,
        "auto_save_session": stored.get("auto_save_session", False) is True,
        "min_open_interest": MIN_OPEN_INTEREST,
        **RULES,
    }


def update_settings(db: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    if any(key in payload for key in (*RULES, "min_open_interest")):
        raise core.RequestError("The calculation rules come from the workbook and cannot be changed.")
    updates: dict[str, Any] = {}
    if "session_cutoff_time" in payload:
        updates["session_cutoff_time"] = core._parse_session_cutoff(
            payload["session_cutoff_time"]
        ).strftime("%H:%M")
    if "entry_start_time" in payload:
        updates["entry_start_time"] = core._parse_entry_start(
            payload["entry_start_time"]
        ).strftime("%H:%M")
    if "gap_regeneration_time" in payload:
        updates["gap_regeneration_time"] = _parse_gap_time(payload["gap_regeneration_time"]).strftime("%H:%M")
    for key in ("auto_generate_session", "auto_save_session"):
        if key in payload:
            if not isinstance(payload[key], bool):
                raise core.RequestError("Strategy switches must be on or off.")
            updates[key] = payload[key]
    if not updates:
        raise core.RequestError("Choose a strategy setting to save.")
    for key, value in updates.items():
        db.execute(
            """
            INSERT INTO strategy_settings (strategy_id, key, value) VALUES (?, ?, ?)
            ON CONFLICT(strategy_id, key) DO UPDATE SET value = excluded.value
            """,
            (STRATEGY_ID, key, json.dumps(value)),
        )
    return read_settings(db)


# ───────────────────────────── Pure rules ─────────────────────────────


def contract_week(trade_date: date) -> str:
    """Mon/Tue trade the next week's contract; Wed-Fri the current week's (workbook rule 4)."""
    return "next" if trade_date.weekday() in (0, 1) else "current"


def nominal_expiry(trade_date: date, holidays: set[date]) -> date:
    """The Tuesday of the contract week, moved back to a working day if it is a holiday."""
    expiry = trade_date + timedelta(days=(1 - trade_date.weekday()) % 7)
    if contract_week(trade_date) == "next":
        expiry += timedelta(days=7)
    while expiry.weekday() >= 5 or expiry in holidays:
        expiry -= timedelta(days=1)
    return expiry


def pick_expiry(trade_date: date, holidays: set[date], listed: list[date]) -> date:
    target = nominal_expiry(trade_date, holidays)
    if target in listed:
        return target
    nearby = [day for day in listed if target - timedelta(days=3) <= day <= target]
    if not nearby:
        raise core.DhanApiError(
            f"Dhan lists no NIFTY weekly expiry near {target.strftime('%d %b %Y')} "
            f"for the {CONTRACT_WEEKS[contract_week(trade_date)].lower()} contract."
        )
    return max(nearby)


def buffered_strikes(high: float, low: float, buffer_pct: float, step: float) -> dict[str, Any]:
    call_raw = high * (1 + buffer_pct / 100)
    put_raw = low * (1 - buffer_pct / 100)
    return {
        "call_buffered": call_raw,
        "put_buffered": put_raw,
        # round() first removes binary-float noise so an exact multiple is never bumped a step.
        "CALL": float(math.ceil(round(call_raw / step, 9)) * step),
        "PUT": float(math.floor(round(put_raw / step, 9)) * step),
    }


def rules_for_week(settings: dict[str, Any], week: str) -> dict[str, float]:
    return {
        "entry_pct": settings[f"{week}_entry_pct"],
        "target_pct": settings[f"{week}_target_pct"],
        "msl_pct": settings[f"{week}_msl_pct"],
        "tsl_pct": settings[f"{week}_tsl_pct"],
        "gap_pct": settings[f"{week}_gap_pct"],
    }


def compute_levels(base_high: float, low_2d: float, rules: dict[str, float]) -> dict[str, float]:
    """`base_high` is the contract's 2-day premium high, or its 09:15-09:30 high for a gap setup."""
    entry = base_high * (1 + rules["entry_pct"] / 100)
    target = entry * (1 + rules["target_pct"] / 100)
    main_stop = entry * (1 - rules["msl_pct"] / 100)
    trailing_stop = low_2d * (1 - rules["tsl_pct"] / 100)
    return {
        "entry": round(entry, 2),
        "target": round(target, 2),
        "main_stop": round(main_stop, 2),
        "trailing_stop": round(trailing_stop, 2),
        # For a bought option the stop with the smaller loss is the higher price.
        "stop_loss": round(max(main_stop, trailing_stop), 2),
    }


def contract_label(expiry: str, strike: float, option_type: str) -> str:
    day = date.fromisoformat(expiry).strftime("%d %b").upper()
    return f"NIFTY {day} {strike:g} {'CE' if option_type == 'CALL' else 'PE'}"


def _open_entry(entry_time: str, entry_price: float, lot_size: int) -> dict[str, Any]:
    return {
        "sequence": 1,
        "status": "open",
        "entry_time": entry_time,
        "entry_price": entry_price,
        "exit_time": None,
        "exit_price": None,
        "exit_reason": "",
        "pnl_points": 0.0,
        "pnl": 0.0,
        "lot_size": lot_size,
    }


def _close_entry(record: dict[str, Any], exit_time: str, exit_price: float, reason: str) -> None:
    points = exit_price - record["entry_price"]
    record.update(
        status="closed", exit_time=exit_time, exit_price=exit_price, exit_reason=reason,
        pnl_points=points, pnl=points * record["lot_size"],
    )


def _candle_time(candle: dict[str, Any]) -> datetime_time:
    return datetime.fromisoformat(candle["time"]).time()


def window_extremes(candles: list[dict[str, Any]]) -> dict[str, Any] | None:
    window = [c for c in candles if OPEN_WINDOW_START <= _candle_time(c) < OPEN_WINDOW_END]
    if not window:
        return None
    return {
        "high": max(c["high"] for c in window),
        "low": min(c["low"] for c in window),
        "candles": len(window),
        "complete": max(_candle_time(c) for c in window) >= datetime_time(9, 29),
    }


def gap_trigger(entry: float, window_high: float) -> tuple[int, bool]:
    """Mirror of selling's gap-in check: the premium already broke out before entries open."""
    entry_ceiling = math.ceil(entry)
    return entry_ceiling, window_high > entry_ceiling


def trailing_candidate(daily_lows: dict[date, float], day: date, tsl_pct: float) -> float | None:
    """TSL from the lowest low of the two latest completed sessions before `day`."""
    sessions = sorted(d for d in daily_lows if d < day)[-2:]
    if len(sessions) < 2:
        return None
    return round(min(daily_lows[d] for d in sessions) * (1 - tsl_pct / 100), 2)


def simulate_holding(
    days: list[tuple[date, list[dict[str, Any]]]],
    *,
    entry: float,
    target: float,
    stop: float,
    main_stop: float,
    tsl_pct: float,
    gap_pct: float,
    lot_size: int,
    prior_lows: dict[date, float] | None = None,
    entry_start: datetime_time | None = None,
    expiry: date | None = None,
    session_over: bool = True,
) -> dict[str, Any]:
    """Follows one bought option from its session day, carrying it until target, stop or expiry.

    `days` holds the one-minute candles of each trading day, starting with the session day.
    Entry: the buy order rests at `entry` from `entry_start` (session day only) and fills when
    price rises through it, at the planned level: a candle opening below it that reaches it, or
    a gap up from a prior close below it. Price already above the level never fills it. A candle
    that crosses mid-candle is not tested for an exit (its low may precede the fill).

    Carried days (mirror of selling's holdings rules):
      * Before the day opens the TSL is recalculated from the lowest low of the latest two
        completed sessions; the active stop becomes max(active stop, MSL, TSL).
      * Gap up: an open at or above the target exits at the open ("Market exit").
      * Gap down: an open below the active stop, or a 09:15-09:30 low that reaches it, replaces
        the stop with window low x (1 - gap %), applied from 09:30. The new stop then takes
        the place of MSL: later sessions use max(new stop, TSL), and a window that reaches it
        again re-bases it again.
      * A stop loss is never executed before 09:30; a target can execute at any time.
    A position still open after the expiry session is closed there as "Expired".
    """
    daily_lows = dict(prior_lows or {})
    entries: list[dict[str, Any]] = []
    position: dict[str, Any] | None = None
    active = stop
    # The least the TSL recalculation may leave the stop at; a 09:15-09:30 re-base replaces it.
    stop_floor = main_stop
    trailing: float | None = None
    adjustments: list[dict[str, Any]] = []
    market_exit = False
    last_candle: dict[str, Any] | None = None
    last_day: date | None = None
    for index, (day, candles) in enumerate(days):
        if index and position is None:
            break
        if not candles:
            continue
        last_day = day
        stop_now = active
        if position is not None:
            candidate = trailing_candidate(daily_lows, day, tsl_pct)
            if candidate is not None:
                trailing = candidate
                active = max(active, stop_floor, candidate)
            stop_now = active
            window = window_extremes(candles)
            opening = candles[0]["open"]
            if opening >= target:
                _close_entry(position, candles[0]["time"], opening, "Market exit")
                market_exit = True
                last_candle = candles[0]
                break
            if window and (opening < active or window["low"] <= active):
                new_stop = round(window["low"] * (1 - gap_pct / 100), 2)
                adjustments.append({
                    "date": day.isoformat(), "open": opening, "window_low": window["low"],
                    "previous_stop": active, "stop": new_stop,
                    "reason": "gap_down" if opening < active else "window_low",
                })
                active = stop_now = stop_floor = new_stop
        previous: dict[str, Any] | None = None
        for candle in candles:
            prior, previous = previous, candle
            last_candle = candle
            moment = _candle_time(candle)
            if position is None:
                if index or entries:
                    break
                if entry_start is not None and moment < entry_start:
                    continue
                crossed_up = candle["open"] < entry <= candle["high"]
                gapped_up = prior is not None and prior["close"] < entry <= candle["open"]
                if not crossed_up and not gapped_up:
                    continue
                position = _open_entry(candle["time"], entry, lot_size)
                entries.append(position)
                if crossed_up:
                    continue
            if moment >= OPEN_WINDOW_END and candle["low"] <= stop_now:
                _close_entry(position, candle["time"], stop_now, "Stop loss")
            elif candle["high"] >= target:
                _close_entry(position, candle["time"], target, "Target")
            else:
                continue
            break
        daily_lows[day] = min(candle["low"] for candle in candles)
        if position is not None and position["status"] == "closed":
            break
        if position is not None and expiry is not None and day >= expiry:
            _close_entry(position, candles[-1]["time"], candles[-1]["close"], "Expired")
            break
    if position is not None and position["status"] == "open" and last_day is not None:
        if session_over:
            # Daily recalculation at the cutoff: the stop that will apply to the next session.
            candidate = trailing_candidate(daily_lows, last_day + timedelta(days=1), tsl_pct)
            if candidate is not None:
                trailing = candidate
                active = max(active, stop_floor, candidate)
    last_price = last_candle["close"] if last_candle else None
    if position is not None and position["status"] == "open" and last_price is not None:
        position["pnl_points"] = last_price - position["entry_price"]
        position["pnl"] = position["pnl_points"] * lot_size
    first = entries[0] if entries else None
    finished = first is not None and first["status"] == "closed"
    if first is not None and not finished:
        status = "open"
    elif first is None:
        status = "not_entered" if session_over else "waiting"
    else:
        status = "closed"
    return {
        "status": status,
        "entries": entries,
        "entry_count": len(entries),
        "entry_price": first["entry_price"] if first else None,
        "entry_time": first["entry_time"] if first else None,
        "exit_price": first["exit_price"] if finished else None,
        "exit_time": first["exit_time"] if finished else None,
        "exit_reason": (
            first["exit_reason"] if finished
            else "Entry not reached" if status == "not_entered" else ""
        ),
        "last_price": last_price,
        "pnl_points": first["pnl_points"] if first else 0.0,
        "pnl": first["pnl"] if first else 0.0,
        "planned_stop": stop,
        "stop": active if first else stop,
        "trailing_stop": trailing,
        "stop_adjustments": adjustments,
        "stop_adjusted": bool(first) and active != stop,
        "market_exit": market_exit,
    }


# ───────────────────────────── Helpers ─────────────────────────────


def _now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(core.IST)).astimezone(core.IST)


def _holidays(db: sqlite3.Connection) -> set[date]:
    return {date.fromisoformat(row["holiday_date"]) for row in db.execute("SELECT holiday_date FROM holidays")}


def _market_open(current: datetime) -> bool:
    return datetime_time(9, 15) <= current.time() < datetime_time(15, 30)


def record_event(
    path: Path, action: str, outcome: str, message: str, *,
    session_date: str = "", trigger: str = "automatic", now: datetime | None = None,
) -> None:
    """History must never break the action it describes."""
    try:
        with core.connect_db(path) as db:
            db.execute(
                """INSERT INTO buy_events (action, session_date, outcome, trigger, message, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (action, session_date, outcome, trigger, message[:300],
                 _now(now).isoformat(timespec="seconds")),
            )
            db.execute(
                "DELETE FROM buy_events WHERE event_id NOT IN "
                "(SELECT event_id FROM buy_events ORDER BY event_id DESC LIMIT 500)"
            )
    except sqlite3.Error:
        pass


class _OfflineApi:
    """Stands in when Dhan is not authorised so cached candles can still be read."""

    def post(self, *_args: Any, **_kwargs: Any) -> Any:
        raise core.DhanApiError("Authorize Dhan to load market data that is not cached yet.")


def _api(path: Path, *, required: bool = False) -> Any:
    current = _now()
    with core.connect_db(path) as db:
        try:
            credentials = core._ensure_dhan_credentials(db, current)
        except core.RequestError:
            credentials = None
    if credentials is None or not core._dhan_token_is_valid(credentials, current):
        if required:
            raise core.RequestError("Authorize Dhan in Settings & data to load market data.")
        return _OfflineApi()
    return core.DhanApi(credentials)


# ───────────────────────────── Session generation ─────────────────────────────

SESSION_LOCK = threading.Lock()
PREVIEW_LOCK = threading.Lock()
PREVIEWS: dict[tuple[str, str], dict[str, Any]] = {}
LAST_ATTEMPT: dict[tuple[str, str], datetime] = {}
LAST_ERROR: dict[tuple[str, str], str] = {}
RETRY_SECONDS = 60


def _key(path: Path, session_date: str) -> tuple[str, str]:
    return str(path.expanduser().resolve()), session_date


def clear_previews(database_file: str) -> None:
    with PREVIEW_LOCK:
        for table in (PREVIEWS, LAST_ATTEMPT, LAST_ERROR):
            for key in [key for key in table if key[0] == database_file]:
                table.pop(key, None)


def get_preview(path: Path, session_date: str) -> dict[str, Any] | None:
    with PREVIEW_LOCK:
        preview = PREVIEWS.get(_key(path, session_date))
        return json.loads(json.dumps(preview)) if preview else None


def _underlying_bars(
    api: Any, underlying_id: int, as_of: date, path: Path | None = None,
) -> list[dict[str, Any]]:
    candles = core._dhan_daily_candles(
        api, security_id=underlying_id, segment="IDX_I", instrument="INDEX",
        start=as_of - timedelta(days=10), end=as_of, path=path,
    )
    if as_of not in candles:
        try:
            intraday = core._dhan_intraday_daily_candles(
                api, security_id=underlying_id, segment="IDX_I", instrument="INDEX",
                session_date=as_of, path=path,
            )
        except core.DhanApiError as exc:
            raise core.DhanApiError(
                f"Dhan returned no NIFTY daily candle for {as_of.isoformat()}, "
                f"and the 1-minute fallback failed: {exc}"
            ) from exc
        if as_of in intraday:
            candles[as_of] = intraday[as_of]
    if as_of not in candles:
        raise core.DhanApiError(
            f"Dhan returned no NIFTY daily candle for {as_of.isoformat()}. "
            "The session was not created; the app retries automatically while running "
            "with valid Dhan authorization."
        )
    recent = sorted(day for day in candles if day <= as_of)[-2:]
    if len(recent) != 2:
        raise core.DhanApiError("Dhan did not return two completed NIFTY daily candles.")
    return [
        {"date": day.isoformat(), "high": candles[day]["high"], "low": candles[day]["low"]}
        for day in reversed(recent)
    ]


def _premium_bars(
    api: Any, security_id: str, sessions: list[date], path: Path | None = None,
) -> list[dict[str, Any]]:
    """The contract's own high/low for the two reference sessions (newest first)."""
    candles = core._dhan_daily_candles(
        api, security_id=security_id, segment="NSE_FNO", instrument="OPTIDX",
        start=min(sessions) - timedelta(days=1), end=max(sessions), path=path,
    )
    for day in sessions:
        if day not in candles:
            time.sleep(0.21)
            intraday = core._dhan_intraday_daily_candles(
                api, security_id=security_id, segment="NSE_FNO", instrument="OPTIDX",
                session_date=day, path=path,
            )
            if day in intraday:
                candles[day] = intraday[day]
    return [
        {"date": day.isoformat(), "high": candles[day]["high"], "low": candles[day]["low"]}
        for day in sorted(sessions, reverse=True) if day in candles
    ]


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _chain_index(chain: dict[str, Any]) -> dict[float, dict[str, Any]]:
    index: dict[float, dict[str, Any]] = {}
    for key, value in chain.items():
        try:
            index[round(float(key), 2)] = value
        except (TypeError, ValueError) as exc:
            raise core.DhanApiError("Dhan returned an invalid option-chain strike.") from exc
    return index


def _option(index: dict[float, dict[str, Any]], strike: float, side: str) -> dict[str, Any] | None:
    data = index.get(round(strike, 2))
    option = data.get("ce" if side == "CALL" else "pe") if isinstance(data, dict) else None
    return option if isinstance(option, dict) and option.get("security_id") else None


def _quote(option: dict[str, Any] | None) -> dict[str, Any]:
    if option is None:
        return {"security_id": None, "last_price": None, "open_interest": None, "iv": None, "volume": None}
    oi = _number(option.get("oi"))
    volume = _number(option.get("volume"))
    return {
        "security_id": str(option["security_id"]),
        "last_price": _number(option.get("last_price")),
        "open_interest": int(oi) if oi is not None else None,
        "iv": _number(option.get("implied_volatility")),
        "volume": int(volume) if volume is not None else None,
    }


def ladders(index: dict[float, dict[str, Any]], strikes: dict[str, float], step: float) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for side in SIDES:
        rows = []
        for offset in range(-LADDER_SPAN, LADDER_SPAN + 1):
            strike = strikes[side] + offset * step
            rows.append({"strike": strike, "selected": offset == 0, **_quote(_option(index, strike, side))})
        result[side] = rows
    return result


def meets_open_interest(open_interest: int | None) -> bool:
    return open_interest is not None and open_interest >= MIN_OPEN_INTEREST


def build_leg(
    side: str, strike: float, expiry: str, option: dict[str, Any] | None,
    bars: list[dict[str, Any]], rules: dict[str, float],
) -> dict[str, Any]:
    leg: dict[str, Any] = {
        "option_type": side,
        "action": SIDE_LABELS[side],
        "strike": strike,
        "expiry": expiry,
        "label": contract_label(expiry, strike, side),
        **_quote(option),
        "premium_bars": bars,
        "high_2d": None,
        "low_2d": None,
        "levels": None,
        "status": "ready",
        "note": "",
    }
    if option is None:
        leg["status"] = "missing_contract"
        leg["note"] = f"Dhan lists no {leg['label']} contract."
    elif not meets_open_interest(leg["open_interest"]):
        leg["status"] = "low_open_interest"
        leg["note"] = (
            f"Open interest {leg['open_interest'] if leg['open_interest'] is not None else 'unavailable'} "
            f"is below the {MIN_OPEN_INTEREST:,} minimum, so there is no setup for this side."
        )
    elif len(bars) < 2:
        leg["status"] = "missing_data"
        leg["note"] = (
            "Dhan returned daily candles for fewer than two reference sessions, so the "
            "premium 2-day high and low cannot be calculated."
        )
    else:
        leg["high_2d"] = max(bar["high"] for bar in bars)
        leg["low_2d"] = min(bar["low"] for bar in bars)
        leg["levels"] = compute_levels(leg["high_2d"], leg["low_2d"], rules)
    return leg


def _generate(path: Path, now: datetime | None) -> dict[str, Any]:
    current = _now(now)
    with core.connect_db(path) as db:
        holidays = _holidays(db)
        settings = read_settings(db)
        trade_date, as_of = core._scheduled_session_dates(
            current, holidays, core._parse_session_cutoff(settings["session_cutoff_time"])
        )
        core._require_trading_day(db, trade_date)
        if db.execute(
            "SELECT 1 FROM buy_sessions WHERE session_date = ?", (trade_date.isoformat(),)
        ).fetchone():
            return {"session_date": trade_date.isoformat(), "status": "complete", "already_exists": True}
        underlying_id = int(core._read_settings(db)["underlying_security_id"])
        credentials = core._ensure_dhan_credentials(db, current)
        if credentials is None:
            raise core.RequestError("Save your Dhan client ID and credentials first.")
        if not core._dhan_auto_authorization_configured(credentials) and (
            not credentials.get("api_key") or not credentials.get("api_secret")
        ):
            raise core.RequestError("Save your Dhan API key and API secret first.")
        if not core._dhan_token_is_valid(credentials, current):
            raise core.RequestError(
                "Authorize Dhan with the API key before creating a session. "
                "Dhan consent tokens expire after 24 hours."
            )
    api = core.DhanApi(credentials)
    core._load_profile(api)
    bars = _underlying_bars(api, underlying_id, as_of, path)
    reference_days = [date.fromisoformat(bar["date"]) for bar in bars]
    high = max(bar["high"] for bar in bars)
    low = min(bar["low"] for bar in bars)
    strikes = buffered_strikes(high, low, settings["buffer_pct"], settings["strike_step"])
    week = contract_week(trade_date)
    rules = rules_for_week(settings, week)
    expiries = core._expiry_dates(api, underlying_id, trade_date)
    expiry = pick_expiry(trade_date, holidays, expiries)
    chain_index = _chain_index(core._option_chain(api, underlying_id, expiry))
    legs: dict[str, dict[str, Any]] = {}
    for side in SIDES:
        option = _option(chain_index, strikes[side], side)
        premium: list[dict[str, Any]] = []
        failure = ""
        if option is not None and meets_open_interest(_quote(option)["open_interest"]):
            time.sleep(0.21)
            try:
                premium = _premium_bars(api, str(option["security_id"]), reference_days, path)
            except core.DhanAuthorizationError:
                raise
            except core.DhanApiError as exc:
                failure = str(exc)
        leg = build_leg(side, strikes[side], expiry.isoformat(), option, premium, rules)
        if failure and leg["status"] == "missing_data":
            leg["note"] = f"{leg['note']} Dhan said: {failure}"[:300]
        legs[side] = leg
    return {
        "session_date": trade_date.isoformat(),
        "data_as_of": as_of.isoformat(),
        "created_at": current.isoformat(timespec="seconds"),
        "status": "preview",
        "weekday": WEEKDAYS[trade_date.weekday()],
        "contract_week": week,
        "contract_week_label": CONTRACT_WEEKS[week],
        "expiry": expiry.isoformat(),
        "expiries": [day.isoformat() for day in expiries],
        "reference": {"bars": bars, "high": high, "low": low},
        "buffer_pct": settings["buffer_pct"],
        "strike_step": settings["strike_step"],
        "min_open_interest": MIN_OPEN_INTEREST,
        "buffered": {"CALL": strikes["call_buffered"], "PUT": strikes["put_buffered"]},
        "strikes": {"CALL": strikes["CALL"], "PUT": strikes["PUT"]},
        "rules": rules,
        "legs": legs,
        "chain": ladders(chain_index, strikes, settings["strike_step"]),
    }


def generate_session(
    path: Path = None, now: datetime | None = None, *, trigger: str = "manual"
) -> dict[str, Any]:
    path = path or core.DB_PATH
    if not SESSION_LOCK.acquire(blocking=False):
        raise core.RequestError("A Dhan session refresh is already running.")
    try:
        try:
            plan = _generate(path, now)
        except Exception as exc:
            record_event(path, "session_generated", "failed", core.waiting_for_data_message(exc),
                         trigger=trigger, now=now)
            if core.is_dhan_no_data(exc) and not isinstance(exc, core.DhanDataNotReady):
                core._console_log(f"BUY session data not published yet: {exc}", level=core.logging.INFO)
                raise core.DhanDataNotReady(core.DHAN_DATA_NOT_READY_MESSAGE) from exc
            raise
        if plan.get("status") == "preview":
            with PREVIEW_LOCK:
                PREVIEWS[_key(path, plan["session_date"])] = json.loads(json.dumps(plan))
                LAST_ERROR.pop(_key(path, plan["session_date"]), None)
            usable = sum(1 for leg in plan["legs"].values() if leg["levels"])
            record_event(
                path, "session_generated", "success",
                f"Generated the preview from market data through {plan['data_as_of']}: "
                f"{usable} of 2 setups ready for the {plan['contract_week_label'].lower()} contract.",
                session_date=plan["session_date"], trigger=trigger, now=now,
            )
            try:
                recalculate_open_holdings(path, _now(now), trigger)
            except (core.DhanApiError, core.RequestError, sqlite3.Error, OSError, ValueError) as exc:
                record_event(
                    path, "holdings_recalculated", "failed", f"Recalculation needs attention: {exc}",
                    trigger=trigger, now=now,
                )
        return plan
    finally:
        SESSION_LOCK.release()


def _plan_contracts(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "session_date": plan["session_date"], "option_type": side, "expiry": leg["expiry"],
            "strike": leg["strike"], "security_id": leg["security_id"],
        }
        for side, leg in plan["legs"].items() if leg.get("security_id")
    ]


def _attach_lot_sizes(path: Path, plan: dict[str, Any]) -> bool:
    """Resolves each contract's lot size while Dhan still lists it. Returns whether all are known."""
    contracts = _plan_contracts(plan)
    if not contracts:
        return True
    lot_sizes = core._resolve_contract_lot_sizes(path, contracts)
    for side, leg in plan["legs"].items():
        if leg.get("security_id") in lot_sizes:
            leg["lot_size"] = lot_sizes[leg["security_id"]]
    return True


def save_session(path: Path = None, session_date: str | None = None, *, trigger: str = "manual") -> dict[str, Any]:
    path = path or core.DB_PATH
    if not session_date:
        raise core.RequestError("Choose a generated session to save.")
    day = core._parse_iso_date(session_date, "Session date")
    with core.connect_db(path) as db:
        core._require_trading_day(db, day, "session")
    if not SESSION_LOCK.acquire(blocking=False):
        raise core.RequestError("A Dhan session refresh is already running.")
    try:
        preview = get_preview(path, session_date)
        if preview is None:
            with core.connect_db(path) as db:
                saved = db.execute(
                    "SELECT 1 FROM buy_sessions WHERE session_date = ?", (session_date,)
                ).fetchone()
            if saved:
                return {"session_date": session_date, "status": "complete", "already_exists": True}
            raise core.RequestError("Generate the session preview before saving it.")
        plan = {**preview, "status": "complete", "saved_at": _now().isoformat(timespec="seconds")}
        try:
            _attach_lot_sizes(path, plan)
        except core.DhanApiError as exc:
            # Lot sizes can still be resolved later from other records of the same expiry.
            print(f"Could not save contract lot sizes for {session_date}: {exc}")
        with core.connect_db(path) as db:
            db.execute(
                """INSERT OR REPLACE INTO buy_sessions
                   (session_date, data_as_of, created_at, plan_json, finalized)
                   VALUES (?, ?, ?, ?, 0)""",
                (session_date, plan["data_as_of"], plan["created_at"], json.dumps(plan)),
            )
        with PREVIEW_LOCK:
            PREVIEWS.pop(_key(path, session_date), None)
        record_event(
            path, "session_saved", "success", "Saved the generated session.",
            session_date=session_date, trigger=trigger,
        )
        return {"session_date": session_date, "status": "complete", "already_exists": False}
    finally:
        SESSION_LOCK.release()


def delete_session(path: Path, session_date: str) -> dict[str, Any]:
    with core.connect_db(path) as db:
        cursor = db.execute("DELETE FROM buy_sessions WHERE session_date = ?", (session_date,))
        db.execute("DELETE FROM buy_gap_scenarios WHERE session_date = ?", (session_date,))
    if not cursor.rowcount:
        raise core.RequestError("That saved session no longer exists.")
    return {"deleted": session_date}


def find_plan(db: sqlite3.Connection, path: Path, day: date) -> tuple[dict[str, Any] | None, str]:
    row = db.execute(
        "SELECT plan_json FROM buy_sessions WHERE session_date = ?", (day.isoformat(),)
    ).fetchone()
    if row:
        return json.loads(row["plan_json"]), "complete"
    preview = get_preview(path, day.isoformat())
    return (preview, "preview") if preview else (None, "none")


# ───────────────────────────── Dashboard ─────────────────────────────


def dashboard(db: sqlite3.Connection, path: Path, selected: date | None = None) -> dict[str, Any]:
    current = _now()
    settings = read_settings(db)
    holidays = _holidays(db)
    next_session, as_of = core._scheduled_session_dates(
        current, holidays, core._parse_session_cutoff(settings["session_cutoff_time"])
    )
    selected = selected or next_session
    plan, status = find_plan(db, path, selected)
    history = [
        {"session_date": row["session_date"], "data_as_of": row["data_as_of"],
         "created_at": row["created_at"], "status": "saved", "plan": json.loads(row["plan_json"])}
        for row in db.execute(
            "SELECT session_date, data_as_of, created_at, plan_json FROM buy_sessions "
            "ORDER BY session_date DESC LIMIT 200"
        )
    ]
    saved_dates = {item["session_date"] for item in history}
    with PREVIEW_LOCK:
        previews = [
            {"session_date": value["session_date"], "data_as_of": value["data_as_of"],
             "created_at": value["created_at"], "status": "preview", "plan": value}
            for (database, _), value in PREVIEWS.items()
            if database == str(path.expanduser().resolve()) and value["session_date"] not in saved_dates
        ]
    sessions = sorted([*previews, *history], key=lambda item: item["session_date"], reverse=True)
    key = _key(path, next_session.isoformat())
    with PREVIEW_LOCK:
        last_error = LAST_ERROR.get(key, "")
    gap = gap_rows(db, selected.isoformat()) if status == "complete" else {}
    return {
        "strategy": {"id": STRATEGY_ID, "name": STRATEGY_NAME},
        "as_of": selected.isoformat(),
        "session": plan,
        "session_status": status,
        "gap": gap,
        "calendar": core._calendar_status(db, selected),
        "settings": settings,
        "schedule": {
            "next_session_date": next_session.isoformat(),
            "data_as_of": as_of.isoformat(),
            "cutoff": settings["session_cutoff_time"],
            "contract_week": contract_week(next_session),
            "weekday": WEEKDAYS[next_session.weekday()],
            "generating": SESSION_LOCK.locked(),
            "last_error": last_error,
        },
        "session_history": [
            {key: value for key, value in item.items() if key != "plan"} for item in sessions
        ],
        "reference_history": [
            {
                "session_date": item["session_date"],
                "status": item["status"],
                "high": item["plan"]["reference"]["high"],
                "low": item["plan"]["reference"]["low"],
                "call_strike": item["plan"]["strikes"]["CALL"],
                "put_strike": item["plan"]["strikes"]["PUT"],
                "expiry": item["plan"]["expiry"],
                "contract_week_label": item["plan"]["contract_week_label"],
            }
            for item in sessions
        ],
        "holidays": [
            {"date": row["holiday_date"], "description": row["description"]}
            for row in db.execute("SELECT holiday_date, description FROM holidays ORDER BY holiday_date")
        ],
    }


def chain_payload(path: Path, selected: date, live: bool) -> dict[str, Any]:
    with core.connect_db(path) as db:
        plan, status = find_plan(db, path, selected)
        underlying_id = int(core._read_settings(db)["underlying_security_id"])
    if plan is None:
        raise core.RequestError("No session exists for that date. Generate it from Overview first.")
    result = {
        "session_date": plan["session_date"],
        "status": status,
        "expiry": plan["expiry"],
        "strike_step": plan["strike_step"],
        "ladders": plan["chain"],
        "source": "session",
        "as_of": plan["created_at"],
    }
    with core.connect_db(path) as db:
        scenarios = gap_rows(db, plan["session_date"]) if status == "complete" else {}
    result["gap_ladders"] = {
        side: row["result"]["ladder"] for side, row in scenarios.items() if row["result"].get("ladder")
    }
    if live:
        api = _api(path, required=True)
        index = _chain_index(core._option_chain(api, underlying_id, date.fromisoformat(plan["expiry"])))
        result.update(
            ladders=ladders(index, plan["strikes"], plan["strike_step"]),
            source="live",
            as_of=_now().isoformat(timespec="seconds"),
        )
    return result


# ───────────────────────────── Simulation against market data ─────────────────────────────


def _records(plan: dict[str, Any]) -> list[dict[str, Any]]:
    records = []
    for side in SIDES:
        leg = plan["legs"].get(side)
        if not leg or not leg.get("security_id") or not leg.get("levels"):
            continue
        levels = leg["levels"]
        records.append({
            "session_date": plan["session_date"],
            "option_type": side,
            "expiry": leg["expiry"],
            "strike": leg["strike"],
            "security_id": leg["security_id"],
            "label": leg["label"],
            "entry": levels["entry"],
            "target": levels["target"],
            "stop": levels["stop_loss"],
            "main_stop": levels["main_stop"],
            "trailing_stop": levels["trailing_stop"],
            "tsl_pct": plan["rules"]["tsl_pct"],
            "gap_pct": plan["rules"]["gap_pct"],
            "prior_lows": {bar["date"]: bar["low"] for bar in leg.get("premium_bars", [])},
            "gap_generated": bool(leg.get("gap_generated")),
            "lot_size": leg.get("lot_size"),
            "action": "BUY",
        })
    return records


def _lot_sizes(path: Path, records: list[dict[str, Any]], warnings: list[str]) -> dict[str, int]:
    known = {record["security_id"]: record["lot_size"] for record in records if record.get("lot_size")}
    missing = [record for record in records if record["security_id"] not in known]
    if missing:
        try:
            known.update(core._resolve_contract_lot_sizes(path, missing))
        except core.DhanApiError as exc:
            warnings.append(str(exc))
    return known


def _day_candles(
    path: Path, api: Any, security_id: str, day: date, end_time: datetime | None
) -> list[dict[str, Any]]:
    return core._cached_market_bars(
        path, api, security_id, day, day, exchange_segment="NSE_FNO", instrument="OPTIDX",
        end_time=end_time,
    ).get(day, [])


def _range_candles(
    path: Path, api: Any, security_id: str, start: date, end: date, end_time: datetime | None
) -> dict[date, list[dict[str, Any]]]:
    return core._cached_market_bars(
        path, api, security_id, start, end, exchange_segment="NSE_FNO", instrument="OPTIDX",
        end_time=end_time,
    )


def _index_candles(
    path: Path, api: Any, underlying_id: int, day: date, end_time: datetime | None
) -> list[dict[str, Any]]:
    return core._cached_market_bars(
        path, api, str(underlying_id), day, day, exchange_segment="IDX_I", instrument="INDEX",
        end_time=end_time,
    ).get(day, [])


# ───────────────────────────── Gap in entry (09:15-09:30) ─────────────────────────────

FINAL_GAP_STATUSES = {"not_triggered", "triggered", "unavailable", "no_normal_setup"}
GAP_RETRY_SECONDS = 60


def gap_rows(db: sqlite3.Connection, session_date: str) -> dict[str, dict[str, Any]]:
    return {
        row["option_type"]: {
            "status": row["status"],
            "result": json.loads(row["result_json"]),
            "error": row["error_message"],
            "updated_at": row["updated_at"],
        }
        for row in db.execute(
            "SELECT option_type, status, result_json, error_message, updated_at "
            "FROM buy_gap_scenarios WHERE session_date = ?", (session_date,),
        )
    }


def effective_plan(plan: dict[str, Any], scenarios: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The plan with a triggered side replaced by its regenerated gap setup."""
    effective = json.loads(json.dumps(plan))
    effective["gap"] = scenarios
    for side in SIDES:
        leg = effective["legs"].get(side)
        scenario = scenarios.get(side)
        if not leg or not leg.get("levels") or not scenario:
            continue
        if scenario["status"] == "triggered" and scenario["result"].get("leg"):
            effective["legs"][side] = scenario["result"]["leg"]
        elif scenario["status"] in ("unavailable", "failed") and scenario["result"].get("triggered"):
            effective["legs"][side] = {
                **leg, "levels": None, "status": "gap_unavailable",
                "note": scenario["result"].get("message") or scenario["error"]
                or "The 09:15-09:30 gap triggered but no replacement setup is available.",
            }
    return effective


def compute_gap(
    path: Path, api: Any, plan: dict[str, Any], side: str, day: date, current: datetime
) -> tuple[str, dict[str, Any], str]:
    """Mirror of selling's first-15-minute check, with buying's comparisons.

    Triggered when the contract's 09:15-09:30 high is above ceil(entry): the breakout already
    happened before entries open. The replacement contract comes from NIFTY's own 09:15-09:30
    high/low (buffered and rounded like rule 2-3, same expiry week); its entry is its 15-minute
    high plus the entry %, and its TSL is always its own two-day premium low less the TSL %.
    """
    leg = plan["legs"][side]
    end_time = current if day == current.date() else None
    window = window_extremes(_day_candles(path, api, leg["security_id"], day, end_time))
    if window is None or not window["complete"]:
        return "pending", {}, ""
    ceiling, triggered = gap_trigger(leg["levels"]["entry"], window["high"])
    result: dict[str, Any] = {
        "triggered": triggered,
        "window": {"high": window["high"], "low": window["low"]},
        "entry_ceiling": ceiling,
    }
    if not triggered:
        result["message"] = (
            f"The 09:15-09:30 high {window['high']:g} stayed within the entry ceiling {ceiling}; "
            "the normal setup stays active."
        )
        return "not_triggered", result, ""
    with core.connect_db(path) as db:
        underlying_id = int(core._read_settings(db)["underlying_security_id"])
    nifty = window_extremes(_index_candles(path, api, underlying_id, day, end_time))
    if nifty is None or not nifty["complete"]:
        return "pending", {}, ""
    strikes = buffered_strikes(nifty["high"], nifty["low"], plan["buffer_pct"], plan["strike_step"])
    result["gap_market"] = {
        "nifty_high_15m": nifty["high"], "nifty_low_15m": nifty["low"],
        "call_buffered": strikes["call_buffered"], "put_buffered": strikes["put_buffered"],
        "CALL": strikes["CALL"], "PUT": strikes["PUT"],
    }
    expiry = date.fromisoformat(plan["expiry"])
    index = _chain_index(core._option_chain(api, underlying_id, expiry))
    result["ladder"] = ladders(index, {"CALL": strikes["CALL"], "PUT": strikes["PUT"]}, plan["strike_step"])[side]
    option = _option(index, strikes[side], side)
    quote = _quote(option)
    if option is None:
        result["message"] = f"Dhan lists no {contract_label(plan['expiry'], strikes[side], side)}; this side is disabled."
        return "unavailable", result, ""
    if GAP_REQUIRES_OPEN_INTEREST and not meets_open_interest(quote["open_interest"]):
        result["message"] = "The regenerated contract's open interest is below the minimum; this side is disabled."
        return "unavailable", result, ""
    replacement = window_extremes(_day_candles(path, api, quote["security_id"], day, end_time))
    if replacement is None or not replacement["complete"]:
        result["message"] = "The regenerated contract has no complete 09:15-09:30 candles; this side is disabled."
        return "unavailable", result, ""
    reference_days = [date.fromisoformat(bar["date"]) for bar in plan["reference"]["bars"]]
    time.sleep(0.21)
    bars = _premium_bars(api, quote["security_id"], reference_days, path)
    if len(bars) < 2:
        return "failed", result, "The regenerated contract's two-day premium low is unavailable; the check is retried."
    low_2d = min(bar["low"] for bar in bars)
    levels = compute_levels(replacement["high"], low_2d, plan["rules"])
    result["leg"] = {
        "option_type": side, "action": SIDE_LABELS[side], "strike": strikes[side],
        "expiry": plan["expiry"], "label": contract_label(plan["expiry"], strikes[side], side),
        **quote, "premium_bars": bars, "high_2d": max(bar["high"] for bar in bars), "low_2d": low_2d,
        "high_15m": replacement["high"], "low_15m": replacement["low"], "levels": levels,
        "status": "ready", "note": "", "gap_generated": True,
        "original": {"label": leg["label"], "entry": leg["levels"]["entry"]},
    }
    result["message"] = (
        f"The 09:15-09:30 high {window['high']:g} broke the entry ceiling {ceiling}; regenerated as "
        f"{result['leg']['label']} with entry {levels['entry']:g}."
    )
    return "triggered", result, ""


def ensure_gap_scenarios(
    path: Path, api: Any, plan: dict[str, Any], current: datetime, *, force: bool = False
) -> dict[str, dict[str, Any]]:
    """Runs the 09:15-09:30 check for each side once it is due and stores the outcome."""
    day = date.fromisoformat(plan["session_date"])
    with core.connect_db(path) as db:
        scenarios = gap_rows(db, plan["session_date"])
        gap_time = datetime_time.fromisoformat(read_settings(db)["gap_regeneration_time"])
    if day > current.date() or (day == current.date() and current.time() < gap_time and not force):
        return scenarios
    for side in SIDES:
        leg = plan["legs"].get(side)
        existing = scenarios.get(side)
        if existing and existing["status"] in FINAL_GAP_STATUSES:
            continue
        if not leg or not leg.get("levels") or not leg.get("security_id"):
            status, result, error = "no_normal_setup", {}, ""
        else:
            if existing and existing["status"] == "failed" and not force and (
                current - datetime.fromisoformat(existing["updated_at"])
            ).total_seconds() < GAP_RETRY_SECONDS:
                continue
            try:
                status, result, error = compute_gap(path, api, plan, side, day, current)
            except core.DhanAuthorizationError:
                raise
            except core.DhanApiError as exc:
                status, result, error = "failed", {}, str(exc)[:300]
        stamp = current.isoformat(timespec="seconds")
        with core.connect_db(path) as db:
            db.execute(
                """INSERT INTO buy_gap_scenarios
                   (session_date, option_type, status, result_json, error_message, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_date, option_type) DO UPDATE SET status = excluded.status,
                   result_json = excluded.result_json, error_message = excluded.error_message,
                   updated_at = excluded.updated_at""",
                (plan["session_date"], side, status, json.dumps(result), error, stamp),
            )
        scenarios[side] = {"status": status, "result": result, "error": error, "updated_at": stamp}
        if status != "pending":
            record_event(
                path, "gap_check", "failed" if status == "failed" else "success",
                f"{side}: {error or result.get('message') or status}",
                session_date=plan["session_date"], now=current,
            )
    return scenarios


# ───────────────────────────── Evaluation ─────────────────────────────


def _evaluate_record(
    path: Path, api: Any, record: dict[str, Any], lot_size: int, entry_start: datetime_time,
    current: datetime, warnings: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    day = date.fromisoformat(record["session_date"])
    today = current.date()
    expiry = date.fromisoformat(record["expiry"])
    # A regenerated setup depends on the completed 09:15-09:29 candles, so it fills from 09:30.
    start = max(entry_start, OPEN_WINDOW_END) if record["gap_generated"] else entry_start
    prior = {date.fromisoformat(key): value for key, value in record["prior_lows"].items()}

    def run(days: list[tuple[date, list[dict[str, Any]]]], last_over: bool) -> dict[str, Any]:
        return simulate_holding(
            days, entry=record["entry"], target=record["target"], stop=record["stop"],
            main_stop=record["main_stop"], tsl_pct=record["tsl_pct"], gap_pct=record["gap_pct"],
            lot_size=lot_size, prior_lows=prior, entry_start=start, expiry=expiry,
            session_over=last_over,
        )

    first: list[dict[str, Any]] = []
    if day <= today:
        try:
            first = _day_candles(path, api, record["security_id"], day, None if day < today else current)
        except core.DhanApiError as exc:
            warnings.append(f"{record['label']}: {exc}")
    day_over = day < today or (day == today and current.time() >= datetime_time(15, 30))
    result = run([(day, first)], day_over)
    days = [(day, first)]
    last_day = min(today, expiry)
    if result["status"] == "open" and last_day > day:
        try:
            extra = _range_candles(
                path, api, record["security_id"], day + timedelta(days=1), last_day,
                current if last_day == today else None,
            )
        except core.DhanApiError as exc:
            extra = {}
            warnings.append(f"{record['label']}: {exc}")
        days += sorted(extra.items())
        final_over = last_day < today or current.time() >= datetime_time(15, 30)
        result = run(days, final_over)
    candles = [candle for _, rows in days for candle in rows]
    trade = {
        key: value for key, value in record.items() if key not in ("prior_lows", "tsl_pct", "gap_pct")
    }
    trade.update(lot_size=lot_size, candles_count=len(first), **result)
    trade["trailing_stop"] = result["trailing_stop"] if result["trailing_stop"] is not None else record["trailing_stop"]
    if result["status"] in ("not_entered", "waiting") and not first:
        trade["status"] = "missing_data" if day_over else "waiting"
        trade["exit_reason"] = (
            "Dhan returned no intraday candles for this contract and session." if day_over else ""
        )
    first_entry = trade["entries"][0] if trade["entries"] else None
    if first_entry:
        finish = datetime.fromisoformat(first_entry["exit_time"]).date() if first_entry["exit_time"] else min(today, expiry)
        trade["days_held"] = max(0, (finish - datetime.fromisoformat(first_entry["entry_time"]).date()).days)
    return trade, candles


def evaluate_session(
    path: Path, plan: dict[str, Any], current: datetime, api: Any = None
) -> dict[str, Any]:
    """Follows both legs of a saved session (gap-in applied) against one-minute candles."""
    day = date.fromisoformat(plan["session_date"])
    today = current.date()
    session_over = day < today or (day == today and current.time() >= datetime_time(15, 30))
    warnings: list[str] = []
    api = api or _api(path)
    try:
        scenarios = ensure_gap_scenarios(path, api, plan, current)
    except core.DhanApiError as exc:
        with core.connect_db(path) as db:
            scenarios = gap_rows(db, plan["session_date"])
        warnings.append(f"Gap check: {exc}")
    effective = effective_plan(plan, scenarios)
    records = _records(effective)
    with core.connect_db(path) as db:
        entry_start = core._parse_entry_start(read_settings(db)["entry_start_time"])
    lot_sizes = _lot_sizes(path, records, warnings) if records else {}
    trades: list[dict[str, Any]] = []
    candles_by_side: dict[str, list[dict[str, Any]]] = {}
    for index, record in enumerate(records):
        if index:
            time.sleep(0.21)
        scenario = scenarios.get(record["option_type"])
        gap_waiting = (
            day == today and not session_over
            and (scenario is None or scenario["status"] in ("pending", "failed"))
        )
        if gap_waiting:
            # Entries wait for the gap check, but the contract's candles so far still draw the chart.
            waiting_candles: list[dict[str, Any]] = []
            try:
                waiting_candles = _day_candles(path, api, record["security_id"], day, current)
            except core.DhanApiError as exc:
                warnings.append(f"{record['label']}: {exc}")
            trades.append({
                **{k: v for k, v in record.items() if k not in ("prior_lows", "tsl_pct", "gap_pct")},
                "lot_size": lot_sizes.get(record["security_id"], 0), "candles_count": len(waiting_candles),
                "status": "waiting", "entries": [], "entry_count": 0, "entry_price": None,
                "entry_time": None, "exit_price": None, "exit_time": None,
                "last_price": waiting_candles[-1]["close"] if waiting_candles else None,
                "pnl_points": 0.0, "pnl": 0.0, "stop_adjustments": [], "market_exit": False,
                "exit_reason": "Waiting for the 09:15-09:30 gap check.", "planned_stop": record["stop"],
            })
            candles_by_side[record["option_type"]] = waiting_candles
            continue
        trade, candles = _evaluate_record(
            path, api, record, lot_sizes.get(record["security_id"], 0), entry_start, current, warnings
        )
        trades.append(trade)
        candles_by_side[record["option_type"]] = candles
    return {
        "session_over": session_over,
        "trades": trades,
        "candles": candles_by_side,
        "warnings": warnings,
        "entry_start_time": entry_start.strftime("%H:%M"),
        "gap": scenarios,
        "effective": effective,
    }


def _pnl_series(trades: list[dict[str, Any]], candles: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    closes = {side: {c["timestamp"]: c["close"] for c in rows} for side, rows in candles.items()}
    stamps = sorted({stamp for rows in closes.values() for stamp in rows})
    series = []
    for stamp in stamps:
        total = 0.0
        for trade in trades:
            entry = trade["entries"][0] if trade.get("entries") else None
            if entry is None or datetime.fromisoformat(entry["entry_time"]).timestamp() > stamp:
                continue
            if entry["status"] == "closed" and datetime.fromisoformat(entry["exit_time"]).timestamp() <= stamp:
                total += entry["pnl"]
            else:
                close = closes[trade["option_type"]].get(stamp)
                if close is not None:
                    total += (close - entry["entry_price"]) * trade["lot_size"]
        series.append({
            "recorded_at": datetime.fromtimestamp(stamp, core.IST).isoformat(timespec="seconds"),
            "pnl": round(total, 2),
        })
    return series


def live_payload(path: Path, selected: date | None = None) -> dict[str, Any]:
    """Legs, candles and P&L of one session. Without a date: today's, else the latest earlier one."""
    current = _now()
    today = current.date()
    with core.connect_db(path) as db:
        trading_day = core._calendar_status(db, today)["is_trading_day"]
        if selected is None:
            plan, status = find_plan(db, path, today)
            if plan is None:
                row = db.execute(
                    "SELECT plan_json FROM buy_sessions WHERE session_date < ? "
                    "ORDER BY session_date DESC LIMIT 1", (today.isoformat(),)
                ).fetchone()
                plan, status = (json.loads(row["plan_json"]), "complete") if row else (None, "none")
        else:
            plan, status = find_plan(db, path, selected)
    base = {
        "today": today.isoformat(),
        "market_open": trading_day and _market_open(current),
        "generated_at": current.isoformat(timespec="seconds"),
        "has_session": plan is not None,
        "session_status": status,
    }
    if plan is None:
        return {**base, "session_date": None, "legs": [], "candles": {}, "pnl_series": [], "warnings": [],
                "entry_start_time": None, "session_over": False}
    evaluated = evaluate_session(path, plan, current)
    sides = {trade["option_type"] for trade in evaluated["trades"]}
    warnings = list(evaluated["warnings"])
    for side in SIDES:
        leg = evaluated["effective"]["legs"].get(side)
        if side not in sides and leg and leg["note"]:
            warnings.append(f"{SIDE_LABELS[side]}: {leg['note']}")
    return {
        **base,
        "session_date": plan["session_date"],
        "session_over": evaluated["session_over"],
        "legs": evaluated["trades"],
        "candles": evaluated["candles"],
        "pnl_series": _pnl_series(evaluated["trades"], evaluated["candles"]),
        "warnings": warnings,
        "entry_start_time": evaluated["entry_start_time"],
        "contract_week_label": plan["contract_week_label"],
        "gap": {
            side: {"status": row["status"], "message": row["result"].get("message", "") or row["error"]}
            for side, row in evaluated["gap"].items()
        },
    }


def _persist_entries(
    path: Path, plan: dict[str, Any], trades: list[dict[str, Any]], current: datetime
) -> None:
    stamp = current.isoformat(timespec="seconds")
    with core.connect_db(path) as db:
        for trade in trades:
            entry = trade["entries"][0] if trade.get("entries") else None
            if entry is None or not trade["lot_size"]:
                continue
            closed = entry["status"] == "closed"
            outcome = OUTCOME_BY_REASON.get(entry["exit_reason"], "expired") if closed else "open"
            db.execute(
                """
                INSERT INTO buy_entries
                    (session_date, option_type, expiry, strike, security_id, lot_size, entry_level,
                     target, stop, main_stop, trailing_stop, entry_time, entry_price, outcome,
                     exit_time, exit_price, last_price, pnl_points, pnl, created_at, updated_at,
                     active_stop, market_exit, gap_generated, adjustments_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_date, option_type) DO UPDATE SET
                    expiry = excluded.expiry, strike = excluded.strike, security_id = excluded.security_id,
                    lot_size = excluded.lot_size, entry_level = excluded.entry_level,
                    target = excluded.target, stop = excluded.stop, main_stop = excluded.main_stop,
                    trailing_stop = excluded.trailing_stop, entry_time = excluded.entry_time,
                    entry_price = excluded.entry_price, outcome = excluded.outcome,
                    exit_time = excluded.exit_time, exit_price = excluded.exit_price,
                    last_price = excluded.last_price, pnl_points = excluded.pnl_points,
                    pnl = excluded.pnl, updated_at = excluded.updated_at,
                    active_stop = excluded.active_stop, market_exit = excluded.market_exit,
                    gap_generated = excluded.gap_generated, adjustments_json = excluded.adjustments_json
                """,
                (
                    plan["session_date"], trade["option_type"], trade["expiry"], trade["strike"],
                    trade["security_id"], trade["lot_size"], trade["entry"], trade["target"],
                    trade["planned_stop"], trade["main_stop"], trade["trailing_stop"], entry["entry_time"],
                    entry["entry_price"], outcome, entry["exit_time"], entry["exit_price"],
                    trade["last_price"], entry["pnl_points"], entry["pnl"], stamp, stamp,
                    trade["stop"], int(bool(trade["market_exit"])), int(bool(trade["gap_generated"])),
                    json.dumps(trade["stop_adjustments"]),
                ),
            )


def _events(session_date: str, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events = []
    for trade in trades:
        entry = trade["entries"][0] if trade.get("entries") else None
        if entry is None:
            continue
        side = trade["option_type"]
        prefix = f"BUY|{session_date}|{side}"
        events.append({
            "event_key": f"{prefix}|entry", "kind": "entry", "option_type": side,
            "event_time": entry["entry_time"],
            "title": f"{STRATEGY_NAME} · {side} entry",
            "message": (f"{trade['label']} bought at {entry['entry_price']:.2f}\n"
                        f"Target {trade['target']:.2f} · Stop loss {trade['stop']:.2f}"),
        })
        if entry["status"] != "closed":
            continue
        reason = entry["exit_reason"]
        kind = "target" if reason in ("Target", "Market exit") else "stop_loss" if reason == "Stop loss" else "close"
        outcome = "profit" if entry["pnl"] > 0 else "loss" if entry["pnl"] < 0 else "P&L"
        events.append({
            "event_key": f"{prefix}|exit", "kind": kind, "option_type": side,
            "event_time": entry["exit_time"],
            "title": f"{STRATEGY_NAME} · {side} {core.ALERT_KIND_LABELS[kind].lower()}",
            "message": (f"{trade['label']} sold at {entry['exit_price']:.2f}\n"
                        f"{outcome.capitalize()} {core._inr(entry['pnl'])} "
                        f"({entry['pnl_points']:+.2f} pts · 1 lot)"),
        })
    return sorted(events, key=lambda item: item["event_time"])


def _record_alerts(path: Path, session_date: str, trades: list[dict[str, Any]], current: datetime) -> None:
    """Stores new events; fresh ones also raise a desktop notification."""
    to_notify = []
    with core.connect_db(path) as db:
        enabled = core._read_integration_settings(db)["desktop_alerts"]
        for event in _events(session_date, trades):
            cursor = db.execute(
                """INSERT OR IGNORE INTO alerts
                   (event_key, session_date, option_type, kind, title, message, event_time,
                    created_at, delivered) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                (event["event_key"], session_date, event["option_type"], event["kind"],
                 event["title"], event["message"], event["event_time"],
                 current.isoformat(timespec="seconds")),
            )
            if not cursor.rowcount or not enabled or event["kind"] == "close":
                continue
            if (current - datetime.fromisoformat(event["event_time"])).total_seconds() <= core.ALERT_FRESH_SECONDS:
                to_notify.append(event)
    core._dispatch_toasts(path, to_notify)


def _session_settled(trades: list[dict[str, Any]], session_day: date, today: date, session_over: bool) -> bool:
    """A session is final once nothing more can happen to it: no entry was possible, or the
    entry has exited. Contracts Dhan never returns candles for are given up on after a week."""
    if not session_over:
        return False
    for trade in trades:
        if trade["status"] == "open" or trade["status"] == "waiting":
            return False
        if trade["status"] == "missing_data" and (today - session_day).days <= 7:
            return False
    return True


def market_tick(path: Path = None, now: datetime | None = None) -> None:
    """Saves entries (and raises alerts) for saved sessions that are not final yet.

    A session stays in play while its entry is open, because holdings are carried until
    target, stop loss or expiry.
    """
    path = path or core.DB_PATH
    current = _now(now)
    today = current.date()
    with core.connect_db(path) as db:
        trading_today = core._calendar_status(db, today)["is_trading_day"]
        rows = db.execute(
            "SELECT session_date, plan_json FROM buy_sessions WHERE finalized = 0 AND session_date <= ? "
            "ORDER BY session_date DESC LIMIT 30", (today.isoformat(),),
        ).fetchall()
    api = None
    for row in rows:
        day = date.fromisoformat(row["session_date"])
        if day == today and (not trading_today or current.time() < datetime_time(9, 15)):
            continue
        plan = json.loads(row["plan_json"])
        if api is None:
            api = _api(path)
        evaluated = evaluate_session(path, plan, current, api)
        trades = evaluated["trades"]
        _persist_entries(path, plan, trades, current)
        _record_alerts(path, plan["session_date"], trades, current)
        if _session_settled(trades, day, today, evaluated["session_over"]):
            with core.connect_db(path) as db:
                db.execute("UPDATE buy_sessions SET finalized = 1 WHERE session_date = ?", (row["session_date"],))


def recalculate_open_holdings(path: Path, current: datetime, trigger: str = "automatic") -> int:
    """Daily TSL update run when the next session is generated, so open holdings show the
    stop that will apply to the next session (highest of active stop, MSL and the new TSL)."""
    with core.connect_db(path) as db:
        rows = db.execute(
            """SELECT s.session_date, s.plan_json FROM buy_sessions s
               JOIN buy_entries e ON e.session_date = s.session_date WHERE e.outcome = 'open'
               GROUP BY s.session_date ORDER BY s.session_date"""
        ).fetchall()
    if not rows:
        record_event(path, "holdings_recalculated", "skipped", "There were no open holdings to recalculate.", trigger=trigger, now=current)
        return 0
    api = _api(path)
    for row in rows:
        plan = json.loads(row["plan_json"])
        evaluated = evaluate_session(path, plan, current, api)
        _persist_entries(path, plan, evaluated["trades"], current)
    record_event(
        path, "holdings_recalculated", "success",
        f"Recalculated the trailing stop for {len(rows)} session(s) with open holdings.",
        trigger=trigger, now=current,
    )
    return len(rows)


def sync_entries(path: Path, days: int = 180) -> dict[str, Any]:
    """Rebuilds saved entries from every saved session in the window."""
    current = _now()
    start = (current.date() - timedelta(days=days)).isoformat()
    with core.connect_db(path) as db:
        rows = db.execute(
            "SELECT plan_json FROM buy_sessions WHERE session_date BETWEEN ? AND ? ORDER BY session_date",
            (start, current.date().isoformat()),
        ).fetchall()
    api = _api(path)
    for row in rows:
        plan = json.loads(row["plan_json"])
        evaluated = evaluate_session(path, plan, current, api)
        _persist_entries(path, plan, evaluated["trades"], current)
    return {"ok": True, "sessions": len(rows)}


# ───────────────────────────── Holdings and report ─────────────────────────────

OUTCOME_LABELS = {"open": "Open", "target": "Target", "stop_loss": "Stop loss", "expired": "Expired"}


def _entry_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["entry"] = item.pop("entry_level")
    item["planned_stop"] = item["stop"]
    item["stop"] = item.pop("active_stop") if item["active_stop"] is not None else item["stop"]
    item["stop_adjustments"] = json.loads(item.pop("adjustments_json"))
    item["stop_adjusted"] = item["stop"] != item["planned_stop"]
    item["market_exit"] = bool(item["market_exit"])
    item["gap_generated"] = bool(item["gap_generated"])
    finish = date.fromisoformat((item["exit_time"] or item["updated_at"])[:10])
    item["days_held"] = max(0, (finish - date.fromisoformat(item["entry_time"][:10])).days)
    item["trailing_stop_history"] = []
    return item


_ENTRY_COLUMNS = (
    "session_date, option_type, expiry, strike, security_id, lot_size, entry_level, target, stop, "
    "main_stop, trailing_stop, entry_time, entry_price, outcome, exit_time, exit_price, last_price, "
    "pnl_points, pnl, updated_at, active_stop, market_exit, gap_generated, adjustments_json"
)


def holdings_payload(path: Path, now: datetime | None = None) -> dict[str, Any]:
    """Open entries of any age plus the ones that completed today (IST).

    A completed entry leaves this list the next day; it stays saved for the Market Report.
    """
    current = _now(now)
    today = current.date()
    with core.connect_db(path) as db:
        rows = [
            _entry_row(row) for row in db.execute(
                f"SELECT {_ENTRY_COLUMNS} FROM buy_entries "
                "WHERE outcome = 'open' OR substr(exit_time, 1, 10) = ? "
                "ORDER BY session_date DESC, option_type", (today.isoformat(),),
            )
        ]
        has_session = find_plan(db, path, today)[0] is not None
        trading_day = core._calendar_status(db, today)["is_trading_day"]
    today_rows = [row for row in rows if row["entry_time"][:10] == today.isoformat()]
    closed_today = [row for row in rows if row["exit_time"] and row["exit_time"][:10] == today.isoformat()]
    open_rows = [row for row in rows if row["outcome"] == "open"]
    return {
        "today": today.isoformat(),
        "market_open": trading_day and _market_open(current),
        "generated_at": current.isoformat(timespec="seconds"),
        "has_session": has_session,
        "holdings": rows,
        "summary": {
            "open": len(open_rows),
            "open_pnl": round(sum(row["pnl"] for row in open_rows), 2),
            "taken_today": len(today_rows),
            "closed": len(closed_today),
            "targets": sum(row["outcome"] == "target" for row in closed_today),
            "stop_losses": sum(row["outcome"] == "stop_loss" for row in closed_today),
            "expired": sum(row["outcome"] == "expired" for row in closed_today),
            "realized_pnl": round(sum(row["pnl"] for row in closed_today), 2),
            "total_pnl": round(sum(row["pnl"] for row in rows), 2),
            "total_points": round(sum(row["pnl_points"] for row in rows), 2),
        },
    }


def _daily_totals(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = {"open": "open", "target": "targets", "stop_loss": "stop_losses", "expired": "expired"}
    days: dict[str, dict[str, Any]] = {}
    for row in entries:
        day = days.setdefault(row["session_date"], {
            "session_date": row["session_date"], "entries": 0, "open": 0, "targets": 0,
            "stop_losses": 0, "expired": 0, "pnl_points": 0.0, "pnl": 0.0,
        })
        day["entries"] += 1
        day[keys[row["outcome"]]] += 1
        day["pnl_points"] = round(day["pnl_points"] + row["pnl_points"], 2)
        day["pnl"] = round(day["pnl"] + row["pnl"], 2)
    return sorted(days.values(), key=lambda item: item["session_date"], reverse=True)


def _summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [row for row in entries if row["outcome"] != "open"]
    wins = [row for row in closed if row["pnl"] > 0]
    return {
        "entries": len(entries),
        "open": len(entries) - len(closed),
        "closed": len(closed),
        "targets": sum(row["outcome"] == "target" for row in entries),
        "stop_losses": sum(row["outcome"] == "stop_loss" for row in entries),
        "expired": sum(row["outcome"] == "expired" for row in entries),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "open_pnl": round(sum(row["pnl"] for row in entries if row["outcome"] == "open"), 2),
        "realized_pnl": round(sum(row["pnl"] for row in closed), 2),
        "total_pnl": round(sum(row["pnl"] for row in entries), 2),
        "total_points": round(sum(row["pnl_points"] for row in entries), 2),
    }


def report_payload(db: sqlite3.Connection, from_date: str | None, to_date: str | None) -> dict[str, Any]:
    start = core._parse_iso_date(from_date, "From date").isoformat() if from_date else "0000-01-01"
    end = core._parse_iso_date(to_date, "To date").isoformat() if to_date else "9999-12-31"
    entries = [
        _entry_row(row) for row in db.execute(
            f"SELECT {_ENTRY_COLUMNS} FROM buy_entries WHERE session_date BETWEEN ? AND ? "
            "ORDER BY entry_time DESC, option_type", (start, end),
        )
    ]
    return {
        "entries": entries,
        "daily": _daily_totals(entries),
        "summary": _summary(entries),
        "last_updated": max((row["updated_at"] for row in entries), default=None),
    }


def report_export(
    db: sqlite3.Connection, from_date: str | None, to_date: str | None, outcome: str, file_format: str
) -> tuple[bytes, str, str]:
    if outcome != "all" and outcome not in OUTCOME_LABELS:
        raise core.RequestError("Choose a valid outcome filter.")
    report = report_payload(db, from_date, to_date)
    entries = [row for row in report["entries"] if outcome in ("all", row["outcome"])]
    data = {
        "entries": entries,
        "daily": _daily_totals(entries),
        "summary": _summary(entries),
        "from": from_date or "", "to": to_date or "", "outcome": outcome,
        "strategy_name": STRATEGY_NAME,
    }
    stamp = _now().strftime("%Y%m%d-%H%M")
    if file_format == "xlsx":
        return (core._build_xlsx(data),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                f"KryllixTrade-Buying-Report-{stamp}.xlsx")
    return core._build_pdf(data), "application/pdf", f"KryllixTrade-Buying-Report-{stamp}.pdf"


# ───────────────────────────── Backtest ─────────────────────────────


def _backtest_plans(db: sqlite3.Connection, start: date, end: date) -> list[dict[str, Any]]:
    through = core._backtest_through_date()
    plans = []
    for row in db.execute(
        "SELECT plan_json FROM buy_sessions WHERE session_date BETWEEN ? AND ? AND session_date <= ? "
        "ORDER BY session_date", (start.isoformat(), end.isoformat(), through.isoformat()),
    ):
        plan = json.loads(row["plan_json"])
        if _records(plan):
            plans.append(plan)
    return plans


def backtest_availability(db: sqlite3.Connection) -> dict[str, Any]:
    bounds = db.execute(
        "SELECT MIN(session_date) AS first_date, MAX(session_date) AS last_date, COUNT(*) AS sessions "
        "FROM buy_sessions WHERE session_date <= ?", (core._backtest_through_date().isoformat(),),
    ).fetchone()
    latest = db.execute("SELECT run_id FROM buy_backtest_runs ORDER BY created_at DESC LIMIT 1").fetchone()
    return {
        "first_date": bounds["first_date"], "last_date": bounds["last_date"],
        "sessions": bounds["sessions"], "latest_run_id": latest["run_id"] if latest else None,
    }


def backtest_payload(db: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    row = db.execute(
        """SELECT run_id, status, from_date, to_date, progress, total, created_at, updated_at,
                  error_message, result_json FROM buy_backtest_runs WHERE run_id = ?""", (run_id,),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["result"] = json.loads(result.pop("result_json"))
    return result


def start_backtest(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    start = core._parse_iso_date(payload.get("from_date"), "Start date")
    end = core._parse_iso_date(payload.get("to_date"), "End date")
    if end < start:
        raise core.RequestError("The backtest end date must be on or after its start date.")
    if end > core._backtest_through_date():
        raise core.RequestError(
            "That session is not available for backtesting yet. Today's saved session "
            "becomes available after 3:30 PM IST; use Live Test during market hours."
        )
    run_id = uuid.uuid4().hex
    with core.connect_db(path) as db:
        if db.execute("SELECT 1 FROM buy_backtest_runs WHERE status = 'running' LIMIT 1").fetchone():
            raise core.RequestError("A backtest is already running. Wait for it to finish.")
        plans = _backtest_plans(db, start, end)
        if not plans:
            raise core.RequestError(
                "No saved buying sessions with ready option setups exist in this date range."
            )
        stamp = _now().isoformat(timespec="seconds")
        db.execute(
            """INSERT INTO buy_backtest_runs (run_id, status, from_date, to_date, progress, total, created_at, updated_at)
               VALUES (?, 'running', ?, ?, 0, ?, ?, ?)""",
            (run_id, start.isoformat(), end.isoformat(), len(plans), stamp, stamp),
        )
    threading.Thread(target=_backtest_worker, args=(run_id, path, start, end), daemon=True).start()
    with core.connect_db(path) as db:
        return backtest_payload(db, run_id)


def _backtest_worker(run_id: str, path: Path, start: date, end: date) -> None:
    def update(**fields: Any) -> None:
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with core.connect_db(path) as db:
            db.execute(
                f"UPDATE buy_backtest_runs SET {assignments}, updated_at = ? WHERE run_id = ?",
                (*fields.values(), _now().isoformat(timespec="seconds"), run_id),
            )

    try:
        api = core._call_after_token_interval(lambda: _api(path, required=True))
        with core.connect_db(path) as db:
            plans = _backtest_plans(db, start, end)
            entry_start = core._parse_entry_start(read_settings(db)["entry_start_time"])
        current = _now()
        trades = []
        for index, plan in enumerate(plans, start=1):
            if index > 1:
                time.sleep(0.21)
            day = date.fromisoformat(plan["session_date"])
            evaluated = evaluate_session(path, plan, current, api)
            if evaluated["warnings"] and not evaluated["trades"]:
                raise core.DhanApiError(evaluated["warnings"][0])
            for trade in evaluated["trades"]:
                session_candles = [
                    candle for candle in evaluated["candles"][trade["option_type"]]
                    if candle["time"][:10] == day.isoformat()
                ]
                if trade["status"] == "missing_data":
                    pass
                elif not session_candles or not core._market_session_complete(day, session_candles):
                    trade.update(
                        status="missing_data", entries=[], entry_count=0, entry_price=None, entry_time=None,
                        exit_price=None, exit_time=None, pnl_points=None, pnl=None,
                        exit_reason=(
                            "The session's one-minute candles are incomplete or approximate; "
                            "entry, exit and P&L cannot be verified."
                        ),
                    )
                if not trade["lot_size"] and trade["entries"]:
                    raise core.DhanApiError("Dhan's instrument master is missing lot sizes for saved contracts.")
                trades.append(trade)
            update(progress=index)
        result = core._summarize_backtest(trades)
        result["summary"]["entry_start_time"] = entry_start.strftime("%H:%M")
        update(status="complete", progress=len(plans), result_json=json.dumps(result), error_message="")
    except (core.DhanApiError, core.RequestError, sqlite3.Error, OSError, ValueError) as exc:
        update(status="failed", error_message=str(exc)[:240])


# ───────────────────────────── Schedulers ─────────────────────────────


def collector_jobs(db: sqlite3.Connection, cutoff: date, today: date) -> set[tuple[str, str, str, date]]:
    """Contract-days the shared market-data collector should cache for saved sessions.

    Sessions with an open holding are followed until their expiry; gap-regenerated contracts
    are included, and the NIFTY 09:15-09:30 window is already collected for every day."""
    jobs = set()
    for row in db.execute(
        "SELECT session_date, plan_json FROM buy_sessions WHERE session_date BETWEEN ? AND ?",
        (cutoff.isoformat(), today.isoformat()),
    ).fetchall():
        plan = json.loads(row["plan_json"])
        day = date.fromisoformat(row["session_date"])
        # Each traded leg is followed until it closed (or, while open, until today/expiry),
        # so holdings, reports and backtests of multi-day trades read only saved candles.
        entries = {
            entry["option_type"]: entry for entry in db.execute(
                "SELECT option_type, outcome, exit_time, expiry FROM buy_entries WHERE session_date = ?",
                (row["session_date"],),
            )
        }
        effective = effective_plan(plan, gap_rows(db, row["session_date"]))
        for record in _records(effective):
            entry = entries.get(record["option_type"])
            last = day
            if entry is not None:
                expiry = date.fromisoformat(str(entry["expiry"] or record["expiry"]))
                if entry["outcome"] == "open":
                    last = min(today, expiry)
                elif entry["exit_time"]:
                    last = min(today, expiry, date.fromisoformat(str(entry["exit_time"])[:10]))
            for offset in range((last - day).days + 1):
                current_day = day + timedelta(days=offset)
                if core._calendar_status(db, current_day)["is_trading_day"]:
                    jobs.add(("NSE_FNO", "OPTIDX", record["security_id"], current_day))
    return jobs


def scheduler_tick(path: Path = None, current: datetime | None = None) -> None:
    """Generates (and optionally saves) the buying session that is due."""
    path = path or core.DB_PATH
    current = _now(current)
    with core.connect_db(path) as db:
        settings = read_settings(db)
        trade_date = core._scheduled_session_dates(
            current, _holidays(db), core._parse_session_cutoff(settings["session_cutoff_time"])
        )[0]
        saved = db.execute(
            "SELECT 1 FROM buy_sessions WHERE session_date = ?", (trade_date.isoformat(),)
        ).fetchone()
        if saved or not settings["auto_generate_session"]:
            return
        try:
            credentials = core._ensure_dhan_credentials(db, current)
        except core.RequestError:
            credentials = None
    session_date = trade_date.isoformat()
    if get_preview(path, session_date) is None:
        if not core._dhan_token_is_valid(credentials, current):
            return
        key = _key(path, session_date)
        with PREVIEW_LOCK:
            attempted = LAST_ATTEMPT.get(key)
            if attempted and (current - attempted).total_seconds() < RETRY_SECONDS:
                return
            LAST_ATTEMPT[key] = current
        try:
            generate_session(path, current, trigger="automatic")
        except Exception as exc:
            with PREVIEW_LOCK:
                LAST_ERROR[key] = core.waiting_for_data_message(exc, session_date)
                if core.is_dhan_no_data(exc):
                    # Data not published yet: check again in a few minutes, not every minute.
                    LAST_ATTEMPT[key] = current + timedelta(
                        seconds=core.SESSION_WAIT_FOR_DATA_MINUTES * 60 - RETRY_SECONDS
                    )
            core._console_log(f"Automatic buying session preview failed: {exc}")
            return
        with PREVIEW_LOCK:
            LAST_ERROR.pop(key, None)
    if settings["auto_save_session"] and get_preview(path, session_date) is not None:
        save_session(path, session_date, trigger="automatic")


def gap_tick(path: Path = None, now: datetime | None = None) -> None:
    """Runs today's 09:15-09:30 gap check as soon as it is due, without waiting for the minute tick."""
    path = path or core.DB_PATH
    current = _now(now)
    with core.connect_db(path) as db:
        row = db.execute(
            "SELECT plan_json FROM buy_sessions WHERE session_date = ?", (current.date().isoformat(),)
        ).fetchone()
        trading = core._calendar_status(db, current.date())["is_trading_day"]
    if row is None or not trading or not _market_open(current):
        return
    ensure_gap_scenarios(path, _api(path), json.loads(row["plan_json"]), current)


def scheduler(stop_event: threading.Event) -> None:
    last_logged = ""
    next_market_tick = 0.0
    while not stop_event.is_set():
        if core.strategy_enabled("buy") and core._background_license_active():
            try:
                scheduler_tick()
                last_logged = ""
            except Exception as exc:  # a missed run must be retried, never end this loop
                message = f"Automatic buying session creation failed: {exc}"
                if message != last_logged:
                    last_logged = message
                    core._console_log(message)
            try:
                gap_tick()
            except Exception as exc:
                core._console_log(f"Buying gap check: {exc}")
            if time.monotonic() >= next_market_tick:
                next_market_tick = time.monotonic() + 60
                try:
                    market_tick()
                except Exception as exc:
                    core._console_log(f"Saving buying entries: {exc}")
        stop_event.wait(30)


# ───────────────────────────── HTTP routing ─────────────────────────────


def _first(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    return values[0] if values else None


def route(method: str, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> dict[str, Any] | None:
    """Returns {"json": ...} or {"download": (bytes, type, name)}, or None for an unknown route."""
    db_path = core.DB_PATH
    if method == "GET":
        if path == "/api/buying/dashboard":
            value = _first(query, "date")
            with core.connect_db(db_path) as db:
                return {"json": dashboard(db, db_path, core._parse_iso_date(value, "Date") if value else None)}
        if path == "/api/buying/settings":
            with core.connect_db(db_path) as db:
                return {"json": read_settings(db)}
        if path == "/api/buying/chain":
            value = _first(query, "date")
            selected = core._parse_iso_date(value, "Date") if value else _now().date()
            return {"json": chain_payload(db_path, selected, _first(query, "live") == "1")}
        if path == "/api/buying/live":
            value = _first(query, "date")
            return {"json": live_payload(db_path, core._parse_iso_date(value, "Date") if value else None)}
        if path == "/api/buying/holdings":
            return {"json": holdings_payload(db_path)}
        if path == "/api/buying/report":
            with core.connect_db(db_path) as db:
                return {"json": report_payload(db, _first(query, "from"), _first(query, "to"))}
        if path == "/api/buying/report/export":
            file_format = _first(query, "format")
            if file_format not in ("xlsx", "pdf"):
                raise core.RequestError("Choose xlsx or pdf as the export format.")
            with core.connect_db(db_path) as db:
                return {"download": report_export(
                    db, _first(query, "from") or None, _first(query, "to") or None,
                    _first(query, "outcome") or "all", file_format,
                )}
        if path == "/api/buying/backtest":
            run_id = _first(query, "run_id")
            with core.connect_db(db_path) as db:
                if not run_id:
                    return {"json": backtest_availability(db)}
                result = backtest_payload(db, run_id)
            if result is None:
                raise core.RequestError("Backtest run not found.")
            return {"json": result}
        if path == "/api/buying/events":
            with core.connect_db(db_path) as db:
                rows = [dict(row) for row in db.execute(
                    "SELECT event_id, action, session_date, outcome, trigger, message, created_at "
                    "FROM buy_events WHERE action != 'gap_check' ORDER BY event_id DESC LIMIT 100")]
                gap = [
                    {
                        "session_date": row["session_date"], "option_type": row["option_type"],
                        "status": row["status"], "updated_at": row["updated_at"],
                        "message": json.loads(row["result_json"]).get("message", "") or row["error_message"],
                    }
                    for row in db.execute(
                        "SELECT session_date, option_type, status, result_json, error_message, updated_at "
                        "FROM buy_gap_scenarios WHERE status != 'pending' "
                        "ORDER BY session_date DESC, option_type LIMIT 100")
                ]
            return {"json": {"events": rows, "gap_history": gap}}
    elif method == "POST":
        if path == "/api/buying/session/generate":
            return {"json": generate_session(db_path)}
        if path == "/api/buying/session/save":
            return {"json": save_session(db_path, body.get("session_date"))}
        if path == "/api/buying/settings":
            with core.connect_db(db_path) as db:
                return {"json": update_settings(db, body)}
        if path == "/api/buying/backtest":
            return {"json": start_backtest(db_path, body), "status": 202}
        if path == "/api/buying/report/sync":
            return {"json": sync_entries(db_path)}
    elif method == "DELETE":
        prefix = "/api/buying/sessions/"
        if path.startswith(prefix):
            return {"json": delete_session(db_path, core._parse_iso_date(path[len(prefix):], "Session date").isoformat())}
    return None
