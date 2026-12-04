"""Gainzalgo Stock Intraday: an independent EMA/ATR strategy for NSE stocks.

This is NOT the proprietary GainzAlgo V2 Alpha indicator, whose rules are not public.
Everything here is pure calculation (no network, no database) so it can be tested on its own.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from typing import Any, Iterable, Sequence

STRATEGY_ID = "gainzalgo-stock-intraday"
STRATEGY_NAME = "Gainzalgo Stock Intraday"
IST = timezone(timedelta(hours=5, minutes=30), "IST")
IST_OFFSET_SECONDS = 19800
MARKET_OPEN_SECONDS = 9 * 3600 + 15 * 60
CANDLE_LATENCY_SECONDS = 60
TICK_SIZE = 0.05
TIMEFRAMES = (1, 3, 5, 15)
DIRECTIONS = ("both", "long", "short")
EXIT_STOP = "Stop loss"
EXIT_TARGET = "Target"
EXIT_REVERSE = "Reverse signal"
EXIT_SQUARE_OFF = "Square-off"

# NSE Nifty 50 constituents (ind_nifty50list.csv); the list can be refreshed from NSE in the app.
NIFTY_50 = (
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK", "BSE", "BAJAJ-AUTO",
    "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL", "CIPLA", "COALINDIA", "DRREDDY",
    "EICHERMOT", "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HINDALCO",
    "HINDUNILVR", "ICICIBANK", "ITC", "INFY", "INDIGO", "JSWSTEEL", "JIOFIN", "KOTAKBANK",
    "LT", "M&M", "MARUTI", "MAXHEALTH", "NTPC", "NESTLEIND", "ONGC", "POWERGRID", "RELIANCE",
    "SBILIFE", "SHRIRAMFIN", "SBIN", "SUNPHARMA", "TCS", "TATACONSUM", "TMPV", "TATASTEEL",
    "TECHM", "TITAN", "TRENT", "ULTRACEMCO",
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "timeframe_minutes": 1,
    "quantity": 10,
    "direction": "both",
    "selection_time": "09:30",
    "top_n": 5,
    "square_off_time": "15:15",
    "fast_period": 9,
    "slow_period": 21,
    "atr_period": 14,
    "stop_atr_mult": 1.0,
    "target_atr_mult": 2.0,
    "auto_run": True,
    "universe_symbols": list(NIFTY_50),
    "manual_symbols": [],
    "improved_mode": False,
    "paper_capital": 100000,
    "risk_per_trade": 250,
    "daily_loss_limit": 750,
    "daily_profit_target": 1000,
}
MAX_UNIVERSE = 500
MAX_MANUAL = 20
MAX_PICKS = 20
RESEARCH_PROFILE = {
    "improved_mode": True, "timeframe_minutes": 3, "selection_time": "09:35",
    "direction": "both", "top_n": 5, "stop_atr_mult": 1.5, "target_atr_mult": 2.5,
    "paper_capital": 100000, "risk_per_trade": 250,
    "daily_loss_limit": 750, "daily_profit_target": 1000,
}
SYMBOL_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9&-]{0,19}")
TIME_PATTERN = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def _whole_number(value: Any, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a whole number from {minimum} to {maximum}.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a whole number from {minimum} to {maximum}.") from None
    if not math.isfinite(number) or not number.is_integer() or not minimum <= number <= maximum:
        raise ValueError(f"{label} must be a whole number from {minimum} to {maximum}.")
    return int(number)


def _multiplier(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be between 0.1 and 20.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be between 0.1 and 20.") from None
    if not math.isfinite(number) or not 0.1 <= number <= 20:
        raise ValueError(f"{label} must be between 0.1 and 20.")
    return round(number, 2)


def parse_clock(value: Any, label: str, earliest: str, latest: str) -> datetime_time:
    message = f"{label} must be a time between {earliest} and {latest} (IST)."
    if not isinstance(value, str) or not TIME_PATTERN.fullmatch(value):
        raise ValueError(message)
    chosen = datetime_time.fromisoformat(value)
    if not datetime_time.fromisoformat(earliest) <= chosen <= datetime_time.fromisoformat(latest):
        raise ValueError(message)
    return chosen


def normalize_symbols(value: Any, *, limit: int, label: str, minimum: int = 0) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[\s,;]+", value.strip())
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be a list of NSE symbols.")
    symbols: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{label} must be a list of NSE symbols.")
        symbol = item.strip().upper()
        if not symbol:
            continue
        if not SYMBOL_PATTERN.fullmatch(symbol):
            raise ValueError(f"'{item.strip()}' is not a valid NSE symbol.")
        if symbol not in symbols:
            symbols.append(symbol)
    if len(symbols) > limit:
        raise ValueError(f"{label} can hold at most {limit} symbols.")
    if len(symbols) < minimum:
        raise ValueError(f"{label} needs at least {minimum} symbol{'s' if minimum != 1 else ''}.")
    return symbols


def validate_settings(payload: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Returns `current` with the validated keys of `payload` applied."""
    settings = {**current}
    if "timeframe_minutes" in payload:
        timeframe = _whole_number(payload["timeframe_minutes"], "Candle timeframe", 1, 15)
        if timeframe not in TIMEFRAMES:
            raise ValueError("Candle timeframe must be 1, 3, 5 or 15 minutes.")
        settings["timeframe_minutes"] = timeframe
    if "quantity" in payload:
        settings["quantity"] = _whole_number(payload["quantity"], "Shares per paper trade", 1, 100000)
    if "top_n" in payload:
        settings["top_n"] = _whole_number(payload["top_n"], "Number of stocks to pick", 1, MAX_PICKS)
    for key, label in (
        ("fast_period", "Fast EMA period"),
        ("slow_period", "Slow EMA period"),
        ("atr_period", "ATR period"),
    ):
        if key in payload:
            settings[key] = _whole_number(payload[key], label, 2, 200)
    for key, label in (("stop_atr_mult", "Stop-loss ATR multiple"), ("target_atr_mult", "Target ATR multiple")):
        if key in payload:
            settings[key] = _multiplier(payload[key], label)
    if "direction" in payload:
        if payload["direction"] not in DIRECTIONS:
            raise ValueError("Direction must be both, long or short.")
        settings["direction"] = payload["direction"]
    if "selection_time" in payload:
        settings["selection_time"] = parse_clock(
            payload["selection_time"], "Stock selection time", "09:20", "14:30"
        ).strftime("%H:%M")
    if "square_off_time" in payload:
        settings["square_off_time"] = parse_clock(
            payload["square_off_time"], "Square-off time", "09:30", "15:29"
        ).strftime("%H:%M")
    for key in ("auto_run", "improved_mode"):
        if key in payload:
            if not isinstance(payload[key], bool):
                raise ValueError(f"{key} must be on or off.")
            settings[key] = payload[key]
    for key, label in (
        ("paper_capital", "Paper capital"), ("risk_per_trade", "Risk per trade"),
        ("daily_loss_limit", "Daily loss limit"), ("daily_profit_target", "Daily profit target"),
    ):
        if key in payload:
            settings[key] = _whole_number(payload[key], label, 1, 100000000)
    if "universe_symbols" in payload:
        settings["universe_symbols"] = normalize_symbols(
            payload["universe_symbols"], limit=MAX_UNIVERSE, label="The stock universe", minimum=1
        )
    if "manual_symbols" in payload:
        settings["manual_symbols"] = normalize_symbols(
            payload["manual_symbols"], limit=MAX_MANUAL, label="The manual watchlist"
        )
    if settings["fast_period"] >= settings["slow_period"]:
        raise ValueError("The fast EMA period must be shorter than the slow EMA period.")
    selection = datetime_time.fromisoformat(settings["selection_time"])
    square_off = datetime_time.fromisoformat(settings["square_off_time"])
    if selection >= square_off:
        raise ValueError("The stock selection time must be earlier than the square-off time.")
    if settings.get("improved_mode"):
        if not settings["risk_per_trade"] <= settings["daily_loss_limit"] <= settings["paper_capital"]:
            raise ValueError("Risk per trade must not exceed the daily loss limit or paper capital.")
        if settings["daily_profit_target"] > settings["paper_capital"]:
            raise ValueError("Daily profit target must not exceed paper capital.")
    return settings


