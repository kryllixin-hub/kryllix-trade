import json
import tempfile
import time
import unittest
from datetime import date, datetime, time as datetime_time, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import app
import stock_intraday as stock
from stock_intraday import Candle, crossover_signals


class CrossoverSignalTests(unittest.TestCase):
    def test_crossovers_use_closed_candles_and_atr(self) -> None:
        prices = [10, 9, 8, 7, 8, 9, 10, 9, 8]
        candles = [
            Candle(index, price + 1, price - 1, price)
            for index, price in enumerate(prices)
        ]
        signals = crossover_signals(candles, fast_period=2, slow_period=3, atr_period=2)
        self.assertEqual([(signal.timestamp, signal.direction) for signal in signals], [(5, "long"), (8, "short")])
        self.assertEqual([signal.atr for signal in signals], [2, 2])

    def test_rejects_bad_order_or_candle(self) -> None:
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            crossover_signals([Candle(1, 10, 8, 9), Candle(1, 10, 8, 9)])
        with self.assertRaisesRegex(ValueError, "Candle prices"):
            crossover_signals([Candle(1, 10, 8, 11)])

    def test_requires_fast_period_to_be_shorter(self) -> None:
        with self.assertRaisesRegex(ValueError, "shorter"):
            crossover_signals([], fast_period=3, slow_period=3)


DAY = date(2026, 12, 3)


def ts(clock: str, day: date = DAY) -> int:
    return stock.clock_timestamp(day, datetime_time.fromisoformat(clock))


def minute_rows(prices, *, volume=100, start="09:15", day=DAY):
    first = ts(start, day)
    return [
        {"timestamp": first + index * 60, "open": price, "high": price + 1, "low": price - 1,
         "close": price, "volume": volume}
        for index, price in enumerate(prices)
    ]


def params(**changes):
    values = dict(
        timeframe=1, quantity=10, direction="both", entry_start=datetime_time(9, 15),
        square_off=datetime_time(15, 15), fast_period=2, slow_period=3, atr_period=2,
        stop_mult=1.0, target_mult=2.0,
    )
    values.update(changes)
    return stock.Params(**values)


PRICES = [10, 9, 8, 7, 8, 9, 10, 9, 8]


def simulate(prices=PRICES, *, finalize=True, **changes):
    bars = stock.aggregate_candles(minute_rows(prices), 1)
    return stock.simulate_session(bars, DAY, params(**changes), symbol="TEST", finalize=finalize)


class SettingsTests(unittest.TestCase):
    def test_defaults_are_valid_and_updates_are_merged(self) -> None:
        defaults = stock.DEFAULT_SETTINGS
        self.assertEqual(stock.validate_settings({}, defaults), defaults)
        updated = stock.validate_settings(
            {"timeframe_minutes": "5", "quantity": 25, "manual_symbols": "tcs, infy tcs"}, defaults
        )
        self.assertEqual(updated["timeframe_minutes"], 5)
        self.assertEqual(updated["quantity"], 25)
        self.assertEqual(updated["manual_symbols"], ["TCS", "INFY"])

    def test_rejects_invalid_values(self) -> None:
        defaults = stock.DEFAULT_SETTINGS
        for payload, message in (
            ({"timeframe_minutes": 7}, "1, 3, 5 or 15"),
            ({"quantity": 0}, "Shares per paper trade"),
            ({"quantity": True}, "Shares per paper trade"),
            ({"direction": "up"}, "Direction"),
            ({"square_off_time": "15:45"}, "Square-off time"),
            ({"selection_time": "14:00", "square_off_time": "13:59"}, "earlier than"),
            ({"fast_period": 21}, "shorter"),
            ({"stop_atr_mult": 0}, "between 0.1 and 20"),
            ({"manual_symbols": ["bad symbol!"]}, "not a valid NSE symbol"),
            ({"universe_symbols": []}, "at least 1 symbol"),
            ({"improved_mode": "yes"}, "must be on or off"),
            ({"risk_per_trade": float("nan")}, "Risk per trade"),
            ({"improved_mode": True, "daily_loss_limit": 100}, "Risk per trade"),
        ):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, message):
                stock.validate_settings(payload, defaults)

    def test_parses_nse_index_file(self) -> None:
        text = "Company Name,Industry,Symbol,Series,ISIN Code\nA,X,tcs,EQ,1\nB,Y,M&M,EQ,2\n"
        self.assertEqual(stock.parse_index_csv(text), ["TCS", "M&M"])


