import base64
import io
import json
import logging
import socket
import urllib.error
import sqlite3
import tempfile
import unittest
import hashlib
import os
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta, time as datetime_time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import MagicMock, call, patch

import dhan_share
import app
import buying
import silver

dhan_share.ENABLED = False  # tests never read or write the real shared Dhan token

class StrategyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        app.initialize_db(self.db_path)
        self.record_session_lot_sizes = app._record_session_lot_sizes
        lot_recorder = patch.object(app, "_record_session_lot_sizes")
        lot_recorder.start()
        self.addCleanup(lot_recorder.stop)
        app._set_license_state(active=True, message="Test license active.")

    def tearDown(self) -> None:
        data_dir = str(self.db_path.expanduser().resolve())
        with app.SESSION_PREVIEW_LOCK:
            for key in [
                key for key in app.SESSION_PREVIEWS if key[0] == data_dir
            ]:
                app.SESSION_PREVIEWS.pop(key, None)
                app.SESSION_LAST_ATTEMPT.pop(key, None)
                app.SESSION_LAST_ERROR.pop(key, None)
        self.temp_dir.cleanup()

    def save_market_sample(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.add_or_update_bar(
                db, {"date": "2026-11-18", "high": 25390.8, "low": 25141.8}
            )
            app.add_or_update_bar(
                db, {"date": "2026-11-17", "high": 25501.35, "low": 25267.3}
            )

    def test_market_cache_reuses_complete_sessions_and_limits_window(self) -> None:
        day = date(2026, 12, 1)
        opening = datetime(2026, 12, 1, 9, 15, tzinfo=app.IST)
        candles = [
            {"timestamp": int((opening + timedelta(minutes=i)).timestamp()),
             "time": (opening + timedelta(minutes=i)).isoformat(),
             "open": 100, "high": 105, "low": 95, "close": 100, "volume": 1}
            for i in range(375)
        ]
        with patch.object(app, "_dhan_intraday_option_bars", return_value={day: candles}) as fetch:
            result = app._cached_market_bars(
                self.db_path, MagicMock(), "123", day, day,
                exchange_segment="NSE_FNO", instrument="OPTIDX"
            )
            window = app._cached_market_bars(
                self.db_path, MagicMock(), "123", day, day,
                exchange_segment="NSE_FNO", instrument="OPTIDX",
                end_time=opening + timedelta(minutes=15)
            )
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(len(result[day]), 375)
        self.assertEqual(len(window[day]), 15)
        with app.connect_db(self.db_path) as db:
            self.assertTrue(app._load_market_candles(db, "123", "NSE_FNO", "OPTIDX", day)[1])

    def test_market_cache_retries_partial_data_without_downgrading_exact_candles(self) -> None:
        day = date(2026, 12, 1)
        now = datetime(2026, 12, 2, 16, tzinfo=app.IST)
        stamp = int(datetime(2026, 12, 1, 9, 15, tzinfo=app.IST).timestamp())
        candle = {"timestamp": stamp, "time": datetime.fromtimestamp(stamp, app.IST).isoformat(),
                  "open": 100, "high": 105, "low": 95, "close": 100, "volume": 1}
        with app.connect_db(self.db_path) as db:
            app._store_market_candles(db, "123", "NSE_FNO", "OPTIDX", day, [candle], now)
            app._store_market_candles(
                db, "123", "NSE_FNO", "OPTIDX", day,
                [{**candle, "high": 200}], now, source="expired_options"
            )
            stored, complete = app._load_market_candles(db, "123", "NSE_FNO", "OPTIDX", day)
        self.assertFalse(complete)
        self.assertEqual(stored[0]["high"], 105)
        self.assertEqual(stored[0]["source"], "dhan_intraday")
        # A thin contract: Dhan's full-day answer for a finished day has only the minutes
        # that traded. Nothing more can arrive, so it is saved as final and not asked again.
        with patch.object(app, "_dhan_intraday_option_bars", return_value={day: [candle]}) as fetch:
            for _ in range(2):
                app._cached_market_bars(
                    self.db_path, MagicMock(), "123", day, day,
                    exchange_segment="NSE_FNO", instrument="OPTIDX"
                )
        self.assertEqual(fetch.call_count, 1)
        # A partial window (09:15-09:30) of a past day is not final: the full day is fetched later.
        other = date(2026, 12, 2)
        early = {**candle, "timestamp": int(datetime(2026, 12, 2, 9, 15, tzinfo=app.IST).timestamp())}
        with patch.object(app, "_dhan_intraday_option_bars", return_value={other: [early]}):
            app._cached_market_bars(
                self.db_path, MagicMock(), "124", other, other, exchange_segment="NSE_FNO",
                instrument="OPTIDX", end_time=datetime(2026, 12, 2, 9, 30, tzinfo=app.IST))
        with app.connect_db(self.db_path) as db:
            self.assertFalse(app._load_market_candles(db, "124", "NSE_FNO", "OPTIDX", other)[1])

    def test_market_cache_does_not_rerequest_a_past_day_dhan_reported_empty(self) -> None:
        day = date(2026, 12, 1)
        with patch.object(app, "_dhan_intraday_option_bars", return_value={}) as fetch:
            for _ in range(3):
                result = app._cached_market_bars(
                    self.db_path, MagicMock(), "47900", day, day,
                    exchange_segment="NSE_FNO", instrument="OPTIDX"
                )
        self.assertEqual(fetch.call_count, 1)
        self.assertNotIn(day, result)
        with app.connect_db(self.db_path) as db:
            message = db.execute(
                "SELECT error_message FROM market_cache_attempts WHERE security_id='47900'"
            ).fetchone()[0]
            db.execute("UPDATE market_cache_attempts SET attempted_at='2026-01-01T00:00:00+05:30'")
        self.assertEqual(message, app.MARKET_NO_CANDLES)
        with patch.object(app, "_dhan_intraday_option_bars", return_value={}) as fetch:
            app._cached_market_bars(
                self.db_path, MagicMock(), "47900", day, day,
                exchange_segment="NSE_FNO", instrument="OPTIDX"
            )
        self.assertEqual(fetch.call_count, 1)

    def test_holdings_do_not_warn_about_contracts_expired_before_today(self) -> None:
        current = datetime(2026, 12, 4, 16, tzinfo=app.IST)
        record = {"security_id": "47900", "session_date": "2026-11-26", "expiry": "2026-12-01"}
        with (
            patch.object(app, "_resolve_contract_lot_sizes", return_value={"47900": 65}),
            patch.object(app, "_holdings_candles", return_value={}),
            patch.object(app, "DhanApi"),
        ):
            _, _, _, warnings = app._holdings_market_data(
                self.db_path, {"client_id": "test"}, [record], current
            )
            live = {**record, "expiry": "2026-12-08"}
            _, _, _, live_warnings = app._holdings_market_data(
                self.db_path, {"client_id": "test"}, [live], current
            )
        self.assertEqual(warnings, [])
        self.assertTrue(live_warnings)

    def test_cache_status_separates_no_data_days_from_failures(self) -> None:
        now = datetime(2026, 12, 4, 16, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            db.executemany(
                "INSERT INTO market_cache_attempts VALUES ('NSE_FNO', 'OPTIDX', ?, ?, ?, ?)",
                [("47900", "2026-11-26", now.isoformat(), app.MARKET_NO_CANDLES),
                 ("47900", "2026-11-27", now.isoformat(), app.MARKET_NO_CANDLES),
                 ("123", "2026-12-01", now.isoformat(), "HTTP 429")],
            )
            cache = app._automation_status(db, now)["market_cache"]
        self.assertEqual(
            (cache["failed_attempts"], cache["no_data_days"], cache["no_data_contracts"]),
            (1, 2, 1),
        )
        self.assertEqual(cache["latest_failure"]["error_message"], "HTTP 429")

    def test_no_internet_is_an_offline_pause_not_a_failed_download(self) -> None:
        offline = urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
        with patch.object(app.urllib.request, "urlopen", side_effect=offline):
            with self.assertRaises(app.DhanOfflineError) as raised:
                app._request_dhan_json("https://api.dhan.co/v2/charts/intraday", method="POST", payload={})
        self.assertIn("No internet connection", str(raised.exception))
        self.assertNotIn("getaddrinfo", str(raised.exception))
        now = datetime(2026, 12, 4, 16, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            db.executemany(
                "INSERT INTO market_cache_attempts VALUES ('NSE_FNO', 'OPTIDX', ?, ?, ?, ?)",
                [("1", "2026-12-01", now.isoformat(), app.MARKET_OFFLINE),
                 ("2", "2026-12-02", now.isoformat(),
                  "Could not connect to Dhan POST /charts/intraday: [Errno 11001] getaddrinfo failed."),
                 ("3", "2026-12-03", now.isoformat(), "HTTP 429")],
            )
            cache = app._automation_status(db, now)["market_cache"]
        self.assertEqual(cache["failed_attempts"], 1)
        self.assertEqual(cache["latest_failure"]["security_id"], "3")

    def test_market_cache_scheduler_backs_off_while_offline(self) -> None:
        waits: list[int] = []
        stop = MagicMock()
        stop.is_set.return_value = False
        stop.wait.side_effect = lambda seconds: waits.append(seconds) or len(waits) >= 5
        with (
            patch.object(app, "_license_snapshot", return_value={"active": True}),
            patch.object(app, "_market_cache_collect_tick",
                         side_effect=app.DhanOfflineError(app.DHAN_OFFLINE_MESSAGE)),
            patch.dict(app.MARKET_CACHE_STATE, {"offline": False, "last_error": ""}),
        ):
            app._market_cache_scheduler(stop)
            self.assertTrue(app.MARKET_CACHE_STATE["offline"])
        self.assertEqual(waits, [60, 120, 240, 300, 300])

    def test_market_cache_reuses_only_complete_exact_opening_window(self) -> None:
        day = date(2026, 12, 1)
        opening = datetime(2026, 12, 1, 9, 15, tzinfo=app.IST)
        candles = [
            {"timestamp": int((opening + timedelta(minutes=i)).timestamp()),
             "open": 100, "high": 105, "low": 95, "close": 100, "volume": 1}
            for i in range(15)
        ]
        with app.connect_db(self.db_path) as db:
            app._store_market_candles(
                db, "123", "NSE_FNO", "OPTIDX", day, candles,
                datetime(2026, 12, 2, 16, tzinfo=app.IST)
            )
        with patch.object(app, "_dhan_intraday_option_bars") as fetch:
            result = app._cached_market_bars(
                self.db_path, MagicMock(), "123", day, day,
                exchange_segment="NSE_FNO", instrument="OPTIDX",
                end_time=opening + timedelta(minutes=15)
            )
        fetch.assert_not_called()
        self.assertEqual(len(result[day]), 15)
        with app.connect_db(self.db_path) as db:
            db.execute("DELETE FROM market_candle_cache WHERE security_id='123' AND timestamp=?",
                       (candles[5]["timestamp"],))
        with patch.object(app, "_dhan_intraday_option_bars", return_value={}) as fetch:
            result = app._cached_market_bars(
                self.db_path, MagicMock(), "123", day, day,
                exchange_segment="NSE_FNO", instrument="OPTIDX",
                end_time=opening + timedelta(minutes=15)
            )
        fetch.assert_called_once()
        self.assertNotIn(day, result)

    def test_market_cache_batches_missing_days_and_filters_future_data(self) -> None:
        now = datetime(2026, 12, 4, 10, 0, tzinfo=app.IST)
        day = now.date()
        def candle(minute: int) -> dict:
            stamp = now.replace(hour=9, minute=minute)
            return {"timestamp": int(stamp.timestamp()), "time": stamp.isoformat(),
                    "open": 100, "high": 100, "low": 100, "close": 100, "volume": 1}
        future = {**candle(59), "timestamp": int(now.timestamp())}
        real_datetime = app.datetime
        class FixedDateTime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        with (
            patch.object(app, "datetime", FixedDateTime),
            patch.object(app, "_dhan_intraday_bars", return_value={day: [candle(59), future]}) as fetch,
        ):
            result = app._cached_market_bars(
                self.db_path, MagicMock(), "13", date(2026, 12, 1), day,
                exchange_segment="IDX_I", instrument="INDEX"
            )
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[2:4], (date(2026, 12, 1), day))
        self.assertEqual(len(result[day]), 1)

    def test_market_cache_retention_and_backup_preserve_user_data(self) -> None:
        now = datetime(2027, 5, 31, 16, tzinfo=app.IST)
        self.assertEqual(app._market_cache_cutoff(now.date()), date(2027, 2, 28))
        with app.connect_db(self.db_path) as db:
            db.execute("INSERT INTO daily_bars VALUES ('2026-01-01', 100, 90)")
            for day in ("2027-02-27", "2027-02-28"):
                db.execute(
                    "INSERT INTO market_snapshot_cache VALUES (?, ?, 'option_quote', '123', '{}')",
                    (day, day + "T10:00:00+05:30"),
                )
            app._prune_market_cache(db, now.date())
        backup = app._create_database_backup(self.db_path)
        try:
            with app.connect_db(backup) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT session_date FROM market_snapshot_cache").fetchone()[0],
                                 "2027-02-28")
        finally:
            backup.unlink(missing_ok=True)

    def test_market_collector_backfills_three_months_in_one_range_request(self) -> None:
        now = datetime(2026, 12, 4, 16, tzinfo=app.IST)
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(app, "_cached_market_bars", return_value={}) as fetch,
        ):
            self.assertTrue(app._market_cache_collect_tick(self.db_path, now))
        args = fetch.call_args
        self.assertEqual(args.args[2], "13")
        self.assertEqual(args.args[3], date(2026, 9, 4))
        self.assertEqual(args.args[4], date(2026, 12, 4))
        with app.connect_db(self.db_path) as db:
            marked = db.execute(
                "SELECT COUNT(*) FROM market_cache_attempts WHERE error_message = ?",
                (app.MARKET_NO_CANDLES,),
            ).fetchone()[0]
        self.assertGreater(marked, 55)

    def test_market_collector_captures_scoped_snapshot_and_bounds_retries(self) -> None:
        now = datetime(2026, 12, 2, 11, 0, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            db.execute(
                """INSERT INTO trade_sessions (session_date,data_as_of,created_at,status,expiries_json)
                   VALUES ('2026-12-02','2026-12-01','now','complete','["2026-12-08"]')"""
            )
        contract = {"security_id": "123", "expiry": "2026-12-08", "strike": 25650,
                    "option_type": "CALL"}
        dashboard = {"recommendations": {"PUT": None, "CALL": contract}, "gap_scenarios": {}}
        chain = {"25650": {"ce": {"security_id": 123, "last_price": 123.5, "oi": 50000}}}
        with (
            patch.object(app, "_build_dashboard", return_value=dashboard),
            patch.object(app, "_ensure_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(app, "_option_chain", return_value=chain) as fetch_chain,
            patch.object(app, "_cached_market_bars", return_value={}) as fetch_candles,
        ):
            self.assertTrue(app._market_cache_collect_tick(self.db_path, now))
            self.assertTrue(app._market_cache_collect_tick(self.db_path, now))
            self.assertTrue(app._market_cache_collect_tick(self.db_path, now))
        self.assertEqual(fetch_chain.call_count, 1)
        self.assertEqual(fetch_candles.call_count, 2)
        self.assertNotEqual(fetch_candles.call_args_list[0].args[2],
                            fetch_candles.call_args_list[1].args[2])
        with app.connect_db(self.db_path) as db:
            row = db.execute("SELECT * FROM market_snapshot_cache").fetchone()
            self.assertEqual(row["security_id"], "123")
            self.assertEqual(json.loads(row["payload_json"])["open_interest"], 50000)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM market_cache_attempts WHERE error_message != ''"
            ).fetchone()[0], 67)

    def test_market_collector_retries_a_network_failure_after_restart(self) -> None:
        now = datetime(2026, 12, 2, 16, tzinfo=app.IST)
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(app, "_cached_market_bars",
                         side_effect=[app.DhanApiError("offline"), {}]) as fetch,
        ):
            with self.assertRaisesRegex(app.DhanApiError, "offline"):
                app._market_cache_collect_tick(self.db_path, now)
            self.assertTrue(app._market_cache_collect_tick(
                self.db_path, now + timedelta(minutes=5)
            ))
        self.assertEqual(fetch.call_args_list[0].args[2:5], fetch.call_args_list[1].args[2:5])
        with app.connect_db(self.db_path) as db:
            row = db.execute(
                "SELECT error_message FROM market_cache_attempts WHERE session_date='2026-12-02'"
            ).fetchone()
        self.assertEqual(row["error_message"], "Dhan returned no candles.")

    def test_market_cache_concurrent_writes_preserve_exact_data(self) -> None:
        day = date(2026, 12, 1)
        now = datetime(2026, 12, 2, 16, tzinfo=app.IST)
        stamp = int(datetime(2026, 12, 1, 9, 15, tzinfo=app.IST).timestamp())
        candle = {"timestamp": stamp, "open": 100, "high": 105, "low": 95,
                  "close": 100, "volume": 1}
        def store(source: str) -> None:
            with app.connect_db(self.db_path) as db:
                app._store_market_candles(
                    db, "123", "NSE_FNO", "OPTIDX", day,
                    [{**candle, "high": 200 if source == "expired_options" else 105}],
                    now, source=source,
                )
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(store, ("dhan_intraday", "expired_options")))
        with app.connect_db(self.db_path) as db:
            stored, complete = app._load_market_candles(db, "123", "NSE_FNO", "OPTIDX", day)
        self.assertFalse(complete)
        self.assertEqual((stored[0]["source"], stored[0]["high"]), ("dhan_intraday", 105))

    def test_backtest_reports_partial_session_as_missing_data(self) -> None:
        day = date(2026, 12, 1)
        stamp = datetime(2026, 12, 1, 9, 30, tzinfo=app.IST)
        candle = {"timestamp": int(stamp.timestamp()), "time": stamp.isoformat(),
                  "open": 210, "high": 220, "low": 50, "close": 100, "volume": 1}
        record = {"session_date": day.isoformat(), "security_id": "123", "option_type": "PUT",
                  "expiry": "2026-12-08", "strike": 25650, "entry": 200,
                  "target": 50, "stop": 350}
        with app.connect_db(self.db_path) as db:
            db.execute(
                """INSERT INTO backtest_runs (run_id,status,from_date,to_date,created_at,updated_at)
                   VALUES ('partial','running','2026-12-01','2026-12-01','now','now')"""
            )
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "DhanApi"),
            patch.object(app, "_load_profile"),
            patch.object(app, "_replay_backtest_gap_scenarios"),
            patch.object(app, "_prepare_backtest_records", return_value=[record]),
            patch.object(app, "_resolve_contract_lot_sizes", return_value={"123": 50}),
            patch.object(app, "_cached_market_bars", return_value={day: [candle]}),
        ):
            app._run_backtest_worker("partial", self.db_path, day, day)
        with app.connect_db(self.db_path) as db:
            result = app._backtest_run_payload(db, "partial")
        trade = result["result"]["trades"][0]
        self.assertEqual(trade["status"], "missing_data")
        self.assertIsNone(trade["pnl"])
        self.assertIn("incomplete", trade["exit_reason"])

    def test_reference_strikes_and_holiday_adjusted_expiries(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            app.upsert_holiday(
                db, {"date": "2026-11-24", "description": "Exchange holiday"}
            )
            dashboard = app._build_dashboard(db, date(2026, 11, 19))

        self.assertEqual(dashboard["market"]["highest_high"], 25501.35)
        self.assertEqual(dashboard["market"]["lowest_low"], 25141.8)
        self.assertEqual(dashboard["market"]["put_base"], 25550)
        self.assertEqual(dashboard["market"]["call_base"], 25100)
        self.assertEqual(dashboard["expiries"][:2], ["2026-11-23", "2026-12-01"])

    def test_nifty_live_quote_includes_change_from_previous_close(self) -> None:
        response = {
            "data": {
                "IDX_I": {
                    "13": {
                        "last_price": 25300.5,
                        "ohlc": {"close": 25200.0},
                        "last_trade_time": "2026-11-30 11:15:00",
                    }
                }
            }
        }
        with (
            patch.object(
                app, "_ensure_dhan_credentials", return_value={"client_id": "test"}
            ),
            patch.object(app, "DhanApi") as dhan_api,
        ):
            dhan_api.return_value.post.return_value = response
            quote = app._nifty_live_quote(self.db_path)

        dhan_api.return_value.post.assert_called_once_with(
            "/marketfeed/quote", {"IDX_I": [13]}
        )
        self.assertEqual(quote["last_price"], 25300.5)
        self.assertEqual(quote["change"], 100.5)
        self.assertAlmostEqual(quote["change_pct"], 100.5 / 25200 * 100)
        self.assertEqual(quote["as_of"], "2026-11-30 11:15:00")

    def test_dashboard_exposes_only_two_recent_market_bars_without_deleting_history(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            app.add_or_update_bar(
                db, {"date": "2026-11-16", "high": 25400, "low": 25200}
            )
            dashboard = app._build_dashboard(db, date(2026, 11, 19))
            stored_bars = db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]

        self.assertEqual([bar["date"] for bar in dashboard["bars"]], [
            "2026-11-18",
            "2026-11-17",
        ])
        self.assertEqual(stored_bars, 3)

    def test_dashboard_session_market_data_stops_at_data_as_of(self) -> None:
        with app.connect_db(self.db_path) as db:
            for day, high, low in (
                ("2026-11-27", 27000, 26000),
                ("2026-11-26", 26000, 25000),
                ("2026-11-25", 25000, 24000),
            ):
                app.add_or_update_bar(db, {"date": day, "high": high, "low": low})
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-27', '2026-11-26', '2026-11-26T16:00:00+05:30',
                        'complete', '[]')
                """
            )
            saved_dashboard = app._build_dashboard(db, date(2026, 11, 27))
            db.execute("DELETE FROM trade_sessions WHERE session_date = '2026-11-27'")
            preview_dashboard = app._build_dashboard(
                db,
                date(2026, 11, 27),
                preview={
                    "session_date": "2026-11-27",
                    "data_as_of": "2026-11-26",
                    "created_at": "2026-11-26T16:00:00+05:30",
                    "expiries": [],
                    "bars": [
                        {"date": "2026-11-26", "high": 26000, "low": 25000},
                        {"date": "2026-11-25", "high": 25000, "low": 24000},
                    ],
                    "quotes": [],
                },
            )

        for dashboard in (saved_dashboard, preview_dashboard):
            with self.subTest(status=dashboard["trade_session"]["status"]):
                self.assertEqual(
                    [bar["date"] for bar in dashboard["market"]["bars"]],
                    ["2026-11-26", "2026-11-25"],
                )
                self.assertEqual(dashboard["market"]["highest_high"], 26000)
                self.assertEqual(dashboard["market"]["lowest_low"], 24000)

    def test_dashboard_date_validation_requires_sessions_and_limits_future(self) -> None:
        current = datetime(2026, 11, 30, 15, 0, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO trade_sessions "
                "(session_date, data_as_of, created_at, status, expiries_json) "
                "VALUES ('2026-11-27', '2026-11-26', '2026-11-26T16:00:00+05:30', "
                "'complete', '[]')"
            )
            app.upsert_holiday(
                db, {"date": "2026-12-01", "description": "Exchange holiday"}
            )

            app._validate_dashboard_session_date(db, date(2026, 11, 27), current)
            with self.assertRaisesRegex(app.RequestError, "No saved session exists"):
                app._validate_dashboard_session_date(db, date(2026, 11, 26), current)
            with self.assertRaisesRegex(app.RequestError, "NSE holiday"):
                app._validate_dashboard_session_date(db, date(2026, 12, 1), current)
            with self.assertRaisesRegex(app.RequestError, "not an NSE trading day"):
                app._validate_dashboard_session_date(db, date(2026, 12, 5), current)
            app._validate_dashboard_session_date(db, date(2026, 12, 2), current)
            with self.assertRaisesRegex(app.RequestError, "Only the next NSE trading day"):
                app._validate_dashboard_session_date(db, date(2026, 12, 3), current)
            db.execute(
                """
                INSERT INTO option_quotes
                    (expiry, option_type, strike, high_2d, low_2d, open_interest, updated_at)
                VALUES ('2026-12-08', 'PUT', 26000, 300, 100, 1000, '2026-11-30T15:00:00+05:30')
                """
            )
            db.execute(
                "INSERT INTO trade_sessions "
                "(session_date, data_as_of, created_at, status, expiries_json) "
                "VALUES ('2026-12-02', '2026-11-30', '2026-11-30T16:00:00+05:30', "
                "'complete', '[]')"
            )
            app._validate_dashboard_session_date(db, date(2026, 12, 2), current)
            db.execute("DELETE FROM trade_sessions WHERE session_date = '2026-12-02'")
            dashboard = app._build_dashboard(
                db, date(2026, 12, 2), allow_cached_quotes=False
            )
            self.assertEqual(dashboard["quotes"], [])

    def test_delete_saved_session_removes_its_quotes_and_preserves_shared_bars(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-18', '2026-11-17', '2026-11-18T16:00:00+05:30',
                        'complete', '["2026-12-01"]')
                """
            )
            db.execute(
                """
                INSERT INTO session_option_quotes
                    (session_date, expiry, option_type, strike, security_id,
                     last_price, high_2d, low_2d, open_interest, updated_at)
                VALUES ('2026-11-18', '2026-12-01', 'PUT', 25550, 'put-id',
                        250, 400, 260, 50000, '2026-11-18T16:00:00+05:30')
                """
            )

        result = app.delete_saved_session(self.db_path, "2026-11-18")
        with app.connect_db(self.db_path) as db:
            session_count = db.execute("SELECT COUNT(*) FROM trade_sessions").fetchone()[0]
            quote_count = db.execute(
                "SELECT COUNT(*) FROM session_option_quotes"
            ).fetchone()[0]
            bar_count = db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]

        self.assertEqual(result, {"deleted": True, "session_date": "2026-11-18"})
        self.assertEqual(session_count, 0)
        self.assertEqual(quote_count, 0)
        self.assertEqual(bar_count, 2)
        with self.assertRaisesRegex(app.RequestError, "not found"):
            app.delete_saved_session(self.db_path, "2026-11-18")
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, error_message)
                VALUES ('2026-11-18', '2026-11-17', '2026-11-18T16:00:00+05:30',
                        'failed', 'test failure')
                """
            )
        with self.assertRaisesRegex(app.RequestError, "completed"):
            app.delete_saved_session(self.db_path, "2026-11-18")
        with app.connect_db(self.db_path) as db:
            status = db.execute(
                "SELECT status FROM trade_sessions WHERE session_date = '2026-11-18'"
            ).fetchone()["status"]
        self.assertEqual(status, "failed")

    def test_license_service_url_requires_google_apps_script_web_app(self) -> None:
        valid = "https://script.google.com/macros/s/test_deployment-123/exec"
        self.assertEqual(app._validate_license_service_url(valid), valid)
        for invalid in (
            "http://script.google.com/macros/s/test/exec",
            "https://example.com/macros/s/test/exec",
            "https://script.google.com/macros/s/test/exec?redirect=https://example.com",
        ):
            with self.subTest(url=invalid), self.assertRaises(app.RequestError):
                app._validate_license_service_url(invalid)

    def test_license_days_remaining_uses_inclusive_expiry_date(self) -> None:
        today = date(2026, 11, 19)
        self.assertEqual(app._license_days_remaining("2026-11-20", today), 1)
        self.assertEqual(app._license_days_remaining("2026-11-19", today), 0)
        self.assertEqual(app._license_days_remaining("2026-11-18", today), -1)
        self.assertIsNone(app._license_days_remaining("", today))

    def test_license_validation_sends_machine_id_activation_mode_and_current_version(self) -> None:
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"active": True, "message": "License active."}
        ).encode("utf-8")
        machine_id = "b" * 32

        for activate in (False, True):
            with (
                self.subTest(activate=activate),
                patch.object(app, "APP_VERSION", "2.3.4"),
                patch.object(app.urllib.request, "urlopen", return_value=response) as urlopen,
            ):
                app._request_license_validation(
                    app.LICENSE_SERVICE_URL,
                    "trader@example.com",
                    "test-license",
                    machine_id,
                    activate=activate,
                )
                request = urlopen.call_args.args[0]
                self.assertEqual(
                    json.loads(request.data),
                    {
                        "email": "trader@example.com",
                        "license": "test-license",
                        "machine_id": machine_id,
                        "activate": activate,
                        "currentVersion": "2.3.4",
                    },
                )

    def _reply(self, body: bytes, url: str = "https://script.googleusercontent.com/macros/echo?user_content_key=secret"):
        reply = MagicMock()
        reply.__enter__.return_value = reply
        reply.read.return_value = body
        reply.status = 200
        reply.headers = {"Content-Type": "text/html; charset=utf-8"}
        reply.geturl.return_value = url
        return reply

    def _check(self):
        return app._request_license_validation(
            app.LICENSE_SERVICE_URL, "trader@example.com", "test-license", "b" * 32)

    def test_license_error_page_is_retried_once(self) -> None:
        replies = [self._reply(b"<html>Busy</html>"), self._reply(b'{"active": true}')]
        with patch.object(app.urllib.request, "urlopen", side_effect=replies), \
                patch.object(app.time, "sleep"), patch.object(app, "_console_log"):
            self.assertTrue(self._check()["active"])

    def test_license_error_page_is_explained_and_logged_without_secrets(self) -> None:
        page = b"<html><style>p{}</style><title>Error</title><body>Exceeded maximum execution time</body></html>"
        with patch.object(app.urllib.request, "urlopen", return_value=self._reply(page)), \
                patch.object(app.time, "sleep"), patch.object(app, "_console_log") as log:
            with self.assertRaisesRegex(app.RequestError, "invalid response.*Exceeded maximum execution time"):
                self._check()
        logged = " ".join(str(call.args[0]) for call in log.call_args_list)
        self.assertIn("script.googleusercontent.com", logged)
        for secret in ("test-license", "trader@example.com", "user_content_key"):
            self.assertNotIn(secret, logged)

    def test_license_sign_in_page_names_the_deployment_setting(self) -> None:
        reply = self._reply(b"<html>Sign in</html>", "https://accounts.google.com/v3/signin")
        with patch.object(app.urllib.request, "urlopen", return_value=reply), \
                patch.object(app.time, "sleep"), patch.object(app, "_console_log"):
            with self.assertRaisesRegex(app.RequestError, "Who has access"):
                self._check()

    def test_license_activation_uses_configured_service_url(self) -> None:
        with (
            patch.object(
                app,
                "_request_license_validation",
                return_value={
                    "active": True,
                    "message": "License active.",
                    "end_date": "2027-12-31",
                    "name": "Test",
                },
            ) as validate,
            patch.object(app, "_dpapi_transform", side_effect=lambda data, *, protect: data),
        ):
            status = app.activate_license(
                {"email": "trader@example.com", "license": "test-license"},
                self.db_path,
            )

        validate.assert_called_once()
        call_args = validate.call_args
        self.assertEqual(
            call_args.args[:3],
            (app.LICENSE_SERVICE_URL, "trader@example.com", "test-license"),
        )
        self.assertRegex(call_args.args[3], r"^[a-f0-9]{32}$")
        self.assertEqual(call_args.kwargs, {"activate": True})
        self.assertTrue(status["active"])
        self.assertEqual(status["service_url"], app.LICENSE_SERVICE_URL)

    def test_license_recheck_detects_transfer_without_reclaiming_license(self) -> None:
        machine_id = "a" * 32
        with (
            patch.object(app, "_dpapi_transform", side_effect=lambda data, *, protect: data),
            patch.object(
                app,
                "_request_license_validation",
                return_value={
                    "active": False,
                    "message": "This license has been used on another machine.",
                    "end_date": "2027-12-31",
                    "name": "Test",
                },
            ) as validate,
        ):
            with app.connect_db(self.db_path) as db:
                app._save_license_credentials(
                    db,
                    {
                        "email": "trader@example.com",
                        "license_key": "test-license",
                        "machine_id": machine_id,
                    },
                )
            status = app._refresh_license_status(self.db_path, force=True)

        validate.assert_called_once_with(
            app.LICENSE_SERVICE_URL,
            "trader@example.com",
            "test-license",
            machine_id,
        )
        self.assertFalse(status["active"])
        self.assertEqual(
            status["message"], "This license has been used on another machine."
        )

    def test_protected_api_is_denied_without_active_license(self) -> None:
        app._set_license_state(active=False, message="Activation required.")
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with self.assertRaises(HTTPError) as context:
                urlopen(f"http://127.0.0.1:{server.server_port}/api/dashboard", timeout=5)
            with context.exception:
                self.assertEqual(context.exception.code, 403)
                self.assertTrue(json.loads(context.exception.read())["license_required"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_secrets_use_the_macos_keychain_or_an_owner_only_file_off_windows(self) -> None:
        commands: list[str] = []
        stored: dict[str, str] = {}

        def fake_security(command: str) -> str:
            commands.append(command)
            account = re.search(r'-a "([^"]+)"', command).group(1)
            if command.startswith("add-generic-password"):
                stored[account] = re.search(r'-w "([^"]+)"', command).group(1)
                return ""
            if command.startswith("find-generic-password"):
                return stored[account]
            stored.pop(account, None)
            return ""

        secret = b'{"client_id":"123","pin":"4567"}'
        with patch.object(app, "_platform", return_value="macos"), patch.object(
            app, "_security_command", fake_security
        ):
            blob = app._protect_secret(secret, "dhan")
            self.assertTrue(blob.startswith(app.KEYCHAIN_PREFIX))
            self.assertNotIn(b"4567", blob)
            self.assertEqual(app._unprotect_secret(blob), secret)
            app._discard_secret(blob)
        self.assertEqual(stored, {})
        self.assertEqual(commands[0].split()[0], "add-generic-password")

        with patch.object(app, "_platform", return_value="linux"), patch.object(
            app, "DATA_DIR", Path(self.temp_dir.name) / "data"
        ):
            blob = app._protect_secret(secret, "license")
            self.assertTrue(blob.startswith(app.SECRET_FILE_PREFIX))
            self.assertEqual(app._unprotect_secret(blob), secret)
            with self.assertRaises(ValueError):
                app._unprotect_secret(app.SECRET_FILE_PREFIX + b"../escape")
            app._discard_secret(blob)
            self.assertEqual(list((Path(self.temp_dir.name) / "data" / "secrets").iterdir()), [])

    def test_macos_notifications_pass_text_as_arguments_not_script(self) -> None:
        with patch.object(app, "_platform", return_value="macos"), patch.object(
            app.subprocess, "run"
        ) as run:
            run.return_value.returncode = 0
            ok = app._send_desktop_notification('Say "hi"', 'Target 52.47; do shell script "x"')

        command = run.call_args.args[0]
        self.assertTrue(ok)
        self.assertEqual(command[0], "/usr/bin/osascript")
        self.assertEqual(command[-2:], ['Say "hi"', 'Target 52.47; do shell script "x"'])
        script_lines = [command[index + 1] for index, part in enumerate(command) if part == "-e"]
        self.assertTrue(all("shell script" not in line and "hi" not in line for line in script_lines))

    def test_portable_zip_is_cross_platform_and_versioned(self) -> None:
        import importlib.util
        import zipfile

        spec = importlib.util.spec_from_file_location(
            "make_portable", Path(app.__file__).with_name("make-portable.py")
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as folder:
            target = module.build_portable("9.8.7", Path(folder))
            self.assertEqual(target.name, "KryllixTrade-Portable-9.8.7.zip")
            with zipfile.ZipFile(target) as archive:
                names = archive.namelist()
                root = "KryllixTrade-Portable-9.8.7/"
                self.assertTrue(all(name.startswith(root) and "\\" not in name for name in names))
                for required in ("app.py", "version.txt", "run.sh", "run.command", "run.bat",
                                 "README-PORTABLE.txt", "static/index.html",
                                 "static/vendor/lightweight-charts.js"):
                    self.assertIn(root + required, names)
                self.assertFalse(any(name.endswith("test_app.py") for name in names))
                self.assertEqual(archive.read(root + "version.txt"), b"9.8.7\n")
                modes = {info.filename: info.external_attr >> 16 for info in archive.infolist()}
                self.assertEqual(modes[root + "run.sh"] & 0o777, 0o755)
                self.assertEqual(modes[root + "run.command"] & 0o777, 0o755)
                self.assertEqual(modes[root + "app.py"] & 0o777, 0o644)
                self.assertNotIn(b"\r\n", archive.read(root + "run.sh"))
                self.assertIn(b"\r\n", archive.read(root + "run.bat"))
        with self.assertRaises(ValueError):
            module.build_portable("latest", Path("."))

    def test_version_is_read_from_version_file_and_served_without_a_license(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "version.txt").write_text("2.3.4\n", encoding="utf-8")
            with patch.object(app, "ASSET_DIR", Path(folder)):
                self.assertEqual(app._read_app_version(), "2.3.4")
            self.assertEqual(app._read_app_version(), app.APP_VERSION)
            with patch.object(app, "ASSET_DIR", Path(folder) / "missing"):
                self.assertEqual(app._read_app_version(), "dev")

        app._set_license_state(active=False, message="Activation required.")
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/version", timeout=5) as response:
                payload = json.loads(response.read())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        self.assertEqual(payload["version"], app.APP_VERSION)

    def test_selects_first_expiry_with_premium_and_open_interest_match(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            for expiry, strike, low, interest in (
                ("2026-12-01", 25550, 261.5, None),
                ("2026-12-08", 25550, 250, 31999),
                ("2026-12-08", 25450, 218.7, 85475),
            ):
                app.add_or_update_quote(
                    db,
                    {
                        "expiry": expiry,
                        "option_type": "PUT",
                        "strike": strike,
                        "low_2d": low,
                        "high_2d": 423.95,
                        "open_interest": interest,
                    },
                )
            dashboard = app._build_dashboard(db, date(2026, 11, 19))

        recommendation = dashboard["recommendations"]["PUT"]
        self.assertEqual(recommendation["expiry"], "2026-12-08")
        self.assertEqual(recommendation["strike"], 25450)
        self.assertEqual(recommendation["premium"], 218.7)
        self.assertAlmostEqual(recommendation["levels"]["entry"], 196.83)
        self.assertAlmostEqual(recommendation["levels"]["target"], 49.2075)

    def test_selects_nearest_premium_above_target_for_put_and_call(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            for side, strike, low, high in (
                ("PUT", 25550, 261.5, 423.95),
                ("PUT", 25450, 218.7, 423.95),
                ("PUT", 25400, 218.5, 423.95),
                ("CALL", 25100, 250, 400),
                ("CALL", 25150, 214.1, 400),
                ("CALL", 25200, 214.4, 400),
                ("CALL", 25250, 220, 400),
            ):
                app.add_or_update_quote(
                    db,
                    {
                        "expiry": "2026-12-01",
                        "option_type": side,
                        "strike": strike,
                        "low_2d": low,
                        "high_2d": high,
                        "open_interest": 50000,
                    },
                )
            dashboard = app._build_dashboard(db, date(2026, 11, 19))

        put = dashboard["recommendations"]["PUT"]
        call = dashboard["recommendations"]["CALL"]
        self.assertEqual((put["strike"], put["premium"]), (25450, 218.7))
        self.assertAlmostEqual(put["target_premium"], 216.325)
        self.assertEqual((call["strike"], call["premium"]), (25200, 214.4))
        self.assertAlmostEqual(call["target_premium"], 214.2)
        self.assertAlmostEqual(put["levels"]["entry"], 196.83)
        self.assertAlmostEqual(put["levels"]["target"], 49.2075)
        self.assertAlmostEqual(put["levels"]["main_stop"], 344.4525)
        self.assertAlmostEqual(put["levels"]["trailing_stop"], 466.345)
        self.assertAlmostEqual(put["levels"]["stop_loss"], 344.4525)

    def test_market_and_quote_inputs_reject_invalid_values(self) -> None:
        with app.connect_db(self.db_path) as db:
            with self.assertRaises(app.RequestError):
                app.add_or_update_bar(
                    db, {"date": "2026-11-18", "high": 100, "low": 101}
                )
            with self.assertRaises(app.RequestError):
                app.add_or_update_quote(
                    db,
                    {
                        "expiry": "2026-12-01",
                        "option_type": "PUT",
                        "strike": 25500,
                        "low_2d": 100,
                        "open_interest": 3.5,
                    },
                )
            with self.assertRaises(app.RequestError):
                app.add_or_update_quote(
                    db,
                    {
                        "expiry": "2026-12-01",
                        "option_type": "PUT",
                        "strike": 25451,
                        "low_2d": 100,
                    },
                )

    def test_quote_updates_preserve_values_left_blank(self) -> None:
        with app.connect_db(self.db_path) as db:
            quote = {
                "expiry": "2026-12-01",
                "option_type": "CALL",
                "strike": 25100,
                "high_2d": 480,
                "low_2d": 240,
                "open_interest": 50000,
            }
            app.add_or_update_quote(db, quote)
            app.add_or_update_quote(
                db,
                {
                    "expiry": "2026-12-01",
                    "option_type": "CALL",
                    "strike": 25100,
                    "low_2d": 245,
                },
            )
            saved = db.execute(
                """
                SELECT high_2d, low_2d, open_interest FROM option_quotes
                WHERE expiry = '2026-12-01' AND option_type = 'CALL' AND strike = 25100
                """
            ).fetchone()

        self.assertEqual(tuple(saved), (480, 245, 50000))

    def test_first_qualifying_expiry_takes_priority_over_a_later_strike(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            app.add_or_update_quote(
                db,
                {
                    "expiry": "2026-12-01",
                    "option_type": "PUT",
                    "strike": 25450,
                    "low_2d": 219,
                    "open_interest": 32000,
                },
            )
            app.add_or_update_quote(
                db,
                {
                    "expiry": "2026-12-08",
                    "option_type": "PUT",
                    "strike": 25550,
                    "low_2d": 300,
                    "open_interest": 90000,
                },
            )
            dashboard = app._build_dashboard(db, date(2026, 11, 19))

        recommendation = dashboard["recommendations"]["PUT"]
        self.assertEqual(recommendation["expiry"], "2026-12-01")
        self.assertEqual(recommendation["strike"], 25450)

    def test_intraday_backtest_records_entry_and_stop_times(self) -> None:
        candles = [
            {
                "time": "2026-11-18T09:31:00+05:30",
                "open": 65,
                "high": 80,
                "low": 55,
                "close": 70,
            },
            {
                "time": "2026-11-18T09:32:00+05:30",
                "open": 70,
                "high": 100,
                "low": 35,
                "close": 55,
            },
        ]
        trade = app._simulate_short_option_intraday(
            candles,
            entry=60,
            target=40,
            stop=90,
            lot_size=50,
        )

        self.assertEqual(trade["entry_time"], candles[0]["time"])
        self.assertEqual(trade["exit_time"], candles[1]["time"])
        self.assertEqual(trade["exit_reason"], "Stop loss")
        self.assertEqual(trade["pnl"], -1500)
        not_entered = app._simulate_short_option_intraday(
            candles,
            entry=200,
            target=40,
            stop=250,
            lot_size=50,
        )
        self.assertEqual(not_entered["status"], "not_entered")
        self.assertIsNone(not_entered["entry_time"])
        self.assertEqual(not_entered["pnl"], 0)
        ambiguous_entry_candle = app._simulate_short_option_intraday(
            [
                {
                    "time": "2026-11-18T09:15:00+05:30",
                    "open": 50,
                    "high": 65,
                    "low": 35,
                    "close": 60,
                }
            ],
            entry=60,
            target=40,
            stop=90,
            lot_size=50,
        )
        self.assertEqual(ambiguous_entry_candle["exit_reason"], "Session close")
        self.assertEqual(ambiguous_entry_candle["pnl"], 0)

    def test_entries_are_ignored_before_the_configured_start_time(self) -> None:
        candles = [
            {"time": "2026-11-26T09:20:00+05:30", "open": 150, "high": 230, "low": 150, "close": 220},
            {"time": "2026-11-26T09:29:00+05:30", "open": 220, "high": 240, "low": 215, "close": 235},
            {"time": "2026-11-26T09:31:00+05:30", "open": 235, "high": 250, "low": 230, "close": 245},
            {"time": "2026-11-26T09:40:00+05:30", "open": 245, "high": 250, "low": 40, "close": 45},
        ]
        kwargs = dict(entry=200, target=50, stop=350, lot_size=10)
        early = app._simulate_short_option_intraday(candles, **kwargs)
        late = app._simulate_short_option_intraday(
            candles, **kwargs, entry_start=datetime_time(9, 30)
        )
        never = app._simulate_short_option_intraday(
            candles[:2], **kwargs, entry_start=datetime_time(9, 30)
        )

        self.assertEqual(early["entry_time"], "2026-11-26T09:20:00+05:30")
        self.assertEqual(late["entry_time"], "2026-11-26T09:40:00+05:30")
        self.assertEqual(late["exit_reason"], "Target")
        self.assertEqual(late["pnl"], 1500)
        self.assertEqual(never["status"], "not_entered")
        self.assertEqual(never["entry_count"], 0)

    def test_premium_already_above_entry_at_start_does_not_create_fill(self) -> None:
        cases = [
            (209.88, 367.29, 320.35, 323.95, 307.25, 313.05),
            (199.35, 348.8625, 411.65, 425.5, 411.65, 425.35),
        ]
        for entry, stop, open_, high, low, close in cases:
            with self.subTest(entry=entry):
                result = app._simulate_short_option_intraday(
                    [
                        {
                            "time": "2026-11-26T09:29:00+05:30",
                            "open": open_, "high": high, "low": low, "close": close,
                        },
                        {
                            "time": "2026-11-26T09:30:00+05:30",
                            "open": open_, "high": high, "low": low, "close": close,
                        },
                    ],
                    entry=entry,
                    target=50,
                    stop=stop,
                    lot_size=65,
                    entry_start=datetime_time(9, 30),
                )
                self.assertEqual(result["status"], "not_entered")
                self.assertEqual(result["entry_count"], 0)
                self.assertEqual(result["pnl"], 0)

    def test_entry_start_time_is_configurable_and_validated(self) -> None:
        with app.connect_db(self.db_path) as db:
            self.assertEqual(app._read_strategy_settings(db)["entry_start_time"], "09:30")
            saved = app.update_strategy_settings(db, {"entry_start_time": "09:45"})
            self.assertEqual(saved["entry_start_time"], "09:45")
            self.assertEqual(saved["session_cutoff_time"], "15:45")
            for bad in ("09:14", "15:30", "9:45", "ab"):
                with self.assertRaisesRegex(app.RequestError, "entry start time"):
                    app.update_strategy_settings(db, {"entry_start_time": bad})
            self.assertEqual(app._read_strategy_settings(db)["entry_start_time"], "09:45")

    def test_every_reentry_is_recorded_with_its_own_pnl(self) -> None:
        def candle(minute: int, open_: float, high: float, low: float, close: float) -> dict:
            return {
                "time": f"2026-11-18T09:{minute + 16:02d}:00+05:30",
                "open": open_, "high": high, "low": low, "close": close,
            }

        candles = [
            candle(15, 90, 105, 88, 100),    # crosses 100: entry 1
            candle(16, 100, 105, 20, 22),    # target 25 hit
            candle(17, 22, 30, 18, 28),      # below entry: re-arms
            candle(18, 28, 60, 25, 55),
            candle(19, 95, 110, 94, 108),    # crosses 100 again: entry 2
            candle(20, 108, 180, 105, 170),  # stop 175 hit
            candle(21, 170, 172, 150, 160),  # still above entry: no new entry
            candle(22, 120, 130, 95, 99),    # dips below entry: re-arms
            candle(23, 98, 101, 97, 90),     # crosses again: entry 3, held to close
        ]
        result = app._simulate_short_option_intraday(
            candles, entry=100, target=25, stop=175, lot_size=10
        )

        self.assertEqual(result["entry_count"], 3)
        self.assertEqual([item["pnl"] for item in result["entries"]], [750, -750, 100])
        self.assertEqual(
            [item["exit_reason"] for item in result["entries"]],
            ["Target", "Stop loss", "Session close"],
        )
        self.assertEqual(result["pnl"], 100)
        self.assertEqual(result["status"], "closed")

    def test_stop_gap_through_books_the_planned_stop_level(self) -> None:
        candles = [
            {"time": "2026-11-26T09:14:00+05:30", "open": 190, "high": 200, "low": 185, "close": 200},
            {"time": "2026-11-26T09:15:00+05:30", "open": 459.45, "high": 470, "low": 440, "close": 450},
            {"time": "2026-11-26T13:40:00+05:30", "open": 480, "high": 490, "low": 470, "close": 485},
        ]
        result = app._simulate_short_option_intraday(
            candles, entry=203.4, target=50.85, stop=355.95, lot_size=65,
            mark_price=485, session_over=False,
        )

        self.assertEqual(result["entries"][0]["entry_price"], 203.4)
        self.assertEqual(result["entries"][0]["exit_price"], 355.95)
        self.assertAlmostEqual(result["pnl"], -9915.75)
        self.assertEqual(result["entry_count"], 1)
        self.assertEqual(result["status"], "waiting")

    def test_live_quote_without_current_candle_cannot_reuse_previous_close_for_entry(self) -> None:
        previous_time = datetime(2026, 11, 19, 9, 29, tzinfo=app.IST)
        current_time = datetime(2026, 11, 19, 9, 30, tzinfo=app.IST)
        candles = [
            {
                "timestamp": int(previous_time.timestamp()),
                "time": previous_time.isoformat(timespec="seconds"),
                "open": 230,
                "high": 240,
                "low": 220,
                "close": 230,
                "volume": 10,
            }
        ]

        with_quote = app._with_live_quote(candles, 190, current_time)
        result = app._simulate_short_option_intraday(
            with_quote,
            entry=200,
            target=50,
            stop=350,
            lot_size=10,
            mark_price=190,
            session_over=False,
            entry_start=datetime_time(9, 30),
        )

        self.assertEqual(with_quote[-1]["open"], 190)
        self.assertEqual(with_quote[-1]["high"], 190)
        self.assertEqual(with_quote[-1]["low"], 190)
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["entry_count"], 0)
        self.assertEqual(result["pnl"], 0)

    def test_consecutive_live_quotes_detect_an_entry_crossing(self) -> None:
        current_time = datetime(2026, 11, 19, 9, 30, tzinfo=app.IST)
        candle = app._with_live_quote(
            [], 210, current_time, previous_price=190
        )
        result = app._simulate_short_option_intraday(
            candle,
            entry=200,
            target=50,
            stop=350,
            lot_size=10,
            mark_price=210,
            session_over=False,
            entry_start=datetime_time(9, 30),
        )

        self.assertEqual(result["entry_time"], "2026-11-19T09:30:00+05:30")
        self.assertEqual(result["status"], "open")
        self.assertEqual(result["pnl"], -100)

    def test_holding_takes_only_the_first_entry_and_carries_over_days(self) -> None:
        def candle(stamp: str, low: float, high: float, open_: float, close: float) -> dict:
            return {"time": f"{stamp}+05:30", "open": open_, "high": high, "low": low, "close": close}

        monday, tuesday, wednesday = date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25)
        kwargs = dict(entry=200, target=100, stop=300, lot_size=10, entry_start=datetime_time(9, 30))
        days = {
            monday: [
                candle("2026-11-23T09:31:00", 190, 210, 195, 205),
                candle("2026-11-23T09:32:00", 90, 205, 205, 95),  # target hit: first entry done
                candle("2026-11-23T09:33:00", 95, 210, 95, 205),  # would be a re-entry
            ],
        }
        closed = app._simulate_first_entry_holding(days, monday, **kwargs)
        self.assertEqual(closed["outcome"], "target")
        self.assertEqual(closed["pnl_points"], 100)
        self.assertEqual(closed["pnl"], 1000)

        days = {
            monday: [candle("2026-11-23T09:31:00", 190, 210, 195, 205)],
            tuesday: [candle("2026-11-24T09:20:00", 150, 260, 205, 240)],
            wednesday: [candle("2026-11-25T09:20:00", 95, 250, 240, 120)],
        }
        carried = app._simulate_first_entry_holding(days, monday, **kwargs, expiry=wednesday)
        self.assertEqual(carried["outcome"], "target")
        self.assertEqual(carried["exit_time"], "2026-11-25T09:20:00+05:30")

        still_open = app._simulate_first_entry_holding(
            {key: days[key] for key in (monday, tuesday)}, monday, **kwargs, expiry=wednesday
        )
        self.assertEqual(still_open["outcome"], "open")
        self.assertEqual(still_open["last_price"], 240)
        self.assertEqual(still_open["pnl_points"], -40)

        expired = app._simulate_first_entry_holding(
            {key: days[key] for key in (monday, tuesday)}, monday, **kwargs,
            expiry=tuesday, expired=True,
        )
        self.assertEqual(expired["outcome"], "expired")
        self.assertEqual(expired["exit_price"], 240)

        stopped = app._simulate_first_entry_holding(
            {monday: days[monday], tuesday: [candle("2026-11-24T09:40:00", 150, 320, 205, 310)]},
            monday, **kwargs,
        )
        self.assertEqual((stopped["outcome"], stopped["exit_price"], stopped["pnl"]), ("stop_loss", 300, -1000))
        self.assertIsNone(app._simulate_first_entry_holding({monday: []}, monday, **kwargs))

    def test_open_holding_recalculates_trailing_stop_from_latest_two_days(self) -> None:
        def candle(day: date, time: str, open_: float, high: float, low: float, close: float) -> dict:
            return {
                "time": f"{day.isoformat()}T{time}:00+05:30",
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
            }

        entry_day = date(2026, 11, 27)
        prior_day = date(2026, 11, 26)
        record = {
            "session_date": entry_day.isoformat(),
            "option_type": "CALL",
            "expiry": "2026-12-01",
            "entry": 208.08,
            "target": 52.02,
            "stop": 364.14,
            "main_stop": 364.14,
            "trailing_stop": 400.0,
            "trailing_stop_pct": 10,
            "security_id": "call-id",
        }
        days = {
            "call-id": {
                prior_day: [candle(prior_day, "15:29", 450, 461, 440, 455)],
                entry_day: [
                    candle(entry_day, "09:15", 450, 461, 440, 455),
                    candle(entry_day, "09:31", 205, 210, 200, 205),
                ],
            }
        }

        result = app._evaluate_holdings(
            [record],
            days,
            {"call-id": 25},
            datetime_time(9, 30),
            datetime(2026, 11, 30, 8, 0, tzinfo=app.IST),
        )[0][1]

        self.assertEqual(result["outcome"], "open")
        self.assertEqual(result["trailing_stop"], 507.1)
        self.assertEqual(result["active_stop"], 364.14)

    def test_cutoff_refresh_uses_completed_day_for_next_session_tsl(self) -> None:
        def candle(day: date, time: str, open_: float, high: float, low: float, close: float) -> dict:
            return {
                "time": f"{day.isoformat()}T{time}:00+05:30",
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
            }

        entry_day = date(2026, 11, 27)
        prior_day = date(2026, 11, 26)
        cutoff_day = date(2026, 11, 30)
        self.assertEqual(
            app._scheduled_session_dates(
                datetime(2026, 11, 30, 16, 30, tzinfo=app.IST),
                set(),
                datetime_time(16, 30),
            ),
            (date(2026, 12, 1), cutoff_day),
        )
        record = {
            "session_date": entry_day.isoformat(),
            "option_type": "CALL",
            "expiry": "2026-12-01",
            "entry": 208,
            "target": 52,
            "stop": 1000,
            "main_stop": 1000,
            "trailing_stop": 330,
            "trailing_stop_pct": 10,
            "security_id": "closed-call-id",
        }
        days = {
            "closed-call-id": {
                prior_day: [candle(prior_day, "15:29", 250, 260, 240, 255)],
                entry_day: [candle(entry_day, "09:31", 205, 210, 200, 205)],
                cutoff_day: [candle(cutoff_day, "15:29", 250, 280, 100, 200)],
            }
        }

        before_cutoff = app._evaluate_holdings(
            [record],
            days,
            {"closed-call-id": 25},
            datetime_time(9, 30),
            datetime(2026, 11, 30, 16, 29, tzinfo=app.IST),
            trailing_cutoff=datetime_time(16, 30),
        )[0][1]
        at_cutoff = app._evaluate_holdings(
            [record],
            days,
            {"closed-call-id": 25},
            datetime_time(9, 30),
            datetime(2026, 11, 30, 16, 30, tzinfo=app.IST),
            trailing_cutoff=datetime_time(16, 30),
        )[0][1]

        self.assertEqual(before_cutoff["trailing_stop"], 286.0)
        self.assertEqual(at_cutoff["outcome"], "open")
        self.assertEqual(at_cutoff["trailing_stop"], 308.0)
        self.assertEqual(at_cutoff["trailing_stop_as_of"], "2026-11-30")
        chart = app._holding_chart_leg(
            record,
            at_cutoff,
            days["closed-call-id"],
            25,
            datetime(2026, 11, 30, 16, 30, tzinfo=app.IST),
        )
        json.dumps(chart, allow_nan=False)

    def test_closed_holding_keeps_saved_tsl_after_stop_target_or_market_exit(self) -> None:
        def candle(day: date, time: str, open_: float, high: float, low: float, close: float) -> dict:
            return {
                "time": f"{day.isoformat()}T{time}:00+05:30",
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
            }

        entry_day = date(2026, 11, 27)
        prior_day = date(2026, 11, 26)
        cutoff_day = date(2026, 11, 30)
        record = {
            "session_date": entry_day.isoformat(),
            "option_type": "CALL",
            "expiry": "2026-12-01",
            "entry": 208.08,
            "target": 52.02,
            "stop": 364.14,
            "main_stop": 364.14,
            "trailing_stop": 555.72,
            "trailing_stop_pct": 10,
            "security_id": "closed-call-id",
        }
        cases = {
            "stop_loss": {
                entry_day: [candle(entry_day, "09:31", 205, 400, 200, 380)],
            },
            "target": {
                entry_day: [candle(entry_day, "09:31", 205, 210, 200, 205)],
                cutoff_day: [
                    candle(cutoff_day, "09:15", 100, 110, 80, 100),
                    candle(cutoff_day, "09:31", 100, 110, 50, 60),
                ],
            },
            app.MARKET_EXIT_REASON: {
                entry_day: [candle(entry_day, "09:31", 205, 210, 200, 205)],
                cutoff_day: [candle(cutoff_day, "09:15", 40, 45, 39, 40)],
            },
        }

        for expected_exit, later_days in cases.items():
            with self.subTest(exit=expected_exit):
                days = {
                    "closed-call-id": {
                        prior_day: [candle(prior_day, "15:29", 450, 461, 440, 455)],
                        **later_days,
                    }
                }
                result = app._evaluate_holdings(
                    [record],
                    days,
                    {"closed-call-id": 25},
                    datetime_time(9, 30),
                    datetime(2026, 11, 30, 16, 30, tzinfo=app.IST),
                    trailing_cutoff=datetime_time(16, 30),
                )[0][1]

                self.assertEqual(result["outcome"], "target" if expected_exit == app.MARKET_EXIT_REASON else expected_exit)
                self.assertEqual(result["trailing_stop"], 555.72)

    def test_closed_market_entry_tsl_is_not_overwritten_on_persist(self) -> None:
        row = {
            "session_date": "2026-11-27", "option_type": "CALL", "expiry": "2026-12-01",
            "strike": 25600, "security_id": "47814", "lot_size": 65, "entry": 208.08,
            "target": 52.02, "stop": 364.14, "main_stop": 364.14,
            "trailing_stop": 507.1, "entry_time": "2026-11-27T09:31:00+05:30",
            "entry_price": 208.08, "outcome": "stop_loss",
            "exit_time": "2026-11-30T12:50:00+05:30", "exit_price": 364.14,
            "last_price": 364.14, "pnl_points": -156.06, "pnl": -10143.9,
        }
        app._persist_market_entries(
            self.db_path, [row], datetime(2026, 11, 30, 16, 40, tzinfo=app.IST)
        )
        app._persist_market_entries(
            self.db_path, [{**row, "trailing_stop": 555.72}],
            datetime(2026, 11, 30, 16, 45, tzinfo=app.IST),
        )

        with app.connect_db(self.db_path) as db:
            saved = db.execute(
                "SELECT trailing_stop FROM market_entries WHERE session_date = ? AND option_type = ?",
                ("2026-11-27", "CALL"),
            ).fetchone()
            history = db.execute(
                "SELECT COUNT(*) AS count FROM market_entry_tsl_history"
            ).fetchone()
        self.assertEqual(saved["trailing_stop"], 507.1)
        self.assertEqual(history["count"], 0)

    def test_saved_tsl_is_used_for_closed_holding_and_report_history_is_dated(self) -> None:
        row = {
            "session_date": "2026-11-27", "option_type": "CALL", "expiry": "2026-12-01",
            "strike": 25600, "security_id": "47814", "lot_size": 65, "entry": 208.08,
            "target": 52.02, "stop": 364.14, "main_stop": 364.14,
            "trailing_stop": 507.1, "trailing_stop_as_of": "2026-11-27",
            "entry_time": "2026-11-27T09:31:00+05:30", "entry_price": 208.08,
            "outcome": "open", "exit_time": None, "exit_price": None,
            "last_price": 200.0, "pnl_points": 8.08, "pnl": 525.2,
        }
        app._persist_market_entries(
            self.db_path, [row], datetime(2026, 11, 27, 16, 30, tzinfo=app.IST)
        )
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions (session_date, data_as_of, created_at, status)
                VALUES (?, ?, ?, 'complete')
                """,
                ("2026-11-27", "2026-11-26", "2026-11-26T16:30:00+05:30"),
            )
            recommendation = {
                "expiry": "2026-12-01", "strike": 25600, "security_id": "47814",
                "levels": {
                    "entry": 208.08, "target": 52.02, "stop_loss": 364.14,
                    "main_stop": 364.14, "trailing_stop": 555.72,
                },
            }
            with patch.object(
                app,
                "_build_dashboard",
                return_value={
                    "recommendations": {"PUT": None, "CALL": recommendation},
                    "gap_scenarios": {
                        "PUT": {"status": "no_normal_setup"},
                        "CALL": {"status": "not_triggered"},
                    },
                    "settings": {"trailing_stop_pct": 10},
                },
            ):
                records = app._holdings_session_records(
                    db, date(2026, 11, 27), date(2026, 11, 27), self.db_path,
                    now=datetime(2026, 11, 27, 16, 30, tzinfo=app.IST),
                )
            report = app._market_report_payload(db)

        self.assertEqual(records[0]["trailing_stop"], 507.1)
        expected_history = [{
            "data_as_of": "2026-11-27",
            "trailing_stop": 507.1,
            "active_stop": 364.14,
        }]
        self.assertEqual(report["entries"][0]["trailing_stop_history"], expected_history)

        holding = {
            "entry_time": row["entry_time"], "entry_price": row["entry_price"],
            "exit_time": None, "exit_price": None, "exit_reason": None,
            "outcome": "open", "last_price": 200.0, "lot_size": 65,
            "stop_adjustments": [], "active_stop": 364.14, "pnl_points": 8.08,
            "pnl": 525.2, "trailing_stop": 507.1,
            "trailing_stop_as_of": "2026-11-27",
        }
        with (
            patch.object(app, "_holdings_session_records", return_value=records),
            patch.object(app, "_ensure_dhan_credentials", return_value=None),
            patch.object(
                app, "_resolve_holdings",
                return_value={
                    "results": [(records[0], holding)],
                    "days": {},
                    "lot_sizes": {"47814": 65},
                    "warnings": [],
                },
            ),
            patch.object(app, "_session_chart_legs", return_value={"PUT": None, "CALL": None}),
        ):
            payload = app._market_holdings_payload(
                self.db_path, 30, datetime(2026, 11, 27, 16, 30, tzinfo=app.IST),
                live_quotes=False,
            )
        self.assertEqual(payload["holdings"][0]["trailing_stop_history"], expected_history)
        json.dumps(payload, allow_nan=False)

    def test_fresh_tsl_recalculation_replaces_old_value_and_updates_history(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions (session_date, data_as_of, created_at, status)
                VALUES (?, ?, ?, 'complete')
                """,
                ("2026-11-30", "2026-11-27", "2026-11-30T17:00:00+05:30"),
            )
            db.execute(
                """
                INSERT INTO market_entries
                    (session_date, option_type, expiry, strike, security_id, lot_size,
                     entry_level, target, stop, main_stop, trailing_stop, entry_time,
                     entry_price, outcome, last_price, pnl_points, pnl, created_at,
                     updated_at, active_stop)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)
                """,
                (
                    "2026-11-30", "PUT", "2026-12-08", 25850, "42757", 65,
                    208.08, 52.02, 359.8875, 359.8875, 366.63,
                    "2026-11-30T09:31:00+05:30", 208.08, 200, 8.08, 525.2,
                    "2026-11-30T17:00:00+05:30", "2026-11-30T17:00:00+05:30",
                    359.8875,
                ),
            )
            db.execute(
                """
                INSERT INTO market_entry_tsl_history
                    (session_date, option_type, data_as_of, trailing_stop,
                     active_stop, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "2026-11-30", "PUT", "2026-11-30", 366.63, 359.8875,
                    "2026-11-30T17:20:00+05:30",
                ),
            )
            recommendation = {
                "expiry": "2026-12-08", "strike": 25850, "security_id": "42757",
                "levels": {
                    "entry": 208.08, "target": 52.02, "stop_loss": 359.8875,
                    "main_stop": 359.8875, "trailing_stop": 458.43,
                },
            }
            with patch.object(
                app,
                "_build_dashboard",
                return_value={
                    "recommendations": {"PUT": recommendation, "CALL": None},
                    "gap_scenarios": {
                        "PUT": {"status": "not_triggered"},
                        "CALL": {"status": "no_normal_setup"},
                    },
                    "settings": {"trailing_stop_pct": 10},
                },
            ):
                records = app._holdings_session_records(
                    db, date(2026, 11, 30), date(2026, 11, 30), self.db_path,
                    now=datetime(2026, 11, 30, 16, 30, tzinfo=app.IST),
                )

        record = records[0]
        self.assertEqual(record["trailing_stop"], 366.63)
        replay_holding = {
            "status": "open", "outcome": "open", "active_stop": 359.8875,
            "trailing_stop": 458.43, "trailing_stop_as_of": "2026-11-30",
        }
        with patch.object(
            app, "_simulate_first_entry_holding", return_value=replay_holding
        ):
            evaluated = app._evaluate_holdings(
                [record],
                {"42757": {
                    date(2026, 11, 27): [{"high": 416.75}],
                    date(2026, 11, 30): [{"high": 407.85}],
                }},
                {"42757": 65},
                datetime_time(9, 30),
                datetime(2026, 11, 30, 17, 20, tzinfo=app.IST),
            )[0][1]

        self.assertEqual(evaluated["trailing_stop"], 458.43)
        self.assertEqual(evaluated["active_stop"], 359.8875)

        app._persist_market_entries(
            self.db_path,
            [{
                **record,
                "lot_size": 65,
                "entry_time": "2026-11-30T09:31:00+05:30",
                "entry_price": 208.08,
                "outcome": "open",
                "exit_time": None,
                "exit_price": None,
                "last_price": 200,
                "pnl_points": 8.08,
                "pnl": 525.2,
                "trailing_stop": evaluated["trailing_stop"],
                "trailing_stop_as_of": evaluated["trailing_stop_as_of"],
                "stop": evaluated["active_stop"],
                "planned_stop": 359.8875,
            }],
            datetime(2026, 11, 30, 17, 21, tzinfo=app.IST),
        )
        with app.connect_db(self.db_path) as db:
            saved_entry = db.execute(
                """
                SELECT trailing_stop, active_stop FROM market_entries
                WHERE session_date = '2026-11-30' AND option_type = 'PUT'
                """
            ).fetchone()
            saved_history = db.execute(
                """
                SELECT trailing_stop, active_stop
                FROM market_entry_tsl_history
                WHERE session_date = '2026-11-30' AND option_type = 'PUT'
                  AND data_as_of = '2026-11-30'
                """
            ).fetchone()
        self.assertEqual((saved_entry["trailing_stop"], saved_entry["active_stop"]), (458.43, 359.8875))
        self.assertEqual(
            (saved_history["trailing_stop"], saved_history["active_stop"]),
            (458.43, 359.8875),
        )

    def test_saving_a_session_records_lot_sizes_and_never_blocks_on_lookup_failure(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO trade_sessions (session_date, data_as_of, created_at, status, error_message, expiries_json)"
                " VALUES ('2026-12-01', '2026-11-30', 'x', 'complete', '', '[]')"
            )
            db.execute(
                """
                INSERT INTO session_option_quotes
                    (session_date, expiry, option_type, strike, security_id, last_price,
                     high_2d, low_2d, open_interest, updated_at)
                VALUES ('2026-12-01', '2026-12-08', 'PUT', 26100, 'live-id', 200, 210, 190, 1000, 'x')
                """
            )
        with patch.object(app, "_dhan_instrument_lot_sizes", return_value={"live-id": 65}):
            self.record_session_lot_sizes(self.db_path, "2026-12-01")
        with app.connect_db(self.db_path) as db:
            saved = db.execute("SELECT security_id, lot_size, source FROM contract_lot_sizes").fetchall()
        self.assertEqual([tuple(row) for row in saved], [("live-id", 65, "master")])
        with patch.object(app, "_dhan_instrument_lot_sizes", side_effect=app.DhanApiError("offline")):
            self.record_session_lot_sizes(self.db_path, "2026-12-02")

    def test_expired_contract_lot_size_uses_saved_value_when_master_dropped_it(self) -> None:
        contract = {
            "session_date": "2026-11-27", "option_type": "CALL", "expiry": "2026-12-01",
            "strike": 25600.0, "security_id": "expired-id",
        }
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO contract_lot_sizes VALUES (?, ?, ?, ?, ?, 65, 'saved', ?)",
                ("2026-11-27", "CALL", "2026-12-01", 25600.0, "expired-id", "2026-11-27T10:00:00"),
            )
        with patch.object(app, "_dhan_instrument_lot_sizes") as master:
            self.assertEqual(
                app._resolve_contract_lot_sizes(self.db_path, [contract]), {"expired-id": 65}
            )
        master.assert_not_called()

    def test_lot_size_lookup_is_saved_and_unknown_contracts_still_fail(self) -> None:
        contract = {
            "session_date": "2026-12-01", "option_type": "PUT", "expiry": "2026-12-08",
            "strike": 26100.0, "security_id": "live-id",
        }
        with patch.object(app, "_dhan_instrument_lot_sizes", return_value={"live-id": 65}):
            self.assertEqual(
                app._resolve_contract_lot_sizes(self.db_path, [contract]), {"live-id": 65}
            )
        with patch.object(app, "_dhan_instrument_lot_sizes", return_value={}) as master:
            self.assertEqual(
                app._resolve_contract_lot_sizes(self.db_path, [contract]), {"live-id": 65}
            )
            master.assert_not_called()
            with self.assertRaisesRegex(app.DhanApiError, "missing lot sizes"):
                app._resolve_contract_lot_sizes(
                    self.db_path, [{**contract, "security_id": "gone-id", "expiry": "2026-12-15"}]
                )

    def test_never_entered_expired_contract_uses_the_lot_size_shared_by_its_expiry(self) -> None:
        saved = {
            "session_date": "2026-11-27", "option_type": "CALL", "expiry": "2026-12-01",
            "strike": 25600.0, "security_id": "entered-id",
        }
        other = {**saved, "session_date": "2026-11-26", "strike": 25400.0, "security_id": "other-id"}
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO contract_lot_sizes VALUES (?, ?, ?, ?, ?, 65, 'saved', ?)",
                ("2026-11-27", "CALL", "2026-12-01", 25600.0, "entered-id", "2026-11-27T10:00:00"),
            )
        with patch.object(app, "_dhan_instrument_lot_sizes", return_value={}):
            self.assertEqual(
                app._resolve_contract_lot_sizes(self.db_path, [other]), {"other-id": 65}
            )
            with app.connect_db(self.db_path) as db:
                db.execute(
                    "INSERT INTO contract_lot_sizes VALUES (?, ?, ?, ?, ?, 75, 'saved', ?)",
                    ("2026-11-28", "PUT", "2026-12-01", 25000.0, "odd-id", "2026-11-28T10:00:00"),
                )
            with self.assertRaisesRegex(app.DhanApiError, "missing lot sizes"):
                app._resolve_contract_lot_sizes(
                    self.db_path, [{**other, "security_id": "third-id", "strike": 25300.0}]
                )

    def test_holdings_fetch_includes_previous_market_sessions_for_trailing_stop(self) -> None:
        with app.connect_db(self.db_path) as db:
            for day in ("2026-11-25", "2026-11-26", "2026-11-27"):
                app.add_or_update_bar(
                    db, {"date": day, "high": 100, "low": 90}
                )

        current = datetime(2026, 11, 30, 15, 0, tzinfo=app.IST)
        api = MagicMock()
        record = {
            "session_date": "2026-11-27",
            "option_type": "CALL",
            "expiry": "2026-12-01",
            "strike": 25600.0,
            "security_id": "tsl-contract-id",
        }
        with patch.object(app, "DhanApi", return_value=api), \
                patch.object(app, "_dhan_instrument_lot_sizes", return_value={"tsl-contract-id": 25}), \
                patch.object(app, "_holdings_candles", return_value={}) as fetch_candles:
            app.HOLDINGS_LOT_SIZES.pop("tsl-contract-id", None)
            app._holdings_market_data(
                self.db_path, {"access_token": "test-token"}, [record], current
            )

        self.assertEqual(fetch_candles.call_args.args[3:5], (
            date(2026, 11, 25), date(2026, 11, 30)
        ))

    def test_holding_gap_up_open_uses_opening_window_high_plus_percent_as_new_stop(self) -> None:
        def candle(stamp: str, open_: float, high: float, low: float, close: float) -> dict:
            return {"time": f"{stamp}+05:30", "open": open_, "high": high, "low": low, "close": close}

        entry_day, gap_day, next_day = date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30)
        kwargs = dict(
            entry=209.9, target=52.45, stop=367.3, lot_size=65, entry_start=datetime_time(9, 30)
        )
        base = {entry_day: [candle("2026-11-26T09:31:00", 205, 210, 200, 205)]}

        days = {
            **base,
            gap_day: [
                candle("2026-11-27T09:15:00", 400, 410, 395, 405),
                candle("2026-11-27T09:20:00", 405, 450, 400, 440),  # window high, above old stop
                candle("2026-11-27T09:29:00", 440, 445, 430, 435),
                candle("2026-11-27T09:30:00", 435, 480, 430, 470),  # below the new stop 495
                candle("2026-11-27T09:31:00", 470, 496, 460, 490),  # new stop hit
            ],
        }
        stopped = app._simulate_first_entry_holding(days, entry_day, **kwargs)
        self.assertEqual((stopped["outcome"], stopped["exit_price"]), ("stop_loss", 495))
        self.assertEqual(stopped["exit_time"], "2026-11-27T09:31:00+05:30")
        self.assertEqual(stopped["active_stop"], 495)
        self.assertEqual(
            stopped["stop_adjustments"],
            [{"date": "2026-11-27", "previous_stop": 367.3, "open": 400, "window_high": 450,
              "stop": 495.0, "reason": "gap_open"}],
        )

        carried = app._simulate_first_entry_holding(
            {**base, gap_day: days[gap_day][:4], next_day: [candle("2026-11-30T09:15:00", 300, 310, 290, 300)]},
            entry_day, **kwargs,
        )
        self.assertEqual(carried["outcome"], "open")
        self.assertEqual(carried["active_stop"], 495)

        # Without a gap-up open, a 09:15-09:30 high reaching the stop also re-bases it.
        no_gap_days = {**base, gap_day: [
            candle("2026-11-27T09:15:00", 300, 380, 290, 370),
            candle("2026-11-27T09:29:00", 370, 390, 360, 365),
        ]}
        paused = app._simulate_first_entry_holding(no_gap_days, entry_day, **kwargs)
        self.assertEqual((paused["outcome"], paused["stop_adjustments"]), ("open", []))
        no_gap_days[gap_day].append(candle("2026-11-27T09:30:00", 365, 370, 360, 368))
        breached = app._simulate_first_entry_holding(no_gap_days, entry_day, **kwargs)
        self.assertEqual((breached["outcome"], breached["active_stop"]), ("open", 429.0))
        self.assertEqual(
            breached["stop_adjustments"],
            [{"date": "2026-11-27", "previous_stop": 367.3, "open": 300, "window_high": 390,
              "stop": 429.0, "reason": "window_high"}],
        )

        # The window staying below the stop leaves it unchanged; it executes after 09:30.
        quiet = app._simulate_first_entry_holding(
            {**base, gap_day: [
                candle("2026-11-27T09:15:00", 300, 340, 290, 330),
                candle("2026-11-27T09:30:00", 330, 370, 320, 368),
            ]},
            entry_day, **kwargs,
        )
        self.assertEqual((quiet["outcome"], quiet["exit_price"], quiet["stop_adjustments"]),
                         ("stop_loss", 367.3, []))
        self.assertEqual(quiet["exit_time"], "2026-11-27T09:30:00+05:30")

        target_in_window = app._simulate_first_entry_holding(
            {**base, gap_day: [
                candle("2026-11-27T09:15:00", 300, 380, 290, 370),
                candle("2026-11-27T09:20:00", 120, 125, 50, 60),
            ]},
            entry_day, **kwargs,
        )
        self.assertEqual((target_in_window["exit_reason"], target_in_window["exit_price"]), ("Target", 52.45))

        forming = app._simulate_first_entry_holding(
            {**base, gap_day: days[gap_day][:2]}, entry_day, **kwargs
        )
        self.assertEqual((forming["outcome"], forming["active_stop"]), ("open", 367.3))

    def test_market_report_keeps_the_reason_for_a_raised_stop(self) -> None:
        adjustment = {"date": "2026-12-30", "window_high": 426.75, "stop": 469.43}
        row = {
            "session_date": "2026-12-29", "option_type": "CALL", "expiry": "2027-01-05",
            "strike": 25150, "security_id": "44000", "lot_size": 65, "entry": 215.145,
            "target": 53.79, "stop": 469.43, "planned_stop": 376.5, "main_stop": 376.5,
            "trailing_stop": 418.28, "entry_time": "2026-12-29T14:21:00+05:30",
            "entry_price": 215.145, "outcome": "open", "exit_time": None, "exit_price": None,
            "last_price": 400.0, "pnl_points": -184.86, "pnl": -12015.9,
            "stop_adjustments": [adjustment],
        }
        app._persist_market_entries(self.db_path, [row], datetime(2026, 12, 30, 10, 0, tzinfo=app.IST))
        with app.connect_db(self.db_path) as db:
            saved = app._market_report_payload(db)["entries"]
        self.assertEqual(saved[0]["stop_adjustments"], [adjustment])

    def test_raised_window_stop_is_not_pulled_back_by_msl_or_older_tsl(self) -> None:
        def candle(day: date, stamp: str, high: float) -> dict:
            return {"time": f"{day}T{stamp}:00+05:30", "open": high - 5, "high": high,
                    "low": high - 10, "close": high - 5}

        first, entry_day, gap_day, next_day = (date(2026, 11, day) for day in (25, 26, 27, 30))
        days = {
            first: [candle(first, "10:00", 380)],
            entry_day: [candle(entry_day, "09:31", 215)],
            gap_day: [candle(gap_day, "09:15", 420), candle(gap_day, "09:30", 450)],
        }
        kwargs = dict(entry=209.9, target=52.45, stop=367.3, main_stop=367.3,
                      trailing_stop_pct=10, lot_size=65, entry_start=datetime_time(9, 30))

        # Same day: the TSL from data older than the re-base leaves the raised stop alone.
        same_day = app._simulate_first_entry_holding(days, entry_day, trailing_as_of=entry_day, **kwargs)
        self.assertEqual((same_day["outcome"], same_day["active_stop"]), ("open", 462.0))

        # Next session: MSL no longer caps it; a TSL above it does not widen it either.
        days[next_day] = [candle(next_day, "09:30", 400)]
        carried = app._simulate_first_entry_holding(days, entry_day, trailing_as_of=gap_day, **kwargs)
        self.assertEqual((carried["outcome"], carried["active_stop"]), ("open", 462.0))

        # A window reaching the raised stop raises it again.
        again = app._simulate_first_entry_holding(
            {**days, next_day: [candle(next_day, "09:15", 470), candle(next_day, "09:30", 400)]},
            entry_day, trailing_as_of=gap_day, **kwargs)
        self.assertEqual((again["outcome"], again["active_stop"]), ("open", 517.0))

        # A later, lower two-day high still tightens the raised stop.
        later = date(2026, 12, 1)
        days[gap_day] = [candle(gap_day, "09:15", 420), candle(gap_day, "09:30", 390)]
        days[later] = [candle(later, "09:30", 390)]
        tightened = app._simulate_first_entry_holding(days, entry_day, trailing_as_of=later, **kwargs)
        self.assertEqual((tightened["outcome"], tightened["active_stop"]), ("open", 440.0))

    def test_intraday_replay_never_executes_stop_loss_before_0930(self) -> None:
        def candle(stamp: str, open_: float, high: float, low: float, close: float) -> dict:
            return {"time": f"2026-11-27T{stamp}+05:30", "open": open_, "high": high, "low": low, "close": close}

        kwargs = dict(entry=200, target=50, stop=350, lot_size=65, entry_start=datetime_time(9, 15))
        early = [
            candle("09:15:00", 190, 205, 185, 200),  # entry
            candle("09:20:00", 200, 400, 195, 380),  # above the stop, but paused
        ]
        paused = app._simulate_short_option_intraday(early, session_over=False, **kwargs)["entries"]
        self.assertEqual(paused[0]["status"], "open")

        stopped = app._simulate_short_option_intraday(
            [*early, candle("09:30:00", 380, 390, 370, 385)], **kwargs
        )["entries"]
        self.assertEqual((stopped[0]["exit_reason"], stopped[0]["exit_time"]), ("Stop loss", "2026-11-27T09:30:00+05:30"))

        target = app._simulate_short_option_intraday(
            [*early, candle("09:25:00", 100, 110, 45, 60)], **kwargs
        )["entries"]
        self.assertEqual((target[0]["exit_reason"], target[0]["exit_price"]), ("Target", 50))

    def test_holding_gap_down_open_exits_at_the_market_open(self) -> None:
        def candle(stamp: str, open_: float, high: float, low: float, close: float) -> dict:
            return {"time": f"{stamp}+05:30", "open": open_, "high": high, "low": low, "close": close}

        entry_day, gap_day = date(2026, 11, 26), date(2026, 11, 27)
        kwargs = dict(
            entry=209.9, target=52.45, stop=367.3, lot_size=65, entry_start=datetime_time(9, 30)
        )
        base = {entry_day: [candle("2026-11-26T09:31:00", 205, 210, 200, 205)]}

        gapped = app._simulate_first_entry_holding(
            {**base, gap_day: [
                candle("2026-11-27T09:15:00", 40, 45, 35, 42),
                candle("2026-11-27T09:16:00", 42, 400, 41, 390),
            ]},
            entry_day, **kwargs,
        )
        self.assertEqual((gapped["outcome"], gapped["exit_reason"]), ("target", "Market exit"))
        self.assertEqual((gapped["exit_price"], gapped["exit_time"]), (40, "2026-11-27T09:15:00+05:30"))
        self.assertAlmostEqual(gapped["pnl_points"], 169.9)

        normal = app._simulate_first_entry_holding(
            {**base, gap_day: [
                candle("2026-11-27T09:15:00", 60, 70, 50, 55),
            ]},
            entry_day, **kwargs,
        )
        self.assertEqual((normal["exit_reason"], normal["exit_price"]), ("Target", 52.45))

    def test_dhan_order_switches_default_off_and_do_nothing(self) -> None:
        now = datetime(2026, 11, 27, 9, 45, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            strategy = app._read_strategy_settings(db)
            self.assertFalse(strategy["make_entry_enabled"])
            self.assertFalse(strategy["holding_gap_actions_enabled"])
            self.assertFalse(strategy["recalculated_stop_enabled"])
            for key in (
                "make_entry_enabled", "holding_gap_actions_enabled",
                "recalculated_stop_enabled",
            ):
                with self.assertRaisesRegex(app.RequestError, "disabled"):
                    app.update_strategy_settings(db, {key: True})
            # Even a stored "on" value is ignored while the feature is locked.
            db.execute(
                "INSERT INTO strategy_settings (strategy_id, key, value) VALUES (?, 'make_entry_enabled', 'true')",
                (app.STRATEGY_ID,),
            )
            db.execute(
                "INSERT INTO strategy_settings (strategy_id, key, value) "
                "VALUES (?, 'recalculated_stop_enabled', 'true')",
                (app.STRATEGY_ID,),
            )
            self.assertFalse(app._read_strategy_settings(db)["make_entry_enabled"])
            self.assertFalse(app._read_strategy_settings(db)["recalculated_stop_enabled"])
        with patch.object(app, "_ensure_dhan_credentials") as credentials, \
                patch.object(app, "DhanApi") as api:
            app._dhan_orders_tick(self.db_path, now)
        credentials.assert_not_called()
        api.assert_not_called()
        with app.connect_db(self.db_path) as db:
            self.assertEqual(app._dhan_calls_payload(db)["calls"], [])

    def test_recalculated_stop_switch_is_locked_off(self) -> None:
        with app.connect_db(self.db_path) as db:
            self.assertFalse(app._read_strategy_settings(db)["recalculated_stop_enabled"])
            with self.assertRaisesRegex(app.RequestError, "disabled"):
                app.update_strategy_settings(db, {"recalculated_stop_enabled": True})
            db.execute(
                "INSERT INTO strategy_settings (strategy_id, key, value) "
                "VALUES (?, 'recalculated_stop_enabled', 'true')",
                (app.STRATEGY_ID,),
            )
            self.assertFalse(app._read_strategy_settings(db)["recalculated_stop_enabled"])

    def test_dhan_api_calls_migration_allows_recalculated_stop_action(self) -> None:
        old_db_path = Path(self.temp_dir.name) / "old-dhan-calls.sqlite3"
        with app.connect_db(old_db_path) as db:
            db.execute(
                """
                CREATE TABLE dhan_api_calls (
                    call_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_key TEXT NOT NULL,
                    action TEXT NOT NULL CHECK (action IN ('entry', 'gap_stop', 'gap_target')),
                    session_date TEXT NOT NULL,
                    option_type TEXT NOT NULL,
                    security_id TEXT NOT NULL,
                    contract TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('success', 'failed')),
                    order_id TEXT,
                    order_status TEXT,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                "INSERT INTO dhan_api_calls "
                "(call_key, action, session_date, option_type, security_id, contract, "
                "endpoint, request_json, status, message, created_at) "
                "VALUES ('entry:key', 'entry', '2026-11-27', 'CALL', 'id', 'contract', "
                "'POST /super/orders', '{}', 'success', 'ok', '2026-11-27T09:30:00')"
            )

        app.initialize_db(old_db_path)
        with app.connect_db(old_db_path) as db:
            db.execute(
                "INSERT INTO dhan_api_calls "
                "(call_key, action, session_date, option_type, security_id, contract, "
                "endpoint, request_json, status, message, created_at) "
                "VALUES ('recalc:key', 'recalculated_stop', '2026-11-27', 'CALL', 'id', "
                "'contract', 'PUT /super/orders/id', '{}', 'success', 'ok', "
                "'2026-11-27T16:00:00')"
            )
            actions = [
                row["action"]
                for row in db.execute("SELECT action FROM dhan_api_calls ORDER BY call_id")
            ]
        self.assertEqual(actions, ["entry", "recalculated_stop"])

    def test_recalculated_stop_updates_linked_order_once_at_its_configured_time(self) -> None:
        current = datetime(2026, 11, 27, 9, 16, tzinfo=app.IST)
        row = {
            "session_date": "2026-11-27",
            "option_type": "CALL",
            "expiry": "2026-12-01",
            "strike": 25600,
            "security_id": "recalc-contract",
            "outcome": "open",
            "stop": 300.01,
            "main_stop": 364.14,
            "trailing_stop": 300.01,
            "planned_stop": 364.14,
        }
        with patch.object(app, "ORDER_AUTOMATION_AVAILABLE", True):
            with app.connect_db(self.db_path) as db:
                app.update_strategy_settings(db, {"recalculated_stop_enabled": True})
                db.execute(
                    "INSERT INTO dhan_orders VALUES "
                    "('2026-11-27', 'CALL', 'recalc-contract', 'super-order-1', "
                    "'2026-11-27T09:30:00')"
                )
                db.execute(
                    "INSERT INTO dhan_api_calls "
                    "(call_key, action, session_date, option_type, security_id, contract, "
                    "endpoint, request_json, status, order_id, order_status, message, created_at) "
                    "VALUES ('entry:2026-11-27:CALL', 'entry', '2026-11-27', 'CALL', "
                    "'recalc-contract', 'NIFTY 01 DEC 25,600 CALL', 'POST /super/orders', "
                    "?, 'success', 'super-order-1', 'PENDING', 'entry sent', "
                    "'2026-11-27T09:30:00')",
                    (json.dumps({"stopLossPrice": 364.15}),),
                )
        api = MagicMock(client_id="1000")
        api.put.return_value = {
            "orderId": "super-order-1",
            "orderStatus": "PENDING",
        }
        with patch.object(app, "ORDER_AUTOMATION_AVAILABLE", True), \
                patch.object(
                    app, "_ensure_dhan_credentials", return_value={"access_token": "test-token"}
                ), patch.object(app, "DhanApi", return_value=api), patch.object(
                    app, "_market_holdings_payload", return_value={"holdings": [row]}
                ):
            app._dhan_orders_tick(self.db_path, current)
            app._dhan_orders_tick(self.db_path, current)

        api.put.assert_called_once_with(
            "/super/orders/super-order-1",
            {
                "dhanClientId": "1000",
                "orderId": "super-order-1",
                "legName": "STOP_LOSS_LEG",
                "stopLossPrice": 300.0,
                "trailingJump": 0,
            },
        )
        with app.connect_db(self.db_path) as db:
            calls = app._dhan_calls_payload(db)["calls"]
        self.assertEqual(calls[0]["action"], "recalculated_stop")
        self.assertEqual(calls[0]["request"]["stopLossPrice"], 300.0)

    def test_make_entry_places_one_super_order_and_logs_status_and_reference(self) -> None:
        now = datetime(2026, 11, 27, 9, 45, tzinfo=app.IST)
        record = {
            "session_date": "2026-11-27", "option_type": "PUT", "expiry": "2026-12-01",
            "strike": 25000, "security_id": "777", "entry": 209.9, "target": 52.45,
            "stop": 367.3, "main_stop": 367.3, "trailing_stop": None,
        }
        with app.connect_db(self.db_path) as db, patch.object(app, "ORDER_AUTOMATION_AVAILABLE", True):
            app.update_strategy_settings(db, {"make_entry_enabled": True})
            db.execute(
                "INSERT INTO trade_sessions (session_date, data_as_of, created_at, status) "
                "VALUES ('2026-11-27', '2026-11-26', '2026-11-26T16:00:00', 'complete')"
            )
        api = MagicMock(client_id="1000")
        api.post.return_value = {"orderId": "112111182198", "orderStatus": "PENDING"}
        app.HOLDINGS_LOT_SIZES["777"] = 65
        patches = (
            patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "t"}),
            patch.object(app, "DhanApi", return_value=api),
            patch.object(app, "_holdings_session_records", return_value=[record]),
            patch.object(app, "_calendar_status", return_value={"is_trading_day": True}),
            patch.object(app, "ORDER_AUTOMATION_AVAILABLE", True),
        )
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            with patch.object(app, "_holdings_live_prices", return_value={"777": 250.0}):
                app._dhan_orders_tick(self.db_path, now)  # price above the entry level
            api.post.assert_not_called()
            with patch.object(app, "_holdings_live_prices", return_value={"777": 180.0}):
                app._dhan_orders_tick(self.db_path, now)
                app._dhan_orders_tick(self.db_path, now)  # never placed twice
        api.post.assert_called_once()
        endpoint, payload = api.post.call_args.args
        self.assertEqual(endpoint, "/super/orders")
        self.assertEqual(
            (payload["transactionType"], payload["quantity"], payload["price"],
             payload["targetPrice"], payload["stopLossPrice"], payload["securityId"]),
            ("SELL", 65, 209.9, 52.45, 367.3, "777"),
        )
        with app.connect_db(self.db_path) as db:
            call = app._dhan_calls_payload(db)["calls"][0]
            order = db.execute("SELECT order_id FROM dhan_orders").fetchone()
        self.assertEqual((call["status"], call["order_id"], call["action"]), ("success", "112111182198", "entry"))
        self.assertEqual(order["order_id"], "112111182198")

    def test_order_action_times_default_validate_and_persist(self) -> None:
        with app.connect_db(self.db_path) as db:
            settings = app._read_strategy_settings(db)
            self.assertEqual(
                (
                    settings["gap_regeneration_time"],
                    settings["recalculated_stop_time"],
                    settings["holding_gap_actions_time"],
                ),
                ("09:31", "09:16", "09:31"),
            )
            self.assertFalse(settings["gap_regeneration_enabled"])
            for key, bad in (
                ("gap_regeneration_time", "09:29"),
                ("recalculated_stop_time", "09:14"),
                ("holding_gap_actions_time", "09:29"),
                ("holding_gap_actions_time", "15:30"),
                ("gap_regeneration_time", "9:45"),
            ):
                with self.assertRaisesRegex(app.RequestError, "Choose the"):
                    app.update_strategy_settings(db, {key: bad})
            saved = app.update_strategy_settings(
                db,
                {
                    "gap_regeneration_time": "09:30",
                    "recalculated_stop_time": "09:15",
                    "holding_gap_actions_time": "10:05",
                },
            )
            self.assertEqual(
                (saved["gap_regeneration_time"], saved["recalculated_stop_time"],
                 saved["holding_gap_actions_time"]),
                ("09:30", "09:15", "10:05"),
            )
            with self.assertRaisesRegex(app.RequestError, "disabled"):
                app.update_strategy_settings(db, {"gap_regeneration_enabled": True})

    def test_each_dhan_action_waits_for_its_configured_time(self) -> None:
        with patch.object(app, "ORDER_AUTOMATION_AVAILABLE", True):
            with app.connect_db(self.db_path) as db:
                app.update_strategy_settings(
                    db,
                    {key: True for key in app.ORDER_SWITCH_KEYS},
                )
            calls: list[str] = []
            with patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "t"}), \
                    patch.object(app, "DhanApi"), \
                    patch.object(app, "_calendar_status", return_value={"is_trading_day": True}), \
                    patch.object(
                        app, "_apply_recalculated_stop_orders",
                        side_effect=lambda *args: calls.append("recalculated"),
                    ), patch.object(
                        app, "_apply_holding_gap_actions",
                        side_effect=lambda *args: calls.append("holding_gap"),
                    ), patch.object(
                        app, "_place_entry_orders",
                        side_effect=lambda *args, **kwargs: calls.append(
                            "gap_entry" if kwargs.get("gap_entry") else "entry"
                        ),
                    ):
                seen = []
                for hour, minute in ((9, 15), (9, 16), (9, 30), (9, 31)):
                    calls.clear()
                    app._dhan_orders_tick(
                        self.db_path, datetime(2026, 12, 1, hour, minute, tzinfo=app.IST)
                    )
                    seen.append(list(calls))
        self.assertEqual(
            seen,
            [
                [],
                ["recalculated"],
                ["recalculated", "entry"],
                ["recalculated", "entry", "gap_entry", "holding_gap"],
            ],
        )

    def test_gap_regeneration_aborts_normal_entry_and_sends_regenerated_levels(self) -> None:
        now = datetime(2026, 12, 1, 9, 45, tzinfo=app.IST)

        def setup(side: str, security_id: str, entry: float, stop: float) -> dict:
            return {
                "session_date": "2026-12-01", "option_type": side, "expiry": "2026-12-08",
                "strike": 26100, "security_id": security_id, "entry": entry,
                "target": round(entry * 0.25, 2), "stop": stop, "main_stop": stop,
                "trailing_stop": None,
            }

        normal = [
            setup("PUT", "put-normal", 216.95, 379.65),
            setup("CALL", "call-normal", 197.15, 345.0),
        ]
        regenerated = [setup("PUT", "put-gap", 202.5, 354.38)]

        def records(*args, order_setup=None, **kwargs):
            return [dict(item) for item in (regenerated if order_setup == "gap" else normal)]

        def set_statuses(put: str, call: str) -> None:
            with app.connect_db(self.db_path) as db:
                db.execute("DELETE FROM session_gap_scenarios")
                db.executemany(
                    "INSERT INTO session_gap_scenarios "
                    "(session_date, option_type, status, result_json, error_message, updated_at) "
                    "VALUES ('2026-12-01', ?, ?, '{}', '', '2026-12-01T09:31:00+05:30')",
                    [("PUT", put), ("CALL", call)],
                )

        with patch.object(app, "ORDER_AUTOMATION_AVAILABLE", True):
            with app.connect_db(self.db_path) as db:
                app.update_strategy_settings(
                    db, {"make_entry_enabled": True, "gap_regeneration_enabled": True}
                )
                db.execute(
                    "INSERT INTO trade_sessions (session_date, data_as_of, created_at, status) "
                    "VALUES ('2026-12-01', '2026-11-30', '2026-11-30T16:00:00', 'complete')"
                )
            api = MagicMock(client_id="1000")
            api.post.side_effect = [
                {"orderId": "call-order", "orderStatus": "PENDING"},
                {"orderId": "put-gap-order", "orderStatus": "PENDING"},
            ]
            app.HOLDINGS_LOT_SIZES.update({"call-normal": 65, "put-gap": 65, "put-normal": 65})
            with patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "t"}), \
                    patch.object(app, "DhanApi", return_value=api), \
                    patch.object(app, "_holdings_session_records", side_effect=records), \
                    patch.object(app, "_calendar_status", return_value={"is_trading_day": True}), \
                    patch.object(
                        app, "_holdings_live_prices",
                        return_value={"call-normal": 150.0, "put-gap": 150.0, "put-normal": 150.0},
                    ):
                set_statuses("pending", "not_triggered")
                app._dhan_orders_tick(self.db_path, now)
                api.post.assert_not_called()  # waits for a final gap check

                set_statuses("triggered", "not_triggered")
                app._dhan_orders_tick(self.db_path, now)
                app._dhan_orders_tick(self.db_path, now)  # nothing is repeated

        self.assertEqual(api.post.call_count, 2)
        sent = {call.args[1]["securityId"]: call.args[1] for call in api.post.call_args_list}
        self.assertEqual(set(sent), {"call-normal", "put-gap"})
        self.assertEqual(
            (sent["put-gap"]["price"], sent["put-gap"]["targetPrice"], sent["put-gap"]["stopLossPrice"]),
            (202.5, 50.6, 354.4),
        )
        self.assertEqual(sent["put-gap"]["correlationId"], "kt-gap-2026-12-01-PUT")
        with app.connect_db(self.db_path) as db:
            actions = {
                (call["option_type"], call["action"])
                for call in app._dhan_calls_payload(db)["calls"]
            }
            orders = {
                row["option_type"]: row["order_id"]
                for row in db.execute("SELECT option_type, order_id FROM dhan_orders")
            }
        self.assertEqual(actions, {("CALL", "entry"), ("PUT", "gap_entry")})
        self.assertEqual(orders, {"CALL": "call-order", "PUT": "put-gap-order"})

    def test_failed_entry_call_is_logged_and_not_retried(self) -> None:
        now = datetime(2026, 11, 27, 9, 45, tzinfo=app.IST)
        record = {
            "session_date": "2026-11-27", "option_type": "CALL", "expiry": "2026-12-01",
            "strike": 26000, "security_id": "888", "entry": 100, "target": 25,
            "stop": 175, "main_stop": 175, "trailing_stop": None,
        }
        api = MagicMock(client_id="1000")
        api.post.side_effect = app.DhanApiError("DH-905: Invalid IP")
        self.assertFalse(app._send_dhan_order_call(
            self.db_path, api, call_key="entry:2026-11-27:CALL", action="entry", record=record,
            method="POST", endpoint="/super/orders", payload={}, current=now,
        ))
        with app.connect_db(self.db_path) as db:
            call = app._dhan_calls_payload(db)["calls"][0]
            self.assertEqual(app._dhan_call_counts(db, "entry:2026-11-27:CALL"), (0, 1))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dhan_orders").fetchone()[0], 0)
        self.assertEqual(call["status"], "failed")
        self.assertIn("Invalid IP", call["message"])

    def test_gap_actions_modify_the_stop_and_target_legs_of_the_entry_order(self) -> None:
        now = datetime(2026, 11, 27, 9, 45, tzinfo=app.IST)
        base = {
            "session_date": "2026-11-26", "expiry": "2026-12-01", "strike": 25000,
            "stop_adjustments": [], "market_exit": False, "exit_time": None, "exit_price": None,
        }
        stop_row = {
            **base, "option_type": "PUT", "security_id": "1", "outcome": "open",
            "stop_adjustments": [{"date": "2026-11-27", "stop": 495.0}],
        }
        exit_row = {
            **base, "option_type": "CALL", "security_id": "2", "outcome": "target",
            "market_exit": True, "exit_time": "2026-11-27T09:15:00+05:30", "exit_price": 40.0,
        }
        with app.connect_db(self.db_path) as db:
            db.executemany(
                "INSERT INTO dhan_orders VALUES ('2026-11-26', ?, ?, ?, '2026-11-26T09:45:00')",
                [("PUT", "1", "900"), ("CALL", "2", "901")],
            )
        api = MagicMock(client_id="1000")
        api.put.return_value = {"orderId": "900", "orderStatus": "PENDING"}
        with patch.object(app, "_market_holdings_payload", return_value={"holdings": [stop_row, exit_row]}):
            app._apply_holding_gap_actions(self.db_path, api, now)
            app._apply_holding_gap_actions(self.db_path, api, now)  # already done: no repeat
        self.assertEqual(api.put.call_count, 2)
        (stop_path, stop_payload), (target_path, target_payload) = [c.args for c in api.put.call_args_list]
        self.assertEqual(stop_path, "/super/orders/900")
        self.assertEqual((stop_payload["legName"], stop_payload["stopLossPrice"]), ("STOP_LOSS_LEG", 495.0))
        self.assertEqual(target_path, "/super/orders/901")
        self.assertEqual((target_payload["legName"], target_payload["targetPrice"]), ("TARGET_LEG", 40.0))
        with app.connect_db(self.db_path) as db:
            actions = sorted(call["action"] for call in app._dhan_calls_payload(db)["calls"])
        self.assertEqual(actions, ["gap_stop", "gap_target"])

    def test_holdings_gap_stop_percent_is_a_fixed_calculation_rule(self) -> None:
        self.assertEqual(app.DEFAULT_SETTINGS["holdings_gap_stop_pct"], 10)
        with app.connect_db(self.db_path) as db:
            self.assertEqual(app._read_settings(db)["holdings_gap_stop_pct"], 10)
            self.assertNotIn("holdings_gap_stop_pct", app._read_strategy_settings(db))

    def test_market_holdings_payload_lists_open_and_closed_entries_and_charts(self) -> None:
        today = date(2026, 11, 26)
        previous = date(2026, 11, 25)
        older = date(2026, 11, 24)
        records = [
            {
                "session_date": session_day.isoformat(), "option_type": side, "expiry": "2026-12-01",
                "strike": 25000, "security_id": "1" if side == "PUT" else "2",
                "entry": 200, "target": 100, "stop": 300, "main_stop": 300, "trailing_stop": None,
            }
            for session_day in (older, previous, today) for side in ("PUT", "CALL")
        ]
        records.pop(1)  # no CALL setup on the oldest session

        def candle(stamp: str, open_: float, high: float, low: float, close: float) -> dict:
            time_ = f"{stamp}+05:30"
            return {
                "time": time_, "timestamp": int(datetime.fromisoformat(time_).timestamp()),
                "open": open_, "high": high, "low": low, "close": close,
            }

        def candles(security_id: str, day: date) -> list[dict]:
            if security_id == "1":  # PUT: closed on the oldest day, entered yesterday, target today
                return {
                    older: [candle("2026-11-24T09:31:00", 200, 205, 95, 100)],
                    previous: [candle("2026-11-25T09:31:00", 195, 205, 190, 200)],
                    today: [candle("2026-11-26T09:31:00", 200, 205, 95, 100)],
                }[day]
            return {  # CALL: never reaches the entry yesterday, enters today and stays open
                older: [], previous: [candle("2026-11-25T09:31:00", 150, 160, 140, 150)],
                today: [candle("2026-11-26T09:31:00", 190, 210, 185, 205)],
            }[day]

        def fake_candles(api, path, security_id, start, end, today_, current):
            return {day: candles(security_id, day) for day in (older, previous, today)}

        chain = {"25000.000000": {"pe": {"last_price": 90}, "ce": {"last_price": 215}}}
        now = datetime(2026, 11, 26, 11, 0, tzinfo=app.IST)
        with patch.object(app, "_holdings_session_records", return_value=records), \
                patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "t"}), \
                patch.object(app, "DhanApi"), \
                patch.object(app, "_dhan_instrument_lot_sizes", return_value={"1": 25, "2": 25}), \
                patch.object(app, "_option_chain", return_value=chain), \
                patch.object(app, "_holdings_candles", side_effect=fake_candles):
            app.HOLDINGS_LOT_SIZES.clear()
            result = app._market_holdings_payload(self.db_path, 30, now)
            selected = app._market_holdings_chart_payload(self.db_path, "2026-11-25", now)

        by_key = {(row["session_date"], row["option_type"]): row for row in result["holdings"]}
        self.assertEqual(len(result["holdings"]), 3)  # the entry closed on the oldest day is left out
        self.assertNotIn(("2026-11-24", "PUT"), by_key)
        self.assertEqual(by_key[("2026-11-25", "PUT")]["outcome"], "target")
        self.assertEqual(by_key[("2026-11-25", "PUT")]["exit_time"], "2026-11-26T09:31:00+05:30")
        self.assertEqual(by_key[("2026-11-25", "PUT")]["pnl"], 2500)
        call = by_key[("2026-11-26", "CALL")]
        self.assertEqual((call["outcome"], call["last_price"], call["pnl_points"]), ("open", 215, -15))
        self.assertEqual(result["holdings"][0]["outcome"], "open")
        self.assertEqual(result["summary"]["taken_today"], 2)
        self.assertEqual(result["chart_date"], "2026-11-26")
        self.assertEqual(result["charts"]["CALL"]["status"], "open")
        self.assertEqual(result["charts"]["CALL"]["candles"][-1]["close"], 215)
        self.assertEqual(result["charts"]["PUT"]["status"], "target")
        self.assertEqual(len(result["charts"]["PUT"]["entries"]), 1)
        json.dumps(result, allow_nan=False)

        with app.connect_db(self.db_path) as db:
            saved = {
                (row["session_date"], row["option_type"]): row["outcome"]
                for row in db.execute("SELECT session_date, option_type, outcome FROM market_entries")
            }
            report = app._market_report_payload(db, "2026-11-25", "2026-11-26")
        self.assertEqual(saved, {
            ("2026-11-24", "PUT"): "target", ("2026-11-25", "PUT"): "target",
            ("2026-11-26", "PUT"): "target", ("2026-11-26", "CALL"): "open",
        })
        self.assertEqual(report["summary"]["entries"], 3)
        self.assertEqual((report["summary"]["open"], report["summary"]["targets"]), (1, 2))
        self.assertEqual(report["summary"]["win_rate"], 100.0)
        self.assertEqual(report["entries"][0]["outcome"], "open")
        self.assertEqual([day["session_date"] for day in report["daily"]], ["2026-11-26", "2026-11-25"])

        # A closed entry is final; an open one keeps following the market.
        later = datetime(2026, 11, 26, 15, 0, tzinfo=app.IST)
        rows = [
            {**row, "outcome": "stop_loss", "pnl": -1.0}
            for row in result["holdings"]
            if row["option_type"] == "CALL" or row["session_date"] == "2026-11-25"
        ]
        app._persist_market_entries(self.db_path, rows, later)
        with app.connect_db(self.db_path) as db:
            final = {
                (row["session_date"], row["option_type"]): row["outcome"]
                for row in db.execute("SELECT session_date, option_type, outcome FROM market_entries")
            }
        self.assertEqual(final[("2026-11-26", "CALL")], "stop_loss")
        self.assertEqual(final[("2026-11-25", "PUT")], "target")

        put = selected["charts"]["PUT"]
        self.assertEqual(selected["chart_date"], "2026-11-25")
        self.assertEqual(put["status"], "target")
        self.assertEqual(sorted({item["time"][:10] for item in put["candles"]}), ["2026-11-25", "2026-11-26"])
        self.assertEqual(put["entries"][0]["exit_time"], "2026-11-26T09:31:00+05:30")
        self.assertEqual(selected["charts"]["CALL"]["status"], "not_entered")

    def test_session_scheduler_catches_up_and_auto_saves_only_when_enabled(self) -> None:
        creds = {"access_token": "t"}
        # Thursday 11:00, well after yesterday's cutoff and before today's: the app was off.
        current = datetime(2026, 11, 26, 11, 0, tzinfo=app.IST)

        def run(created: list, saved: list, **settings) -> None:
            with app.connect_db(self.db_path) as db:
                app.update_strategy_settings(db, settings)

            def fake_create(path, now=None, trigger=None):
                created.append((now, trigger))
                app.SESSION_PREVIEWS[app._session_state_key(path, "2026-11-26")] = {"session_date": "2026-11-26"}
                return {"session_date": "2026-11-26", "data_as_of": "2026-11-25"}

            def fake_save(path, session_date=None, trigger=None):
                saved.append(session_date)
                return {"session_date": session_date}

            app.SESSION_LAST_ATTEMPT.clear()
            with patch.object(app, "_ensure_dhan_credentials", return_value=creds), \
                    patch.object(app, "_dhan_token_is_valid", return_value=True), \
                    patch.object(app, "create_next_trade_session", side_effect=fake_create), \
                    patch.object(app, "save_next_trade_session", side_effect=fake_save):
                app._session_scheduler_tick(self.db_path, current)
            app.SESSION_PREVIEWS.clear()

        created, saved = [], []
        run(created, saved, auto_save_session=False)  # defaults: generate on, save off
        self.assertEqual((len(created), saved), (1, []))

        created, saved = [], []
        run(created, saved, auto_save_session=True)
        self.assertEqual((len(created), saved), (1, ["2026-11-26"]))

        created, saved = [], []
        run(created, saved, auto_generate_session=False)
        self.assertEqual((created, saved), ([], []))
        with app.connect_db(self.db_path) as db:
            with self.assertRaises(app.RequestError):
                app.update_strategy_settings(db, {"auto_save_session": "yes"})

    def test_market_entries_tick_settles_once_a_day_outside_market_hours(self) -> None:
        evening = datetime(2026, 11, 26, 18, 0, tzinfo=app.IST)
        app.MARKET_ENTRIES_FINALISED.clear()
        with patch.object(app, "_market_holdings_payload") as payload:
            app._market_entries_tick(self.db_path, evening)
            app._market_entries_tick(self.db_path, evening + timedelta(minutes=5))
            self.assertEqual(payload.call_count, 1)
            self.assertFalse(payload.call_args.kwargs["live_quotes"])
            app._market_entries_tick(self.db_path, evening + timedelta(days=1))
            self.assertEqual(payload.call_count, 2)
            with app.connect_db(self.db_path) as db:
                db.execute("INSERT OR REPLACE INTO holidays (holiday_date, description) VALUES ('2026-11-26', 'x')")
            app._market_entries_tick(self.db_path, datetime(2026, 11, 26, 10, 0, tzinfo=app.IST))
            self.assertEqual(payload.call_count, 2)  # holiday: no in-hours run
            app._market_entries_tick(self.db_path, datetime(2026, 11, 25, 10, 0, tzinfo=app.IST))
            self.assertEqual(payload.call_count, 3)  # trading day, in hours: every minute

    def test_market_report_exports_valid_excel_and_pdf_files(self) -> None:
        rows = [
            ("2026-11-26", "PUT", "target", "2026-11-26T09:41:00+05:30", "2026-11-26T13:10:00+05:30", 70.0, 70.0, 4550.0),
            ("2026-11-26", "CALL", "stop_loss", "2026-11-26T10:05:00+05:30", "2026-11-26T11:00:00+05:30", 210.0, -70.0, -4550.0),
            ("2026-11-27", "PUT", "open", "2026-11-27T09:41:00+05:30", None, None, 12.5, 812.5),
        ]
        now = datetime(2026, 11, 27, 11, 0, tzinfo=app.IST)
        app._persist_market_entries(self.db_path, [
            {
                "session_date": day, "option_type": side, "expiry": "2026-12-01", "strike": 25000,
                "security_id": "1", "lot_size": 65, "entry": 140, "target": 70, "stop": 210,
                "main_stop": 210, "trailing_stop": None, "entry_time": entered, "entry_price": 140.0,
                "outcome": outcome, "exit_time": exited, "exit_price": exit_price, "last_price": 127.5,
                "pnl_points": points, "pnl": pnl,
            }
            for day, side, outcome, entered, exited, exit_price, points, pnl in rows
        ], now)
        with app.connect_db(self.db_path) as db:
            everything = app._report_export_data(db, None, None)
            stopped = app._report_export_data(db, "2026-11-26", "2026-11-27", "stop_loss")
            with self.assertRaises(app.RequestError):
                app._report_export_data(db, None, None, "bogus")
        self.assertEqual(everything["summary"]["total_pnl"], 812.5)
        self.assertEqual((stopped["summary"]["entries"], stopped["summary"]["total_pnl"]), (1, -4550.0))

        import zipfile
        from xml.etree import ElementTree

        workbook = app._build_xlsx(everything)
        with zipfile.ZipFile(io.BytesIO(workbook)) as archive:
            self.assertIsNone(archive.testzip())
            for name in archive.namelist():
                if name.endswith((".xml", ".rels")):
                    ElementTree.fromstring(archive.read(name))  # every part is well-formed XML
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("SUM(P2:P4)", sheet)
        self.assertIn("Stop loss", sheet)
        self.assertEqual(sheet.count("<row "), 5)  # header + 3 entries + total

        document = app._build_pdf(everything)
        self.assertTrue(document.startswith(b"%PDF-1.4"))
        self.assertTrue(document.rstrip().endswith(b"%%EOF"))
        startxref = int(document.rsplit(b"startxref\n", 1)[1].split()[0])
        self.assertEqual(document[startxref:startxref + 4], b"xref")
        with app.connect_db(self.db_path) as db:
            db.execute("DELETE FROM market_entries")
            self.assertTrue(app._build_pdf(app._report_export_data(db, None, None)).startswith(b"%PDF"))
            self.assertTrue(app._build_xlsx(app._report_export_data(db, None, None)).startswith(b"PK"))

    def test_tray_menu_reflects_settings_and_actions_change_them(self) -> None:
        controller = app._TrayController("http://127.0.0.1:1/", shutdown=MagicMock(), path=self.db_path)
        with patch.object(app, "_autostart_command", return_value=None):
            menu = {item["key"]: item for item in controller.menu() if "key" in item}
        self.assertNotIn("data_folder", menu)
        self.assertEqual(menu["exit"]["label"], "Quit and Exit")
        self.assertTrue(menu["alerts"]["checked"] and menu["auto_generate"]["checked"])
        self.assertFalse(menu["auto_save"]["checked"])
        self.assertFalse(menu["autostart"]["enabled"])  # not an installed build
        self.assertIn("Open entries: 0", menu["status1"]["label"])

        controller.invoke("alerts")
        controller.invoke("auto_save")
        controller.invoke("auto_generate")  # turning generation off also turns auto save off
        with app.connect_db(self.db_path) as db:
            self.assertFalse(app._read_integration_settings(db)["desktop_alerts"])
            strategy = app._read_strategy_settings(db)
        self.assertEqual((strategy["auto_generate_session"], strategy["auto_save_session"]), (False, False))
        with patch.object(app, "_autostart_command", return_value=None):
            off = {item["key"]: item for item in controller.menu() if "key" in item}
        self.assertFalse(off["auto_save"]["enabled"])

        with patch.object(app.webbrowser, "open") as opened:
            controller.invoke("report")
        opened.assert_called_once_with("http://127.0.0.1:1/#report")
        controller.invoke("exit")
        controller.shutdown.assert_called_once_with()

    def test_backtest_summary_counts_every_entry(self) -> None:
        def entry(pnl: float) -> dict:
            return {"pnl": pnl, "pnl_points": pnl / 10}

        trades = [
            {"session_date": "2026-11-18", "option_type": "PUT", "status": "closed",
             "entry_count": 2, "entries": [entry(750), entry(-250)]},
            {"session_date": "2026-11-19", "option_type": "CALL", "status": "closed",
             "entry_count": 1, "entries": [entry(-500)]},
            {"session_date": "2026-11-19", "option_type": "PUT", "status": "not_entered",
             "entry_count": 0, "entries": []},
        ]
        result = app._summarize_backtest(trades)

        self.assertEqual(result["summary"]["entries"], 3)
        self.assertEqual(result["summary"]["reentries"], 1)
        self.assertEqual(result["summary"]["gross_pnl"], 0)
        self.assertEqual((result["summary"]["wins"], result["summary"]["losses"]), (1, 2))
        self.assertEqual(result["summary"]["not_entered"], 1)
        self.assertEqual(result["equity_curve"][-1]["equity"], 0)

    def test_sessions_cannot_be_created_on_holidays_or_weekends(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO holidays (holiday_date, description) VALUES ('2026-11-24', 'Guru Nanak Jayanti')"
            )
            with self.assertRaisesRegex(app.RequestError, "holiday \\(Guru Nanak Jayanti\\)"):
                app._require_trading_day(db, date(2026, 11, 24))
            with self.assertRaisesRegex(app.RequestError, "Weekend"):
                app._require_trading_day(db, date(2026, 11, 21))
            app._require_trading_day(db, date(2026, 11, 25))
        with self.assertRaisesRegex(app.RequestError, "holiday"):
            app.save_next_trade_session(self.db_path, session_date="2026-11-24")
        with self.assertRaisesRegex(app.RequestError, "holiday"):
            app._start_live_test(
                self.db_path, now=datetime(2026, 11, 24, 10, 0, tzinfo=app.IST)
            )

    def test_live_alerts_are_announced_once_and_stale_events_stay_silent(self) -> None:
        leg = {
            "option_type": "PUT", "expiry": "2026-12-01", "strike": 26000,
            "target": 52.47, "stop": 367.29,
            "entries": [
                {"sequence": 1, "status": "closed", "entry_time": "2026-11-26T09:20:00+05:30",
                 "entry_price": 209.88, "exit_time": "2026-11-26T09:40:00+05:30",
                 "exit_price": 52.47, "exit_reason": "Target", "pnl_points": 157.41,
                 "pnl": 10231.65, "lot_size": 65},
                {"sequence": 2, "status": "open", "entry_time": "2026-11-26T13:48:00+05:30",
                 "entry_price": 209.88, "exit_time": None, "exit_price": None,
                 "exit_reason": "", "pnl_points": 0, "pnl": 0, "lot_size": 65},
            ],
        }
        now = datetime(2026, 11, 26, 13, 50, tzinfo=app.IST)
        sent: list[dict] = []
        with patch.object(app, "_dispatch_toasts", lambda path, alerts: sent.extend(alerts)):
            app._record_live_alerts(self.db_path, "2026-11-26", [leg], now)
            app._record_live_alerts(self.db_path, "2026-11-26", [leg], now)

        self.assertEqual([item["kind"] for item in sent], ["entry"])
        self.assertIn("re-entry #2", sent[0]["title"])
        self.assertIn("NIFTY 2-Day Premium SELL", sent[0]["title"])
        with app.connect_db(self.db_path) as db:
            kinds = [row["kind"] for row in db.execute("SELECT kind FROM alerts ORDER BY event_time")]
        self.assertEqual(kinds, ["entry", "target", "entry"])

    def test_alerts_can_be_cleared_one_by_one_or_all_without_renotifying(self) -> None:
        leg = {
            "option_type": "PUT", "expiry": "2026-12-01", "strike": 26000,
            "target": 52.47, "stop": 367.29,
            "entries": [
                {"sequence": 1, "status": "closed", "entry_time": "2026-11-26T13:41:00+05:30",
                 "entry_price": 209.88, "exit_time": "2026-11-26T13:45:00+05:30",
                 "exit_price": 52.47, "exit_reason": "Target", "pnl_points": 157.41,
                 "pnl": 10231.65, "lot_size": 65},
            ],
        }
        now = datetime(2026, 11, 26, 13, 46, tzinfo=app.IST)
        sent: list[dict] = []
        with (
            patch.object(app, "_dispatch_toasts", lambda path, alerts: sent.extend(alerts)),
            patch.object(app, "_remove_windows_toasts"),
        ):
            app._record_live_alerts(self.db_path, "2026-11-26", [leg], now)
            with app.connect_db(self.db_path) as db:
                alerts = app._recent_alerts(db)
            self.assertEqual(len(alerts), 2)
            self.assertEqual(app.dismiss_alerts(self.db_path, alerts[0]["alert_id"]), {"cleared": 1})
            with app.connect_db(self.db_path) as db:
                self.assertEqual(len(app._recent_alerts(db)), 1)
            app._record_live_alerts(self.db_path, "2026-11-26", [leg], now)
            self.assertEqual(len(sent), 2)  # nothing is announced again
            self.assertEqual(app.dismiss_alerts(self.db_path), {"cleared": 1})
            with app.connect_db(self.db_path) as db:
                self.assertEqual(app._recent_alerts(db), [])
            with self.assertRaisesRegex(app.RequestError, "already cleared"):
                app.dismiss_alerts(self.db_path, alerts[0]["alert_id"])

    def test_desktop_alerts_can_be_turned_off(self) -> None:
        leg = {
            "option_type": "CALL", "expiry": "2026-12-01", "strike": 25400,
            "target": 50.85, "stop": 355.95,
            "entries": [
                {"sequence": 1, "status": "open", "entry_time": "2026-11-26T13:49:00+05:30",
                 "entry_price": 203.4, "exit_time": None, "exit_price": None,
                 "exit_reason": "", "pnl_points": 0, "pnl": 0, "lot_size": 65},
            ],
        }
        with app.connect_db(self.db_path) as db:
            app.update_integration_settings(db, {"desktop_alerts": False})
        sent: list[dict] = []
        with patch.object(app, "_dispatch_toasts", lambda path, alerts: sent.extend(alerts)):
            app._record_live_alerts(
                self.db_path, "2026-11-26", [leg],
                datetime(2026, 11, 26, 13, 50, tzinfo=app.IST),
            )
        self.assertEqual(sent, [])

    def test_live_monitor_starts_todays_test_once_and_then_refreshes_it(self) -> None:
        now = datetime(2026, 11, 26, 10, 0, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-26', '2026-11-25', '2026-11-25T16:00:00+05:30',
                        'complete', '[]')
                """
            )
            app._ensure_gap_scenario_rows(db, "2026-11-26", now)
            db.execute(
                """
                UPDATE session_gap_scenarios SET status = 'not_triggered'
                WHERE session_date = '2026-11-26'
                """
            )
        with patch.object(app, "_start_live_test") as start, patch.object(app, "_refresh_live_test") as refresh:
            app._live_monitor_tick(self.db_path, now)
            start.assert_called_once()
            self.assertFalse(start.call_args.kwargs["create_missing"])
            with app.connect_db(self.db_path) as db:
                db.execute(
                    """
                    INSERT INTO live_tests (test_id, session_date, status, created_at, updated_at, legs_json)
                    VALUES (1, '2026-11-26', 'running', 'x', 'x', '[]')
                    """
                )
            app._live_monitor_tick(self.db_path, now)
            refresh.assert_called_once()
            with app.connect_db(self.db_path) as db:
                db.execute("UPDATE live_tests SET status = 'stopped' WHERE test_id = 1")
            start.reset_mock()
            app._live_monitor_tick(self.db_path, now)
            start.assert_not_called()

    def test_live_monitor_waits_for_both_gap_scenarios(self) -> None:
        now = datetime(2026, 11, 26, 10, 0, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-26', '2026-11-25', '2026-11-25T16:00:00+05:30',
                        'complete', '[]')
                """
            )
            app._ensure_gap_scenario_rows(db, "2026-11-26", now)

        with patch.object(app, "_start_live_test") as start:
            app._live_monitor_tick(self.db_path, now)
            start.assert_not_called()
            with app.connect_db(self.db_path) as db:
                db.execute(
                    """
                    UPDATE session_gap_scenarios SET status = 'not_triggered'
                    WHERE session_date = '2026-11-26'
                    """
                )
            app._live_monitor_tick(self.db_path, now)
            start.assert_called_once()

    def test_first_15m_extremes_and_floored_gap_trigger(self) -> None:
        candles = [
            {
                "time": datetime(2026, 11, 18, 9, minute, tzinfo=app.IST).isoformat(),
                "high": high,
                "low": low,
            }
            for minute, high, low in (
                (14, 999, 1),
                (15, 110, 96),
                (29, 120, 97),
                (30, 999, 1),
            )
        ]

        self.assertEqual(
            app._first_15m_extremes(candles),
            {"high": 120, "low": 96, "candles": 2},
        )
        self.assertTrue(app._gap_window_is_complete(candles))
        self.assertEqual(app._gap_trigger(216.95, 216), (216, False))
        self.assertEqual(app._gap_trigger(216.95, 215.99), (216, True))
        self.assertEqual(app._gap_trigger(197.15, 196.99), (197, True))

    def test_gap_setup_uses_first_15m_levels_oi_and_earliest_expiry(self) -> None:
        settings = {
            "strike_step": 50,
            "premium_pct": 0.85,
            "min_open_interest": 32000,
            "entry_discount_pct": 10,
            "target_pct": 75,
            "main_stop_pct": 75,
            "trailing_stop_pct": 10,
        }
        reference = {"put_base": 25550, "call_base": 25100}
        quotes = [
            {
                "expiry": "2026-12-08",
                "strike": 25550,
                "security_id": "first-expiry",
                "open_interest": 50000,
                "low_15m": 241.05,
                "high_15m": 423.95,
                "high_2d": 530.25,
            },
            {
                "expiry": "2026-12-08",
                "strike": 25500,
                "security_id": "below-oi",
                "open_interest": 31999,
                "low_15m": 241,
                "high_15m": 500,
            },
            {
                "expiry": "2026-12-15",
                "strike": 25550,
                "security_id": "later-expiry",
                "open_interest": 50000,
                "low_15m": 218,
                "high_15m": 500,
            },
        ]

        recommendation, _ = app._calculate_gap_setup(
            "PUT",
            reference,
            ["2026-12-08", "2026-12-15"],
            quotes,
            settings,
        )

        self.assertEqual(recommendation["security_id"], "first-expiry")
        self.assertAlmostEqual(recommendation["levels"]["entry"], 216.945)
        self.assertAlmostEqual(recommendation["levels"]["target"], 54.23625)
        self.assertAlmostEqual(recommendation["levels"]["main_stop"], 379.65375)
        self.assertAlmostEqual(recommendation["two_day_high"], 530.25)
        self.assertAlmostEqual(recommendation["levels"]["trailing_stop"], 583.275)
        self.assertAlmostEqual(recommendation["levels"]["stop_loss"], 379.65375)
        no_match, _ = app._calculate_gap_setup(
            "PUT",
            reference,
            ["2026-12-08"],
            [{**quotes[0], "low_15m": 217.175}],
            settings,
        )
        self.assertIsNone(no_match)

    def test_gap_tsl_uses_selected_contract_high_and_repairs_saved_levels(self) -> None:
        selected = {
            "expiry": "2026-12-08", "option_type": "CALL", "strike": 25650,
            "security_id": "42747", "high_15m": 261.35, "low_15m": 225,
            "two_day_high": 261.35,
            "levels": {"entry": 202.5, "target": 50.625, "main_stop": 354.375,
                       "trailing_stop": 287.485, "stop_loss": 287.485},
        }
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO trade_sessions VALUES "
                "('2026-12-02', '2026-12-01', 'x', 'complete', '', '[]')"
            )
            for strike, security_id, high in ((25650, "42747", 530.25), (25750, "original", 900)):
                db.execute(
                    "INSERT INTO session_option_quotes "
                    "(session_date, expiry, option_type, strike, security_id, high_2d, updated_at) "
                    "VALUES ('2026-12-02', '2026-12-08', 'CALL', ?, ?, ?, 'x')",
                    (strike, security_id, high),
                )
            db.execute(
                "INSERT INTO session_gap_scenarios VALUES "
                "('2026-12-02', 'CALL', 'triggered', ?, '', 'x')",
                (json.dumps({"recommendation": selected}),),
            )
            db.execute(
                "INSERT INTO session_gap_scenarios VALUES "
                "('2026-12-02', 'PUT', 'triggered', ?, '', 'x')",
                (json.dumps({"recommendation": {**selected, "option_type": "PUT"}}),),
            )
            db.execute(
                """INSERT INTO market_entries
                (session_date, option_type, expiry, strike, security_id, lot_size, entry_level,
                 target, stop, entry_time, entry_price, outcome, pnl_points, pnl, created_at, updated_at)
                VALUES ('2026-12-02', 'CALL', '2026-12-08', 25650, '42747', 65, 202.5,
                        50.625, 287.485, '2026-12-02T10:09:00+05:30', 202.5,
                        'stop_loss', -85, -5524, 'x', 'x')"""
            )
            db.execute(
                "INSERT INTO market_entry_tsl_history VALUES "
                "('2026-12-02', 'CALL', '2026-12-02', 287.485, 287.485, 'x')"
            )
            app._repair_gap_two_day_stops(db)
            repaired = app._read_gap_scenarios(db, "2026-12-02")["CALL"]["recommendation"]
            missing = app._read_gap_scenarios(db, "2026-12-02")["PUT"]
            self.assertEqual(missing["status"], "pending")
            self.assertIn("two-day high data", missing["error_message"])
            self.assertEqual(repaired["security_id"], "42747")
            self.assertEqual(repaired["two_day_high"], 530.25)
            self.assertEqual(repaired["high_15m"], 261.35)
            self.assertAlmostEqual(repaired["levels"]["trailing_stop"], 583.275)
            self.assertEqual(repaired["levels"]["stop_loss"], 354.375)
            self.assertEqual(repaired["levels"]["entry"], 202.5)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM market_entries").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM market_entry_tsl_history").fetchone()[0], 0)
            app._repair_gap_two_day_stops(db)
            self.assertEqual(
                repaired, app._read_gap_scenarios(db, "2026-12-02")["CALL"]["recommendation"]
            )
        api = MagicMock()
        app._complete_gap_tsl(
            self.db_path, api, date(2026, 12, 2), selected, app.DEFAULT_SETTINGS
        )
        api.post.assert_not_called()
        self.assertAlmostEqual(selected["levels"]["trailing_stop"], 583.275)
        days = {
            date(2026, 12, 2): [
                {"time": "2026-12-02T10:09:00+05:30", "open": 200, "high": 203,
                 "low": 199, "close": 201},
            ],
            date(2026, 12, 3): [
                {"time": "2026-12-03T09:15:00+05:30", "open": 255.6, "high": 295.6,
                 "low": 250, "close": 280},
                {"time": "2026-12-03T09:30:00+05:30", "open": 280, "high": 283.4,
                 "low": 190, "close": 193.3},
            ],
        }
        holding = app._simulate_first_entry_holding(
            days, date(2026, 12, 2), entry=202.5, target=50.625,
            stop=repaired["levels"]["stop_loss"], lot_size=65,
        )
        self.assertEqual(holding["outcome"], "open")
        self.assertEqual(holding["active_stop"], 354.375)
        self.assertEqual(holding["stop_adjustments"], [])

    def test_gap_tsl_fetches_missing_selected_contract_high_without_future_candles(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO trade_sessions VALUES "
                "('2026-12-02', '2026-12-01', 'x', 'complete', '', '[]')"
            )
        for side in ("PUT", "CALL"):
            with self.subTest(side=side):
                selected = {
                    "expiry": "2026-12-08", "option_type": side, "strike": 25650,
                    "security_id": "new-strike",
                    "levels": {"main_stop": 354.375},
                }
                with patch.object(app, "_dhan_daily_candles", return_value={
                    date(2026, 11, 30): {"high": 530.05},
                }) as daily, patch.object(app, "_dhan_intraday_daily_candles", return_value={
                    date(2026, 12, 1): {"high": 530.25},
                }) as intraday, patch.object(app.time, "sleep"):
                    app._complete_gap_tsl(
                        self.db_path, MagicMock(), date(2026, 12, 2), selected, app.DEFAULT_SETTINGS
                    )
                self.assertEqual(daily.call_args.kwargs["security_id"], "new-strike")
                self.assertEqual(daily.call_args.kwargs["end"], date(2026, 12, 1))
                self.assertEqual(intraday.call_args.kwargs["session_date"], date(2026, 12, 1))
                self.assertEqual(selected["two_day_high"], 530.25)
                self.assertAlmostEqual(selected["levels"]["trailing_stop"], 583.275)
                selected.pop("tsl_basis")
                with patch.object(app, "_dhan_daily_candles", return_value={}), \
                        patch.object(app, "_dhan_intraday_daily_candles", return_value={}), \
                        patch.object(app.time, "sleep"):
                    with self.assertRaisesRegex(app.DhanApiError, "missing two-day high"):
                        app._complete_gap_tsl(
                            self.db_path, MagicMock(), date(2026, 12, 2), selected,
                            app.DEFAULT_SETTINGS,
                        )

    def test_gap_generated_records_cannot_enter_before_the_gap_window_closes(self) -> None:
        dashboard = {
            "gap_scenarios": {
                "PUT": {"status": "triggered"},
                "CALL": {"status": "not_triggered"},
            }
        }
        early = datetime_time(9, 15)

        self.assertTrue(app._is_gap_generated(dashboard, "PUT"))
        self.assertFalse(app._is_gap_generated(dashboard, "CALL"))
        self.assertEqual(
            app._record_entry_start({"gap_generated": True}, early),
            datetime_time(9, 30),
        )
        self.assertEqual(
            app._record_entry_start({"gap_generated": True}, datetime_time(9, 45)),
            datetime_time(9, 45),
        )
        self.assertEqual(app._record_entry_start({}, early), early)

        candles = [
            {
                "time": datetime(2026, 12, 1, 9, minute, tzinfo=app.IST).isoformat(),
                "open": 199,
                "high": high,
                "low": 199,
                "close": 199,
            }
            for minute, high in ((20, 205), (31, 203))
        ]
        result = app._simulate_short_option_intraday(
            candles,
            entry=202.5,
            target=50.63,
            stop=354.38,
            lot_size=65,
            entry_start=app._record_entry_start({"gap_generated": True}, early),
        )

        self.assertEqual(result["entries"][0]["entry_time"], candles[1]["time"])

    def test_backtest_replays_gap_trigger_and_selects_only_triggered_side(self) -> None:
        session_day = date(2026, 11, 18)
        settings = {
            "underlying_security_id": 13,
            "buffer_pct": 0,
            "strike_step": 50,
            "premium_pct": 0.85,
            "min_open_interest": 32000,
            "entry_discount_pct": 10,
            "target_pct": 75,
            "main_stop_pct": 75,
            "trailing_stop_pct": 10,
        }

        def recommendation(
            side: str, security_id: str, strike: int, entry: float
        ) -> dict:
            main_stop = entry * 1.75
            trailing_stop = 500.0
            return {
                "option_type": side,
                "expiry": "2026-12-08",
                "strike": strike,
                "security_id": security_id,
                "levels": {
                    "entry": entry,
                    "target": entry * 0.25,
                    "main_stop": main_stop,
                    "trailing_stop": trailing_stop,
                    "stop_loss": min(main_stop, trailing_stop),
                },
            }

        normal_recommendations = {
            "PUT": recommendation("PUT", "normal-put", 25650, 216.95),
            "CALL": recommendation("CALL", "normal-call", 24950, 197.15),
        }
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-18', '2026-11-17', '2026-11-18T16:00:00+05:30',
                        'complete', '["2026-12-08"]')
                """
            )
            db.executemany(
                """
                INSERT INTO session_option_quotes
                    (session_date, expiry, option_type, strike, security_id,
                     last_price, high_2d, low_2d, open_interest, updated_at)
                VALUES ('2026-11-18', '2026-12-08', ?, ?, ?, 250, 400, 200,
                        50000, '2026-11-18T16:00:00+05:30')
                """,
                [
                    ("PUT", 25650, "normal-put"),
                    ("CALL", 24950, "normal-call"),
                    ("PUT", 25600, "gap-put"),
                ],
            )

        def fake_dashboard(db, selected_date):
            scenarios = app._read_gap_scenarios(db, selected_date.isoformat())
            source = {
                "recommendations": normal_recommendations,
                "gap_scenarios": scenarios,
            }
            return {
                **source,
                "active_recommendations": {
                    side: app._execution_recommendation(source, side)
                    for side in ("PUT", "CALL")
                },
                "expiries": ["2026-12-08"],
            }

        def candle(minute: int, high: float, low: float) -> dict:
            stamp = datetime(2026, 11, 18, 9, minute, tzinfo=app.IST)
            return {
                "time": stamp.isoformat(),
                "timestamp": int(stamp.timestamp()),
                "open": low,
                "high": high,
                "low": low,
                "close": low,
                "volume": 1,
            }

        bars_by_security = {
            "13": [candle(15, 25560, 24980), candle(29, 25500, 25000)],
            "normal-put": [candle(15, 242, 215.99), candle(29, 230, 216)],
            "normal-call": [candle(15, 220, 197), candle(29, 215, 198)],
            "gap-put": [candle(15, 423.95, 241.05), candle(29, 400, 242)],
        }

        def fake_intraday(
            _api, security_id, start, end, **kwargs
        ):
            self.assertEqual(start, session_day)
            self.assertEqual(end, session_day)
            self.assertEqual(kwargs["end_time"].time(), datetime_time(9, 30))
            return {session_day: bars_by_security[str(security_id)]}

        real_datetime = app.datetime

        class FixedAfterClose(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 18, 16, 0, tzinfo=app.IST)

        with (
            patch.object(app, "_read_settings", return_value=settings),
            patch.object(app, "_build_dashboard", side_effect=fake_dashboard),
            patch.object(app, "_dhan_intraday_bars", side_effect=fake_intraday),
            patch.object(app.time, "sleep"),
            patch.object(app, "datetime", FixedAfterClose),
        ):
            app._replay_backtest_gap_scenarios(
                self.db_path, MagicMock(), session_day, session_day
            )
            with app.connect_db(self.db_path) as db:
                scenarios = app._read_gap_scenarios(db, session_day.isoformat())
                records = app._prepare_backtest_records(
                    db, session_day, session_day
                )

        self.assertEqual(scenarios["PUT"]["status"], "triggered")
        self.assertEqual(
            scenarios["PUT"]["recommendation"]["security_id"], "gap-put"
        )
        self.assertEqual(scenarios["PUT"]["recommendation"]["two_day_high"], 400)
        self.assertAlmostEqual(
            scenarios["PUT"]["recommendation"]["levels"]["trailing_stop"], 440
        )
        self.assertEqual(scenarios["CALL"]["status"], "not_triggered")
        self.assertEqual(
            {record["option_type"]: record["security_id"] for record in records},
            {"PUT": "gap-put", "CALL": "normal-call"},
        )

    def test_dhan_intraday_option_bars_parse_one_minute_candles(self) -> None:
        api = MagicMock()
        timestamps = [
            int(datetime(2026, 11, 18, 9, minute, tzinfo=app.IST).timestamp())
            for minute in (15, 16)
        ]
        api.post.return_value = {
            "timestamp": timestamps,
            "open": [100, 105],
            "high": [110, 108],
            "low": [98, 102],
            "close": [105, 103],
            "volume": [20, 35],
        }

        candles = app._dhan_intraday_option_bars(
            api,
            "option-security-id",
            date(2026, 11, 18),
            date(2026, 11, 18),
        )

        self.assertEqual(len(candles[date(2026, 11, 18)]), 2)
        self.assertEqual(candles[date(2026, 11, 18)][0]["time"], "2026-11-18T09:15:00+05:30")
        self.assertEqual(candles[date(2026, 11, 18)][1]["volume"], 35)
        self.assertEqual(api.post.call_args.args[0], "/charts/intraday")
        self.assertEqual(api.post.call_args.args[1]["interval"], 1)
        # Dhan's fromDate is exclusive, so the request must start before 09:15.
        self.assertEqual(api.post.call_args.args[1]["fromDate"], "2026-11-18 00:00:00")
        self.assertEqual(api.post.call_args.args[1]["toDate"], "2026-11-19 00:00:00")

    def test_dhan_intraday_option_bars_exclude_out_of_session_candles(self) -> None:
        api = MagicMock()
        times = (9, 14), (9, 15), (15, 29), (15, 30)
        api.post.return_value = {
            "timestamp": [
                int(datetime(2026, 11, 18, hour, minute, tzinfo=app.IST).timestamp())
                for hour, minute in times
            ],
            "open": [100, 100, 100, 100],
            "high": [101, 101, 101, 101],
            "low": [99, 99, 99, 99],
            "close": [100, 100, 100, 100],
            "volume": [1, 1, 1, 1],
        }

        candles = app._dhan_intraday_option_bars(
            api,
            "option-security-id",
            date(2026, 11, 18),
            date(2026, 11, 18),
        )

        self.assertEqual(
            [item["time"] for item in candles[date(2026, 11, 18)]],
            ["2026-11-18T09:15:00+05:30", "2026-11-18T15:29:00+05:30"],
        )

    def test_expired_option_candles_are_assembled_from_rows_with_the_contract_strike(self) -> None:
        day = date(2026, 11, 26)
        stamps = [int(datetime(2026, 11, 26, 9, minute, tzinfo=app.IST).timestamp()) for minute in (15, 16)]
        # label -> strike at each of the two minutes; spot moving up shifts which ATM offset holds 26000
        strikes = {
            "ATM": [25800, 25850], "ATM+4": [26000, 26050], "ATM+3": [25950, 26000],
            "ATM-4": [25600, 25650],
        }

        def row(label: str) -> dict:
            base = 100.0 if label == "ATM+4" else 200.0
            return {"timestamp": stamps, "open": [base, base + 1], "high": [base + 5, base + 6],
                    "low": [base - 5, base - 4], "close": [base + 1, base + 2],
                    "volume": [3, 4], "strike": strikes.get(label, [0, 0])}

        api = MagicMock()
        api.post.side_effect = lambda path, payload: {
            "data": {"pe": row(payload["strike"])}
        }
        candles = app._dhan_expired_option_bars(
            api, underlying_id=13, session_day=day, expiry_code=1, strike=26000.0,
            option_type="PUT", strike_step=50,
        )

        self.assertEqual([c["time"][11:16] for c in candles], ["09:15", "09:16"])
        self.assertEqual(candles[0]["low"], 95.0)    # from ATM+4, where 26000 sat at 09:15
        self.assertEqual(candles[1]["low"], 196.0)   # from ATM+3, where 26000 sat at 09:16
        self.assertTrue(all(c["source"] == "expired_options" for c in candles))
        self.assertEqual(
            {call.args[1]["strike"] for call in api.post.call_args_list}, {"ATM", "ATM+3", "ATM+4"}
        )
        self.assertEqual(api.post.call_args_list[0].args[1]["expiryCode"], 1)
        self.assertEqual(api.post.call_args_list[0].args[1]["drvOptionType"], "PUT")

        api.post.side_effect = lambda path, payload: {"data": {"pe": None}}
        self.assertEqual(
            app._dhan_expired_option_bars(
                api, underlying_id=13, session_day=day, expiry_code=1, strike=26000.0,
                option_type="PUT", strike_step=50,
            ),
            [],
        )

    def test_expired_contract_recovery_checks_expiry_rank_against_cached_candles(self) -> None:
        day = date(2026, 11, 26)
        settings = {"underlying_security_id": 13, "strike_step": 50}
        contract = {"expiry": "2026-12-01", "strike": 26000, "option_type": "PUT"}
        expiries = ["2026-12-01", "2026-12-08"]

        def candle(minute: int, close: float) -> dict:
            stamp = datetime(2026, 11, 26, 9, minute, tzinfo=app.IST)
            return {"timestamp": int(stamp.timestamp()), "time": stamp.isoformat(timespec="seconds"),
                    "open": close, "high": close, "low": close, "close": close, "volume": 1}

        rolling = [candle(15, 300), candle(16, 290), candle(17, 280)]
        with patch.object(app, "_dhan_expired_option_bars", return_value=rolling) as fetch:
            self.assertEqual(
                app._recover_expired_option_candles(
                    self.db_path, MagicMock(), "47900", day, contract, expiries, settings
                ),
                rolling,
            )
            self.assertEqual(fetch.call_args.kwargs["expiry_code"], 1)
            # A later expiry is only trusted when cached candles confirm the rank.
            later = {**contract, "expiry": "2026-12-08"}
            fetch.reset_mock()
            self.assertEqual(
                app._recover_expired_option_candles(
                    self.db_path, MagicMock(), "47900", day, later, expiries, settings
                ),
                [],
            )
            fetch.assert_not_called()

            def cache(candles: list[dict]) -> None:
                with app.connect_db(self.db_path) as db:
                    db.execute("DELETE FROM backtest_runs")
                    db.execute(
                        "INSERT INTO backtest_runs (run_id, status, from_date, to_date, created_at, updated_at) "
                        "VALUES ('old', 'complete', '2026-11-26', '2026-11-26', 'x', 'x')"
                    )
                    db.executemany(
                        "INSERT INTO backtest_candles VALUES ('old', '2026-11-26', '47900', ?, ?, ?, ?, ?, 1)",
                        [(c["timestamp"], c["open"], c["high"], c["low"], c["close"]) for c in candles],
                    )

            # Close but not identical prices confirm the expiry; far-off prices reject it.
            cache([candle(16, 289), candle(17, 281)])
            self.assertEqual(
                app._recover_expired_option_candles(
                    self.db_path, MagicMock(), "47900", day, later, expiries, settings
                ),
                rolling,
            )
            cache([candle(16, 400), candle(17, 390)])
            self.assertEqual(
                app._recover_expired_option_candles(
                    self.db_path, MagicMock(), "47900", day, later, expiries, settings
                ),
                [],
            )
            # Cached candles are used alone only when they still contain the 09:15 candle.
            cache([candle(15, 400), candle(16, 400)])
            self.assertEqual(
                [c["time"][11:16] for c in app._recover_expired_option_candles(
                    self.db_path, MagicMock(), "47900", day, later, expiries, settings
                )],
                ["09:15", "09:16"],
            )

    def test_dhan_http_errors_include_endpoint_and_status(self) -> None:
        error = HTTPError(
            "https://api.dhan.co/v2/charts/intraday",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"errorMessage":"Request failed."}'),
        )
        with patch.object(app.urllib.request, "urlopen", side_effect=error):
            with self.assertRaisesRegex(
                app.DhanApiError,
                r"POST /charts/intraday failed with HTTP 400: Request failed",
            ):
                app._request_dhan_json(
                    "https://api.dhan.co/v2/charts/intraday",
                    method="POST",
                    payload={},
                )

    def test_dhan_429_retry_after_is_shared_with_other_data_requests(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=24)).isoformat()
        client = app.DhanApi(
            {"client_id": "1234567890", "access_token": "token", "access_token_expiry": expiry}
        )
        error = HTTPError(
            "https://api.dhan.co/v2/charts/intraday", 429, "Too Many Requests",
            {"Retry-After": "12"}, io.BytesIO(b'{"errorMessage":"DH-904"}'),
        )
        with patch.object(app.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(app.DhanApiError) as caught:
                app._request_dhan_json(
                    "https://api.dhan.co/v2/charts/intraday", method="POST", payload={}
                )
        self.assertEqual(caught.exception.retry_after, 12)
        with patch.object(app, "_pace_dhan_data_request"), patch.object(
            app, "_defer_dhan_data_requests"
        ) as defer, patch.object(
            app, "_request_dhan_json", side_effect=[caught.exception, {"timestamp": []}]
        ):
            self.assertEqual(client.post("/charts/intraday", {}), {"timestamp": []})
        defer.assert_called_once_with(12)

    def test_dhan_intraday_option_requests_stay_within_90_days(self) -> None:
        api = MagicMock()
        api.post.return_value = {
            "timestamp": [],
            "open": [],
            "high": [],
            "low": [],
            "close": [],
            "volume": [],
        }

        with patch.object(app.time, "sleep"):
            candles = app._dhan_intraday_option_bars(
                api,
                "option-security-id",
                date(2026, 1, 1),
                date(2026, 5, 1),
            )

        self.assertEqual(candles, {})
        self.assertGreater(api.post.call_count, 1)
        for request_call in api.post.call_args_list:
            request = request_call.args[1]
            start = datetime.strptime(request["fromDate"], "%Y-%m-%d %H:%M:%S")
            end = datetime.strptime(request["toDate"], "%Y-%m-%d %H:%M:%S")
            self.assertLessEqual(end - start, timedelta(days=90))

    def test_backtest_uses_exact_saved_option_contracts(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            app.add_or_update_bar(
                db, {"date": "2026-11-16", "high": 25400, "low": 25370}
            )
            app.add_or_update_bar(
                db, {"date": "2026-11-17", "high": 25501.35, "low": 25141.8}
            )
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-18', '2026-11-17', '2026-11-19T13:00:00+05:30',
                        'complete', '["2026-12-01"]')
                """
            )
            db.executemany(
                """
                INSERT INTO session_option_quotes
                    (session_date, expiry, option_type, strike, security_id, last_price,
                     high_2d, low_2d, open_interest, updated_at)
                VALUES ('2026-11-18', '2026-12-01', ?, ?, ?, 250, 400, 260, 50000,
                        '2026-11-19T13:00:00+05:30')
                """,
                [
                    ("PUT", 25550, "put-id"),
                    ("CALL", 25100, "call-id"),
                ],
            )
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-19', '2026-11-18', '2026-11-19T13:00:00+05:30',
                        'complete', '["2026-12-01"]')
                """
            )
            db.executemany(
                """
                INSERT INTO session_option_quotes
                    (session_date, expiry, option_type, strike, security_id, last_price,
                     high_2d, low_2d, open_interest, updated_at)
                VALUES ('2026-11-19', '2026-12-01', ?, ?, ?, 250, 400, 260, 50000,
                        '2026-11-19T13:00:00+05:30')
                """,
                [
                    ("PUT", 25550, "put-id-today"),
                    ("CALL", 25100, "call-id-today"),
                ],
            )
            real_datetime = app.datetime

            class FixedDateTime(real_datetime):
                @classmethod
                def now(cls, tz=None):
                    return real_datetime(2026, 11, 19, 13, 30, tzinfo=app.IST)

            with patch.object(app, "datetime", FixedDateTime):
                records = app._prepare_backtest_records(
                    db, date(2026, 11, 18), date(2026, 11, 19)
                )
                availability = app._backtest_availability(db)

            class FixedAfterClose(real_datetime):
                @classmethod
                def now(cls, tz=None):
                    return real_datetime(2026, 11, 19, 15, 30, tzinfo=app.IST)

            with patch.object(app, "datetime", FixedAfterClose):
                records_after_close = app._prepare_backtest_records(
                    db, date(2026, 11, 18), date(2026, 11, 19)
                )
                availability_after_close = app._backtest_availability(db)

        self.assertEqual({row["security_id"] for row in records}, {"put-id", "call-id"})
        self.assertEqual({row["option_type"] for row in records}, {"PUT", "CALL"})
        self.assertEqual(availability["last_date"], "2026-11-18")
        self.assertEqual(availability["sessions"], 1)
        self.assertEqual(
            {row["security_id"] for row in records_after_close},
            {"put-id", "call-id", "put-id-today", "call-id-today"},
        )
        self.assertEqual(availability_after_close["last_date"], "2026-11-19")
        self.assertEqual(availability_after_close["sessions"], 2)

    def test_backtest_worker_persists_one_lot_results_and_equity_curve(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            app.add_or_update_bar(
                db, {"date": "2026-11-16", "high": 25400, "low": 25370}
            )
            app.add_or_update_bar(
                db, {"date": "2026-11-17", "high": 25501.35, "low": 25141.8}
            )
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-18', '2026-11-17', '2026-11-19T13:00:00+05:30',
                        'complete', '["2026-12-01"]')
                """
            )
            db.executemany(
                """
                INSERT INTO session_option_quotes
                    (session_date, expiry, option_type, strike, security_id, last_price,
                     high_2d, low_2d, open_interest, updated_at)
                VALUES ('2026-11-18', '2026-12-01', ?, ?, ?, 250, 400, 260, 50000,
                        '2026-11-19T13:00:00+05:30')
                """,
                [("PUT", 25550, "put-id"), ("CALL", 25100, "call-id")],
            )
            db.execute(
                """
                INSERT INTO backtest_runs
                    (run_id, status, from_date, to_date, created_at, updated_at)
                VALUES ('cached-run', 'complete', '2026-11-18', '2026-11-18',
                        '2026-11-19T12:00:00+05:30', '2026-11-19T12:00:00+05:30')
                """
            )
            cached_timestamp = int(datetime(2026, 11, 18, 9, 30, tzinfo=app.IST).timestamp())
            db.executemany(
                """
                INSERT INTO backtest_candles
                    (run_id, session_date, security_id, timestamp, open, high, low,
                     close, volume)
                VALUES ('cached-run', '2026-11-18', ?, ?, ?, ?, ?, ?, 500)
                """,
                [
                    (security_id, cached_timestamp + (minute - 15) * 60,
                     *( (230, 300, 50, 100) if minute == 15 else (150, 150, 150, 150) ))
                    for security_id in ("put-id", "call-id")
                    for minute in range(375)
                ],
            )
            db.execute(
                """
                INSERT INTO backtest_runs
                    (run_id, status, from_date, to_date, created_at, updated_at)
                VALUES ('test-run', 'running', '2026-11-18', '2026-11-18',
                        '2026-11-19T13:00:00+05:30', '2026-11-19T13:00:00+05:30')
                """
            )

        with (
            patch.object(app, "_load_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "DhanApi"),
            patch.object(app, "_load_profile"),
            patch.object(app, "_replay_backtest_gap_scenarios"),
            patch.object(app, "_dhan_instrument_lot_sizes", return_value={"put-id": 50, "call-id": 50}),
            patch.object(app, "_dhan_intraday_option_bars", return_value={}),
        ):
            app._run_backtest_worker(
                "test-run", self.db_path, date(2026, 11, 18), date(2026, 11, 18)
            )

        with app.connect_db(self.db_path) as db:
            run = app._backtest_run_payload(db, "test-run")
        self.assertEqual(run["status"], "complete")
        self.assertEqual(run["progress"], 2)
        self.assertEqual(run["result"]["summary"]["closed"], 2)
        self.assertEqual(len(run["result"]["equity_curve"]), 1)
        self.assertEqual(run["result"]["trades"][0]["entry_time"], "2026-11-18T09:30:00+05:30")
        self.assertEqual(run["result"]["summary"]["entry_start_time"], "09:30")
        with app.connect_db(self.db_path) as db:
            chart = app._backtest_candles_payload(
                db, "test-run", "2026-11-18", "PUT"
            )
        self.assertEqual(len(chart["candles"]), 375)
        self.assertEqual(chart["candles"][0]["volume"], 500)

    def test_completed_backtest_repairs_missing_candles_from_exact_saved_contract(self) -> None:
        timestamp = int(datetime(2026, 11, 18, 9, 30, tzinfo=app.IST).timestamp())
        trade = {
            "session_date": "2026-11-18",
            "option_type": "PUT",
            "security_id": "put-id",
            "entry": 200,
            "target": 50,
            "stop": 350,
            "lot_size": 10,
            "status": "missing_data",
            "candles_count": 0,
            "entries": [],
            "pnl": None,
            "pnl_points": None,
        }
        with app.connect_db(self.db_path) as db:
            db.executemany(
                """
                INSERT INTO backtest_runs
                    (run_id, status, from_date, to_date, created_at, updated_at, result_json)
                VALUES (?, 'complete', '2026-11-18', '2026-11-18', 'old', 'old', '{}')
                """,
                [("cache-source",), ("empty-run",)],
            )
            db.executemany(
                """
                INSERT INTO backtest_candles
                    (run_id, session_date, security_id, timestamp, open, high, low,
                     close, volume)
                VALUES ('cache-source', '2026-11-18', 'put-id', ?, ?, ?, ?, ?, 25)
                """,
                [
                    (timestamp + (minute - 15) * 60,
                     *((210, 215, 190, 195) if minute == 15 else (195, 195, 195, 195)))
                    for minute in range(375)
                ],
            )
            db.execute(
                """
                UPDATE backtest_runs SET result_json = ?
                WHERE run_id = 'empty-run'
                """,
                (
                    json.dumps(
                        {
                            "summary": {"entry_start_time": "09:30"},
                            "equity_curve": [],
                            "trades": [trade],
                        }
                    ),
                ),
            )

            repaired = app._backtest_run_payload(db, "empty-run")
            chart = app._backtest_candles_payload(
                db, "empty-run", "2026-11-18", "PUT"
            )

        self.assertEqual(repaired["result"]["trades"][0]["entry_time"], "2026-11-18T09:30:00+05:30")
        self.assertEqual(repaired["result"]["trades"][0]["pnl"], 50)
        self.assertEqual(repaired["result"]["trades"][0]["candles_count"], 375)
        self.assertEqual(len(chart["candles"]), 375)

    def test_live_test_tracks_entry_and_target_with_dhan_quotes(self) -> None:
        legs = [
            {
                "option_type": "PUT",
                "expiry": "2026-12-01",
                "strike": 25550,
                "security_id": "put-id",
                "entry": 200,
                "target": 50,
                "stop": 350,
                "lot_size": 50,
                "status": "waiting",
                "entry_price": None,
                "exit_price": None,
                "exit_reason": "",
                "last_price": None,
                "pnl": 0.0,
                "pnl_points": 0.0,
            }
        ]
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO live_tests
                    (test_id, session_date, status, created_at, updated_at, legs_json)
                VALUES (1, '2026-11-19', 'running', '2026-11-19T13:00:00+05:30',
                        '2026-11-19T13:00:00+05:30', ?)
                """,
                (json.dumps(legs),),
            )

        real_datetime = app.datetime

        class FixedDateTime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 19, 13, 30, tzinfo=app.IST)

        with (
            patch.object(app, "datetime", FixedDateTime),
            patch.object(app, "_load_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "DhanApi"),
            patch.object(
                app,
                "_dhan_intraday_option_bars",
                return_value={
                    date(2026, 11, 19): [
                        {
                            "timestamp": int(datetime(2026, 11, 19, 13, 29, tzinfo=app.IST).timestamp()),
                            "time": "2026-11-19T13:29:00+05:30",
                            "open": 205,
                            "high": 215,
                            "low": 200,
                            "close": 210,
                            "volume": 10,
                        }
                    ]
                },
            ),
            patch.object(
                app,
                "_option_chain",
                return_value={"25550": {"pe": {"last_price": 210}}},
            ),
        ):
            opened = app._refresh_live_test(self.db_path)
        self.assertEqual(opened["legs"][0]["status"], "open")
        self.assertEqual(opened["legs"][0]["entry_price"], 200)
        self.assertEqual(opened["legs"][0]["pnl"], -500)
        self.assertEqual(opened["legs"][0]["entry_time"], "2026-11-19T13:29:00+05:30")
        self.assertEqual(len(opened["candles"]["PUT"]), 1)
        self.assertIn("one-minute candles are incomplete", opened["chart_error"])

        with (
            patch.object(app, "datetime", FixedDateTime),
            patch.object(app, "_load_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "DhanApi"),
            patch.object(
                app,
                "_dhan_intraday_option_bars",
                return_value={
                    date(2026, 11, 19): [
                        {
                            "timestamp": int(datetime(2026, 11, 19, 13, 29, tzinfo=app.IST).timestamp()),
                            "time": "2026-11-19T13:29:00+05:30",
                            "open": 205,
                            "high": 215,
                            "low": 200,
                            "close": 210,
                            "volume": 10,
                        },
                        {
                            "timestamp": int(datetime(2026, 11, 19, 13, 30, tzinfo=app.IST).timestamp()),
                            "time": "2026-11-19T13:30:00+05:30",
                            "open": 45,
                            "high": 50,
                            "low": 38,
                            "close": 40,
                            "volume": 12,
                        },
                    ]
                },
            ),
            patch.object(
                app,
                "_option_chain",
                return_value={"25550": {"pe": {"last_price": 40}}},
            ),
        ):
            closed = app._refresh_live_test(self.db_path)
        leg = closed["legs"][0]
        self.assertEqual(closed["status"], "running")
        self.assertEqual(leg["status"], "waiting")
        self.assertEqual(leg["exit_reason"], "Target")
        self.assertEqual(leg["exit_time"], "2026-11-19T13:30:00+05:30")
        self.assertEqual(leg["entries"][0]["pnl"], 7500)
        self.assertEqual(leg["pnl"], 7500)
        self.assertEqual(len(closed["snapshots"]), 2)

    def test_live_chart_failure_does_not_block_quote_or_pnl_refresh(self) -> None:
        leg = {
            "option_type": "PUT",
            "expiry": "2026-12-01",
            "strike": 25550,
            "security_id": "put-id",
            "entry": 200,
            "target": 50,
            "stop": 350,
            "main_stop": 350,
            "trailing_stop": None,
            "lot_size": 50,
            "status": "waiting",
            "entry_price": None,
            "entry_time": None,
            "exit_price": None,
            "exit_time": None,
            "exit_reason": "",
            "last_price": 190,
            "last_observed_at": "2026-11-19T13:29:00+05:30",
            "pnl": 0.0,
            "pnl_points": 0.0,
        }
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO live_tests
                    (test_id, session_date, status, created_at, updated_at, legs_json)
                VALUES (1, '2026-11-19', 'running', '2026-11-19T13:00:00+05:30',
                        '2026-11-19T13:00:00+05:30', ?)
                """,
                (json.dumps([leg]),),
            )

        real_datetime = app.datetime

        class FixedDateTime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 19, 13, 30, tzinfo=app.IST)

        with (
            patch.object(app, "datetime", FixedDateTime),
            patch.object(app, "_load_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "DhanApi"),
            patch.object(
                app,
                "_dhan_intraday_option_bars",
                side_effect=app.DhanApiError(
                    "Dhan POST /charts/intraday failed with HTTP 400."
                ),
            ),
            patch.object(
                app,
                "_option_chain",
                return_value={"25550": {"pe": {"last_price": 210}}},
            ),
        ):
            result = app._refresh_live_test(self.db_path)

        self.assertIn("PUT chart:", result["chart_error"])
        self.assertEqual(result["legs"][0]["status"], "open")
        self.assertEqual(result["legs"][0]["last_price"], 210)
        self.assertEqual(result["legs"][0]["pnl"], -500)

    def test_live_test_closes_unentered_leg_without_creating_pnl(self) -> None:
        leg = {
            "option_type": "PUT",
            "expiry": "2026-12-01",
            "strike": 25550,
            "security_id": "put-id",
            "entry": 200,
            "target": 50,
            "stop": 350,
            "main_stop": 350,
            "trailing_stop": None,
            "lot_size": 50,
            "status": "waiting",
            "entry_price": None,
            "entry_time": None,
            "exit_price": None,
            "exit_time": None,
            "exit_reason": "",
            "last_price": None,
            "last_observed_at": None,
            "pnl": 0.0,
            "pnl_points": 0.0,
        }
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO live_tests
                    (test_id, session_date, status, created_at, updated_at, legs_json)
                VALUES (1, '2026-11-19', 'running', '2026-11-19T13:00:00+05:30',
                        '2026-11-19T13:00:00+05:30', ?)
                """,
                (json.dumps([leg]),),
            )

        real_datetime = app.datetime

        class FixedDateTime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 19, 15, 30, tzinfo=app.IST)

        with (
            patch.object(app, "datetime", FixedDateTime),
            patch.object(app, "_load_dhan_credentials", return_value={"client_id": "test"}),
            patch.object(app, "DhanApi"),
            patch.object(app, "_dhan_intraday_option_bars", return_value={date(2026, 11, 19): []}),
            patch.object(
                app,
                "_option_chain",
                return_value={"25550": {"pe": {"last_price": 150}}},
            ),
        ):
            result = app._refresh_live_test(self.db_path)

        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["legs"][0]["status"], "closed")
        self.assertEqual(result["legs"][0]["exit_reason"], "Entry not reached")
        self.assertEqual(result["legs"][0]["pnl"], 0)
        self.assertIsNone(result["legs"][0]["entry_time"])

    def test_saving_dhan_api_credentials_stores_encrypted_values(self) -> None:
        with patch.object(
            app, "_dpapi_transform", side_effect=lambda data, *, protect: data
        ):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(
                    db,
                    {
                        "client_id": "1234567890",
                        "api_key": "test-key",
                        "api_secret": "test-secret",
                    },
                )
                credentials = app._load_dhan_credentials(db)

        self.assertEqual(credentials["api_key"], "test-key")
        self.assertEqual(credentials["api_secret"], "test-secret")

    def test_generate_consent_uses_dhan_api_key_headers(self) -> None:
        credentials = {
            "client_id": "1234567890",
            "api_key": "test-key",
            "api_secret": "test-secret",
        }
        with patch.object(
            app, "_request_dhan_json", return_value={"consentAppId": "consent-id"}
        ) as request:
            consent_id = app._generate_dhan_consent(credentials)

        url = request.call_args.args[0]
        query = parse_qs(urlparse(url).query)
        self.assertEqual(urlparse(url).netloc, "auth.dhan.co")
        self.assertEqual(urlparse(url).path, "/app/generate-consent")
        self.assertEqual(query["client_id"], ["1234567890"])
        self.assertEqual(request.call_args.kwargs["method"], "POST")
        self.assertEqual(
            request.call_args.kwargs["headers"],
            {"app_id": "test-key", "app_secret": "test-secret"},
        )
        self.assertEqual(consent_id, "consent-id")

    def test_api_route_saves_credentials_and_starts_consent(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        original_connect = app.connect_db

        def connect_test_db(path: Path = app.DB_PATH):
            return original_connect(self.db_path)

        try:
            with (
                patch.object(app, "connect_db", side_effect=connect_test_db),
                patch.object(
                    app, "_dpapi_transform", side_effect=lambda data, *, protect: data
                ),
                patch.object(app, "_ensure_dhan_callback_server"),
                patch.object(app, "_generate_dhan_consent", return_value="consent-id"),
                patch.object(app, "DHAN_AUTH_PENDING_SINCE", None),
            ):
                root = f"http://127.0.0.1:{server.server_port}"
                credentials_request = Request(
                    f"{root}/api/dhan/credentials",
                    data=json.dumps(
                        {
                            "client_id": "1234567890",
                            "api_key": "test-key",
                            "api_secret": "test-secret",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(credentials_request, timeout=5) as response:
                    self.assertEqual(response.status, 200)

                consent_request = Request(
                    f"{root}/api/dhan/auth/start",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(consent_request, timeout=5) as response:
                    result = json.loads(response.read())

            self.assertEqual(
                result["redirect_uri"], app.DHAN_CALLBACK_URI
            )
            login_query = parse_qs(urlparse(result["authorization_url"]).query)
            self.assertEqual(login_query["consentAppId"], ["consent-id"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_consume_consent_saves_token_and_rejects_missing_token_safely(self) -> None:
        credentials = {
            "client_id": "1234567890",
            "api_key": "test-key",
            "api_secret": "test-secret",
        }
        expiry = "2030-01-01T00:00:00+05:30"
        with patch.object(
            app,
            "_request_dhan_json",
            return_value={
                "dhanClientId": "1234567890",
                "accessToken": "test-token",
                "expiryTime": expiry,
            },
        ) as request:
            saved = app._consume_dhan_consent(credentials, "token-id")

        self.assertEqual(saved["access_token"], "test-token")
        self.assertEqual(saved["access_token_expiry"], expiry)
        self.assertEqual(
            request.call_args.kwargs["headers"],
            {"app_id": "test-key", "app_secret": "test-secret"},
        )
        query = parse_qs(urlparse(request.call_args.args[0]).query)
        self.assertEqual(query["tokenId"], ["token-id"])

        with patch.object(
            app,
            "_request_dhan_json",
            return_value={"status": "ok", "privateValue": "must not appear"},
        ):
            with self.assertRaises(app.DhanApiError) as raised:
                app._consume_dhan_consent(credentials, "token-id")
        self.assertIn("privateValue", str(raised.exception))
        self.assertNotIn("must not appear", str(raised.exception))

    def test_oauth_callback_persists_consent_token_encrypted(self) -> None:
        credentials = {
            "client_id": "1234567890",
            "api_key": "test-key",
            "api_secret": "test-secret",
        }
        authorized = {
            **credentials,
            "access_token": "saved-token",
            "access_token_expiry": "2030-01-01T00:00:00+05:30",
        }
        with patch.object(
            app, "_dpapi_transform", side_effect=lambda data, *, protect: data
        ):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(db, credentials)
            with (
                patch.object(
                    app, "DHAN_AUTH_PENDING_SINCE", app.time.monotonic()
                ),
                patch.object(
                    app,
                    "_consume_dhan_consent",
                    return_value=authorized,
                ) as consume,
            ):
                app._finish_dhan_authorization("token-id", self.db_path)
            with app.connect_db(self.db_path) as db:
                saved = app._load_dhan_credentials(db)

        consume.assert_called_once_with(credentials, "token-id")
        self.assertEqual(saved["access_token"], "saved-token")
        self.assertEqual(
            saved["access_token_expiry"], "2030-01-01T00:00:00+05:30"
        )

    def test_dhan_response_surfaces_error_message_only(self) -> None:
        response = io.BytesIO(
            json.dumps({"errorMessage": "Invalid API key"}).encode("utf-8")
        )
        with self.assertRaisesRegex(app.DhanApiError, "Invalid API key"):
            app._response_json(response)

    def test_dhan_api_uses_saved_access_token_until_expiry(self) -> None:
        credentials = {
            "client_id": "1234567890",
            "access_token": "saved-token",
            "access_token_expiry": (
                datetime.now(app.IST) + timedelta(hours=1)
            ).isoformat(),
        }
        with patch.object(
            app, "_request_dhan_json", return_value={"dhanClientId": "1234567890"}
        ) as request:
            client = app.DhanApi(credentials)
            client.get("/profile")

        self.assertEqual(client.access_token, "saved-token")
        self.assertEqual(
            request.call_args.kwargs["headers"],
            {"access-token": "saved-token", "client-id": "1234567890"},
        )
        with self.assertRaisesRegex(app.DhanApiError, "expired"):
            app.DhanApi(
                {
                    **credentials,
                    "access_token_expiry": "2020-01-01T00:00:00+05:30",
                }
            )

    def test_dhan_market_data_retries_rate_limits_but_orders_do_not(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=24)).isoformat()
        client = app.DhanApi(
            {"client_id": "1234567890", "access_token": "token", "access_token_expiry": expiry}
        )
        limited = app.DhanApiError(
            "Dhan POST /charts/intraday failed with HTTP 429: DH-904: Too many requests"
        )
        with patch.object(app, "_pace_dhan_data_request"), patch.object(
            app, "_defer_dhan_data_requests"
        ) as defer, patch.object(
            app, "_request_dhan_json", side_effect=[limited, limited, {"timestamp": []}]
        ) as request:
            self.assertEqual(client.post("/charts/intraday", {}), {"timestamp": []})
        self.assertEqual(request.call_count, 3)
        self.assertEqual([item.args[0] for item in defer.call_args_list], [1.5, 3.0])
        with patch.object(app, "_pace_dhan_data_request"), patch.object(
            app, "_defer_dhan_data_requests"
        ) as defer, patch.object(
            app, "_request_dhan_json", side_effect=[limited] * 4
        ) as request:
            with self.assertRaisesRegex(app.DhanApiError, "DH-904"):
                client.post("/charts/intraday", {})
        self.assertEqual(request.call_count, len(app.DHAN_RATE_LIMIT_BACKOFF) + 1)
        self.assertEqual(defer.call_args.args[0], 6.0)
        with patch.object(app, "_pace_dhan_data_request"), patch.object(
            app, "_request_dhan_json", side_effect=[limited]
        ) as request:
            with self.assertRaisesRegex(app.DhanApiError, "DH-904"):
                client.post("/super/orders", {})
        self.assertEqual(request.call_count, 1)

    def test_dhan_pacing_shares_endpoint_limits_and_cooldown(self) -> None:
        names = ("_dhan_last_data_request", "_dhan_last_chain_request",
                 "_dhan_last_quote_request", "_dhan_data_cooldown_until")
        previous = {name: getattr(app, name) for name in names}
        self.addCleanup(lambda: [setattr(app, name, value) for name, value in previous.items()])
        for name in names:
            setattr(app, name, 0.0)
        with patch.object(app, "DHAN_DATA_REQUEST_SPACING", 0.01), \
                patch.object(app, "DHAN_OPTION_CHAIN_SPACING", 0.08), \
                patch.object(app, "DHAN_QUOTE_SPACING", 0.06):
            app._pace_dhan_data_request("/optionchain")
            first = app._dhan_last_chain_request
            app._pace_dhan_data_request("/charts/intraday")
            self.assertLess(app._dhan_last_data_request - first, 0.07)
            app._pace_dhan_data_request("/optionchain")
            self.assertGreaterEqual(app._dhan_last_chain_request - first, 0.079)
            app._pace_dhan_data_request("/marketfeed/quote")
            quote = app._dhan_last_quote_request
            app._pace_dhan_data_request("/marketfeed/quote")
            self.assertGreaterEqual(app._dhan_last_quote_request - quote, 0.059)
            app._defer_dhan_data_requests(0.06)
            due = app._dhan_data_cooldown_until
            app._pace_dhan_data_request("/charts/intraday")
            self.assertGreaterEqual(app._dhan_last_data_request, due)

    def test_dhan_concurrent_chart_reads_share_success_and_failure(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=24)).isoformat()
        client = app.DhanApi(
            {"client_id": "1234567890", "access_token": "token", "access_token_expiry": expiry}
        )
        for failure in (False, True):
            with self.subTest(failure=failure):
                started, release, joined = threading.Event(), threading.Event(), threading.Event()

                class SignalingFuture(Future):
                    def result(self, timeout=None):
                        joined.set()
                        return super().result(timeout)

                def fetch(*args, **kwargs):
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("Timed out waiting for the second reader")
                    if failure:
                        raise app.DhanApiError("offline")
                    return {"timestamp": [1]}
                with patch.object(app, "Future", SignalingFuture), patch.object(
                    app, "_pace_dhan_data_request"
                ), patch.object(
                    app, "_request_dhan_json", side_effect=fetch
                ) as request, ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(client.post, "/charts/intraday", {"securityId": "123"})
                    self.assertTrue(started.wait(5))
                    second = pool.submit(client.post, "/charts/intraday", {"securityId": "123"})
                    self.assertTrue(joined.wait(5))
                    release.set()
                    if failure:
                        for item in (first, second):
                            with self.assertRaisesRegex(app.DhanApiError, "offline"):
                                item.result(timeout=5)
                    else:
                        result1, result2 = first.result(timeout=5), second.result(timeout=5)
                        result1["timestamp"].append(2)
                        self.assertEqual(result2, {"timestamp": [1]})
                    self.assertEqual(request.call_count, 1)
                self.assertFalse(app._DHAN_READ_INFLIGHT)

    def test_dhan_option_chain_cache_is_short_lived_and_account_scoped(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=24)).isoformat()
        credentials = {"client_id": "1234567890", "access_token": "token", "access_token_expiry": expiry}
        client = app.DhanApi(credentials)
        other = app.DhanApi({**credentials, "client_id": "other"})
        app._DHAN_CHAIN_CACHE.clear()
        self.addCleanup(app._DHAN_CHAIN_CACHE.clear)
        with patch.object(app, "_pace_dhan_data_request"), patch.object(
            app, "_request_dhan_json", return_value={"data": {"oc": {"25650": {"ce": 1}}}}
        ) as request, patch.object(app, "DHAN_OPTION_CHAIN_CACHE_SECONDS", 0.05):
            chain = app._option_chain(client, 13, date(2026, 12, 8))
            chain["25650"]["ce"] = 99
            self.assertEqual(app._option_chain(client, 13, date(2026, 12, 8))["25650"]["ce"], 1)
            app._option_chain(other, 13, date(2026, 12, 8))
            self.assertEqual(request.call_count, 2)
            time.sleep(0.06)
            app._option_chain(client, 13, date(2026, 12, 8))
            self.assertEqual(request.call_count, 3)
        with patch.object(app, "_pace_dhan_data_request"), patch.object(
            app, "_request_dhan_json", return_value={"data": {}}
        ) as request:
            for _ in range(2):
                with self.assertRaisesRegex(app.DhanApiError, "no option chain"):
                    app._option_chain(client, 13, date(2026, 12, 15))
            self.assertEqual(request.call_count, 2)

    def test_gap_check_keeps_fetched_option_windows_when_a_later_call_is_rate_limited(self) -> None:
        app.GAP_OPTION_WINDOWS.clear()
        self.addCleanup(app.GAP_OPTION_WINDOWS.clear)
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO trade_sessions (session_date, data_as_of, created_at, status, error_message, expiries_json)"
                " VALUES ('2026-12-02', '2026-12-01', 'x', 'complete', '', '[\"2026-12-08\"]')"
            )
        now = datetime(2026, 12, 2, 9, 40, tzinfo=app.IST)

        def window_bars(low: float) -> dict:
            candles = []
            for minute in range(15, 30):
                stamp = datetime(2026, 12, 2, 9, minute, tzinfo=app.IST)
                candles.append({
                    "time": stamp.isoformat(), "timestamp": int(stamp.timestamp()),
                    "open": low, "high": low + 5, "low": low, "close": low, "volume": 1,
                })
            return {now.date(): candles}

        def recommendation(security_id: str) -> dict:
            return {
                "security_id": security_id, "expiry": "2026-12-08", "strike": 25700.0,
                "levels": {"entry": 100.0},
            }

        limited = {"CALL-ID": True}

        def option_bars(api, security_id, *args, **kwargs):
            if limited.get(security_id):
                raise app.DhanApiError("Dhan POST /charts/intraday failed with HTTP 429: DH-904")
            return window_bars(150.0)

        dashboard = {
            "recommendations": {"PUT": recommendation("PUT-ID"), "CALL": recommendation("CALL-ID")},
            "expiries": ["2026-12-08"],
        }
        with patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "x"}), \
                patch.object(app, "DhanApi"), patch.object(app, "_load_profile"), \
                patch.object(app, "_build_dashboard", return_value=dashboard), \
                patch.object(app, "_dhan_intraday_bars", return_value=window_bars(25800.0)), \
                patch.object(app, "_dhan_intraday_option_bars", side_effect=option_bars) as fetch:
            app._refresh_gap_scenarios(self.db_path, now)
            self.assertEqual(fetch.call_count, 2)
            limited.clear()
            app._refresh_gap_scenarios(self.db_path, now + timedelta(minutes=2))
        self.assertEqual(fetch.call_count, 3)
        with app.connect_db(self.db_path) as db:
            statuses = {
                row["option_type"]: row["status"]
                for row in db.execute("SELECT option_type, status FROM session_gap_scenarios")
            }
        self.assertEqual(statuses, {"PUT": "not_triggered", "CALL": "not_triggered"})
        with app.connect_db(self.db_path) as db:
            gap_history = app._automation_history_payload(db)["gap"]
        self.assertEqual(
            sorted((event["option_type"], event["outcome"]) for event in gap_history),
            [("", "failed"), ("CALL", "not_triggered"), ("PUT", "not_triggered")],
        )
        self.assertTrue(all(event["message"].startswith("Due 09:31") for event in gap_history))

    def test_gap_scheduler_keeps_running_the_check_after_an_unexpected_error(self) -> None:
        stop = MagicMock()
        stop.is_set.side_effect = [False, False, True]
        calls = []

        def refresh() -> None:
            calls.append(1)
            if len(calls) == 1:
                raise KeyError("unexpected")

        with patch.object(app, "_refresh_gap_scenarios", side_effect=refresh), \
                patch.object(app, "_license_snapshot", return_value={"active": True}), \
                patch.object(app, "_console_log"):
            app._gap_scheduler(stop)
        self.assertEqual(len(calls), 2)
        stop.wait.assert_called_with(app.GAP_SCHEDULER_SECONDS)

    def test_gap_history_describes_a_trigger_and_collapses_repeated_failures(self) -> None:
        result = {
            "status": "triggered",
            "normal_entry": 210.87,
            "entry_floor": 210,
            "normal_contract": {"expiry": "2026-12-08", "strike": 25750.0},
            "option_window": {"low": 178.2},
            "recommendation": {
                "expiry": "2026-12-08", "strike": 25650.0,
                "levels": {"entry": 202.5, "target": 50.625, "stop_loss": 287.485},
            },
        }
        message = app._gap_event_message("CALL", result, datetime_time(9, 31))
        self.assertIn("NIFTY 08 DEC 25,750 CALL", message)
        self.assertIn("broke the floored entry 210", message)
        self.assertIn("Regenerated NIFTY 08 DEC 25,650 CALL: entry 202.50", message)
        for _ in range(3):
            app._record_automation_event(
                self.db_path, "gap", "gap_check", "failed", "HTTP 429",
                session_date="2026-12-02", now=datetime(2026, 12, 2, 9, 32, tzinfo=app.IST),
            )
        with app.connect_db(self.db_path) as db:
            self.assertEqual(len(app._automation_history_payload(db)["gap"]), 1)

    def test_gap_check_catches_up_a_past_session_missed_while_the_app_was_off(self) -> None:
        app.GAP_OPTION_WINDOWS.clear()
        self.addCleanup(app.GAP_OPTION_WINDOWS.clear)
        missed_day = date(2026, 12, 1)
        now = datetime(2026, 12, 2, 8, 0, tzinfo=app.IST)
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO trade_sessions (session_date, data_as_of, created_at, status, error_message, expiries_json)"
                " VALUES ('2026-12-01', '2026-11-30', 'x', 'complete', '', '[\"2026-12-08\"]')"
            )
            app._ensure_gap_scenario_rows(db, "2026-12-01", now)
            # A side already decided stays final when the other side is caught up.
            db.execute(
                "UPDATE session_gap_scenarios SET status = 'triggered', result_json = '{\"kept\":true}'"
                " WHERE option_type = 'CALL'"
            )

        def window_bars(low: float) -> dict:
            candles = []
            for minute in range(15, 30):
                stamp = datetime(2026, 12, 1, 9, minute, tzinfo=app.IST)
                candles.append({
                    "time": stamp.isoformat(), "timestamp": int(stamp.timestamp()),
                    "open": low, "high": low + 5, "low": low, "close": low, "volume": 1,
                })
            return {missed_day: candles}

        def recommendation(security_id: str) -> dict:
            return {
                "security_id": security_id, "expiry": "2026-12-08", "strike": 25700.0,
                "levels": {"entry": 100.0},
            }

        dashboard = {
            "recommendations": {"PUT": recommendation("PUT-ID"), "CALL": recommendation("CALL-ID")},
            "expiries": ["2026-12-08"],
        }
        with patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "x"}), \
                patch.object(app, "DhanApi"), patch.object(app, "_load_profile"), \
                patch.object(app, "_build_dashboard", return_value=dashboard), \
                patch.object(app, "_dhan_intraday_bars", return_value=window_bars(25800.0)) as index, \
                patch.object(app, "_dhan_intraday_option_bars", return_value=window_bars(150.0)):
            app._refresh_missed_gap_scenarios(self.db_path, now)
            self.assertEqual(index.call_args.args[2:4], (missed_day, missed_day))
            self.assertEqual(
                index.call_args.kwargs["end_time"],
                datetime(2026, 12, 1, 15, 30, tzinfo=app.IST),
            )
            app._refresh_missed_gap_scenarios(self.db_path, now)
        self.assertEqual(index.call_count, 1)
        with app.connect_db(self.db_path) as db:
            statuses = {
                row["option_type"]: (row["status"], row["result_json"])
                for row in db.execute("SELECT option_type, status, result_json FROM session_gap_scenarios")
            }
            gap_history = app._automation_history_payload(db)["gap"]
        self.assertEqual(statuses["PUT"][0], "not_triggered")
        self.assertEqual(statuses["CALL"], ("triggered", '{"kept":true}'))
        self.assertEqual([event.get("option_type") for event in gap_history], ["PUT"])
        self.assertTrue(all("late (caught up)" in event["message"] for event in gap_history))

    def test_background_schedulers_survive_an_unexpected_error(self) -> None:
        stop = MagicMock()
        stop.is_set.side_effect = [False, False, True]
        with patch.object(app, "_background_license_active", return_value=True), \
                patch.object(app, "_session_scheduler_tick", side_effect=[KeyError("x"), None]) as tick, \
                patch.object(app, "_console_log"):
            app._session_scheduler(stop)
        self.assertEqual(tick.call_count, 2)

    def test_repair_resets_recent_gap_checks_missing_the_open_candle_once(self) -> None:
        now = datetime(2026, 12, 3, 16, 0, tzinfo=app.IST)
        # (session, option, gap status, window candles, holding exit time)
        rows = [
            ("2026-12-02", "CALL", "triggered", 14, "2026-12-03T09:15:00+05:30"),
            ("2026-12-02", "PUT", "not_triggered", 14, None),
            ("2026-12-01", "CALL", "not_triggered", 15, "2026-12-02T10:05:00+05:30"),
            ("2026-11-20", "CALL", "triggered", 14, "2026-11-21T09:20:00+05:30"),
        ]
        with app.connect_db(self.db_path) as db:
            db.execute("DELETE FROM settings WHERE key = ?", (app.GAP_OPEN_CANDLE_REPAIR_KEY,))
            for session_date in ("2026-12-02", "2026-12-01", "2026-11-20"):
                db.execute(
                    "INSERT INTO trade_sessions VALUES (?, ?, ?, 'complete', '', '[]')",
                    (session_date, session_date, now.isoformat()),
                )
            for session_date, option_type, status, candles, exit_time in rows:
                db.execute(
                    "INSERT INTO session_gap_scenarios VALUES (?, ?, ?, ?, '', ?)",
                    (session_date, option_type, status,
                     json.dumps({"option_window": {"candles": candles}}), now.isoformat()),
                )
                if exit_time is None:
                    continue
                db.execute(
                    """
                    INSERT INTO market_entries (session_date, option_type, expiry, strike,
                        security_id, lot_size, entry_level, target, stop, entry_time,
                        entry_price, outcome, exit_time, pnl_points, pnl, created_at, updated_at)
                    VALUES (?, ?, '2026-12-08', 25650, '42747', 65, 202.5, 50.6, 287.49,
                        '2026-12-02T10:09:00+05:30', 202.5, 'stop_loss', ?, -85, -5524, ?, ?)
                    """,
                    (session_date, option_type, exit_time, now.isoformat(), now.isoformat()),
                )
            app._repair_gap_windows_missing_open_candle(db, now)
            gaps = {
                (row[0], row[1]): (row[2], row[3])
                for row in db.execute(
                    "SELECT session_date, option_type, status, result_json FROM session_gap_scenarios"
                )
            }
            entries = {
                (row[0], row[1])
                for row in db.execute("SELECT session_date, option_type FROM market_entries")
            }
            db.execute(
                "UPDATE session_gap_scenarios SET status = 'not_triggered' WHERE session_date = '2026-12-02'"
            )
            app._repair_gap_windows_missing_open_candle(db, now)
            rerun = db.execute(
                "SELECT status FROM session_gap_scenarios WHERE session_date = '2026-12-02' AND option_type = 'PUT'"
            ).fetchone()[0]

        # Triggered levels are kept; a stop executed in the opening window is re-followed.
        self.assertEqual(gaps[("2026-12-02", "CALL")][0], "triggered")
        self.assertIn('"candles": 14', gaps[("2026-12-02", "CALL")][1])
        self.assertNotIn(("2026-12-02", "CALL"), entries)
        self.assertEqual(gaps[("2026-12-02", "PUT")], ("pending", "{}"))
        self.assertEqual(gaps[("2026-12-01", "CALL")][0], "not_triggered")
        self.assertIn(("2026-12-01", "CALL"), entries)
        self.assertEqual(gaps[("2026-11-20", "CALL")][0], "triggered")
        self.assertIn(("2026-11-20", "CALL"), entries)
        self.assertEqual(rerun, "not_triggered")
    def test_dhan_api_renews_and_retries_once_after_invalid_token(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=24)).isoformat()
        client = app.DhanApi(
            {
                "client_id": "1234567890",
                "access_token": "rejected-token",
                "access_token_expiry": expiry,
            }
        )
        with (
            patch.object(
                app,
                "_renew_dhan_credentials_after_rejection",
                return_value={
                    "client_id": "1234567890",
                    "access_token": "renewed-token",
                },
            ) as renew,
            patch.object(
                app,
                "_request_dhan_json",
                side_effect=[
                    app.DhanApiError(
                        "Dhan POST /charts/intraday failed with HTTP 400: DH-906: Invalid Token"
                    ),
                    {"timestamp": []},
                ],
            ) as request,
        ):
            result = client.post("/charts/intraday", {"securityId": "42747"})

        self.assertEqual(result, {"timestamp": []})
        self.assertEqual(client.access_token, "renewed-token")
        renew.assert_called_once_with("rejected-token", app.DB_PATH, 1)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(
            request.call_args_list[0].kwargs["headers"]["access-token"],
            "rejected-token",
        )
        self.assertEqual(
            request.call_args_list[1].kwargs["headers"]["access-token"],
            "renewed-token",
        )

    def test_dhan_api_does_not_renew_for_other_api_errors(self) -> None:
        client = app.DhanApi(
            {
                "client_id": "1234567890",
                "access_token": "saved-token",
                "access_token_expiry": (
                    datetime.now(app.IST) + timedelta(hours=1)
                ).isoformat(),
            }
        )
        with (
            patch.object(app, "_renew_dhan_credentials_after_rejection") as renew,
            patch.object(
                app,
                "_request_dhan_json",
                side_effect=app.DhanApiError("DH-905: Invalid IP"),
            ),
            self.assertRaisesRegex(app.DhanApiError, "DH-905"),
        ):
            client.get("/profile")

        renew.assert_not_called()

    def test_invalid_dhan_token_is_renewed_and_saved(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=1)).isoformat()
        renewed_expiry = (datetime.now(app.IST) + timedelta(hours=24)).isoformat()
        with (
            patch.object(app, "DB_PATH", self.db_path),
            patch.object(app, "_protect_secret", side_effect=lambda data, purpose: data),
            patch.object(app, "_unprotect_secret", side_effect=lambda data: data),
        ):
            app.DHAN_TOKEN_STATE.update(last_attempt=None, last_error="")
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(
                    db,
                    {
                        "client_id": "1234567890",
                        "pin": "123456",
                        "totp_secret": "JBSWY3DPEHPK3PXP",
                    },
                )
                credentials = app._load_dhan_credentials(db)
                credentials.update(
                    access_token="rejected-token",
                    access_token_expiry=expiry,
                )
                app._save_dhan_credentials(db, credentials)
            with patch.object(
                app,
                "_generate_dhan_token_with_totp",
                return_value={
                    **credentials,
                    "access_token": "renewed-token",
                    "access_token_expiry": renewed_expiry,
                },
            ) as generate:
                renewed = app._renew_dhan_credentials_after_rejection(
                    "rejected-token", self.db_path
                )
            with app.connect_db(self.db_path) as db:
                saved = app._load_dhan_credentials(db)

        generate.assert_called_once()
        self.assertEqual(renewed["access_token"], "renewed-token")
        self.assertEqual(saved["access_token"], "renewed-token")

    def test_dhan_two_minute_token_interval_is_reported_and_waited_out_once(self) -> None:
        interval = app.DhanApiError(
            "Dhan POST /app/generateAccessToken returned an error: "
            "Token can be generated once every 2 minutes."
        )
        self.assertTrue(app._is_dhan_token_interval_error(interval))
        self.assertFalse(app._is_dhan_token_interval_error("Too many attempts"))
        expiry = (datetime.now(app.IST) + timedelta(hours=1)).isoformat()
        app.DHAN_TOKEN_STATE.update(
            last_attempt=None, last_error="", client_id="", last_success=None,
            last_generated_token="",
        )
        self.addCleanup(app.DHAN_TOKEN_STATE.update, last_attempt=None, last_error="",
                        client_id="", last_success=None, last_generated_token="")
        with patch.object(app, "_dpapi_transform", side_effect=lambda data, *, protect: data):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(db, {
                    "client_id": "1234567890", "pin": "123456",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                })
                credentials = app._load_dhan_credentials(db)
                credentials.update(access_token="rejected", access_token_expiry=expiry)
                app._save_dhan_credentials(db, credentials)
                with patch.object(app, "_generate_dhan_token_with_totp", side_effect=interval):
                    with self.assertRaisesRegex(app.DhanAuthorizationError, "retry after"):
                        app._ensure_dhan_credentials(
                            db, force=True, rejected_access_token="rejected"
                        )
                    self.assertIsNone(db.execute(
                        "SELECT 1 FROM settings WHERE key = ?", (app.DHAN_AUTH_LIMIT_KEY,)
                    ).fetchone())

        calls = []

        def action() -> str:
            calls.append(1)
            if len(calls) == 1:
                raise app.DhanAuthorizationError(
                    "Automatic Dhan authorization failed: Token can be generated once every 2 minutes."
                )
            return "ok"

        with patch.object(app.time, "sleep") as sleep:
            self.assertEqual(app._call_after_token_interval(action), "ok")
        sleep.assert_called_once_with(app.DHAN_TOKEN_INTERVAL_SECONDS)
        with patch.object(app.time, "sleep") as sleep:
            with self.assertRaises(app.DhanAuthorizationError):
                app._call_after_token_interval(
                    lambda: (_ for _ in ()).throw(app.DhanAuthorizationError("Too many attempts"))
                )
        sleep.assert_not_called()

    def test_dhan_authorization_limit_blocks_forced_retries_and_survives_restart(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=1)).isoformat()
        app.DHAN_TOKEN_STATE.update(
            last_attempt=None, last_error="", client_id="", last_success=None,
            last_generated_token="",
        )
        self.addCleanup(app.DHAN_TOKEN_STATE.update, last_attempt=None, last_error="",
                        client_id="", last_success=None, last_generated_token="")
        with patch.object(app, "_dpapi_transform", side_effect=lambda data, *, protect: data):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(db, {
                    "client_id": "1234567890", "pin": "123456",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                })
                credentials = app._load_dhan_credentials(db)
                credentials.update(access_token="rejected", access_token_expiry=expiry)
                app._save_dhan_credentials(db, credentials)
            now = datetime.now(app.IST)
            with patch.object(app, "_generate_dhan_token_with_totp",
                              side_effect=app.DhanApiError("Too many attempts. Please try again after sometime.")) as generate:
                with app.connect_db(self.db_path) as db:
                    with self.assertRaisesRegex(app.DhanAuthorizationError, "paused until"):
                        app._ensure_dhan_credentials(db, now, force=True, rejected_access_token="rejected")
                app.DHAN_TOKEN_STATE.update(last_attempt=None, last_error="", client_id="")
                with app.connect_db(self.db_path) as db:
                    for _ in range(3):
                        with self.assertRaisesRegex(app.DhanAuthorizationError, "paused until"):
                            app._ensure_dhan_credentials(db, now + timedelta(minutes=1),
                                                         force=True, rejected_access_token="rejected")
                    saved_limit = db.execute(
                        "SELECT value FROM settings WHERE key = ?", (app.DHAN_AUTH_LIMIT_KEY,)
                    ).fetchone()
                    self.assertNotIn("rejected", saved_limit["value"])
                self.assertEqual(generate.call_count, 1)
            with app.connect_db(self.db_path) as db:
                current = app._ensure_dhan_credentials(db, now + timedelta(minutes=1))
                self.assertEqual(current["access_token"], "rejected")
            with patch.object(app, "_generate_dhan_token_with_totp", return_value={
                **credentials, "access_token": "new",
            }) as generate, app.connect_db(self.db_path) as db:
                renewed = app._ensure_dhan_credentials(
                    db, now + timedelta(seconds=app.DHAN_AUTH_LIMIT_RETRY_SECONDS + 1),
                    force=True, rejected_access_token="rejected",
                )
                self.assertEqual(renewed["access_token"], "new")
                generate.assert_called_once()

    def test_dhan_concurrent_rejections_share_new_token_and_do_not_regenerate_it(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=1)).isoformat()
        app.DHAN_TOKEN_STATE.update(
            last_attempt=None, last_error="", client_id="", last_success=None,
            last_generated_token="",
        )
        self.addCleanup(app.DHAN_TOKEN_STATE.update, last_attempt=None, last_error="",
                        client_id="", last_success=None, last_generated_token="")
        with patch.object(app, "_dpapi_transform", side_effect=lambda data, *, protect: data):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(db, {
                    "client_id": "1234567890", "pin": "123456",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                })
                credentials = app._load_dhan_credentials(db)
                credentials.update(access_token="rejected", access_token_expiry=expiry)
                app._save_dhan_credentials(db, credentials)
            started, release = threading.Event(), threading.Event()
            def generate_token(credentials):
                started.set()
                if not release.wait(5):
                    raise RuntimeError("Timed out waiting to release authorization")
                return {**credentials, "access_token": "new"}
            with patch.object(app, "_generate_dhan_token_with_totp",
                              side_effect=generate_token) as generate, \
                    ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(app._renew_dhan_credentials_after_rejection,
                                    "rejected", self.db_path)
                self.assertTrue(started.wait(5))
                second = pool.submit(app._renew_dhan_credentials_after_rejection,
                                     "rejected", self.db_path)
                release.set()
                self.assertEqual(first.result(timeout=5)["access_token"], "new")
                self.assertEqual(second.result(timeout=5)["access_token"], "new")
                self.assertEqual(generate.call_count, 1)
            with patch.object(app, "_generate_dhan_token_with_totp") as generate:
                with self.assertRaisesRegex(app.DhanAuthorizationError, "recently regenerated"):
                    app._renew_dhan_credentials_after_rejection("new", self.db_path)
                generate.assert_not_called()

    def test_holdings_stop_fetching_contracts_after_authorization_failure(self) -> None:
        records = [
            {"security_id": security_id, "session_date": "2026-12-02",
             "expiry": "2026-12-08"}
            for security_id in ("42733", "42743", "42747")
        ]
        with patch.object(app, "DhanApi"), patch.object(
            app, "_resolve_contract_lot_sizes", return_value={r["security_id"]: 65 for r in records}
        ), patch.object(
            app, "_holdings_candles",
            side_effect=app.DhanAuthorizationError("Automatic Dhan authorization failed: Too many attempts"),
        ) as candles:
            with self.assertRaisesRegex(app.DhanAuthorizationError, "Too many attempts"):
                app._holdings_market_data(
                    self.db_path, {"access_token": "token"}, records, datetime.now(app.IST)
                )
        candles.assert_called_once()

    def test_dhan_authorization_failure_throttles_forced_retry_and_honors_retry_after(self) -> None:
        expiry = (datetime.now(app.IST) + timedelta(hours=1)).isoformat()
        app.DHAN_TOKEN_STATE.update(
            last_attempt=None, last_error="", client_id="", last_success=None,
            last_generated_token="",
        )
        self.addCleanup(app.DHAN_TOKEN_STATE.update, last_attempt=None, last_error="",
                        client_id="", last_success=None, last_generated_token="")
        with patch.object(app, "_dpapi_transform", side_effect=lambda data, *, protect: data):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(db, {
                    "client_id": "1234567890", "pin": "123456",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                })
                credentials = app._load_dhan_credentials(db)
                credentials.update(access_token="rejected", access_token_expiry=expiry)
                app._save_dhan_credentials(db, credentials)
            now = datetime.now(app.IST)
            with patch.object(app, "_generate_dhan_token_with_totp",
                              side_effect=app.DhanApiError("offline")) as generate:
                for _ in range(2):
                    with app.connect_db(self.db_path) as db:
                        with self.assertRaisesRegex(app.DhanAuthorizationError, "offline"):
                            app._ensure_dhan_credentials(db, now, force=True,
                                                         rejected_access_token="rejected")
                generate.assert_called_once()
            app.DHAN_TOKEN_STATE.update(last_attempt=None, last_error="")
            with patch.object(app, "_generate_dhan_token_with_totp",
                              side_effect=app.DhanApiError("HTTP 429", retry_after=1800)), \
                    app.connect_db(self.db_path) as db:
                with self.assertRaises(app.DhanAuthorizationError):
                    app._ensure_dhan_credentials(db, now, force=True,
                                                 rejected_access_token="rejected")
                limit = json.loads(db.execute(
                    "SELECT value FROM settings WHERE key = ?", (app.DHAN_AUTH_LIMIT_KEY,)
                ).fetchone()["value"])
                self.assertEqual(datetime.fromisoformat(limit["retry_at"]),
                                 now + timedelta(seconds=1800))

    def test_automation_requires_a_valid_authorized_access_token(self) -> None:
        with patch.object(
            app, "_dpapi_transform", side_effect=lambda data, *, protect: data
        ):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(
                    db,
                    {
                        "client_id": "1234567890",
                        "api_key": "test-key",
                        "api_secret": "test-secret",
                    },
                )
                credentials = app._load_dhan_credentials(db)
                credentials["access_token"] = "saved-token"
                credentials["access_token_expiry"] = "2026-11-18T16:00:00+05:30"
                app._save_dhan_credentials(db, credentials)
                status = app._automation_status(
                    db, datetime(2026, 11, 18, 15, 45, tzinfo=app.IST)
                )
                self.assertTrue(status["credentials_configured"])
                self.assertTrue(status["access_token_valid"])
                self.assertTrue(status["can_create_session"])

                credentials["access_token_expiry"] = "2026-11-18T15:44:00+05:30"
                app._save_dhan_credentials(db, credentials)
                expired_status = app._automation_status(
                    db, datetime(2026, 11, 18, 15, 45, tzinfo=app.IST)
                )

        self.assertFalse(expired_status["access_token_valid"])
        self.assertFalse(expired_status["can_create_session"])

    def test_totp_matches_rfc6238_vector(self) -> None:
        secret = base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(app._generate_totp(secret, now=59), "287082")

    def test_expired_token_is_regenerated_from_saved_pin_and_totp(self) -> None:
        with patch.object(
            app, "_dpapi_transform", side_effect=lambda data, *, protect: data
        ):
            app.DHAN_TOKEN_STATE.update(last_attempt=None, last_error="")
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(
                    db,
                    {
                        "client_id": "1234567890",
                        "pin": "123456",
                        "totp_secret": "JBSWY3DPEHPK3PXP",
                    },
                )
                credentials = app._load_dhan_credentials(db)
                credentials["access_token"] = "old"
                credentials["access_token_expiry"] = "2020-01-01T00:00:00+05:30"
                app._save_dhan_credentials(db, credentials)
                expiry = (datetime.now(app.IST) + timedelta(hours=24)).isoformat()
                with patch.object(
                    app,
                    "_request_dhan_json",
                    return_value={
                        "dhanClientId": "1234567890",
                        "accessToken": "new-token",
                        "expiryTime": expiry,
                    },
                ) as request:
                    renewed = app._ensure_dhan_credentials(db)
                    again = app._ensure_dhan_credentials(db)
                saved = app._load_dhan_credentials(db)

        self.assertEqual(renewed["access_token"], "new-token")
        self.assertEqual(saved["access_token"], "new-token")
        self.assertEqual(again["access_token"], "new-token")
        self.assertEqual(request.call_count, 1)
        query = parse_qs(urlparse(request.call_args.args[0]).query)
        self.assertEqual(query["dhanClientId"], ["1234567890"])
        self.assertEqual(query["pin"], ["123456"])
        self.assertRegex(query["totp"][0], r"^\d{6}$")

    def test_totp_credentials_do_not_need_api_key_and_blank_fields_keep_saved_values(self) -> None:
        with patch.object(
            app, "_dpapi_transform", side_effect=lambda data, *, protect: data
        ):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(
                    db,
                    {
                        "client_id": "1234567890",
                        "pin": "123456",
                        "totp_secret": "jbsw y3dp ehpk 3pxp",
                    },
                )
                app.save_dhan_credentials(db, {"client_id": "1234567890", "pin": "654321"})
                saved = app._load_dhan_credentials(db)
                with self.assertRaisesRegex(app.RequestError, "both"):
                    app.save_dhan_credentials(
                        db, {"client_id": "999", "pin": "123456"}
                    )

        self.assertEqual(saved["pin"], "654321")
        self.assertEqual(saved["totp_secret"], "JBSWY3DPEHPK3PXP")

    def test_status_reports_session_building_and_blocks_generation(self) -> None:
        with patch.object(
            app, "_dpapi_transform", side_effect=lambda data, *, protect: data
        ):
            with app.connect_db(self.db_path) as db:
                app.save_dhan_credentials(
                    db,
                    {"client_id": "1234567890", "api_key": "k", "api_secret": "s"},
                )
                credentials = app._load_dhan_credentials(db)
                credentials["access_token"] = "saved-token"
                credentials["access_token_expiry"] = "2026-11-18T16:00:00+05:30"
                app._save_dhan_credentials(db, credentials)
                now = datetime(2026, 11, 18, 15, 45, tzinfo=app.IST)
                idle = app._automation_status(db, now)
                with app.SESSION_LOCK:
                    busy = app._automation_status(db, now)

        self.assertFalse(idle["session_building"])
        self.assertTrue(idle["can_create_session"])
        self.assertTrue(busy["session_building"])
        self.assertFalse(busy["can_create_session"])

    def test_dhan_credentials_validate_text_box_values(self) -> None:
        with app.connect_db(self.db_path) as db:
            with self.assertRaisesRegex(app.RequestError, "client ID"):
                app.save_dhan_credentials(
                    db,
                    {
                        "client_id": "not-numeric",
                        "api_key": "test-key",
                        "api_secret": "test-secret",
                    },
                )
            with self.assertRaisesRegex(app.RequestError, "API key"):
                app.save_dhan_credentials(
                    db,
                    {
                        "client_id": "1234567890",
                        "api_key": "",
                        "api_secret": "test-secret",
                    },
                )

    def test_integration_settings_are_persisted_and_require_https_holiday_sources(self) -> None:
        with app.connect_db(self.db_path) as db:
            saved = app.update_integration_settings(
                db, {"holiday_source_url": "https://holidays.example/api"}
            )

        self.assertEqual(saved["holiday_source_url"], "https://holidays.example/api")
        self.assertNotIn("dhan_credential_file", saved)
        with app.connect_db(self.db_path) as db:
            with self.assertRaisesRegex(app.RequestError, "public HTTPS"):
                app.update_integration_settings(
                    db, {"holiday_source_url": "http://localhost/holidays"}
                )

    def test_initialization_removes_legacy_static_holiday_seed(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO holidays (holiday_date, description, source)
                VALUES ('2099-12-31', 'Legacy seed', 'Workbook 2026')
                """
            )
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('seeded_workbook_holidays', 'true')"
            )

        app.initialize_db(self.db_path)

        with app.connect_db(self.db_path) as db:
            holidays = db.execute("SELECT COUNT(*) FROM holidays").fetchone()[0]
            legacy_seed = db.execute(
                "SELECT 1 FROM settings WHERE key = 'seeded_workbook_holidays'"
            ).fetchone()
        self.assertEqual(holidays, 0)
        self.assertIsNone(legacy_seed)

    def test_network_url_uses_lan_ipv4_and_reports_offline_fallback(self) -> None:
        addresses = [
            (2, 1, 6, "", ("127.0.0.1", 0)),
            (2, 1, 6, "", ("169.254.1.2", 0)),
            (2, 1, 6, "", ("192.168.29.32", 0)),
        ]
        with patch.object(app.socket, "getaddrinfo", return_value=addresses):
            self.assertEqual(app._app_network_url(43210), "http://192.168.29.32:43210/")
        with (
            patch.object(app.socket, "getaddrinfo", side_effect=app.socket.gaierror("offline")),
            patch.object(app, "_console_log") as logged,
        ):
            self.assertEqual(app._app_network_url(43210), "http://127.0.0.1:43210/")
        self.assertIn("No LAN IPv4 address", logged.call_args.args[0])

    def test_startup_binds_network_and_opens_shareable_url(self) -> None:
        server = MagicMock()
        server.server_address = ("0.0.0.0", 43210)
        url = "http://192.168.29.32:43210/"
        with (
            patch.object(app.sys, "argv", ["app.py"]),
            patch.object(app, "_acquire_app_mutex", return_value=1),
            patch.object(app, "_APP_MUTEX_HANDLE", None),
            patch.object(app, "APP_SHUTDOWN_TOKEN", ""),
            patch.object(app, "initialize_db"),
            patch.object(app, "ThreadingHTTPServer", return_value=server) as factory,
            patch.object(app, "_app_network_url", return_value=url),
            patch.object(app, "_write_runtime_state") as write_state,
            patch.object(app, "_remove_runtime_state"),
            patch.object(app, "_stop_dhan_callback_server"),
            patch.object(app, "_start_tray", return_value=None) as tray,
            patch.object(app.threading, "Thread"),
            patch.object(app.threading, "Timer") as timer,
            patch.object(app.webbrowser, "open") as browser,
        ):
            self.assertEqual(app.main(), 0)
            timer.call_args.args[1]()
        factory.assert_called_once_with(("0.0.0.0", app.DEFAULT_APP_PORT), app.AppHandler)
        self.assertTrue(write_state.call_args.kwargs["lan_access"])
        browser.assert_called_once_with(url)
        self.assertEqual(tray.call_args.args[0], url)
        server.server_close.assert_called_once()

    def test_network_second_launch_probes_locally_but_opens_lan_url(self) -> None:
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b"<title>Kryllix Trade</title>"
        with (
            patch.object(
                app, "_read_runtime_state",
                return_value={"port": 43210, "lan_access": True},
            ),
            patch.object(app.urllib.request, "urlopen", return_value=response) as probe,
            patch.object(app, "_app_network_url", return_value="http://192.168.29.32:43210/"),
            patch.object(app.webbrowser, "open") as browser,
        ):
            self.assertEqual(app._open_running_app(), "http://192.168.29.32:43210/")
        probe.assert_called_once_with("http://127.0.0.1:43210/", timeout=1)
        browser.assert_called_once_with("http://192.168.29.32:43210/")

    def test_second_launch_opens_the_existing_app_url(self) -> None:
        runtime_path = Path(self.temp_dir.name) / "runtime.json"
        runtime_path.write_text(
            json.dumps({"pid": os.getpid(), "port": 43210, "token": "test-token"}),
            encoding="utf-8",
        )
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = (
            b"<html><title>Kryllix Trade</title></html>"
        )

        with (
            patch.object(app, "RUNTIME_PATH", runtime_path),
            patch.object(app.urllib.request, "urlopen", return_value=response) as urlopen,
            patch.object(app.webbrowser, "open") as browser_open,
        ):
            opened_url = app._open_running_app(timeout=0.1)

        self.assertEqual(opened_url, "http://127.0.0.1:43210/")
        urlopen.assert_called_once_with(opened_url, timeout=1)
        browser_open.assert_called_once_with(opened_url)

    def test_shutdown_waits_for_app_and_onefile_bootstrap_process(self) -> None:
        runtime_path = Path(self.temp_dir.name) / "runtime.json"
        runtime_path.write_text(
            json.dumps({"pid": 12345, "port": 43210, "token": "test-token"}),
            encoding="utf-8",
        )
        response = MagicMock()
        response.__enter__.return_value.status = 200

        with (
            patch.object(app, "RUNTIME_PATH", runtime_path),
            patch.object(app, "_running_app_bootstrap_pid", return_value=12346),
            patch.object(app.urllib.request, "urlopen", return_value=response),
            patch.object(app, "_wait_for_process_exit") as wait_for_exit,
        ):
            app._request_running_app_shutdown()

        self.assertEqual(
            wait_for_exit.call_args_list,
            [call(12345), call(12346)],
        )

    def test_duplicate_app_entry_routes_to_existing_url_without_starting_server(self) -> None:
        existing_url = "http://127.0.0.1:43210/"
        with (
            patch.object(app.os, "name", "nt"),
            patch.object(app, "_acquire_app_mutex", return_value=None),
            patch.object(app, "_open_running_app", return_value=existing_url) as open_app,
            patch.object(app.sys, "argv", ["KryllixTrade.exe"]),
        ):
            result = app.main()

        self.assertEqual(result, 0)
        open_app.assert_called_once_with()

    def test_holiday_json_parser_reads_cash_market_trading_dates(self) -> None:
        payload = {
            "CM": [
                {"tradingDate": "19-Nov-2026", "description": "Exchange holiday"}
            ],
            "FO": [
                {"tradingDate": "20-Nov-2026", "description": "Other segment date"}
            ],
        }

        self.assertEqual(
            app._parse_holiday_content(
                json.dumps(payload).encode("utf-8"), "application/json"
            ),
            [("2026-11-19", "Exchange holiday")],
        )

    def test_holiday_json_parser_reads_exchange_calendar_closures_only(self) -> None:
        payload = {"status": "success", "data": [
            {"date": "2026-12-25", "description": "Christmas", "holiday_type": "TRADING_HOLIDAY",
             "closed_exchanges": ["NSE", "NFO", "BSE"], "open_exchanges": []},
            {"date": "2026-11-08", "description": "Muhurat", "holiday_type": "SPECIAL_TIMING",
             "closed_exchanges": ["CDS"], "open_exchanges": [{"exchange": "NSE"}]},
            {"date": "2026-02-19", "description": "Settlement", "holiday_type": "SETTLEMENT_HOLIDAY",
             "closed_exchanges": ["CDS", "BCD"], "open_exchanges": [{"exchange": "NSE"}]},
        ]}
        self.assertEqual(
            app._parse_holiday_content(json.dumps(payload).encode(), "application/json"),
            [("2026-12-25", "Christmas")],
        )

    def test_holiday_sync_falls_back_when_nse_blocks_the_default_source(self) -> None:
        blocked = app.RequestError("Could not initialize the NSE holiday API session: HTTP Error 403: Forbidden")
        calls = []

        def fetch(url: str) -> list[tuple[str, str]]:
            calls.append(url)
            if url == app.HOLIDAY_SOURCE:
                raise blocked
            return [("2026-12-25", "Christmas")]

        with patch.object(app, "fetch_holidays", side_effect=fetch):
            result = app.sync_holidays(self.db_path)
        self.assertEqual(calls, [app.HOLIDAY_SOURCE, app.HOLIDAY_FALLBACK_SOURCE])
        self.assertEqual(result["source"], "API: api.upstox.com")
        with app.connect_db(self.db_path) as db:
            self.assertEqual(db.execute(
                "SELECT source FROM holidays WHERE holiday_date = '2026-12-25'"
            ).fetchone()[0], "API: api.upstox.com")

        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('holiday_source_url', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (json.dumps("https://example.com/holidays.json"),),
            )
        calls.clear()
        with patch.object(app, "fetch_holidays", side_effect=app.RequestError("custom failed")):
            with self.assertRaisesRegex(app.RequestError, "custom failed"):
                app.sync_holidays(self.db_path)

    def test_holiday_sync_replaces_old_feed_data_but_keeps_manual_dates(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.upsert_holiday(
                db, {"date": "2026-12-31", "description": "Manual date"}
            )
            app.upsert_holiday(
                db,
                {"date": "2026-01-15", "description": "Old NSE date"},
                source="NSE",
            )
        with patch.object(
            app, "fetch_holidays", return_value=[("2027-01-01", "New Year")]
        ):
            result = app.sync_holidays(self.db_path)

        with app.connect_db(self.db_path) as db:
            holidays = {
                row["holiday_date"]: row["source"]
                for row in db.execute("SELECT holiday_date, source FROM holidays")
            }
        self.assertEqual(result["count"], 1)
        self.assertEqual(holidays["2027-01-01"], "API: www.nseindia.com")
        self.assertEqual(holidays["2026-12-31"], "manual")
        self.assertNotIn("2026-01-15", holidays)

    def test_revoke_dhan_credentials_deletes_only_credential_row(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO dhan_credentials (credential_id, encrypted_payload, updated_at)
                VALUES (1, ?, '2026-11-19T00:00:00+05:30')
                """,
                (b"encrypted",),
            )
            app._revoke_dhan_credentials(db)
            remaining = db.execute(
                "SELECT COUNT(*) FROM dhan_credentials"
            ).fetchone()[0]
            market_data_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'daily_bars'"
            ).fetchone()

        self.assertEqual(remaining, 0)
        self.assertIsNotNone(market_data_table)

    def test_uninstall_data_cleanup_removes_only_the_application_database(self) -> None:
        data_dir = Path(self.temp_dir.name) / "app-data"
        database = data_dir / "kryllix.sqlite3"
        app.initialize_db(database)
        preserved_file = data_dir / "user-file.txt"
        preserved_file.write_text("keep", encoding="utf-8")

        with patch.object(app, "DB_PATH", database), patch.object(app, "DATA_DIR", data_dir):
            app._uninstall_cleanup(clear_data=True, clear_dhan_credentials=True)

        self.assertFalse(database.exists())
        self.assertEqual(preserved_file.read_text(encoding="utf-8"), "keep")
        self.assertTrue(data_dir.exists())

    def test_backup_restore_migrates_sessions_without_dhan_credentials(self) -> None:
        self.save_market_sample()
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO dhan_credentials (credential_id, encrypted_payload, updated_at)
                VALUES (1, ?, '2026-11-19T00:00:00+05:30')
                """,
                (b"machine-bound-secret",),
            )
            db.execute(
                """
                INSERT INTO app_license (license_id, encrypted_payload, updated_at)
                VALUES (1, ?, '2026-11-19T00:00:00+05:30')
                """,
                (b"machine-bound-license",),
            )
            app.upsert_holiday(
                db, {"date": "2026-12-25", "description": "Christmas"}
            )

        backup_path = app._create_database_backup(self.db_path)
        try:
            with app.connect_db(backup_path) as db:
                credential_count = db.execute(
                    "SELECT COUNT(*) FROM dhan_credentials"
                ).fetchone()[0]
                license_count = db.execute(
                    "SELECT COUNT(*) FROM app_license"
                ).fetchone()[0]
            restored_path = Path(self.temp_dir.name) / "restored.sqlite3"
            app.initialize_db(restored_path)
            with app.connect_db(restored_path) as db:
                app.add_or_update_bar(
                    db, {"date": "2026-01-02", "high": 200, "low": 180}
                )
            preview_key = app._session_state_key(restored_path, "2026-11-20")
            with app.SESSION_PREVIEW_LOCK:
                app.SESSION_PREVIEWS[preview_key] = {
                    "session_date": "2026-11-20",
                    "data_as_of": "2026-11-19",
                }

            result = app._restore_database_backup(
                backup_path.read_bytes(), restored_path
            )
            with app.connect_db(restored_path) as db:
                bars = {
                    row["session_date"]
                    for row in db.execute("SELECT session_date FROM daily_bars")
                }
                credentials = db.execute(
                    "SELECT COUNT(*) FROM dhan_credentials"
                ).fetchone()[0]
                holiday = db.execute(
                    "SELECT description FROM holidays WHERE holiday_date = '2026-12-25'"
                ).fetchone()
        finally:
            backup_path.unlink(missing_ok=True)

        self.assertEqual(credential_count, 0)
        self.assertEqual(license_count, 0)
        self.assertEqual(result, {"ok": True, "credentials_included": False})
        self.assertEqual(bars, {"2026-11-18", "2026-11-17"})
        self.assertEqual(credentials, 0)
        self.assertEqual(holiday["description"], "Christmas")
        self.assertIsNone(app._get_session_preview(restored_path, "2026-11-20"))

    def test_restore_rejects_non_sqlite_file_without_changing_database(self) -> None:
        self.save_market_sample()

        with self.assertRaisesRegex(app.RequestError, "not a SQLite backup"):
            app._restore_database_backup(b"not a database", self.db_path)

        with app.connect_db(self.db_path) as db:
            bar_count = db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]
        self.assertEqual(bar_count, 2)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI is required")
    def test_dhan_credentials_are_protected_at_rest(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.save_dhan_credentials(
                db,
                {
                    "client_id": "1234567890",
                    "api_key": "test-key",
                    "api_secret": "test-secret",
                },
            )
            credentials = app._load_dhan_credentials(db)
            credentials["access_token"] = "saved-token"
            credentials["access_token_expiry"] = "2030-01-01T00:00:00+05:30"
            app._save_dhan_credentials(db, credentials)
            raw = db.execute(
                "SELECT encrypted_payload FROM dhan_credentials WHERE credential_id = 1"
            ).fetchone()["encrypted_payload"]
            restored = app._load_dhan_credentials(db)

        self.assertNotIn(b"test-key", raw)
        self.assertNotIn(b"test-secret", raw)
        self.assertEqual(restored["api_key"], "test-key")
        self.assertEqual(restored["api_secret"], "test-secret")
        self.assertEqual(restored["access_token"], "saved-token")

    def test_session_date_uses_today_before_cutoff_and_skips_holidays(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.upsert_holiday(
                db, {"date": "2026-11-19", "description": "Exchange holiday"}
            )
            status = app._automation_status(
                db, datetime(2026, 11, 18, 15, 44, tzinfo=app.IST)
            )

        self.assertEqual(status["preferred_session_date"], "2026-11-18")
        self.assertFalse(status["cutoff_reached"])
        with self.assertRaisesRegex(app.RequestError, "Dhan client ID"):
            app._create_next_trade_session(
                self.db_path, datetime(2026, 11, 18, 15, 44, tzinfo=app.IST)
            )

    def test_missed_after_close_session_can_be_completed_before_open(self) -> None:
        scheduled = app._scheduled_session_dates(
            datetime(2026, 11, 19, 8, 30, tzinfo=app.IST), set()
        )

        self.assertEqual(scheduled, (date(2026, 11, 19), date(2026, 11, 18)))

    def test_scheduled_session_uses_current_date_before_cutoff(self) -> None:
        for current in (
            datetime(2026, 11, 19, 9, 15, tzinfo=app.IST),
            datetime(2026, 11, 19, 12, 0, tzinfo=app.IST),
            datetime(2026, 11, 19, 15, 44, tzinfo=app.IST),
        ):
            with self.subTest(current=current):
                self.assertEqual(
                    app._scheduled_session_dates(current, set()),
                    (date(2026, 11, 19), date(2026, 11, 18)),
                )
        self.assertEqual(
            app._scheduled_session_dates(
                datetime(2026, 11, 19, 15, 45, tzinfo=app.IST), set()
            ),
            (date(2026, 11, 20), date(2026, 11, 19)),
        )

    def test_session_cutoff_is_configurable_and_validated(self) -> None:
        with app.connect_db(self.db_path) as db:
            saved = app.update_strategy_settings(
                db, {"session_cutoff_time": "14:30"}
            )
            status_before = app._automation_status(
                db, datetime(2026, 11, 19, 14, 29, tzinfo=app.IST)
            )
            status_after = app._automation_status(
                db, datetime(2026, 11, 19, 14, 30, tzinfo=app.IST)
            )
            with self.assertRaisesRegex(app.RequestError, "03:00"):
                app.update_strategy_settings(
                    db, {"session_cutoff_time": "02:30"}
                )

        self.assertEqual(saved["session_cutoff_time"], "14:30")
        self.assertEqual(status_before["preferred_session_date"], "2026-11-19")
        self.assertFalse(status_before["cutoff_reached"])
        self.assertEqual(status_after["preferred_session_date"], "2026-11-20")
        self.assertTrue(status_after["cutoff_reached"])
        self.assertEqual(status_after["session_cutoff_time"], "14:30")
        self.assertEqual(status_after["cutoff_ist"], "14:30")
        for value in ("03:00", "00:00", "02:00"):
            with self.subTest(value=value):
                self.assertEqual(
                    app._parse_session_cutoff(value).strftime("%H:%M"), value
                )

    def test_overnight_session_cutoff_changes_date_at_the_configured_boundary(self) -> None:
        self.assertEqual(
            app._scheduled_session_dates(
                datetime(2026, 11, 19, 1, 59, tzinfo=app.IST),
                set(),
                datetime.strptime("02:00", "%H:%M").time(),
            ),
            (date(2026, 11, 19), date(2026, 11, 18)),
        )
        self.assertEqual(
            app._scheduled_session_dates(
                datetime(2026, 11, 19, 2, 0, tzinfo=app.IST),
                set(),
                datetime.strptime("02:00", "%H:%M").time(),
            ),
            (date(2026, 11, 20), date(2026, 11, 19)),
        )
        self.assertEqual(
            app._scheduled_session_dates(
                datetime(2026, 11, 19, 2, 59, tzinfo=app.IST),
                set(),
                datetime.strptime("03:00", "%H:%M").time(),
            ),
            (date(2026, 11, 19), date(2026, 11, 18)),
        )
        self.assertEqual(
            app._scheduled_session_dates(
                datetime(2026, 11, 19, 3, 0, tzinfo=app.IST),
                set(),
                datetime.strptime("03:00", "%H:%M").time(),
            ),
            (date(2026, 11, 20), date(2026, 11, 19)),
        )

    def test_live_test_availability_is_limited_to_market_hours(self) -> None:
        self.assertFalse(
            app._live_test_can_start(datetime(2026, 11, 19, 9, 14, tzinfo=app.IST))
        )
        self.assertTrue(
            app._live_test_can_start(datetime(2026, 11, 19, 9, 15, tzinfo=app.IST))
        )
        self.assertTrue(
            app._live_test_can_start(datetime(2026, 11, 19, 15, 29, tzinfo=app.IST))
        )
        self.assertFalse(
            app._live_test_can_start(datetime(2026, 11, 19, 15, 30, tzinfo=app.IST))
        )
        real_datetime = app.datetime

        class FixedAfterClose(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 19, 20, 25, tzinfo=app.IST)

        with app.connect_db(self.db_path) as db, patch.object(
            app, "datetime", FixedAfterClose
        ):
            payload = app._live_test_payload(db)

        self.assertEqual(payload["status"], "not_started")
        self.assertFalse(payload["can_start"])
        self.assertFalse(payload["market_open"])
        self.assertEqual(payload["today"], "2026-11-19")

    def test_live_test_waits_until_gap_check_is_complete(self) -> None:
        day = date(2026, 11, 19)
        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, expiries_json)
                VALUES ('2026-11-19', '2026-11-18', '2026-11-18T16:00:00+05:30',
                        'complete', '[]')
                """
            )
            app._ensure_gap_scenario_rows(
                db, day.isoformat(), datetime(2026, 11, 19, 9, 15, tzinfo=app.IST)
            )

        real_datetime = app.datetime

        class BeforeWindowEnd(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 19, 9, 29, tzinfo=app.IST)

        with app.connect_db(self.db_path) as db, patch.object(
            app, "datetime", BeforeWindowEnd
        ):
            payload = app._live_test_payload(db)
        self.assertFalse(payload["can_start"])
        self.assertEqual(payload["gap_check_status"], "waiting")

        with app.connect_db(self.db_path) as db:
            db.execute(
                """
                UPDATE session_gap_scenarios SET status = 'not_triggered'
                WHERE session_date = '2026-11-19'
                """
            )

        class AfterWindowEnd(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 19, 9, 31, tzinfo=app.IST)

        with app.connect_db(self.db_path) as db, patch.object(
            app, "datetime", AfterWindowEnd
        ):
            payload = app._live_test_payload(db)
        self.assertTrue(payload["can_start"])
        self.assertEqual(payload["gap_check_status"], "ready")

    def test_automatic_dhan_session_fetches_bars_chain_and_option_history(self) -> None:
        def epoch(day: int, minute: int = 0) -> int:
            return int(datetime(2026, 11, day, 12, minute, tzinfo=app.IST).timestamp())

        option_chain = {
            f"{strike:.6f}": {
                "pe": {
                    "security_id": f"PE-{strike}",
                    "last_price": 300 if strike == 25550 else 1,
                    "oi": 50000 if strike == 25550 else 0,
                },
                "ce": {"security_id": f"CE-{strike}", "last_price": 1, "oi": 0},
            }
            for strike in range(25100, 25600, 50)
        }
        intraday_requests: list[dict[str, object]] = []
        option_history_requests: list[dict[str, object]] = []

        class FakeDhan:
            def __init__(self, credentials: dict[str, str]):
                self.credentials = credentials

            def verify_profile(self) -> dict[str, str]:
                return {"dhanClientId": "1234567890", "dataPlan": "Active"}

            def post(self, path: str, payload: dict[str, object]) -> dict[str, object]:
                if path == "/charts/historical" and payload["securityId"] == "13":
                    return {
                        "timestamp": [epoch(18)],
                        "high": [25501.35],
                        "low": [25267.3],
                    }
                if path == "/charts/intraday":
                    intraday_requests.append(payload)
                    if payload["securityId"] != "13":
                        option_history_requests.append(payload)
                        return {
                            "timestamp": [epoch(19)],
                            "open": [300], "close": [300],
                            "high": [390],
                            "low": [240],
                        }
                    return {
                        "timestamp": [epoch(19), epoch(19, 1)],
                        "open": [25200, 25200], "close": [25200, 25200],
                        "high": [25390.8, 25395],
                        "low": [25141.8, 25135],
                    }
                if path == "/charts/historical":
                    return {
                        "timestamp": [epoch(18)],
                        "high": [400],
                        "low": [250],
                    }
                if path == "/optionchain/expirylist":
                    return {"data": ["2026-11-24"]}
                if path == "/optionchain":
                    return {"data": {"oc": option_chain}}
                raise AssertionError(f"Unexpected Dhan route {path}")

        with patch.object(
            app,
            "_load_dhan_credentials",
            return_value={
                "client_id": "1234567890",
                "api_key": "test-key",
                "api_secret": "test-secret",
                "access_token": "saved-token",
                "access_token_expiry": "2030-01-01T00:00:00+05:30",
            },
        ), \
                patch.object(app, "DhanApi", FakeDhan):
            result = app.create_next_trade_session(
                self.db_path, datetime(2026, 11, 19, 15, 45, tzinfo=app.IST)
            )

        self.assertEqual(result["session_date"], "2026-11-20")
        self.assertEqual(result["data_as_of"], "2026-11-19")
        self.assertEqual(result["status"], "preview")
        self.assertEqual(intraday_requests[0], {
            "securityId": "13",
            "exchangeSegment": "IDX_I",
            "instrument": "INDEX",
            "interval": 1,
            "oi": False,
            "fromDate": "2026-11-19 00:00:00",
            "toDate": "2026-11-20 00:00:00",
        })
        self.assertEqual(option_history_requests, [{
            "securityId": "PE-25550",
            "exchangeSegment": "NSE_FNO",
            "instrument": "OPTIDX",
            "interval": 1,
            "oi": False,
            "fromDate": "2026-11-19 00:00:00",
            "toDate": "2026-11-20 00:00:00",
        }])
        self.assertEqual(result["bars"][1]["high"], 25395)
        self.assertEqual(result["bars"][1]["low"], 25135)
        with app.connect_db(self.db_path) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM trade_sessions").fetchone()[0], 0
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0], 0
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM session_option_quotes").fetchone()[0],
                0,
            )
            dashboard = app._build_dashboard(
                db,
                date(2026, 11, 20),
                preview=app._get_session_preview(self.db_path, "2026-11-20"),
                preview_history=app._list_session_previews(self.db_path),
            )
        self.assertEqual(dashboard["trade_session"]["status"], "preview")
        self.assertEqual(dashboard["session_history"][0]["status"], "preview")
        self.assertEqual(
            [bar["date"] for bar in dashboard["market"]["bars"]],
            ["2026-11-19", "2026-11-18"],
        )
        recommendation = dashboard["recommendations"]["PUT"]
        self.assertEqual(recommendation["expiry"], "2026-11-24")
        self.assertEqual(recommendation["strike"], 25550)
        self.assertEqual(recommendation["premium"], 240)
        quote = next(
            item for item in dashboard["quotes"] if item["security_id"] == "PE-25550"
        )
        self.assertEqual(quote["high_2d"], 400)
        self.assertEqual(quote["low_2d"], 240)

        saved = app.save_next_trade_session(self.db_path, "2026-11-20")
        self.assertEqual(saved["status"], "complete")
        self.assertEqual(saved["session_date"], "2026-11-20")
        with app.connect_db(self.db_path) as db:
            dashboard = app._build_dashboard(db, date(2026, 11, 20))
        self.assertEqual(dashboard["trade_session"]["status"], "complete")
        self.assertEqual(dashboard["session_history"][0]["status"], "saved")
        self.assertEqual(dashboard["recommendations"]["PUT"], recommendation)
        repeated_save = app.save_next_trade_session(self.db_path, "2026-11-20")
        self.assertTrue(repeated_save["already_exists"])
        self.assertEqual(repeated_save["status"], "complete")
        with app.connect_db(self.db_path) as db:
            cutoff_history = app._automation_history_payload(db)["cutoff"]
        self.assertEqual(
            [(event["action"], event["outcome"], event["trigger"]) for event in reversed(cutoff_history)],
            [
                ("session_generated", "success", "manual"),
                ("holdings_recalculated", "skipped", "manual"),
                ("session_saved", "success", "manual"),
            ],
        )

    def test_missing_latest_nifty_candle_reports_latest_data_and_saves_no_partial_session(self) -> None:
        def epoch(day: int) -> int:
            return int(datetime(2026, 11, day, 12, tzinfo=app.IST).timestamp())

        class FakeDhan:
            def __init__(self, credentials: dict[str, str]):
                self.credentials = credentials

            def verify_profile(self) -> dict[str, str]:
                return {"dhanClientId": "1234567890", "dataPlan": "Active"}

            def post(self, path: str, payload: dict[str, object]) -> dict[str, object]:
                if path == "/charts/historical":
                    return {
                        "timestamp": [epoch(17)],
                        "high": [25501.35],
                        "low": [25267.3],
                    }
                if path == "/charts/intraday":
                    return {
                        "timestamp": [],
                        "high": [],
                        "low": [],
                    }
                raise AssertionError(f"Unexpected Dhan route {path}")

        with patch.object(
            app,
            "_load_dhan_credentials",
            return_value={
                "client_id": "1234567890",
                "api_key": "test-key",
                "api_secret": "test-secret",
                "access_token": "saved-token",
                "access_token_expiry": "2030-01-01T00:00:00+05:30",
            },
        ), patch.object(app, "DhanApi", FakeDhan):
            with self.assertRaisesRegex(
                app.DhanApiError,
                r"no NIFTY daily candle for 2026-11-18.*Latest candle returned on or before that date: 2026-11-17.*1-minute NIFTY fallback also returned no candles.*retries automatically.*valid Dhan authorization",
            ):
                app._create_next_trade_session(
                    self.db_path, datetime(2026, 11, 18, 15, 45, tzinfo=app.IST)
                )

        with app.connect_db(self.db_path) as db:
            session = db.execute(
                "SELECT status, error_message FROM trade_sessions WHERE session_date = ?",
                ("2026-11-19",),
            ).fetchone()
            bar_count = db.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]

        self.assertIsNone(session)
        self.assertEqual(bar_count, 0)


def _buy_candles(day: date, prices: list[tuple[float, float, float, float]], start=(9, 15)) -> list[dict]:
    """One-minute candles from `start`; each tuple is (open, high, low, close)."""
    opening = datetime(day.year, day.month, day.day, *start, tzinfo=app.IST)
    candles = []
    for index, (open_, high, low, close) in enumerate(prices):
        moment = opening + timedelta(minutes=index)
        candles.append({
            "timestamp": int(moment.timestamp()), "time": moment.isoformat(timespec="seconds"),
            "open": open_, "high": high, "low": low, "close": close, "volume": 1,
        })
    return candles


class BuyingStrategyTests(unittest.TestCase):
    """NIFTY 2-Day Premium BUY, using the worked example in req/option-buying.xlsx."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        app.initialize_db(self.db_path)
        app._set_license_state(active=True, message="Test license active.")
        self.addCleanup(buying.clear_previews, str(self.db_path.expanduser().resolve()))

    def test_strikes_and_levels_match_the_workbook(self) -> None:
        strikes = buying.buffered_strikes(26142.05, 25840.2, 0.15, 50)
        self.assertEqual((strikes["CALL"], strikes["PUT"]), (26200.0, 25800.0))
        self.assertAlmostEqual(strikes["call_buffered"], 26181.263, places=3)
        self.assertEqual(buying.buffered_strikes(26150, 25850.0, 0, 50)["CALL"], 26150.0)

        call = buying.compute_levels(212.8, 74, buying.rules_for_week(buying.RULES, "current"))
        self.assertEqual(call, {
            "entry": 234.08, "target": 374.53, "main_stop": 93.63,
            "trailing_stop": 66.6, "stop_loss": 93.63,
        })
        put = buying.compute_levels(158.8, 63.2, buying.rules_for_week(buying.RULES, "current"))
        self.assertEqual((put["entry"], put["stop_loss"]), (174.68, 69.87))
        # A TSL above the MSL becomes the stop loss (the smaller loss).
        tight = buying.compute_levels(100, 95, buying.rules_for_week(buying.RULES, "next"))
        self.assertEqual((tight["main_stop"], tight["trailing_stop"], tight["stop_loss"]), (58.85, 88.35, 88.35))
        self.assertEqual(buying.rules_for_week(buying.RULES, "next")["gap_pct"], 7)

    def test_contract_week_follows_the_weekday_and_holidays(self) -> None:
        cases = {
            date(2026, 12, 10): ("current", date(2026, 12, 15)),  # Thursday
            date(2026, 12, 11): ("current", date(2026, 12, 15)),  # Friday
            date(2026, 12, 9): ("current", date(2026, 12, 15)),  # Wednesday
            date(2026, 12, 14): ("next", date(2026, 12, 22)),  # Monday
            date(2026, 12, 15): ("next", date(2026, 12, 22)),  # Tuesday (expiry day)
        }
        for trade_date, (week, expiry) in cases.items():
            self.assertEqual(buying.contract_week(trade_date), week, trade_date)
            self.assertEqual(buying.nominal_expiry(trade_date, set()), expiry, trade_date)
        # A Tuesday holiday moves the expiry back to Monday.
        self.assertEqual(buying.nominal_expiry(date(2026, 12, 14), {date(2026, 12, 22)}), date(2026, 12, 21))
        listed = [date(2026, 12, 15), date(2026, 12, 21)]
        self.assertEqual(buying.pick_expiry(date(2026, 12, 14), {date(2026, 12, 22)}, listed), date(2026, 12, 21))
        with self.assertRaises(app.DhanApiError):
            buying.pick_expiry(date(2026, 12, 14), set(), [date(2026, 12, 15)])

    def _hold(self, days, **overrides) -> dict:
        params = dict(
            entry=110, target=160, stop=80, main_stop=80, tsl_pct=10, gap_pct=10, lot_size=75,
            entry_start=datetime_time(9, 30), session_over=True,
            prior_lows={date(2026, 12, 8): 95.0, date(2026, 12, 9): 100.0},
        )
        params.update(overrides)
        return buying.simulate_holding(days, **params)

    def test_buy_breakout_enters_on_cross_and_exits_on_target_or_stop(self) -> None:
        day = date(2026, 12, 10)
        quiet = [(100, 101, 99, 100)] * 15  # 09:15-09:29 never fills before the start time

        def run(path: list[tuple[float, float, float, float]], **kwargs) -> dict:
            return self._hold([(day, _buy_candles(day, quiet + path))], **kwargs)

        target = run([(105, 112, 104, 111), (111, 165, 110, 160)])
        self.assertEqual((target["status"], target["exit_reason"]), ("closed", "Target"))
        self.assertEqual((target["entry_price"], target["exit_price"]), (110, 160))
        self.assertEqual((target["pnl_points"], target["pnl"]), (50, 3750))

        stopped = run([(105, 112, 104, 111), (111, 112, 70, 75)])
        self.assertEqual(stopped["exit_reason"], "Stop loss")
        self.assertEqual(stopped["pnl_points"], -30)

        # The crossing candle's own low may precede the fill, so it cannot stop the entry out.
        crossing = run([(105, 112, 70, 111), (111, 120, 100, 115)])
        self.assertEqual((crossing["status"], crossing["pnl_points"]), ("open", 5))

        self.assertEqual(run([(100, 101, 99, 100), (120, 125, 119, 121)])["entry_price"], 110)
        already_above = self._hold([(day, _buy_candles(day, [(120, 125, 119, 121)] * 15 + [(121, 130, 120, 125)] * 3))])
        self.assertEqual(already_above["status"], "not_entered")
        self.assertEqual(run([(100, 101, 99, 100)], session_over=False)["status"], "waiting")
        # A holding is carried, not closed at the end of the session.
        held = run([(105, 112, 104, 111), (111, 130, 100, 125)])
        self.assertEqual((held["status"], held["pnl_points"]), ("open", 15))

        # A stop loss is never executed before 09:30; a target is.
        early = _buy_candles(day, [(105, 112, 70, 111), (111, 112, 70, 75)] + [(75, 76, 70, 75)] * 14 + [(75, 76, 70, 75)])
        paused = self._hold([(day, early)], entry_start=datetime_time(9, 15))
        self.assertEqual(paused["exit_time"][11:16], "09:30")
        self.assertEqual(paused["exit_reason"], "Stop loss")

    def test_holdings_follow_the_daily_tsl_and_gap_up_down_rules(self) -> None:
        day1, day2 = date(2026, 12, 10), date(2026, 12, 11)
        quiet = [(100, 101, 99, 100)] * 15
        first = _buy_candles(day1, quiet + [(105, 112, 104, 111), (111, 115, 100, 112)])

        # Open at the end of day 1: the stop for the next session is max(80, MSL 80, 99 x 0.9).
        carried = self._hold([(day1, first)])
        self.assertEqual((carried["status"], carried["trailing_stop"], carried["stop"]), ("open", 89.1, 89.1))

        flat = [(112, 113, 111, 112)] * 16
        stopped = self._hold([(day1, first), (day2, _buy_candles(day2, flat + [(112, 113, 88, 90)]))])
        self.assertEqual((stopped["exit_reason"], stopped["exit_price"]), ("Stop loss", 89.1))
        self.assertAlmostEqual(stopped["pnl"], (89.1 - 110) * 75)
        self.assertEqual(stopped["exit_time"][:10], "2026-12-11")

        gap_up = self._hold([(day1, first), (day2, _buy_candles(day2, [(170, 175, 169, 172)] * 3))])
        self.assertEqual((gap_up["exit_reason"], gap_up["exit_price"], gap_up["market_exit"]), ("Market exit", 170, True))
        self.assertEqual(gap_up["pnl"], 60 * 75)

        # Gap down: the stop becomes window low x (1 - gap %) from 09:30 and is then used.
        down = [(80, 82, 60, 70)] + [(70, 72, 65, 70)] * 14 + [(70, 72, 56, 60), (60, 62, 50, 55)]
        gap_down = self._hold([(day1, first), (day2, _buy_candles(day2, down))])
        self.assertEqual((gap_down["exit_reason"], gap_down["exit_price"]), ("Stop loss", 54.0))
        self.assertEqual(gap_down["exit_time"][11:16], "09:31")
        self.assertEqual(gap_down["stop_adjustments"][0]["stop"], 54.0)
        self.assertEqual(gap_down["stop_adjustments"][0]["reason"], "gap_down")
        self.assertEqual((gap_down["planned_stop"], gap_down["stop_adjusted"]), (80, True))

        expired = self._hold([(day1, first), (day2, _buy_candles(day2, flat))], expiry=day2)
        self.assertEqual((expired["exit_reason"], expired["exit_price"], expired["pnl"]), ("Expired", 112, 150))

        self.assertEqual(buying.trailing_candidate({day1: 120.0}, day2, 10), None)
        self.assertEqual(buying.gap_trigger(234.08, 235.0), (235, False))
        self.assertEqual(buying.gap_trigger(234.08, 236.0), (235, True))

    def test_buy_rebased_stop_is_kept_until_a_higher_tsl_or_another_rebase(self) -> None:
        day1, day2, day3 = date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 14)
        quiet = [(100, 101, 99, 100)] * 15
        first = _buy_candles(day1, quiet + [(105, 112, 104, 111), (111, 115, 100, 112)])
        down = [(80, 82, 60, 70)] + [(70, 72, 65, 70)] * 15
        days = [(day1, first), (day2, _buy_candles(day2, down))]

        # MSL 80 must not pull the re-based 54 back up, today or before the next session.
        held = self._hold(days)
        self.assertEqual((held["status"], held["stop"]), ("open", 54.0))
        flat = [(70, 72, 65, 70)] * 16
        carried = self._hold(days + [(day3, _buy_candles(day3, flat))])
        self.assertEqual((carried["status"], carried["stop"]), ("open", 54.0))

        # A window reaching the new stop re-bases it again.
        again = [(50, 52, 40, 45)] + [(45, 47, 42, 45)] * 15
        rebased = self._hold(days + [(day3, _buy_candles(day3, again))])
        self.assertEqual((rebased["status"], rebased["stop"]), ("open", 36.0))
        self.assertEqual([item["stop"] for item in rebased["stop_adjustments"]], [54.0, 36.0])

    def _generate(self, now: datetime, call_oi: int = 120000) -> dict:
        history = {
            "13": {date(2026, 12, 8): {"high": 26142.05, "low": 25873.25},
                   date(2026, 12, 9): {"high": 26041.85, "low": 25840.2}},
            "111": {date(2026, 12, 8): {"high": 212.8, "low": 99.45},
                    date(2026, 12, 9): {"high": 148.75, "low": 74.0}},
            "222": {date(2026, 12, 8): {"high": 158.8, "low": 63.2},
                    date(2026, 12, 9): {"high": 140.9, "low": 85.7}},
        }
        chain = {
            f"{strike:.6f}": {
                "ce": {"security_id": 111 if strike == 26200 else 1000 + int(strike),
                       "last_price": 150.5, "oi": call_oi, "implied_volatility": 12.5},
                "pe": {"security_id": 222 if strike == 25800 else 2000 + int(strike),
                       "last_price": 90.25, "oi": 80000, "implied_volatility": 13.5},
            }
            for strike in range(25500, 26500, 50)
        }
        with (
            patch.object(app, "DB_PATH", self.db_path),
            patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "token"}),
            patch.object(app, "_dhan_auto_authorization_configured", return_value=True),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(app, "_load_profile"),
            patch.object(app, "_dhan_daily_candles", side_effect=lambda api, **kw: dict(history[str(kw["security_id"])])),
            patch.object(app, "_expiry_dates", return_value=[date(2026, 12, 15), date(2026, 12, 22)]),
            patch.object(app, "_option_chain", return_value=chain),
            patch.object(app, "_resolve_contract_lot_sizes", return_value={"111": 75, "222": 75}),
            patch.object(buying.time, "sleep"),
        ):
            return buying.generate_session(self.db_path, now)

    def test_generate_preview_then_save_and_show_on_the_dashboard(self) -> None:
        plan = self._generate(datetime(2026, 12, 9, 16, 0, tzinfo=app.IST))  # after the 15:45 cutoff
        self.assertEqual((plan["session_date"], plan["data_as_of"], plan["status"]), ("2026-12-10", "2026-12-09", "preview"))
        self.assertEqual((plan["weekday"], plan["contract_week"], plan["expiry"]), ("Thursday", "current", "2026-12-15"))
        self.assertEqual(plan["strikes"], {"CALL": 26200.0, "PUT": 25800.0})
        call, put = plan["legs"]["CALL"], plan["legs"]["PUT"]
        self.assertEqual((call["label"], put["label"]), ("NIFTY 15 DEC 26200 CE", "NIFTY 15 DEC 25800 PE"))
        self.assertEqual((call["high_2d"], call["low_2d"]), (212.8, 74.0))
        self.assertEqual(call["levels"]["entry"], 234.08)
        self.assertEqual(put["levels"]["entry"], 174.68)
        self.assertEqual(len(plan["chain"]["CALL"]), 2 * buying.LADDER_SPAN + 1)
        self.assertTrue(plan["chain"]["CALL"][buying.LADDER_SPAN]["selected"])

        with (
            patch.object(app, "DB_PATH", self.db_path),
            patch.object(buying, "_now", return_value=datetime(2026, 12, 9, 16, 0, tzinfo=app.IST)),
        ):
            data = buying.route("GET", "/api/buying/dashboard", {"date": ["2026-12-10"]}, {})["json"]
        self.assertEqual(data["strategy"], {"id": "nifty-two-day-premium-buying", "name": "NIFTY 2-Day Premium BUY"})
        self.assertEqual((data["session_status"], data["session_history"][0]["status"]), ("preview", "preview"))
        self.assertEqual(data["schedule"]["next_session_date"], "2026-12-10")

        with (
            patch.object(app, "DB_PATH", self.db_path),
            patch.object(app, "_resolve_contract_lot_sizes", return_value={"111": 75, "222": 75}),
        ):
            self.assertFalse(buying.save_session(self.db_path, "2026-12-10")["already_exists"])
            self.assertTrue(buying.save_session(self.db_path, "2026-12-10")["already_exists"])
            data = buying.route("GET", "/api/buying/dashboard", {"date": ["2026-12-10"]}, {})["json"]
        self.assertEqual(data["session_status"], "complete")
        self.assertEqual(data["session"]["legs"]["CALL"]["lot_size"], 75)
        with app.connect_db(self.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM buy_sessions").fetchone()[0], 1)

        with patch.object(app, "DB_PATH", self.db_path):
            self.assertEqual(buying.delete_session(self.db_path, "2026-12-10"), {"deleted": "2026-12-10"})
            with self.assertRaises(app.RequestError):
                buying.delete_session(self.db_path, "2026-12-10")

    def test_open_interest_below_the_minimum_disables_that_side(self) -> None:
        plan = self._generate(datetime(2026, 12, 9, 16, 0, tzinfo=app.IST), call_oi=32499)
        call, put = plan["legs"]["CALL"], plan["legs"]["PUT"]
        self.assertEqual((call["status"], call["levels"], call["premium_bars"]), ("low_open_interest", None, []))
        self.assertIn("32,500", call["note"])
        self.assertEqual(put["status"], "ready")
        self.assertTrue(buying.meets_open_interest(32500) and not buying.meets_open_interest(None))
        self.assertEqual([record["option_type"] for record in buying._records(plan)], ["PUT"])

    def test_gap_in_regenerates_a_contract_from_the_first_15_minutes(self) -> None:
        plan = self._generate(datetime(2026, 12, 9, 16, 0, tzinfo=app.IST))
        day = date(2026, 12, 10)
        current = datetime(2026, 12, 10, 9, 32, tzinfo=app.IST)
        # Original CALL ran above its entry ceiling (235) before 09:30; NIFTY's window is 26,300-26,360.
        original = _buy_candles(day, [(200, 240, 199, 230)] * 15)
        nifty = _buy_candles(day, [(26300, 26360, 26300, 26340)] * 15)
        replacement = _buy_candles(day, [(150, 160, 149, 155)] * 15)
        chain = {
            f"{strike:.6f}": {"ce": {"security_id": 5000 + int(strike), "last_price": 160.0, "oi": 90000}}
            for strike in range(26300, 26700, 50)
        }
        history = {date(2026, 12, 8): {"high": 190.0, "low": 90.0}, date(2026, 12, 9): {"high": 150.0, "low": 80.0}}
        with (
            patch.object(buying, "_day_candles", side_effect=lambda p, a, sid, *_: original if sid == "111" else replacement),
            patch.object(buying, "_index_candles", return_value=nifty),
            patch.object(app, "_option_chain", return_value=chain),
            patch.object(app, "_dhan_daily_candles", return_value=history),
            patch.object(buying.time, "sleep"),
        ):
            status, result, error = buying.compute_gap(self.db_path, MagicMock(), plan, "CALL", day, current)
            # NIFTY 26,360 + 0.15% = 26,399.5 -> rounded up to 26,400.
            self.assertEqual((status, error), ("triggered", ""))
            leg = result["leg"]
            self.assertEqual((leg["strike"], leg["security_id"], leg["gap_generated"]), (26400.0, "31400", True))
            # Entry = 15-minute high 160 + 10%; TSL = its own 2DLL 80 - 10%; stop = max(MSL, TSL).
            self.assertEqual(leg["levels"]["entry"], 176.0)
            self.assertEqual(leg["levels"]["trailing_stop"], 72.0)
            self.assertEqual(leg["levels"]["stop_loss"], max(leg["levels"]["main_stop"], 72.0))
            self.assertEqual(result["gap_market"]["nifty_high_15m"], 26360)

            quiet = _buy_candles(day, [(200, 201, 199, 200)] * 15)
            with patch.object(buying, "_day_candles", return_value=quiet):
                self.assertEqual(buying.compute_gap(self.db_path, MagicMock(), plan, "CALL", day, current)[0], "not_triggered")
            with patch.object(buying, "_day_candles", return_value=quiet[:5]):
                self.assertEqual(buying.compute_gap(self.db_path, MagicMock(), plan, "CALL", day, current)[0], "pending")

        # The triggered scenario replaces the side in the effective plan; an unavailable one disables it.
        triggered = {"CALL": {"status": "triggered", "result": result, "error": ""}}
        effective = buying.effective_plan(plan, triggered)
        self.assertTrue(effective["legs"]["CALL"]["gap_generated"])
        self.assertTrue(buying._records(effective)[0]["gap_generated"])
        disabled = buying.effective_plan(plan, {"CALL": {
            "status": "unavailable", "result": {"triggered": True, "message": "No contract."}, "error": ""}})
        self.assertEqual((disabled["legs"]["CALL"]["levels"], disabled["legs"]["CALL"]["note"]), (None, "No contract."))
        self.assertEqual(plan["legs"]["CALL"]["levels"]["entry"], 234.08)

    def test_market_tick_saves_entries_and_reports_them(self) -> None:
        now = datetime(2026, 12, 9, 16, 0, tzinfo=app.IST)
        self._generate(now)
        with patch.object(app, "_resolve_contract_lot_sizes", return_value={"111": 75, "222": 75}):
            buying.save_session(self.db_path, "2026-12-10")
        day = date(2026, 12, 10)
        quiet = [(200, 201, 199, 200)] * 15
        call_path = quiet + [(220, 236, 219, 235), (235, 380, 234, 375)]  # entry 234.08, target 374.53
        put_path = [(170, 171, 169, 170)] * 18  # never reaches 174.68
        candles = {"111": _buy_candles(day, call_path), "222": _buy_candles(day, put_path)}
        after_close = datetime(2026, 12, 10, 15, 35, tzinfo=app.IST)
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value=None),
            patch.object(app, "_dispatch_toasts") as toast,
            patch.object(buying, "_day_candles", side_effect=lambda path, api, sid, *_: candles[sid]),
            patch.object(buying.time, "sleep"),
        ):
            buying.market_tick(self.db_path, after_close)
        with app.connect_db(self.db_path) as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM buy_entries")]
            finalized = db.execute("SELECT finalized FROM buy_sessions").fetchone()[0]
            alerts = [row["kind"] for row in db.execute("SELECT kind FROM alerts ORDER BY alert_id")]
            gap = {row["option_type"]: row["status"] for row in db.execute("SELECT * FROM buy_gap_scenarios")}
            report = buying.report_payload(db, None, None)
            pdf, xlsx = (buying.report_export(db, None, None, "all", fmt)[0] for fmt in ("pdf", "xlsx"))
        self.assertEqual(finalized, 1)
        self.assertEqual(gap, {"CALL": "not_triggered", "PUT": "not_triggered"})
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["option_type"], rows[0]["outcome"]), ("CALL", "target"))
        self.assertEqual(rows[0]["exit_price"], 374.53)
        self.assertAlmostEqual(rows[0]["pnl"], (374.53 - 234.08) * 75, places=2)
        self.assertEqual(alerts, ["entry", "target"])
        self.assertEqual(report["summary"]["targets"], 1)
        self.assertEqual(report["summary"]["win_rate"], 100.0)
        self.assertEqual(report["daily"][0]["targets"], 1)
        self.assertTrue(pdf.startswith(b"%PDF") and xlsx.startswith(b"PK"))
        # The replayed events are older than the alert freshness window, so nothing pops up.
        self.assertTrue(all(call.args[1] == [] for call in toast.call_args_list))

    def test_an_open_holding_is_carried_and_recalculated_when_the_next_session_is_generated(self) -> None:
        self._generate(datetime(2026, 12, 9, 16, 0, tzinfo=app.IST))
        with patch.object(app, "_resolve_contract_lot_sizes", return_value={"111": 75, "222": 75}):
            buying.save_session(self.db_path, "2026-12-10")
        day = date(2026, 12, 10)
        quiet = [(200, 201, 199, 200)] * 15
        open_path = quiet + [(220, 236, 219, 235), (235, 240, 230, 238)]  # enters, stays open
        candles = {"111": _buy_candles(day, open_path), "222": _buy_candles(day, quiet)}
        evening = datetime(2026, 12, 10, 16, 0, tzinfo=app.IST)
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value=None),
            patch.object(buying, "_day_candles", side_effect=lambda path, api, sid, *_: candles[sid]),
            patch.object(buying, "_range_candles", return_value={}),
            patch.object(buying.time, "sleep"),
        ):
            buying.market_tick(self.db_path, evening)
            self.assertEqual(buying.recalculate_open_holdings(self.db_path, evening), 1)
        with app.connect_db(self.db_path) as db:
            row = dict(db.execute("SELECT * FROM buy_entries").fetchone())
            finalized = db.execute("SELECT finalized FROM buy_sessions").fetchone()[0]
            holdings = buying.report_payload(db, None, None)["entries"][0]
            events = [r["action"] for r in db.execute("SELECT action FROM buy_events")]
        self.assertEqual((row["outcome"], finalized), ("open", 0))
        # Next session's stop: max(93.63, MSL, 90% of the lower of the last two sessions' lows 74 / 199).
        self.assertEqual(row["active_stop"], 93.63)
        self.assertEqual((holdings["stop"], holdings["planned_stop"]), (93.63, 93.63))
        self.assertIn("holdings_recalculated", events)

    def test_completed_holdings_leave_the_list_the_next_day(self) -> None:
        rows = [  # session, side, outcome, exit time
            ("2026-10-01", "CALL", "open", None),
            ("2026-12-14", "CALL", "target", "2026-12-16T10:05:00+05:30"),
            ("2026-12-15", "CALL", "stop_loss", "2026-12-15T11:00:00+05:30"),
            ("2026-12-15", "PUT", "expired", "2026-12-16T15:29:00+05:30"),
            ("2026-12-16", "CALL", "stop_loss", "2026-12-16T09:45:00+05:30"),
            ("2026-12-16", "PUT", "open", None),
        ]
        with app.connect_db(self.db_path) as db:
            for session, side, outcome, exit_time in rows:
                db.execute(
                    """INSERT INTO buy_entries (session_date, option_type, expiry, strike, security_id, lot_size,
                       entry_level, target, stop, entry_time, entry_price, outcome, exit_time, exit_price,
                       pnl_points, pnl, created_at, updated_at)
                       VALUES (?, ?, '2026-12-22', 26000, '1', 75, 100, 160, 80, ?, 100, ?, ?, 110, 10, 750, ?, ?)""",
                    (session, side, f"{session}T09:31:00+05:30", outcome, exit_time, session, session),
                )

        def listed(now: datetime) -> tuple[list[tuple[str, str]], dict]:
            payload = buying.holdings_payload(self.db_path, now)
            return [(row["session_date"], row["option_type"]) for row in payload["holdings"]], payload["summary"]

        shown, summary = listed(datetime(2026, 12, 16, 23, 59, tzinfo=app.IST))
        self.assertEqual(shown, [
            ("2026-12-16", "CALL"), ("2026-12-16", "PUT"), ("2026-12-15", "PUT"),
            ("2026-12-14", "CALL"), ("2026-10-01", "CALL"),
        ])
        self.assertEqual((summary["open"], summary["closed"], summary["total_pnl"]), (2, 3, 3750))
        # The day changes at midnight IST: only the open entries remain, whatever their age.
        shown, summary = listed(datetime(2026, 12, 17, 0, 0, tzinfo=app.IST))
        self.assertEqual(shown, [("2026-12-16", "PUT"), ("2026-10-01", "CALL")])
        self.assertEqual((summary["open"], summary["closed"], summary["total_pnl"]), (2, 0, 1500))
        with app.connect_db(self.db_path) as db:
            self.assertEqual(len(buying.report_payload(db, None, None)["entries"]), len(rows))

    def test_holdings_chart_shows_candles_while_the_gap_check_is_pending(self) -> None:
        self._generate(datetime(2026, 12, 9, 16, 0, tzinfo=app.IST))
        with patch.object(app, "_resolve_contract_lot_sizes", return_value={"111": 75, "222": 75}):
            buying.save_session(self.db_path, "2026-12-10")
        day = date(2026, 12, 10)
        candles = {"111": _buy_candles(day, [(200, 201, 199, 200.5)] * 8),
                   "222": _buy_candles(day, [(170, 171, 169, 170.5)] * 8)}
        before_gap = datetime(2026, 12, 10, 9, 23, tzinfo=app.IST)
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value=None),
            patch.object(app, "_calendar_status", return_value={"is_trading_day": True}),
            patch.object(buying, "_now", return_value=before_gap),
            patch.object(buying, "_lot_sizes", return_value={"111": 75, "222": 75}),
            patch.object(buying, "_day_candles", side_effect=lambda path, api, sid, *_: candles[sid]),
            patch.object(buying.time, "sleep"),
        ):
            data = buying.live_payload(self.db_path, day)
        self.assertEqual({leg["status"] for leg in data["legs"]}, {"waiting"})
        self.assertEqual({side: len(rows) for side, rows in data["candles"].items()}, {"CALL": 8, "PUT": 8})
        self.assertEqual({leg["option_type"]: leg["last_price"] for leg in data["legs"]}, {"CALL": 200.5, "PUT": 170.5})
        self.assertEqual(data["pnl_series"][-1]["pnl"], 0.0)

    def test_calculation_rules_are_fixed_and_only_the_times_are_editable(self) -> None:
        with app.connect_db(self.db_path) as db:
            saved = buying.update_settings(db, {"entry_start_time": "09:45", "gap_regeneration_time": "09:40"})
            self.assertEqual((saved["entry_start_time"], saved["gap_regeneration_time"]), ("09:45", "09:40"))
            self.assertEqual((saved["min_open_interest"], saved["current_gap_pct"], saved["next_gap_pct"]), (32500, 10, 7))
            for bad in ({"next_entry_pct": 8}, {"buffer_pct": 0.2}, {"min_open_interest": 1},
                        {"gap_regeneration_time": "09:15"}, {"gap_regeneration_time": "15:30"}):
                with self.assertRaises(app.RequestError):
                    buying.update_settings(db, bad)
            self.assertEqual(buying.read_settings(db)["next_entry_pct"], 7)
            self.assertEqual(app._read_strategy_settings(db)["entry_start_time"], "09:30")


class SilverMcxStrategyTests(unittest.TestCase):
    """Silver MCX 3-Day Breakout, using the worked example in req/Silver MCX.xlsx."""

    MASTER = (
        "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_EXPIRY_CODE,SEM_TRADING_SYMBOL,"
        "SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_TICK_SIZE,"
        "SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME\n"
        "MCX,M,564619,FUTCOM,0,SILVER-05Mar2027-FUT,1.0,SILVER MAR FUT,2027-03-05 23:30:00,0,XX,100,M,FUTCOM,2,SILVER\n"
        "MCX,M,572772,FUTCOM,0,SILVER-05May2027-FUT,1.0,SILVER MAY FUT,2027-05-05 23:30:00,0,XX,100,M,FUTCOM,2,SILVER\n"
        "MCX,M,564620,FUTCOM,0,SILVERM-26Feb2027-FUT,1.0,SILVERM FEB FUT,2027-02-26 23:30:00,0,XX,100,M,FUTCOM,2,SILVERM\n"
        "MCX,M,572773,FUTCOM,0,SILVERM-30Apr2027-FUT,1.0,SILVERM APR FUT,2027-04-30 23:30:00,0,XX,100,M,FUTCOM,2,SILVERM\n"
        "MCX,M,574843,FUTCOM,0,SILVERMIC-26Feb2027-FUT,1.0,SILVERMIC FEB FUT,2027-02-26 23:30:00,0,XX,100,M,FUTCOM,2,SILVERMIC\n"
        "MCX,M,581709,FUTCOM,0,SILVERMIC-30Apr2027-FUT,1.0,SILVERMIC APR FUT,2027-04-30 23:30:00,0,XX,100,M,FUTCOM,2,SILVERMIC\n"
        "MCX,M,578641,FUTCOM,0,SILVER100-31Dec2026-FUT,1.0,SILVER100 DEC FUT,2026-12-31 23:30:00,0,XX,100,M,FUTCOM,2,SILVER100\n"
        "MCX,M,999999,OPTFUT,0,SILVER-05Mar2027-150000-CE,1.0,SILVER MAR 150000 CALL,2027-03-05 23:30:00,150000,CE,100,M,OPTFUT,2,SILVER\n"
        "NSE,D,35001,OPTIDX,0,NIFTY-Dec2026-26000-CE,75,NIFTY 26000 CALL,2026-12-29 14:30:00,26000,CE,5,W,OPTIDX,X,NIFTY\n"
    )
    # Workbook rows 11-13: the last three sessions' highs and lows per instrument.
    WORKBOOK = {
        "564619": ([153021, 152900, 150828], [148000, 149209, 146979]),
        "564620": ([154551, 154186, 152800], [149594, 150606, 148555]),
        "574843": ([155092, 154211, 153001], [149600, 150600, 148580]),
    }

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        app.initialize_db(self.db_path)
        app._set_license_state(active=True, message="Test license active.")
        self.addCleanup(silver.clear_previews, str(self.db_path.expanduser().resolve()))

    def _sync_contracts(self) -> None:
        with patch.object(silver, "fetch_instrument_master", return_value=self.MASTER):
            self.assertEqual(silver.sync_contracts(self.db_path)["count"], 6)

    def _bars(self, security_id: str, sessions: list[date]) -> dict[date, dict[str, float]]:
        highs, lows = self.WORKBOOK.get(security_id, ([1000, 1001, 1002], [900, 901, 902]))
        return {day: {"high": float(high), "low": float(low)} for day, high, low in zip(sessions, highs, lows)}

    @staticmethod
    def _candle(moment: datetime, open_: float, high: float, low: float, close: float) -> dict:
        return {"timestamp": int(moment.timestamp()), "time": moment.isoformat(timespec="seconds"),
                "open": open_, "high": high, "low": low, "close": close}

    # ── Pure rules ──

    def test_levels_match_the_workbook(self) -> None:
        levels = silver.compute_levels(153021, 146979)
        self.assertEqual(levels["BUY"], {"entry": 153204.63, "target": 156268.72, "main_stop": 150140.53,
                                         "trailing_stop": 146802.63, "stop_loss": 150140.53})
        self.assertEqual(levels["SELL"], {"entry": 146802.63, "target": 143866.57, "main_stop": 149738.68,
                                          "trailing_stop": 153204.63, "stop_loss": 149738.68})
        mini = silver.compute_levels(154551, 148555)
        self.assertEqual((mini["BUY"]["entry"], mini["BUY"]["stop_loss"]), (154736.46, 151641.73))
        self.assertEqual((mini["SELL"]["entry"], mini["SELL"]["stop_loss"]), (148376.73, 151344.27))
        micro = silver.compute_levels(155092, 148580)
        self.assertEqual((micro["BUY"]["target"], micro["SELL"]["target"]), (158383.67, 145433.67))
        # A narrow range makes the TSL the tighter stop on both sides.
        tight = silver.compute_levels(1000, 990)
        self.assertEqual(tight["BUY"]["stop_loss"], tight["BUY"]["trailing_stop"])
        self.assertEqual(tight["SELL"]["stop_loss"], tight["SELL"]["trailing_stop"])

    def test_three_day_range_uses_the_last_three_completed_sessions(self) -> None:
        bars = {date(2026, 12, d): {"high": float(100 + d), "low": float(50 + d)} for d in (14, 15, 16, 17, 18)}
        window = silver.three_day_range(bars, date(2026, 12, 18))
        self.assertEqual((window["high"], window["low"]), (117.0, 65.0))
        self.assertEqual([bar["date"] for bar in window["bars"]], ["2026-12-15", "2026-12-16", "2026-12-17"])
        self.assertIsNone(silver.three_day_range(bars, date(2026, 12, 16)))

    def test_mcx_hours_follow_us_daylight_saving(self) -> None:
        self.assertEqual(silver.regular_close(date(2026, 3, 6)), datetime_time(23, 55))
        self.assertEqual(silver.regular_close(date(2026, 3, 9)), datetime_time(23, 30))   # after 8 Mar 2026
        self.assertEqual(silver.regular_close(date(2026, 10, 30)), datetime_time(23, 30))
        self.assertEqual(silver.regular_close(date(2026, 11, 2)), datetime_time(23, 55))  # after 1 Nov 2026
        hours = silver.market_hours(date(2026, 12, 18), {})
        self.assertEqual((hours["open"], hours["close"]), (datetime_time(9, 0), datetime_time(23, 55)))
        self.assertIsNone(silver.market_hours(date(2026, 12, 19), {}))  # Saturday

    def test_holidays_come_from_the_shared_settings_list(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.upsert_holiday(db, {"date": "2026-01-26", "description": "Republic Day"})
            holidays = silver.holiday_map(db)
        self.assertEqual(holidays[date(2026, 1, 26)]["description"], "Republic Day")
        self.assertIsNone(silver.market_hours(date(2026, 1, 26), holidays))
        self.assertEqual(silver.closed_reason(date(2026, 1, 26), holidays), "Holiday (Republic Day)")
        self.assertEqual(silver.next_trading_day(date(2026, 1, 23), holidays), date(2026, 1, 27))
        self.assertIsNone(silver.route("GET", "/api/silver/holidays", {}, {}))  # no separate MCX calendar

    def test_mcx_holidays_close_the_morning_evening_or_both(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.upsert_holiday(db, {"date": "2026-11-09", "description": "NSE only"}, "NSE")
            app.upsert_holiday(db, {"date": "2026-11-11", "description": "Added by hand"})
            holidays = silver.holiday_map(db)
        hours = lambda day: silver.market_hours(day, holidays)
        holi, new_year = hours(date(2026, 3, 3)), hours(date(2026, 1, 1))
        self.assertEqual((holi["open"], holi["close"]), (datetime_time(17, 0), datetime_time(23, 55)))
        self.assertEqual((new_year["open"], new_year["close"]), (datetime_time(9, 0), datetime_time(17, 0)))
        self.assertIsNone(hours(date(2026, 12, 25)))
        self.assertEqual(hours(date(2026, 11, 9))["open"], datetime_time(9, 0))  # NSE holidays do not apply
        self.assertIsNone(hours(date(2026, 11, 11)))
        status = silver.market_status(datetime(2026, 3, 3, 10, 0, tzinfo=app.IST), holidays)
        self.assertEqual((status["is_trading_day"], status["is_open"]), (True, False))
        self.assertEqual(status["note"], "Holiday: Holi · evening session only")
        after_morning = datetime(2026, 1, 1, 17, 0, tzinfo=app.IST)
        self.assertEqual(silver.active_session_date(after_morning, holidays), date(2026, 1, 2))
        listed = {row["date"]: (row["morning"], row["evening"]) for row in silver.mcx_calendar()}
        self.assertEqual(len(listed), 16)
        self.assertEqual(listed["2026-01-01"], ("Open", "Closed"))
        self.assertEqual(listed["2026-03-03"], ("Closed", "Open"))
        self.assertEqual(listed["2026-12-25"], ("Closed", "Closed"))

    def test_active_session_date_rolls_after_the_mcx_close(self) -> None:
        friday = date(2026, 12, 18)
        self.assertEqual(silver.active_session_date(datetime(2026, 12, 18, 6, 0, tzinfo=app.IST), {}), friday)
        self.assertEqual(silver.active_session_date(datetime(2026, 12, 18, 23, 54, tzinfo=app.IST), {}), friday)
        self.assertEqual(silver.active_session_date(datetime(2026, 12, 18, 23, 56, tzinfo=app.IST), {}), date(2026, 12, 21))
        christmas = {date(2026, 12, 25): {"status": "closed", "description": "Christmas"}}
        self.assertEqual(silver.active_session_date(datetime(2026, 12, 24, 23, 58, tzinfo=app.IST), christmas), date(2026, 12, 28))

    def test_expiry_rule_and_instrument_master(self) -> None:
        self.assertEqual(silver.nominal_expiry("SILVER", 2027, 3, {}), date(2027, 3, 5))
        self.assertEqual(silver.nominal_expiry("SILVER", 2027, 9, {}), date(2027, 9, 3))      # 5th is a Sunday
        self.assertEqual(silver.nominal_expiry("SILVER", 2026, 12, {}), date(2026, 12, 4))    # 5th is a Saturday
        self.assertEqual(silver.nominal_expiry("SILVERM", 2027, 2, {}), date(2027, 2, 26))    # month end on Sunday
        self.assertEqual(silver.nominal_expiry("SILVERMIC", 2027, 4, {date(2027, 4, 30): {"status": "closed"}}),
                         date(2027, 4, 29))
        self.assertEqual([item["label"] for item in silver.nominal_contracts("SILVER", date(2026, 12, 19), {}, 2)],
                         ["SILVER MAR FUT", "SILVER MAY FUT"])
        rows = silver.parse_instrument_master(self.MASTER)
        self.assertEqual(len(rows), 6)  # options, SILVER100 and NSE rows are ignored
        self.assertEqual(rows[0], {"symbol": "SILVER", "security_id": "564619", "expiry": "2027-03-05",
                                   "label": "SILVER MAR FUT", "trading_symbol": "SILVER-05Mar2027-FUT"})

    def test_contract_rolls_with_six_or_fewer_trading_days_left(self) -> None:
        self._sync_contracts()
        with app.connect_db(self.db_path) as db:
            known = silver.known_contracts(db, "SILVERM")
        listed = silver.contract_list(known, "SILVERM", date(2027, 2, 17), {})
        self.assertEqual([item["source"] for item in listed], ["dhan", "dhan"])
        keep = silver.choose_contract(listed, date(2027, 2, 17), {})
        self.assertEqual((keep["chosen"]["label"], keep["trading_days_left"], keep["rolled"]), ("SILVERM FEB FUT", 7, False))
        roll = silver.choose_contract(listed, date(2027, 2, 18), {})
        self.assertEqual((roll["chosen"]["label"], roll["trading_days_left"], roll["rolled"]), ("SILVERM APR FUT", 6, True))
        holiday = {date(2027, 2, 22): {"status": "closed"}}
        self.assertTrue(silver.choose_contract(listed, date(2027, 2, 17), holiday)["rolled"])  # holiday counts
        # A month Dhan does not list (expired before the app saw it) is filled in by the rule.
        older = silver.contract_list(known, "SILVERM", date(2026, 11, 2), {})
        self.assertEqual((older[0]["label"], older[0]["source"], older[0]["security_id"]), ("SILVERM NOV FUT", "rule", None))

    def test_simulation_fills_on_a_cross_and_exits_at_target_stop_or_close(self) -> None:
        day = datetime(2026, 12, 18, 9, 0, tzinfo=app.IST)
        levels = silver.compute_levels(1000, 900)
        buy = levels["BUY"]  # entry 1001.2, target 1021.22, stop max(981.18, 898.92)
        minute = lambda n: day + timedelta(minutes=n)
        candles = [
            self._candle(minute(0), 995, 1005, 994, 1000),   # crosses before 09:01: ignored
            self._candle(minute(1), 1000, 1003, 999, 1002),  # crosses at 09:01: filled
            self._candle(minute(2), 1002, 1025, 1001, 1020),  # target
        ]
        result = silver.simulate_side(candles, "BUY", buy, entry_start=datetime_time(9, 1), lot_size=30, session_over=False)
        self.assertEqual((result["status"], result["entry_time"][11:16], result["exit_reason"]), ("closed", "09:01", "Target"))
        self.assertEqual((result["pnl_points"], result["pnl"]), (20.02, 600.6))
        gap = [self._candle(minute(1), 1010, 1012, 1005, 1008), self._candle(minute(2), 1008, 1009, 1003, 1004)]
        waiting = silver.simulate_side(gap, "BUY", buy, entry_start=datetime_time(9, 1), lot_size=30, session_over=False)
        self.assertEqual(waiting["status"], "waiting")  # opened above the entry: no cross yet
        self.assertEqual(silver.simulate_side(gap, "BUY", buy, entry_start=datetime_time(9, 1), lot_size=30,
                                              session_over=True)["status"], "no_entry")
        both = [self._candle(minute(1), 1000, 1002, 999, 1001), self._candle(minute(2), 1001, 1030, 970, 1000)]
        stopped = silver.simulate_side(both, "BUY", buy, entry_start=datetime_time(9, 1), lot_size=5, session_over=False)
        self.assertEqual((stopped["exit_reason"], stopped["exit_price"]), ("Stop loss", buy["stop_loss"]))
        sell = levels["SELL"]  # entry 898.92
        drift = [self._candle(minute(1), 905, 906, 898, 899), self._candle(minute(2), 899, 900, 890, 892)]
        closed = silver.simulate_side(drift, "SELL", sell, entry_start=datetime_time(9, 1), lot_size=1, session_over=True)
        self.assertEqual((closed["exit_reason"], closed["exit_price"], closed["pnl"]), ("Session close", 892, 6.92))
        self.assertEqual(silver.simulate_side([], "SELL", sell, entry_start=datetime_time(9, 1), lot_size=1,
                                              session_over=True)["status"], "missing_data")

    def test_lot_split_target_lots_exit_at_target_and_stop_only_lots_run(self) -> None:
        day = datetime(2026, 12, 18, 9, 0, tzinfo=app.IST)
        buy = silver.compute_levels(1000, 900)["BUY"]  # entry 1001.2, target 1021.22, stop 981.18
        minute = lambda n: day + timedelta(minutes=n)
        candles = [
            self._candle(minute(1), 1000, 1003, 999, 1002),   # filled at 1001.2
            self._candle(minute(2), 1002, 1025, 1001, 1020),  # target: 2 target lots exit
            self._candle(minute(3), 1020, 1040, 1015, 1035),  # the stop-only lot keeps running
        ]
        lots = {"lots": 3, "target_and_stop": 2, "stop_only": 1}
        running = silver.simulate_side(candles, "BUY", buy, entry_start=datetime_time(9, 1), lot_size=30,
                                       session_over=False, lots=lots)
        self.assertEqual(running["status"], "open")  # one lot is still open
        self.assertEqual((running["lots"], running["stop_only_lots"]), (3, 1))
        self.assertEqual((running["legs"]["target_and_stop"]["exit_reason"], running["legs"]["stop_only"]["status"]),
                         ("Target", "open"))
        expected = round((1021.22 - 1001.2) * 30 * 2 + (1035 - 1001.2) * 30 * 1, 2)
        self.assertEqual(running["pnl"], expected)
        closed = silver.simulate_side(candles, "BUY", buy, entry_start=datetime_time(9, 1), lot_size=30,
                                      session_over=True, lots=lots)
        self.assertEqual((closed["status"], closed["exit_reason"]), ("closed", "Target"))
        self.assertEqual(closed["legs"]["stop_only"]["exit_reason"], "Session close")
        self.assertEqual(closed["pnl_points"], round(expected / 90, 2))
        # Stop-only lots ignore the target and exit only at the stop loss.
        reversal = candles[:2] + [self._candle(minute(3), 1020, 1021, 975, 980)]
        only_stop = silver.simulate_side(reversal, "BUY", buy, entry_start=datetime_time(9, 1), lot_size=5,
                                         session_over=False, lots={"lots": 2, "target_and_stop": 0, "stop_only": 2})
        self.assertEqual((only_stop["status"], only_stop["exit_reason"], only_stop["exit_price"]),
                         ("closed", "Stop loss", buy["stop_loss"]))
        self.assertEqual(only_stop["pnl"], round((buy["stop_loss"] - 1001.2) * 5 * 2, 2))

    def test_lot_settings_are_validated_and_kept_by_each_generated_session(self) -> None:
        with app.connect_db(self.db_path) as db:
            defaults = silver.read_settings(db)["order_lots"]
            self.assertEqual(set(defaults), {"SILVER", "SILVERM", "SILVERMIC"})
            self.assertEqual(defaults["SILVERM"]["SELL"], {"lots": 1, "target_and_stop": 1, "stop_only": 0})
            for bad, message in (
                ({"SILVER": {"BUY": {"lots": 3, "target_and_stop": 1, "stop_only": 1}}}, "SILVER BUY: .*must equal"),
                ({"SILVERM": {"SELL": {"lots": 0, "target_and_stop": 0, "stop_only": 0}}}, "SILVERM SELL: order at least 1"),
                ({"SILVERMIC": {"BUY": {"lots": 2.5, "target_and_stop": 2, "stop_only": 0}}}, "whole numbers"),
                ({"SILVER": {"BUY": {"lots": 101, "target_and_stop": 101, "stop_only": 0}}}, "whole numbers"),
                ({"GOLD": {}}, "SILVER, SILVERM and SILVERMIC"),
                ({"SILVER": {"HOLD": {}}}, "BUY and SELL"),
            ):
                with self.assertRaisesRegex(app.RequestError, message):
                    silver.update_settings(db, {"order_lots": bad})
            saved = silver.update_settings(db, {"order_lots": {"SILVER": {
                "BUY": {"lots": 3, "target_and_stop": 2, "stop_only": 1},
                "SELL": {"lots": 2, "target_and_stop": 2, "stop_only": 0}}}})
            self.assertEqual(saved["order_lots"]["SILVER"]["BUY"]["stop_only"], 1)
            saved = silver.update_settings(db, {"order_lots": {"SILVERMIC": {
                "BUY": {"lots": 5, "target_and_stop": 0, "stop_only": 5}}}})
            self.assertEqual(saved["order_lots"]["SILVER"]["BUY"]["lots"], 3)  # other instruments are kept
            self.assertEqual(saved["order_lots"]["SILVERMIC"]["BUY"]["stop_only"], 5)
            self.assertEqual(saved["order_lots"]["SILVERM"]["BUY"]["lots"], 1)
            # An older single BUY / SELL plan applies to all three instruments.
            legacy = silver.parse_order_lots({"BUY": {"lots": 2, "target_and_stop": 1, "stop_only": 1}})
            self.assertEqual({legacy[symbol]["BUY"]["lots"] for symbol in legacy}, {2})
        self._sync_contracts()
        plan = self._generate(datetime(2027, 2, 12, 0, 30, tzinfo=app.IST))
        self.assertEqual(plan["order_lots"]["SILVER"]["BUY"], {"lots": 3, "target_and_stop": 2, "stop_only": 1})
        silver.save_session(self.db_path, "2027-02-12")
        with app.connect_db(self.db_path) as db:  # later changes do not touch the saved session
            silver.update_settings(db, {"order_lots": {"SILVER": {"BUY": {"lots": 1, "target_and_stop": 1, "stop_only": 0}}}})
        start = datetime(2027, 2, 12, 9, 0, tzinfo=app.IST)
        rising = [self._candle(start + timedelta(minutes=n), 153100 + 50 * n, 153150 + 50 * n, 153080 + 50 * n,
                               153130 + 50 * n) for n in range(0, 30)]
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "token"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(silver, "intraday_candles", side_effect=lambda api, security_id, s, e:
                         {s: rising} if security_id == "564619" else {}),
            patch.object(app, "_dispatch_toasts"),
        ):
            silver.market_tick(self.db_path, datetime(2027, 2, 12, 23, 58, tzinfo=app.IST))
        with app.connect_db(self.db_path) as db:
            entry = silver.report_payload(db, None, None)["entries"][0]
            csv_text = silver.report_csv(db, None, None)[0].decode("utf-8-sig")
        self.assertEqual((entry["lots"], entry["stop_only_lots"]), (3, 1))
        self.assertEqual(set(entry["legs"]), {"target_and_stop", "stop_only"})
        self.assertEqual(entry["pnl"], round((153130 + 50 * 29 - 153204.63) * 30 * 3, 2))
        self.assertIn("Target + SL lots,SL-only lots", csv_text)

    def test_old_entry_tables_gain_the_lot_columns(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute("DROP TABLE silver_entries")
            db.execute("""CREATE TABLE silver_entries (session_date TEXT NOT NULL, symbol TEXT NOT NULL,
                side TEXT NOT NULL, contract TEXT NOT NULL, security_id TEXT NOT NULL, expiry TEXT NOT NULL,
                lot_size INTEGER NOT NULL, entry_level REAL NOT NULL, target REAL NOT NULL, stop REAL NOT NULL,
                main_stop REAL NOT NULL, trailing_stop REAL NOT NULL, entry_time TEXT NOT NULL,
                entry_price REAL NOT NULL, outcome TEXT NOT NULL, exit_time TEXT, exit_price REAL, last_price REAL,
                pnl_points REAL NOT NULL, pnl REAL NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY (session_date, symbol, side))""")
            silver.initialize(db)
            columns = {row[1] for row in db.execute("PRAGMA table_info(silver_entries)")}
        self.assertTrue({"lots", "stop_only_lots", "legs_json"} <= columns)

    # ── Sessions ──

    def _generate(self, now: datetime, session_date: str | None = None) -> dict:
        sessions = [date(2027, 2, 9), date(2027, 2, 10), date(2027, 2, 11)]
        with (
            patch.object(app, "DB_PATH", self.db_path),
            patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "token"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(app, "_dhan_daily_candles",
                         side_effect=lambda api, **kw: self._bars(kw["security_id"], sessions)) as daily,
            patch.object(silver, "intraday_candles", return_value={}),
        ):
            plan = silver.generate_session(self.db_path, now, session_date=session_date)
        self.assertTrue(all(call.kwargs["segment"] == "MCX_COMM" and call.kwargs["instrument"] == "FUTCOM"
                            for call in daily.call_args_list))
        return plan

    def test_generate_preview_save_dashboard_and_delete(self) -> None:
        self._sync_contracts()
        plan = self._generate(datetime(2027, 2, 12, 0, 30, tzinfo=app.IST))  # Friday, in the 00:00-08:00 window
        self.assertEqual((plan["session_date"], plan["data_as_of"], plan["status"]), ("2027-02-12", "2027-02-11", "preview"))
        self.assertEqual(plan["market_hours"], {"open": "09:00", "close": "23:55", "special": False, "note": ""})
        by_symbol = {item["symbol"]: item for item in plan["instruments"]}
        silver_row = by_symbol["SILVER"]
        self.assertEqual((silver_row["contract"]["label"], silver_row["contract"]["expiry"], silver_row["rolled"]),
                         ("SILVER MAR FUT", "2027-03-05", False))
        self.assertEqual((silver_row["high_3d"], silver_row["low_3d"]), (153021.0, 146979.0))
        self.assertEqual(silver_row["levels"]["BUY"]["entry"], 153204.63)
        self.assertEqual(by_symbol["SILVERM"]["levels"]["SELL"]["entry"], 148376.73)
        self.assertEqual(by_symbol["SILVERMIC"]["lot_size"], 1)
        with patch.object(app, "DB_PATH", self.db_path):
            data = silver.route("GET", "/api/silver/dashboard", {"date": ["2027-02-12"]}, {})["json"]
            self.assertEqual(data["session_status"], "preview")
            self.assertFalse(silver.save_session(self.db_path, "2027-02-12")["already_exists"])
            self.assertTrue(silver.save_session(self.db_path, "2027-02-12")["already_exists"])
            data = silver.route("GET", "/api/silver/dashboard", {"date": ["2027-02-12"]}, {})["json"]
            self.assertEqual((data["session_status"], data["session_history"][0]["status"]), ("complete", "complete"))
            self.assertEqual(silver.delete_session(self.db_path, "2027-02-12"), {"deleted": "2027-02-12"})
            with self.assertRaisesRegex(app.RequestError, "not saved"):
                silver.delete_session(self.db_path, "2027-02-12")
            self.assertIsNone(silver.route("GET", "/api/silver/nope", {}, {}))

    def test_session_needs_the_previous_mcx_session_to_have_closed(self) -> None:
        self._sync_contracts()
        with self.assertRaisesRegex(app.RequestError, "closes at 23:55"):
            self._generate(datetime(2027, 2, 11, 22, 0, tzinfo=app.IST), session_date="2027-02-12")
        with self.assertRaisesRegex(app.RequestError, "not an MCX trading day"):
            self._generate(datetime(2027, 2, 12, 1, 0, tzinfo=app.IST), session_date="2027-02-13")

    def test_market_tick_records_entries_and_alerts_for_a_saved_session(self) -> None:
        self._sync_contracts()
        self._generate(datetime(2027, 2, 12, 0, 30, tzinfo=app.IST))
        silver.save_session(self.db_path, "2027-02-12")
        start = datetime(2027, 2, 12, 9, 0, tzinfo=app.IST)
        rising = [self._candle(start + timedelta(minutes=n), 153100 + 50 * n, 153150 + 50 * n, 153080 + 50 * n, 153130 + 50 * n)
                  for n in range(0, 30)]
        after_close = datetime(2027, 2, 12, 23, 58, tzinfo=app.IST)
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "token"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(silver, "intraday_candles", side_effect=lambda api, security_id, s, e:
                         {s: rising} if security_id == "564619" else {}),
            patch.object(app, "_dispatch_toasts") as toasts,
        ):
            silver.market_tick(self.db_path, after_close)
        with app.connect_db(self.db_path) as db:
            entries = [dict(row) for row in db.execute("SELECT * FROM silver_entries")]
            alerts = [row["event_key"] for row in db.execute("SELECT event_key FROM alerts ORDER BY event_key")]
            finalized = db.execute("SELECT finalized FROM silver_sessions").fetchone()["finalized"]
            report = silver.report_payload(db, None, None)
            csv_bytes = silver.report_csv(db, None, None)[0]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual((entry["symbol"], entry["side"], entry["entry_price"], entry["outcome"]),
                         ("SILVER", "BUY", 153204.63, "open"))  # held past the MCX close
        self.assertEqual(entry["pnl"], round((153130 + 50 * 29 - 153204.63) * 30, 2))
        self.assertEqual(alerts, ["SILVER|2027-02-12|SILVER|BUY|entry"])
        self.assertEqual(finalized, 0)  # SILVERM / SILVERMIC had no candles yet; retried later
        self.assertEqual(report["summary"]["entries"], 1)
        self.assertIn(b"SILVER MAR FUT", csv_bytes)
        toasts.assert_called()

    def _follow(self, moments: list[datetime], days: dict[date, list[dict]]) -> list[dict]:
        """Runs market_tick at each moment with SILVER candles; returns the holding after each."""
        self.calls = []

        def candles(api, security_id, start, end):
            self.calls.append((security_id, start, end))
            return {day: rows for day, rows in days.items() if start <= day <= end} if security_id == "564619" else {}

        seen = []
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "token"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(silver, "intraday_candles", side_effect=candles),
            patch.object(app, "_dispatch_toasts"),
        ):
            for moment in moments:
                silver.market_tick(self.db_path, moment)
                seen.append(silver.holdings_payload(self.db_path, moment)["entries"][0])
        return seen

    def _day(self, day: date, *prices: tuple[float, float, float, float]) -> list[dict]:
        start = datetime(day.year, day.month, day.day, 9, 1, tzinfo=app.IST)
        return [self._candle(start + timedelta(minutes=n), *price) for n, price in enumerate(prices)]

    def test_buy_holding_gets_a_new_tsl_every_day_and_exits_at_it(self) -> None:
        self._sync_contracts()
        self._generate(datetime(2027, 2, 12, 0, 30, tzinfo=app.IST))
        silver.save_session(self.db_path, "2027-02-12")
        fri, mon, tue, wed, thu = (date(2027, 2, d) for d in (12, 15, 16, 17, 18))
        days = {
            fri: self._day(fri, (153100, 153300, 152000, 153250)),        # BUY filled at 153204.63
            mon: self._day(mon, (153300, 154000, 152500, 153900)),
            tue: self._day(tue, (153900, 154500, 152800, 154400)),
            wed: self._day(wed, (154400, 154900, 151900, 152000)),
            thu: self._day(thu, (152000, 152100, 151000, 151200)),
        }
        at = lambda day, hour, minute=0: datetime(day.year, day.month, day.day, hour, minute, tzinfo=app.IST)
        friday, weekend, monday, tuesday, wednesday = self._follow(
            [at(fri, 23, 58), at(date(2027, 2, 14), 12), at(mon, 23, 58), at(tue, 23, 58), at(wed, 12)], days)
        self.assertEqual((friday["outcome"], friday["stop"]), ("open", 150140.53))
        # After Friday: 3DLL of 10, 11 and 12 Feb is 146979, looser than the MSL, so the stop stays.
        self.assertEqual((friday["daily_tsl"], friday["tsl_as_of"], friday["active_stop"]),
                         (146802.63, "2027-02-12", friday["stop"]))
        self.assertEqual((weekend["daily_tsl"], weekend["outcome"]), (146802.63, "open"))
        # After Monday: 11 Feb's low 146979 is still in the window. After Tuesday it is 152000.
        self.assertEqual((monday["daily_tsl"], monday["tsl_as_of"]), (146802.63, "2027-02-15"))
        self.assertEqual((tuesday["daily_tsl"], tuesday["active_stop"]), (round(152000 * 0.9988, 2),) * 2)
        self.assertEqual(tuesday["stop"], friday["stop"])  # the planned level is kept
        self.assertEqual(wednesday["outcome"], "open")      # low 151900 is above 151817.60
        thursday = self._follow([at(thu, 12)], days)[0]
        # Wednesday's low 151900 gives a looser TSL (151717.72); the stop does not move back.
        self.assertEqual((thursday["daily_tsl"], thursday["active_stop"]), (151717.72, 151817.6))
        self.assertEqual((thursday["outcome"], thursday["exit_price"], thursday["exit_time"][:10]),
                         ("stop_loss", 151817.6, "2027-02-18"))

    def test_follow_holding_sell_gap_and_expiry(self) -> None:
        bars = [{"date": f"2027-02-{d}", "high": 1000.0, "low": 900.0} for d in ("09", "10", "11")]
        fri, mon, tue, wed = (date(2027, 2, d) for d in (12, 15, 16, 17))
        levels = silver.compute_levels(1000, 900)["SELL"]  # entry 898.92, target 880.94, stop 916.9
        days = {fri: self._day(fri, (905, 906, 895, 896)), mon: self._day(mon, (896, 899, 890, 892)),
                tue: self._day(tue, (892, 897, 888, 890)), wed: self._day(wed, (910, 912, 905, 906))}

        def held(through: date, expiry: str = "2027-03-05", expired: bool = False) -> dict:
            trade = silver.simulate_side(days[fri], "SELL", levels, entry_start=datetime_time(9, 1), lot_size=30,
                                         session_over=True, carry=True)
            trade.update(session_date="2027-02-12", expiry=expiry, active_stop=trade["stop"],
                         daily_tsl=trade["trailing_stop"], tsl_as_of="2027-02-11")
            return silver.follow_holding(trade, {day: rows for day, rows in days.items() if day <= through}, bars,
                                         completed_through=through, expired=expired)

        open_ = held(tue)  # 3DHH of 12, 15 and 16 Feb is 906
        self.assertEqual((open_["status"], open_["daily_tsl"], open_["active_stop"]), ("open", 907.09, 907.09))
        self.assertEqual(open_["pnl"], round((898.92 - 890) * 30, 2))
        gap = held(wed)  # opens at 910, above the 907.09 stop: exits at the open
        self.assertEqual((gap["status"], gap["exit_reason"], gap["exit_price"]), ("closed", "Stop loss", 910))
        expired = held(tue, expiry="2027-02-16", expired=True)
        self.assertEqual((expired["exit_reason"], expired["exit_price"]), ("Expired", 890))

    def test_finished_days_are_not_reloaded_and_a_failed_load_keeps_the_holding(self) -> None:
        self._sync_contracts()
        self._generate(datetime(2027, 2, 12, 0, 30, tzinfo=app.IST))
        silver.save_session(self.db_path, "2027-02-12")
        fri, mon = date(2027, 2, 12), date(2027, 2, 15)
        days = {fri: self._day(fri, (153100, 153300, 152000, 153250)), mon: self._day(mon, (153300, 154000, 152500, 153900))}
        self._follow([datetime(2027, 2, 13, 0, 20, tzinfo=app.IST), datetime(2027, 2, 14, 12, 0, tzinfo=app.IST)], days)
        self.assertEqual(sum(call[0] == "564619" for call in self.calls), 1)  # Friday is kept
        self._follow([datetime(2027, 2, 15, 12, 0, tzinfo=app.IST)], days)
        self.assertEqual([call for call in self.calls if call[0] == "564619"], [("564619", mon, mon)])
        with (
            patch.object(app, "_ensure_dhan_credentials", return_value=None),
            patch.object(silver, "intraday_candles", side_effect=app.DhanApiError("offline")),
        ):
            silver.market_tick(self.db_path, datetime(2027, 2, 18, 12, 0, tzinfo=app.IST))
        with app.connect_db(self.db_path) as db:
            self.assertEqual(db.execute("SELECT finalized FROM silver_sessions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT outcome FROM silver_entries").fetchone()[0], "open")

    def test_holding_shows_open_records_and_those_completed_today(self) -> None:
        records = (  # session, outcome, headline exit, stop-only lot exit
            ("2025-01-06", "open", None, None),
            ("2026-12-21", "target", "2026-12-22", None),       # completed earlier: hidden
            ("2026-12-22", "stop_loss", "2026-12-28", None),    # completed today
            ("2026-12-23", "target", "2026-12-24", "2026-12-28"),  # last lot exited today
            ("2026-12-24", "session_close", "2026-12-24", None),  # expired or closed earlier
        )
        with app.connect_db(self.db_path) as db:
            for day, outcome, exit_day, leg_day in records:
                legs = {"stop_only": {"exit_time": f"{leg_day}T10:00:00+05:30"}} if leg_day else {}
                db.execute("INSERT INTO silver_entries (session_date, symbol, side, contract, security_id, expiry, lot_size, "
                           "entry_level, target, stop, main_stop, trailing_stop, entry_time, entry_price, outcome, "
                           "exit_time, legs_json, pnl_points, pnl, updated_at) VALUES (?, 'SILVER', 'BUY', 'SILVER MAR FUT', "
                           "'1', '2027-03-05', 30, 100, 102, 98, 98, 97, ?, 100, ?, ?, ?, 1, 30, ?)",
                           (day, day, outcome, exit_day and f"{exit_day}T10:00:00+05:30", json.dumps(legs), day))
        data = silver.holdings_payload(self.db_path, datetime(2026, 12, 28, 11, 0, tzinfo=app.IST))
        self.assertEqual([row["session_date"] for row in data["entries"]], ["2026-12-23", "2026-12-22", "2025-01-06"])
        self.assertEqual((data["entries"][2]["active_stop"], data["entries"][2]["daily_tsl"]), (98, 97))
        with app.connect_db(self.db_path) as db:  # Market Report keeps everything
            self.assertEqual(len(silver.report_payload(db, None, None)["entries"]), 5)
        page_js = (Path(__file__).parent / "static" / "silver.js").read_text(encoding="utf-8")
        self.assertIn("<h2>Holding</h2>", page_js)
        self.assertNotIn("Recorded entries", page_js)

    def test_scheduler_creates_the_session_in_the_window_and_skips_holidays(self) -> None:
        self._sync_contracts()
        with app.connect_db(self.db_path) as db:
            silver._write_setting(db, "holiday_last_sync_at", "2027-02-12T00:00:00+05:30")
            silver._write_setting(db, "contracts_last_sync_at", "2027-02-12T00:00:00+05:30")
            silver.update_settings(db, {"auto_save_session": True})
        sessions = [date(2027, 2, 9), date(2027, 2, 10), date(2027, 2, 11)]
        with (
            patch.object(app, "DB_PATH", self.db_path),
            patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "token"}),
            patch.object(app, "_dhan_token_is_valid", return_value=True),
            patch.object(app, "DhanApi"),
            patch.object(app, "_dhan_daily_candles", side_effect=lambda api, **kw: self._bars(kw["security_id"], sessions)),
            patch.object(silver, "intraday_candles", return_value={}),
        ):
            silver.scheduler_tick(self.db_path, datetime(2027, 2, 13, 1, 0, tzinfo=app.IST))  # Saturday
            with app.connect_db(self.db_path) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM silver_sessions").fetchone())
            silver.scheduler_tick(self.db_path, datetime(2027, 2, 12, 0, 5, tzinfo=app.IST))
        with app.connect_db(self.db_path) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT session_date FROM silver_sessions")], ["2027-02-12"])

    def test_backtest_replays_past_sessions(self) -> None:
        self._sync_contracts()
        days = [date(2027, 2, 8), date(2027, 2, 9), date(2027, 2, 10), date(2027, 2, 11)]
        daily = {day: {"high": 153000.0 + i, "low": 147000.0 - i} for i, day in enumerate(days)}
        target_day = date(2027, 2, 11)
        start = datetime(2027, 2, 11, 9, 0, tzinfo=app.IST)
        candles = [self._candle(start + timedelta(minutes=1), 153100, 153250, 153090, 153240),
                   self._candle(start + timedelta(minutes=2), 153240, 157000, 153200, 156900)]
        api = MagicMock()
        with app.connect_db(self.db_path) as db:
            silver.update_settings(db, {"symbols": ["SILVER"]})
        with (
            patch.object(app, "_dhan_daily_candles", return_value=daily),
            patch.object(silver, "intraday_candles", return_value={target_day: candles}),
        ):
            result = silver.run_backtest(self.db_path, {"from": "2027-02-11", "to": "2027-02-12"},
                                         now=datetime(2027, 2, 12, 12, 0, tzinfo=app.IST), api=api)
            with self.assertRaisesRegex(app.RequestError, "at most 60 days"):
                silver.run_backtest(self.db_path, {"from": "2026-11-01", "to": "2027-02-11"},
                                    now=datetime(2027, 2, 12, 12, 0, tzinfo=app.IST), api=api)
        self.assertEqual([session["session_date"] for session in result["sessions"]], ["2027-02-11"])  # 12th not closed
        trade = result["trades"][0]
        self.assertEqual((trade["symbol"], trade["side"], trade["exit_reason"]), ("SILVER", "BUY", "Target"))
        self.assertEqual(result["summary"]["entries"], 1)
        with app.connect_db(self.db_path) as db:
            self.assertEqual(silver.backtest_runs(db)["latest"]["run_id"], result["run_id"])

    def test_settings_validation_and_strategy_switch(self) -> None:
        with app.connect_db(self.db_path) as db:
            saved = silver.update_settings(db, {"entry_start_time": "09:15", "session_window_end": "07:30"})
            self.assertEqual((saved["entry_start_time"], saved["session_window_end"]), ("09:15", "07:30"))
            for bad in ({"entry_start_time": "08:59"}, {"session_window_start": "07:45"}, {"symbols": []},
                        {"symbols": ["GOLD"]}, {"target_pct": 3}, {"auto_save_session": "yes"}, {}):
                with self.assertRaises(app.RequestError, msg=bad):
                    silver.update_settings(db, bad)
            self.assertEqual(silver.read_settings(db)["target_pct"], 2)
            app.update_integration_settings(db, {"sell_enabled": False, "buy_enabled": False})
            with self.assertRaisesRegex(app.RequestError, "at least one strategy"):
                app.update_integration_settings(db, {"silver_enabled": False})
        self.assertTrue(app.strategy_enabled("silver", self.db_path))
        with app.connect_db(self.db_path) as db:
            app.update_integration_settings(db, {"buy_enabled": True, "silver_enabled": False})
        self.assertFalse(app.strategy_enabled("silver", self.db_path))

    def test_pages_are_wired_into_the_app(self) -> None:
        static = Path(__file__).parent / "static"
        index = (static / "index.html").read_text(encoding="utf-8")
        app_js = (static / "app.js").read_text(encoding="utf-8")
        page_js = (static / "silver.js").read_text(encoding="utf-8")
        self.assertIn('<script src="/static/silver.js"></script>', index)
        self.assertIn('data-strategy-switch="silver_enabled"', index)
        views = re.findall(r'\["(silver-[a-z]+)", "', app_js)
        self.assertEqual(len(views), 9)
        for view in views:
            self.assertIn(f'id="view-{view}"', page_js)
        self.assertIn('id="sv-lots-form"', page_js)  # Strategy rules → Lots per order
        for field in ("lots", "target_and_stop", "stop_only"):
            self.assertIn(f'data-sv-lots="{field}"', page_js)
        for symbol in ("SILVER", "SILVERM", "SILVERMIC"):
            self.assertIn(f'["{symbol}", "', page_js)  # one lots block per instrument
        # Overview: Export PDF prints the page like the option Overview, and print keeps the Silver view.
        self.assertIn('id="sv-export-pdf"', page_js)
        self.assertIn('querySelector("#sv-export-pdf").addEventListener("click", () => window.print())', page_js)
        css = (static / "app.css").read_text(encoding="utf-8")
        self.assertIn("#view-silver-overview.view.active", css[css.index("@media print"):])
        self.assertIn("${name} Entry", page_js)  # BUY Entry / SELL Entry labels
        # BUY is green and SELL red everywhere: no Silver side uses the option call/put badge colours.
        self.assertNotIn('"call" : "put"', page_js)
        for rule in (".side-badge.buy", ".side-badge.sell", ".sv-side-text.buy", ".sv-side-text.sell"):
            self.assertIn(rule, css)


class DailyCacheTests(unittest.TestCase):
    """Completed days are served locally so session generation and retries skip Dhan."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        app.initialize_db(self.db_path)
        today = datetime.now(app.IST).date()
        days = []
        with app.connect_db(self.db_path) as db:
            day = today - timedelta(days=1)
            while len(days) < 2:
                if app._calendar_status(db, day)["is_trading_day"]:
                    days.append(day)
                day -= timedelta(days=1)
        self.older, self.newer = sorted(days)

    def _call(self):
        return app._dhan_daily_candles(
            None, security_id="13", segment="IDX_I", instrument="INDEX",
            start=self.older, end=self.newer, path=self.db_path,
        )

    def test_today_and_future_days_are_never_asked_from_the_daily_endpoint(self) -> None:
        today = datetime.now(app.IST).date()
        with patch.object(app, "_fetch_dhan_daily_candles", return_value={}) as fetch:
            app._dhan_daily_candles(None, security_id="13", segment="IDX_I", instrument="INDEX",
                                    start=today, end=today + timedelta(days=3), path=self.db_path)
        fetch.assert_not_called()
        with patch.object(app, "_fetch_dhan_daily_candles", return_value={}) as fetch:
            app._dhan_daily_candles(None, security_id="13", segment="IDX_I", instrument="INDEX",
                                    start=self.older, end=today + timedelta(days=3), path=self.db_path)
        self.assertLess(fetch.call_args.kwargs["end"], today)

    def test_dh907_no_data_is_an_empty_answer_and_not_retried(self) -> None:
        api = MagicMock()
        api.post.side_effect = app.DhanApiError(
            "Dhan POST /charts/historical failed with HTTP 400: DH-907: System is unable to "
            "fetch data due to incorrect parameters or no data present")
        with patch.object(app, "_console_log"):
            result = app._fetch_dhan_daily_candles(
                api, security_id="13", segment="IDX_I", instrument="INDEX",
                start=self.older, end=self.newer)
        self.assertEqual(result, {})
        self.assertEqual(api.post.call_count, 1)
        self.assertFalse(app._is_dhan_rate_limit(api.post.side_effect))

    def test_waiting_for_data_shows_a_plain_message_and_retries_later(self) -> None:
        current = datetime(2026, 12, 15, 19, 0, tzinfo=app.IST)
        error = app.DhanApiError("Dhan POST /charts/historical failed with HTTP 400: DH-907: no data")
        app.SESSION_LAST_ATTEMPT.clear()
        app.SESSION_LAST_ERROR.clear()
        with patch.object(app, "_ensure_dhan_credentials", return_value={"access_token": "t"}), \
                patch.object(app, "_dhan_token_is_valid", return_value=True), \
                patch.object(app, "_refresh_gap_scenarios"), \
                patch.object(app, "_console_log"), \
                patch.object(app, "create_next_trade_session", side_effect=error) as create:
            app._session_scheduler_tick(self.db_path, current)
            for minutes in (1, 2, 4):  # no new Dhan attempt in the next few minutes
                app._session_scheduler_tick(self.db_path, current + timedelta(minutes=minutes))
            self.assertEqual(create.call_count, 1)
            app._session_scheduler_tick(self.db_path, current + timedelta(minutes=5))
            self.assertEqual(create.call_count, 2)
        message = next(iter(app.SESSION_LAST_ERROR.values()))
        self.assertIn("has not published", message)
        self.assertNotIn("DH-907", message)
        app.SESSION_LAST_ATTEMPT.clear()
        app.SESSION_LAST_ERROR.clear()

    def test_generate_now_reports_waiting_for_data_plainly(self) -> None:
        error = app.DhanApiError("Dhan POST /charts/historical failed with HTTP 400: DH-907: no data")
        with patch.object(app, "_create_next_trade_session", side_effect=error), \
                patch.object(app, "_console_log"):
            with self.assertRaises(app.DhanDataNotReady) as raised:
                app.create_next_trade_session(self.db_path)
        self.assertNotIn("DH-907", str(raised.exception))
        self.assertIn("checks again automatically", str(raised.exception))

    def test_one_minute_high_low_fallback_reuses_the_shared_store(self) -> None:
        opening = datetime.combine(self.newer, datetime_time(9, 15), tzinfo=app.IST)
        stamps = [int((opening + timedelta(minutes=i)).timestamp()) for i in range(375)]
        api = MagicMock()
        api.post.return_value = {"timestamp": stamps, "open": [100] * 375, "close": [100] * 375,
                                 "high": [100 + i % 7 for i in range(375)], "low": [90] * 375}
        for _ in range(2):  # SELL asks first, BUY asks the same day later
            bars = app._dhan_intraday_daily_candles(
                api, security_id="13", segment="IDX_I", instrument="INDEX",
                session_date=self.newer, path=self.db_path)
            self.assertEqual(bars[self.newer], {"high": 106.0, "low": 90.0})
        self.assertEqual(api.post.call_count, 1)

    def test_collector_reports_what_each_strategy_still_needs(self) -> None:
        current = datetime(2026, 12, 15, 16, tzinfo=app.IST)
        nifty = {("IDX_I", "INDEX", "13", date(2026, 12, 11)), ("IDX_I", "INDEX", "13", date(2026, 12, 14))}
        sell = {("NSE_FNO", "OPTIDX", "1", date(2026, 12, 11))}
        buy = {("NSE_FNO", "OPTIDX", "2", date(2026, 12, 11)), ("NSE_FNO", "OPTIDX", "2", date(2026, 12, 14))}
        attempts = {("NSE_FNO", "OPTIDX", "2", date(2026, 12, 11)): (current, app.MARKET_NO_CANDLES)}
        with patch.dict(app.MARKET_CACHE_STATE, {"coverage": None}):
            app._record_market_cache_coverage(
                current, attempts, {next(iter(sell)), ("IDX_I", "INDEX", "13", date(2026, 12, 11))},
                nifty, sell, buy, sell_on=True, buy_on=True)
            coverage = app.MARKET_CACHE_STATE["coverage"]
        self.assertEqual((coverage["nifty"]["saved"], coverage["nifty"]["total"]), (1, 2))
        self.assertEqual((coverage["sell"]["saved"], coverage["sell"]["total"]), (1, 1))
        self.assertEqual((coverage["buy"]["saved"], coverage["buy"]["total"]), (1, 2))
        self.assertEqual(coverage["pending_count"], 2)
        self.assertEqual([(item["part"], item["contract"]) for item in coverage["pending"]],
                         [("BUY", "Contract 2"), ("NIFTY", "NIFTY index")])
        self.assertEqual(coverage["pending"][0]["reason"], "Queued, not tried yet")

    def test_buy_contracts_are_collected_until_their_trade_closed(self) -> None:
        session, exit_day, today = date(2026, 12, 7), date(2026, 12, 9), date(2026, 12, 15)
        with app.connect_db(self.db_path) as db:
            db.execute("INSERT INTO buy_sessions VALUES (?, ?, ?, ?, 0)",
                       (session.isoformat(), "2026-12-04", "x", json.dumps({"expiry": "2026-12-15"})))
            db.execute(
                """INSERT INTO buy_entries (session_date, option_type, expiry, strike, security_id,
                   lot_size, entry_level, target, stop, entry_time, entry_price, outcome, exit_time,
                   pnl_points, pnl, created_at, updated_at)
                   VALUES (?, 'CALL', '2026-12-15', 26200, '777', 65, 1, 2, 0.5, ?, 1, 'target', ?, 1, 65, 'x', 'x')""",
                (session.isoformat(), f"{session}T09:31:00+05:30", f"{exit_day}T11:00:00+05:30"),
            )
            records = [{"option_type": "CALL", "security_id": "777", "expiry": "2026-12-15"},
                       {"option_type": "PUT", "security_id": "888", "expiry": "2026-12-15"}]
            with patch.object(buying, "effective_plan", side_effect=lambda plan, gaps: plan), \
                    patch.object(buying, "_records", return_value=records):
                jobs = buying.collector_jobs(db, date(2026, 9, 15), today)
        call_days = sorted(job[3] for job in jobs if job[2] == "777")
        put_days = sorted(job[3] for job in jobs if job[2] == "888")
        self.assertEqual(call_days, [session, date(2026, 12, 8), exit_day])  # traded until exit
        self.assertEqual(put_days, [session])  # never entered: only its session day

    def test_second_request_is_served_from_the_cache(self) -> None:
        bars = {self.older: {"high": 110.0, "low": 90.0}, self.newer: {"high": 120.0, "low": 95.0}}
        with patch.object(app, "_fetch_dhan_daily_candles", return_value=dict(bars)) as fetch:
            self.assertEqual(self._call(), bars)
            self.assertEqual(self._call(), bars)
        self.assertEqual(fetch.call_count, 1)

    def test_only_missing_days_are_requested(self) -> None:
        with app.connect_db(self.db_path) as db:
            db.execute(
                "INSERT INTO market_daily_cache VALUES ('IDX_I', 'INDEX', '13', ?, 110, 90, '')",
                (self.older.isoformat(),),
            )
        with patch.object(app, "_fetch_dhan_daily_candles",
                          return_value={self.newer: {"high": 120.0, "low": 95.0}}) as fetch:
            result = self._call()
        self.assertEqual(fetch.call_args.kwargs["start"], self.newer)
        self.assertEqual(result[self.older], {"high": 110.0, "low": 90.0})

    def test_complete_one_minute_sessions_replace_the_daily_request(self) -> None:
        now = datetime.now(app.IST)
        for day in (self.older, self.newer):
            opening = int(datetime.combine(day, app.datetime_time(9, 15), tzinfo=app.IST).timestamp())
            candles = [
                {"timestamp": opening + minute * 60, "open": 100, "high": 100 + (minute == 10) * 5,
                 "low": 100 - (minute == 20) * 7, "close": 100, "volume": 1}
                for minute in range(375)
            ]
            with app.connect_db(self.db_path) as db:
                app._store_market_candles(db, "13", "IDX_I", "INDEX", day, candles, now)
        with patch.object(app, "_fetch_dhan_daily_candles") as fetch:
            result = self._call()
        fetch.assert_not_called()
        self.assertEqual(result[self.newer], {"high": 105.0, "low": 93.0})

    def test_without_a_path_dhan_is_always_asked(self) -> None:
        with patch.object(app, "_fetch_dhan_daily_candles", return_value={}) as fetch:
            app._dhan_daily_candles(None, security_id="13", segment="IDX_I", instrument="INDEX",
                                    start=self.older, end=self.newer)
        fetch.assert_called_once()


class StrategySwitchTests(unittest.TestCase):
    """Strategies can be switched off in Settings; the choice persists in the database."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        app.initialize_db(self.db_path)

    def test_both_strategies_are_on_by_default(self) -> None:
        self.assertTrue(app.strategy_enabled("sell", self.db_path))
        self.assertTrue(app.strategy_enabled("buy", self.db_path))

    def test_switching_off_persists_and_one_must_stay_on(self) -> None:
        with app.connect_db(self.db_path) as db:
            settings = app.update_integration_settings(db, {"buy_enabled": False, "silver_enabled": False})
            self.assertFalse(settings["buy_enabled"])
            with self.assertRaisesRegex(app.RequestError, "at least one strategy"):
                app.update_integration_settings(db, {"sell_enabled": False})
            with self.assertRaisesRegex(app.RequestError, "switched on or off"):
                app.update_integration_settings(db, {"sell_enabled": "no"})
        self.assertFalse(app.strategy_enabled("buy", self.db_path))
        self.assertTrue(app.strategy_enabled("sell", self.db_path))

    def test_collector_skips_contracts_of_a_switched_off_strategy(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.update_integration_settings(db, {"buy_enabled": False})
        now = datetime.now(app.IST).replace(hour=20, minute=0)
        with patch.object(buying, "collector_jobs", return_value=set()) as buy_jobs, \
                patch.object(app, "_ensure_dhan_credentials", return_value=None):
            try:
                app._market_cache_collect_tick(self.db_path, now)
            except app.RequestError:
                pass  # no Dhan credentials in the test; only the job list matters
        buy_jobs.assert_not_called()


class DatabaseUpgradeTests(unittest.TestCase):
    """Installing a new build over the live SELL-only release must keep every SELL row."""

    FIXTURE = Path(__file__).parent / "test_fixtures" / "sell-only-v0.1.18.sql"
    SETTINGS_TABLES = {"settings", "strategy_settings"}  # new defaults may be added

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "kryllix.sqlite3"
        with sqlite3.connect(self.db_path, factory=app.ClosingConnection) as db:
            db.executescript(self.FIXTURE.read_text(encoding="utf-8"))
        self.before = self._snapshot(self.db_path)
        self.console = patch.object(app, "_console_log").start()
        self.addCleanup(patch.stopall)

    @staticmethod
    def _snapshot(path: Path) -> dict[str, list[tuple]]:
        with sqlite3.connect(path, factory=app.ClosingConnection) as db:
            tables = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'sqlite_sequence'"
            )]
            return {table: sorted(db.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr)
                    for table in tables}

    def _version(self, path: Path) -> int:
        with sqlite3.connect(path, factory=app.ClosingConnection) as db:
            return db.execute("PRAGMA user_version").fetchone()[0]

    def _backups(self) -> list[Path]:
        return sorted((self.db_path.parent / "backups").glob("*.sqlite3"))

    def test_fixture_is_a_sell_only_release_database(self) -> None:
        self.assertEqual(self._version(self.db_path), 0)
        self.assertFalse(any(name.startswith("buy_") for name in self.before))
        self.assertTrue(self.before["market_entries"] and self.before["trade_sessions"])

    def test_switches_survive_upgrade_and_reinstall(self) -> None:
        """Every on/off switch the user set in 0.1.18 keeps its value after upgrading,
        and keeps it again after a reinstall that reuses the same data folder."""
        with sqlite3.connect(self.db_path, factory=app.ClosingConnection) as db:
            db.executemany(
                "INSERT OR REPLACE INTO strategy_settings VALUES (?, ?, ?)",
                [(app.STRATEGY_ID, "auto_save_session", "true"),
                 (app.STRATEGY_ID, "auto_generate_session", "true"),
                 (app.STRATEGY_ID, "session_cutoff_time", '"16:10"')],
            )
            db.execute("INSERT OR REPLACE INTO settings VALUES ('desktop_alerts', 'false')")
        for _ in range(2):  # upgrade, then a reinstall that starts the app again
            app.initialize_db(self.db_path)
            with app.connect_db(self.db_path) as db:
                strategy = app._read_strategy_settings(db)
                integration = app._read_integration_settings(db)
            self.assertTrue(strategy["auto_save_session"])
            self.assertTrue(strategy["auto_generate_session"])
            self.assertEqual(strategy["session_cutoff_time"], "16:10")
            self.assertFalse(integration["desktop_alerts"])
        with app.connect_db(self.db_path) as db:
            buying.update_settings(db, {"auto_save_session": True})
        app.initialize_db(self.db_path)
        with app.connect_db(self.db_path) as db:
            self.assertTrue(buying.read_settings(db)["auto_save_session"])

    def test_upgrade_keeps_every_sell_row_and_adds_the_buy_tables(self) -> None:
        app.initialize_db(self.db_path)
        after = self._snapshot(self.db_path)
        for table, rows in self.before.items():
            if table in self.SETTINGS_TABLES:
                self.assertTrue(set(rows) <= set(after[table]), table)
            else:
                self.assertEqual(after[table], rows, table)
        self.assertTrue({"buy_sessions", "buy_entries", "market_daily_cache"} <= set(after))
        self.assertEqual(self._version(self.db_path), app.SCHEMA_VERSION)
        with app.connect_db(self.db_path) as db:
            self.assertFalse(app._read_integration_settings(db)["desktop_alerts"])  # user choice kept
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_upgrade_first_saves_a_restorable_copy(self) -> None:
        app.initialize_db(self.db_path)
        backups = self._backups()
        self.assertEqual(len(backups), 1)
        self.assertIn("before-upgrade-v0-to-v", backups[0].name)
        self.assertEqual(self._snapshot(backups[0]), self.before)
        self.assertEqual(self._version(backups[0]), 0)

    def test_later_starts_are_idempotent_and_make_no_more_copies(self) -> None:
        app.initialize_db(self.db_path)
        upgraded = self._snapshot(self.db_path)
        app.initialize_db(self.db_path)
        app.initialize_db(self.db_path)
        self.assertEqual(self._snapshot(self.db_path), upgraded)
        self.assertEqual(len(self._backups()), 1)

    def test_a_failed_step_rolls_everything_back(self) -> None:
        with patch.object(buying, "initialize", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                app.initialize_db(self.db_path)
        self.assertEqual(self._snapshot(self.db_path), self.before)  # no buy_ tables, rows intact
        self.assertEqual(self._version(self.db_path), 0)
        self.assertEqual(len(self._backups()), 1)
        self.assertIn("rolled back", self.console.call_args.args[0])
        app.initialize_db(self.db_path)  # the next start retries and succeeds
        self.assertEqual(self._version(self.db_path), app.SCHEMA_VERSION)

    def test_a_new_install_needs_no_backup(self) -> None:
        fresh = Path(self.temp_dir.name) / "fresh" / "kryllix.sqlite3"
        app.initialize_db(fresh)
        self.assertEqual(self._version(fresh), app.SCHEMA_VERSION)
        self.assertFalse((fresh.parent / "backups").exists())

    def test_only_the_newest_copies_are_kept(self) -> None:
        folder = self.db_path.parent / "backups"
        folder.mkdir()
        for index in range(7):
            (folder / f"kryllix-before-upgrade-v0-to-v1-2026010{index}-000000.sqlite3").write_bytes(b"")
        app.initialize_db(self.db_path)
        self.assertEqual(len(self._backups()), app.UPGRADE_BACKUPS_KEPT)


class PerformanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "kryllix.sqlite3"
        app.initialize_db(self.db_path)

    def test_database_uses_write_ahead_logging(self) -> None:
        with app.connect_db(self.db_path) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 1)  # NORMAL

    def test_market_cache_is_pruned_once_a_day(self) -> None:
        app._MARKET_CACHE_PRUNED.pop(str(self.db_path), None)
        with patch.object(app, "_prune_market_cache") as prune, app.connect_db(self.db_path) as db:
            for _ in range(3):
                app._prune_market_cache_daily(db, self.db_path, date(2026, 12, 15))
            app._prune_market_cache_daily(db, self.db_path, date(2026, 12, 16))
        self.assertEqual(prune.call_count, 2)


class AppUpdateTests(unittest.TestCase):
    """Updates come through the license service, so the releases repo stays private."""

    UPDATE = {
        "version": "9.1.0", "title": "Kryllix Trade 9.1.0", "notes": "Fixes", "published_at": "2026-12-16T10:00:00Z",
        "asset_id": "77", "file_name": "KryllixTrade-Setup-9.1.0.exe", "size": 11,
        "sha256": hashlib.sha256(b"installer!!").hexdigest(),
    }
    LINK = "https://release-assets.githubusercontent.com/github-production-release-asset/77?sig=x"

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "kryllix.sqlite3"
        app.initialize_db(self.db_path)
        patch.object(app, "APP_VERSION", "0.1.20").start()
        patch.object(app, "UPDATE_DIR", Path(self.temp_dir.name) / "updates").start()
        patch.object(app, "_console_log").start()
        patch.object(app, "_load_license_credentials", return_value={
            "email": "a@b.co", "license_key": "k", "machine_id": "0" * 32}).start()
        self.notify = patch.object(app, "_send_desktop_notification", return_value=True).start()
        self.addCleanup(patch.stopall)
        saved = dict(app.UPDATE_STATE)
        self.addCleanup(lambda: app.UPDATE_STATE.update(saved))
        app.UPDATE_STATE.update(checked_at=None, latest=None, error=None, installing=False, install_error=None)

    def _service(self, update=None, active=True, has_update=True, link=""):
        return {"active": active, "message": "" if active else "This license has been deactivated.",
                "end_date": "", "name": "", "has_update_info": has_update, "update": update, "download_url": link}

    def _download(self, body):
        response = MagicMock()
        response.__enter__.return_value = response
        chunks = iter([body])
        response.read.side_effect = lambda size=-1: next(chunks, b"")
        return response

    def test_versions_compare_numerically(self) -> None:
        self.assertGreater(app._version_tuple("v0.1.20"), app._version_tuple("0.1.9.99"))
        self.assertEqual(app._version_tuple("0.2"), (0, 2, 0, 0))
        self.assertIsNone(app._version_tuple("dev"))

    def test_license_service_is_asked_and_update_announced_once(self) -> None:
        with patch.object(app, "_request_license_validation", return_value=self._service(self.UPDATE)) as service:
            status = app.check_for_update(self.db_path)
            app.check_for_update(self.db_path)
        self.assertEqual(service.call_args.kwargs["action"], "update_check")
        self.assertTrue(status["available"])
        self.assertEqual(status["latest"]["version"], "9.1.0")
        self.assertEqual(self.notify.call_count, 1)

    def test_same_version_or_nothing_published_is_not_offered(self) -> None:
        for update in ({**self.UPDATE, "version": "0.1.20"}, None):
            with patch.object(app, "_request_license_validation", return_value=self._service(update)):
                self.assertFalse(app.check_for_update(self.db_path)["available"])
        self.notify.assert_not_called()

    def test_inactive_license_or_old_service_explains_why(self) -> None:
        with patch.object(app, "_request_license_validation", return_value=self._service(active=False)):
            self.assertIn("deactivated", app.check_for_update(self.db_path)["error"])
        with patch.object(app, "_request_license_validation", return_value=self._service(has_update=False)):
            self.assertIn("license-service.gs", app.check_for_update(self.db_path)["error"])

    def test_offline_check_keeps_the_last_answer(self) -> None:
        with patch.object(app, "_request_license_validation", return_value=self._service(self.UPDATE)):
            app.check_for_update(self.db_path)
        with patch.object(app, "_request_license_validation", side_effect=app.RequestError("Could not reach")):
            status = app.check_for_update(self.db_path)
        self.assertTrue(status["available"])
        self.assertIn("Could not reach", status["error"])

    def test_download_is_verified_before_it_runs(self) -> None:
        latest = app._parse_update(self.UPDATE)
        with patch.object(app.urllib.request, "urlopen", return_value=self._download(b"installer!!")):
            self.assertEqual(app._download_update(latest, self.LINK).read_bytes(), b"installer!!")
        with patch.object(app.urllib.request, "urlopen", return_value=self._download(b"tampered!!!")), \
                self.assertRaisesRegex(app.RequestError, "did not match"):
            app._download_update(latest, self.LINK)
        with self.assertRaisesRegex(app.RequestError, "not a GitHub download"):
            app._download_update(latest, "https://example.com/KryllixTrade-Setup.exe")

    def test_install_gets_a_fresh_link_and_starts_the_silent_installer(self) -> None:
        with patch.object(app, "_request_license_validation", return_value=self._service(self.UPDATE)):
            app.check_for_update(self.db_path)
        started = threading.Event()
        environment = {}
        startfile = MagicMock(side_effect=lambda *args: (environment.update(os.environ), started.set()))
        with patch.dict(app.os.environ), \
                patch.object(app, "_can_install_update", return_value=True), \
                patch.object(app, "_request_license_validation", return_value=self._service(link=self.LINK)) as service, \
                patch.object(app.os, "startfile", startfile, create=True), \
                patch.object(app.urllib.request, "urlopen", return_value=self._download(b"installer!!")):
            app.install_update()
            self.assertTrue(started.wait(5))
        self.assertEqual(service.call_args.kwargs["extra"], {"asset_id": "77"})
        self.assertIn("/SILENT", startfile.call_args[0][2])
        self.assertIn("/RELAUNCH=1", startfile.call_args[0][2])
        # The relaunched app must not look like a child of this one.
        self.assertEqual(environment["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertIn('/LOG="', startfile.call_args[0][2])

    def test_installer_log_is_reviewed_after_restart(self) -> None:
        app.UPDATE_DIR.mkdir(parents=True)
        log = app.UPDATE_DIR / "install.log"
        log.write_text("2026-12-16 19:42:40.1   Log opened.\n2026-12-16 19:42:41.0   Installation process succeeded.\n")
        app._review_last_install()
        self.assertIsNone(app.UPDATE_STATE["install_error"])
        self.assertFalse(log.exists())
        log.write_text("2026-12-16 19:42:40.1   Log opened.\n2026-12-16 19:42:41.0   Fatal exception during installation process (EAbort):\n")
        app._review_last_install()
        self.assertIn("did not finish: Fatal exception", app.UPDATE_STATE["install_error"])
        self.assertTrue((app.UPDATE_DIR / "install-last.log").exists())

    def test_tray_offers_the_update(self) -> None:
        controller = app._TrayController("http://127.0.0.1:1/", lambda: None, self.db_path)
        self.assertNotEqual(controller.menu()[0]["key"], "update")
        with patch.object(app, "_request_license_validation", return_value=self._service(self.UPDATE)):
            app.check_for_update(self.db_path)
        self.assertEqual(controller.menu()[0]["label"], "Install update: version 9.1.0")

    def test_license_request_carries_the_action(self) -> None:
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({"active": True, "update": self.UPDATE}).encode()
        with patch.object(app.urllib.request, "urlopen", return_value=response) as urlopen:
            result = app._request_license_validation("https://script.google.com/x", "a@b.co", "k", "0" * 32,
                                                     action="update_download", extra={"asset_id": "77"})
        sent = json.loads(urlopen.call_args[0][0].data)
        self.assertEqual((sent["action"], sent["asset_id"]), ("update_download", "77"))
        self.assertTrue(result["has_update_info"])


class RemoteAccessTests(unittest.TestCase):
    """Other devices (home network or Tailscale) need the password once one is set."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "kryllix.sqlite3"
        app.initialize_db(self.db_path)
        original = app.connect_db
        patch.object(app, "connect_db", side_effect=lambda path=None: original(self.db_path)).start()
        patch.object(app, "_console_log").start()
        self.addCleanup(patch.stopall)
        app._REMOTE_CACHE["settings"] = None
        app._LOGIN_FAILURES.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def _call(self, path, body=None, cookie=""):
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        request = Request(f"{self.base}{path}", data=None if body is None else json.dumps(body).encode(),
                          method="GET" if body is None else "POST", headers=headers)
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.read(), response.headers
        except HTTPError as error:
            with error:
                return error.code, error.read(), error.headers

    def _set_password(self, password):
        with app.connect_db(self.db_path) as db:
            app.update_remote_settings(db, {"password": password})

    def test_no_password_keeps_todays_behaviour(self) -> None:
        with patch.object(app, "_is_this_pc", return_value=False):
            self.assertEqual(self._call("/api/version")[0], 200)

    def test_other_devices_sign_in_with_the_password(self) -> None:
        self._set_password("tailscale-pass")
        with patch.object(app, "_is_this_pc", return_value=False):
            status, body, _ = self._call("/")
            self.assertEqual(status, 401)
            self.assertIn(b"Sign in", body)
            self.assertEqual(self._call("/api/version")[0], 401)
            self.assertEqual(self._call("/api/remote/login", {"password": "wrong-one"})[0], 401)
            status, _, headers = self._call("/api/remote/login", {"password": "tailscale-pass"})
            self.assertEqual(status, 200)
            cookie = headers["Set-Cookie"].split(";", 1)[0]
            self.assertIn("HttpOnly", headers["Set-Cookie"])
            self.assertEqual(self._call("/api/version", cookie=cookie)[0], 200)
            # Changing the password signs every other device out.
            self._set_password("a-new-password")
            app._REMOTE_CACHE["settings"] = None
            self.assertEqual(self._call("/api/version", cookie=cookie)[0], 401)
        # The PC running the app never needs the password.
        self.assertEqual(self._call("/api/version")[0], 200)

    def test_switching_off_blocks_other_devices_at_once(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.update_remote_settings(db, {"network_access": False})
        with patch.object(app, "_is_this_pc", return_value=False):
            self.assertEqual(self._call("/")[0], 403)
            self.assertEqual(self._call("/api/version")[0], 403)
        self.assertEqual(self._call("/api/version")[0], 200)

    def test_wrong_passwords_are_throttled(self) -> None:
        self._set_password("tailscale-pass")
        with patch.object(app, "_is_this_pc", return_value=False):
            for _ in range(5):
                self.assertEqual(self._call("/api/remote/login", {"password": "nope-nope"})[0], 401)
            self.assertEqual(self._call("/api/remote/login", {"password": "tailscale-pass"})[0], 429)

    def test_settings_change_only_on_this_pc(self) -> None:
        status, body, _ = self._call("/api/remote-access", {"app_port": 47900, "password": "longenough"})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual((result["app_port"], result["password_set"]), (47900, True))
        self.assertNotIn("password_hash", result)
        with patch.object(app, "_is_this_pc", return_value=False):
            app._REMOTE_CACHE["settings"] = None
            status, _, _ = self._call("/api/remote/login", {"password": "longenough"})
        with patch.object(app, "_is_this_pc", side_effect=lambda client: False), \
                patch.object(app, "_authorize_remote", return_value=True):
            self.assertEqual(self._call("/api/remote-access", {"network_access": False})[0], 403)
        for bad in ({"app_port": 80}, {"app_port": app.DHAN_CALLBACK_PORT}, {"password": "short"}):
            self.assertEqual(self._call("/api/remote-access", bad)[0], 400)

    def test_busy_port_falls_back_to_a_free_one(self) -> None:
        busy = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        self.addCleanup(busy.server_close)
        with app.connect_db(self.db_path) as db:
            app.update_remote_settings(db, {"app_port": busy.server_port, "network_access": False})
        server, port, network = app._start_app_server()
        self.addCleanup(server.server_close)
        self.assertFalse(network)
        self.assertNotEqual(port, busy.server_port)
        self.assertTrue(app.REMOTE_STATE["port_fallback"])
        app.REMOTE_STATE.update(active_port=None, port_fallback=False, network_access=None)


class ErrorHandlingAndLogTests(unittest.TestCase):
    """Unexpected errors are logged and answered clearly; the log folder can be opened."""

    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def _post(self, path: str):
        return urlopen(Request(f"{self.base}{path}", data=b"{}", method="POST",
                               headers={"Content-Type": "application/json"}), timeout=5)

    def test_an_unexpected_error_is_logged_and_answered_with_a_readable_message(self) -> None:
        with patch.object(app, "_log_folder_info", side_effect=KeyError("boom")), \
                patch.object(app, "_log_exception") as logged:
            with self.assertRaises(HTTPError) as context:
                urlopen(f"{self.base}/api/logs", timeout=5)
            with context.exception:
                self.assertEqual(context.exception.code, 500)
                message = json.loads(context.exception.read())["error"]
        self.assertIn("Something went wrong (KeyError)", message)
        self.assertIn("Settings & data", message)
        self.assertIn("/api/logs failed", logged.call_args.args[0])

    def test_log_folder_details_and_open_from_this_pc(self) -> None:
        with urlopen(f"{self.base}/api/logs", timeout=5) as response:
            info = json.loads(response.read())
        self.assertEqual(info["folder"], str(app.LOG_DIR))
        self.assertTrue(info["can_open"])
        with patch.object(app, "_open_log_folder") as opened, self._post("/api/logs/open") as response:
            self.assertEqual(json.loads(response.read())["folder"], str(app.LOG_DIR))
        opened.assert_called_once()

    def test_license_poll_uses_the_cached_check(self) -> None:
        with patch.object(app, "_refresh_license_status", return_value={"active": True}) as check:
            with urlopen(f"{self.base}/api/license/status", timeout=5) as response:
                self.assertTrue(json.loads(response.read())["active"])
            with urlopen(f"{self.base}/api/license/status?refresh=1", timeout=5):
                pass
        self.assertEqual([c.kwargs["force"] for c in check.call_args_list], [False, True])

    def test_other_lan_devices_cannot_open_the_folder(self) -> None:
        with patch.object(app, "_is_this_pc", return_value=False), \
                patch.object(app, "_open_log_folder") as opened:
            with self.assertRaises(HTTPError) as context:
                self._post("/api/logs/open")
            with context.exception:
                self.assertEqual(context.exception.code, 403)
        opened.assert_not_called()
        self.assertFalse(app._is_this_pc("203.0.113.9"))
        self.assertTrue(app._is_this_pc("127.0.0.1"))

    def test_a_database_that_cannot_open_stops_startup_with_a_clear_message(self) -> None:
        with patch.object(app.sys, "argv", ["KryllixTrade.exe"]), \
                patch.object(app, "_acquire_app_mutex", return_value=object()), \
                patch.object(app, "_setup_logging"), \
                patch.object(app, "_log_exception") as logged, \
                patch.object(app, "initialize_db", side_effect=sqlite3.DatabaseError("file is not a database")), \
                patch.object(app, "_show_fatal_error") as shown, \
                patch.object(app, "ThreadingHTTPServer") as server:
            self.assertEqual(app.main(), 1)
        server.assert_not_called()
        logged.assert_called_once()
        self.assertIn("file is not a database", shown.call_args.args[0])
        self.assertIn(str(app.LOG_FILE), shown.call_args.args[0])

    def test_messages_and_server_errors_reach_the_log_file(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        app._LOGGER.addHandler(handler)
        previous = app._LOGGER.level
        app._LOGGER.setLevel(logging.INFO)
        self.addCleanup(app._LOGGER.setLevel, previous)
        self.addCleanup(app._LOGGER.removeHandler, handler)
        with patch.object(app.sys, "stdout", None):
            app._console_log("Market cache: HTTP 429")
            app._console_log("GET /x 200", level=logging.DEBUG)
        self.assertIn("Market cache: HTTP 429", stream.getvalue())
        self.assertNotIn("GET /x 200", stream.getvalue())


class DhanCredentialFailoverTests(unittest.TestCase):
    PRIMARY = {"client_id": "1100000001", "pin": "123456", "totp_secret": "JBSWY3DPEHPK3PXP"}
    BACKUP = {"client_id": "2200000002", "pin": "654321", "totp_secret": "KRSXG5CTMVRXEZLU"}

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        app.initialize_db(self.db_path)
        for patcher in (
            patch.object(app, "DB_PATH", self.db_path),
            patch.object(app, "_protect_secret", side_effect=lambda data, purpose: data),
            patch.object(app, "_unprotect_secret", side_effect=lambda data: data),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        for state in app.DHAN_TOKEN_STATES.values():
            state.update(last_attempt=None, last_error="", client_id="",
                         last_success=None, last_generated_token="")
        self.addCleanup(app._reset_dhan_token_states)
        self.valid = (datetime.now(app.IST) + timedelta(hours=20)).isoformat()

    def save_sets(self, *, tokens: bool = False) -> None:
        with app.connect_db(self.db_path) as db:
            self.assertEqual(app.save_dhan_credentials(db, dict(self.PRIMARY)), 1)
            self.assertEqual(
                app.save_dhan_credentials(db, {**self.BACKUP, "credential_set": "new"}), 2
            )
            if tokens:
                for credential_set, token in ((1, "primary-token"), (2, "backup-token")):
                    credentials = app._load_dhan_credentials(db, credential_set)
                    credentials.update(access_token=token, access_token_expiry=self.valid)
                    app._save_dhan_credentials(db, credentials, credential_set)
            db.commit()

    def token_for(self, credentials: dict[str, str]) -> dict[str, str]:
        if credentials["client_id"] == self.PRIMARY["client_id"]:
            raise app.DhanApiError(
                "Dhan POST /app/generateAccessToken returned an error: DH-901: Invalid PIN"
            )
        return {**credentials, "access_token": "backup-token", "access_token_expiry": self.valid}

    def test_old_single_set_table_is_widened_for_backup_sets(self) -> None:
        old = Path(self.temp_dir.name) / "old.sqlite3"
        with sqlite3.connect(old) as db:
            db.execute(
                "CREATE TABLE dhan_credentials (credential_id INTEGER PRIMARY KEY "
                "CHECK (credential_id = 1), encrypted_payload BLOB NOT NULL, updated_at TEXT NOT NULL)"
            )
            db.execute("INSERT INTO dhan_credentials VALUES (1, x'7b7d', '2026-01-01')")
        app.initialize_db(old)
        with app.connect_db(old) as db:
            db.execute("INSERT INTO dhan_credentials VALUES (2, x'7b7d', '2026-01-02')")
            self.assertEqual(app._dhan_credential_set_ids(db), [1, 2])
            db.execute("INSERT INTO dhan_credentials VALUES (9, x'7b7d', '2026-01-02')")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO dhan_credentials VALUES (0, x'7b7d', '2026-01-02')")

    def test_backup_sets_are_validated_and_shown_masked(self) -> None:
        self.save_sets()
        with app.connect_db(self.db_path) as db:
            with self.assertRaisesRegex(app.RequestError, "already saved as Dhan account 1"):
                app.save_dhan_credentials(db, {**self.PRIMARY, "credential_set": "new"})
            with self.assertRaisesRegex(app.RequestError, "valid Dhan API key"):
                app.save_dhan_credentials(db, {"client_id": "3300000003", "credential_set": "new"})
            sets = app._dhan_credential_sets_payload(db, datetime.now(app.IST))
            status = app._automation_status(db)
        self.assertEqual([item["credential_set"] for item in sets], [1, 2])
        self.assertEqual(sets[0]["client_id_masked"], "••••0001")
        self.assertEqual(sets[1]["client_id_masked"], "••••0002")
        self.assertTrue(sets[0]["active"])
        dumped = json.dumps(status)
        for secret in ("1100000001", "2200000002", "123456", "654321",
                       self.PRIMARY["totp_secret"], self.BACKUP["totp_secret"]):
            self.assertNotIn(secret, dumped)

    def test_token_generation_fails_over_to_the_backup_set_and_stays_there(self) -> None:
        self.save_sets()
        logs: list[str] = []
        with patch.object(app, "_generate_dhan_token_with_totp", side_effect=self.token_for) as generate, \
                patch.object(app, "_console_log", side_effect=lambda message, **_: logs.append(message)), \
                app.connect_db(self.db_path) as db:
            credentials = app._ensure_dhan_credentials(db)
            self.assertEqual(credentials["client_id"], self.BACKUP["client_id"])
            self.assertEqual(credentials["access_token"], "backup-token")
            self.assertEqual(app._active_dhan_credential_set(db), 2)
            self.assertEqual(generate.call_count, 2)
            again = app._ensure_dhan_credentials(db)
            self.assertEqual(again["access_token"], "backup-token")
            self.assertEqual(generate.call_count, 2)
            failover = app._dhan_last_failover(db)
        self.assertEqual((failover["from_set"], failover["to_set"]), (1, 2))
        self.assertIn("DH-901", failover["reason"])
        joined = " ".join(logs)
        self.assertIn("switched to Dhan account 2", joined)
        for secret in ("2200000002", "654321", self.BACKUP["totp_secret"], "backup-token"):
            self.assertNotIn(secret, joined)

    def test_named_set_and_single_set_never_fail_over(self) -> None:
        with app.connect_db(self.db_path) as db:
            app.save_dhan_credentials(db, dict(self.PRIMARY))
            with patch.object(app, "_generate_dhan_token_with_totp", side_effect=self.token_for):
                with self.assertRaisesRegex(app.DhanAuthorizationError, "DH-901"):
                    app._ensure_dhan_credentials(db)
        app._reset_dhan_token_states()
        self.save_sets()
        with app.connect_db(self.db_path) as db, \
                patch.object(app, "_generate_dhan_token_with_totp", side_effect=self.token_for):
            with self.assertRaises(app.DhanAuthorizationError):
                app._ensure_dhan_credentials(db, credential_set=1)
            self.assertEqual(app._active_dhan_credential_set(db), 1)

    def test_market_data_call_switches_set_when_dhan_rejects_the_account(self) -> None:
        self.save_sets(tokens=True)
        with app.connect_db(self.db_path) as db:
            client = app.DhanApi(app._ensure_dhan_credentials(db))
        self.assertEqual(client.credential_set, 1)
        with patch.object(app, "_request_dhan_json", side_effect=[
            app.DhanApiError("Dhan POST /marketfeed/ltp failed with HTTP 401: DH-901: Client ID or token invalid"),
            {"data": {"ok": True}},
        ]) as request, patch.object(app, "_pace_dhan_data_request"):
            result = client.post("/marketfeed/ltp", {"IDX_I": [13]})
        self.assertEqual(result, {"data": {"ok": True}})
        self.assertEqual(request.call_args_list[1].kwargs["headers"], {
            "access-token": "backup-token", "client-id": self.BACKUP["client_id"],
        })
        self.assertEqual(client.credential_set, 2)
        with app.connect_db(self.db_path) as db:
            self.assertEqual(app._active_dhan_credential_set(db), 2)
            # The rejected primary set is not picked straight back by the next token check.
            self.assertEqual(app._ensure_dhan_credentials(db)["client_id"], self.BACKUP["client_id"])

    def test_order_calls_bad_requests_and_offline_errors_do_not_switch_sets(self) -> None:
        self.save_sets(tokens=True)
        with app.connect_db(self.db_path) as db:
            credentials = app._ensure_dhan_credentials(db)
        for path, error in (
            ("/super/orders", app.DhanApiError("Dhan POST /super/orders failed with HTTP 401: DH-901")),
            ("/charts/intraday", app.DhanApiError("Dhan POST /charts/intraday failed with HTTP 400: DH-905: bad input")),
            ("/charts/intraday", app.DhanOfflineError(app.DHAN_OFFLINE_MESSAGE)),
        ):
            with self.subTest(path=path, error=str(error)):
                client = app.DhanApi(credentials)
                with patch.object(app, "_request_dhan_json", side_effect=error) as request, \
                        patch.object(app, "_pace_dhan_data_request"):
                    with self.assertRaises(app.DhanApiError):
                        client.post(path, {"securityId": "1"})
                self.assertEqual(request.call_count, 1)
                self.assertEqual(client.credential_set, 1)
        pinned = app.DhanApi(credentials, pinned=True)
        with patch.object(app, "_request_dhan_json",
                          side_effect=app.DhanApiError("HTTP 403: DH-902")) as request:
            with self.assertRaises(app.DhanApiError):
                pinned.get("/profile")
        self.assertEqual(request.call_count, 1)
        with app.connect_db(self.db_path) as db:
            self.assertEqual(app._active_dhan_credential_set(db), 1)

    def test_order_modifies_go_to_the_account_that_placed_the_order(self) -> None:
        self.save_sets(tokens=True)
        with app.connect_db(self.db_path) as db:
            backup_api = app.DhanApi(app._ensure_dhan_credentials(db, credential_set=2))
        cache: dict[str, object] = {}
        owner = app._dhan_order_api(self.db_path, backup_api, self.PRIMARY["client_id"], cache)
        self.assertEqual(owner.client_id, self.PRIMARY["client_id"])
        self.assertTrue(owner.pinned)
        self.assertIs(app._dhan_order_api(self.db_path, backup_api, self.BACKUP["client_id"], cache), backup_api)
        self.assertIs(app._dhan_order_api(self.db_path, backup_api, "", cache), backup_api)
        missing = app._dhan_order_api(self.db_path, backup_api, "9900000009", cache)
        with self.assertRaisesRegex(app.DhanApiError, "••••0009.*no longer saved"):
            missing.put("/super/orders/1", {})

    def test_any_account_can_be_primary_and_leads_failover(self) -> None:
        self.save_sets()
        third = {"client_id": "3300000003", "pin": "111111", "totp_secret": "MFRGGZDFMZTWQ2LK"}
        with app.connect_db(self.db_path) as db:
            for index in range(3, 8):
                app.save_dhan_credentials(db, {
                    **third, "client_id": f"33000000{index:02d}", "credential_set": "new",
                })
            self.assertEqual(app._dhan_credential_set_ids(db), [1, 2, 3, 4, 5, 6, 7])
            self.assertEqual(app._primary_dhan_credential_set(db), 1)
            app.set_primary_dhan_credential_set(db, {"credential_set": 3})
            self.assertEqual(app._primary_dhan_credential_set(db), 3)
            self.assertEqual(app._active_dhan_credential_set(db), 3)
            self.assertEqual(app._dhan_failover_order(db)[:3], [3, 1, 2])
            sets = app._dhan_credential_sets_payload(db, datetime.now(app.IST))
            self.assertEqual([item["credential_set"] for item in sets][:2], [3, 1])
            self.assertTrue(sets[0]["primary"] and sets[0]["active"])
            with self.assertRaisesRegex(app.RequestError, "not saved"):
                app.set_primary_dhan_credential_set(db, {"credential_set": 12})
            # Removing the primary account hands the role to the oldest remaining account.
            app._revoke_dhan_credentials(db, 3)
            self.assertEqual(app._primary_dhan_credential_set(db), 1)

        def generate(credentials: dict[str, str]) -> dict[str, str]:
            if credentials["client_id"] == "3300000004":
                return {**credentials, "access_token": "four", "access_token_expiry": self.valid}
            raise app.DhanApiError("DH-901: Invalid PIN")

        with app.connect_db(self.db_path) as db:
            app.set_primary_dhan_credential_set(db, {"credential_set": 2})
            with patch.object(app, "_generate_dhan_token_with_totp", side_effect=generate):
                credentials = app._ensure_dhan_credentials(db)
            self.assertEqual(credentials["client_id"], "3300000004")
            self.assertEqual(app._active_dhan_credential_set(db), 4)
            self.assertEqual(app._primary_dhan_credential_set(db), 2)

    def test_each_account_has_its_own_connection_test(self) -> None:
        self.save_sets(tokens=True)
        profile = {"dhanClientId": self.BACKUP["client_id"], "dataPlan": "Active",
                   "dhanClientName": "Backup Holder", "dataValidity": "2027-01-01"}
        with patch.object(app, "_request_dhan_json", return_value=profile) as request:
            result = app.check_dhan_credential_set(2)
        self.assertTrue(result["ok"])
        self.assertIn("data valid to 2027-01-01", result["message"])
        self.assertEqual(request.call_args.kwargs["headers"]["client-id"], self.BACKUP["client_id"])
        with patch.object(app, "_request_dhan_json",
                          side_effect=app.DhanApiError("HTTP 401: DH-901: invalid token")):
            failed = app.check_dhan_credential_set(1)
        self.assertFalse(failed["ok"])
        self.assertIn("DH-901", failed["message"])
        with app.connect_db(self.db_path) as db:
            # A connection test never moves Dhan calls to another account.
            self.assertEqual(app._active_dhan_credential_set(db), 1)
            sets = {item["credential_set"]: item for item in
                    app._dhan_credential_sets_payload(db, datetime.now(app.IST))}
        self.assertTrue(sets[2]["last_test"]["ok"])
        self.assertFalse(sets[1]["last_test"]["ok"])
        with self.assertRaisesRegex(app.RequestError, "not saved"):
            app.check_dhan_credential_set(9)

    def test_renaming_an_account_keeps_its_secrets_and_token(self) -> None:
        self.save_sets(tokens=True)
        with app.connect_db(self.db_path) as db:
            app.save_dhan_credentials(db, {
                "credential_set": 2, "client_id": "", "nickname": "Family",
            })
            saved = app._load_dhan_credentials(db, 2)
            sets = app._dhan_credential_sets_payload(db, datetime.now(app.IST))
        self.assertEqual(saved["nickname"], "Family")
        self.assertEqual(saved["pin"], self.BACKUP["pin"])
        self.assertEqual(saved["access_token"], "backup-token")
        self.assertEqual(sets[1]["nickname"], "Family")

    def test_use_remove_and_revoke_credential_sets(self) -> None:
        self.save_sets()
        with app.connect_db(self.db_path) as db:
            app.use_dhan_credential_set(db, {"credential_set": 2})
            self.assertEqual(app._active_dhan_credential_set(db), 2)
            self.assertEqual(app._load_dhan_credentials(db)["client_id"], self.BACKUP["client_id"])
            with self.assertRaisesRegex(app.RequestError, "not saved"):
                app.use_dhan_credential_set(db, {"credential_set": 4})
            # Re-saving the primary set means it was fixed, so calls return to it.
            app.save_dhan_credentials(db, {"client_id": self.PRIMARY["client_id"]})
            self.assertEqual(app._active_dhan_credential_set(db), 1)
            app._revoke_dhan_credentials(db, 2)
            self.assertEqual(app._dhan_credential_set_ids(db), [1])
            app.save_dhan_credentials(db, {**self.BACKUP, "credential_set": "new"})
            app._revoke_dhan_credentials(db)
            self.assertEqual(app._dhan_credential_set_ids(db), [])
            self.assertIsNone(app._load_dhan_credentials(db))
            self.assertIsNone(app._ensure_dhan_credentials(db))


class PrintStylesheetTests(unittest.TestCase):
    def test_print_css_keeps_option_buying_overview_visible(self) -> None:
        css = (Path(__file__).resolve().parent / "static" / "app.css").read_text(encoding="utf-8")
        print_block = css.split("@media print", 1)[1]
        self.assertIn("#view-overview.view.active", print_block)
        self.assertIn("#view-buy-overview.view.active", print_block)


if __name__ == "__main__":
    unittest.main()