def parse_index_csv(text: str) -> list[str]:
    """Symbols from an NSE index constituent file (ind_nifty50list.csv)."""
    symbols = [
        (row.get("Symbol") or "").strip()
        for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    ]
    return normalize_symbols([symbol for symbol in symbols if symbol], limit=MAX_UNIVERSE, label="The index file", minimum=1)


def local_date(timestamp: int) -> date:
    return datetime.fromtimestamp(timestamp, IST).date()


def iso_time(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, IST).isoformat(timespec="seconds")


def clock_timestamp(day: date, clock: datetime_time) -> int:
    return int(datetime.combine(day, clock, IST).timestamp())


@dataclass(frozen=True)
class Candle:
    timestamp: int
    high: float
    low: float
    close: float
    open: float = 0.0
    volume: int = 0


@dataclass(frozen=True)
class Signal:
    timestamp: int
    direction: str
    close: float
    atr: float


def crossover_signals(
    candles: Sequence[Candle],
    *,
    fast_period: int = 9,
    slow_period: int = 21,
    atr_period: int = 14,
) -> list[Signal]:
    """Return closed-candle EMA crossovers after SMA-seeded EMA and ATR warm-up."""
    for period in (fast_period, slow_period, atr_period):
        if isinstance(period, bool) or not isinstance(period, int) or period < 1:
            raise ValueError("Indicator periods must be positive integers.")
    if fast_period >= slow_period:
        raise ValueError("The fast EMA period must be shorter than the slow EMA period.")

    fast: float | None = None
    slow: float | None = None
    atr: float | None = None
    closes: list[float] = []
    true_ranges: list[float] = []
    previous_close: float | None = None
    previous_timestamp: int | None = None
    previous_difference: float | None = None
    signals: list[Signal] = []

    for candle in candles:
        if (
            isinstance(candle.timestamp, bool)
            or not isinstance(candle.timestamp, int)
            or (previous_timestamp is not None and candle.timestamp <= previous_timestamp)
        ):
            raise ValueError("Candles must have strictly increasing integer timestamps.")
        if (
            not all(math.isfinite(value) and value > 0 for value in (candle.high, candle.low, candle.close))
            or candle.low > candle.high
            or not candle.low <= candle.close <= candle.high
        ):
            raise ValueError("Candle prices must be finite, positive, and within the high/low range.")

        closes.append(candle.close)
        true_range = candle.high - candle.low
        if previous_close is not None:
            true_range = max(true_range, abs(candle.high - previous_close), abs(candle.low - previous_close))
        true_ranges.append(true_range)

        if fast is None and len(closes) == fast_period:
            fast = sum(closes) / fast_period
        elif fast is not None:
            fast += (candle.close - fast) * 2 / (fast_period + 1)
        if slow is None and len(closes) == slow_period:
            slow = sum(closes) / slow_period
        elif slow is not None:
            slow += (candle.close - slow) * 2 / (slow_period + 1)
        if atr is None and len(true_ranges) == atr_period:
            atr = sum(true_ranges) / atr_period
        elif atr is not None:
            atr = (atr * (atr_period - 1) + true_range) / atr_period

        if fast is not None and slow is not None:
            difference = fast - slow
            if previous_difference is not None and atr is not None and atr > 0:
                if previous_difference <= 0 < difference:
                    signals.append(Signal(candle.timestamp, "long", candle.close, atr))
                elif previous_difference >= 0 > difference:
                    signals.append(Signal(candle.timestamp, "short", candle.close, atr))
            previous_difference = difference
        previous_close = candle.close
        previous_timestamp = candle.timestamp

    return signals