class AggregationTests(unittest.TestCase):
    def test_candles_align_to_the_open_and_wait_for_close(self) -> None:
        rows = minute_rows([10, 12, 11, 13, 9, 10, 11], volume=5)
        candles = stock.aggregate_candles(rows, 3)
        self.assertEqual([c.timestamp for c in candles], [ts("09:15"), ts("09:18"), ts("09:21")])
        self.assertEqual((candles[0].open, candles[0].high, candles[0].low, candles[0].close, candles[0].volume),
                         (10, 13, 9, 11, 15))
        live = stock.aggregate_candles(rows, 3, as_of=ts("09:19"))
        self.assertEqual([c.timestamp for c in live], [ts("09:15")])


class SimulationTests(unittest.TestCase):
    def test_long_stop_then_short_squared_off(self) -> None:
        long_trade, short_trade = simulate()
        self.assertEqual((long_trade["side"], long_trade["entry_price"], long_trade["stop"], long_trade["target"]),
                         ("long", 9, 7, 13))
        self.assertEqual((long_trade["exit_reason"], long_trade["exit_price"], long_trade["pnl"]),
                         (stock.EXIT_STOP, 7, -20))
        self.assertEqual((short_trade["side"], short_trade["exit_reason"], short_trade["pnl"]),
                         ("short", stock.EXIT_SQUARE_OFF, 0))

    def test_opposite_signal_reverses_an_open_trade(self) -> None:
        long_trade, short_trade = simulate(stop_mult=20, target_mult=20)
        self.assertEqual((long_trade["exit_reason"], long_trade["exit_price"], long_trade["pnl"]),
                         (stock.EXIT_REVERSE, 8, -10))
        self.assertEqual(short_trade["entry_price"], 8)

    def test_long_only_ignores_short_signals(self) -> None:
        trades = simulate(direction="long")
        self.assertEqual([trade["side"] for trade in trades], ["long"])

    def test_no_entry_before_the_start_time(self) -> None:
        self.assertEqual(simulate(entry_start=datetime_time(9, 30)), [])

    def test_unfinished_session_keeps_the_trade_open_at_its_mark(self) -> None:
        trade = simulate(PRICES[:7], finalize=False)[0]
        self.assertEqual((trade["status"], trade["last_price"], trade["pnl"]), ("open", 10, 10))

    def test_candles_after_square_off_are_ignored(self) -> None:
        self.assertEqual(simulate(square_off=datetime_time(9, 20)), [])


class SelectionTests(unittest.TestCase):
    def test_metrics_use_only_closed_candles(self) -> None:
        rows = minute_rows([100, 102, 101], volume=10)
        metrics = stock.selection_metrics(rows, ts("09:17"))
        self.assertEqual(metrics["candles"], 2)
        self.assertEqual(metrics["turnover"], 100 * 10 + 102 * 10)
        self.assertAlmostEqual(metrics["volatility_pct"], 4.0)
        self.assertIsNone(stock.selection_metrics(rows, ts("09:15")))

    def test_ranking_averages_liquidity_and_volatility_ranks(self) -> None:
        metrics = {
            "AAA": {"turnover": 900, "volatility_pct": 1.0},
            "BBB": {"turnover": 500, "volatility_pct": 3.0},
            "CCC": {"turnover": 100, "volatility_pct": 2.0},
        }
        ranked = stock.rank_candidates(metrics, 2)
        self.assertEqual([item["symbol"] for item in ranked], ["BBB", "AAA", "CCC"])
        self.assertEqual([item["picked"] for item in ranked], [True, True, False])

    def test_summary_totals(self) -> None:
        trades = simulate(stop_mult=20, target_mult=20)
        summary = stock.summarize_trades(trades)
        self.assertEqual((summary["trades"], summary["closed"], summary["losses"], summary["gross_pnl"]),
                         (2, 2, 1, -10))

    def test_quality_ranking_rejects_chop_missing_volume_and_wrong_direction(self) -> None:
        base = dict(turnover=20000000, volatility_pct=1, candles=15,
                    efficiency=0.8, move_pct=0.5, relative_volume=1.5)
        metrics = {
            "GOOD": base, "CHOP": {**base, "efficiency": 0.1},
            "MISSING": {**base, "relative_volume": None},
            "DOWN": {**base, "move_pct": -0.5},
        }
        ranked = stock.rank_candidates(metrics, 5, improved=True, direction="long")
        self.assertEqual([item["symbol"] for item in ranked if item["picked"]], ["GOOD"])
        self.assertTrue(all(item["rank"] > stock.MAX_PICKS for item in ranked if not item["picked"]))

    def test_selection_does_not_use_future_candles_for_relative_volume(self) -> None:
        rows = minute_rows([100, 101, 999], volume=100)
        previous = minute_rows([100, 100, 100], volume=50, day=DAY - timedelta(days=1))
        result = stock.selection_metrics(rows, ts("09:17"), previous)
        self.assertEqual(result["relative_volume"], 2)
        self.assertEqual(result["move_pct"], 1)
        self.assertEqual(result["efficiency"], 1)


