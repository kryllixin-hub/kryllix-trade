-- SELL-only database as created by Kryllix Trade 0.1.18 (the live release before the BUY
-- strategy), with sample sessions, quotes, holdings, alerts and settings. Used by the
-- database upgrade tests; regenerate only from a 0.1.18 install.
BEGIN TRANSACTION;
CREATE TABLE alerts (
                alert_id INTEGER PRIMARY KEY,
                event_key TEXT NOT NULL UNIQUE,
                session_date TEXT NOT NULL,
                option_type TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                event_time TEXT NOT NULL,
                created_at TEXT NOT NULL,
                delivered INTEGER NOT NULL DEFAULT 0,
                dismissed INTEGER NOT NULL DEFAULT 0
            );
INSERT INTO "alerts" VALUES(1,'k1','2026-12-02','PUT','target','PUT target','hit','2026-12-02T13:05:00+05:30','2026-12-02T16:30:00+05:30',1,0);
CREATE TABLE app_license (
                license_id INTEGER PRIMARY KEY CHECK (license_id = 1),
                encrypted_payload BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );
CREATE TABLE automation_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL CHECK (category IN ('cutoff', 'gap')),
                action TEXT NOT NULL,
                session_date TEXT NOT NULL DEFAULT '',
                option_type TEXT NOT NULL DEFAULT '',
                outcome TEXT NOT NULL,
                trigger TEXT NOT NULL DEFAULT 'automatic',
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
CREATE TABLE backtest_candles (
                run_id TEXT NOT NULL REFERENCES backtest_runs(run_id) ON DELETE CASCADE,
                session_date TEXT NOT NULL,
                security_id TEXT NOT NULL,
                timestamp INTEGER NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (run_id, session_date, security_id, timestamp)
            );
CREATE TABLE backtest_runs (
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
INSERT INTO "backtest_runs" VALUES('run-1','complete','2026-11-01','2026-12-01',20,20,'2026-12-02T16:30:00+05:30','2026-12-02T16:30:00+05:30','','{"total":1}');
CREATE TABLE contract_lot_sizes (
                session_date TEXT NOT NULL,
                option_type TEXT NOT NULL,
                expiry TEXT NOT NULL,
                strike REAL NOT NULL,
                security_id TEXT NOT NULL,
                lot_size INTEGER NOT NULL CHECK (lot_size > 0),
                source TEXT NOT NULL CHECK (source IN ('master', 'saved', 'manual')),
                updated_at TEXT NOT NULL,
                PRIMARY KEY (session_date, option_type, expiry, strike, security_id)
            );
CREATE TABLE daily_bars (
                session_date TEXT PRIMARY KEY,
                high REAL NOT NULL,
                low REAL NOT NULL,
                CHECK (high >= low)
            );
CREATE TABLE dhan_api_calls (
                call_id INTEGER PRIMARY KEY AUTOINCREMENT,
                call_key TEXT NOT NULL,
                action TEXT NOT NULL CHECK (
                    action IN (
                        'entry', 'gap_entry', 'gap_stop', 'gap_target', 'recalculated_stop'
                    )
                ),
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
            );
INSERT INTO "dhan_api_calls" VALUES(1,'c1','entry','2026-12-02','PUT','42733','NIFTY 08 DEC 26100 PUT','/v2/super/orders','{}','success','ord-1','PENDING','ok','2026-12-02T16:30:00+05:30');
CREATE TABLE dhan_credentials (
                credential_id INTEGER PRIMARY KEY CHECK (credential_id = 1),
                encrypted_payload BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );
CREATE TABLE dhan_orders (
                session_date TEXT NOT NULL,
                option_type TEXT NOT NULL,
                security_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (session_date, option_type)
            );
CREATE TABLE holidays (
                holiday_date TEXT PRIMARY KEY,
                description TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'manual'
            );
INSERT INTO "holidays" VALUES('2026-12-25','Christmas','nse');
CREATE TABLE live_test_candles (
                test_id INTEGER NOT NULL REFERENCES live_tests(test_id) ON DELETE CASCADE,
                security_id TEXT NOT NULL,
                option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
                timestamp INTEGER NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (test_id, security_id, timestamp)
            );
CREATE TABLE live_test_snapshots (
                id INTEGER PRIMARY KEY,
                test_id INTEGER NOT NULL REFERENCES live_tests(test_id) ON DELETE CASCADE,
                recorded_at TEXT NOT NULL,
                pnl REAL NOT NULL,
                prices_json TEXT NOT NULL
            );
CREATE TABLE live_tests (
                test_id INTEGER PRIMARY KEY CHECK (test_id = 1),
                session_date TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'stopped')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                legs_json TEXT NOT NULL
            );
CREATE TABLE market_cache_attempts (
                segment TEXT NOT NULL,
                instrument TEXT NOT NULL,
                security_id TEXT NOT NULL,
                session_date TEXT NOT NULL,
                attempted_at TEXT NOT NULL,
                error_message TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (segment, instrument, security_id, session_date)
            );
CREATE TABLE market_candle_cache (
                segment TEXT NOT NULL,
                instrument TEXT NOT NULL,
                security_id TEXT NOT NULL,
                session_date TEXT NOT NULL,
                timestamp INTEGER NOT NULL,
                open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
                close REAL NOT NULL, volume INTEGER NOT NULL,
                source TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (segment, instrument, security_id, session_date, timestamp)
            );
CREATE TABLE market_candle_coverage (
                segment TEXT NOT NULL,
                instrument TEXT NOT NULL,
                security_id TEXT NOT NULL,
                session_date TEXT NOT NULL,
                candle_count INTEGER NOT NULL,
                complete INTEGER NOT NULL,
                source TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (segment, instrument, security_id, session_date)
            );