def aggregate_candles(
    rows: Iterable[dict[str, Any]], minutes: int, *, as_of: int | None = None
) -> list[Candle]:
    """Groups 1-minute rows into candles aligned to the 09:15 open.

    With `as_of` (epoch seconds) only candles that closed at least CANDLE_LATENCY_SECONDS
    earlier are returned, so a live run never trades on a half-formed candle.
    """
    size = minutes * 60
    buckets: dict[int, list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda item: int(item["timestamp"])):
        local = int(row["timestamp"]) + IST_OFFSET_SECONDS
        since_open = local % 86400 - MARKET_OPEN_SECONDS
        if since_open < 0:
            continue
        start = local - since_open % size - IST_OFFSET_SECONDS
        buckets.setdefault(start, []).append(row)
    candles: list[Candle] = []
    for start in sorted(buckets):
        if as_of is not None and start + size + CANDLE_LATENCY_SECONDS > as_of:
            continue
        group = buckets[start]
        candles.append(
            Candle(
                timestamp=start,
                open=float(group[0]["open"]),
                high=max(float(item["high"]) for item in group),
                low=min(float(item["low"]) for item in group),
                close=float(group[-1]["close"]),
                volume=sum(int(item.get("volume") or 0) for item in group),
            )
        )
    return candles