class ImprovedSimulationTests(unittest.TestCase):
    def bars(self, start="09:30", closes=(100, 100, 100)):
        return stock.aggregate_candles(minute_rows(closes, start=start), 1)

    def signal(self, clock="09:30"):
        return stock.Signal(ts(clock), "long", 100, 2)

    def test_next_open_risk_sizing_and_shared_capital(self) -> None:
        bars = self.bars()
        series = {name: bars for name in ("AAA", "BBB", "CCC", "DDD", "EEE")}
        with patch.object(stock, "_filtered_signals", return_value={ts("09:30"): self.signal()}):
            result = stock.simulate_portfolio(series, DAY, params(improved_mode=True), finalize=False)
        trades = [t for items in result.values() for t in items]
        self.assertTrue(trades)
        self.assertTrue(all(t["entry_time"] == stock.iso_time(ts("09:31")) for t in trades))
        self.assertTrue(all(t["entry_price"] == 100.02 for t in trades))
        self.assertLessEqual(sum(t["quantity"] * t["entry_price"] for t in trades), 100000)
        self.assertLessEqual(sum((t["entry_price"] - t["stop"]
            + (t["entry_price"] + t["stop"]) * (stock.FEE_RATE + stock.SLIPPAGE_RATE)) * t["quantity"]
            for t in trades), 750)
        self.assertTrue(all(t["quantity"] <= 250 for t in trades))

    def test_gap_stop_and_daily_cutoff_block_later_signals(self) -> None:
        bars = self.bars(closes=(100, 100, 90, 100, 100))
        signals = {ts("09:30"): self.signal(), ts("09:33"): self.signal("09:33")}
        with patch.object(stock, "_filtered_signals", return_value=signals):
            result = stock.simulate_portfolio({"AAA": bars, "BBB": bars}, DAY,
                params(improved_mode=True, daily_loss_limit=250), finalize=True)
        trades = result["AAA"] + result["BBB"]
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], stock.EXIT_STOP)
        self.assertLess(trades[0]["exit_price"], 91)
        self.assertLess(trades[0]["pnl"], -250)  # gaps can exceed the configured cutoff

    def test_profit_lock_squares_off_portfolio_and_blocks_reentry(self) -> None:
        bars = self.bars(closes=(100, 100, 102, 100, 100))
        with patch.object(stock, "_filtered_signals", return_value={
            ts("09:30"): self.signal(), ts("09:33"): self.signal("09:33")}):
            result = stock.simulate_portfolio({"AAA": bars}, DAY,
                params(improved_mode=True, daily_profit_target=100), finalize=True)
        self.assertEqual(len(result["AAA"]), 1)
        self.assertEqual(result["AAA"][0]["exit_reason"], "Daily profit lock")
        self.assertGreater(stock.estimated_net(result["AAA"][0]), 100)

    def test_unaffordable_position_is_not_opened(self) -> None:
        with patch.object(stock, "_filtered_signals", return_value={ts("09:30"): self.signal()}):
            self.assertEqual(stock.simulate_portfolio({"AAA": self.bars()}, DAY,
                params(improved_mode=True, paper_capital=100), finalize=True), {"AAA": []})

    def test_filters_require_volume_and_do_not_look_ahead(self) -> None:
        bars = [Candle(ts("09:15") + i * 60, 100 + i * .04 + .5, 100 + i * .04 - .5,
                       100 + i * .04, 100 + i * .04 - .4, 200 if i == 60 else 100)
                for i in range(61)]
        signal = stock.Signal(bars[-1].timestamp, "long", bars[-1].close, 1)
        with patch.object(stock, "crossover_signals", return_value=[signal]):
            self.assertIn(signal.timestamp, stock._filtered_signals(bars, params(improved_mode=True)))
            future = bars + [Candle(bars[-1].timestamp + 60, 201, 199, 200, 200, 999999)]
            self.assertIn(signal.timestamp, stock._filtered_signals(future, params(improved_mode=True)))
            weak = bars[:-1] + [Candle(bars[-1].timestamp, bars[-1].high, bars[-1].low,
                                      bars[-1].close, bars[-1].open, 100)]
            self.assertNotIn(signal.timestamp, stock._filtered_signals(weak, params(improved_mode=True)))

    def test_break_even_stop_only_applies_to_subsequent_candles(self) -> None:
        bars = self.bars(closes=(100, 100, 102.5, 100))
        with patch.object(stock, "_filtered_signals", return_value={ts("09:30"): self.signal()}):
            result = stock.simulate_portfolio({"AAA": bars}, DAY, params(improved_mode=True), finalize=True)
        trade = result["AAA"][0]
        self.assertEqual(trade["exit_time"], stock.iso_time(ts("09:33")))
        self.assertEqual(trade["exit_reason"], stock.EXIT_STOP)
        self.assertGreater(trade["stop"], trade["entry_price"])

    def test_intrabar_profit_cannot_fund_another_entry_at_the_same_open(self) -> None:
        first = self.bars(closes=(100, 100, 100, 100))
        first[2] = Candle(ts("09:32"), 105, 99, 104, 100, 100)
        other = self.bars(closes=(100, 100, 100, 100))
        with patch.object(stock, "_filtered_signals", side_effect=[
            {ts("09:30"): self.signal()}, {ts("09:31"): self.signal("09:31")}]):
            result = stock.simulate_portfolio({"AAA": first, "BBB": other}, DAY,
                params(improved_mode=True, daily_loss_limit=250), finalize=True)
        self.assertEqual(result["AAA"][0]["exit_reason"], stock.EXIT_TARGET)
        self.assertEqual(result["BBB"], [])


