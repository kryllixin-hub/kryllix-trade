"""Silver MCX 3-Day Breakout: the commodity-futures strategy from req/Silver MCX.xlsx.

Like buying.py, this module shares Dhan access, alerts and the license with app.py. app.py
calls `bind(<its own module>)` once, so everything it needs is reached through `core` and
the module never imports app.py (which may be running as __main__).

Rules (see the workbook):
  1. Instruments: SILVER (30 kg lot), SILVERM (Silver Mini, 5 kg) and SILVERMIC (Silver
     Micro, 1 kg) futures on MCX.
  2. Contract: the current (near) contract, rolled to the next contract once 6 or fewer
     MCX trading days remain until its expiry. Expiry dates are read from Dhan's
     instrument master; when it cannot be reached, the MCX expiry rule is used instead
     (SILVER: the 5th of the contract month, SILVERM / SILVERMIC: the last day of the
     month, each moved back to the previous MCX trading day).
  3. 3DHH / 3DLL: the highest high and lowest low of that contract over the last three
     completed MCX sessions.
  4. BUY:  entry = 3DHH x (1 + 0.12%), target = entry x (1 + 2%), MSL = entry x (1 - 2%),
           TSL = 3DLL x (1 - 0.12%), stop loss = max(MSL, TSL).
     SELL: entry = 3DLL x (1 - 0.12%), target = entry x (1 - 2%), MSL = entry x (1 + 2%),
           TSL = 3DHH x (1 + 0.12%), stop loss = min(MSL, TSL).
     An entry still open at the MCX close stays a holding. Every day its TSL is worked out
     again from the last three completed sessions of its own contract (BUY 3DLL x (1 - 0.12%),
     SELL 3DHH x (1 + 0.12%)) and its stop loss only ever tightens, like option selling.
  5. Sessions are created between 00:00 and 08:00 IST (after the previous MCX session has
     closed) and entries are taken from 09:01.

MCX has a morning session (09:00-17:00) and an evening session (17:00 to 23:30 IST while
the USA observes daylight saving time, 23:55 otherwise), and a holiday can close either or
both. MCX_HOLIDAYS is MCX's own calendar; for the years it covers, the NSE holidays in the
app's shared list do not apply. Dates added by hand under Settings & data → Holidays still
close the whole day, and a year without an MCX calendar follows the shared list.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from typing import Any

core: Any = None


def bind(module: Any) -> None:
    global core
    core = module


STRATEGY_ID = "silver-mcx-three-day-breakout"
STRATEGY_NAME = "Silver MCX 3-Day Breakout"
SEGMENT = "MCX_COMM"
INSTRUMENT = "FUTCOM"
SIDES = ("BUY", "SELL")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")

# From the workbook. The lot size is in kilograms; prices are quoted per kilogram, so one
# lot's P&L is the points moved times the lot size.
INSTRUMENTS: dict[str, dict[str, Any]] = {
    "SILVER": {"description": "Silver", "lot_size": 30, "months": (3, 5, 7, 9, 12), "expiry_rule": "fifth"},
    "SILVERM": {"description": "Silver Mini", "lot_size": 5, "months": (2, 4, 6, 8, 11), "expiry_rule": "month_end"},
    "SILVERMIC": {"description": "Silver Micro", "lot_size": 1, "months": (2, 4, 6, 8, 11), "expiry_rule": "month_end"},
}
SYMBOLS = tuple(INSTRUMENTS)

# Fixed by the workbook; shown on Strategy rules but cannot be edited.
RULES: dict[str, float] = {
    "entry_buffer_pct": 0.12,
    "target_pct": 2,
    "msl_pct": 2,
    "tsl_buffer_pct": 0.12,
    "lookback_sessions": 3,
    "rollover_trading_days": 6,
}

MCX_OPEN = datetime_time(9, 0)
MCX_CLOSE_SUMMER = datetime_time(23, 30)  # while the USA observes daylight saving time
MCX_CLOSE_WINTER = datetime_time(23, 55)
MCX_EVENING_OPEN = datetime_time(17, 0)  # also when the morning session ends

# https://www.mcxindia.com/market-operations/trading-surveillance/trading-holidays
# (read on 2026-12-28). "closed": both sessions; "morning" / "evening": only that one trades.
MCX_HOLIDAYS: dict[str, tuple[str, str]] = {
    "2026-01-01": ("New Year Day", "morning"),
    "2026-01-26": ("Republic Day", "closed"),
    "2026-03-03": ("Holi", "evening"),
    "2026-03-26": ("Shri Ram Navmi", "evening"),
    "2026-03-31": ("Shri Mahavir Jayanti", "evening"),
    "2026-04-03": ("Good Friday", "closed"),
    "2026-04-14": ("Dr. Baba Saheb Ambedkar Jayanti", "evening"),
    "2026-05-01": ("Maharashtra Day", "evening"),
    "2026-05-28": ("Bakri Id", "evening"),
    "2026-06-26": ("Moharram", "evening"),
    "2026-09-14": ("Ganesh Chaturthi", "evening"),
    "2026-10-02": ("Mahatma Gandhi Jayanti", "closed"),
    "2026-10-20": ("Dassera", "evening"),
    "2026-11-10": ("Diwali-Balipratipada", "evening"),
    "2026-11-24": ("Guru Nanak Jayanti", "evening"),
    "2026-12-25": ("Christmas", "closed"),
}
DEFAULT_ENTRY_START = "09:01"
DEFAULT_WINDOW_START = "00:00"
DEFAULT_WINDOW_END = "08:00"

CONTRACT_SYNC_INTERVAL = timedelta(hours=24)
MAX_BACKTEST_DAYS = 60
STALE_DATA_GRACE = timedelta(hours=8)
MAX_ORDER_LOTS = 100
DEFAULT_SIDE_LOTS = {side: {"lots": 1, "target_and_stop": 1, "stop_only": 0} for side in ("BUY", "SELL")}
OUTCOME_BY_REASON = {"Target": "target", "Stop loss": "stop_loss", "Session close": "session_close",
                     "Expired": "session_close"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS silver_sessions (
    session_date TEXT PRIMARY KEY,
    data_as_of TEXT NOT NULL,
    created_at TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    finalized INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS silver_entries (
    session_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    contract TEXT NOT NULL,
    security_id TEXT NOT NULL,
    expiry TEXT NOT NULL,
    lot_size INTEGER NOT NULL,
    entry_level REAL NOT NULL,
    target REAL NOT NULL,
    stop REAL NOT NULL,
    main_stop REAL NOT NULL,
    trailing_stop REAL NOT NULL,
    entry_time TEXT NOT NULL,
    entry_price REAL NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('open', 'target', 'stop_loss', 'session_close')),
    exit_time TEXT,
    exit_price REAL,
    last_price REAL,
    pnl_points REAL NOT NULL,
    pnl REAL NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_date, symbol, side)
);
CREATE TABLE IF NOT EXISTS silver_contracts (
    security_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    label TEXT NOT NULL,
    trading_symbol TEXT NOT NULL DEFAULT '',
    expiry TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS silver_backtest_runs (
    run_id TEXT PRIMARY KEY,
    from_date TEXT NOT NULL,
    to_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS silver_events (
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
    core._run_script(db, SCHEMA)  # stays inside initialize_db's single transaction
    for key, value in (
        ("entry_start_time", DEFAULT_ENTRY_START),
        ("session_window_start", DEFAULT_WINDOW_START),
        ("session_window_end", DEFAULT_WINDOW_END),
        ("contracts_last_sync_at", ""),
    ):
        db.execute(
            "INSERT OR IGNORE INTO strategy_settings (strategy_id, key, value) VALUES (?, ?, ?)",
            (STRATEGY_ID, key, json.dumps(value)),
        )
    columns = {row[1] for row in db.execute("PRAGMA table_info(silver_entries)")}
    for name, definition in (("lots", "INTEGER NOT NULL DEFAULT 1"),
                             ("stop_only_lots", "INTEGER NOT NULL DEFAULT 0"),
                             ("legs_json", "TEXT NOT NULL DEFAULT '{}'"),
                             # The daily TSL of a holding; `stop` and `trailing_stop` keep the planned levels.
                             ("active_stop", "REAL"), ("daily_tsl", "REAL"), ("tsl_as_of", "TEXT")):
        if name not in columns:
            db.execute(f"ALTER TABLE silver_entries ADD COLUMN {name} {definition}")


# ───────────────────────────── Settings ─────────────────────────────

_HHMM = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def _parse_hhmm(value: Any, message: str, earliest: datetime_time, latest: datetime_time) -> datetime_time:
    if not isinstance(value, str) or not _HHMM.fullmatch(value):
        raise core.RequestError(message)
    chosen = datetime_time.fromisoformat(value)
    if not earliest <= chosen <= latest:
        raise core.RequestError(message)
    return chosen


def parse_entry_start(value: Any) -> datetime_time:
    return _parse_hhmm(value, "Choose an entry start time between 09:00 and 23:29.",
                       datetime_time(9, 0), datetime_time(23, 29))


def parse_window_time(value: Any) -> datetime_time:
    return _parse_hhmm(value, "Choose session creation times between 00:00 and 09:00.",
                       datetime_time(0, 0), datetime_time(9, 0))


def _default_order_lots() -> dict[str, dict[str, dict[str, int]]]:
    return {symbol: json.loads(json.dumps(DEFAULT_SIDE_LOTS)) for symbol in SYMBOLS}


DEFAULT_ORDER_LOTS = _default_order_lots()


def _parse_side_lots(symbol: str, value: Any) -> dict[str, dict[str, int]]:
    if not isinstance(value, dict) or set(value) - set(SIDES):
        raise core.RequestError(f"{symbol}: send the lot settings for BUY and SELL.")
    result = {}
    for side in SIDES:
        plan = value.get(side, DEFAULT_SIDE_LOTS[side])
        if not isinstance(plan, dict):
            raise core.RequestError(f"{symbol} {side}: send the lot settings.")
        numbers = {}
        for key in ("lots", "target_and_stop", "stop_only"):
            number = plan.get(key)
            if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= MAX_ORDER_LOTS:
                raise core.RequestError(f"{symbol} {side}: lot counts must be whole numbers from 0 to {MAX_ORDER_LOTS}.")
            numbers[key] = number
        if numbers["lots"] < 1:
            raise core.RequestError(f"{symbol} {side}: order at least 1 lot.")
        if numbers["target_and_stop"] + numbers["stop_only"] != numbers["lots"]:
            raise core.RequestError(
                f"{symbol} {side}: lots with target and stop loss ({numbers['target_and_stop']}) plus lots with only "
                f"a stop loss ({numbers['stop_only']}) must equal the lots ordered ({numbers['lots']}).")
        result[side] = numbers
    return result


def parse_order_lots(value: Any, base: dict[str, Any] | None = None) -> dict[str, dict[str, dict[str, int]]]:
    """Lot plans per instrument (SILVER, SILVERM, SILVERMIC), each with BUY and SELL: lots ordered,
    of which some carry a target and stop loss and the rest carry only a stop loss (they run
    until the stop loss or the MCX close). Instruments left out keep `base` (or the default).
    An older single BUY / SELL plan applies to every instrument."""
    if isinstance(value, dict) and value and set(value) <= set(SIDES):
        value = {symbol: value for symbol in SYMBOLS}
    if not isinstance(value, dict) or set(value) - set(SYMBOLS):
        raise core.RequestError("Send the lot settings for SILVER, SILVERM and SILVERMIC.")
    result = json.loads(json.dumps(base)) if base else _default_order_lots()
    for symbol, plan in value.items():
        result[symbol] = _parse_side_lots(symbol, plan)
    return result


def _stored(db: sqlite3.Connection) -> dict[str, Any]:
    return {
        row["key"]: json.loads(row["value"])
        for row in db.execute(
            "SELECT key, value FROM strategy_settings WHERE strategy_id = ?", (STRATEGY_ID,)
        )
    }


def read_settings(db: sqlite3.Connection) -> dict[str, Any]:
    stored = _stored(db)

    def safe(parser: Any, key: str, default: str) -> str:
        try:
            return parser(stored.get(key, default)).strftime("%H:%M")
        except core.RequestError:
            return default

    window_start = safe(parse_window_time, "session_window_start", DEFAULT_WINDOW_START)
    window_end = safe(parse_window_time, "session_window_end", DEFAULT_WINDOW_END)
    if window_start >= window_end:
        window_start, window_end = DEFAULT_WINDOW_START, DEFAULT_WINDOW_END
    try:
        order_lots = parse_order_lots(stored.get("order_lots", DEFAULT_ORDER_LOTS))
    except core.RequestError:
        order_lots = _default_order_lots()
    symbols = stored.get("symbols")
    if not isinstance(symbols, list) or not symbols or any(item not in INSTRUMENTS for item in symbols):
        symbols = list(SYMBOLS)
    return {
        "entry_start_time": safe(parse_entry_start, "entry_start_time", DEFAULT_ENTRY_START),
        "session_window_start": window_start,
        "session_window_end": window_end,
        "auto_generate_session": stored.get("auto_generate_session", True) is not False,
        "auto_save_session": stored.get("auto_save_session", False) is True,
        "symbols": [symbol for symbol in SYMBOLS if symbol in symbols],
        "order_lots": order_lots,
        "contracts_last_sync_at": stored.get("contracts_last_sync_at", "") or "",
        "instruments": {
            symbol: {"description": spec["description"], "lot_size": spec["lot_size"],
                     "months": [MONTHS[month - 1] for month in spec["months"]],
                     "expiry_rule": spec["expiry_rule"]}
            for symbol, spec in INSTRUMENTS.items()
        },
        **RULES,
    }


def _write_setting(db: sqlite3.Connection, key: str, value: Any) -> None:
    db.execute(
        """
        INSERT INTO strategy_settings (strategy_id, key, value) VALUES (?, ?, ?)
        ON CONFLICT(strategy_id, key) DO UPDATE SET value = excluded.value
        """,
        (STRATEGY_ID, key, json.dumps(value)),
    )


def update_settings(db: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    if any(key in payload for key in (*RULES, "instruments")):
        raise core.RequestError("The calculation rules come from the workbook and cannot be changed.")
    current = read_settings(db)
    updates: dict[str, Any] = {}
    if "entry_start_time" in payload:
        updates["entry_start_time"] = parse_entry_start(payload["entry_start_time"]).strftime("%H:%M")
    for key in ("session_window_start", "session_window_end"):
        if key in payload:
            updates[key] = parse_window_time(payload[key]).strftime("%H:%M")
    if updates.get("session_window_start", current["session_window_start"]) >= updates.get(
        "session_window_end", current["session_window_end"]
    ):
        raise core.RequestError("The session creation window must start before it ends.")
    for key in ("auto_generate_session", "auto_save_session"):
        if key in payload:
            if not isinstance(payload[key], bool):
                raise core.RequestError("Strategy switches must be on or off.")
            updates[key] = payload[key]
    if "symbols" in payload:
        symbols = payload["symbols"]
        if (
            not isinstance(symbols, list) or not symbols
            or any(not isinstance(item, str) or item not in INSTRUMENTS for item in symbols)
        ):
            raise core.RequestError("Choose at least one of SILVER, SILVERM and SILVERMIC.")
        updates["symbols"] = [symbol for symbol in SYMBOLS if symbol in symbols]
    if "order_lots" in payload:
        updates["order_lots"] = parse_order_lots(payload["order_lots"], current["order_lots"])
    if not updates:
        raise core.RequestError("Choose a strategy setting to save.")
    for key, value in updates.items():
        _write_setting(db, key, value)
    return read_settings(db)


# ───────────────────────────── MCX calendar ─────────────────────────────


def _nth_sunday(year: int, month: int, nth: int) -> date:
    first = date(year, month, 1)
    first_sunday = first + timedelta(days=(6 - first.weekday()) % 7)
    return first_sunday + timedelta(weeks=nth - 1)


def us_daylight_saving(day: date) -> bool:
    """US daylight saving time runs from the second Sunday of March to the first Sunday of
    November. MCX shortens its evening session by 25 minutes during that period."""
    return _nth_sunday(day.year, 3, 2) <= day < _nth_sunday(day.year, 11, 1)


def regular_close(day: date) -> datetime_time:
    return MCX_CLOSE_SUMMER if us_daylight_saving(day) else MCX_CLOSE_WINTER


def holiday_map(db: sqlite3.Connection) -> dict[date, dict[str, Any]]:
    """MCX's calendar, plus the app's shared list (Settings & data → Holidays) for dates added
    by hand and for years MCX_HOLIDAYS does not cover. Shared-list days close MCX all day."""
    result: dict[date, dict[str, Any]] = {
        date.fromisoformat(day): {"status": status, "description": name, "source": "MCX"}
        for day, (name, status) in MCX_HOLIDAYS.items()
    }
    covered = {day.year for day in result}
    for row in db.execute("SELECT holiday_date, description, source FROM holidays"):
        try:
            day = date.fromisoformat(row["holiday_date"])
        except ValueError:
            continue
        if day in result or (day.year in covered and row["source"] != "manual"):
            continue
        result[day] = {"status": "closed", "description": row["description"] or "", "source": row["source"]}
    return result


def mcx_calendar() -> list[dict[str, str]]:
    """MCX_HOLIDAYS by session, for Settings & data → Holiday calendar."""
    return [
        {"date": day, "description": name,
         "morning": "Open" if status == "morning" else "Closed",
         "evening": "Open" if status == "evening" else "Closed"}
        for day, (name, status) in sorted(MCX_HOLIDAYS.items())
    ]


def holiday_label(holiday: dict[str, Any]) -> str:
    name = (holiday.get("description") or "").strip() or "Holiday"
    only = {"morning": "morning session only", "evening": "evening session only"}.get(holiday["status"])
    return f"{name} · {only}" if only else name


def market_hours(day: date, holidays: dict[date, dict[str, Any]]) -> dict[str, Any] | None:
    """MCX's session on `day` ({open, close, special, note}), or None when MCX is closed."""
    holiday = holidays.get(day)
    status = holiday["status"] if holiday else ""
    if status == "closed" or day.weekday() >= 5:
        return None
    return {
        "open": MCX_EVENING_OPEN if status == "evening" else MCX_OPEN,
        "close": MCX_EVENING_OPEN if status == "morning" else regular_close(day),
        "special": bool(status),
        "note": f"Holiday: {holiday_label(holiday)}" if holiday else "",
    }