@dataclass(frozen=True)
class Params:
    timeframe: int
    quantity: int
    direction: str
    entry_start: datetime_time
    square_off: datetime_time
    fast_period: int
    slow_period: int
    atr_period: int
    stop_mult: float
    target_mult: float
    improved_mode: bool = False
    paper_capital: int = 100000
    risk_per_trade: int = 250
    daily_loss_limit: int = 750
    daily_profit_target: int = 1000


def params_from_settings(settings: dict[str, Any]) -> Params:
    return Params(
        timeframe=settings["timeframe_minutes"],
        quantity=settings["quantity"],
        direction=settings["direction"],
        entry_start=datetime_time.fromisoformat(settings["selection_time"]),
        square_off=datetime_time.fromisoformat(settings["square_off_time"]),
        fast_period=settings["fast_period"],
        slow_period=settings["slow_period"],
        atr_period=settings["atr_period"],
        stop_mult=settings["stop_atr_mult"],
        target_mult=settings["target_atr_mult"],
        improved_mode=settings.get("improved_mode", False),
        paper_capital=settings.get("paper_capital", 100000),
        risk_per_trade=settings.get("risk_per_trade", 250),
        daily_loss_limit=settings.get("daily_loss_limit", 750),
        daily_profit_target=settings.get("daily_profit_target", 1000),
    )


def _tick(price: float) -> float:
    return round(round(price / TICK_SIZE) * TICK_SIZE, 2)


def _points(side: str, entry: float, price: float) -> float:
    return round(price - entry if side == "long" else entry - price, 2)


def _close_trade(trade: dict[str, Any], bar: Candle, price: float, reason: str) -> None:
    points = _points(trade["side"], trade["entry_price"], price)
    trade.update(
        status="closed",
        exit_time=iso_time(bar.timestamp),
        exit_price=round(price, 2),
        exit_reason=reason,
        pnl_points=points,
        pnl=round(points * trade["quantity"], 2),
        last_price=round(bar.close, 2),
    )


def _exit_price(trade: dict[str, Any], bar: Candle) -> tuple[float, str] | None:
    # A candle that touches both levels is booked at the stop: the order inside it is unknown.
    if trade["side"] == "long":
        if bar.low <= trade["stop"]:
            return trade["stop"], EXIT_STOP
        if bar.high >= trade["target"]:
            return trade["target"], EXIT_TARGET
    else:
        if bar.high >= trade["stop"]:
            return trade["stop"], EXIT_STOP
        if bar.low <= trade["target"]:
            return trade["target"], EXIT_TARGET
    return None


def simulate_session(
    bars: Sequence[Candle],
    session_date: date,
    params: Params,
    *,
    symbol: str,
    finalize: bool,
) -> list[dict[str, Any]]:
    """Paper-trades one stock for one session.

    `bars` are closed candles that may start on an earlier day (indicator warm-up); only the
    session day trades. A signal forms on a candle's close and the paper entry is at that close.
    Fills happen at the planned levels, so a gap through a level still books the level.
    With `finalize` an open trade is squared off at the last candle, otherwise it stays open.
    """
    if params.improved_mode:
        return simulate_portfolio({symbol: bars}, session_date, params, finalize=finalize)[symbol]
    signals = {
        signal.timestamp: signal
        for signal in crossover_signals(
            bars,
            fast_period=params.fast_period,
            slow_period=params.slow_period,
            atr_period=params.atr_period,
        )
    }
    size = params.timeframe * 60
    entry_from = clock_timestamp(session_date, params.entry_start)
    square_off = clock_timestamp(session_date, params.square_off)
    trades: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    last_bar: Candle | None = None
    for bar in bars:
        if local_date(bar.timestamp) != session_date:
            continue
        end = bar.timestamp + size
        if end > square_off:
            break
        last_bar = bar
        if current is not None:
            hit = _exit_price(current, bar)
            if hit is not None:
                _close_trade(current, bar, *hit)
                current = None
        signal = signals.get(bar.timestamp)
        if signal is None:
            continue
        if current is not None and current["side"] != signal.direction:
            _close_trade(current, bar, bar.close, EXIT_REVERSE)
            current = None
        if (
            current is None
            and entry_from <= end < square_off
            and params.direction in ("both", signal.direction)
        ):
            sign = 1 if signal.direction == "long" else -1
            current = {
                "symbol": symbol,
                "sequence": len(trades) + 1,
                "side": signal.direction,
                "entry_time": iso_time(bar.timestamp),
                "entry_price": round(bar.close, 2),
                "stop": _tick(bar.close - sign * signal.atr * params.stop_mult),
                "target": _tick(bar.close + sign * signal.atr * params.target_mult),
                "atr": round(signal.atr, 4),
                "quantity": params.quantity,
                "status": "open",
                "exit_time": None,
                "exit_price": None,
                "exit_reason": None,
                "pnl_points": 0.0,
                "pnl": 0.0,
                "last_price": round(bar.close, 2),
            }
            trades.append(current)
    if current is not None and last_bar is not None:
        if finalize:
            _close_trade(current, last_bar, last_bar.close, EXIT_SQUARE_OFF)
        else:
            points = _points(current["side"], current["entry_price"], last_bar.close)
            current.update(
                last_price=round(last_bar.close, 2),
                pnl_points=points,
                pnl=round(points * current["quantity"], 2),
            )
    return trades