class StockBackendTests(unittest.TestCase):
    PATTERN = [110, 109, 108, 107, 108, 109, 110, 109, 108]

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "test.sqlite3"
        app.initialize_db(self.path)
        app.STOCK_STATE.update(
            last_run="", last_error="", finalized="", missing=[], master_at=None, rank_retry_at=None
        )
        with app.connect_db(self.path) as db:
            app.update_stock_settings(
                db,
                {"universe_symbols": ["AAA", "BBB"], "top_n": 1, "fast_period": 2,
                 "slow_period": 3, "atr_period": 2},
            )
        master = {name: {"security_id": str(index), "name": name} for index, name in enumerate(["AAA", "BBB", "CCC"], 1)}
        patches = [
            patch.object(app, "_stock_load_instrument_master", return_value=master),
            patch.object(app, "_stock_api", return_value=MagicMock()),
            patch.object(app, "_dispatch_toasts"),
            patch.object(app, "_stock_day_candles", side_effect=self.fake_candles),
            patch.object(app, "_backtest_through_date", return_value=date(2026, 12, 31)),
        ]
        self.toasts = patches[2].start()
        for item in (patches[0], patches[1], patches[3], patches[4]):
            item.start()
        app._stock_api.return_value.post.return_value = {
            "data": {"NSE_EQ": {str(index): {"last_price": 108, "last_trade_time": "10:30:00"}
                                for index in range(1, 4)}}
        }
        for item in patches:
            self.addCleanup(item.stop)

    def rows(self, day, *, volume, spike=False, pattern=()):
        rows = []
        for minute in range(375):
            price = 100.0
            if pattern and minute >= 25:
                price = pattern[min(minute - 25, len(pattern) - 1)]
            high, low = price + 0.5, price - 0.5
            if spike and minute == 3:
                high, low = 105.0, 95.0
            rows.append({"timestamp": ts("09:15", day) + minute * 60, "open": price, "high": high,
                         "low": low, "close": price, "volume": volume})
        return rows

    def fake_candles(self, api, security_id, start, end):
        names = {"1": "AAA", "2": "BBB", "3": "CCC"}
        name = names[security_id]
        result = {}
        day = start
        while day <= end:
            if day.weekday() < 5:
                result[day] = (
                    self.rows(day, volume=1000, spike=True, pattern=self.PATTERN)
                    if name == "AAA" else self.rows(day, volume=10)
                )
            day += timedelta(days=1)
        return result

    def at(self, clock):
        return datetime.combine(DAY, datetime_time.fromisoformat(clock), app.IST)

    def stored(self, table="stock_trades"):
        with app.connect_db(self.path) as db:
            return [dict(row) for row in db.execute(f"SELECT * FROM {table}")]

    def test_ranks_at_selection_then_paper_trades_only_the_pick(self) -> None:
        self.assertEqual(app._stock_tick(self.path, self.at("09:30"))["state"], "waiting")
        result = app._stock_tick(self.path, self.at("10:30"))
        self.assertEqual(result["state"], "running")
        picks = self.stored("stock_picks")
        self.assertEqual({row["symbol"]: row["pick_rank"] for row in picks}, {"AAA": 1, "BBB": 2})
        trades = self.stored()
        self.assertTrue(trades)
        self.assertEqual({trade["symbol"] for trade in trades}, {"AAA"})
        self.assertTrue(all(trade["entry_time"][11:16] >= "09:30" for trade in trades))
        self.assertTrue(self.toasts.called)
        self.assertTrue(self.stored("alerts"))
        again = app._stock_tick(self.path, self.at("10:31"))
        self.assertEqual(again["state"], "running")
        self.assertEqual(len(self.stored()), len(trades))

    def test_close_of_day_squares_off_and_stops_further_runs(self) -> None:
        self.assertEqual(app._stock_tick(self.path, self.at("15:20"))["state"], "finished")
        self.assertTrue(self.stored())
        self.assertNotIn("open", {trade["status"] for trade in self.stored()})
        self.assertEqual(app._stock_tick(self.path, self.at("15:25"))["state"], "finished")

    def test_changed_ranking_rules_do_not_reuse_old_picks(self) -> None:
        app._stock_tick(self.path, self.at("10:30"))
        with app.connect_db(self.path) as db:
            app.update_stock_settings(db, {"selection_time": "10:15"})
        with patch.object(app, "_stock_rank_session", wraps=app._stock_rank_session) as rank:
            app._stock_tick(self.path, self.at("10:32"))
        rank.assert_called_once()
        with app.connect_db(self.path) as db:
            stored = json.loads(db.execute("SELECT result_json FROM stock_selection_diagnostics").fetchone()[0])
        self.assertEqual(stored["settings"]["selection_time"], "10:15")

    def test_closed_day_and_paused_strategy_do_nothing(self) -> None:
        with app.connect_db(self.path) as db:
            app.upsert_holiday(db, {"date": DAY.isoformat(), "description": "Test holiday"})
        self.assertEqual(app._stock_tick(self.path, self.at("10:30"))["state"], "closed")
        with app.connect_db(self.path) as db:
            db.execute("DELETE FROM holidays")
            app.update_stock_settings(db, {"auto_run": False})
        self.assertEqual(app._stock_tick(self.path, self.at("10:30"))["state"], "paused")
        self.assertFalse(self.stored("stock_picks"))

    def test_live_quotes_mark_open_positions_without_changing_fills(self) -> None:
        with app.connect_db(self.path) as db:
            for sequence, side in ((1, "long"), (2, "short")):
                db.execute(
                    "INSERT INTO stock_trades (session_date, symbol, sequence, side, entry_time, entry_price, "
                    "stop, target, atr, quantity, status, pnl_points, pnl, last_price, timeframe, updated_at) "
                    "VALUES (?, 'AAA', ?, ?, ?, 100, 95, 110, 1, 10, 'open', 0, 0, 100, 5, '')",
                    (DAY.isoformat(), sequence, side, self.at("10:00").isoformat()),
                )
        api = MagicMock()
        api.post.return_value = {"data": {"NSE_EQ": {"1": {"last_price": 103.25, "last_trade_time": "10:30:00"}}}}
        app._stock_mark_quotes(self.path, api, {"AAA": "1"}, self.at("10:30"))
        rows = self.stored()
        self.assertEqual([row["pnl"] for row in rows], [32.5, -32.5])
        self.assertTrue(all(row["status"] == "open" and row["entry_price"] == 100 for row in rows))
        api.post.assert_called_once_with("/marketfeed/quote", {"NSE_EQ": [1]})
        api.post.return_value = {"data": {"NSE_EQ": {"1": {"last_price": float("nan")}}}}
        with self.assertRaisesRegex(app.DhanApiError, "valid live stock quote"):
            app._stock_mark_quotes(self.path, api, {"AAA": "1"}, self.at("10:31"))
        self.assertEqual(self.stored(), rows)

    def test_candle_cache_reuses_history_but_refreshes_live_day_and_close(self) -> None:
        now = self.at("10:30")
        with patch.object(app, "datetime") as clock, patch.object(
            app, "_stock_day_candles", side_effect=self.fake_candles
        ) as fetch:
            clock.now.return_value = now
            clock.fromisoformat.side_effect = datetime.fromisoformat
            first = app._stock_cached_candles(self.path, MagicMock(), "1", DAY - timedelta(days=1), DAY)
            self.assertTrue(first[DAY - timedelta(days=1)])
            self.assertLessEqual(first[DAY][-1]["timestamp"], now.timestamp())
            clock.now.return_value = now + timedelta(seconds=30)
            self.assertEqual(app._stock_cached_candles(self.path, MagicMock(), "1", DAY - timedelta(days=1), DAY), first)
            fetch.assert_called_once()
            clock.now.return_value = now + timedelta(seconds=60)
            app._stock_cached_candles(self.path, MagicMock(), "1", DAY - timedelta(days=1), DAY)
            self.assertEqual(fetch.call_args.args[-2:], (DAY, DAY))
            clock.now.return_value = self.at("15:30")
            app._stock_cached_candles(self.path, MagicMock(), "1", DAY, DAY)
            count = fetch.call_count
            clock.now.return_value = self.at("15:31")
            app._stock_cached_candles(self.path, MagicMock(), "1", DAY, DAY)
            self.assertEqual(fetch.call_count, count)

    def test_backtest_zero_trade_days_explain_rejected_candidates(self) -> None:
        with app.connect_db(self.path) as db:
            settings = app._read_stock_settings(db)
        settings["improved_mode"] = True
        fetched = self.fake_candles(None, "1", DAY - timedelta(days=1), DAY)
        series = {"AAA": {day: [app._stock_slim(row) for row in rows] for day, rows in fetched.items()}}
        result = app._stock_replay_backtest(series, [DAY], settings, [])
        self.assertEqual(result["summary"]["trades"], 0)
        self.assertEqual(result["daily"], [
            {"date": DAY.isoformat(), "trades": 0, "wins": 0, "losses": 0, "pnl": 0, "equity": 0}
        ])
        session = result["sessions"][0]
        self.assertEqual((session["candidates"], session["qualified"], session["picks"]), (1, 0, []))
        self.assertIn("Turnover below Rs 1 crore", session["rejections"])
        self.assertIn("No stocks passed", session["note"])

    def test_manual_watchlist_adds_validates_and_closes_removed_stock(self) -> None:
        app._stock_tick(self.path, self.at("10:30"))
        with self.assertRaisesRegex(app.RequestError, "not an NSE EQ stock"):
            app._stock_update_watchlist(self.path, "add", "NOPE")
        result = app._stock_update_watchlist(self.path, "add", "ccc")
        self.assertEqual(result["settings"]["manual_symbols"], ["CCC"])
        with self.assertRaisesRegex(app.RequestError, "already"):
            app._stock_update_watchlist(self.path, "add", "CCC")
        with app.connect_db(self.path) as db:
            self.assertEqual(
                {item["symbol"]: item["source"] for item in app._stock_active_symbols(db, DAY, app._read_stock_settings(db))},
                {"AAA": "auto", "CCC": "manual"},
            )
        with app.connect_db(self.path) as db:
            db.execute(
                "INSERT INTO stock_trades (session_date, symbol, sequence, side, entry_time, entry_price, stop, "
                "target, atr, quantity, status, pnl_points, pnl, last_price, timeframe, updated_at) VALUES "
                "(?, 'CCC', 1, 'long', ?, 100, 99, 102, 1, 10, 'open', 0, 0, 101, 1, '')",
                (DAY.isoformat(), self.at("10:00").isoformat()),
            )
        app._stock_close_orphans(self.path, DAY, {"AAA"}, self.at("10:32"))
        orphan = [row for row in self.stored() if row["symbol"] == "CCC"][0]
        self.assertEqual((orphan["status"], orphan["exit_reason"], orphan["pnl"]), ("closed", "Removed from selection", 10.0))

    def test_overview_payload_reports_selection_and_trades(self) -> None:
        app._stock_tick(self.path, self.at("15:20"))
        overview = app._stock_overview_payload(self.path, DAY.isoformat())
        self.assertEqual(overview["phase"], "history")
        self.assertEqual([item["symbol"] for item in overview["active"]], ["AAA"])
        self.assertTrue(overview["picks"][0]["picked"])
        self.assertFalse(overview["picks"][1]["picked"])
        self.assertEqual(overview["summary"]["trades"], len(overview["trades"]))
        payload = app._stock_trades_payload(self.path, DAY.isoformat(), DAY.isoformat())
        self.assertEqual(payload["daily"][0]["trades"], payload["summary"]["trades"])

    def test_backtest_replays_each_day_with_prior_day_warmup(self) -> None:
        start, end = DAY - timedelta(days=1), DAY
        run = app._stock_start_backtest(self.path, start, end)
        for _ in range(100):
            run = app._stock_backtest_payload(self.path, run["run_id"])
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(run["status"], "complete", run["error_message"])
        result = run["result"]
        self.assertEqual([item["date"] for item in result["sessions"]], [start.isoformat(), end.isoformat()])
        self.assertTrue(result["trades"])
        self.assertEqual({trade["symbol"] for trade in result["trades"]}, {"AAA"})
        self.assertEqual(result["summary"]["trades"], len(result["trades"]))
        self.assertEqual(set(result["comparison"]), {"baseline", "improved"})
        self.assertEqual(result["comparison"]["baseline"]["trades"], result["trades"])
        self.assertEqual(result["comparison"]["improved"]["evaluation"]["sessions"], 2)
        with app.connect_db(self.path) as db:
            self.assertFalse(app._read_stock_settings(db)["improved_mode"])
        self.assertNotIn("open", {trade["status"] for trade in result["trades"]})
        self.assertEqual(app._stock_backtest_payload(self.path)["runs"][0]["run_id"], run["run_id"])
        with self.assertRaisesRegex(app.RequestError, "31 calendar days"):
            app._stock_start_backtest(self.path, DAY - timedelta(days=40), DAY)

    def test_backtest_trades_manual_stocks_without_ranking_them(self) -> None:
        with app.connect_db(self.path) as db:
            app.update_stock_settings(db, {"manual_symbols": ["CCC"]})
        run = app._stock_start_backtest(self.path, DAY, DAY)
        for _ in range(100):
            run = app._stock_backtest_payload(self.path, run["run_id"])
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(run["status"], "complete", run["error_message"])
        picks = {item["symbol"]: item for item in run["result"]["sessions"][0]["picks"]}
        self.assertEqual((picks["AAA"]["source"], picks["AAA"]["rank"]), ("auto", 1))
        self.assertEqual((picks["CCC"]["source"], picks["CCC"]["rank"]), ("manual", None))

    def test_backtest_preview_is_validated_and_never_changes_saved_rules(self) -> None:
        with self.assertRaisesRegex(app.RequestError, "valid strategy settings"):
            app._stock_start_backtest(self.path, DAY, DAY, {"unknown": True})
        run = app._stock_start_backtest(self.path, DAY, DAY, stock.RESEARCH_PROFILE)
        for _ in range(100):
            run = app._stock_backtest_payload(self.path, run["run_id"])
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(run["status"], "complete", run["error_message"])
        self.assertTrue(run["result"]["settings"]["improved_mode"])
        self.assertEqual(run["result"]["settings"]["selection_time"], "09:35")
        with app.connect_db(self.path) as db:
            saved = app._read_stock_settings(db)
            self.assertFalse(saved["improved_mode"])
            self.assertEqual(saved["selection_time"], "09:30")

    def test_master_switch_is_persistent_independent_and_blocks_force_refresh(self) -> None:
        result = app._update_strategy_control(self.path, {
            "strategy_id": stock.STRATEGY_ID, "enabled": False,
        })
        enabled = {item["id"]: item["enabled"] for item in result["strategies"]}
        self.assertEqual(enabled, {app.STRATEGY_ID: True, stock.STRATEGY_ID: False})
        with app.connect_db(self.path) as db:
            self.assertTrue(app._read_stock_settings(db)["auto_run"])
        with patch.object(app, "_stock_api") as api:
            with self.assertRaises(app.StrategyDisabledError):
                app._stock_tick(self.path, self.at("10:30"), force=True)
            api.assert_not_called()
        app._update_strategy_control(self.path, {"strategy_id": stock.STRATEGY_ID, "enabled": True})
        self.assertEqual(app._stock_tick(self.path, self.at("10:30"))["state"], "running")

    def test_master_switch_refuses_open_stock_and_live_test_positions(self) -> None:
        app._stock_tick(self.path, self.at("10:30"))
        with self.assertRaisesRegex(app.RequestError, "Close all open positions"):
            app._update_strategy_control(self.path, {"strategy_id": stock.STRATEGY_ID, "enabled": False})
        app._stock_tick(self.path, self.at("15:20"), force=True)
        app._update_strategy_control(self.path, {"strategy_id": stock.STRATEGY_ID, "enabled": False})
        with app.connect_db(self.path) as db:
            db.execute(
                "INSERT INTO live_tests VALUES (1, ?, 'running', '', '', ?)",
                (DAY.isoformat(), '[{"entries":[{"status":"open"}]}]'),
            )
        with patch.object(app, "_verify_no_broker_positions") as broker:
            with self.assertRaisesRegex(app.RequestError, "Close all open positions"):
                app._update_strategy_control(self.path, {"strategy_id": app.STRATEGY_ID, "enabled": False})
            broker.assert_not_called()

    def test_master_switch_cannot_race_an_active_request(self) -> None:
        with app._strategy_activity(self.path, stock.STRATEGY_ID):
            with self.assertRaisesRegex(app.RequestError, "processing a request"):
                app._update_strategy_control(self.path, {"strategy_id": stock.STRATEGY_ID, "enabled": False})
        self.assertNotIn(app._strategy_key(self.path, stock.STRATEGY_ID), app.STRATEGY_ACTIVITY)
        app._update_strategy_control(self.path, {"strategy_id": stock.STRATEGY_ID, "enabled": False})

    def test_disabled_http_route_never_dispatches_to_strategy(self) -> None:
        for strategy_id in app.STRATEGY_NAMES:
            app._update_strategy_control(self.path, {"strategy_id": strategy_id, "enabled": False})
        cases = [
            ("GET", "/api/stock/candles?symbol=AAA&date=2026-12-03", stock.STRATEGY_ID),
            ("POST", "/api/stock/refresh", stock.STRATEGY_ID),
            ("GET", "/api/market-holdings", app.STRATEGY_ID),
            ("POST", "/api/dhan/create-session", app.STRATEGY_ID),
        ]
        for method, route, strategy_id in cases:
            handler = object.__new__(app.AppHandler)
            handler.path = route
            with patch.object(app, "DB_PATH", self.path), \
                    patch.object(handler, "_require_active_license", return_value=True), \
                    patch.object(handler, f"_do_{method}") as dispatch, \
                    patch.object(handler, "_send_json") as response:
                getattr(handler, f"do_{method}")()
                dispatch.assert_not_called()
                self.assertEqual(response.call_args.args[0], 409)
                self.assertEqual(response.call_args.args[1]["strategy_disabled"], strategy_id)

    def test_broker_positions_pending_orders_and_bad_data_fail_closed(self) -> None:
        with app.connect_db(self.path) as db:
            db.execute("INSERT INTO dhan_orders VALUES (?, 'CALL', '123', 'order-1', '')", (DAY.isoformat(),))
        responses = [
            ({"data": [{"securityId": "123", "netQty": -50}]}, {"data": []}),
            ({"data": []}, {"data": [{"orderId": "order-1", "orderStatus": "PENDING"}]}),
            ({"data": []}, {"data": [{"orderId": "order-1", "orderStatus": "TRADED"}]}),
            ({"data": [{"securityId": "123"}]}, {"data": []}),
        ]
        for positions, orders in responses:
            api = MagicMock()
            api.get.side_effect = [positions, orders]
            with patch.object(app, "DhanApi", return_value=api), \
                    patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "test"}):
                with self.assertRaises(app.RequestError):
                    app._update_strategy_control(self.path, {"strategy_id": app.STRATEGY_ID, "enabled": False})
                self.assertTrue(app._strategy_enabled_at(self.path, app.STRATEGY_ID))
        api = MagicMock()
        api.get.side_effect = [
            {"data": [{"securityId": "123", "netQty": 0}, {"securityId": "OTHER", "netQty": 1}]},
            {"data": [{"orderId": "order-1", "orderStatus": "CLOSED"}]},
        ]
        with patch.object(app, "DhanApi", return_value=api), \
                patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "test"}):
            app._update_strategy_control(self.path, {"strategy_id": app.STRATEGY_ID, "enabled": False})
        self.assertFalse(app._strategy_enabled_at(self.path, app.STRATEGY_ID))

    def test_disabled_schedulers_make_no_strategy_or_dhan_calls(self) -> None:
        for strategy_id in app.STRATEGY_NAMES:
            app._update_strategy_control(self.path, {"strategy_id": strategy_id, "enabled": False})
        for scheduler in (app._session_scheduler, app._gap_scheduler, app._live_monitor,
                          app._stock_scheduler, app._dhan_token_scheduler):
            stop = MagicMock()
            stop.is_set.side_effect = [False, True]
            with patch.object(app, "DB_PATH", self.path), \
                    patch.object(app, "_background_license_active", return_value=True), \
                    patch.object(app, "_license_snapshot", return_value={"active": True}), \
                    patch.object(app, "_session_scheduler_tick") as session, \
                    patch.object(app, "_refresh_gap_scenarios") as gap, \
                    patch.object(app, "_live_monitor_tick") as live, \
                    patch.object(app, "_market_entries_tick") as entries, \
                    patch.object(app, "_dhan_orders_tick") as orders, \
                    patch.object(app, "_stock_tick") as stocks, \
                    patch.object(app, "_ensure_dhan_credentials") as authorize, \
                    patch.object(app, "_request_dhan_json") as network:
                scheduler(stop)
                for mock in (session, gap, live, entries, orders, stocks, authorize, network):
                    mock.assert_not_called()

    def test_interrupted_backtests_do_not_permanently_block_master_switch(self) -> None:
        with app.connect_db(self.path) as db:
            db.execute("INSERT INTO stock_backtest_runs (run_id, created_at, from_date, to_date, status) "
                       "VALUES ('interrupted', '', ?, ?, 'running')", (DAY.isoformat(), DAY.isoformat()))
        with self.assertRaisesRegex(app.RequestError, "Finish this strategy's backtest"):
            app._update_strategy_control(self.path, {"strategy_id": stock.STRATEGY_ID, "enabled": False})
        app._recover_interrupted_backtests(self.path)
        app._update_strategy_control(self.path, {"strategy_id": stock.STRATEGY_ID, "enabled": False})
        with app.connect_db(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM stock_backtest_runs").fetchone()[0], "failed")

    def test_broker_list_adapter_preserves_existing_strict_response_shape(self) -> None:
        response = MagicMock()
        response.read.return_value = b"[]"
        with self.assertRaisesRegex(app.DhanApiError, "unexpected response shape"):
            app._response_json(response)
        self.assertEqual(app._response_json(response, allow_list=True), {"data": []})

if __name__ == "__main__":
    unittest.main()