def is_trading_day(day: date, holidays: dict[date, dict[str, Any]]) -> bool:
    return market_hours(day, holidays) is not None


def closed_reason(day: date, holidays: dict[date, dict[str, Any]]) -> str:
    holiday = holidays.get(day)
    if holiday is not None and holiday["status"] == "closed":
        description = (holiday.get("description") or "").strip()
        return f"Holiday{f' ({description})' if description else ''}"
    if day.weekday() >= 5:
        return "Weekend: MCX is closed"
    return ""


def next_trading_day(start: date, holidays: dict[date, dict[str, Any]]) -> date:
    candidate = start + timedelta(days=1)
    for _ in range(30):
        if is_trading_day(candidate, holidays):
            return candidate
        candidate += timedelta(days=1)
    return candidate


def previous_trading_day(start: date, holidays: dict[date, dict[str, Any]]) -> date:
    candidate = start - timedelta(days=1)
    for _ in range(30):
        if is_trading_day(candidate, holidays):
            return candidate
        candidate -= timedelta(days=1)
    return candidate


def trading_days_until(start: date, expiry: date, holidays: dict[date, dict[str, Any]]) -> int:
    """MCX trading days after `start`, up to and including `expiry`."""
    count = 0
    day = start + timedelta(days=1)
    while day <= expiry:
        if is_trading_day(day, holidays):
            count += 1
        day += timedelta(days=1)
    return count


def session_close_at(day: date, holidays: dict[date, dict[str, Any]]) -> datetime | None:
    hours = market_hours(day, holidays)
    if hours is None:
        return None
    return datetime.combine(day, hours["close"], tzinfo=core.IST)


def active_session_date(now: datetime, holidays: dict[date, dict[str, Any]]) -> date:
    """Today while today's MCX session has not closed, otherwise the next trading day."""
    today = now.date()
    hours = market_hours(today, holidays)
    if hours is not None and now.time() < hours["close"]:
        return today
    return next_trading_day(today, holidays)