FEE_RATE = 0.0005  # Estimated fees per side; not a broker-specific fee schedule.
SLIPPAGE_RATE = 0.0002


def estimated_net(trade: dict[str, Any], *, baseline: bool = False) -> float:
    exit_price = trade["exit_price"] if trade["status"] == "closed" else trade["last_price"]
    turnover = (trade["entry_price"] + exit_price) * trade["quantity"]
    return round(trade["pnl"] - turnover * (FEE_RATE + (SLIPPAGE_RATE if baseline else 0)), 2)


def _filtered_signals(bars: Sequence[Candle], params: Params) -> dict[int, Signal]:
    signals = {signal.timestamp: signal for signal in crossover_signals(
        bars, fast_period=params.fast_period, slow_period=params.slow_period, atr_period=params.atr_period)}
    accepted: dict[int, Signal] = {}
    trend: float | None = None
    trend_history: list[float] = []
    day_bars: list[Candle] = []
    value = volume = 0.0
    for i, bar in enumerate(bars):
        if i == 49:
            trend = sum(item.close for item in bars[:50]) / 50
        elif trend is not None:
            trend += (bar.close - trend) * 2 / 51
        if trend is not None:
            trend_history.append(trend)
        if not day_bars or local_date(day_bars[-1].timestamp) != local_date(bar.timestamp):
            day_bars = []
            value = volume = 0.0
        value += (bar.high + bar.low + bar.close) / 3 * bar.volume
        volume += bar.volume
        prior = day_bars[-20:]
        day_bars.append(bar)
        signal = signals.get(bar.timestamp)
        if signal is None or trend is None or len(trend_history) < 6 or len(prior) < 20 or volume <= 0:
            continue
        mean_volume = sum(item.volume for item in prior) / len(prior)
        closes = [item.close for item in day_bars[-11:]]
        path = sum(abs(b - a) for a, b in zip(closes, closes[1:]))
        sign = 1 if signal.direction == "long" else -1
        if (
            mean_volume > 0 and bar.volume >= mean_volume * 1.2
            and path > 0 and abs(closes[-1] - closes[0]) / path >= 0.3
            and 0.1 <= signal.atr / bar.close * 100 <= 2.0
            and sign * (bar.close - bar.open) >= signal.atr * 0.25
            and sign * (bar.close - trend) > 0
            and sign * (trend - trend_history[-6]) > 0
            and 0 < sign * (bar.close - value / volume) <= signal.atr * 2
        ):
            accepted[bar.timestamp] = signal
    return accepted