CREATE TABLE market_entries (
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
                PRIMARY KEY (session_date, option_type)
            );
INSERT INTO "market_entries" VALUES('2026-12-02','PUT','2026-12-08',26100.0,'42733',65,216.95,54.24,379.65,379.65,654.45,'2026-12-02T09:31:00+05:30',216.95,'target','2026-12-02T13:05:00+05:30',54.24,54.24,162.71,10576.15,'2026-12-02T16:30:00+05:30','2026-12-02T16:30:00+05:30',379.65);
INSERT INTO "market_entries" VALUES('2026-12-03','CALL','2026-12-08',25700.0,'42743',65,197.15,49.29,345.0,345.0,542.8,'2026-12-03T09:40:00+05:30',197.15,'open',NULL,NULL,185.0,12.15,789.75,'2026-12-02T16:30:00+05:30','2026-12-02T16:30:00+05:30',345.0);
CREATE TABLE market_entry_tsl_history (
                session_date TEXT NOT NULL,
                option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
                data_as_of TEXT NOT NULL,
                trailing_stop REAL NOT NULL,
                active_stop REAL NOT NULL,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (session_date, option_type, data_as_of)
            );
CREATE TABLE market_snapshot_cache (
                session_date TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                kind TEXT NOT NULL,
                security_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY (session_date, observed_at, kind, security_id)
            );
CREATE TABLE option_quotes (
                id INTEGER PRIMARY KEY,
                expiry TEXT NOT NULL,
                option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
                strike REAL NOT NULL CHECK (strike > 0),
                high_2d REAL,
                low_2d REAL,
                open_interest INTEGER,
                updated_at TEXT NOT NULL,
                UNIQUE (expiry, option_type, strike)
            );
CREATE TABLE session_gap_scenarios (
                session_date TEXT NOT NULL REFERENCES trade_sessions(session_date) ON DELETE CASCADE,
                option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
                status TEXT NOT NULL CHECK (
                    status IN ('pending', 'not_triggered', 'triggered', 'unavailable', 'failed', 'no_normal_setup')
                ),
                result_json TEXT NOT NULL DEFAULT '{}',
                error_message TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (session_date, option_type)
            );
INSERT INTO "session_gap_scenarios" VALUES('2026-12-02','PUT','not_triggered','{}','','2026-12-02T16:30:00+05:30');
CREATE TABLE session_option_quotes (
                session_date TEXT NOT NULL REFERENCES trade_sessions(session_date) ON DELETE CASCADE,
                expiry TEXT NOT NULL,
                option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
                strike REAL NOT NULL,
                security_id TEXT NOT NULL,
                last_price REAL,
                high_2d REAL,
                low_2d REAL,
                open_interest INTEGER,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (session_date, expiry, option_type, strike)
            );
INSERT INTO "session_option_quotes" VALUES('2026-12-02','2026-12-08','PUT',26100.0,'42733',216.95,654.45,241.06,84500,'2026-12-02T16:30:00+05:30');
INSERT INTO "session_option_quotes" VALUES('2026-12-02','2026-12-08','CALL',25700.0,'42743',197.15,542.8,219.06,69100,'2026-12-02T16:30:00+05:30');
CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
INSERT INTO "settings" VALUES('symbol','"NIFTY"');
INSERT INTO "settings" VALUES('buffer_pct','0.15');
INSERT INTO "settings" VALUES('strike_step','50');
INSERT INTO "settings" VALUES('premium_pct','0.85');
INSERT INTO "settings" VALUES('min_open_interest','32000');
INSERT INTO "settings" VALUES('entry_discount_pct','10');
INSERT INTO "settings" VALUES('target_pct','75');
INSERT INTO "settings" VALUES('main_stop_pct','75');
INSERT INTO "settings" VALUES('trailing_stop_pct','10');
INSERT INTO "settings" VALUES('holdings_gap_stop_pct','10');
INSERT INTO "settings" VALUES('underlying_security_id','13');
INSERT INTO "settings" VALUES('holiday_source_url','"https://www.nseindia.com/api/holiday-master?type=trading"');
INSERT INTO "settings" VALUES('holiday_last_sync_at','""');
INSERT INTO "settings" VALUES('desktop_alerts','false');
INSERT INTO "settings" VALUES('gap_open_candle_repair_v2','"2026-12-15T12:07:48+05:30"');
CREATE TABLE strategy_settings (
                strategy_id TEXT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (strategy_id, key)
            );
INSERT INTO "strategy_settings" VALUES('nifty-two-day-premium','session_cutoff_time','"15:45"');
INSERT INTO "strategy_settings" VALUES('nifty-two-day-premium','entry_start_time','"09:30"');
CREATE TABLE trade_sessions (
                session_date TEXT PRIMARY KEY,
                data_as_of TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'failed')),
                error_message TEXT NOT NULL DEFAULT '',
                expiries_json TEXT NOT NULL DEFAULT '[]'
            );
INSERT INTO "trade_sessions" VALUES('2026-12-02','2026-12-01','2026-12-02T16:30:00+05:30','complete','','["2026-12-08"]');
INSERT INTO "trade_sessions" VALUES('2026-12-03','2026-12-02','2026-12-02T16:30:00+05:30','complete','','["2026-12-08"]');
CREATE INDEX idx_dhan_api_calls_key ON dhan_api_calls (call_key);
CREATE INDEX idx_automation_events_category
                ON automation_events (category, event_id);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('dhan_api_calls',1);
COMMIT;