def market_status(now: datetime, holidays: dict[date, dict[str, Any]]) -> dict[str, Any]:
    today = now.date()
    hours = market_hours(today, holidays)
    is_open = hours is not None and hours["open"] <= now.time() < hours["close"]
    upcoming = next_trading_day(today, holidays)
    upcoming_hours = market_hours(upcoming, holidays) or {}
    return {
        "date": today.isoformat(),
        "is_trading_day": hours is not None,
        "is_open": is_open,
        "open": hours["open"].strftime("%H:%M") if hours else None,
        "close": hours["close"].strftime("%H:%M") if hours else None,
        "special": bool(hours and hours["special"]),
        "note": (hours or {}).get("note") or closed_reason(today, holidays),
        "us_dst": us_daylight_saving(today),
        "next_trading_day": upcoming.isoformat(),
        "next_open": upcoming_hours.get("open").strftime("%H:%M") if upcoming_hours.get("open") else None,
        "next_close": upcoming_hours.get("close").strftime("%H:%M") if upcoming_hours.get("close") else None,
    }


# ───────────────────────────── Contracts and expiry ─────────────────────────────


def _last_trading_day_on_or_before(day: date, holidays: dict[date, dict[str, Any]]) -> date:
    for _ in range(31):
        if is_trading_day(day, holidays):
            return day
        day -= timedelta(days=1)
    return day


def nominal_expiry(symbol: str, year: int, month: int, holidays: dict[date, dict[str, Any]]) -> date:
    """The MCX expiry rule: SILVER expires on the 5th of the contract month and SILVERM /
    SILVERMIC on the last day of it, each moved back to the previous MCX trading day."""
    if INSTRUMENTS[symbol]["expiry_rule"] == "fifth":
        target = date(year, month, 5)
    else:
        target = (date(year + (month == 12), month % 12 + 1, 1)) - timedelta(days=1)
    return _last_trading_day_on_or_before(target, holidays)


def contract_label(symbol: str, expiry: date) -> str:
    return f"{symbol} {MONTHS[expiry.month - 1]} FUT"


def nominal_contracts(symbol: str, start: date, holidays: dict[date, dict[str, Any]],
                      count: int = 4) -> list[dict[str, Any]]:
    """Contracts by the exchange rule, for when Dhan's instrument master is not available."""
    result = []
    year, month = start.year, start.month
    for _ in range(24):
        if month in INSTRUMENTS[symbol]["months"]:
            expiry = nominal_expiry(symbol, year, month, holidays)
            if expiry >= start:
                result.append({"symbol": symbol, "label": contract_label(symbol, expiry),
                               "expiry": expiry.isoformat(), "security_id": None, "source": "rule"})
                if len(result) == count:
                    break
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return result


def parse_instrument_master(text: str) -> list[dict[str, Any]]:
    """Silver futures rows of Dhan's instrument master: security ID, label and expiry."""
    found = []
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("SEM_EXM_EXCH_ID") != "MCX" or row.get("SEM_INSTRUMENT_NAME") != INSTRUMENT:
            continue
        symbol = (row.get("SM_SYMBOL_NAME") or "").strip().upper()
        if symbol not in INSTRUMENTS:
            continue
        security_id = (row.get("SEM_SMST_SECURITY_ID") or "").strip()
        try:
            expiry = date.fromisoformat((row.get("SEM_EXPIRY_DATE") or "")[:10])
        except ValueError:
            continue
        if not security_id.isdigit():
            continue
        found.append({
            "symbol": symbol, "security_id": security_id, "expiry": expiry.isoformat(),
            "label": (row.get("SEM_CUSTOM_SYMBOL") or contract_label(symbol, expiry)).strip(),
            "trading_symbol": (row.get("SEM_TRADING_SYMBOL") or "").strip(),
        })
    return found