def simulate_portfolio(
    series: dict[str, Sequence[Candle]], session_date: date, params: Params, *, finalize: bool
) -> dict[str, list[dict[str, Any]]]:
    """Replay all selected stocks together; daily limits and capital are shared, not per stock."""
    if not params.improved_mode:
        return {symbol: simulate_session(bars, session_date, params, symbol=symbol, finalize=finalize)
                for symbol, bars in series.items()}
    signals = {symbol: _filtered_signals(bars, params) for symbol, bars in series.items()}
    events: dict[int, dict[str, Candle]] = {}
    entry_from = clock_timestamp(session_date, params.entry_start)
    square_off = clock_timestamp(session_date, params.square_off)
    size = params.timeframe * 60
    for symbol, bars in series.items():
        for bar in bars:
            if local_date(bar.timestamp) == session_date and bar.timestamp + size <= square_off:
                events.setdefault(bar.timestamp, {})[symbol] = bar
    result: dict[str, list[dict[str, Any]]] = {symbol: [] for symbol in series}
    opened: dict[str, dict[str, Any]] = {}
    last: dict[str, Candle] = {}
    halted = False
    count = 0

    def close(symbol: str, bar: Candle, price: float, reason: str) -> None:
        trade = opened.pop(symbol)
        sign = 1 if trade["side"] == "long" else -1
        _close_trade(trade, bar, price * (1 - sign * SLIPPAGE_RATE), reason)

    def net() -> float:
        return sum(estimated_net(trade) for trades in result.values() for trade in trades)

    def stop_day() -> bool:
        nonlocal halted
        pnl = net()
        reason = "Daily loss limit" if pnl <= -params.daily_loss_limit else (
            "Daily profit lock" if pnl >= params.daily_profit_target else "")
        if reason:
            for symbol in list(opened):
                close(symbol, last[symbol], opened[symbol]["last_price"], reason)
            halted = True
        return halted

    for timestamp, candles in sorted(events.items()):
        for symbol, bar in candles.items():
            last[symbol] = bar
            trade = opened.get(symbol)
            if trade is not None:
                sign = 1 if trade["side"] == "long" else -1
                if sign * (bar.open - trade["stop"]) <= 0:
                    close(symbol, bar, bar.open, EXIT_STOP)
                elif sign * (bar.open - trade["target"]) >= 0:
                    close(symbol, bar, trade["target"], EXIT_TARGET)
                else:
                    trade["last_price"] = bar.open
                    trade["pnl_points"] = _points(trade["side"], trade["entry_price"], bar.open)
                    trade["pnl"] = round(trade["pnl_points"] * trade["quantity"], 2)
                    opposite = signals[symbol].get(timestamp - size)
                    if opposite is not None and opposite.direction != trade["side"]:
                        close(symbol, bar, bar.open, EXIT_REVERSE)
        if stop_day():
            continue
        for symbol, bar in candles.items():  # input order is ranking priority when capital is scarce
            signal = signals[symbol].get(timestamp - size)
            if (symbol in opened or signal is None or count >= 6
                or not entry_from <= timestamp < square_off
                or params.direction not in ("both", signal.direction)):
                continue
            sign = 1 if signal.direction == "long" else -1
            entry = round(bar.open * (1 + sign * SLIPPAGE_RATE), 2)
            stop = _tick(entry - sign * signal.atr * params.stop_mult)
            target = _tick(entry + sign * signal.atr * params.target_mult)
            distance = sign * (entry - stop)
            if entry <= 0 or stop <= 0 or target <= 0 or distance <= 0:
                continue
            realized = sum(estimated_net(t) for trades in result.values() for t in trades if t["status"] == "closed")
            reserved_risk = sum(t["_risk"] for t in opened.values())
            available_risk = min(params.risk_per_trade, params.daily_loss_limit + realized - reserved_risk)
            available_cash = params.paper_capital + realized - sum(
                t["entry_price"] * t["quantity"] for t in opened.values())
            unit_risk = distance + (entry + stop) * (FEE_RATE + SLIPPAGE_RATE)
            net_reward = sign * (target - entry) - (entry + target) * (FEE_RATE + SLIPPAGE_RATE)
            if net_reward < unit_risk * 1.2:
                continue
            quantity = min(math.floor(available_risk / unit_risk),
                           math.floor(min(available_cash, params.paper_capital * 0.25) / (entry * (1 + FEE_RATE))))
            if quantity < 1:
                continue
            trade = {
                "symbol": symbol, "sequence": len(result[symbol]) + 1, "side": signal.direction,
                "entry_time": iso_time(timestamp), "entry_price": entry, "stop": stop, "target": target,
                "atr": round(signal.atr, 4), "quantity": quantity, "status": "open",
                "exit_time": None, "exit_price": None, "exit_reason": None,
                "pnl_points": 0.0, "pnl": 0.0, "last_price": bar.open,
                "_risk": unit_risk * quantity,
            }
            result[symbol].append(trade)
            opened[symbol] = trade
            count += 1
        for symbol, bar in candles.items():
            trade = opened.get(symbol)
            if trade is None:
                continue
            hit = _exit_price(trade, bar)
            if hit:
                close(symbol, bar, *hit)
            else:
                trade["last_price"] = bar.close
                trade["pnl_points"] = _points(trade["side"], trade["entry_price"], bar.close)
                trade["pnl"] = round(trade["pnl_points"] * trade["quantity"], 2)
        if stop_day():
            continue
        for symbol, trade in opened.items():
            bar = last[symbol]
            sign = 1 if trade["side"] == "long" else -1
            initial_risk = trade["atr"] * params.stop_mult
            if sign * (bar.close - trade["entry_price"]) >= initial_risk:
                # Only the next candle uses this tightened stop; never use hindsight intrabar.
                protected = _tick(trade["entry_price"] * (1 + sign * 2 * (FEE_RATE + SLIPPAGE_RATE)))
                trade["stop"] = max(trade["stop"], protected) if sign == 1 else min(trade["stop"], protected)
    if finalize:
        for symbol in list(opened):
            close(symbol, last[symbol], last[symbol].close, EXIT_SQUARE_OFF)
    for trades in result.values():
        for trade in trades:
            trade.pop("_risk", None)
    return result


def selection_metrics(
    rows: Iterable[dict[str, Any]], cutoff: int, previous_rows: Iterable[dict[str, Any]] = ()
) -> dict[str, Any] | None:
    """Liquidity (traded value) and volatility (day range) from the candles closed by `cutoff`."""
    closed = sorted(
        (row for row in rows if int(row["timestamp"]) + 60 <= cutoff),
        key=lambda row: int(row["timestamp"]),
    )
    if not closed:
        return None
    turnover = sum(float(row["close"]) * int(row.get("volume") or 0) for row in closed)
    first_open = float(closed[0]["open"])
    if turnover <= 0 or first_open <= 0:
        return None
    high = max(float(row["high"]) for row in closed)
    low = min(float(row["low"]) for row in closed)
    closes = [first_open, *(float(row["close"]) for row in closed)]
    path = sum(abs(right - left) for left, right in zip(closes, closes[1:]))
    previous = sorted(previous_rows, key=lambda row: int(row["timestamp"]))[:len(closed)]
    prior_volume = sum(int(row.get("volume") or 0) for row in previous)
    return {
        "turnover": round(turnover, 2),
        "volatility_pct": round((high - low) / first_open * 100, 3),
        "last_price": round(float(closed[-1]["close"]), 2),
        "candles": len(closed),
        "efficiency": abs(closes[-1] - first_open) / path if path else 0.0,
        "move_pct": (closes[-1] - first_open) / first_open * 100,
        "relative_volume": (
            sum(int(row.get("volume") or 0) for row in closed) / prior_volume
            if prior_volume > 0 and len(previous) == len(closed) else None
        ),
    }


def selection_rejections(item: dict[str, Any], direction: str = "both") -> list[str]:
    reasons = []
    if item["candles"] < 5:
        reasons.append("Fewer than 5 closed candles")
    if item["turnover"] < 10000000:
        reasons.append("Turnover below Rs 1 crore")
    if not 0.3 <= item["volatility_pct"] <= 4:
        reasons.append("Range outside 0.3-4%")
    if item["efficiency"] < 0.25:
        reasons.append("Directional efficiency below 0.25")
    if item["relative_volume"] is None:
        reasons.append("Previous-session volume unavailable")
    elif item["relative_volume"] < 0.8:
        reasons.append("Relative volume below 0.8")
    if direction != "both" and (
        item["move_pct"] <= 0 if direction == "long" else item["move_pct"] >= 0
    ):
        reasons.append("Opening momentum opposes trade direction")
    return reasons