def fetch_instrument_master() -> str:
    request = urllib.request.Request(
        core.DHAN_INSTRUMENT_MASTER_URL,
        headers={"Accept": "text/csv", "User-Agent": "KryllixTrade/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            content = response.read(core.MAX_INSTRUMENT_MASTER_BYTES + 1)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise core.DhanApiError("Could not retrieve Dhan's instrument master for MCX contracts.") from exc
    if len(content) > core.MAX_INSTRUMENT_MASTER_BYTES:
        raise core.DhanApiError("Dhan's instrument master exceeded the supported file size.")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise core.DhanApiError("Dhan's instrument master could not be read.") from exc


def sync_contracts(path: Path, *, trigger: str = "manual") -> dict[str, Any]:
    """Reads every live silver futures contract and its expiry date from Dhan's instrument
    master. Contracts are kept after they expire, so past sessions and backtests can still
    find their security IDs."""
    try:
        rows = parse_instrument_master(fetch_instrument_master())
    except (core.DhanApiError, csv.Error) as exc:
        record_event(path, "contract_sync", "failed", str(exc), trigger=trigger)
        raise core.DhanApiError(str(exc)) from exc
    if not rows:
        message = "Dhan's instrument master listed no SILVER, SILVERM or SILVERMIC futures."
        record_event(path, "contract_sync", "failed", message, trigger=trigger)
        raise core.DhanApiError(message)
    stamp = _now().isoformat(timespec="seconds")
    with core.connect_db(path) as db:
        db.executemany(
            """INSERT INTO silver_contracts (security_id, symbol, label, trading_symbol, expiry, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(security_id) DO UPDATE SET
               symbol = excluded.symbol, label = excluded.label, trading_symbol = excluded.trading_symbol,
               expiry = excluded.expiry, fetched_at = excluded.fetched_at""",
            [(row["security_id"], row["symbol"], row["label"], row["trading_symbol"], row["expiry"], stamp)
             for row in rows],
        )
        _write_setting(db, "contracts_last_sync_at", stamp)
    record_event(path, "contract_sync", "done",
                 f"Loaded {len(rows)} silver futures contracts and their expiry dates from Dhan.", trigger=trigger)
    return {"ok": True, "count": len(rows), "synced_at": stamp}


def known_contracts(db: sqlite3.Connection, symbol: str) -> list[dict[str, Any]]:
    return [
        {"symbol": row["symbol"], "label": row["label"], "expiry": row["expiry"],
         "security_id": row["security_id"], "source": "dhan"}
        for row in db.execute(
            "SELECT * FROM silver_contracts WHERE symbol = ? ORDER BY expiry", (symbol,)
        )
    ]


def contract_list(known: list[dict[str, Any]], symbol: str, start: date,
                  holidays: dict[date, dict[str, Any]]) -> list[dict[str, Any]]:
    """Contracts expiring on or after `start`: Dhan's where known, filled in by the exchange
    rule for a contract month Dhan's list does not cover (so a missing contract is reported
    instead of silently trading a later one)."""
    by_month = {(item["expiry"][:7]): item for item in known if item["expiry"] >= start.isoformat()}
    merged = dict(by_month)
    for item in nominal_contracts(symbol, start, holidays):
        merged.setdefault(item["expiry"][:7], item)
    upcoming = sorted(merged.values(), key=lambda item: item["expiry"])
    if by_month:
        # Rule-based months beyond Dhan's furthest listed contract are not needed.
        furthest = max(by_month)
        upcoming = [item for item in upcoming if item["expiry"][:7] <= furthest or item["source"] == "dhan"]
    return upcoming


def choose_contract(contracts: list[dict[str, Any]], session_day: date,
                    holidays: dict[date, dict[str, Any]], roll_days: int | None = None) -> dict[str, Any]:
    """Rule 2: the current contract, or the next one once `roll_days` or fewer MCX trading
    days remain until the current contract expires."""
    roll_days = RULES["rollover_trading_days"] if roll_days is None else roll_days
    upcoming = [item for item in contracts if item["expiry"] >= session_day.isoformat()]
    if not upcoming:
        raise core.RequestError("No silver futures contract is listed for this session.")
    current = upcoming[0]
    following = upcoming[1] if len(upcoming) > 1 else None
    expiry = date.fromisoformat(current["expiry"])
    days_left = trading_days_until(session_day, expiry, holidays)
    rolled = days_left <= roll_days
    chosen = following if rolled else current
    if chosen is None:
        raise core.RequestError(f"{current['label']} expires within {roll_days} trading days and "
                                "the next contract is not listed yet.")
    return {
        "current": current, "next": following, "chosen": chosen, "rolled": rolled,
        "trading_days_left": days_left, "calendar_days_left": (expiry - session_day).days,
    }


# ───────────────────────────── Pure strategy rules ─────────────────────────────


def three_day_range(bars: dict[date, dict[str, float]], session_day: date,
                    sessions: int | None = None) -> dict[str, Any] | None:
    """Rule 3: highest high / lowest low over the last completed sessions before the session."""
    sessions = int(RULES["lookback_sessions"]) if sessions is None else sessions
    days = sorted(day for day in bars if day < session_day)[-sessions:]
    if len(days) < sessions:
        return None
    return {
        "high": max(bars[day]["high"] for day in days),
        "low": min(bars[day]["low"] for day in days),
        "bars": [{"date": day.isoformat(), "high": bars[day]["high"], "low": bars[day]["low"]} for day in days],
    }


def compute_levels(high_3d: float, low_3d: float, rules: dict[str, float] | None = None) -> dict[str, dict[str, float]]:
    """Rule 4, exactly as the workbook's formulas."""
    rules = rules or RULES
    buffer = rules["entry_buffer_pct"] / 100
    tsl_buffer = rules["tsl_buffer_pct"] / 100
    target = rules["target_pct"] / 100
    msl = rules["msl_pct"] / 100
    buy_entry = high_3d * (1 + buffer)
    sell_entry = low_3d * (1 - buffer)
    buy = {
        "entry": buy_entry,
        "target": buy_entry * (1 + target),
        "main_stop": buy_entry * (1 - msl),
        "trailing_stop": low_3d * (1 - tsl_buffer),
    }
    buy["stop_loss"] = max(buy["main_stop"], buy["trailing_stop"])
    sell = {
        "entry": sell_entry,
        "target": sell_entry * (1 - target),
        "main_stop": sell_entry * (1 + msl),
        "trailing_stop": high_3d * (1 + tsl_buffer),
    }
    sell["stop_loss"] = min(sell["main_stop"], sell["trailing_stop"])
    return {side: {key: round(value, 2) for key, value in levels.items()}
            for side, levels in (("BUY", buy), ("SELL", sell))}


def _candle_moment(candle: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(candle["time"])


def _leg_exit(candles: list[dict[str, Any]], buying: bool, stop: float,
              target: float | None) -> tuple[str, float, str] | None:
    """The first candle that reaches the stop loss (or the target, when the leg has one).
    The stop is assumed first when one candle reaches both."""
    for candle in candles:
        hit_stop = candle["low"] <= stop if buying else candle["high"] >= stop
        hit_target = target is not None and (candle["high"] >= target if buying else candle["low"] <= target)
        if hit_stop:
            return candle["time"], stop, "Stop loss"
        if hit_target:
            return candle["time"], target, "Target"
    return None


def simulate_side(
    candles: list[dict[str, Any]], side: str, levels: dict[str, float], *,
    entry_start: datetime_time, lot_size: int, session_over: bool,
    lots: dict[str, int] | None = None, carry: bool = False,
) -> dict[str, Any]:
    """One entry per side per session, filled at the planned levels with no slippage.

    BUY fills when price crosses up through the entry (a candle that opens below it and
    trades at or above it, or trades through it after a close below it); SELL mirrors this.
    A market that opens beyond the entry has not crossed it, so it waits for a retest.

    The entry is split into two legs (Strategy rules → Lots): the target-and-stop lots exit
    at the first later candle that reaches the target or the stop loss; the stop-only lots
    exit only at the stop loss. Open legs are closed at the session's last close once the
    session is over (the backtest), unless `carry` keeps them open as a holding for
    follow_holding(). The headline exit is the target-and-stop leg's,
    or the stop-only leg's when every lot is stop-only."""
    buying = side == "BUY"
    entry, target, stop = levels["entry"], levels["target"], levels["stop_loss"]
    plan = lots or DEFAULT_SIDE_LOTS[side]
    leg_lots = {"target_and_stop": plan["target_and_stop"], "stop_only": plan["stop_only"]}
    total_lots = sum(leg_lots.values())
    result: dict[str, Any] = {
        "side": side, "status": "waiting", "entry_level": entry, "target": target, "stop": stop,
        "main_stop": levels["main_stop"], "trailing_stop": levels["trailing_stop"],
        "entry_time": None, "entry_price": None, "exit_time": None, "exit_price": None,
        "exit_reason": None, "last_price": None, "pnl_points": 0.0, "pnl": 0.0, "lot_size": lot_size,
        "lots": total_lots, "stop_only_lots": leg_lots["stop_only"],
        "legs": {name: {"lots": count, "status": "waiting", "exit_time": None, "exit_price": None,
                        "exit_reason": None, "pnl": 0.0}
                 for name, count in leg_lots.items() if count},
    }
    if not candles:
        result["status"] = "missing_data"
        return result
    previous_close: float | None = None
    filled_index: int | None = None
    for index, candle in enumerate(candles):
        moment = _candle_moment(candle)
        if moment.time() >= entry_start:
            reference = previous_close if previous_close is not None else candle["open"]
            crossed = (
                candle["high"] >= entry and (candle["open"] < entry or reference < entry)
                if buying else
                candle["low"] <= entry and (candle["open"] > entry or reference > entry)
            )
            if crossed:
                filled_index = index
                result.update(status="open", entry_time=candle["time"], entry_price=entry)
                break
        previous_close = candle["close"]
    if filled_index is None:
        result["last_price"] = candles[-1]["close"]
        if session_over:
            result["status"] = "no_entry"
        return result
    after = candles[filled_index + 1:]
    last = candles[-1]["close"]
    for name, leg in result["legs"].items():
        hit = _leg_exit(after, buying, stop, target if name == "target_and_stop" else None)
        if hit:
            leg.update(status="closed", exit_time=hit[0], exit_price=hit[1], exit_reason=hit[2])
        elif session_over and not carry:
            leg.update(status="closed", exit_time=candles[-1]["time"], exit_price=last, exit_reason="Session close")
        else:
            leg["status"] = "open"
    return _mark_trade(result, last)


def _mark_trade(result: dict[str, Any], last: float) -> dict[str, Any]:
    """P&L of every leg at its exit (or the last price), and the headline exit once all are closed."""
    buying, entry, lot_size, total_lots = result["side"] == "BUY", result["entry_price"], result["lot_size"], result["lots"]
    result["last_price"] = last
    pnl = 0.0
    for leg in result["legs"].values():
        mark = leg["exit_price"] if leg["status"] == "closed" else last
        leg["pnl"] = round(((mark - entry) if buying else (entry - mark)) * lot_size * leg["lots"], 2)
        pnl += leg["pnl"]
    if all(leg["status"] == "closed" for leg in result["legs"].values()):
        headline = result["legs"].get("target_and_stop") or result["legs"]["stop_only"]
        result.update(status="closed", exit_time=headline["exit_time"], exit_price=headline["exit_price"],
                      exit_reason=headline["exit_reason"])
    result["pnl"] = round(pnl, 2)
    result["pnl_points"] = round(pnl / (lot_size * total_lots), 2) if total_lots else 0.0
    return result


def follow_holding(
    trade: dict[str, Any], days: dict[date, list[dict[str, Any]]], bars: list[dict[str, Any]], *,
    completed_through: date, expired: bool,
) -> dict[str, Any]:
    """Carries an entry that is open after its own session, with a new TSL every day.

    Before each later session the TSL is recalculated from the last three completed sessions
    of the holding's contract: BUY 3DLL x (1 - 0.12%), SELL 3DHH x (1 + 0.12%). The stop loss
    only tightens: a looser TSL never moves it back. `bars` are the session plan's daily
    highs and lows; later days come from `days`, the contract's 1-minute candles. A day that
    opens beyond the stop loss or target exits at that open. `completed_through` is the last
    day whose session has closed, so the stop for the next session shows right after the
    close. `expired` closes what is still open at the contract's last price."""
    session_day = date.fromisoformat(trade["session_date"])
    expiry = date.fromisoformat(trade["expiry"])
    buying = trade["side"] == "BUY"
    history = {date.fromisoformat(bar["date"]): {"high": bar["high"], "low": bar["low"]} for bar in bars}
    followed = sorted(day for day, candles in days.items() if candles and session_day <= day <= expiry)
    for day in followed:
        history[day] = {"high": max(c["high"] for c in days[day]), "low": min(c["low"] for c in days[day])}

    def open_legs() -> list[tuple[str, dict[str, Any]]]:
        return [(name, leg) for name, leg in trade["legs"].items() if leg["status"] == "open"]

    def update_stop(before: date) -> None:
        window = three_day_range(history, before)
        if window is None:
            return
        buffer = RULES["tsl_buffer_pct"] / 100
        tsl = round(window["low"] * (1 - buffer) if buying else window["high"] * (1 + buffer), 2)
        trade["daily_tsl"] = tsl
        trade["tsl_as_of"] = window["bars"][-1]["date"]
        trade["active_stop"] = (max if buying else min)(trade["active_stop"], tsl)

    last = trade["last_price"]
    for day in followed:
        if day == session_day:
            continue
        if not open_legs():
            break
        update_stop(day)
        candles, stop = days[day], trade["active_stop"]
        opening = candles[0]
        for name, leg in open_legs():
            target = trade["target"] if name == "target_and_stop" else None
            if opening["open"] <= stop if buying else opening["open"] >= stop:
                hit = (opening["time"], opening["open"], "Stop loss")
            elif target is not None and (opening["open"] >= target if buying else opening["open"] <= target):
                hit = (opening["time"], opening["open"], "Target")
            else:
                hit = _leg_exit(candles, buying, stop, target)
            if hit:
                leg.update(status="closed", exit_time=hit[0], exit_price=hit[1], exit_reason=hit[2])
        last = candles[-1]["close"]
    if open_legs() and expired:
        final = days[followed[-1]][-1]
        for _name, leg in open_legs():
            leg.update(status="closed", exit_time=final["time"], exit_price=final["close"], exit_reason="Expired")
    elif open_legs() and completed_through >= session_day:
        update_stop(completed_through + timedelta(days=1))
    return _mark_trade(trade, last)


# ───────────────────────────── Helpers ─────────────────────────────


def _now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(core.IST)).astimezone(core.IST)


def record_event(path: Path, action: str, outcome: str, message: str, *, session_date: str = "",
                 trigger: str = "automatic", now: datetime | None = None) -> None:
    """History must never break the action it describes."""
    try:
        with core.connect_db(path) as db:
            db.execute(
                """INSERT INTO silver_events (action, session_date, outcome, trigger, message, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (action, session_date, outcome, trigger, message[:300], _now(now).isoformat(timespec="seconds")),
            )
            db.execute(
                "DELETE FROM silver_events WHERE event_id NOT IN "
                "(SELECT event_id FROM silver_events ORDER BY event_id DESC LIMIT 500)"
            )
    except sqlite3.Error:
        pass


class _OfflineApi:
    def post(self, *_args: Any, **_kwargs: Any) -> Any:
        raise core.DhanApiError("Authorize Dhan in Settings & data to load MCX market data.")


def _api(path: Path, *, required: bool = False) -> Any:
    current = _now()
    with core.connect_db(path) as db:
        try:
            credentials = core._ensure_dhan_credentials(db, current)
        except core.RequestError:
            credentials = None
    if credentials is None or not core._dhan_token_is_valid(credentials, current):
        if required:
            raise core.RequestError("Authorize Dhan in Settings & data to load MCX market data.")
        return _OfflineApi()
    return core.DhanApi(credentials)


def intraday_candles(api: Any, security_id: str, start: date, end: date) -> dict[date, list[dict[str, Any]]]:
    """1-minute candles of an MCX futures contract over the whole MCX day (09:00-23:55)."""
    candles: dict[date, list[dict[str, Any]]] = {}
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=80), end)
        try:
            payload = api.post("/charts/intraday", {
                "securityId": str(security_id), "exchangeSegment": SEGMENT, "instrument": INSTRUMENT,
                "interval": 1, "oi": False,
                "fromDate": f"{chunk_start.isoformat()} 00:00:00",
                "toDate": f"{(chunk_end + timedelta(days=1)).isoformat()} 00:00:00",
            })
        except core.DhanApiError as exc:
            if not core.is_dhan_no_data(exc):
                raise
            payload = {}
        fields = ("timestamp", "open", "high", "low", "close")
        arrays = [payload.get(name) or [] for name in fields]
        if len({len(values) for values in arrays}) != 1:
            raise core.DhanApiError("Dhan returned uneven MCX candle arrays.")
        for timestamp, open_price, high, low, close in zip(*arrays):
            try:
                epoch = float(timestamp)
                if epoch > 10_000_000_000:
                    epoch /= 1000
                moment = datetime.fromtimestamp(epoch, timezone.utc).astimezone(core.IST)
                values = {"open": float(open_price), "high": float(high), "low": float(low), "close": float(close)}
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                raise core.DhanApiError("Dhan returned an invalid MCX candle.") from exc
            if not all(math.isfinite(value) and value > 0 for value in values.values()):
                continue
            if not start <= moment.date() <= end:
                continue
            candles.setdefault(moment.date(), []).append({
                "timestamp": int(moment.timestamp()), "time": moment.isoformat(timespec="seconds"), **values,
            })
        chunk_start = chunk_end + timedelta(days=1)
    for rows in candles.values():
        rows.sort(key=lambda item: item["timestamp"])
    return candles


def daily_bars(api: Any, security_id: str, start: date, end: date) -> dict[date, dict[str, float]]:
    return core._dhan_daily_candles(
        api, security_id=str(security_id), segment=SEGMENT, instrument=INSTRUMENT,
        start=start, end=end, path=None,
    )


# ───────────────────────────── Session generation ─────────────────────────────

SESSION_LOCK = threading.Lock()
PREVIEW_LOCK = threading.Lock()
PREVIEWS: dict[tuple[str, str], dict[str, Any]] = {}
LAST_ATTEMPT: dict[tuple[str, str], datetime] = {}
LAST_ERROR: dict[tuple[str, str], str] = {}
# Finished days of the contracts being held, so following a holding does not reload them every minute.
CANDLE_LOCK = threading.Lock()
CANDLE_CACHE: dict[tuple[str, str], dict[date, list[dict[str, Any]]]] = {}
CANDLE_SETTLE = timedelta(minutes=15)
RETRY_SECONDS = 300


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


def build_instrument(
    symbol: str, session_day: date, holidays: dict[date, dict[str, Any]], contracts: list[dict[str, Any]],
    bars_for: Any,
) -> dict[str, Any]:
    """One instrument's plan: the chosen contract, its 3-day range and the BUY / SELL levels.
    `bars_for(security_id)` returns that contract's daily high/low by date."""
    spec = INSTRUMENTS[symbol]
    item: dict[str, Any] = {"symbol": symbol, "description": spec["description"], "lot_size": spec["lot_size"],
                            "status": "ready", "note": ""}
    try:
        choice = choose_contract(contracts, session_day, holidays)
    except core.RequestError as exc:
        item.update(status="no_contract", note=str(exc))
        return item
    chosen = choice["chosen"]
    item.update(
        contract=chosen, current=choice["current"], next=choice["next"], rolled=choice["rolled"],
        trading_days_left=choice["trading_days_left"], calendar_days_left=choice["calendar_days_left"],
    )
    if not chosen.get("security_id"):
        item.update(status="no_contract", note=(
            f"{chosen['label']} (expiry {chosen['expiry']}) is not in Dhan's instrument master, so its "
            "candles cannot be loaded. Refresh contracts from Dhan on the Contracts & expiry page."))
        return item
    bars = bars_for(chosen["security_id"])
    window = three_day_range(bars, session_day)
    if window is None:
        item.update(status="missing_data", note="Dhan has not returned three completed sessions for this contract yet.")
        return item
    item.update(high_3d=window["high"], low_3d=window["low"], bars=window["bars"],
                levels=compute_levels(window["high"], window["low"]))
    return item


def _plan(path: Path, session_day: date, current: datetime, api: Any) -> dict[str, Any]:
    with core.connect_db(path) as db:
        holidays = holiday_map(db)
        settings = read_settings(db)
        known = {symbol: known_contracts(db, symbol) for symbol in settings["symbols"]}
    hours = market_hours(session_day, holidays)
    if hours is None:
        raise core.RequestError(f"{session_day.isoformat()} is not an MCX trading day ({closed_reason(session_day, holidays)}).")
    data_as_of = previous_trading_day(session_day, holidays)
    close_previous = session_close_at(data_as_of, holidays)
    if close_previous is not None and current < close_previous:
        raise core.RequestError(
            f"The MCX session of {data_as_of.isoformat()} closes at {close_previous.strftime('%H:%M')}. "
            "Create this session after it has closed (the workbook uses 00:00-08:00).")
    cache: dict[str, dict[date, dict[str, float]]] = {}

    def bars_for(security_id: str) -> dict[date, dict[str, float]]:
        if security_id not in cache:
            bars = dict(daily_bars(api, security_id, session_day - timedelta(days=20), data_as_of))
            if data_as_of not in bars:
                # The latest finished day may not be in the daily candles yet: use its 1-minute candles.
                minute = intraday_candles(api, security_id, data_as_of, data_as_of).get(data_as_of) or []
                if minute:
                    bars[data_as_of] = {"high": max(c["high"] for c in minute), "low": min(c["low"] for c in minute)}
            cache[security_id] = {day: bar for day, bar in bars.items() if day < session_day}
        return cache[security_id]

    instruments = [
        build_instrument(symbol, session_day, holidays, contract_list(known[symbol], symbol, session_day, holidays), bars_for)
        for symbol in settings["symbols"]
    ]
    # Right after the close Dhan may not have published the last session yet: wait for it.
    # Much later, a missing day means MCX did not trade it (a closure the calendar lacks).
    waiting_for_close = close_previous is not None and current < close_previous + STALE_DATA_GRACE
    for item in instruments:
        if item["status"] != "ready" or item["bars"][-1]["date"] == data_as_of.isoformat():
            continue
        if waiting_for_close:
            item.update(status="missing_data", note=(
                f"Dhan has no candles for {data_as_of.isoformat()} yet; the 3-day range would be stale."))
            item.pop("levels", None)
        else:
            item["note"] = (f"Dhan has no candles for {data_as_of.isoformat()}; the range uses the last "
                            "three sessions Dhan returned.")
    if not any(item["status"] == "ready" for item in instruments):
        notes = "; ".join(f"{item['symbol']}: {item['note']}" for item in instruments)
        if all(item["status"] == "missing_data" for item in instruments):
            raise core.DhanDataNotReady(core.DHAN_DATA_NOT_READY_MESSAGE)
        raise core.RequestError(f"No silver setup could be prepared. {notes}")
    return {
        "strategy_id": STRATEGY_ID,
        "session_date": session_day.isoformat(),
        "weekday": WEEKDAYS[session_day.weekday()],
        "data_as_of": data_as_of.isoformat(),
        "created_at": current.isoformat(timespec="seconds"),
        "entry_start_time": settings["entry_start_time"],
        "order_lots": settings["order_lots"],
        "market_hours": {"open": hours["open"].strftime("%H:%M"), "close": hours["close"].strftime("%H:%M"),
                         "special": hours["special"], "note": hours["note"]},
        "instruments": instruments,
        "status": "preview",
    }


def generate_session(path: Path | None = None, now: datetime | None = None, *,
                     session_date: str | None = None, trigger: str = "manual") -> dict[str, Any]:
    path = path or core.DB_PATH
    current = _now(now)
    with core.connect_db(path) as db:
        holidays = holiday_map(db)
    day = core._parse_iso_date(session_date, "Session date") if session_date else active_session_date(current, holidays)
    with SESSION_LOCK:
        try:
            plan = _plan(path, day, current, _api(path, required=True))
        except Exception as exc:
            record_event(path, "generate", "failed", str(exc), session_date=day.isoformat(), trigger=trigger)
            raise
        with PREVIEW_LOCK:
            PREVIEWS[_key(path, plan["session_date"])] = plan
            LAST_ERROR.pop(_key(path, plan["session_date"]), None)
    record_event(path, "generate", "done", f"Preview created from data through {plan['data_as_of']}.",
                 session_date=plan["session_date"], trigger=trigger)
    return json.loads(json.dumps(plan))


def save_session(path: Path | None = None, session_date: str | None = None, *, trigger: str = "manual") -> dict[str, Any]:
    path = path or core.DB_PATH
    day = core._parse_iso_date(session_date, "Session date").isoformat()
    with core.connect_db(path) as db:
        if db.execute("SELECT 1 FROM silver_sessions WHERE session_date = ?", (day,)).fetchone():
            return {"session_date": day, "already_exists": True}
    plan = get_preview(path, day)
    if plan is None:
        raise core.RequestError("Generate a preview for this session before saving it.")
    plan["status"] = "complete"
    with core.connect_db(path) as db:
        db.execute(
            "INSERT OR IGNORE INTO silver_sessions (session_date, data_as_of, created_at, plan_json) VALUES (?, ?, ?, ?)",
            (day, plan["data_as_of"], _now().isoformat(timespec="seconds"), json.dumps(plan)),
        )
    with PREVIEW_LOCK:
        PREVIEWS.pop(_key(path, day), None)
    record_event(path, "save", "done", "Session saved.", session_date=day, trigger=trigger)
    return {"session_date": day, "already_exists": False}


def delete_session(path: Path, session_date: str) -> dict[str, Any]:
    with core.connect_db(path) as db:
        deleted = db.execute("DELETE FROM silver_sessions WHERE session_date = ?", (session_date,)).rowcount
        db.execute("DELETE FROM silver_entries WHERE session_date = ?", (session_date,))
    if not deleted:
        raise core.RequestError("That session is not saved.")
    return {"deleted": session_date}


def find_plan(db: sqlite3.Connection, path: Path, day: date) -> tuple[dict[str, Any] | None, str]:
    row = db.execute("SELECT plan_json FROM silver_sessions WHERE session_date = ?", (day.isoformat(),)).fetchone()
    if row is not None:
        plan = json.loads(row["plan_json"])
        plan["status"] = "complete"
        return plan, "complete"
    preview = get_preview(path, day.isoformat())
    return (preview, "preview") if preview else (None, "none")


def contracts_payload(db: sqlite3.Connection, now: datetime | None = None) -> dict[str, Any]:
    current = _now(now)
    holidays = holiday_map(db)
    settings = read_settings(db)
    session_day = active_session_date(current, holidays)
    rows = []
    for symbol in SYMBOLS:
        listed = contract_list(known_contracts(db, symbol), symbol, session_day, holidays)
        try:
            choice = choose_contract(listed, session_day, holidays)
        except core.RequestError as exc:
            choice = {"error": str(exc)}
        rows.append({
            "symbol": symbol, "description": INSTRUMENTS[symbol]["description"],
            "lot_size": INSTRUMENTS[symbol]["lot_size"], "enabled": symbol in settings["symbols"],
            "contracts": [
                {**item, "trading_days_left": trading_days_until(session_day, date.fromisoformat(item["expiry"]), holidays),
                 "calendar_days_left": (date.fromisoformat(item["expiry"]) - session_day).days}
                for item in listed
            ],
            "chosen": choice.get("chosen"), "rolled": choice.get("rolled", False),
            "trading_days_left": choice.get("trading_days_left"), "error": choice.get("error", ""),
        })
    return {"session_date": session_day.isoformat(), "instruments": rows,
            "last_sync_at": settings["contracts_last_sync_at"],
            "rollover_trading_days": RULES["rollover_trading_days"]}


def dashboard(db: sqlite3.Connection, path: Path, selected: date | None = None,
              now: datetime | None = None) -> dict[str, Any]:
    current = _now(now)
    holidays = holiday_map(db)
    day = selected or active_session_date(current, holidays)
    plan, status = find_plan(db, path, day)
    history = [
        {"session_date": row["session_date"], "data_as_of": row["data_as_of"], "created_at": row["created_at"],
         "status": "complete"}
        for row in db.execute("SELECT session_date, data_as_of, created_at FROM silver_sessions ORDER BY session_date DESC LIMIT 200")
    ]
    with PREVIEW_LOCK:
        previews = [(key[1], value) for key, value in PREVIEWS.items() if key[0] == _key(path, "")[0]]
        error = LAST_ERROR.get(_key(path, day.isoformat()), "")
    saved_dates = {row["session_date"] for row in history}
    for session_date, preview in previews:
        if session_date not in saved_dates:
            history.append({"session_date": session_date, "data_as_of": preview["data_as_of"],
                            "created_at": preview["created_at"], "status": "preview"})
    history.sort(key=lambda row: row["session_date"], reverse=True)
    upcoming = [
        {"date": key.isoformat(), "description": holiday_label(value), "source": value["source"]}
        for key, value in sorted(holidays.items()) if key >= current.date()
    ][:8]
    hours = market_hours(day, holidays)
    return {
        "as_of": day.isoformat(),
        "now": current.isoformat(timespec="seconds"),
        "session": plan,
        "session_status": status,
        "session_history": history,
        "settings": read_settings(db),
        "market": market_status(current, holidays),
        "selected_day": {
            "date": day.isoformat(), "is_trading_day": hours is not None,
            "reason": closed_reason(day, holidays),
            "open": hours["open"].strftime("%H:%M") if hours else None,
            "close": hours["close"].strftime("%H:%M") if hours else None,
            "special": bool(hours and hours["special"]),
            "note": hours["note"] if hours else "",
        },
        "upcoming_holidays": upcoming,
        "last_error": error,
        "contracts": contracts_payload(db, current),
    }


# ───────────────────────────── Evaluation, entries and alerts ─────────────────────────────


def evaluate_plan(plan: dict[str, Any], candles_by_security: dict[str, list[dict[str, Any]]],
                  entry_start: datetime_time, session_over: bool, carry: bool = False) -> list[dict[str, Any]]:
    trades = []
    try:
        order_lots = parse_order_lots(plan.get("order_lots", DEFAULT_ORDER_LOTS))
    except core.RequestError:
        order_lots = DEFAULT_ORDER_LOTS
    for item in plan.get("instruments", []):
        if not item.get("levels"):
            continue
        contract = item["contract"]
        candles = candles_by_security.get(str(contract["security_id"]), [])
        for side in SIDES:
            trade = simulate_side(candles, side, item["levels"][side], entry_start=entry_start,
                                  lot_size=item["lot_size"], session_over=session_over, lots=order_lots[item["symbol"]][side],
                                  carry=carry)
            trade.update(symbol=item["symbol"], contract=contract["label"], security_id=str(contract["security_id"]),
                         expiry=contract["expiry"], session_date=plan["session_date"])
            trades.append(trade)
    return trades


def holding_candles(path: Path, api: Any, security_id: str, start: date, current: datetime,
                    holidays: dict[date, dict[str, Any]]) -> dict[date, list[dict[str, Any]]]:
    """A contract's 1-minute candles from `start` until now, asking Dhan only for days not kept yet."""
    today = current.date()
    hours = market_hours(today, holidays)
    end = today
    if today > start and (hours is None or current.time() < hours["open"]):
        end = today - timedelta(days=1)  # nothing new to load before the market opens
    key = (_key(path, "")[0], security_id)
    with CANDLE_LOCK:
        kept = dict(CANDLE_CACHE.get(key, {}))
    span = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    missing = next((day for day in span if day not in kept and is_trading_day(day, holidays)), None)
    if missing is not None:
        fetched = intraday_candles(api, security_id, missing, end)
        finished = {}
        for day in span:
            if day < missing:
                continue
            kept[day] = fetched.get(day, [])
            close_at = session_close_at(day, holidays)
            if (close_at is None or current >= close_at + CANDLE_SETTLE) and (kept[day] or (today - day).days > 3):
                finished[day] = kept[day]
        with CANDLE_LOCK:
            CANDLE_CACHE.setdefault(key, {}).update(finished)
    return {day: kept[day] for day in span if kept.get(day)}


def evaluate_session(path: Path, plan: dict[str, Any], current: datetime, api: Any) -> dict[str, Any]:
    day = date.fromisoformat(plan["session_date"])
    with core.connect_db(path) as db:
        holidays = holiday_map(db)
    close_at = session_close_at(day, holidays)
    session_over = close_at is None or current >= close_at + timedelta(minutes=1)
    candles: dict[str, list[dict[str, Any]]] = {}
    followed: dict[str, dict[date, list[dict[str, Any]]]] = {}
    warnings = []
    if current.date() >= day:
        for item in plan.get("instruments", []):
            if not item.get("levels"):
                continue
            security_id = str(item["contract"]["security_id"])
            try:
                followed[security_id] = holding_candles(path, api, security_id, day, current, holidays)
                candles[security_id] = followed[security_id].get(day, [])
            except core.DhanApiError as exc:
                warnings.append(f"{item['symbol']}: {exc}")
    entry_start = parse_entry_start(plan.get("entry_start_time", DEFAULT_ENTRY_START))
    trades = evaluate_plan(plan, candles, entry_start, session_over, carry=True)
    today_close = session_close_at(current.date(), holidays)
    today_done = today_close is None or current >= today_close + timedelta(minutes=1)
    completed_through = current.date() if today_done else current.date() - timedelta(days=1)
    bars = {item["symbol"]: item.get("bars") or [] for item in plan.get("instruments", [])}
    for trade in trades:
        trade.update(active_stop=trade["stop"], daily_tsl=trade["trailing_stop"], tsl_as_of=plan.get("data_as_of"))
        if trade["status"] == "open" and session_over:
            expiry = date.fromisoformat(trade["expiry"])
            follow_holding(trade, followed[trade["security_id"]], bars[trade["symbol"]],
                           completed_through=completed_through,
                           expired=expiry < current.date() or (expiry == current.date() and today_done))
    hours = market_hours(day, holidays)
    if hours is not None and current < datetime.combine(day, hours["open"], tzinfo=core.IST):
        for trade in trades:
            trade["status"] = "upcoming"  # the session has not opened yet
    return {"trades": trades, "candles": candles, "session_over": session_over, "warnings": warnings}


def summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
    taken = [trade for trade in trades if trade.get("entry_time")]
    closed = [trade for trade in taken if trade["status"] == "closed"]
    wins = [trade for trade in closed if trade["pnl"] > 0]
    return {
        "setups": len(trades), "entries": len(taken), "closed": len(closed),
        "wins": len(wins), "losses": len([trade for trade in closed if trade["pnl"] < 0]),
        "win_rate": round(100 * len(wins) / len(closed), 1) if closed else None,
        "pnl": round(sum(trade["pnl"] for trade in taken), 2),
    }


def live_payload(path: Path, selected: date | None = None, now: datetime | None = None) -> dict[str, Any]:
    current = _now(now)
    with core.connect_db(path) as db:
        holidays = holiday_map(db)
        day = selected or active_session_date(current, holidays)
        plan, status = find_plan(db, path, day)
    if plan is None:
        return {"session_date": day.isoformat(), "session_status": "none", "trades": [], "candles": {},
                "summary": summarize([]), "market": market_status(current, holidays),
                "message": "Generate and save a session to follow it here."}
    evaluated = evaluate_session(path, plan, current, _api(path))
    return {
        "session_date": day.isoformat(), "session_status": status, "plan": plan,
        "trades": evaluated["trades"], "candles": evaluated["candles"], "warnings": evaluated["warnings"],
        "session_over": evaluated["session_over"], "summary": summarize(evaluated["trades"]),
        "market": market_status(current, holidays),
    }


def _persist_entries(path: Path, trades: list[dict[str, Any]], current: datetime) -> None:
    stamp = current.isoformat(timespec="seconds")
    with core.connect_db(path) as db:
        for trade in trades:
            if not trade.get("entry_time"):
                continue
            outcome = OUTCOME_BY_REASON.get(trade.get("exit_reason") or "", "open")
            db.execute(
                """INSERT INTO silver_entries (session_date, symbol, side, contract, security_id, expiry, lot_size,
                       entry_level, target, stop, main_stop, trailing_stop, entry_time, entry_price, outcome,
                       exit_time, exit_price, last_price, pnl_points, pnl, updated_at, lots, stop_only_lots,
                       legs_json, active_stop, daily_tsl, tsl_as_of)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_date, symbol, side) DO UPDATE SET
                       outcome = excluded.outcome, exit_time = excluded.exit_time, exit_price = excluded.exit_price,
                       last_price = excluded.last_price, pnl_points = excluded.pnl_points, pnl = excluded.pnl,
                       updated_at = excluded.updated_at, lots = excluded.lots,
                       stop_only_lots = excluded.stop_only_lots, legs_json = excluded.legs_json,
                       active_stop = excluded.active_stop, daily_tsl = excluded.daily_tsl,
                       tsl_as_of = excluded.tsl_as_of""",
                (trade["session_date"], trade["symbol"], trade["side"], trade["contract"], trade["security_id"],
                 trade["expiry"], trade["lot_size"], trade["entry_level"], trade["target"], trade["stop"],
                 trade["main_stop"], trade["trailing_stop"], trade["entry_time"], trade["entry_price"], outcome,
                 trade["exit_time"], trade["exit_price"], trade["last_price"], trade["pnl_points"], trade["pnl"], stamp,
                 trade.get("lots", 1), trade.get("stop_only_lots", 0), json.dumps(trade.get("legs", {})),
                 trade.get("active_stop"), trade.get("daily_tsl"), trade.get("tsl_as_of")),
            )


def _events(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events = []
    for trade in trades:
        if not trade.get("entry_time"):
            continue
        name = f"{trade['symbol']} {trade['side']}"
        prefix = f"SILVER|{trade['session_date']}|{trade['symbol']}|{trade['side']}"
        events.append({
            "event_key": f"{prefix}|entry", "kind": "entry", "option_type": name, "event_time": trade["entry_time"],
            "title": f"{STRATEGY_NAME} · {name} Entry",
            "message": (f"{trade['contract']} {trade['side'].lower()} at {trade['entry_price']:.2f}\n"
                        f"Target {trade['target']:.2f} · Stop loss {trade['stop']:.2f}"),
        })
        if trade["status"] != "closed":
            continue
        reason = trade["exit_reason"]
        kind = {"Target": "target", "Stop loss": "stop_loss"}.get(reason, "close")
        events.append({
            "event_key": f"{prefix}|exit", "kind": kind, "option_type": name, "event_time": trade["exit_time"],
            "title": f"{STRATEGY_NAME} · {name} {core.ALERT_KIND_LABELS[kind].lower()}",
            "message": (f"{trade['contract']} exited at {trade['exit_price']:.2f}\n"
                        f"P&L {core._inr(trade['pnl'])} ({trade['pnl_points']:+.2f} pts · {trade.get('lots', 1)} lot{'' if trade.get('lots', 1) == 1 else 's'})"),
        })
    return sorted(events, key=lambda item: item["event_time"])


def _record_alerts(path: Path, session_date: str, trades: list[dict[str, Any]], current: datetime) -> None:
    to_notify = []
    with core.connect_db(path) as db:
        enabled = core._read_integration_settings(db)["desktop_alerts"]
        for event in _events(trades):
            cursor = db.execute(
                """INSERT OR IGNORE INTO alerts (event_key, session_date, option_type, kind, title, message,
                       event_time, created_at, delivered) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                (event["event_key"], session_date, event["option_type"], event["kind"], event["title"],
                 event["message"], event["event_time"], current.isoformat(timespec="seconds")),
            )
            if not cursor.rowcount or not enabled or event["kind"] == "close":
                continue
            if (current - datetime.fromisoformat(event["event_time"])).total_seconds() <= core.ALERT_FRESH_SECONDS:
                to_notify.append(event)
    core._dispatch_toasts(path, to_notify)


def market_tick(path: Path | None = None, now: datetime | None = None) -> None:
    """Saves entries (and raises alerts) for saved sessions that are not final yet. A session
    with an open holding stays unfinished, so its TSL is updated until the holding exits."""
    path = path or core.DB_PATH
    current = _now(now)
    with core.connect_db(path) as db:
        holidays = holiday_map(db)
        rows = db.execute(
            "SELECT session_date, plan_json FROM silver_sessions WHERE finalized = 0 AND session_date <= ? "
            "ORDER BY session_date DESC LIMIT 100", (current.date().isoformat(),),
        ).fetchall()
    api = None
    for row in rows:
        day = date.fromisoformat(row["session_date"])
        hours = market_hours(day, holidays)
        if hours is None:
            with core.connect_db(path) as db:
                db.execute("UPDATE silver_sessions SET finalized = 1 WHERE session_date = ?", (row["session_date"],))
            continue
        if day == current.date() and current.time() < hours["open"]:
            continue
        plan = json.loads(row["plan_json"])
        api = api or _api(path)
        evaluated = evaluate_session(path, plan, current, api)
        _persist_entries(path, evaluated["trades"], current)
        _record_alerts(path, plan["session_date"], evaluated["trades"], current)
        settled = evaluated["session_over"] and (
            not any(trade["status"] == "missing_data" for trade in evaluated["trades"])
            or (current.date() - day).days > 3
        )
        if settled:
            with core.connect_db(path) as db:
                settled = db.execute("SELECT 1 FROM silver_entries WHERE session_date = ? AND outcome = 'open'",
                                     (row["session_date"],)).fetchone() is None
        if settled:
            with core.connect_db(path) as db:
                db.execute("UPDATE silver_sessions SET finalized = 1 WHERE session_date = ?", (row["session_date"],))


# ───────────────────────────── Holdings and report ─────────────────────────────

OUTCOME_LABELS = {"open": "Open", "target": "Target", "stop_loss": "Stop loss", "session_close": "Session close"}


def _entry_rows(db: sqlite3.Connection, start: str | None, end: str | None) -> list[dict[str, Any]]:
    query = "SELECT * FROM silver_entries WHERE 1 = 1"
    params: list[Any] = []
    if start:
        query += " AND session_date >= ?"
        params.append(start)
    if end:
        query += " AND session_date <= ?"
        params.append(end)
    query += " ORDER BY session_date DESC, symbol, side"
    rows = []
    for row in db.execute(query, params):
        item = dict(row)
        item["outcome_label"] = OUTCOME_LABELS.get(item["outcome"], item["outcome"])
        item["legs"] = json.loads(item.pop("legs_json", None) or "{}")
        if item["outcome"] == "session_close" and any(leg.get("exit_reason") == "Expired" for leg in item["legs"].values()):
            item["outcome_label"] = "Expired"
        if item["active_stop"] is None:  # recorded before the TSL was updated daily
            item.update(active_stop=item["stop"], daily_tsl=item["trailing_stop"])
        rows.append(item)
    return rows


def report_payload(db: sqlite3.Connection, start: str | None, end: str | None) -> dict[str, Any]:
    for label, value in (("From date", start), ("To date", end)):
        if value:
            core._parse_iso_date(value, label)
    entries = _entry_rows(db, start, end)
    closed = [row for row in entries if row["outcome"] != "open"]
    by_symbol: dict[str, dict[str, Any]] = {}
    for row in entries:
        bucket = by_symbol.setdefault(row["symbol"], {"symbol": row["symbol"], "entries": 0, "pnl": 0.0, "wins": 0, "losses": 0})
        bucket["entries"] += 1
        bucket["pnl"] = round(bucket["pnl"] + row["pnl"], 2)
        if row["outcome"] != "open" and row["pnl"] > 0:
            bucket["wins"] += 1
        elif row["outcome"] != "open" and row["pnl"] < 0:
            bucket["losses"] += 1
    daily: dict[str, float] = {}
    for row in entries:
        daily[row["session_date"]] = round(daily.get(row["session_date"], 0.0) + row["pnl"], 2)
    wins = [row for row in closed if row["pnl"] > 0]
    return {
        "from": start, "to": end, "entries": entries,
        "summary": {
            "entries": len(entries), "closed": len(closed), "open": len(entries) - len(closed),
            "wins": len(wins), "losses": len([row for row in closed if row["pnl"] < 0]),
            "win_rate": round(100 * len(wins) / len(closed), 1) if closed else None,
            "pnl": round(sum(row["pnl"] for row in entries), 2),
        },
        "by_symbol": list(by_symbol.values()),
        "daily": [{"session_date": key, "pnl": value} for key, value in sorted(daily.items())],
    }


def report_csv(db: sqlite3.Connection, start: str | None, end: str | None) -> tuple[bytes, str, str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Session", "Symbol", "Side", "Contract", "Expiry", "Lot (kg)", "Lots", "Target + SL lots", "SL-only lots", "Entry", "Target", "Stop loss",
                     "MSL", "TSL", "Entry time", "Outcome", "Exit time", "Exit / last", "Points", "P&L (INR)",
                     "Current SL", "Daily TSL", "TSL data through"])
    for row in report_payload(db, start, end)["entries"]:
        writer.writerow([
            row["session_date"], row["symbol"], row["side"], row["contract"], row["expiry"], row["lot_size"],
            row["lots"], row["lots"] - row["stop_only_lots"], row["stop_only_lots"], row["entry_level"], row["target"], row["stop"], row["main_stop"], row["trailing_stop"], row["entry_time"],
            row["outcome_label"], row["exit_time"] or "", row["exit_price"] if row["exit_price"] is not None else row["last_price"],
            row["pnl_points"], row["pnl"], row["active_stop"], row["daily_tsl"], row["tsl_as_of"] or "",
        ])
    name = f"silver-mcx-report-{start or 'all'}-to-{end or 'latest'}.csv"
    return buffer.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", name


def _completed_on(row: dict[str, Any]) -> str:
    """The day the last lot exited. A stop-only lot can run on after the headline exit."""
    times = [row["exit_time"], *(leg.get("exit_time") for leg in row["legs"].values())]
    return max((value for value in times if value), default="")[:10]


def holdings_payload(path: Path, now: datetime | None = None) -> dict[str, Any]:
    """Open holdings of any age plus the ones completed today (IST), newest first.
    Earlier completed records stay in Market Report."""
    today = _now(now).date().isoformat()
    with core.connect_db(path) as db:
        entries = [row for row in _entry_rows(db, None, None)
                   if row["outcome"] == "open" or _completed_on(row) == today]
    return {"entries": entries, "summary": report_payload_summary(entries)}


def report_payload_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [row for row in entries if row["outcome"] != "open"]
    return {"entries": len(entries), "open": len(entries) - len(closed),
            "pnl": round(sum(row["pnl"] for row in entries), 2)}


# ───────────────────────────── Backtest ─────────────────────────────


def run_backtest(path: Path, payload: dict[str, Any], now: datetime | None = None, api: Any = None) -> dict[str, Any]:
    """Replays the strategy over past MCX sessions from Dhan's daily and 1-minute candles."""
    current = _now(now)
    start = core._parse_iso_date(payload.get("from"), "From date")
    end = core._parse_iso_date(payload.get("to"), "To date")
    if end < start:
        raise core.RequestError("The backtest end date must not be before its start date.")
    if end > current.date():
        raise core.RequestError("The backtest cannot include future dates.")
    if (end - start).days > MAX_BACKTEST_DAYS:
        raise core.RequestError(f"Choose a backtest range of at most {MAX_BACKTEST_DAYS} days.")
    with core.connect_db(path) as db:
        holidays = holiday_map(db)
        settings = read_settings(db)
        known = {symbol: known_contracts(db, symbol) for symbol in settings["symbols"]}
    api = api or _api(path, required=True)
    entry_start = parse_entry_start(settings["entry_start_time"])
    daily_cache: dict[str, dict[date, dict[str, float]]] = {}
    minute_cache: dict[str, dict[date, list[dict[str, Any]]]] = {}

    def bars_for(security_id: str) -> dict[date, dict[str, float]]:
        if security_id not in daily_cache:
            daily_cache[security_id] = daily_bars(api, security_id, start - timedelta(days=20), end)
        return daily_cache[security_id]

    sessions = []
    trades: list[dict[str, Any]] = []
    day = start
    while day <= end:
        hours = market_hours(day, holidays)
        close_at = session_close_at(day, holidays)
        if hours is None or close_at is None or current < close_at + timedelta(minutes=1):
            day += timedelta(days=1)
            continue
        instruments = [
            build_instrument(symbol, day, holidays, contract_list(known[symbol], symbol, day, holidays), bars_for)
            for symbol in settings["symbols"]
        ]
        plan = {"session_date": day.isoformat(), "instruments": instruments, "order_lots": settings["order_lots"]}
        candles: dict[str, list[dict[str, Any]]] = {}
        for item in instruments:
            if not item.get("levels"):
                continue
            security_id = str(item["contract"]["security_id"])
            if security_id not in minute_cache:
                minute_cache[security_id] = intraday_candles(api, security_id, start, end)
            candles[security_id] = minute_cache[security_id].get(day, [])
        day_trades = evaluate_plan(plan, candles, entry_start, True)
        trades.extend(day_trades)
        sessions.append({
            "session_date": day.isoformat(),
            "instruments": [{k: item.get(k) for k in ("symbol", "status", "note", "high_3d", "low_3d", "levels", "rolled")}
                            | {"contract": (item.get("contract") or {}).get("label")} for item in instruments],
            "pnl": round(sum(trade["pnl"] for trade in day_trades if trade.get("entry_time")), 2),
        })
        day += timedelta(days=1)
    if not sessions:
        raise core.RequestError("No finished MCX sessions fall in this range.")
    result = {
        "run_id": uuid.uuid4().hex, "from": start.isoformat(), "to": end.isoformat(),
        "created_at": current.isoformat(timespec="seconds"),
        "order_lots": settings["order_lots"],
        "sessions": sessions, "trades": [trade for trade in trades if trade["status"] != "waiting"],
        "summary": summarize(trades),
        "by_symbol": [
            {"symbol": symbol, **summarize([trade for trade in trades if trade["symbol"] == symbol])}
            for symbol in settings["symbols"]
        ],
    }
    with core.connect_db(path) as db:
        db.execute("INSERT INTO silver_backtest_runs VALUES (?, ?, ?, ?, ?)",
                   (result["run_id"], result["from"], result["to"], result["created_at"], json.dumps(result)))
        db.execute("DELETE FROM silver_backtest_runs WHERE run_id NOT IN "
                   "(SELECT run_id FROM silver_backtest_runs ORDER BY created_at DESC LIMIT 20)")
    return result


def backtest_runs(db: sqlite3.Connection) -> dict[str, Any]:
    rows = db.execute("SELECT run_id, from_date, to_date, created_at, result_json FROM silver_backtest_runs "
                      "ORDER BY created_at DESC LIMIT 20").fetchall()
    return {
        "runs": [{"run_id": row["run_id"], "from": row["from_date"], "to": row["to_date"], "created_at": row["created_at"],
                  "summary": json.loads(row["result_json"]).get("summary")} for row in rows],
        "latest": json.loads(rows[0]["result_json"]) if rows else None,
        "max_days": MAX_BACKTEST_DAYS,
    }


# ───────────────────────────── Scheduler ─────────────────────────────


def _due(stamp: str, interval: timedelta, current: datetime) -> bool:
    if not stamp:
        return True
    try:
        return current - datetime.fromisoformat(stamp) >= interval
    except ValueError:
        return True


def scheduler_tick(path: Path | None = None, current: datetime | None = None) -> None:
    """Keeps the contract list fresh and creates the session that is due.

    The session for an MCX trading day is created from the start of the creation window
    (default 00:00), once the previous session has closed. If the app was not running then,
    it catches up later that day, until the market closes."""
    path = path or core.DB_PATH
    current = _now(current)
    with core.connect_db(path) as db:
        settings = read_settings(db)
    if _due(settings["contracts_last_sync_at"], CONTRACT_SYNC_INTERVAL, current):
        try:
            sync_contracts(path, trigger="automatic")
        except core.RequestError as exc:
            core._console_log(f"MCX contract refresh failed: {exc}")
            with core.connect_db(path) as db:
                _write_setting(db, "contracts_last_sync_at", (current - CONTRACT_SYNC_INTERVAL + timedelta(hours=1)).isoformat(timespec="seconds"))
    if not settings["auto_generate_session"]:
        return
    with core.connect_db(path) as db:
        holidays = holiday_map(db)
        hours = market_hours(current.date(), holidays)
        if hours is None:
            return
        window_start = datetime_time.fromisoformat(settings["session_window_start"])
        if not window_start <= current.time() < hours["close"]:
            return
        session_date = current.date().isoformat()
        if db.execute("SELECT 1 FROM silver_sessions WHERE session_date = ?", (session_date,)).fetchone():
            return
        try:
            credentials = core._ensure_dhan_credentials(db, current)
        except core.RequestError:
            credentials = None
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
            generate_session(path, current, session_date=session_date, trigger="automatic")
        except Exception as exc:
            with PREVIEW_LOCK:
                LAST_ERROR[key] = core.waiting_for_data_message(exc, session_date)
            core._console_log(f"Automatic silver session preview failed: {exc}")
            return
    if settings["auto_save_session"] and get_preview(path, session_date) is not None:
        save_session(path, session_date, trigger="automatic")


def scheduler(stop_event: threading.Event) -> None:
    last_logged = ""
    next_market_tick = 0.0
    while not stop_event.is_set():
        if core.strategy_enabled("silver") and core._background_license_active():
            try:
                scheduler_tick()
                last_logged = ""
            except Exception as exc:  # a missed run must be retried, never end this loop
                message = f"Automatic silver session creation failed: {exc}"
                if message != last_logged:
                    last_logged = message
                    core._console_log(message)
            if time.monotonic() >= next_market_tick:
                next_market_tick = time.monotonic() + 60
                try:
                    market_tick()
                except Exception as exc:
                    core._console_log(f"Saving silver entries: {exc}")
        stop_event.wait(30)


# ───────────────────────────── HTTP routing ─────────────────────────────


def _first(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    return values[0] if values else None


def route(method: str, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> dict[str, Any] | None:
    """Returns {"json": ...} or {"download": (bytes, type, name)}, or None for an unknown route."""
    db_path = core.DB_PATH
    if method == "GET":
        if path == "/api/silver/dashboard":
            value = _first(query, "date")
            with core.connect_db(db_path) as db:
                return {"json": dashboard(db, db_path, core._parse_iso_date(value, "Date") if value else None)}
        if path == "/api/silver/settings":
            with core.connect_db(db_path) as db:
                return {"json": read_settings(db)}
        if path == "/api/silver/contracts":
            with core.connect_db(db_path) as db:
                return {"json": contracts_payload(db)}
        if path == "/api/silver/live":
            value = _first(query, "date")
            return {"json": live_payload(db_path, core._parse_iso_date(value, "Date") if value else None)}
        if path == "/api/silver/holdings":
            return {"json": holdings_payload(db_path)}
        if path == "/api/silver/report":
            with core.connect_db(db_path) as db:
                return {"json": report_payload(db, _first(query, "from"), _first(query, "to"))}
        if path == "/api/silver/report/export":
            with core.connect_db(db_path) as db:
                return {"download": report_csv(db, _first(query, "from") or None, _first(query, "to") or None)}
        if path == "/api/silver/backtest":
            with core.connect_db(db_path) as db:
                return {"json": backtest_runs(db)}
        if path == "/api/silver/events":
            with core.connect_db(db_path) as db:
                rows = [dict(row) for row in db.execute(
                    "SELECT event_id, action, session_date, outcome, trigger, message, created_at "
                    "FROM silver_events ORDER BY event_id DESC LIMIT 100")]
            return {"json": {"events": rows}}
    elif method == "POST":
        if path == "/api/silver/session/generate":
            return {"json": generate_session(db_path, session_date=body.get("session_date") or None)}
        if path == "/api/silver/session/save":
            return {"json": save_session(db_path, body.get("session_date"))}
        if path == "/api/silver/settings":
            with core.connect_db(db_path) as db:
                return {"json": update_settings(db, body)}
        if path == "/api/silver/contracts/refresh":
            return {"json": sync_contracts(db_path)}
        if path == "/api/silver/backtest":
            return {"json": run_backtest(db_path, body)}
    elif method == "DELETE":
        prefix = "/api/silver/sessions/"
        if path.startswith(prefix):
            day = core._parse_iso_date(path[len(prefix):], "Session date").isoformat()
            return {"json": delete_session(db_path, day)}
    return None