def rank_candidates(
    metrics: dict[str, dict[str, Any]], top_n: int, *, improved: bool = False, direction: str = "both"
) -> list[dict[str, Any]]:
    """Ranks symbols by the average of their liquidity and volatility ranks (1 is best).

    Ties go to the more liquid stock. `picked` marks the top `top_n`.
    """
    symbols = list(metrics)
    if improved:
        symbols = [symbol for symbol in symbols if not selection_rejections(metrics[symbol], direction)]
    by_turnover = sorted(symbols, key=lambda item: (-metrics[item]["turnover"], item))
    by_volatility = sorted(symbols, key=lambda item: (-metrics[item]["volatility_pct"], item))
    liquidity_rank = {symbol: index + 1 for index, symbol in enumerate(by_turnover)}
    volatility_rank = {symbol: index + 1 for index, symbol in enumerate(by_volatility)}
    scores = {symbol: (liquidity_rank[symbol] + volatility_rank[symbol]) / 2 for symbol in symbols}
    if improved:
        trend_rank = {symbol: i + 1 for i, symbol in enumerate(
            sorted(symbols, key=lambda item: (-metrics[item]["efficiency"], item)))}
        volume_rank = {symbol: i + 1 for i, symbol in enumerate(
            sorted(symbols, key=lambda item: (-metrics[item]["relative_volume"], item)))}
        scores = {symbol: 0.3 * liquidity_rank[symbol] + 0.2 * volatility_rank[symbol]
                  + 0.3 * trend_rank[symbol] + 0.2 * volume_rank[symbol] for symbol in symbols}
    ordered = sorted(symbols, key=lambda item: (scores[item], liquidity_rank[item], item))
    ranked = [
        {
            "symbol": symbol,
            "rank": position,
            "picked": position <= top_n,
            "liquidity_rank": liquidity_rank[symbol],
            "volatility_rank": volatility_rank[symbol],
            "score": round(scores[symbol], 3),
            "eligible": True,
            "rejection_reasons": [],
            **metrics[symbol],
        }
        for position, symbol in enumerate(ordered, start=1)
    ]
    if improved:
        rejected = rank_candidates({symbol: item for symbol, item in metrics.items() if symbol not in symbols}, top_n)
        # Persisted ranks must stay outside every permitted pick count, even after settings change.
        for position, item in enumerate(rejected, start=max(MAX_PICKS, len(ranked)) + 1):
            item.update(rank=position, picked=False, eligible=False,
                        rejection_reasons=selection_rejections(item, direction))
        ranked.extend(rejected)
    return ranked


def summarize_trades(trades: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Totals for a set of paper trades (open trades count at their mark)."""
    ordered = sorted(trades, key=lambda trade: (trade.get("exit_time") or trade["entry_time"], trade["symbol"]))
    wins = [trade["pnl"] for trade in ordered if trade["status"] == "closed" and trade["pnl"] > 0]
    losses = [trade["pnl"] for trade in ordered if trade["status"] == "closed" and trade["pnl"] < 0]
    equity = peak = drawdown = 0.0
    for trade in ordered:
        equity += trade["pnl"]
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    closed = sum(1 for trade in ordered if trade["status"] == "closed")
    gross_loss = abs(sum(losses))
    return {
        "trades": len(ordered),
        "closed": closed,
        "open": len(ordered) - closed,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / closed * 100, 1) if closed else None,
        "gross_pnl": round(sum(trade["pnl"] for trade in ordered), 2),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
        "profit_factor": round(sum(wins) / gross_loss, 2) if gross_loss else None,
        "max_drawdown": round(drawdown, 2),
        "best": max((trade["pnl"] for trade in ordered), default=None),
        "worst": min((trade["pnl"] for trade in ordered), default=None),
    }


def daily_totals(trades: Iterable[dict[str, Any]], dates: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Per-session totals with a running equity figure; trades carry a `session_date`."""
    days: dict[str, dict[str, Any]] = {
        day: {"date": day, "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0}
        for day in dates
    }
    for trade in trades:
        day = days.setdefault(
            trade["session_date"],
            {"date": trade["session_date"], "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0},
        )
        day["trades"] += 1
        day["pnl"] = round(day["pnl"] + trade["pnl"], 2)
        if trade["status"] == "closed":
            day["wins"] += trade["pnl"] > 0
            day["losses"] += trade["pnl"] < 0
    equity = 0.0
    result = []
    for key in sorted(days):
        equity = round(equity + days[key]["pnl"], 2)
        result.append({**days[key], "equity": equity})
    return result


def symbol_totals(trades: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    symbols: dict[str, dict[str, Any]] = {}
    for trade in trades:
        item = symbols.setdefault(
            trade["symbol"], {"symbol": trade["symbol"], "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0}
        )
        item["trades"] += 1
        item["pnl"] = round(item["pnl"] + trade["pnl"], 2)
        if trade["status"] == "closed":
            item["wins"] += trade["pnl"] > 0
            item["losses"] += trade["pnl"] < 0
    return sorted(symbols.values(), key=lambda item: (-item["pnl"], item["symbol"]))
