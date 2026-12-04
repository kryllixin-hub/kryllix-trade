from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import struct
import subprocess
import csv
import copy
import io
import ipaddress
import errno
import html
import math
import os
import re
import secrets
import socket
import time
import sqlite3
import sys
import tempfile
import threading
import uuid
import urllib.error
import urllib.request
import webbrowser
import zipfile
import zlib
from contextlib import contextmanager
from functools import wraps
from http.cookiejar import CookieJar
import ctypes
try:  # only needed for the Windows-specific code paths below
    import ctypes.wintypes
except (ImportError, ValueError):
    pass
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Generator, ParamSpec, TypeVar
from urllib.parse import parse_qs, unquote, urlencode, urlparse

import stock_intraday as stock

APP_NAME = "Kryllix Trade"
HOLIDAY_CALENDAR_PAGE = "https://www.nseindia.com/resources/exchange-communication-holidays"
HOLIDAY_SOURCE = "https://www.nseindia.com/api/holiday-master?type=trading"
DHAN_API = "https://api.dhan.co/v2"
DHAN_AUTH = "https://auth.dhan.co"
DHAN_CALLBACK_HOST = "127.0.0.1"
DHAN_CALLBACK_PORT = 8765
DHAN_CALLBACK_PATH = "/api/dhan/oauth/callback"
DHAN_CALLBACK_URI = (
    f"http://{DHAN_CALLBACK_HOST}:{DHAN_CALLBACK_PORT}{DHAN_CALLBACK_PATH}"
)
IST = timezone(timedelta(hours=5, minutes=30), "IST")
SESSION_MORNING_CUTOFF = datetime_time(9, 15)
SESSION_RETRY_MINUTES = 1
STRATEGY_ID = "nifty-two-day-premium"
STRATEGY_NAME = "NIFTY 2-Day Premium"
DEFAULT_SESSION_CUTOFF = "15:45"
DEFAULT_SESSION_CUTOFF_TIME = datetime_time.fromisoformat(DEFAULT_SESSION_CUTOFF)
DEFAULT_ENTRY_START = "09:30"
# The three Dhan order-action times below are configurable; each cannot precede its earliest time.
ORDER_ACTION_TIMES = {
    "gap_regeneration_time": ("09:31", datetime_time(9, 30), "First-15-minute gap regeneration time"),
    "recalculated_stop_time": ("09:16", datetime_time(9, 15), "Recalculated minimum (TSL / SL) time"),
    "holding_gap_actions_time": ("09:31", datetime_time(9, 30), "Holding gap-up and gap-down time"),
}
HOLDINGS_GAP_STOP_PCT = 10
MARKET_EXIT_REASON = "Market exit"
# Dhan order switches are locked off; set to True only to release order automation.
ORDER_AUTOMATION_AVAILABLE = False
DHAN_ORDER_SEGMENT = "NSE_FNO"
DHAN_ORDER_PRODUCT_TYPE = "MARGIN"
DHAN_MAX_MODIFY_ATTEMPTS = 3
OPTION_TICK_SIZE = 0.05
GAP_WINDOW_START = datetime_time(9, 15)
GAP_WINDOW_END = datetime_time(9, 30)
APP_MUTEX_NAME = r"Local\KryllixTradeRunning"
MAX_BACKUP_BYTES = 100_000_000
HOLIDAY_SYNC_INTERVAL = timedelta(hours=24)
MAX_HOLIDAY_RESPONSE_BYTES = 2_000_000
LICENSE_RECHECK_SECONDS = 60
MAX_LICENSE_RESPONSE_BYTES = 64_000
DHAN_TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
DHAN_TOKEN_RETRY_SECONDS = 120
DHAN_TOKEN_CHECK_SECONDS = 60
DHAN_INSTRUMENT_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
MAX_INSTRUMENT_MASTER_BYTES = 100_000_000
LICENSE_SERVICE_URL = (
    "https://script.google.com/macros/s/AKfycbyLgVS4lAQhB9zhjXKNzvYeyjRgnAukC7QLCgP7ar8pFRS5ri2FYDxJnoDjMLsFjm-V/exec"
)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002
DEFAULT_SETTINGS: dict[str, Any] = {
    "symbol": "NIFTY",
    "buffer_pct": 0.15,
    "strike_step": 50,
    "premium_pct": 0.85,
    "min_open_interest": 32000,
    "entry_discount_pct": 10,
    "target_pct": 75,
    "main_stop_pct": 75,
    "trailing_stop_pct": 10,
    "holdings_gap_stop_pct": HOLDINGS_GAP_STOP_PCT,
    "underlying_security_id": 13,
}

if getattr(sys, "frozen", False):
    ASSET_DIR = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    ASSET_DIR = Path(__file__).resolve().parent

if os.environ.get("KRYLLIX_DATA_DIR"):
    DATA_DIR = Path(os.environ["KRYLLIX_DATA_DIR"]).expanduser().resolve()
elif os.environ.get("LOCALAPPDATA"):
    DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "KryllixTrade"
elif sys.platform == "darwin":
    DATA_DIR = Path.home() / "Library" / "Application Support" / "KryllixTrade"
else:
    DATA_DIR = Path.home() / ".kryllix-trade"

DB_PATH = DATA_DIR / "kryllix.sqlite3"
RUNTIME_PATH = DATA_DIR / "runtime.json"


def _read_app_version() -> str:
    """The release version comes from version.txt, which the build scripts bundle."""
    try:
        return (ASSET_DIR / "version.txt").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


APP_VERSION = _read_app_version()


class RequestError(ValueError):
    pass


class DhanApiError(RequestError):
    pass


class StrategyDisabledError(RequestError):
    pass


STRATEGY_NAMES = {STRATEGY_ID: STRATEGY_NAME, stock.STRATEGY_ID: stock.STRATEGY_NAME}
STRATEGY_ACTIVITY_LOCK = threading.RLock()
STRATEGY_ACTIVITY: dict[tuple[str, str], int] = {}
STRATEGY_CONTEXT = threading.local()
P = ParamSpec("P")
R = TypeVar("R")


def _strategy_enabled(db: sqlite3.Connection, strategy_id: str) -> bool:
    row = db.execute("SELECT enabled FROM strategy_controls WHERE strategy_id = ?", (strategy_id,)).fetchone()
    return row is None or bool(row["enabled"])


def _strategy_enabled_at(path: Path, strategy_id: str) -> bool:
    with connect_db(path) as db:
        return _strategy_enabled(db, strategy_id)


def _strategy_key(path: Path, strategy_id: str) -> tuple[str, str]:
    return (os.path.normcase(str(path.resolve())), strategy_id)


@contextmanager
def _strategy_activity(path: Path, strategy_id: str) -> Generator[None, None, None]:
    key = _strategy_key(path, strategy_id)
    with STRATEGY_ACTIVITY_LOCK:
        if not _strategy_enabled_at(path, strategy_id):
            raise StrategyDisabledError(f"{STRATEGY_NAMES[strategy_id]} is Off. Enable it under Settings & data → Strategies.")
        STRATEGY_ACTIVITY[key] = STRATEGY_ACTIVITY.get(key, 0) + 1
    previous = getattr(STRATEGY_CONTEXT, "current", None)
    STRATEGY_CONTEXT.current = (path, strategy_id)
    try:
        yield
    finally:
        STRATEGY_CONTEXT.current = previous
        with STRATEGY_ACTIVITY_LOCK:
            STRATEGY_ACTIVITY[key] -= 1
            if not STRATEGY_ACTIVITY[key]:
                del STRATEGY_ACTIVITY[key]


def _strategy_job(strategy_id: str, path_index: int = 0) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(work: Callable[P, R]) -> Callable[P, R]:
        @wraps(work)
        def run(*args: P.args, **kwargs: P.kwargs) -> R:
            path = kwargs.get("path", args[path_index] if len(args) > path_index else DB_PATH)
            if not isinstance(path, Path):
                raise RequestError("A strategy task requires a database path.")
            with _strategy_activity(path, strategy_id):
                return work(*args, **kwargs)
        return run
    return decorate


def _strategy_for_api(path: str) -> str | None:
    if path.startswith("/api/stock/"):
        return stock.STRATEGY_ID
    if path in (
        "/api/dashboard", "/api/strategy-settings", "/api/automation-history",
        "/api/dhan-orders", "/api/nifty-live", "/api/dhan/create-session", "/api/dhan/save-session",
    ) or any(path == prefix or path.startswith(prefix + "/") for prefix in (
        "/api/backtest", "/api/live-test", "/api/market-holdings", "/api/market-report", "/api/sessions",
    )):
        return STRATEGY_ID
    return None


def _strategy_open_count(db: sqlite3.Connection, strategy_id: str) -> int:
    if strategy_id == stock.STRATEGY_ID:
        return db.execute("SELECT COUNT(*) FROM stock_trades WHERE status = 'open'").fetchone()[0]
    count = db.execute("SELECT COUNT(*) FROM market_entries WHERE outcome = 'open'").fetchone()[0]
    row = db.execute("SELECT legs_json FROM live_tests WHERE test_id = 1").fetchone()
    if row:
        try:
            legs = json.loads(row["legs_json"])
        except ValueError as exc:
            raise RequestError("Cannot verify live-test positions: invalid saved legs.") from exc
        if not isinstance(legs, list):
            raise RequestError("Cannot verify live-test positions: invalid saved legs.")
        for leg in legs:
            if not isinstance(leg, dict) or not isinstance(leg.get("entries", []), list):
                raise RequestError("Cannot verify live-test positions: invalid saved entries.")
            for entry in leg.get("entries", []):
                if not isinstance(entry, dict):
                    raise RequestError("Cannot verify live-test positions: invalid saved entries.")
                count += entry.get("status") == "open"
            count += leg.get("status") == "open" and not leg.get("entries")
    return count


def _strategy_controls_payload(path: Path = DB_PATH) -> dict[str, Any]:
    with connect_db(path) as db:
        return {"strategies": [
            {"id": strategy_id, "name": name, "enabled": _strategy_enabled(db, strategy_id),
             "open_positions": _strategy_open_count(db, strategy_id)}
            for strategy_id, name in STRATEGY_NAMES.items()
        ]}


def _verify_no_broker_positions(db: sqlite3.Connection) -> None:
    tracked = db.execute("""
        SELECT security_id, order_id, created_at FROM dhan_orders
        UNION SELECT security_id, order_id, created_at FROM dhan_api_calls WHERE status = 'success'
    """).fetchall()
    if not tracked:
        return
    credentials = _ensure_dhan_credentials(db)
    if credentials is None:
        raise RequestError("Cannot verify tracked broker positions. Connect Dhan before switching Off.")
    api = DhanApi(credentials)
    securities = {str(row["security_id"]) for row in tracked}
    order_ids = {str(row["order_id"]) for row in tracked if row["order_id"]}
    positions = api.get("/positions").get("data")
    orders = api.get("/super/orders").get("data")
    if not isinstance(positions, list) or not isinstance(orders, list):
        raise DhanApiError("Cannot verify broker positions: unexpected position/order response.")
    for position in positions:
        if not isinstance(position, dict) or "securityId" not in position or "netQty" not in position:
            raise DhanApiError("Cannot verify broker positions: missing security ID or net quantity.")
        try:
            quantity = float(position["netQty"])
        except (TypeError, ValueError) as exc:
            raise DhanApiError("Cannot verify broker positions: invalid net quantity.") from exc
        if not math.isfinite(quantity):
            raise DhanApiError("Cannot verify broker positions: invalid net quantity.")
        if str(position["securityId"]) in securities and quantity != 0:
            raise RequestError("Close this strategy's tracked Dhan positions before switching Off.")
    seen = set()
    for order in orders:
        if not isinstance(order, dict) or "orderId" not in order:
            raise DhanApiError("Cannot verify broker orders: missing order ID.")
        if str(order["orderId"]) in order_ids:
            seen.add(str(order["orderId"]))
            status = order.get("orderStatus")
            # A TRADED entry can still have active target/stop legs; CLOSED settles the super order.
            if status not in ("CLOSED", "CANCELLED", "REJECTED", "EXPIRED"):
                raise RequestError("This strategy has a pending or unverified Dhan order. Resolve it before switching Off.")
    today = datetime.now(IST).date().isoformat()
    expected = {str(row["order_id"]) for row in tracked if row["order_id"] and row["created_at"].startswith(today)}
    if expected - seen:
        raise DhanApiError("Cannot verify today's tracked super orders: missing broker order records.")


def _update_strategy_control(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    strategy_id, enabled = payload.get("strategy_id"), payload.get("enabled")
    if not isinstance(strategy_id, str) or strategy_id not in STRATEGY_NAMES or not isinstance(enabled, bool):
        raise RequestError("Choose a valid strategy and an On/Off value.")
    with STRATEGY_ACTIVITY_LOCK:
        with connect_db(path) as db:
            current = _strategy_enabled(db, strategy_id)
            if current and not enabled:
                if STRATEGY_ACTIVITY.get(_strategy_key(path, strategy_id), 0):
                    raise RequestError("This strategy is processing a request. Wait for it to finish before switching Off.")
                table = "stock_backtest_runs" if strategy_id == stock.STRATEGY_ID else "backtest_runs"
                if db.execute(f"SELECT 1 FROM {table} WHERE status = 'running' LIMIT 1").fetchone():
                    raise RequestError("Finish this strategy's backtest before switching Off.")
                if _strategy_open_count(db, strategy_id):
                    raise RequestError("Close all open positions for this strategy before switching Off.")
                if strategy_id == STRATEGY_ID:
                    _verify_no_broker_positions(db)
            db.execute("""
                INSERT INTO strategy_controls (strategy_id, enabled) VALUES (?, ?)
                ON CONFLICT(strategy_id) DO UPDATE SET enabled = excluded.enabled
            """, (strategy_id, int(enabled)))
    return _strategy_controls_payload(path)


def _recover_interrupted_backtests(path: Path = DB_PATH) -> None:
    message = "The app restarted during this backtest. Run it again."
    with connect_db(path) as db:
        db.execute(
            "UPDATE stock_backtest_runs SET status = 'failed', error_message = ? WHERE status = 'running'",
            (message,),
        )
        db.execute(
            "UPDATE backtest_runs SET status = 'failed', error_message = ? WHERE status = 'running'",
            (message,),
        )


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> bool:
        try:
            return bool(super().__exit__(exc_type, exc_value, traceback))
        finally:
            self.close()


def connect_db(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, factory=ClosingConnection)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _dpapi_transform(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise RequestError("Windows DPAPI is only available on Windows.")

    class DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    source_buffer = ctypes.create_string_buffer(data)
    source = DataBlob(
        len(data),
        ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    destination = DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(destination)
        )
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(destination)
        )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(destination.pbData, destination.cbData)
    finally:
        kernel32.LocalFree(destination.pbData)


KEYCHAIN_PREFIX = b"keychain:"
KEYCHAIN_SERVICE = "Kryllix Trade"
SECRET_FILE_PREFIX = b"secretfile:"


def _platform() -> str:
    if os.name == "nt":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def _security_command(command: str) -> str:
    """Runs one macOS `security` command, passing it on stdin so secrets never appear in argv."""
    try:
        completed = subprocess.run(
            ["/usr/bin/security", "-i"],
            input=command + "\n",
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"macOS Keychain is not available: {exc}") from exc
    if completed.returncode != 0 or "SecKeychain" in completed.stderr:
        raise OSError(completed.stderr.strip() or "macOS Keychain refused the request.")
    return completed.stdout.strip()


def _secret_account(purpose: str) -> str:
    # One Keychain item per purpose and data folder, so a copied portable folder never clashes.
    folder = hashlib.sha256(str(DATA_DIR.expanduser().resolve()).encode("utf-8")).hexdigest()[:10]
    return f"{purpose}-{folder}"


def _protect_secret(data: bytes, purpose: str) -> bytes:
    """Protects a secret with the operating system and returns the blob to keep in SQLite.

    Windows uses DPAPI, macOS stores the value in the login Keychain. Other systems keep it in
    an owner-only file under the data folder (permission-protected, not encrypted).
    """
    platform = _platform()
    if platform == "windows":
        return _dpapi_transform(data, protect=True)
    encoded = base64.b64encode(data).decode("ascii")
    if platform == "macos":
        account = _secret_account(purpose)
        _security_command(
            f'add-generic-password -a "{account}" -s "{KEYCHAIN_SERVICE}" -w "{encoded}" -U'
        )
        return KEYCHAIN_PREFIX + account.encode("ascii")
    folder = DATA_DIR / "secrets"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    target = folder / _secret_account(purpose)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(encoded)
    return SECRET_FILE_PREFIX + target.name.encode("ascii")


def _unprotect_secret(blob: bytes) -> bytes:
    if blob.startswith(KEYCHAIN_PREFIX):
        account = blob[len(KEYCHAIN_PREFIX):].decode("ascii")
        encoded = _security_command(
            f'find-generic-password -a "{account}" -s "{KEYCHAIN_SERVICE}" -w'
        )
        return base64.b64decode(encoded)
    if blob.startswith(SECRET_FILE_PREFIX):
        name = blob[len(SECRET_FILE_PREFIX):].decode("ascii")
        if "/" in name or "\\" in name or name.startswith("."):
            raise ValueError("Invalid secret reference.")
        return base64.b64decode((DATA_DIR / "secrets" / name).read_text(encoding="ascii"))
    return _dpapi_transform(blob, protect=False)


def _load_dhan_credentials(db: sqlite3.Connection) -> dict[str, str] | None:
    row = db.execute(
        "SELECT encrypted_payload FROM dhan_credentials WHERE credential_id = 1"
    ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(_unprotect_secret(bytes(row["encrypted_payload"])))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise RequestError(
            "Could not decrypt saved Dhan credentials. Re-enter them on this computer and user account."
        ) from exc


def _save_dhan_credentials(
    db: sqlite3.Connection, credentials: dict[str, str]
) -> None:
    try:
        encrypted = _protect_secret(
            json.dumps(credentials, separators=(",", ":")).encode("utf-8"), "dhan"
        )
    except OSError as exc:
        raise RequestError(f"Could not store the Dhan credentials securely: {exc}") from exc
    db.execute(
        """
        INSERT INTO dhan_credentials (credential_id, encrypted_payload, updated_at)
        VALUES (1, ?, ?)
        ON CONFLICT(credential_id) DO UPDATE SET
            encrypted_payload = excluded.encrypted_payload,
            updated_at = excluded.updated_at
        """,
        (encrypted, datetime.now(IST).isoformat(timespec="seconds")),
    )


def _discard_secret(blob: bytes | None) -> None:
    """Best-effort removal of the Keychain item or secret file behind a stored blob."""
    if not blob:
        return
    try:
        if blob.startswith(KEYCHAIN_PREFIX):
            account = blob[len(KEYCHAIN_PREFIX):].decode("ascii")
            _security_command(f'delete-generic-password -a "{account}" -s "{KEYCHAIN_SERVICE}"')
        elif blob.startswith(SECRET_FILE_PREFIX):
            name = blob[len(SECRET_FILE_PREFIX):].decode("ascii")
            if "/" not in name and "\\" not in name and not name.startswith("."):
                (DATA_DIR / "secrets" / name).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def _revoke_dhan_credentials(db: sqlite3.Connection) -> None:
    row = db.execute(
        "SELECT encrypted_payload FROM dhan_credentials WHERE credential_id = 1"
    ).fetchone()
    db.execute("DELETE FROM dhan_credentials WHERE credential_id = 1")
    if row is not None:
        _discard_secret(bytes(row["encrypted_payload"]))


def _validate_license_service_url(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 2048
        or re.search(r"[\x00-\x20\x7f]", value)
    ):
        raise RequestError("Enter your Google Apps Script Web App URL.")
    service_url = value.strip()
    parsed = urlparse(service_url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise RequestError("The license service URL has an invalid port.") from exc
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower() != "script.google.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (port is not None and port != 443)
        or not re.fullmatch(r"/macros/s/[A-Za-z0-9_-]+/exec", parsed.path)
    ):
        raise RequestError(
            "Use the HTTPS Web App URL ending in /macros/s/.../exec from Google Apps Script."
        )
    return service_url


def _load_license_credentials(db: sqlite3.Connection) -> dict[str, str] | None:
    row = db.execute(
        "SELECT encrypted_payload FROM app_license WHERE license_id = 1"
    ).fetchone()
    if row is None:
        return None
    try:
        credentials = json.loads(_unprotect_secret(bytes(row["encrypted_payload"])))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise RequestError(
            "Could not decrypt the saved license. Activate it again on this computer and user account."
        ) from exc
    if not isinstance(credentials, dict):
        raise RequestError("The saved license data is invalid. Activate it again.")
    email = credentials.get("email")
    license_key = credentials.get("license_key")
    if not isinstance(email, str) or not isinstance(license_key, str):
        raise RequestError("The saved license data is invalid. Activate it again.")
    machine_id = credentials.get("machine_id")
    if not isinstance(machine_id, str) or not re.fullmatch(r"[a-f0-9]{32}", machine_id):
        machine_id = uuid.uuid4().hex
        credentials["machine_id"] = machine_id
        _save_license_credentials(
            db, {"email": email, "license_key": license_key, "machine_id": machine_id}
        )
    return {"email": email, "license_key": license_key, "machine_id": machine_id}


def _save_license_credentials(
    db: sqlite3.Connection, credentials: dict[str, str]
) -> None:
    try:
        encrypted = _protect_secret(
            json.dumps(credentials, separators=(",", ":")).encode("utf-8"), "license"
        )
    except OSError as exc:
        raise RequestError(f"Could not store the license securely: {exc}") from exc
    db.execute(
        """
        INSERT INTO app_license (license_id, encrypted_payload, updated_at)
        VALUES (1, ?, ?)
        ON CONFLICT(license_id) DO UPDATE SET
            encrypted_payload = excluded.encrypted_payload,
            updated_at = excluded.updated_at
        """,
        (encrypted, datetime.now(IST).isoformat(timespec="seconds")),
    )


def _request_license_validation(
    service_url: str,
    email: str,
    license_key: str,
    machine_id: str,
    *,
    activate: bool = False,
) -> dict[str, Any]:
    request = urllib.request.Request(
        service_url,
        data=json.dumps(
            {
                "email": email,
                "license": license_key,
                "machine_id": machine_id,
                "activate": activate,
                "currentVersion": APP_VERSION,
            },
            separators=(",", ":"),
        ).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            content = response.read(MAX_LICENSE_RESPONSE_BYTES + 1)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise RequestError(
            "Could not reach the Google license service. Check your internet connection and try again."
        ) from exc
    if len(content) > MAX_LICENSE_RESPONSE_BYTES:
        raise RequestError("The license service response was too large.")
    try:
        result = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RequestError(
            "The license service returned an invalid response. Check the Apps Script deployment."
        ) from exc
    if not isinstance(result, dict) or not isinstance(result.get("active"), bool):
        raise RequestError(
            "The license service response is incompatible. Update the Apps Script code and redeploy it."
        )
    message = result.get("message", "")
    expiry = result.get("endDate", "")
    name = result.get("name", "")
    return {
        "active": result["active"],
        "message": message[:240] if isinstance(message, str) else "",
        "end_date": expiry[:32] if isinstance(expiry, str) else "",
        "name": name[:120] if isinstance(name, str) else "",
    }


LICENSE_STATE_LOCK = threading.RLock()
LICENSE_STATE: dict[str, Any] = {
    "active": False,
    "checked_at": 0.0,
    "email": "",
    "end_date": "",
    "days_remaining": None,
    "message": "License activation is required.",
    "name": "",
    "service_url": "",
}


def _license_days_remaining(
    end_date: str, today: date | None = None
) -> int | None:
    try:
        expiry = date.fromisoformat(end_date[:10])
    except (TypeError, ValueError):
        return None
    return (expiry - (today or datetime.now(IST).date())).days


def _license_snapshot() -> dict[str, Any]:
    with LICENSE_STATE_LOCK:
        snapshot = {
            key: value
            for key, value in LICENSE_STATE.items()
            if key != "checked_at"
        }
    snapshot["days_remaining"] = _license_days_remaining(snapshot["end_date"])
    return snapshot


def _set_license_state(
    *,
    active: bool,
    message: str,
    email: str = "",
    end_date: str = "",
    name: str = "",
    service_url: str = "",
) -> dict[str, Any]:
    with LICENSE_STATE_LOCK:
        LICENSE_STATE.update(
            active=active,
            checked_at=time.monotonic(),
            email=email,
            end_date=end_date,
            days_remaining=_license_days_remaining(end_date),
            message=message[:240],
            name=name,
            service_url=service_url,
        )
        return _license_snapshot()


def _refresh_license_status(
    path: Path = DB_PATH, *, force: bool = False
) -> dict[str, Any]:
    with LICENSE_STATE_LOCK:
        if (
            not force
            and time.monotonic() - LICENSE_STATE["checked_at"]
            < LICENSE_RECHECK_SECONDS
        ):
            return _license_snapshot()
    service_url = ""
    credentials: dict[str, str] | None = None
    try:
        with connect_db(path) as db:
            credentials = _load_license_credentials(db)
        service_url = LICENSE_SERVICE_URL
        if credentials is None:
            return _set_license_state(
                active=False,
                message="Contact your administrator for a license, then enter your email and license key.",
                email="",
                service_url=service_url,
            )
        result = _request_license_validation(
            _validate_license_service_url(service_url),
            credentials["email"],
            credentials["license_key"],
            credentials["machine_id"],
        )
        if not result["active"]:
            return _set_license_state(
                active=False,
                message=result["message"] or "This license is inactive or outside its valid dates.",
                email=credentials["email"],
                end_date=result["end_date"],
                name=result["name"],
                service_url=service_url,
            )
        return _set_license_state(
            active=True,
            message=result["message"] or "License active.",
            email=credentials["email"],
            end_date=result["end_date"],
            name=result["name"],
            service_url=service_url,
        )
    except (RequestError, sqlite3.Error, OSError, ValueError) as exc:
        return _set_license_state(
            active=False,
            message=str(exc),
            email=credentials["email"] if credentials else "",
            service_url=service_url,
        )


def activate_license(
    payload: dict[str, Any], path: Path = DB_PATH
) -> dict[str, Any]:
    service_url = _validate_license_service_url(LICENSE_SERVICE_URL)
    email = str(payload.get("email") or "").strip().lower()
    license_key = str(payload.get("license") or "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise RequestError("Enter the email address used for this license.")
    if (
        not license_key
        or len(license_key) > 256
        or re.search(r"[\x00-\x20\x7f]", license_key)
    ):
        raise RequestError("Enter a valid license key.")
    with connect_db(path) as db:
        existing_credentials = _load_license_credentials(db)
    machine_id = (
        existing_credentials["machine_id"]
        if existing_credentials is not None
        else uuid.uuid4().hex
    )
    _set_license_state(
        active=False,
        message="Checking license with Google…",
        email=email,
        service_url=service_url,
    )
    try:
        result = _request_license_validation(
            service_url, email, license_key, machine_id, activate=True
        )
    except RequestError as exc:
        _set_license_state(
            active=False,
            message=str(exc),
            email=email,
            service_url=service_url,
        )
        raise
    if not result["active"]:
        _set_license_state(
            active=False,
            message=result["message"] or "This license is inactive or outside its valid dates.",
            email=email,
            end_date=result["end_date"],
            name=result["name"],
            service_url=service_url,
        )
        raise RequestError(result["message"] or "This license is inactive or outside its valid dates.")
    with connect_db(path) as db:
        _save_license_credentials(
            db,
            {
                "email": email,
                "license_key": license_key,
                "machine_id": machine_id,
            },
        )
    return _set_license_state(
        active=True,
        message=result["message"] or "License activated.",
        email=email,
        end_date=result["end_date"],
        name=result["name"],
        service_url=service_url,
    )


def deactivate_license(path: Path = DB_PATH) -> dict[str, Any]:
    with connect_db(path) as db:
        row = db.execute(
            "SELECT encrypted_payload FROM app_license WHERE license_id = 1"
        ).fetchone()
        db.execute("DELETE FROM app_license WHERE license_id = 1")
    if row is not None:
        _discard_secret(bytes(row["encrypted_payload"]))
    return _set_license_state(
        active=False,
        message="License removed from this device.",
        service_url=_license_snapshot()["service_url"],
    )


def initialize_db(path: Path = DB_PATH) -> None:
    with connect_db(path) as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS strategy_settings (
                strategy_id TEXT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (strategy_id, key)
            );
            CREATE TABLE IF NOT EXISTS strategy_controls (
                strategy_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
            );
            CREATE TABLE IF NOT EXISTS stock_instruments (
                symbol TEXT PRIMARY KEY,
                security_id TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS stock_picks (
                session_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                pick_rank INTEGER NOT NULL,
                liquidity_rank INTEGER NOT NULL,
                volatility_rank INTEGER NOT NULL,
                score REAL NOT NULL,
                turnover REAL NOT NULL,
                volatility_pct REAL NOT NULL,
                last_price REAL NOT NULL,
                ranked_at TEXT NOT NULL,
                PRIMARY KEY (session_date, symbol)
            );
            CREATE TABLE IF NOT EXISTS stock_trades (
                session_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                side TEXT NOT NULL CHECK (side IN ('long', 'short')),
                entry_time TEXT NOT NULL,
                entry_price REAL NOT NULL,
                stop REAL NOT NULL,
                target REAL NOT NULL,
                atr REAL NOT NULL,
                quantity INTEGER NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('open', 'closed')),
                exit_time TEXT,
                exit_price REAL,
                exit_reason TEXT,
                pnl_points REAL NOT NULL,
                pnl REAL NOT NULL,
                last_price REAL NOT NULL,
                timeframe INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (session_date, symbol, sequence)
            );
            CREATE TABLE IF NOT EXISTS stock_backtest_runs (
                run_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                from_date TEXT NOT NULL,
                to_date TEXT NOT NULL,
                status TEXT NOT NULL,
                error_message TEXT NOT NULL DEFAULT '',
                result_json TEXT
            );
            CREATE TABLE IF NOT EXISTS stock_candle_cache (
                security_id TEXT NOT NULL,
                session_date TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                complete INTEGER NOT NULL,
                candles_json TEXT NOT NULL,
                PRIMARY KEY (security_id, session_date)
            );
            CREATE TABLE IF NOT EXISTS stock_live_quotes (
                symbol TEXT NOT NULL,
                session_date TEXT NOT NULL,
                last_price REAL NOT NULL,
                quoted_at TEXT NOT NULL,
                received_at TEXT NOT NULL,
                PRIMARY KEY (symbol, session_date)
            );
            CREATE TABLE IF NOT EXISTS stock_selection_diagnostics (
                session_date TEXT PRIMARY KEY,
                result_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_bars (
                session_date TEXT PRIMARY KEY,
                high REAL NOT NULL,
                low REAL NOT NULL,
                CHECK (high >= low)
            );
            CREATE TABLE IF NOT EXISTS holidays (
                holiday_date TEXT PRIMARY KEY,
                description TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'manual'
            );
            CREATE TABLE IF NOT EXISTS option_quotes (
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
            CREATE TABLE IF NOT EXISTS dhan_credentials (
                credential_id INTEGER PRIMARY KEY CHECK (credential_id = 1),
                encrypted_payload BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_license (
                license_id INTEGER PRIMARY KEY CHECK (license_id = 1),
                encrypted_payload BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trade_sessions (
                session_date TEXT PRIMARY KEY,
                data_as_of TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'failed')),
                error_message TEXT NOT NULL DEFAULT '',
                expiries_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS session_option_quotes (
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
            CREATE TABLE IF NOT EXISTS session_gap_scenarios (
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
            CREATE TABLE IF NOT EXISTS backtest_runs (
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
            CREATE TABLE IF NOT EXISTS backtest_candles (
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
            CREATE TABLE IF NOT EXISTS live_tests (
                test_id INTEGER PRIMARY KEY CHECK (test_id = 1),
                session_date TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'stopped')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                legs_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS live_test_snapshots (
                id INTEGER PRIMARY KEY,
                test_id INTEGER NOT NULL REFERENCES live_tests(test_id) ON DELETE CASCADE,
                recorded_at TEXT NOT NULL,
                pnl REAL NOT NULL,
                prices_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS alerts (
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
            CREATE TABLE IF NOT EXISTS live_test_candles (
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
            CREATE TABLE IF NOT EXISTS market_entries (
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
            CREATE TABLE IF NOT EXISTS market_entry_tsl_history (
                session_date TEXT NOT NULL,
                option_type TEXT NOT NULL CHECK (option_type IN ('PUT', 'CALL')),
                data_as_of TEXT NOT NULL,
                trailing_stop REAL NOT NULL,
                active_stop REAL NOT NULL,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (session_date, option_type, data_as_of)
            );
            CREATE TABLE IF NOT EXISTS dhan_api_calls (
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
            CREATE INDEX IF NOT EXISTS idx_dhan_api_calls_key ON dhan_api_calls (call_key);
            CREATE TABLE IF NOT EXISTS dhan_orders (
                session_date TEXT NOT NULL,
                option_type TEXT NOT NULL,
                security_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (session_date, option_type)
            );
            CREATE TABLE IF NOT EXISTS contract_lot_sizes (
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
            CREATE TABLE IF NOT EXISTS automation_events (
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
            CREATE INDEX IF NOT EXISTS idx_automation_events_category
                ON automation_events (category, event_id);
            """
        )
        dhan_calls_schema = db.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'dhan_api_calls'"
        ).fetchone()
        if dhan_calls_schema and "'gap_entry'" not in dhan_calls_schema["sql"]:
            db.execute("ALTER TABLE dhan_api_calls RENAME TO dhan_api_calls_previous")
            db.execute(
                """
                CREATE TABLE dhan_api_calls (
                    call_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_key TEXT NOT NULL,
                    action TEXT NOT NULL CHECK (
                        action IN (
                            'entry', 'gap_entry', 'gap_stop', 'gap_target',
                            'recalculated_stop'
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
                )
                """
            )
            db.execute(
                """
                INSERT INTO dhan_api_calls
                SELECT * FROM dhan_api_calls_previous
                """
            )
            db.execute("DROP TABLE dhan_api_calls_previous")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_dhan_api_calls_key ON dhan_api_calls (call_key)"
            )
        if "active_stop" not in {row["name"] for row in db.execute("PRAGMA table_info(market_entries)")}:
            db.execute("ALTER TABLE market_entries ADD COLUMN active_stop REAL")
        for key, value in DEFAULT_SETTINGS.items():
            db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, json.dumps(value)),
            )
        if "dismissed" not in {row["name"] for row in db.execute("PRAGMA table_info(alerts)")}:
            db.execute("ALTER TABLE alerts ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0")
        for key, value in {
            "holiday_source_url": HOLIDAY_SOURCE,
            "holiday_last_sync_at": "",
            "desktop_alerts": True,
        }.items():
            db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, json.dumps(value)),
            )
        db.execute(
            """
            INSERT OR IGNORE INTO strategy_settings (strategy_id, key, value)
            VALUES (?, 'session_cutoff_time', ?)
            """,
            (STRATEGY_ID, json.dumps(DEFAULT_SESSION_CUTOFF)),
        )
        db.execute(
            """
            INSERT OR IGNORE INTO strategy_settings (strategy_id, key, value)
            VALUES (?, 'entry_start_time', ?)
            """,
            (STRATEGY_ID, json.dumps(DEFAULT_ENTRY_START)),
        )
        db.execute("DELETE FROM holidays WHERE source = 'Workbook 2026'")
        db.execute("DELETE FROM settings WHERE key = 'seeded_workbook_holidays'")
        _repair_gap_windows_missing_open_candle(db)
        _repair_gap_two_day_stops(db)


GAP_OPEN_CANDLE_REPAIR_KEY = "gap_open_candle_repair_v2"


def _repair_gap_windows_missing_open_candle(
    db: sqlite3.Connection, now: datetime | None = None
) -> None:
    """One-time repair for gap checks computed while Dhan candles skipped 09:15.

    Recent untriggered checks whose 09:15-09:30 window holds fewer than 15 candles are
    set back to pending so the catch-up recomputes them. Triggered checks keep their
    levels (holdings were entered on them). Recent holdings stopped out on a
    09:15-09:30 candle are cleared so they are followed again under the opening-window
    rules.
    """
    if db.execute(
        "SELECT 1 FROM settings WHERE key = ?", (GAP_OPEN_CANDLE_REPAIR_KEY,)
    ).fetchone():
        return
    current = (now or datetime.now(IST)).astimezone(IST)
    since = (current.date() - timedelta(days=GAP_CATCH_UP_DAYS)).isoformat()
    stamp = current.isoformat(timespec="seconds")
    for row in db.execute(
        """
        SELECT session_date, option_type, exit_time FROM market_entries
        WHERE session_date >= ? AND outcome = 'stop_loss' AND exit_time IS NOT NULL
        """,
        (since,),
    ).fetchall():
        try:
            paused = _stop_loss_paused(row["exit_time"])
        except ValueError:
            continue
        if paused:
            db.execute(
                "DELETE FROM market_entries WHERE session_date = ? AND option_type = ?",
                (row["session_date"], row["option_type"]),
            )
    stale = db.execute(
        """
        SELECT session_date, option_type FROM session_gap_scenarios
        WHERE session_date >= ?
          AND status != 'triggered'
          AND json_valid(result_json)
          AND json_extract(result_json, '$.option_window.candles') < 15
        """,
        (since,),
    ).fetchall()
    for row in stale:
        db.execute(
            """
            UPDATE session_gap_scenarios
            SET status = 'pending', result_json = '{}', error_message = '', updated_at = ?
            WHERE session_date = ? AND option_type = ?
            """,
            (stamp, row["session_date"], row["option_type"]),
        )
        db.execute(
            "DELETE FROM market_entries WHERE session_date = ? AND option_type = ?",
            (row["session_date"], row["option_type"]),
        )
    db.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        (GAP_OPEN_CANDLE_REPAIR_KEY, json.dumps(stamp)),
    )


def _repair_gap_two_day_stops(db: sqlite3.Connection) -> None:
    for row in db.execute(
        "SELECT session_date, option_type, result_json FROM session_gap_scenarios "
        "WHERE status = 'triggered'"
    ).fetchall():
        result = json.loads(row["result_json"])
        recommendation = result.get("recommendation")
        if not recommendation or recommendation.get("tsl_basis") == "selected_contract_high_2d":
            continue
        high = _saved_gap_high(db, row["session_date"], recommendation)
        if high is None:
            db.execute(
                "UPDATE session_gap_scenarios SET status = 'pending', error_message = ? "
                "WHERE session_date = ? AND option_type = ?",
                ("Rechecking gap TSL: the selected contract needs two-day high data.",
                 row["session_date"], row["option_type"]),
            )
        else:
            _set_gap_tsl(recommendation, high, _read_settings(db))
            db.execute(
                "UPDATE session_gap_scenarios SET result_json = ? "
                "WHERE session_date = ? AND option_type = ?",
                (json.dumps(result, separators=(",", ":")), row["session_date"], row["option_type"]),
            )
        for table in ("market_entries", "market_entry_tsl_history"):
            db.execute(
                f"DELETE FROM {table} WHERE session_date = ? AND option_type = ?",
                (row["session_date"], row["option_type"]),
            )


def _read_settings(db: sqlite3.Connection) -> dict[str, Any]:
    settings = DEFAULT_SETTINGS.copy()
    for row in db.execute("SELECT key, value FROM settings"):
        if row["key"] in DEFAULT_SETTINGS:
            settings[row["key"]] = json.loads(row["value"])
    return settings


def _parse_session_cutoff(value: Any) -> datetime_time:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise RequestError(
            "Choose a session cutoff from 03:00 through 02:00 the following day."
        )
    cutoff = datetime_time.fromisoformat(value)
    if datetime_time(2, 0) < cutoff < datetime_time(3, 0):
        raise RequestError(
            "Choose a session cutoff from 03:00 through 02:00 the following day."
        )
    return cutoff


def _parse_entry_start(value: Any) -> datetime_time:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise RequestError("Choose an entry start time between 09:15 and 15:29.")
    start = datetime_time.fromisoformat(value)
    if not datetime_time(9, 15) <= start <= datetime_time(15, 29):
        raise RequestError("Choose an entry start time between 09:15 and 15:29.")
    return start


def _parse_order_action_time(key: str, value: Any) -> datetime_time:
    _default, earliest, label = ORDER_ACTION_TIMES[key]
    message = f"Choose the {label} between {earliest.strftime('%H:%M')} and 15:29."
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise RequestError(message)
    chosen = datetime_time.fromisoformat(value)
    if not earliest <= chosen <= datetime_time(15, 29):
        raise RequestError(message)
    return chosen


def _read_strategy_settings(db: sqlite3.Connection) -> dict[str, Any]:
    stored = {
        row["key"]: json.loads(row["value"])
        for row in db.execute(
            "SELECT key, value FROM strategy_settings WHERE strategy_id = ?",
            (STRATEGY_ID,),
        )
    }
    cutoff = _parse_session_cutoff(stored.get("session_cutoff_time", DEFAULT_SESSION_CUTOFF))
    try:
        entry_start = _parse_entry_start(stored.get("entry_start_time", DEFAULT_ENTRY_START))
    except RequestError:
        entry_start = datetime_time.fromisoformat(DEFAULT_ENTRY_START)
    action_times: dict[str, str] = {}
    for key, (default, _earliest, _label) in ORDER_ACTION_TIMES.items():
        try:
            action_times[key] = _parse_order_action_time(
                key, stored.get(key, default)
            ).strftime("%H:%M")
        except RequestError:
            action_times[key] = default
    return {
        "session_cutoff_time": cutoff.strftime("%H:%M"),
        "entry_start_time": entry_start.strftime("%H:%M"),
        **action_times,
        "make_entry_enabled": ORDER_AUTOMATION_AVAILABLE and stored.get("make_entry_enabled", False) is True,
        "gap_regeneration_enabled": (
            ORDER_AUTOMATION_AVAILABLE and stored.get("gap_regeneration_enabled", False) is True
        ),
        "holding_gap_actions_enabled": (
            ORDER_AUTOMATION_AVAILABLE and stored.get("holding_gap_actions_enabled", False) is True
        ),
        "recalculated_stop_enabled": (
            ORDER_AUTOMATION_AVAILABLE and stored.get("recalculated_stop_enabled", False) is True
        ),
        "order_automation_available": ORDER_AUTOMATION_AVAILABLE,
        "auto_generate_session": stored.get("auto_generate_session", True) is not False,
        "auto_save_session": stored.get("auto_save_session", False) is True,
    }


ORDER_SWITCH_KEYS = (
    "make_entry_enabled", "gap_regeneration_enabled",
    "holding_gap_actions_enabled", "recalculated_stop_enabled",
)


def update_strategy_settings(
    db: sqlite3.Connection, payload: dict[str, Any]
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    if "session_cutoff_time" in payload:
        updates["session_cutoff_time"] = _parse_session_cutoff(
            payload["session_cutoff_time"]
        ).strftime("%H:%M")
    if "entry_start_time" in payload:
        updates["entry_start_time"] = _parse_entry_start(
            payload["entry_start_time"]
        ).strftime("%H:%M")
    for key in ORDER_ACTION_TIMES:
        if key in payload:
            updates[key] = _parse_order_action_time(key, payload[key]).strftime("%H:%M")
    for key in ORDER_SWITCH_KEYS:
        if key in payload and not ORDER_AUTOMATION_AVAILABLE:
            raise RequestError("Dhan order automation is disabled and cannot be turned on.")
    for key in ("auto_generate_session", "auto_save_session", *ORDER_SWITCH_KEYS):
        if key in payload:
            if not isinstance(payload[key], bool):
                raise RequestError("Strategy switches must be on or off.")
            updates[key] = payload[key]
    if not updates:
        raise RequestError("Choose a strategy setting to save.")
    for key, value in updates.items():
        db.execute(
            """
            INSERT INTO strategy_settings (strategy_id, key, value)
            VALUES (?, ?, ?)
            ON CONFLICT(strategy_id, key) DO UPDATE SET value = excluded.value
            """,
            (STRATEGY_ID, key, json.dumps(value)),
        )
    return _read_strategy_settings(db)


def _read_integration_settings(db: sqlite3.Connection) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "holiday_source_url": HOLIDAY_SOURCE,
        "holiday_last_sync_at": "",
        "desktop_alerts": True,
    }
    for key, value in db.execute(
        """
        SELECT key, value FROM settings
        WHERE key IN ('holiday_source_url', 'holiday_last_sync_at', 'desktop_alerts')
        """
    ):
        defaults[key] = json.loads(value)
    defaults["desktop_alerts"] = bool(defaults["desktop_alerts"])
    return defaults


def _validate_holiday_source_url(value: Any, *, resolve_host: bool = False) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 2048
        or re.search(r"[\x00-\x20\x7f]", value)
    ):
        raise RequestError("Enter a valid HTTPS URL for the holiday data source.")
    source_url = value.strip()
    parsed = urlparse(source_url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise RequestError("The holiday source URL has an invalid port.") from exc
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or (port is not None and port != 443)
        or hostname == "localhost"
        or hostname.endswith(".localhost")
    ):
        raise RequestError("Holiday data sources must use a public HTTPS URL.")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise RequestError("Holiday data sources must use a public HTTPS URL.")
    if resolve_host and address is None:
        try:
            addresses = {
                ipaddress.ip_address(result[4][0])
                for result in socket.getaddrinfo(hostname, port or 443, type=socket.SOCK_STREAM)
            }
        except (OSError, ValueError) as exc:
            raise RequestError("The holiday source host could not be resolved.") from exc
        if not addresses or any(not item.is_global for item in addresses):
            raise RequestError("Holiday data sources must resolve to public addresses.")
    return source_url


def update_integration_settings(
    db: sqlite3.Connection, payload: dict[str, Any]
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    if "holiday_source_url" in payload:
        updates["holiday_source_url"] = _validate_holiday_source_url(
            payload["holiday_source_url"]
        )
    if "desktop_alerts" in payload:
        if not isinstance(payload["desktop_alerts"], bool):
            raise RequestError("Desktop alerts must be switched on or off.")
        updates["desktop_alerts"] = payload["desktop_alerts"]
    if not updates:
        raise RequestError("Choose at least one integration setting to save.")
    for key, value in updates.items():
        db.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, json.dumps(value)),
        )
    if "holiday_source_url" in updates:
        db.execute(
            """
            INSERT INTO settings (key, value) VALUES ('holiday_last_sync_at', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (json.dumps(""),),
        )
    return _read_integration_settings(db)


def _parse_iso_date(value: Any, label: str) -> date:
    if not isinstance(value, str):
        raise RequestError(f"{label} must be a date in YYYY-MM-DD format.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise RequestError(f"{label} must be a date in YYYY-MM-DD format.") from exc


def _number(value: Any, label: str, *, minimum: float = 0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise RequestError(f"{label} must be a number.") from exc
    if not result >= minimum or result == float("inf") or result != result:
        raise RequestError(f"{label} must be at least {minimum:g}.")
    return result


def _positive_optional(value: Any, label: str) -> float | None:
    if value is None or value == "":
        return None
    return _number(value, label)


def add_or_update_bar(db: sqlite3.Connection, payload: dict[str, Any]) -> None:
    session_date = _parse_iso_date(payload.get("date"), "Session date").isoformat()
    high = _number(payload.get("high"), "High", minimum=0.01)
    low = _number(payload.get("low"), "Low", minimum=0.01)
    if high < low:
        raise RequestError("High must be greater than or equal to low.")
    db.execute(
        """
        INSERT INTO daily_bars (session_date, high, low) VALUES (?, ?, ?)
        ON CONFLICT(session_date) DO UPDATE SET high = excluded.high, low = excluded.low
        """,
        (session_date, high, low),
    )


def add_or_update_quote(db: sqlite3.Connection, payload: dict[str, Any]) -> None:
    expiry = _parse_iso_date(payload.get("expiry"), "Expiry date").isoformat()
    option_type = payload.get("option_type")
    if option_type not in ("PUT", "CALL"):
        raise RequestError("Option type must be PUT or CALL.")
    strike = _number(payload.get("strike"), "Strike", minimum=0.01)
    strike_step = _read_settings(db)["strike_step"]
    if not math.isclose(strike / strike_step, round(strike / strike_step), abs_tol=1e-9):
        raise RequestError(f"Strike must be a multiple of the {strike_step:g} point strike interval.")
    high_2d = _positive_optional(payload.get("high_2d"), "2-day high")
    low_2d = _positive_optional(payload.get("low_2d"), "2-day low")
    raw_oi = payload.get("open_interest")
    oi_value = None if raw_oi in (None, "") else _number(raw_oi, "Open interest")
    if oi_value is not None and not oi_value.is_integer():
        raise RequestError("Open interest must be a whole number.")
    open_interest = None if oi_value is None else int(oi_value)
    if high_2d is None and low_2d is None and open_interest is None:
        raise RequestError("Enter at least one premium or open-interest value.")
    db.execute(
        """
        INSERT INTO option_quotes
            (expiry, option_type, strike, high_2d, low_2d, open_interest, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(expiry, option_type, strike) DO UPDATE SET
            high_2d = COALESCE(excluded.high_2d, option_quotes.high_2d),
            low_2d = COALESCE(excluded.low_2d, option_quotes.low_2d),
            open_interest = COALESCE(excluded.open_interest, option_quotes.open_interest),
            updated_at = excluded.updated_at
        """,
        (
            expiry,
            option_type,
            strike,
            high_2d,
            low_2d,
            open_interest,
            datetime.now().astimezone().isoformat(timespec="seconds"),
        ),
    )


def upsert_holiday(db: sqlite3.Connection, payload: dict[str, Any], source: str = "manual") -> None:
    holiday_date = _parse_iso_date(payload.get("date"), "Holiday date").isoformat()
    description = payload.get("description", "")
    if not isinstance(description, str) or len(description) > 160:
        raise RequestError("Holiday description must be 160 characters or fewer.")
    db.execute(
        """
        INSERT INTO holidays (holiday_date, description, source) VALUES (?, ?, ?)
        ON CONFLICT(holiday_date) DO UPDATE SET
            description = excluded.description, source = excluded.source
        """,
        (holiday_date, description.strip(), source),
    )


def next_expiries(
    start: date, holidays: set[date], count: int = 6
) -> list[date]:
    """Return the next Tuesday expiries, backing up to the prior working day."""
    days_until_tuesday = (1 - start.weekday()) % 7
    first_tuesday = start + timedelta(days=days_until_tuesday)
    expiries = []
    for week in range(count):
        expiry = first_tuesday + timedelta(days=week * 7)
        while expiry.weekday() >= 5 or expiry in holidays:
            expiry -= timedelta(days=1)
        expiries.append(expiry)
    return expiries


def _next_trading_day(start: date, holidays: set[date]) -> date:
    candidate = start + timedelta(days=1)
    while candidate.weekday() >= 5 or candidate in holidays:
        candidate += timedelta(days=1)
    return candidate


def _previous_trading_day(start: date, holidays: set[date]) -> date:
    candidate = start - timedelta(days=1)
    while candidate.weekday() >= 5 or candidate in holidays:
        candidate -= timedelta(days=1)
    return candidate


def _calendar_status(db: sqlite3.Connection, day: date) -> dict[str, Any]:
    """Whether NSE trades on `day`, with a human-readable reason when it does not."""
    holiday = db.execute(
        "SELECT description FROM holidays WHERE holiday_date = ?", (day.isoformat(),)
    ).fetchone()
    if holiday is not None:
        description = (holiday["description"] or "").strip()
        reason = f"NSE holiday{f' ({description})' if description else ''}"
        return {"is_trading_day": False, "reason": reason}
    if day.weekday() >= 5:
        return {"is_trading_day": False, "reason": "Weekend — NSE is closed"}
    return {"is_trading_day": True, "reason": ""}


def _require_trading_day(db: sqlite3.Connection, day: date, what: str = "session") -> None:
    status = _calendar_status(db, day)
    if not status["is_trading_day"]:
        raise RequestError(
            f"No {what} can be created for {day.strftime('%d %b %Y')}: {status['reason']}."
        )


def _scheduled_session_dates(
    current: datetime,
    holidays: set[date],
    cutoff: datetime_time = DEFAULT_SESSION_CUTOFF_TIME,
) -> tuple[date, date]:
    today = current.date()
    is_trading_day = today.weekday() < 5 and today not in holidays
    if is_trading_day and current.time() >= cutoff:
        return _next_trading_day(today, holidays), today
    if is_trading_day:
        return today, _previous_trading_day(today, holidays)
    trade_date = _next_trading_day(today - timedelta(days=1), holidays)
    return trade_date, _previous_trading_day(trade_date, holidays)


def _error_message(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "Dhan returned an invalid response."
    code = str(payload.get("errorCode") or payload.get("errorType") or "")
    message = str(payload.get("errorMessage") or payload.get("message") or "Request failed.")
    message = re.sub(r"[\r\n\x00-\x1f]+", " ", message).strip()[:240]
    return f"{code}: {message}" if code else message


def _response_json(response: Any, *, allow_list: bool = False) -> dict[str, Any]:
    try:
        payload = json.loads(response.read())
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DhanApiError("Dhan returned a response that was not valid JSON.") from exc
    if allow_list and isinstance(payload, list):
        return {"data": payload}
    if not isinstance(payload, dict):
        raise DhanApiError("Dhan returned an unexpected response shape.")
    status = payload.get("status")
    failed_status = status is False or (
        isinstance(status, str) and status.lower() in {"error", "failed", "failure"}
    )
    if (
        payload.get("errorCode")
        or payload.get("errorType")
        or payload.get("errorMessage")
        or failed_status
    ):
        raise DhanApiError(_error_message(payload))
    return payload


def _request_dhan_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    allow_list: bool = False,
) -> dict[str, Any]:
    context = getattr(STRATEGY_CONTEXT, "current", None)
    if context is not None and not _strategy_enabled_at(*context):
        raise StrategyDisabledError("The strategy is Off; its Dhan request was blocked.")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request_headers = {"Accept": "application/json"}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method
    )
    endpoint = urlparse(url).path.removeprefix("/v2")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            try:
                return _response_json(response, allow_list=allow_list)
            except DhanApiError as exc:
                raise DhanApiError(
                    f"Dhan {method} {endpoint} returned an error: {exc}"
                ) from exc
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read())
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = {}
        finally:
            exc.close()
        detail = _error_message(payload) if payload else f"HTTP {exc.code}"
        raise DhanApiError(
            f"Dhan {method} {endpoint} failed with HTTP {exc.code}: {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        raise DhanApiError(
            f"Could not connect to Dhan {method} {endpoint}: {exc.reason}."
        ) from exc


def _dhan_key_headers(credentials: dict[str, str]) -> dict[str, str]:
    return {
        "app_id": credentials["api_key"],
        "app_secret": credentials["api_secret"],
    }


def _generate_dhan_consent(credentials: dict[str, str]) -> str:
    query = urlencode({"client_id": credentials["client_id"]})
    response = _request_dhan_json(
        f"{DHAN_AUTH}/app/generate-consent?{query}",
        method="POST",
        headers=_dhan_key_headers(credentials),
    )
    consent_id = response.get("consentAppId")
    if not isinstance(consent_id, str) or not consent_id:
        raise DhanApiError("Dhan did not return a consent ID.")
    return consent_id


def _parse_dhan_expiry(value: Any) -> datetime:
    if not isinstance(value, str) or not value:
        raise DhanApiError("Dhan did not return the access-token expiry time.")
    try:
        expires_at = datetime.fromisoformat(value)
    except ValueError as exc:
        raise DhanApiError("Dhan returned an invalid access-token expiry time.") from exc
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=IST)
    return expires_at.astimezone(IST)


def _consume_dhan_consent(
    credentials: dict[str, str], token_id: str
) -> dict[str, str]:
    response = _request_dhan_json(
        f"{DHAN_AUTH}/app/consumeApp-consent?{urlencode({'tokenId': token_id})}",
        method="POST",
        headers=_dhan_key_headers(credentials),
    )
    access_token = response.get("accessToken")
    if not isinstance(access_token, str) or not access_token:
        detail = _error_message(response)
        if detail != "Request failed.":
            raise DhanApiError(
                f"Dhan consent did not return an access token: {detail}"
            )
        fields = ", ".join(
            re.sub(r"[^A-Za-z0-9_-]", "", key)[:40]
            for key in sorted(response)
            if isinstance(key, str)
        )
        suffix = f" Response fields: {fields}." if fields else ""
        raise DhanApiError(
            f"Dhan consent did not return an access token.{suffix}"
        )
    response_client_id = response.get("dhanClientId")
    if response_client_id and str(response_client_id) != credentials["client_id"]:
        raise DhanApiError("Dhan authorized a different client ID than the saved one.")
    expiry = response.get("expiryTime")
    if not isinstance(expiry, str) or not expiry:
        raise DhanApiError("Dhan did not return the access-token expiry time.")
    expires_at = _parse_dhan_expiry(expiry)
    if expires_at <= datetime.now(IST):
        raise DhanApiError("Dhan returned an already-expired access token.")
    return {
        **credentials,
        "access_token": access_token,
        "access_token_expiry": expiry,
    }


def _dhan_token_is_valid(
    credentials: dict[str, str] | None, now: datetime | None = None
) -> bool:
    if credentials is None or not credentials.get("access_token"):
        return False
    expiry = credentials.get("access_token_expiry")
    if not expiry:
        return False
    return _parse_dhan_expiry(expiry) > (now or datetime.now(IST)).astimezone(IST)


DHAN_TOKEN_LOCK = threading.Lock()
DHAN_TOKEN_STATE: dict[str, Any] = {"last_attempt": None, "last_error": ""}


def _dhan_auto_authorization_configured(
    credentials: dict[str, str] | None,
) -> bool:
    return bool(
        credentials
        and credentials.get("client_id")
        and credentials.get("pin")
        and credentials.get("totp_secret")
    )


def _normalize_totp_secret(value: str) -> str:
    secret = re.sub(r"[\s-]", "", value).upper().rstrip("=")
    if not re.fullmatch(r"[A-Z2-7]{16,128}", secret):
        raise RequestError(
            "Enter the TOTP secret (base32 text) shown when you set up Dhan's authenticator."
        )
    return secret


def _generate_totp(secret: str, now: float | None = None) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    try:
        key = base64.b32decode(padded, casefold=True)
    except (binascii.Error, ValueError) as exc:
        raise DhanApiError("The saved Dhan TOTP secret is not valid base32.") from exc
    counter = int((time.time() if now is None else now) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def _generate_dhan_token_with_totp(credentials: dict[str, str]) -> dict[str, str]:
    query = urlencode(
        {
            "dhanClientId": credentials["client_id"],
            "pin": credentials["pin"],
            "totp": _generate_totp(credentials["totp_secret"]),
        }
    )
    response = _request_dhan_json(
        f"{DHAN_AUTH}/app/generateAccessToken?{query}", method="POST"
    )
    access_token = response.get("accessToken")
    if not isinstance(access_token, str) or not access_token:
        raise DhanApiError(
            f"Dhan did not return an access token: {_error_message(response)}"
        )
    response_client_id = response.get("dhanClientId")
    if response_client_id and str(response_client_id) != credentials["client_id"]:
        raise DhanApiError("Dhan authorized a different client ID than the saved one.")
    expiry = response.get("expiryTime")
    if _parse_dhan_expiry(expiry) <= datetime.now(IST):
        raise DhanApiError("Dhan returned an already-expired access token.")
    return {**credentials, "access_token": access_token, "access_token_expiry": expiry}


def _ensure_dhan_credentials(
    db: sqlite3.Connection,
    now: datetime | None = None,
    *,
    force: bool = False,
) -> dict[str, str] | None:
    """Load saved credentials, regenerating the access token from the saved
    PIN and TOTP secret when it is missing, expired, or about to expire."""
    credentials = _load_dhan_credentials(db)
    if not _dhan_auto_authorization_configured(credentials):
        return credentials
    current = (now or datetime.now(IST)).astimezone(IST)
    if not force and _dhan_token_is_valid(
        credentials, current + DHAN_TOKEN_REFRESH_MARGIN
    ):
        return credentials
    previous_token = credentials.get("access_token")
    with DHAN_TOKEN_LOCK:
        credentials = _load_dhan_credentials(db)
        if not _dhan_auto_authorization_configured(credentials):
            return credentials
        if (
            force
            and credentials.get("access_token") != previous_token
            and _dhan_token_is_valid(credentials, current)
        ):
            return credentials
        if not force and _dhan_token_is_valid(
            credentials, current + DHAN_TOKEN_REFRESH_MARGIN
        ):
            return credentials
        last_attempt = DHAN_TOKEN_STATE["last_attempt"]
        if (
            last_attempt is not None
            and time.monotonic() - last_attempt < DHAN_TOKEN_RETRY_SECONDS
        ):
            if not force and _dhan_token_is_valid(credentials, current):
                return credentials
            raise DhanApiError(
                DHAN_TOKEN_STATE["last_error"]
                or "Dhan token generation is in its two-minute cooldown. "
                "Authorization will retry automatically after the cooldown."
            )
        DHAN_TOKEN_STATE["last_attempt"] = time.monotonic()
        try:
            authorized = _generate_dhan_token_with_totp(credentials)
        except RequestError as exc:
            message = (
                f"Automatic Dhan authorization failed: {exc} "
                "Authorization will retry automatically after the two-minute cooldown."
            )
            DHAN_TOKEN_STATE["last_error"] = message[:500]
            raise DhanApiError(message) from exc
        finally:
            DHAN_TOKEN_STATE["last_attempt"] = time.monotonic()
        DHAN_TOKEN_STATE["last_error"] = ""
        _save_dhan_credentials(db, authorized)
        db.commit()
        return authorized


def _renew_dhan_credentials_after_rejection(
    rejected_access_token: str, path: Path = DB_PATH
) -> dict[str, str]:
    with connect_db(path) as db:
        credentials = _load_dhan_credentials(db)
        if not _dhan_auto_authorization_configured(credentials):
            raise DhanApiError(
                "Dhan rejected the saved access token (DH-906). "
                "Re-authorize Dhan, or save your PIN and TOTP secret for automatic renewal."
            )
        if (
            credentials.get("access_token") != rejected_access_token
            and _dhan_token_is_valid(credentials)
        ):
            return credentials
        renewed = _ensure_dhan_credentials(db, force=True)
        if renewed is None:
            raise DhanApiError(
                "Dhan rejected the saved access token (DH-906). Re-authorize Dhan."
            )
        return renewed


DHAN_DATA_PATHS = ("/charts/", "/optionchain", "/marketfeed/")
DHAN_DATA_REQUEST_SPACING = 0.25
DHAN_QUOTE_REQUEST_SPACING = 1.05
DHAN_CHAIN_REQUEST_SPACING = 3.05
DHAN_RATE_LIMIT_BACKOFF = (1.5, 3.0, 6.0)
_DHAN_PACING_LOCK = threading.Lock()
_dhan_last_data_request = 0.0
_dhan_last_endpoint_request: dict[str, float] = {}
_dhan_data_retry_at = 0.0


def _pace_dhan_data_request(path: str = "/charts/intraday") -> None:
    """Spaces market-data calls across every thread so bursts do not trip Dhan's rate limit."""
    global _dhan_last_data_request
    with _DHAN_PACING_LOCK:
        now = time.monotonic()
        group, spacing = (
            ("quotes", DHAN_QUOTE_REQUEST_SPACING) if path.startswith("/marketfeed/")
            else ("chain", DHAN_CHAIN_REQUEST_SPACING) if path.startswith("/optionchain")
            else ("charts", DHAN_DATA_REQUEST_SPACING)
        )
        wait = max(
            _dhan_last_data_request + DHAN_DATA_REQUEST_SPACING,
            _dhan_last_endpoint_request.get(group, 0.0) + spacing,
            _dhan_data_retry_at,
        ) - now
        if wait > 0:
            time.sleep(wait)
        _dhan_last_data_request = time.monotonic()
        _dhan_last_endpoint_request[group] = _dhan_last_data_request


def _defer_dhan_data_requests(delay: float) -> None:
    global _dhan_data_retry_at
    with _DHAN_PACING_LOCK:
        _dhan_data_retry_at = max(_dhan_data_retry_at, time.monotonic() + delay)


def _is_dhan_rate_limit(exc: Exception) -> bool:
    message = str(exc)
    return "DH-904" in message or "HTTP 429" in message


class DhanApi:
    def __init__(self, credentials: dict[str, str]):
        access_token = credentials.get("access_token", "")
        if not access_token:
            raise DhanApiError(
                "Authorize Dhan with the saved API key before using market data."
            )
        client_id = credentials.get("client_id", "")
        if not client_id:
            raise DhanApiError("The saved Dhan client ID is missing. Save credentials again.")
        if not _dhan_token_is_valid(credentials):
            raise DhanApiError(
                "The Dhan access token has expired. Authorize again with the API key."
            )
        self.client_id = client_id
        self.access_token = access_token

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        def send() -> dict[str, Any]:
            if path.startswith(DHAN_DATA_PATHS):
                # A rate-limited request was not processed, so market-data reads are safe to retry.
                for delay in (*DHAN_RATE_LIMIT_BACKOFF, None):
                    _pace_dhan_data_request(path)
                    try:
                        return send_once()
                    except DhanApiError as exc:
                        if not _is_dhan_rate_limit(exc):
                            raise
                        _defer_dhan_data_requests(delay if delay is not None else 30.0)
                        if delay is None:
                            raise
            return send_once()

        def send_once() -> dict[str, Any]:
            return _request_dhan_json(
                f"{DHAN_API}{path}",
                method=method,
                payload=payload,
                headers={
                    "access-token": self.access_token,
                    "client-id": self.client_id,
                },
                **({"allow_list": True} if path in ("/positions", "/orders", "/super/orders") else {}),
            )

        try:
            return send()
        except DhanApiError as exc:
            if "DH-906" not in str(exc):
                raise
            credentials = _renew_dhan_credentials_after_rejection(self.access_token)
            self.access_token = credentials["access_token"]
            self.client_id = credentials["client_id"]
            try:
                return send()
            except DhanApiError as retry_exc:
                if "DH-906" in str(retry_exc):
                    raise DhanApiError(
                        "Dhan still rejects the renewed access token (DH-906). "
                        "Re-authorize Dhan and try again."
                    ) from retry_exc
                raise

    def get(self, path: str) -> dict[str, Any]:
        return self._request(path)

    def post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(path, method="POST", payload=payload)

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(path, method="PUT", payload=payload)

    def verify_profile(self) -> dict[str, Any]:
        profile = self.get("/profile")
        if str(profile.get("dhanClientId")) != self.client_id:
            raise DhanApiError("The Dhan profile client ID does not match the saved credentials.")
        if str(profile.get("dataPlan", "")).lower() != "active":
            raise DhanApiError(
                "Dhan Data API access is not active for this account. Enable a Dhan Data API plan."
            )
        return profile


def _candle_map(payload: dict[str, Any]) -> dict[date, dict[str, float]]:
    arrays = [payload.get(name) for name in ("timestamp", "high", "low")]
    if any(not isinstance(values, list) for values in arrays):
        raise DhanApiError("Dhan historical data is missing timestamps or high/low values.")
    timestamps, highs, lows = arrays
    if not (len(timestamps) == len(highs) == len(lows)):
        raise DhanApiError("Dhan historical data returned uneven candle arrays.")
    candles: dict[date, dict[str, float]] = {}
    for timestamp, high, low in zip(timestamps, highs, lows):
        try:
            candle_date = datetime.fromtimestamp(float(timestamp), timezone.utc).astimezone(IST).date()
            candle_high = float(high)
            candle_low = float(low)
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            raise DhanApiError("Dhan historical data contains an invalid candle.") from exc
        if not math.isfinite(candle_high) or not math.isfinite(candle_low) or candle_high < candle_low:
            raise DhanApiError("Dhan historical data contains an invalid candle range.")
        existing = candles.get(candle_date)
        if existing:
            existing["high"] = max(existing["high"], candle_high)
            existing["low"] = min(existing["low"], candle_low)
        else:
            candles[candle_date] = {"high": candle_high, "low": candle_low}
    return candles


def _dhan_intraday_daily_candles(
    api: DhanApi,
    *,
    security_id: str | int,
    segment: str,
    instrument: str,
    session_date: date,
) -> dict[date, dict[str, float]]:
    payload = api.post(
        "/charts/intraday",
        {
            "securityId": str(security_id),
            "exchangeSegment": segment,
            "instrument": instrument,
            "interval": 1,
            "oi": False,
            # Dhan's fromDate is exclusive: starting at 09:15:00 drops the 09:15 candle.
            "fromDate": f"{session_date.isoformat()} 00:00:00",
            "toDate": f"{(session_date + timedelta(days=1)).isoformat()} 00:00:00",
        },
    )
    return _candle_map(payload)


def _dhan_daily_candles(
    api: DhanApi,
    *,
    security_id: str | int,
    segment: str,
    instrument: str,
    start: date,
    end: date,
) -> dict[date, dict[str, float]]:
    payload = api.post(
        "/charts/historical",
        {
            "securityId": str(security_id),
            "exchangeSegment": segment,
            "instrument": instrument,
            "expiryCode": 0,
            "oi": False,
            "fromDate": start.isoformat(),
            "toDate": (end + timedelta(days=1)).isoformat(),
        },
    )
    return _candle_map(payload)


def _load_profile(api: DhanApi) -> dict[str, Any]:
    profile = api.verify_profile()
    return {
        "client_id": str(profile["dhanClientId"]),
        "name": str(profile.get("dhanClientName", "")),
        "data_validity": str(profile.get("dataValidity", "")),
        "token_validity": str(profile.get("tokenValidity", "")),
    }


def _expiry_dates(api: DhanApi, underlying_id: int, from_date: date) -> list[date]:
    payload = api.post(
        "/optionchain/expirylist",
        {"UnderlyingScrip": underlying_id, "UnderlyingSeg": "IDX_I"},
    )
    values = payload.get("data")
    if not isinstance(values, list):
        raise DhanApiError("Dhan did not return the NIFTY option expiry list.")
    expiries = sorted(
        {
            date.fromisoformat(value)
            for value in values
            if isinstance(value, str) and value >= from_date.isoformat()
        }
    )
    if not expiries:
        raise DhanApiError("Dhan returned no upcoming NIFTY option expiries.")
    return expiries[:6]


def _option_chain(api: DhanApi, underlying_id: int, expiry: date) -> dict[str, Any]:
    payload = api.post(
        "/optionchain",
        {
            "UnderlyingScrip": underlying_id,
            "UnderlyingSeg": "IDX_I",
            "Expiry": expiry.isoformat(),
        },
    )
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("oc"), dict):
        raise DhanApiError(f"Dhan returned no option chain for expiry {expiry.isoformat()}.")
    return data["oc"]


@_strategy_job(STRATEGY_ID)
def _nifty_live_quote(path: Path = DB_PATH) -> dict[str, Any]:
    with connect_db(path) as db:
        credentials = _ensure_dhan_credentials(db)
        underlying_id = int(_read_settings(db)["underlying_security_id"])
    if credentials is None:
        raise DhanApiError("Authorize Dhan to load the live NIFTY value.")

    payload = DhanApi(credentials).post(
        "/marketfeed/quote", {"IDX_I": [underlying_id]}
    )
    data = payload.get("data")
    instruments = data.get("IDX_I") if isinstance(data, dict) else None
    quote = instruments.get(str(underlying_id)) if isinstance(instruments, dict) else None
    if not isinstance(quote, dict):
        raise DhanApiError("Dhan returned no live NIFTY quote.")
    ohlc = quote.get("ohlc")
    if not isinstance(ohlc, dict):
        raise DhanApiError("Dhan's live NIFTY quote is missing the previous close.")
    try:
        last_price = float(quote["last_price"])
        previous_close = float(ohlc["close"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise DhanApiError("Dhan returned an invalid live NIFTY quote.") from exc
    if (
        not math.isfinite(last_price)
        or not math.isfinite(previous_close)
        or last_price <= 0
        or previous_close <= 0
    ):
        raise DhanApiError("Dhan returned an invalid live NIFTY quote.")
    change = last_price - previous_close
    return {
        "last_price": last_price,
        "previous_close": previous_close,
        "change": change,
        "change_pct": change / previous_close * 100,
        "as_of": str(quote.get("last_trade_time") or ""),
    }


SESSION_LOCK = threading.Lock()
SESSION_PREVIEW_LOCK = threading.Lock()
SESSION_PREVIEWS: dict[tuple[str, str], dict[str, Any]] = {}
SESSION_LAST_ATTEMPT: dict[tuple[str, str], datetime] = {}
SESSION_LAST_ERROR: dict[tuple[str, str], str] = {}


def _session_state_key(path: Path, session_date: str) -> tuple[str, str]:
    return str(path.expanduser().resolve()), session_date


def _get_session_preview(
    path: Path, session_date: str
) -> dict[str, Any] | None:
    key = _session_state_key(path, session_date)
    with SESSION_PREVIEW_LOCK:
        preview = SESSION_PREVIEWS.get(key)
        return copy.deepcopy(preview) if preview else None


def _list_session_previews(path: Path) -> list[dict[str, Any]]:
    data_dir = str(path.expanduser().resolve())
    with SESSION_PREVIEW_LOCK:
        return [
            copy.deepcopy(preview)
            for (preview_dir, _), preview in SESSION_PREVIEWS.items()
            if preview_dir == data_dir
        ]


AUTOMATION_EVENT_KEEP = 1000


def _record_automation_event(
    path: Path,
    category: str,
    action: str,
    outcome: str,
    message: str,
    *,
    session_date: str = "",
    option_type: str = "",
    trigger: str = "automatic",
    now: datetime | None = None,
) -> None:
    """Appends one row to the Strategy rules history. History must never break the action."""
    stamp = (now or datetime.now(IST)).astimezone(IST).isoformat(timespec="seconds")
    try:
        with connect_db(path) as db:
            if outcome == "failed":
                # A retry that fails the same way every few seconds is one entry, not hundreds.
                last = db.execute(
                    """
                    SELECT outcome, message, created_at FROM automation_events
                    WHERE category = ? AND action = ? AND session_date = ? AND option_type = ?
                    ORDER BY event_id DESC LIMIT 1
                    """,
                    (category, action, session_date, option_type),
                ).fetchone()
                if (
                    last and last["outcome"] == "failed" and last["message"] == message
                    and last["created_at"][:10] == stamp[:10]
                ):
                    return
            db.execute(
                """
                INSERT INTO automation_events
                    (category, action, session_date, option_type, outcome, trigger,
                     message, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (category, action, session_date, option_type, outcome, trigger, message, stamp),
            )
            db.execute(
                "DELETE FROM automation_events WHERE event_id <= "
                "(SELECT MAX(event_id) FROM automation_events) - ?",
                (AUTOMATION_EVENT_KEEP,),
            )
    except sqlite3.Error as exc:
        _console_log(f"Could not record automation history: {exc}")


def _automation_history_payload(db: sqlite3.Connection, limit: int = 100) -> dict[str, Any]:
    return {
        category: [
            dict(row)
            for row in db.execute(
                """
                SELECT event_id, action, session_date, option_type, outcome, trigger,
                       message, created_at
                FROM automation_events WHERE category = ?
                ORDER BY event_id DESC LIMIT ?
                """,
                (category, limit),
            )
        ]
        for category in ("cutoff", "gap")
    }


@_strategy_job(STRATEGY_ID)
def create_next_trade_session(
    path: Path = DB_PATH,
    now: datetime | None = None,
    *,
    trigger: str = "manual",
) -> dict[str, Any]:
    if not SESSION_LOCK.acquire(blocking=False):
        raise RequestError("A Dhan session refresh is already running.")
    try:
        try:
            result = _create_next_trade_session(path, now)
        except Exception as exc:
            if trigger == "automatic":
                _record_automation_event(
                    path, "cutoff", "session_generated", "failed", str(exc)[:300],
                    trigger=trigger, now=now,
                )
            raise
        if result.get("status") == "preview":
            key = _session_state_key(path, result["session_date"])
            with SESSION_PREVIEW_LOCK:
                SESSION_PREVIEWS[key] = copy.deepcopy(result)
                SESSION_LAST_ERROR.pop(key, None)
            _record_automation_event(
                path, "cutoff", "session_generated", "success",
                f"Generated the preview using market data through {result['data_as_of']} "
                f"with {result.get('quotes_saved', 0)} option quotes.",
                session_date=result["session_date"], trigger=trigger, now=now,
            )
            current = (now or datetime.now(IST)).astimezone(IST)
            with connect_db(path) as db:
                open_holdings = db.execute(
                    "SELECT COUNT(*) FROM market_entries WHERE outcome = 'open'"
                ).fetchone()[0]
            try:
                warning = _recalculate_open_holding_stops(path, current)
            except (RequestError, sqlite3.Error, OSError, ValueError) as exc:
                warning = str(exc)
            if warning:
                result["holding_stop_warning"] = warning
            recalculation = (
                ("failed", f"Recalculation needs attention: {warning}"[:300]) if warning
                else ("success", f"Recalculated min(TSL, stop loss) for {open_holdings} open holding(s).")
                if open_holdings
                else ("skipped", "There were no open holdings to recalculate.")
            )
            _record_automation_event(
                path, "cutoff", "holdings_recalculated", *recalculation,
                session_date=result["session_date"], trigger=trigger, now=now,
            )
        return result
    finally:
        SESSION_LOCK.release()


def _create_next_trade_session(
    path: Path, now: datetime | None = None
) -> dict[str, Any]:
    current = (now or datetime.now(IST)).astimezone(IST)
    with connect_db(path) as db:
        holidays = {
            date.fromisoformat(row["holiday_date"])
            for row in db.execute("SELECT holiday_date FROM holidays")
        }
        settings = _read_settings(db)
        cutoff = _parse_session_cutoff(
            _read_strategy_settings(db)["session_cutoff_time"]
        )
        scheduled_dates = _scheduled_session_dates(current, holidays, cutoff)
        trade_date, as_of = scheduled_dates
        _require_trading_day(db, trade_date)
        existing = db.execute(
            "SELECT status, error_message FROM trade_sessions WHERE session_date = ?",
            (trade_date.isoformat(),),
        ).fetchone()
        if existing and existing["status"] == "complete":
            return {"session_date": trade_date.isoformat(), "status": "complete", "already_exists": True}
        credentials = _ensure_dhan_credentials(db, current)
        if credentials is None:
            raise RequestError("Save your Dhan client ID and credentials first.")
        if not _dhan_auto_authorization_configured(credentials) and (
            not credentials.get("api_key") or not credentials.get("api_secret")
        ):
            raise RequestError("Save your Dhan API key and API secret first.")
        if not _dhan_token_is_valid(credentials, current):
            raise RequestError(
                "Authorize Dhan with the API key before creating a session. "
                "Dhan consent tokens expire after 24 hours."
            )
        created_at = current.isoformat(timespec="seconds")
    api = DhanApi(credentials)
    _load_profile(api)
    underlying_id = int(settings["underlying_security_id"])
    underlying_candles = _dhan_daily_candles(
        api,
        security_id=underlying_id,
        segment="IDX_I",
        instrument="INDEX",
        start=as_of - timedelta(days=10),
        end=as_of,
    )
    if as_of not in underlying_candles:
        try:
            intraday_candles = _dhan_intraday_daily_candles(
                api,
                security_id=underlying_id,
                segment="IDX_I",
                instrument="INDEX",
                session_date=as_of,
            )
        except DhanApiError as exc:
            raise DhanApiError(
                f"Dhan returned no NIFTY daily candle for {as_of.isoformat()}, "
                f"and the 1-minute fallback failed: {exc}"
            ) from exc
        if as_of in intraday_candles:
            underlying_candles[as_of] = intraday_candles[as_of]
    if as_of not in underlying_candles:
        latest_available = max(
            (day for day in underlying_candles if day <= as_of),
            default=None,
        )
        latest_detail = (
            latest_available.isoformat() if latest_available else "none"
        )
        raise DhanApiError(
            f"Dhan returned no NIFTY daily candle for {as_of.isoformat()}. "
            f"Latest candle returned on or before that date: {latest_detail}. "
            f"The 1-minute NIFTY fallback also returned no candles for {as_of.isoformat()}. "
            "The session was not created; the app retries automatically while running "
            "with valid Dhan authorization."
        )
    recent_dates = sorted(day for day in underlying_candles if day <= as_of)[-2:]
    if len(recent_dates) != 2:
        raise DhanApiError("Dhan did not return two completed NIFTY daily candles.")
    recent_bars = [
        {"date": day.isoformat(), **underlying_candles[day]} for day in recent_dates
    ]
    settings_buffer = settings["buffer_pct"] / 100
    strike_step = settings["strike_step"]
    put_base = _strike_step_round(
        max(bar["high"] for bar in recent_bars) * (1 + settings_buffer),
        strike_step,
        "up",
    )
    call_base = _strike_step_round(
        min(bar["low"] for bar in recent_bars) * (1 - settings_buffer),
        strike_step,
        "down",
    )
    expiries = _expiry_dates(api, underlying_id, trade_date)
    ladders = {
        "PUT": [
            (put_base - strike_step * offset, "pe")
            for offset in range(10)
        ],
        "CALL": [
            (call_base + strike_step * offset, "ce")
            for offset in range(10)
        ],
    }
    candidates: list[dict[str, Any]] = []
    latest_oc_request = 0.0
    for expiry in expiries:
        since_request = time.monotonic() - latest_oc_request
        if latest_oc_request and since_request < 3.05:
            time.sleep(3.05 - since_request)
        chain = _option_chain(api, underlying_id, expiry)
        latest_oc_request = time.monotonic()
        for option_type, ladder in ladders.items():
            side_key = "pe" if option_type == "PUT" else "ce"
            for strike, _ in ladder:
                try:
                    strike_data = next(
                        (
                            value
                            for key, value in chain.items()
                            if math.isclose(float(key), strike, abs_tol=0.001)
                        ),
                        None,
                    )
                except (TypeError, ValueError) as exc:
                    raise DhanApiError("Dhan returned an invalid option-chain strike.") from exc
                option = strike_data.get(side_key) if isinstance(strike_data, dict) else None
                if not isinstance(option, dict) or not option.get("security_id"):
                    continue
                try:
                    last_price = float(option.get("last_price") or 0)
                    oi_value = float(option.get("oi") or 0)
                except (TypeError, ValueError) as exc:
                    raise DhanApiError("Dhan returned an invalid option premium or OI.") from exc
                if (
                    not math.isfinite(last_price)
                    or last_price < 0
                    or not math.isfinite(oi_value)
                    or not oi_value.is_integer()
                    or oi_value < 0
                ):
                    raise DhanApiError("Dhan returned an invalid option premium or OI.")
                open_interest = int(oi_value)
                target_premium = strike * settings["premium_pct"] / 100
                quote = {
                    "expiry": expiry,
                    "option_type": option_type,
                    "strike": strike,
                    "security_id": str(option["security_id"]),
                    "last_price": last_price,
                    "open_interest": open_interest,
                    "high_2d": None,
                    "low_2d": None,
                }
                if last_price > target_premium and open_interest >= settings["min_open_interest"]:
                    candles = _dhan_daily_candles(
                        api,
                        security_id=quote["security_id"],
                        segment="NSE_FNO",
                        instrument="OPTIDX",
                        start=min(recent_dates) - timedelta(days=1),
                        end=as_of,
                    )
                    for missing_date in recent_dates:
                        if missing_date not in candles:
                            time.sleep(0.21)
                            intraday_candles = _dhan_intraday_daily_candles(
                                api,
                                security_id=quote["security_id"],
                                segment="NSE_FNO",
                                instrument="OPTIDX",
                                session_date=missing_date,
                            )
                            if missing_date in intraday_candles:
                                candles[missing_date] = intraday_candles[missing_date]
                    if all(day in candles for day in recent_dates):
                        quote["high_2d"] = max(candles[day]["high"] for day in recent_dates)
                        quote["low_2d"] = min(candles[day]["low"] for day in recent_dates)
                    time.sleep(0.21)
                candidates.append(quote)
    if not candidates:
        raise DhanApiError(
            "Dhan returned no option contracts for the calculated NIFTY strike ladders."
        )
    return {
        "session_date": trade_date.isoformat(),
        "data_as_of": as_of.isoformat(),
        "created_at": created_at,
        "status": "preview",
        "quotes_saved": len(candidates),
        "bars": recent_bars,
        "expiries": [expiry.isoformat() for expiry in expiries],
        "quotes": [
            {
                **quote,
                "expiry": quote["expiry"].isoformat(),
                "updated_at": created_at,
            }
            for quote in candidates
        ],
    }


@_strategy_job(STRATEGY_ID)
def save_next_trade_session(
    path: Path = DB_PATH,
    session_date: str | None = None,
    *,
    trigger: str = "manual",
) -> dict[str, Any]:
    if not session_date:
        raise RequestError("Choose a generated session to save.")
    session_day = _parse_iso_date(session_date, "Session date")
    with connect_db(path) as db:
        _require_trading_day(db, session_day, "session")
    if not SESSION_LOCK.acquire(blocking=False):
        raise RequestError("A Dhan session refresh is already running.")
    try:
        preview = _get_session_preview(path, session_date)
        if preview is None:
            with connect_db(path) as db:
                saved = db.execute(
                    "SELECT status, data_as_of FROM trade_sessions WHERE session_date = ?",
                    (session_date,),
                ).fetchone()
            if saved and saved["status"] == "complete":
                return {
                    "session_date": session_date,
                    "data_as_of": saved["data_as_of"],
                    "status": "complete",
                    "already_exists": True,
                }
            raise RequestError("There is no in-memory preview for this session. Generate it again.")

        with connect_db(path) as db:
            db.execute(
                """
                INSERT INTO trade_sessions
                    (session_date, data_as_of, created_at, status, error_message, expiries_json)
                VALUES (?, ?, ?, 'complete', '', ?)
                ON CONFLICT(session_date) DO UPDATE SET
                    data_as_of = excluded.data_as_of,
                    created_at = excluded.created_at,
                    status = 'complete',
                    error_message = '',
                    expiries_json = excluded.expiries_json
                """,
                (
                    preview["session_date"],
                    preview["data_as_of"],
                    preview["created_at"],
                    json.dumps(preview["expiries"]),
                ),
            )
            db.executemany(
                """
                INSERT INTO daily_bars (session_date, high, low) VALUES (?, ?, ?)
                ON CONFLICT(session_date) DO UPDATE SET high = excluded.high, low = excluded.low
                """,
                [
                    (bar["date"], bar["high"], bar["low"])
                    for bar in preview["bars"]
                ],
            )
            db.execute(
                "DELETE FROM session_gap_scenarios WHERE session_date = ?",
                (preview["session_date"],),
            )
            db.execute(
                "DELETE FROM session_option_quotes WHERE session_date = ?",
                (preview["session_date"],),
            )
            db.executemany(
                """
                INSERT INTO session_option_quotes
                    (session_date, expiry, option_type, strike, security_id, last_price,
                     high_2d, low_2d, open_interest, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        preview["session_date"],
                        quote["expiry"],
                        quote["option_type"],
                        quote["strike"],
                        quote["security_id"],
                        quote["last_price"],
                        quote["high_2d"],
                        quote["low_2d"],
                        quote["open_interest"],
                        quote["updated_at"],
                    )
                    for quote in preview["quotes"]
                ],
            )
            _ensure_gap_scenario_rows(
                db, preview["session_date"], datetime.now(IST)
            )
        key = _session_state_key(path, session_date)
        with SESSION_PREVIEW_LOCK:
            SESSION_PREVIEWS.pop(key, None)
            SESSION_LAST_ERROR.pop(key, None)
        _record_session_lot_sizes(path, preview["session_date"])
        _record_automation_event(
            path, "cutoff", "session_saved", "success",
            f"Saved the session with {preview['quotes_saved']} option quotes.",
            session_date=preview["session_date"], trigger=trigger,
        )
        return {
            "session_date": preview["session_date"],
            "data_as_of": preview["data_as_of"],
            "status": "complete",
            "quotes_saved": preview["quotes_saved"],
        }
    finally:
        SESSION_LOCK.release()


def delete_saved_session(
    path: Path = DB_PATH, session_date: str | None = None
) -> dict[str, Any]:
    if not session_date:
        raise RequestError("Choose a saved session to delete.")
    normalized_date = _parse_iso_date(session_date, "Session date").isoformat()
    if not SESSION_LOCK.acquire(blocking=False):
        raise RequestError("A Dhan session operation is in progress. Try again shortly.")
    try:
        with connect_db(path) as db:
            row = db.execute(
                "SELECT status FROM trade_sessions WHERE session_date = ?",
                (normalized_date,),
            ).fetchone()
            if row is None:
                raise RequestError("The saved session was not found.")
            if row["status"] != "complete":
                raise RequestError("Only completed saved sessions can be deleted.")
            db.execute(
                "DELETE FROM trade_sessions WHERE session_date = ?",
                (normalized_date,),
            )
        key = _session_state_key(path, normalized_date)
        with SESSION_PREVIEW_LOCK:
            SESSION_PREVIEWS.pop(key, None)
            SESSION_LAST_ATTEMPT.pop(key, None)
            SESSION_LAST_ERROR.pop(key, None)
        return {"deleted": True, "session_date": normalized_date}
    finally:
        SESSION_LOCK.release()


def _strike_step_round(value: float, step: float, direction: str) -> float:
    if direction == "up":
        return float(math.ceil(value / step) * step)
    return float(math.floor(value / step) * step)


def _validate_dashboard_session_date(
    db: sqlite3.Connection,
    selected_date: date,
    current: datetime,
    preview: dict[str, Any] | None = None,
) -> None:
    current = current.astimezone(IST)
    today = current.date()
    calendar_status = _calendar_status(db, selected_date)
    if not calendar_status["is_trading_day"]:
        raise RequestError(
            f"{selected_date.strftime('%d %b %Y')} is not an NSE trading day: "
            f"{calendar_status['reason']}."
        )

    session = db.execute(
        "SELECT status FROM trade_sessions WHERE session_date = ?",
        (selected_date.isoformat(),),
    ).fetchone()
    has_session = (
        (session is not None and session["status"] == "complete")
        or (preview is not None and preview.get("session_date") == selected_date.isoformat())
    )
    if selected_date > today:
        holidays = {
            date.fromisoformat(row["holiday_date"])
            for row in db.execute("SELECT holiday_date FROM holidays")
        }
        next_session = _next_trading_day(today, holidays)
        if selected_date != next_session:
            raise RequestError(
                f"Only the next NSE trading day, {next_session.strftime('%d %b %Y')}, "
                "can be selected in the future."
            )
    elif selected_date < today and not has_session:
        raise RequestError(
            f"No saved session exists for {selected_date.strftime('%d %b %Y')}. "
            "No data was loaded; choose a date from Session history."
        )


def _build_dashboard(
    db: sqlite3.Connection,
    selected_date: date | None = None,
    preview: dict[str, Any] | None = None,
    preview_history: list[dict[str, Any]] | None = None,
    allow_cached_quotes: bool = True,
) -> dict[str, Any]:
    settings = _read_settings(db)
    integration_settings = _read_integration_settings(db)
    if selected_date is None:
        selected_date = datetime.now(IST).date()
    session = db.execute(
        """
        SELECT session_date, data_as_of, created_at, status, error_message, expiries_json
        FROM trade_sessions WHERE session_date = ?
        """,
        (selected_date.isoformat(),),
    ).fetchone()
    if (
        preview
        and preview["session_date"] == selected_date.isoformat()
        and not (session and session["status"] == "complete")
    ):
        session = {
            "session_date": preview["session_date"],
            "data_as_of": preview["data_as_of"],
            "created_at": preview["created_at"],
            "status": "preview",
            "error_message": "",
            "expiries_json": json.dumps(preview["expiries"]),
        }
    holidays = {
        date.fromisoformat(row["holiday_date"])
        for row in db.execute("SELECT holiday_date FROM holidays")
    }
    market_data_as_of = (
        date.fromisoformat(session["data_as_of"])
        if session and session["data_as_of"]
        else selected_date
    )
    bars = [
        dict(row)
        for row in db.execute(
            "SELECT session_date AS date, high, low FROM daily_bars ORDER BY session_date DESC"
        )
    ]
    if preview and session and session["status"] == "preview":
        bars_by_date = {bar["date"]: bar for bar in bars}
        bars_by_date.update({bar["date"]: bar for bar in preview["bars"]})
        bars = sorted(
            bars_by_date.values(), key=lambda bar: bar["date"], reverse=True
        )
    recent_bars = [
            row for row in bars if date.fromisoformat(row["date"]) <= market_data_as_of
    ][:2]
    market = None
    put_base = call_base = None
    if len(recent_bars) == 2:
        highest_high = max(row["high"] for row in recent_bars)
        lowest_low = min(row["low"] for row in recent_bars)
        put_base = _strike_step_round(
            highest_high * (1 + settings["buffer_pct"] / 100),
            settings["strike_step"],
            "up",
        )
        call_base = _strike_step_round(
            lowest_low * (1 - settings["buffer_pct"] / 100),
            settings["strike_step"],
            "down",
        )
        market = {
            "date": selected_date.isoformat(),
            "bars": recent_bars,
            "highest_high": highest_high,
            "lowest_low": lowest_low,
            "put_base": put_base,
            "call_base": call_base,
        }

    if session:
        if session["status"] == "complete":
            expiries = [
                date.fromisoformat(value)
                for value in json.loads(session["expiries_json"])
            ]
            quotes = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT expiry, option_type, strike, high_2d, low_2d, open_interest,
                           last_price, security_id, updated_at
                    FROM session_option_quotes WHERE session_date = ?
                    """,
                    (selected_date.isoformat(),),
                )
            ]
        elif session["status"] == "preview" and preview:
            expiries = [
                date.fromisoformat(value) for value in preview["expiries"]
            ]
            quotes = [dict(quote) for quote in preview["quotes"]]
        else:
            expiries = next_expiries(selected_date, holidays)
            quotes = []
    else:
        expiries = next_expiries(selected_date, holidays)
        quotes = (
            [
                dict(row)
                for row in db.execute(
                    """
                    SELECT expiry, option_type, strike, high_2d, low_2d, open_interest,
                           NULL AS last_price, NULL AS security_id, updated_at
                    FROM option_quotes ORDER BY expiry, option_type, strike
                    """
                )
            ]
            if allow_cached_quotes
            else []
        )
    recommendations: dict[str, Any] = {"PUT": None, "CALL": None}
    strikes: dict[str, list[dict[str, Any]]] = {"PUT": [], "CALL": []}
    if market:
        for option_type, base, direction in (
            ("PUT", put_base, -1),
            ("CALL", call_base, 1),
        ):
            for offset in range(10):
                strike = base + direction * settings["strike_step"] * offset
                target_premium = strike * settings["premium_pct"] / 100
                strikes[option_type].append(
                    {
                        "strike": strike,
                        "target_premium": target_premium,
                    }
                )
            for expiry in expiries:
                eligible_quotes: list[dict[str, Any]] = []
                for strike_row in strikes[option_type]:
                    strike = strike_row["strike"]
                    target_premium = strike_row["target_premium"]
                    quote = next(
                        (
                            item
                            for item in quotes
                            if item["expiry"] == expiry.isoformat()
                            and item["option_type"] == option_type
                            and item["strike"] == strike
                        ),
                        None,
                    )
                    premium = quote["low_2d"] if quote else None
                    if (
                        premium is not None
                        and premium > target_premium
                        and quote["open_interest"] is not None
                        and quote["open_interest"] >= settings["min_open_interest"]
                    ):
                        eligible_quotes.append(
                            {
                                "expiry": expiry.isoformat(),
                                "strike": strike,
                                "premium": premium,
                                "last_price": quote.get("last_price"),
                                "target_premium": target_premium,
                                "open_interest": quote["open_interest"],
                                "two_day_high": quote["high_2d"],
                                "option_type": option_type,
                                "security_id": quote.get("security_id"),
                            }
                        )
                if eligible_quotes:
                    recommendations[option_type] = min(
                        eligible_quotes,
                        key=lambda item: item["premium"] - item["target_premium"],
                    )
                    break

    for option_type, recommendation in recommendations.items():
        if recommendation is None:
            continue
        entry = recommendation["premium"] * (1 - settings["entry_discount_pct"] / 100)
        main_stop = entry * (1 + settings["main_stop_pct"] / 100)
        trailing_reference = recommendation["two_day_high"]
        trailing_stop = (
            trailing_reference * (1 + settings["trailing_stop_pct"] / 100)
            if trailing_reference is not None
            else None
        )
        stops = [stop for stop in (main_stop, trailing_stop) if stop is not None]
        recommendation["levels"] = {
            "entry": entry,
            "target": entry * (1 - settings["target_pct"] / 100),
            "main_stop": main_stop,
            "trailing_stop": trailing_stop,
            "stop_loss": min(stops),
        }

    session_history = [
        {
            "session_date": row["session_date"],
            "data_as_of": row["data_as_of"],
            "created_at": row["created_at"],
            "status": "saved",
        }
        for row in db.execute(
            """
            SELECT session_date, data_as_of, created_at
            FROM trade_sessions WHERE status = 'complete'
            ORDER BY session_date DESC
            """
        )
    ]
    saved_dates = {item["session_date"] for item in session_history}
    session_history.extend(
        {
            "session_date": item["session_date"],
            "data_as_of": item["data_as_of"],
            "created_at": item["created_at"],
            "status": "preview",
        }
        for item in (preview_history or [])
        if item["session_date"] not in saved_dates
    )
    session_history.sort(
        key=lambda item: (item["session_date"], item["status"] == "saved"),
        reverse=True,
    )

    gap_scenarios = _read_gap_scenarios(db, selected_date.isoformat())
    for option_type in ("PUT", "CALL"):
        gap_scenarios.setdefault(
            option_type,
            {
                "status": "not_recorded",
                "recommendation": None,
                "error_message": "",
                "updated_at": "",
            },
        )
    gap_market = next(
        (
            scenario.get("reference")
            for scenario in gap_scenarios.values()
            if scenario.get("reference")
        ),
        None,
    )
    dashboard_data = {
        "recommendations": recommendations,
        "gap_scenarios": gap_scenarios,
    }

    return {
        "settings": settings,
        "strategy_settings": _read_strategy_settings(db),
        "as_of": selected_date.isoformat(),
        "market": market,
        "expiries": [expiry.isoformat() for expiry in expiries],
        "strikes": strikes,
        "recommendations": recommendations,
        "gap_scenarios": gap_scenarios,
        "gap_market": gap_market,
        "active_recommendations": {
            option_type: _execution_recommendation(dashboard_data, option_type)
            for option_type in ("PUT", "CALL")
        },
        "trade_session": dict(session) if session else None,
        "calendar": _calendar_status(db, selected_date),
        "session_history": session_history,
        "bars": recent_bars,
        "quotes": quotes,
        "holidays": [
            dict(row)
            for row in db.execute(
                "SELECT holiday_date AS date, description, source FROM holidays ORDER BY holiday_date"
            )
        ],
        "holiday_source": integration_settings["holiday_source_url"],
        "holiday_last_sync_at": integration_settings["holiday_last_sync_at"],
    }


def _dhan_intraday_option_bars(
    api: DhanApi,
    security_id: str,
    start: date,
    end: date,
    *,
    end_time: datetime | None = None,
) -> dict[date, list[dict[str, Any]]]:
    return _dhan_intraday_bars(
        api,
        security_id,
        start,
        end,
        exchange_segment="NSE_FNO",
        instrument="OPTIDX",
        end_time=end_time,
    )


def _dhan_intraday_bars(
    api: DhanApi,
    security_id: str,
    start: date,
    end: date,
    *,
    exchange_segment: str,
    instrument: str,
    end_time: datetime | None = None,
) -> dict[date, list[dict[str, Any]]]:
    candles: dict[date, list[dict[str, Any]]] = {}
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=88), end)
        to_datetime = (
            end_time.strftime("%Y-%m-%d %H:%M:%S")
            if end_time is not None and chunk_end == end
            else f"{(chunk_end + timedelta(days=1)).isoformat()} 00:00:00"
        )
        payload = api.post(
            "/charts/intraday",
            {
                "securityId": security_id,
                "exchangeSegment": exchange_segment,
                "instrument": instrument,
                "interval": 1,
                "oi": False,
                # Dhan's fromDate is exclusive: starting at 09:15:00 drops the 09:15 candle.
                "fromDate": f"{chunk_start.isoformat()} 00:00:00",
                "toDate": to_datetime,
            },
        )
        fields = ("timestamp", "open", "high", "low", "close")
        arrays = [payload.get(name) for name in fields]
        if any(not isinstance(values, list) for values in arrays):
            raise DhanApiError("Dhan intraday option data is missing OHLC candles.")
        if len({len(values) for values in arrays}) != 1:
            raise DhanApiError("Dhan returned uneven intraday option candle arrays.")
        volumes = payload.get("volume")
        if not isinstance(volumes, list):
            volumes = [0] * len(arrays[0])
        elif len(volumes) != len(arrays[0]):
            raise DhanApiError("Dhan returned uneven intraday volume data.")
        timestamps, opens, highs, lows, closes = arrays
        for timestamp, open_price, high, low, close, volume in zip(
            timestamps, opens, highs, lows, closes, volumes
        ):
            try:
                epoch = float(timestamp)
                if epoch > 10_000_000_000:
                    epoch /= 1000
                local_time = datetime.fromtimestamp(
                    epoch, timezone.utc
                ).astimezone(IST)
                values = {
                    "open": float(open_price),
                    "high": float(high),
                    "low": float(low),
                    "close": float(close),
                }
                volume_value = int(volume or 0)
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                raise DhanApiError("Dhan intraday option data has an invalid candle.") from exc
            if (
                not all(math.isfinite(value) and value >= 0 for value in values.values())
                or values["high"] < max(values["open"], values["close"], values["low"])
                or values["low"] > min(values["open"], values["close"])
                or volume_value < 0
            ):
                raise DhanApiError("Dhan intraday option data has an invalid OHLC range.")
            if not start <= local_time.date() <= end:
                continue
            if not datetime_time(9, 15) <= local_time.time() < datetime_time(15, 30):
                continue
            candle = {
                "timestamp": int(local_time.timestamp()),
                "time": local_time.isoformat(timespec="seconds"),
                **values,
                "volume": volume_value,
            }
            candles.setdefault(local_time.date(), []).append(candle)
        if chunk_end < end:
            time.sleep(0.21)
        chunk_start = chunk_end + timedelta(days=1)
    for day_candles in candles.values():
        day_candles.sort(key=lambda candle: candle["timestamp"])
    return candles


GAP_SCENARIO_LOCK = threading.Lock()
GAP_SCENARIO_RETRY_SECONDS = 15
GAP_PAST_RETRY_SECONDS = 600
GAP_LATE_NOTICE = timedelta(minutes=3)
GAP_CATCH_UP_DAYS = 7
GAP_SCHEDULER_SECONDS = 5
# Completed 09:15-09:30 option windows never change, so a retry reuses what it already fetched.
GAP_OPTION_WINDOWS: dict[tuple[str, str, str], dict[str, Any]] = {}
GAP_SCENARIO_FINAL_STATUSES = {
    "not_triggered", "triggered", "unavailable", "no_normal_setup"
}


def _first_15m_extremes(candles: list[dict[str, Any]]) -> dict[str, Any] | None:
    window = [
        candle
        for candle in candles
        if datetime_time(9, 15)
        <= datetime.fromisoformat(candle["time"]).astimezone(IST).time()
        < datetime_time(9, 30)
    ]
    if not window:
        return None
    return {
        "high": max(candle["high"] for candle in window),
        "low": min(candle["low"] for candle in window),
        "candles": len(window),
    }


def _gap_window_is_complete(candles: list[dict[str, Any]]) -> bool:
    window_times = [
        datetime.fromisoformat(candle["time"]).astimezone(IST).time()
        for candle in candles
        if datetime_time(9, 15)
        <= datetime.fromisoformat(candle["time"]).astimezone(IST).time()
        < datetime_time(9, 30)
    ]
    return bool(window_times) and max(window_times) >= datetime_time(9, 29)


def _gap_trigger(entry: float, window_low: float) -> tuple[int, bool]:
    entry_floor = math.floor(entry)
    return entry_floor, window_low < entry_floor


def _calculate_gap_setup(
    option_type: str,
    reference: dict[str, float],
    expiries: list[str],
    quotes: list[dict[str, Any]],
    settings: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    is_put = option_type == "PUT"
    base = reference["put_base"] if is_put else reference["call_base"]
    direction = -1 if is_put else 1
    strikes = [
        {
            "strike": base + direction * settings["strike_step"] * offset,
            "target_premium": (
                (base + direction * settings["strike_step"] * offset)
                * settings["premium_pct"] / 100
            ),
        }
        for offset in range(10)
    ]
    candidates = [
        quote
        for quote in quotes
        if any(
            math.isclose(float(quote["strike"]), row["strike"], abs_tol=0.001)
            for row in strikes
        )
    ]
    for expiry in expiries:
        eligible = [
            {
                **quote,
                "premium": quote["low_15m"],
                "target_premium": quote["strike"] * settings["premium_pct"] / 100,
                "two_day_high": quote.get("high_2d"),
                "option_type": option_type,
            }
            for quote in candidates
            if quote["expiry"] == expiry
            and quote.get("low_15m") is not None
            and quote["low_15m"]
            > quote["strike"] * settings["premium_pct"] / 100
            and quote.get("open_interest") is not None
            and quote["open_interest"] >= settings["min_open_interest"]
        ]
        if eligible:
            recommendation = min(
                eligible,
                key=lambda quote: quote["premium"] - quote["target_premium"],
            )
            entry = recommendation["premium"] * (
                1 - settings["entry_discount_pct"] / 100
            )
            main_stop = entry * (1 + settings["main_stop_pct"] / 100)
            recommendation["levels"] = {
                "entry": entry,
                "target": entry * (1 - settings["target_pct"] / 100),
                "main_stop": main_stop,
                "trailing_stop": None,
                "stop_loss": main_stop,
            }
            high_2d = recommendation["two_day_high"]
            if high_2d is not None:
                _set_gap_tsl(recommendation, high_2d, settings)
            return recommendation, strikes
    return None, strikes


def _set_gap_tsl(
    recommendation: dict[str, Any], high: float, settings: dict[str, Any]
) -> None:
    recommendation["high_2d"] = recommendation["two_day_high"] = high
    recommendation["tsl_basis"] = "selected_contract_high_2d"
    levels = recommendation["levels"]
    levels["trailing_stop"] = high * (1 + settings["trailing_stop_pct"] / 100)
    levels["stop_loss"] = min(levels["main_stop"], levels["trailing_stop"])


def _saved_gap_high(
    db: sqlite3.Connection, session_date: str, recommendation: dict[str, Any]
) -> float | None:
    quote = db.execute(
        """
        SELECT high_2d FROM session_option_quotes
        WHERE session_date = ? AND expiry = ? AND option_type = ? AND strike = ?
          AND security_id = ?
        """,
        (session_date, recommendation["expiry"], recommendation["option_type"],
         recommendation["strike"], str(recommendation["security_id"])),
    ).fetchone()
    high = quote["high_2d"] if quote else None
    return high if high is not None and math.isfinite(high) and high > 0 else None


def _complete_gap_tsl(
    path: Path, api: DhanApi, session_day: date,
    recommendation: dict[str, Any], settings: dict[str, Any],
) -> None:
    if recommendation.get("tsl_basis") == "selected_contract_high_2d":
        return
    with connect_db(path) as db:
        high = _saved_gap_high(db, session_day.isoformat(), recommendation)
        session = db.execute(
            "SELECT data_as_of FROM trade_sessions WHERE session_date = ?",
            (session_day.isoformat(),),
        ).fetchone()
        holidays = {
            date.fromisoformat(row["holiday_date"])
            for row in db.execute("SELECT holiday_date FROM holidays")
        }
    if high is None:
        if session is None:
            raise RequestError("The gap setup has no saved session for its two-day reference.")
        as_of = date.fromisoformat(session["data_as_of"])
        previous = _previous_trading_day(as_of, holidays)
        security_id = recommendation["security_id"]
        candles = _dhan_daily_candles(
            api, security_id=security_id, segment="NSE_FNO", instrument="OPTIDX",
            start=previous, end=as_of,
        )
        for day in (previous, as_of):
            if day not in candles:
                time.sleep(0.21)
                candles.update(_dhan_intraday_daily_candles(
                    api, security_id=security_id, segment="NSE_FNO",
                    instrument="OPTIDX", session_date=day,
                ))
        if any(day not in candles for day in (previous, as_of)):
            raise DhanApiError(
                f"The selected gap contract {security_id} is missing two-day high data "
                f"for {previous} and {as_of}. The gap check will retry."
            )
        high = max(candles[day]["high"] for day in (previous, as_of))
        if not math.isfinite(high) or high <= 0:
            raise DhanApiError("Dhan returned an invalid selected-contract two-day high.")
    _set_gap_tsl(recommendation, high, settings)


def _history_contract_label(contract: dict[str, Any], side: str) -> str:
    expiry = date.fromisoformat(contract["expiry"]).strftime("%d %b").upper()
    return f"NIFTY {expiry} {float(contract['strike']):,.0f} {side}"


def _gap_event_message(
    side: str,
    result: dict[str, Any],
    due: datetime_time,
    *,
    late: timedelta = timedelta(0),
) -> str:
    prefix = f"Due {due:%H:%M}. "
    if late > GAP_LATE_NOTICE:
        minutes = int(late.total_seconds() // 60)
        delay = f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"
        prefix = f"Due {due:%H:%M}; ran {delay} late (caught up). "
    normal = result.get("normal_contract")
    if result["status"] == "no_normal_setup":
        return prefix + "There was no normal setup to compare with the 09:15–09:30 window."
    label = _history_contract_label(normal, side)
    low = result["option_window"]["low"]
    floor = result["entry_floor"]
    planned = result["normal_entry"]
    if result["status"] == "not_triggered":
        return (
            prefix + f"{label}: 15-minute low {low:g} stayed at or above the floored entry "
            f"{floor} (planned {planned:g}); the normal setup stays active."
        )
    broke = f"{label}: 15-minute low {low:g} broke the floored entry {floor} (planned {planned:g}). "
    recommendation = result.get("recommendation")
    if recommendation is None:
        return prefix + broke + "No 15-minute quote met the premium and OI rules, so this side is disabled."
    levels = recommendation["levels"]
    return prefix + broke + (
        f"Regenerated {_history_contract_label(recommendation, side)}: entry {levels['entry']:.2f}, "
        f"target {levels['target']:.2f}, stop loss {levels['stop_loss']:.2f}."
    )


@_strategy_job(STRATEGY_ID)
def _refresh_gap_scenarios(
    path: Path = DB_PATH,
    now: datetime | None = None,
    session_day: date | None = None,
) -> None:
    """Evaluates one session's first-15-minute gap check; `session_day` defaults to today.

    A past `session_day` is a catch-up for a day the app was off or offline, so it is
    evaluated from that day's full candles instead of waiting for the configured time.
    """
    current = (now or datetime.now(IST)).astimezone(IST)
    session_day = session_day or current.date()
    is_today = session_day == current.date()
    with connect_db(path) as db:
        gap_check_time = datetime_time.fromisoformat(
            _read_strategy_settings(db)["gap_regeneration_time"]
        )
    if (is_today and current.time() < gap_check_time) or not GAP_SCENARIO_LOCK.acquire(
        blocking=False
    ):
        return
    # Today's candles are read up to now; a past day is read through its market close.
    data_end = current if is_today else datetime.combine(
        session_day, datetime_time(15, 30), tzinfo=IST
    )
    due_at = datetime.combine(session_day, gap_check_time, tzinfo=IST)
    try:
        session_date = session_day.isoformat()
        with connect_db(path) as db:
            session = db.execute(
                """
                SELECT status, expiries_json FROM trade_sessions
                WHERE session_date = ?
                """,
                (session_date,),
            ).fetchone()
            if session is None or session["status"] != "complete":
                return
            _ensure_gap_scenario_rows(db, session_date, current)
            existing = _read_gap_scenarios(db, session_date)
            if len(existing) == 2 and all(
                item["status"] in GAP_SCENARIO_FINAL_STATUSES
                for item in existing.values()
            ):
                return
            recent_failure = max(
                (
                    datetime.fromisoformat(item["updated_at"]).astimezone(IST)
                    for item in existing.values()
                    if item["status"] == "failed"
                ),
                default=None,
            )
            retry_seconds = (
                GAP_SCENARIO_RETRY_SECONDS if is_today else GAP_PAST_RETRY_SECONDS
            )
            if recent_failure and (
                current - recent_failure
            ).total_seconds() < retry_seconds:
                return
            credentials = _ensure_dhan_credentials(db, current)
            if credentials is None:
                raise RequestError("Authorize Dhan to evaluate the first-15-minute gap scenario.")
            settings = _read_settings(db)
            dashboard = _build_dashboard(db, session_day)
            normal_recommendations = dashboard["recommendations"]
            expiries = json.loads(session["expiries_json"])
            if not expiries:
                expiries = dashboard["expiries"]
        if not expiries:
            raise RequestError("The saved session has no option expiries for gap regeneration.")

        api = DhanApi(credentials)
        _load_profile(api)
        index_bars = _dhan_intraday_bars(
            api,
            str(settings["underlying_security_id"]),
            session_day,
            session_day,
            exchange_segment="IDX_I",
            instrument="INDEX",
            end_time=data_end,
        ).get(session_day, [])
        nifty_window = _first_15m_extremes(index_bars)
        if nifty_window is None:
            raise DhanApiError(
                f"Dhan returned no NIFTY candles for 09:15-09:30 on {session_date}."
            )
        if not _gap_window_is_complete(index_bars):
            raise DhanApiError(
                f"The NIFTY 09:15-09:30 candle window is incomplete for {session_date}."
            )
        buffer = settings["buffer_pct"] / 100
        reference = {
            "nifty_high_15m": nifty_window["high"],
            "nifty_low_15m": nifty_window["low"],
            "put_base": _strike_step_round(
                nifty_window["high"] * (1 + buffer),
                settings["strike_step"],
                "up",
            ),
            "call_base": _strike_step_round(
                nifty_window["low"] * (1 - buffer),
                settings["strike_step"],
                "down",
            ),
        }

        option_windows: dict[str, dict[str, Any] | None] = {
            key[2]: window
            for key, window in GAP_OPTION_WINDOWS.items()
            if key[:2] == (str(path), session_date)
        }

        def fetch_option_window(security_id: str) -> dict[str, Any] | None:
            option_bars = _dhan_intraday_option_bars(
                api,
                security_id,
                session_day,
                session_day,
                end_time=data_end,
            ).get(session_day, [])
            window = _first_15m_extremes(option_bars)
            if window is not None and _gap_window_is_complete(option_bars):
                GAP_OPTION_WINDOWS[(str(path), session_date, security_id)] = window
            return window

        trigger_results: dict[str, dict[str, Any]] = {}
        triggered_sides: list[str] = []
        for option_type in ("PUT", "CALL"):
            recommendation = normal_recommendations[option_type]
            if recommendation is None:
                trigger_results[option_type] = {
                    "status": "no_normal_setup",
                    "reference": reference,
                    "recommendation": None,
                    "message": "There is no normal setup to compare with the 15-minute window.",
                }
                continue
            raw_security_id = recommendation.get("security_id")
            if not raw_security_id:
                raise RequestError(
                    f"The normal {option_type} setup has no Dhan contract ID for gap checking."
                )
            security_id = str(raw_security_id)
            if security_id not in option_windows:
                option_windows[security_id] = fetch_option_window(security_id)
            option_window = option_windows[str(security_id)]
            if option_window is None:
                raise DhanApiError(
                    f"Dhan returned no 09:15-09:30 candles for the normal {option_type} contract."
                )
            entry_floor, triggered = _gap_trigger(
                recommendation["levels"]["entry"], option_window["low"]
            )
            trigger_results[option_type] = {
                "status": "pending" if triggered else "not_triggered",
                "triggered": triggered,
                "normal_entry": recommendation["levels"]["entry"],
                "entry_floor": entry_floor,
                "normal_contract": {
                    "expiry": recommendation["expiry"],
                    "strike": recommendation["strike"],
                    "security_id": security_id,
                },
                "option_window": option_window,
                "reference": reference,
                "recommendation": None,
                "message": (
                    "The 15-minute low is below the floored normal entry; regenerating this side."
                    if triggered
                    else "The 15-minute low did not break the floored normal entry; normal setup remains active."
                ),
            }
            if triggered:
                triggered_sides.append(option_type)

        gap_strikes: dict[str, list[dict[str, Any]]] = {}
        gap_quotes: dict[str, list[dict[str, Any]]] = {
            side: [] for side in triggered_sides
        }
        gap_recommendations: dict[str, dict[str, Any] | None] = {}
        if triggered_sides:
            gap_strikes = {
                side: [
                    {
                        "strike": (
                            reference["put_base"]
                            if side == "PUT" else reference["call_base"]
                        )
                        + (-1 if side == "PUT" else 1)
                        * settings["strike_step"] * offset,
                        "target_premium": (
                            (
                                reference["put_base"]
                                if side == "PUT" else reference["call_base"]
                            )
                            + (-1 if side == "PUT" else 1)
                            * settings["strike_step"] * offset
                        ) * settings["premium_pct"] / 100,
                    }
                    for offset in range(10)
                ]
                for side in triggered_sides
            }
            latest_chain_request = 0.0
            last_contract_request = 0.0
            for expiry in expiries:
                since_request = time.monotonic() - latest_chain_request
                if latest_chain_request and since_request < 3.05:
                    time.sleep(3.05 - since_request)
                chain = _option_chain(
                    api, int(settings["underlying_security_id"]),
                    date.fromisoformat(expiry),
                )
                latest_chain_request = time.monotonic()
                for side in triggered_sides:
                    side_key = "pe" if side == "PUT" else "ce"
                    for strike_row in gap_strikes[side]:
                        strike = strike_row["strike"]
                        strike_data = next(
                            (
                                value for key, value in chain.items()
                                if math.isclose(float(key), strike, abs_tol=0.001)
                            ),
                            None,
                        )
                        option = (
                            strike_data.get(side_key)
                            if isinstance(strike_data, dict) else None
                        )
                        if not isinstance(option, dict) or not option.get("security_id"):
                            gap_quotes[side].append({
                                "expiry": expiry,
                                "option_type": side,
                                "strike": strike,
                                "target_premium": strike_row["target_premium"],
                                "last_price": None,
                                "open_interest": None,
                                "security_id": None,
                                "high_15m": None,
                                "low_15m": None,
                            })
                            continue
                        try:
                            last_price = float(option.get("last_price") or 0)
                            oi_value = float(option.get("oi") or 0)
                        except (TypeError, ValueError) as exc:
                            raise DhanApiError(
                                "Dhan returned an invalid gap-scenario premium or OI."
                            ) from exc
                        if (
                            not math.isfinite(last_price) or last_price < 0
                            or not math.isfinite(oi_value)
                            or not oi_value.is_integer() or oi_value < 0
                        ):
                            raise DhanApiError(
                                "Dhan returned an invalid gap-scenario premium or OI."
                            )
                        security_id = str(option["security_id"])
                        window = option_windows.get(security_id)
                        if oi_value >= settings["min_open_interest"] and window is None:
                            since_contract_request = (
                                time.monotonic() - last_contract_request
                            )
                            if last_contract_request and since_contract_request < 0.21:
                                time.sleep(0.21 - since_contract_request)
                            option_windows[security_id] = window = fetch_option_window(
                                security_id
                            )
                            last_contract_request = time.monotonic()
                        gap_quotes[side].append({
                            "expiry": expiry,
                            "option_type": side,
                            "strike": strike,
                            "target_premium": strike_row["target_premium"],
                            "last_price": last_price,
                            "open_interest": int(oi_value),
                            "security_id": security_id,
                            "high_15m": window["high"] if window else None,
                            "low_15m": window["low"] if window else None,
                        })
            for side in triggered_sides:
                recommendation, _ = _calculate_gap_setup(
                    side, reference, expiries, gap_quotes[side], settings
                )
                if recommendation is not None:
                    _complete_gap_tsl(path, api, session_day, recommendation, settings)
                gap_recommendations[side] = recommendation
                trigger_results[side]["status"] = (
                    "triggered" if recommendation is not None else "unavailable"
                )
                trigger_results[side]["recommendation"] = recommendation
                trigger_results[side]["strikes"] = gap_strikes[side]
                trigger_results[side]["quotes"] = gap_quotes[side]
                if recommendation is None:
                    trigger_results[side]["message"] = (
                        "The trigger fired, but no 15-minute option quote met the premium and OI rules. "
                        "This side is disabled for trading and tests."
                    )

        updated_sides: list[str] = []
        with connect_db(path) as db:
            for side, result in trigger_results.items():
                # A side already decided is final; only pending or failed sides are written.
                cursor = db.execute(
                    """
                    UPDATE session_gap_scenarios
                    SET status = ?, result_json = ?, error_message = '', updated_at = ?
                    WHERE session_date = ? AND option_type = ?
                      AND status IN ('pending', 'failed')
                    """,
                    (
                        result["status"],
                        json.dumps(result, separators=(",", ":")),
                        current.isoformat(timespec="seconds"),
                        session_date,
                        side,
                    ),
                )
                if cursor.rowcount:
                    updated_sides.append(side)
        for side in updated_sides:
            result = trigger_results[side]
            _record_automation_event(
                path, "gap", "gap_check", result["status"],
                _gap_event_message(side, result, gap_check_time, late=current - due_at),
                session_date=session_date, option_type=side, now=current,
            )
    except Exception as exc:
        message = str(exc)
        _record_automation_event(
            path, "gap", "gap_check", "failed",
            f"Due {gap_check_time:%H:%M}. Will retry automatically: {message}"[:400],
            session_date=session_day.isoformat(), now=current,
        )
        try:
            with connect_db(path) as db:
                _ensure_gap_scenario_rows(db, session_day.isoformat(), current)
                db.execute(
                    """
                    UPDATE session_gap_scenarios
                    SET status = 'failed', error_message = ?, updated_at = ?
                    WHERE session_date = ? AND status IN ('pending', 'failed')
                    """,
                    (
                        message[:500],
                        current.isoformat(timespec="seconds"),
                        session_day.isoformat(),
                    ),
                )
        except sqlite3.Error as database_error:
            _console_log(f"Could not persist gap-scenario error: {database_error}")
        _console_log(f"Gap-scenario generation failed for {session_day}: {message}")
    finally:
        GAP_SCENARIO_LOCK.release()


@_strategy_job(STRATEGY_ID)
def _refresh_missed_gap_scenarios(
    path: Path = DB_PATH, now: datetime | None = None
) -> None:
    """Catches up recent past sessions whose gap check never finished (app off or offline)."""
    current = (now or datetime.now(IST)).astimezone(IST)
    with connect_db(path) as db:
        missed = [
            row["session_date"]
            for row in db.execute(
                """
                SELECT DISTINCT g.session_date FROM session_gap_scenarios g
                JOIN trade_sessions t
                  ON t.session_date = g.session_date AND t.status = 'complete'
                WHERE g.session_date < ? AND g.session_date >= ?
                  AND g.status IN ('pending', 'failed')
                ORDER BY g.session_date
                """,
                (
                    current.date().isoformat(),
                    (current.date() - timedelta(days=GAP_CATCH_UP_DAYS)).isoformat(),
                ),
            )
        ]
    for session_date in missed:
        _refresh_gap_scenarios(path, current, date.fromisoformat(session_date))


def _replay_backtest_gap_scenarios(
    path: Path,
    api: DhanApi,
    start: date,
    end: date,
) -> None:
    if not GAP_SCENARIO_LOCK.acquire(blocking=False):
        raise RequestError("A gap-scenario check is already running. Retry the backtest shortly.")
    try:
        with connect_db(path) as db:
            session_dates = [
                row["session_date"]
                for row in db.execute(
                    """
                    SELECT session_date FROM trade_sessions
                    WHERE status = 'complete' AND session_date BETWEEN ? AND ?
                    ORDER BY session_date
                    """,
                    (start.isoformat(), end.isoformat()),
                )
            ]
            settings = _read_settings(db)

        last_candle_request = 0.0

        def fetch_window(
            security_id: str,
            session_day: date,
            *,
            exchange_segment: str,
            instrument: str,
        ) -> list[dict[str, Any]]:
            nonlocal last_candle_request
            since_request = time.monotonic() - last_candle_request
            if last_candle_request and since_request < 0.21:
                time.sleep(0.21 - since_request)
            candles = _dhan_intraday_bars(
                api,
                security_id,
                session_day,
                session_day,
                exchange_segment=exchange_segment,
                instrument=instrument,
                end_time=datetime.combine(
                    session_day, datetime_time(9, 30), tzinfo=IST
                ),
            ).get(session_day, [])
            last_candle_request = time.monotonic()
            return candles

        for session_date in session_dates:
            session_day = date.fromisoformat(session_date)
            with connect_db(path) as db:
                _ensure_gap_scenario_rows(
                    db, session_date, datetime.now(IST)
                )
                existing = _read_gap_scenarios(db, session_date)
                if len(existing) == 2 and all(
                    item["status"] in GAP_SCENARIO_FINAL_STATUSES
                    for item in existing.values()
                ):
                    continue
                session = db.execute(
                    """
                    SELECT expiries_json FROM trade_sessions
                    WHERE session_date = ? AND status = 'complete'
                    """,
                    (session_date,),
                ).fetchone()
                dashboard = _build_dashboard(db, session_day)
                quote_rows = [
                    dict(row)
                    for row in db.execute(
                        """
                        SELECT expiry, option_type, strike, security_id,
                               open_interest, last_price, high_2d
                        FROM session_option_quotes
                        WHERE session_date = ?
                        """,
                        (session_date,),
                    )
                ]
            if session is None:
                continue
            expiries = json.loads(session["expiries_json"]) or dashboard["expiries"]
            if not expiries:
                raise RequestError(
                    f"The saved session for {session_date} has no option expiries for gap replay."
                )

            index_bars = fetch_window(
                str(settings["underlying_security_id"]),
                session_day,
                exchange_segment="IDX_I",
                instrument="INDEX",
            )
            nifty_window = _first_15m_extremes(index_bars)
            if nifty_window is None or not _gap_window_is_complete(index_bars):
                raise DhanApiError(
                    f"The historical NIFTY 09:15-09:30 candles are missing or incomplete for {session_date}."
                )
            buffer = settings["buffer_pct"] / 100
            reference = {
                "nifty_high_15m": nifty_window["high"],
                "nifty_low_15m": nifty_window["low"],
                "put_base": _strike_step_round(
                    nifty_window["high"] * (1 + buffer),
                    settings["strike_step"],
                    "up",
                ),
                "call_base": _strike_step_round(
                    nifty_window["low"] * (1 - buffer),
                    settings["strike_step"],
                    "down",
                ),
            }

            option_windows: dict[str, dict[str, Any] | None] = {}
            results: dict[str, dict[str, Any]] = {}
            for side in ("PUT", "CALL"):
                normal = dashboard["recommendations"][side]
                if normal is None:
                    results[side] = {
                        "status": "no_normal_setup",
                        "reference": reference,
                        "recommendation": None,
                        "message": "There is no normal setup to compare with the 15-minute window.",
                    }
                    continue
                security_id = str(normal.get("security_id") or "")
                if not security_id:
                    raise RequestError(
                        f"The normal {side} setup for {session_date} has no saved Dhan contract ID."
                    )
                if security_id not in option_windows:
                    option_bars = fetch_window(
                        security_id,
                        session_day,
                        exchange_segment="NSE_FNO",
                        instrument="OPTIDX",
                    )
                    option_windows[security_id] = _first_15m_extremes(option_bars)
                option_window = option_windows[security_id]
                if option_window is None:
                    raise DhanApiError(
                        f"The historical 09:15-09:30 candles are missing for the normal {side} contract on {session_date}."
                    )
                entry_floor, triggered = _gap_trigger(
                    normal["levels"]["entry"], option_window["low"]
                )
                results[side] = {
                    "status": "pending" if triggered else "not_triggered",
                    "triggered": triggered,
                    "normal_entry": normal["levels"]["entry"],
                    "entry_floor": entry_floor,
                    "normal_contract": {
                        "expiry": normal["expiry"],
                        "strike": normal["strike"],
                        "security_id": security_id,
                    },
                    "option_window": option_window,
                    "reference": reference,
                    "recommendation": None,
                    "message": (
                        "The 15-minute low is below the floored normal entry; regenerating this side."
                        if triggered
                        else "The 15-minute low did not break the floored normal entry; normal setup remains active."
                    ),
                }
                if not triggered:
                    continue

                base = reference["put_base"] if side == "PUT" else reference["call_base"]
                direction = -1 if side == "PUT" else 1
                strikes = [
                    base + direction * settings["strike_step"] * offset
                    for offset in range(10)
                ]
                available_quotes = [
                    quote for quote in quote_rows
                    if quote["option_type"] == side
                    and any(
                        math.isclose(float(quote["strike"]), strike, abs_tol=0.001)
                        for strike in strikes
                    )
                ]
                candidate_quotes: list[dict[str, Any]] = []
                selected: dict[str, Any] | None = None
                for expiry in expiries:
                    expiry_quotes: list[dict[str, Any]] = []
                    for strike in strikes:
                        quote = next(
                            (
                                item for item in available_quotes
                                if item["expiry"] == expiry
                                and math.isclose(
                                    float(item["strike"]), strike, abs_tol=0.001
                                )
                            ),
                            None,
                        )
                        if quote is None:
                            continue
                        high_15m = low_15m = None
                        if (
                            quote["security_id"]
                            and quote["open_interest"] is not None
                            and quote["open_interest"] >= settings["min_open_interest"]
                        ):
                            candidate_id = str(quote["security_id"])
                            if candidate_id not in option_windows:
                                candidate_bars = fetch_window(
                                    candidate_id,
                                    session_day,
                                    exchange_segment="NSE_FNO",
                                    instrument="OPTIDX",
                                )
                                option_windows[candidate_id] = _first_15m_extremes(
                                    candidate_bars
                                )
                            candidate_window = option_windows[candidate_id]
                            if candidate_window is not None:
                                high_15m = candidate_window["high"]
                                low_15m = candidate_window["low"]
                        expiry_quotes.append(
                            {
                                **quote,
                                "option_type": side,
                                "high_15m": high_15m,
                                "low_15m": low_15m,
                            }
                        )
                    candidate_quotes.extend(expiry_quotes)
                    selected, _ = _calculate_gap_setup(
                        side, reference, [expiry], expiry_quotes, settings
                    )
                    if selected is not None:
                        _complete_gap_tsl(path, api, session_day, selected, settings)
                        break
                results[side]["status"] = (
                    "triggered" if selected is not None else "unavailable"
                )
                results[side]["recommendation"] = selected
                results[side]["strikes"] = [
                    {
                        "strike": strike,
                        "target_premium": (
                            strike * settings["premium_pct"] / 100
                        ),
                    }
                    for strike in strikes
                ]
                results[side]["quotes"] = candidate_quotes
                if selected is None:
                    results[side]["message"] = (
                        "The trigger fired, but no saved chain contract had qualifying "
                        "15-minute premium and OI data. This side is disabled for trading and tests."
                    )

            with connect_db(path) as db:
                for side, result in results.items():
                    db.execute(
                        """
                        UPDATE session_gap_scenarios
                        SET status = ?, result_json = ?, error_message = '', updated_at = ?
                        WHERE session_date = ? AND option_type = ?
                        """,
                        (
                            result["status"],
                            json.dumps(result, separators=(",", ":")),
                            datetime.now(IST).isoformat(timespec="seconds"),
                            session_date,
                            side,
                        ),
                    )
    except (DhanApiError, RequestError, sqlite3.Error, OSError, ValueError) as exc:
        message = str(exc)
        try:
            with connect_db(path) as db:
                db.execute(
                    """
                    UPDATE session_gap_scenarios
                    SET status = 'failed', error_message = ?, updated_at = ?
                    WHERE session_date BETWEEN ? AND ?
                      AND status IN ('pending', 'failed')
                    """,
                    (
                        message[:500],
                        datetime.now(IST).isoformat(timespec="seconds"),
                        start.isoformat(),
                        end.isoformat(),
                    ),
                )
        except sqlite3.Error as database_error:
            _console_log(f"Could not persist historical gap-scenario error: {database_error}")
        raise
    finally:
        GAP_SCENARIO_LOCK.release()


def _ensure_gap_scenario_rows(
    db: sqlite3.Connection, session_date: str, now: datetime
) -> None:
    db.executemany(
        """
        INSERT OR IGNORE INTO session_gap_scenarios
            (session_date, option_type, status, result_json, error_message, updated_at)
        VALUES (?, ?, 'pending', '{}', '', ?)
        """,
        [
            (session_date, option_type, now.isoformat(timespec="seconds"))
            for option_type in ("PUT", "CALL")
        ],
    )


def _read_gap_scenarios(
    db: sqlite3.Connection, session_date: str
) -> dict[str, dict[str, Any]]:
    scenarios: dict[str, dict[str, Any]] = {}
    for row in db.execute(
        """
        SELECT option_type, status, result_json, error_message, updated_at
        FROM session_gap_scenarios WHERE session_date = ?
        """,
        (session_date,),
    ):
        try:
            result = json.loads(row["result_json"])
        except json.JSONDecodeError as exc:
            raise RequestError(
                f"Stored {row['option_type']} gap scenario for {session_date} is invalid."
            ) from exc
        if not isinstance(result, dict):
            raise RequestError(
                f"Stored {row['option_type']} gap scenario for {session_date} is invalid."
            )
        scenarios[row["option_type"]] = {
            **result,
            "status": row["status"],
            "error_message": row["error_message"],
            "updated_at": row["updated_at"],
        }
    return scenarios


def _gap_check_status(db: sqlite3.Connection, session_date: str) -> str:
    statuses = [
        row["status"]
        for row in db.execute(
            "SELECT status FROM session_gap_scenarios WHERE session_date = ?",
            (session_date,),
        )
    ]
    if "failed" in statuses:
        return "failed"
    if len(statuses) == 2 and all(
        status in GAP_SCENARIO_FINAL_STATUSES for status in statuses
    ):
        return "ready"
    return "waiting"


def _execution_recommendation(
    dashboard: dict[str, Any],
    option_type: str,
    *,
    require_gap_check: bool = False,
) -> dict[str, Any] | None:
    normal = dashboard["recommendations"][option_type]
    scenario = dashboard.get("gap_scenarios", {}).get(option_type)
    status = scenario.get("status") if scenario else None
    if status == "triggered":
        return scenario.get("recommendation")
    if status == "not_triggered":
        return normal
    if status in {"unavailable", "no_normal_setup"}:
        return None
    if require_gap_check or status in {"pending", "failed"}:
        return None
    return normal


def _is_gap_generated(dashboard: dict[str, Any], option_type: str) -> bool:
    scenario = dashboard.get("gap_scenarios", {}).get(option_type)
    return bool(scenario) and scenario.get("status") == "triggered"


def _record_entry_start(
    record: dict[str, Any], entry_start: datetime_time
) -> datetime_time:
    # A regenerated setup is derived from the 09:15-09:30 candles, so it cannot fill earlier.
    if record.get("gap_generated"):
        return max(entry_start, GAP_WINDOW_END)
    return entry_start


def _dhan_instrument_lot_sizes(
    security_ids: set[str], *, allow_missing: bool = False
) -> dict[str, int]:
    request = urllib.request.Request(
        DHAN_INSTRUMENT_MASTER_URL,
        headers={"Accept": "text/csv", "User-Agent": "KryllixTrade/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            content = response.read(MAX_INSTRUMENT_MASTER_BYTES + 1)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise DhanApiError("Could not retrieve Dhan's instrument master for lot sizes.") from exc
    if len(content) > MAX_INSTRUMENT_MASTER_BYTES:
        raise DhanApiError("Dhan's instrument master exceeded the supported file size.")
    try:
        rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        lot_sizes: dict[str, int] = {}
        for row in rows:
            security_id = row.get("SEM_SMST_SECURITY_ID", "")
            if security_id not in security_ids:
                continue
            try:
                lot = float(row.get("SEM_LOT_UNITS", ""))
            except (TypeError, ValueError):
                continue
            if math.isfinite(lot) and lot > 0 and lot.is_integer():
                lot_sizes[security_id] = int(lot)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise DhanApiError("Dhan's instrument master could not be parsed.") from exc
    if not allow_missing and security_ids - lot_sizes.keys():
        raise DhanApiError(_MISSING_LOT_SIZE_MESSAGE)
    return lot_sizes


_MISSING_LOT_SIZE_MESSAGE = (
    "Dhan's instrument master is missing lot sizes for saved option contracts. "
    "No one-lot P&L was estimated."
)


def _resolve_contract_lot_sizes(
    path: Path, contracts: list[dict[str, Any]]
) -> dict[str, int]:
    """Returns each contract's Dhan lot size, keyed by security ID.

    Dhan's instrument master lists only live contracts, so an expired contract disappears
    from it. Lot sizes already recorded for that exact contract (security ID, expiry, strike
    and side) are reused; each master lookup is saved so later runs do not depend on it.
    """
    wanted = {
        (str(item["security_id"]), str(item["expiry"]), float(item["strike"]), item["option_type"])
        for item in contracts
    }
    resolved: dict[str, int] = {}
    with connect_db(path) as db:
        for security_id, expiry, strike, option_type in wanted:
            for table in ("contract_lot_sizes", "market_entries"):
                row = db.execute(
                    f"SELECT lot_size FROM {table} "
                    "WHERE security_id = ? AND expiry = ? AND strike = ? AND option_type = ? "
                    "AND lot_size > 0 LIMIT 1",
                    (security_id, expiry, strike, option_type),
                ).fetchone()
                if row is not None:
                    resolved[security_id] = int(row["lot_size"])
                    break
    missing = {security_id for security_id, *_ in wanted} - resolved.keys()
    if not missing:
        return resolved
    from_master = _dhan_instrument_lot_sizes(missing, allow_missing=True)
    stamp = datetime.now(IST).isoformat(timespec="seconds")

    def remember(item: dict[str, Any], lot_size: int, source: str) -> None:
        db.execute(
            """
            INSERT OR REPLACE INTO contract_lot_sizes
                (session_date, option_type, expiry, strike, security_id,
                 lot_size, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["session_date"], item["option_type"], item["expiry"],
                float(item["strike"]), str(item["security_id"]), lot_size, source, stamp,
            ),
        )

    with connect_db(path) as db:
        for item in contracts:
            security_id = str(item["security_id"])
            if security_id in from_master:
                resolved[security_id] = from_master[security_id]
                remember(item, from_master[security_id], "master")
        # An expired contract that was never entered has no record of its own. The lot size
        # is set per underlying and expiry, so every contract of this NIFTY-only strategy
        # that shares the expiry has the same one; use it only when all known values agree.
        for item in contracts:
            security_id = str(item["security_id"])
            if security_id in resolved:
                continue
            known = {
                int(row["lot_size"])
                for row in db.execute(
                    """
                    SELECT lot_size FROM contract_lot_sizes WHERE expiry = ?
                    UNION SELECT lot_size FROM market_entries WHERE expiry = ?
                    """,
                    (str(item["expiry"]), str(item["expiry"])),
                )
            }
            if len(known) == 1:
                resolved[security_id] = known.pop()
                remember(item, resolved[security_id], "saved")
    if missing - resolved.keys():
        raise DhanApiError(_MISSING_LOT_SIZE_MESSAGE)
    return resolved


def _record_session_lot_sizes(path: Path, session_date: str) -> None:
    """Saves lot sizes while the session's contracts are still listed by Dhan.

    Best effort: a failure here must never block saving a session, because the lot size
    can still be resolved later from other records of the same expiry.
    """
    try:
        with connect_db(path) as db:
            contracts = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT session_date, option_type, expiry, strike, security_id
                    FROM session_option_quotes WHERE session_date = ?
                    """,
                    (session_date,),
                )
            ]
        if contracts:
            _resolve_contract_lot_sizes(path, contracts)
    except (DhanApiError, sqlite3.Error) as exc:
        print(f"Could not save contract lot sizes for {session_date}: {exc}")


def _entry_record(
    sequence: int, entry_time: str, entry_price: float, lot_size: int
) -> dict[str, Any]:
    return {
        "sequence": sequence,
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


def _close_entry(
    record: dict[str, Any], exit_time: str, exit_price: float, reason: str
) -> None:
    points = record["entry_price"] - exit_price
    record.update(
        status="closed",
        exit_time=exit_time,
        exit_price=exit_price,
        exit_reason=reason,
        pnl_points=points,
        pnl=points * record["lot_size"],
    )


def _stop_loss_paused(candle_time: str) -> bool:
    """Stop losses are never executed on the 09:15-09:30 candles; targets always are."""
    return GAP_WINDOW_START <= datetime.fromisoformat(candle_time).time() < GAP_WINDOW_END


def _simulate_short_option_intraday(
    candles: list[dict[str, Any]],
    *,
    entry: float,
    target: float,
    stop: float,
    lot_size: int,
    mark_price: float | None = None,
    session_over: bool = True,
    close_reason: str = "Session close",
    entry_start: datetime_time | None = None,
) -> dict[str, Any]:
    """Replay one sold-option contract over a day of 1-minute candles.

    Fills happen at the planned levels from the strategy workbook (entry, target,
    stop loss) with no slippage, so a gap through a level still books that level.
    The sell order rests at `entry` but is only active from `entry_start` (IST); candles
    before that time can never trigger an entry. An entry requires the candle range to
    cross the level, or a gap from below the level to an open above it. Each position
    closes on its own target or stop loss (stop first when a candle could have hit
    both). After an exit, price must trade back below `entry` before the next entry
    can trigger, so each re-entry is a genuine new cross.
    """
    entries: list[dict[str, Any]] = []
    position: dict[str, Any] | None = None
    armed = True
    previous_candle: dict[str, Any] | None = None
    for candle in candles:
        prior_candle = previous_candle
        previous_candle = candle
        can_target = True
        if position is None:
            if (
                entry_start is not None
                and datetime.fromisoformat(candle["time"]).time() < entry_start
            ):
                continue
            if not armed:
                if candle["low"] < entry:
                    armed = True
                continue
            crossed_entry = candle["low"] <= entry <= candle["high"]
            gapped_above_entry = (
                prior_candle is not None
                and prior_candle["close"] < entry
                and candle["open"] >= entry
            )
            if not crossed_entry and not gapped_above_entry:
                continue
            position = _entry_record(len(entries) + 1, candle["time"], entry, lot_size)
            entries.append(position)
            # A candle opening below the entry level crossed it mid-candle, so a
            # target in that same candle cannot be ordered after the entry.
            can_target = candle["open"] >= entry
        if candle["high"] >= stop and not _stop_loss_paused(candle["time"]):
            _close_entry(position, candle["time"], stop, "Stop loss")
        elif candle["low"] <= target and can_target:
            _close_entry(position, candle["time"], target, "Target")
        else:
            continue
        position = None
        armed = False

    last_candle = candles[-1] if candles else None
    last_price = mark_price if mark_price is not None else (
        last_candle["close"] if last_candle else None
    )
    if position is not None:
        if session_over and last_candle is not None:
            _close_entry(position, last_candle["time"], last_candle["close"], close_reason)
        elif last_price is not None:
            position["pnl_points"] = position["entry_price"] - last_price
            position["pnl"] = position["pnl_points"] * lot_size

    pnl_points = sum(item["pnl_points"] for item in entries)
    pnl = sum(item["pnl"] for item in entries)
    first = entries[0] if entries else None
    last_closed = next((item for item in reversed(entries) if item["status"] == "closed"), None)
    if position is not None and position["status"] == "open":
        status = "open"
    elif not entries:
        status = "not_entered" if session_over else "waiting"
    else:
        status = "closed" if session_over else "waiting"
    return {
        "status": status,
        "entries": entries,
        "entry_count": len(entries),
        "entry_price": first["entry_price"] if first else None,
        "entry_time": first["entry_time"] if first else None,
        "exit_price": last_closed["exit_price"] if last_closed and status != "open" else None,
        "exit_time": last_closed["exit_time"] if last_closed and status != "open" else None,
        "exit_reason": (
            last_closed["exit_reason"] if last_closed and status != "open"
            else "Entry not reached" if status == "not_entered" else ""
        ),
        "last_price": last_price,
        "pnl_points": pnl_points,
        "pnl": pnl,
    }


def _prepare_backtest_records(
    db: sqlite3.Connection, start: date, end: date
) -> list[dict[str, Any]]:
    dates = [
        row["session_date"]
        for row in db.execute(
            """
            SELECT session_date FROM trade_sessions
            WHERE status = 'complete' AND session_date BETWEEN ? AND ?
              AND session_date <= ?
            ORDER BY session_date
            """,
            (
                start.isoformat(),
                end.isoformat(),
                _backtest_through_date().isoformat(),
            ),
        )
    ]
    records: list[dict[str, Any]] = []
    for session_date in dates:
        dashboard = _build_dashboard(db, date.fromisoformat(session_date))
        for option_type in ("PUT", "CALL"):
            scenario_status = dashboard["gap_scenarios"][option_type]["status"]
            recommendation = (
                dashboard["recommendations"][option_type]
                if scenario_status in {"pending", "failed", "not_recorded"}
                else dashboard["active_recommendations"][option_type]
            )
            if recommendation is not None:
                security_id = recommendation.get("security_id")
                if not isinstance(security_id, str) or not security_id:
                    raise RequestError(
                        f"Saved {option_type} contract for {session_date} has no Dhan security ID."
                    )
                levels = recommendation["levels"]
                records.append(
                    {
                        "session_date": session_date,
                        "option_type": option_type,
                        "expiry": recommendation["expiry"],
                        "strike": recommendation["strike"],
                        "security_id": security_id,
                        "entry": levels["entry"],
                        "target": levels["target"],
                        "stop": levels["stop_loss"],
                        "main_stop": levels["main_stop"],
                        "trailing_stop": levels["trailing_stop"],
                        "gap_generated": scenario_status == "triggered",
                    }
                )
    return records


def _summarize_backtest(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Totals are built from every individual entry, not from one result per contract."""
    entries = [
        {**entry, "session_date": trade["session_date"], "option_type": trade["option_type"]}
        for trade in trades
        for entry in trade.get("entries", [])
    ]
    by_date: dict[str, float] = {}
    for entry in entries:
        by_date[entry["session_date"]] = by_date.get(entry["session_date"], 0.0) + entry["pnl"]
    equity = 0.0
    peak = 0.0
    max_drawdown = 0.0
    curve = []
    for session_date, day_pnl in sorted(by_date.items()):
        equity += day_pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
        curve.append({"date": session_date, "equity": round(equity, 2), "pnl": round(day_pnl, 2)})
    winners = [entry["pnl"] for entry in entries if entry["pnl"] > 0]
    losers = [entry["pnl"] for entry in entries if entry["pnl"] < 0]
    gross_loss = abs(sum(losers))
    return {
        "summary": {
            "trades": len(trades),
            "entries": len(entries),
            "closed": len(entries),
            "wins": len(winners),
            "losses": len(losers),
            "gross_pnl": round(sum(entry["pnl"] for entry in entries), 2),
            "pnl_points": round(sum(entry["pnl_points"] for entry in entries), 2),
            "avg_win": round(sum(winners) / len(winners), 2) if winners else 0.0,
            "avg_loss": round(sum(losers) / len(losers), 2) if losers else 0.0,
            "profit_factor": round(sum(winners) / gross_loss, 2) if gross_loss else None,
            "max_drawdown": round(max_drawdown, 2),
            "missing_data": sum(trade["status"] == "missing_data" for trade in trades),
            "not_entered": sum(trade["status"] == "not_entered" for trade in trades),
            "reentries": sum(max(0, trade.get("entry_count", 0) - 1) for trade in trades),
            "lot_basis": "Dhan contract lot size; before fees and taxes",
        },
        "equity_curve": curve,
        "trades": trades,
    }


def _cached_backtest_candles(
    db: sqlite3.Connection,
    run_id: str,
    session_day: date,
    security_id: str,
) -> list[dict[str, Any]]:
    cached_run = db.execute(
        """
        SELECT candles.run_id
        FROM backtest_candles AS candles
        JOIN backtest_runs AS runs ON runs.run_id = candles.run_id
        WHERE candles.run_id != ? AND candles.session_date = ?
          AND candles.security_id = ? AND runs.status = 'complete'
        GROUP BY candles.run_id
        ORDER BY MAX(runs.updated_at) DESC
        LIMIT 1
        """,
        (run_id, session_day.isoformat(), security_id),
    ).fetchone()
    if cached_run is None:
        return []

    candles = []
    for row in db.execute(
        """
        SELECT timestamp, open, high, low, close, volume
        FROM backtest_candles
        WHERE run_id = ? AND session_date = ? AND security_id = ?
        ORDER BY timestamp
        """,
        (cached_run["run_id"], session_day.isoformat(), security_id),
    ):
        local_time = datetime.fromtimestamp(row["timestamp"], timezone.utc).astimezone(IST)
        if (
            local_time.date() != session_day
            or not datetime_time(9, 15) <= local_time.time() < datetime_time(15, 30)
        ):
            continue
        candles.append(
            {
                "timestamp": row["timestamp"],
                "time": local_time.isoformat(timespec="seconds"),
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
                "volume": row["volume"],
            }
        )
    return candles


@_strategy_job(STRATEGY_ID, path_index=1)
def _run_backtest_worker(run_id: str, path: Path, start: date, end: date) -> None:
    now = datetime.now(IST).isoformat(timespec="seconds")
    try:
        with connect_db(path) as db:
            credentials = _ensure_dhan_credentials(db)
        if credentials is None:
            raise RequestError("Authorize Dhan before backtesting saved contracts.")
        api = DhanApi(credentials)
        _load_profile(api)
        _replay_backtest_gap_scenarios(path, api, start, end)
        with connect_db(path) as db:
            records = _prepare_backtest_records(db, start, end)
            if not records:
                raise RequestError(
                    "No saved sessions with qualifying option setups exist in this date range."
                )
            entry_start = _parse_entry_start(_read_strategy_settings(db)["entry_start_time"])
            db.execute(
                "UPDATE backtest_runs SET total = ?, updated_at = ? WHERE run_id = ?",
                (
                    len({record["security_id"] for record in records}),
                    datetime.now(IST).isoformat(timespec="seconds"),
                    run_id,
                ),
            )
        security_ids = {record["security_id"] for record in records}
        lot_sizes = _resolve_contract_lot_sizes(path, records)
        records_by_security: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            records_by_security.setdefault(record["security_id"], []).append(record)
        candles_by_security: dict[str, dict[date, list[dict[str, Any]]]] = {}
        for index, security_id in enumerate(sorted(security_ids), start=1):
            if index > 1:
                time.sleep(0.21)
            contract_records = records_by_security[security_id]
            contract_dates = {
                date.fromisoformat(record["session_date"])
                for record in contract_records
            }
            contract_candles = _dhan_intraday_option_bars(
                api,
                security_id,
                min(contract_dates),
                max(contract_dates),
            )
            candles_by_security[security_id] = contract_candles
            with connect_db(path) as db:
                for session_day in contract_dates:
                    day_candles = contract_candles.get(session_day, [])
                    if not day_candles:
                        day_candles = _cached_backtest_candles(
                            db, run_id, session_day, security_id
                        )
                        if day_candles:
                            contract_candles[session_day] = day_candles
                    db.executemany(
                        """
                        INSERT OR REPLACE INTO backtest_candles
                            (run_id, session_date, security_id, timestamp, open, high,
                             low, close, volume)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                run_id,
                                session_day.isoformat(),
                                security_id,
                                candle["timestamp"],
                                candle["open"],
                                candle["high"],
                                candle["low"],
                                candle["close"],
                                candle["volume"],
                            )
                            for candle in day_candles
                        ],
                    )
                db.execute(
                    """
                    UPDATE backtest_runs SET progress = ?, total = ?, updated_at = ?
                    WHERE run_id = ?
                    """,
                    (index, len(security_ids), datetime.now(IST).isoformat(timespec="seconds"), run_id),
                )

        trades: list[dict[str, Any]] = []
        for record in records:
            session_day = date.fromisoformat(record["session_date"])
            candles = candles_by_security[record["security_id"]].get(session_day, [])
            trade = {
                **record,
                "lot_size": lot_sizes[record["security_id"]],
                "status": "missing_data",
                "entry_price": None,
                "entry_time": None,
                "exit_price": None,
                "exit_time": None,
                "last_price": None,
                "candles_count": len(candles),
                "exit_reason": "Dhan returned no intraday candles for this saved contract and session.",
                "pnl_points": None,
                "pnl": None,
            }
            if candles:
                trade.update(
                    _simulate_short_option_intraday(
                        candles,
                        entry=record["entry"],
                        target=record["target"],
                        stop=record["stop"],
                        lot_size=trade["lot_size"],
                        entry_start=_record_entry_start(record, entry_start),
                    )
                )
            trades.append(trade)

        result = _summarize_backtest(trades)
        result["summary"]["entry_start_time"] = entry_start.strftime("%H:%M")
        with connect_db(path) as db:
            db.execute(
                """
                UPDATE backtest_runs SET status = 'complete', progress = total,
                    updated_at = ?, result_json = ?, error_message = ''
                WHERE run_id = ?
                """,
                (datetime.now(IST).isoformat(timespec="seconds"), json.dumps(result), run_id),
            )
    except (DhanApiError, RequestError, sqlite3.Error, OSError, ValueError) as exc:
        with connect_db(path) as db:
            db.execute(
                """
                UPDATE backtest_runs SET status = 'failed', updated_at = ?,
                    error_message = ? WHERE run_id = ?
                """,
                (datetime.now(IST).isoformat(timespec="seconds"), str(exc)[:240], run_id),
            )


def _backtest_run_payload(db: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    row = db.execute(
        """
        SELECT run_id, status, from_date, to_date, progress, total, created_at,
               updated_at, error_message, result_json
        FROM backtest_runs WHERE run_id = ?
        """,
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    run_result = json.loads(result.pop("result_json"))
    if result["status"] == "complete":
        entry_start_value = run_result.get("summary", {}).get("entry_start_time")
        entry_start = _parse_entry_start(
            entry_start_value or _read_strategy_settings(db)["entry_start_time"]
        )
        repaired = False
        for trade in run_result.get("trades", []):
            if trade.get("status") != "missing_data" or trade.get("candles_count") != 0:
                continue
            session_day = date.fromisoformat(trade["session_date"])
            candles = _cached_backtest_candles(
                db, run_id, session_day, trade["security_id"]
            )
            if not candles:
                continue
            db.executemany(
                """
                INSERT OR REPLACE INTO backtest_candles
                    (run_id, session_date, security_id, timestamp, open, high, low,
                     close, volume)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        session_day.isoformat(),
                        trade["security_id"],
                        candle["timestamp"],
                        candle["open"],
                        candle["high"],
                        candle["low"],
                        candle["close"],
                        candle["volume"],
                    )
                    for candle in candles
                ],
            )
            trade.update(
                _simulate_short_option_intraday(
                    candles,
                    entry=trade["entry"],
                    target=trade["target"],
                    stop=trade["stop"],
                    lot_size=trade["lot_size"],
                    entry_start=_record_entry_start(trade, entry_start),
                )
            )
            trade["candles_count"] = len(candles)
            repaired = True
        if repaired:
            run_result = _summarize_backtest(run_result["trades"])
            run_result["summary"]["entry_start_time"] = entry_start.strftime("%H:%M")
            db.execute(
                "UPDATE backtest_runs SET result_json = ? WHERE run_id = ?",
                (json.dumps(run_result), run_id),
            )
    result["result"] = run_result
    return result


def _backtest_candles_payload(
    db: sqlite3.Connection,
    run_id: str,
    session_date: str,
    option_type: str,
) -> dict[str, Any]:
    run = db.execute(
        "SELECT status, result_json FROM backtest_runs WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    if run is None or run["status"] != "complete":
        raise RequestError("Completed backtest data was not found.")
    trade = next(
        (
            item
            for item in json.loads(run["result_json"]).get("trades", [])
            if item["session_date"] == session_date
            and item["option_type"] == option_type
        ),
        None,
    )
    if trade is None:
        raise RequestError("The selected backtest trade was not found.")
    if "candles_count" not in trade:
        return {"trade": trade, "candles": [], "legacy": True}
    candles = [
        {
            "timestamp": row["timestamp"],
            "time": datetime.fromtimestamp(
                row["timestamp"], timezone.utc
            ).astimezone(IST).isoformat(timespec="seconds"),
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
            "volume": row["volume"],
        }
        for row in db.execute(
            """
            SELECT timestamp, open, high, low, close, volume
            FROM backtest_candles
            WHERE run_id = ? AND session_date = ? AND security_id = ?
            ORDER BY timestamp
            """,
            (run_id, session_date, trade["security_id"]),
        )
    ]
    return {"trade": trade, "candles": candles, "legacy": False}


def _backtest_through_date(now: datetime | None = None) -> date:
    current = (now or datetime.now(IST)).astimezone(IST)
    if current.time() >= datetime_time(15, 30):
        return current.date()
    return current.date() - timedelta(days=1)


def _backtest_availability(db: sqlite3.Connection) -> dict[str, Any]:
    bounds = db.execute(
        """
        SELECT MIN(session_date) AS first_date, MAX(session_date) AS last_date,
               COUNT(*) AS sessions
        FROM trade_sessions WHERE status = 'complete' AND session_date <= ?
        """,
        (_backtest_through_date().isoformat(),),
    ).fetchone()
    latest = db.execute(
        "SELECT run_id FROM backtest_runs ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return {
        "first_date": bounds["first_date"],
        "last_date": bounds["last_date"],
        "sessions": bounds["sessions"],
        "latest_run_id": latest["run_id"] if latest else None,
    }


HOLDINGS_DEFAULT_LOOKBACK_DAYS = 30
HOLDINGS_MAX_LOOKBACK_DAYS = 180
HOLDINGS_LOCK = threading.Lock()
# Completed days never change, so their candles and the contract lot sizes are kept in memory.
HOLDINGS_CANDLES: dict[tuple[str, str, date], list[dict[str, Any]]] = {}
HOLDINGS_LOT_SIZES: dict[str, int] = {}
HOLDINGS_OUTCOMES = {
    "Target": "target", MARKET_EXIT_REASON: "target", "Stop loss": "stop_loss", "Expired": "expired",
}


def _simulate_first_entry_holding(
    days: dict[date, list[dict[str, Any]]],
    session_day: date,
    *,
    entry: float,
    target: float,
    stop: float,
    lot_size: int,
    main_stop: float | None = None,
    trailing_stop_pct: float | None = None,
    trailing_as_of: date | None = None,
    entry_start: datetime_time | None = None,
    expiry: date | None = None,
    expired: bool = False,
) -> dict[str, Any] | None:
    """Follow only the first entry of a session until it hits target or stop loss.

    The entry uses the same rules as the backtest, but a session never takes a second
    entry. A position still open at the close stays a holding and is checked against
    the following days' candles (up to the contract expiry) for its target or stop
    loss. `expired` closes a position that is still open after the expiry session.

    When a following day opens at or below the target, the holding exits at that open
    ("Market exit") instead of waiting for the target level.

    When a following day opens above the stop loss, or its 9:15-9:30 high reaches the
    stop loss, the highest price in that window plus HOLDINGS_GAP_STOP_PCT percent
    becomes the new stop loss from 9:30 onwards (and for the days after). On every day,
    a stop loss is never executed on the 9:15-9:30 candles; a target can be reached at
    any time.
    """
    first_day = _simulate_short_option_intraday(
        days.get(session_day, []),
        entry=entry,
        target=target,
        stop=stop,
        lot_size=lot_size,
        session_over=False,
        entry_start=entry_start,
    )["entries"]
    if not first_day:
        return None
    holding = dict(first_day[0])
    later_days = sorted(
        day for day in days if day > session_day and (expiry is None or day <= expiry)
    )
    active_stop = stop
    trailing_stop: float | None = None
    trailing_stop_as_of: date | None = None
    adjustments: list[dict[str, Any]] = []
    if holding["status"] == "open":
        for day in later_days:
            if trailing_stop_pct is not None:
                prior_days = sorted(
                    value for value, candles in days.items()
                    if value < day and candles
                )[-2:]
                if len(prior_days) == 2:
                    prior_high = max(
                        candle["high"]
                        for prior_day in prior_days
                        for candle in days[prior_day]
                    )
                    trailing_stop = round(
                        prior_high * (1 + trailing_stop_pct / 100), 2
                    )
                    trailing_stop_as_of = prior_days[-1]
                    active_stop = min(
                        active_stop, main_stop if main_stop is not None else stop,
                        trailing_stop,
                    )
            opening = _opening_candle(days[day])
            if opening is not None and opening["open"] <= target:
                _close_entry(holding, opening["time"], opening["open"], MARKET_EXIT_REASON)
                break
            gap_open = opening["open"] if opening is not None and opening["open"] > active_stop else None
            window_high: float | None = None
            window_done = False
            for candle in days[day]:
                if _stop_loss_paused(candle["time"]):
                    window_high = max(window_high or candle["high"], candle["high"])
                    if candle["low"] <= target:
                        _close_entry(holding, candle["time"], target, "Target")
                        break
                    continue
                if not window_done:
                    window_done = True
                    # A gap-up open, or a 09:15-09:30 high reaching the stop, re-bases it.
                    if window_high is not None and (
                        gap_open is not None or window_high >= active_stop
                    ):
                        new_stop = round(window_high * (1 + HOLDINGS_GAP_STOP_PCT / 100), 2)
                        adjustments.append({
                            "date": day.isoformat(),
                            "previous_stop": active_stop,
                            "open": opening["open"] if opening is not None else None,
                            "window_high": window_high,
                            "stop": new_stop,
                            "reason": "gap_open" if gap_open is not None else "window_high",
                        })
                        active_stop = new_stop
                if candle["high"] >= active_stop:
                    _close_entry(holding, candle["time"], active_stop, "Stop loss")
                elif candle["low"] <= target:
                    _close_entry(holding, candle["time"], target, "Target")
                else:
                    continue
                break
            if holding["status"] == "closed":
                break
    followed = [session_day, *later_days]
    last_candle = next(
        (days[day][-1] for day in reversed(followed) if days.get(day)), None
    )
    last_price = last_candle["close"] if last_candle else None
    if holding["status"] == "open" and last_candle is not None:
        if expired:
            _close_entry(holding, last_candle["time"], last_candle["close"], "Expired")
        else:
            holding["pnl_points"] = holding["entry_price"] - last_price
            holding["pnl"] = holding["pnl_points"] * lot_size
    if holding["status"] == "open" and trailing_stop_pct is not None and trailing_as_of:
        recent_days = sorted(
            value for value, candles in days.items()
            if value <= trailing_as_of and candles
        )[-2:]
        if len(recent_days) == 2:
            prior_high = max(
                candle["high"]
                for prior_day in recent_days
                for candle in days[prior_day]
            )
            trailing_stop = round(prior_high * (1 + trailing_stop_pct / 100), 2)
            trailing_stop_as_of = recent_days[-1]
            active_stop = min(
                active_stop, main_stop if main_stop is not None else stop,
                trailing_stop,
            )
    holding["outcome"] = HOLDINGS_OUTCOMES.get(holding["exit_reason"], "open")
    holding["last_price"] = last_price
    holding["active_stop"] = active_stop
    holding["trailing_stop"] = trailing_stop
    holding["trailing_stop_as_of"] = (
        trailing_stop_as_of.isoformat() if trailing_stop_as_of is not None else None
    )
    holding["stop_adjustments"] = adjustments
    return holding


def _opening_candle(candles: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The day's first candle, when it is the market open inside the 9:15-9:30 window."""
    if not candles:
        return None
    opened_at = datetime.fromisoformat(candles[0]["time"]).time()
    return candles[0] if GAP_WINDOW_START <= opened_at < GAP_WINDOW_END else None


def _holdings_session_records(
    db: sqlite3.Connection,
    start: date,
    today: date,
    path: Path,
    only_day: date | None = None,
    now: datetime | None = None,
    order_setup: str | None = None,
) -> list[dict[str, Any]]:
    """Saved setups to follow. `order_setup` ("normal" or "gap") limits Dhan order records
    to one source: the normal two-day setup, or a triggered first-15-minute regeneration."""
    current = (now or datetime.now(IST)).astimezone(IST)
    first, last = (only_day, only_day) if only_day else (start, today)
    dates = {
        row["session_date"]
        for row in db.execute(
            """
            SELECT session_date FROM trade_sessions
            WHERE status = 'complete' AND session_date BETWEEN ? AND ?
            """,
            (first.isoformat(), last.isoformat()),
        )
    }
    saved_trailing_stops = {
        (row["session_date"], row["option_type"]): row["trailing_stop"]
        for row in db.execute(
            """
            SELECT session_date, option_type, trailing_stop
            FROM market_entries
            WHERE session_date BETWEEN ? AND ? AND trailing_stop IS NOT NULL
            """,
            (first.isoformat(), last.isoformat()),
        )
    }
    preview = _get_session_preview(path, today.isoformat())
    if preview is not None and first <= today <= last:
        dates.add(today.isoformat())
    records: list[dict[str, Any]] = []
    for session_date in sorted(dates):
        dashboard = _build_dashboard(
            db,
            date.fromisoformat(session_date),
            preview=preview if session_date == today.isoformat() else None,
        )
        for option_type in ("PUT", "CALL"):
            is_current_session = session_date == today.isoformat()
            if is_current_session and current.time() < datetime_time(9, 30):
                continue
            if order_setup == "normal":
                recommendation = dashboard["recommendations"][option_type]
            elif order_setup == "gap":
                scenario = dashboard["gap_scenarios"].get(option_type) or {}
                recommendation = (
                    scenario.get("recommendation")
                    if scenario.get("status") == "triggered" else None
                )
            else:
                recommendation = _execution_recommendation(
                    dashboard,
                    option_type,
                    require_gap_check=(
                        is_current_session and current.time() >= datetime_time(9, 30)
                    ),
                )
            if recommendation is None or not recommendation.get("security_id"):
                continue
            levels = recommendation["levels"]
            records.append(
                {
                    "session_date": session_date,
                    "option_type": option_type,
                    "expiry": recommendation["expiry"],
                    "strike": recommendation["strike"],
                    "security_id": str(recommendation["security_id"]),
                    "entry": levels["entry"],
                    "target": levels["target"],
                    "stop": levels["stop_loss"],
                    "main_stop": levels["main_stop"],
                    "trailing_stop": saved_trailing_stops.get(
                        (session_date, option_type), levels["trailing_stop"]
                    ),
                    "trailing_stop_pct": dashboard["settings"]["trailing_stop_pct"],
                    "gap_generated": (
                        order_setup == "gap"
                        or (order_setup is None and _is_gap_generated(dashboard, option_type))
                    ),
                }
            )
    return records


def _holdings_candles(
    api: DhanApi,
    path: Path,
    security_id: str,
    start: date,
    end: date,
    today: date,
    current: datetime,
) -> dict[date, list[dict[str, Any]]]:
    data_dir = str(path.expanduser().resolve())
    span = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    missing = [
        day for day in span
        if day >= today or (data_dir, security_id, day) not in HOLDINGS_CANDLES
    ]
    fetched: dict[date, list[dict[str, Any]]] = {}
    if missing:
        last_missing = max(missing)
        fetched = _dhan_intraday_option_bars(
            api,
            security_id,
            min(missing),
            last_missing,
            end_time=current if last_missing == today else None,
        )
        if fetched:
            for day in missing:
                if day < today:
                    HOLDINGS_CANDLES[(data_dir, security_id, day)] = fetched.get(day, [])
    return {
        day: (
            fetched.get(day, []) if day >= today
            else HOLDINGS_CANDLES.get((data_dir, security_id, day), fetched.get(day, []))
        )
        for day in span
    }


def _holdings_market_data(
    path: Path,
    credentials: dict[str, str] | None,
    records: list[dict[str, Any]],
    current: datetime,
) -> tuple[DhanApi | None, dict[str, dict[date, list[dict[str, Any]]]], dict[str, int], list[str]]:
    warnings: list[str] = []
    days_by_security: dict[str, dict[date, list[dict[str, Any]]]] = {}
    lot_sizes: dict[str, int] = {}
    if not records:
        return None, days_by_security, lot_sizes, warnings
    if credentials is None:
        raise RequestError("Authorize Dhan before loading market data and holdings.")
    today = current.date()
    api = DhanApi(credentials)
    security_ids = sorted({record["security_id"] for record in records})
    unknown = {item for item in security_ids if item not in HOLDINGS_LOT_SIZES}
    if unknown:
        HOLDINGS_LOT_SIZES.update(
            _resolve_contract_lot_sizes(
                path, [item for item in records if item["security_id"] in unknown]
            )
        )
    lot_sizes = {item: HOLDINGS_LOT_SIZES[item] for item in security_ids}
    for index, security_id in enumerate(security_ids):
        owned = [item for item in records if item["security_id"] == security_id]
        first_day = min(date.fromisoformat(item["session_date"]) for item in owned)
        last_day = min(today, max(date.fromisoformat(item["expiry"]) for item in owned))
        with connect_db(path) as db:
            previous_sessions = [
                date.fromisoformat(row["session_date"])
                for row in db.execute(
                    """
                    SELECT session_date FROM daily_bars
                    WHERE session_date < ?
                    ORDER BY session_date DESC LIMIT 2
                    """,
                    (first_day.isoformat(),),
                )
            ]
        candle_start = min([first_day, *previous_sessions])
        if index:
            time.sleep(0.21)
        try:
            days_by_security[security_id] = _holdings_candles(
                api, path, security_id, candle_start, max(first_day, last_day), today, current
            )
        except DhanApiError as exc:
            warnings.append(f"{security_id}: {exc}")
    return api, days_by_security, lot_sizes, warnings


def _holdings_live_prices(
    api: DhanApi, records: list[dict[str, Any]], warnings: list[str]
) -> dict[str, float]:
    """Latest option-chain price (LTP) per contract, one chain request per expiry."""
    by_expiry: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_expiry.setdefault(record["expiry"], []).append(record)
    prices: dict[str, float] = {}
    for index, (expiry, items) in enumerate(sorted(by_expiry.items())):
        if index:
            time.sleep(3.05)
        try:
            chain = _option_chain(
                api, int(DEFAULT_SETTINGS["underlying_security_id"]), date.fromisoformat(expiry)
            )
        except DhanApiError as exc:
            warnings.append(f"Live quotes for expiry {expiry}: {exc}")
            continue
        for item in items:
            try:
                prices[item["security_id"]] = _live_quote(chain, item)
            except DhanApiError as exc:
                warnings.append(str(exc))
    return prices


def _evaluate_holdings(
    records: list[dict[str, Any]],
    days_by_security: dict[str, dict[date, list[dict[str, Any]]]],
    lot_sizes: dict[str, int],
    entry_start: datetime_time,
    current: datetime,
    trailing_cutoff: datetime_time = datetime_time(15, 30),
) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    today = current.date()
    market_closed_today = current.time() >= datetime_time(15, 30)
    trailing_data_through = (
        today if current.time() >= trailing_cutoff else today - timedelta(days=1)
    )
    results: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for record in records:
        days = days_by_security.get(record["security_id"])
        if days is None:
            continue
        expiry = date.fromisoformat(record["expiry"])
        trailing_as_of = max(
            (
                day for day, candles in days.items()
                if candles and day <= trailing_data_through
            ),
            default=None,
        )
        holding = _simulate_first_entry_holding(
            days,
            date.fromisoformat(record["session_date"]),
            entry=record["entry"],
            target=record["target"],
            stop=record["stop"],
            lot_size=lot_sizes[record["security_id"]],
            main_stop=record.get("main_stop"),
            trailing_stop_pct=record.get("trailing_stop_pct"),
            trailing_as_of=trailing_as_of,
            entry_start=_record_entry_start(record, entry_start),
            expiry=expiry,
            expired=expiry < today or (expiry == today and market_closed_today),
        )
        if holding is not None and holding["status"] == "closed":
            holding["trailing_stop"] = record.get("trailing_stop")
            holding["trailing_stop_as_of"] = None
        results.append((record, holding))
    return results


def _resolve_holdings(
    path: Path,
    credentials: dict[str, str] | None,
    records: list[dict[str, Any]],
    entry_start: datetime_time,
    current: datetime,
    live_quotes: bool = True,
    trailing_cutoff: datetime_time = datetime_time(15, 30),
) -> dict[str, Any]:
    """Replays every record on 1-minute candles, folding in the live option-chain price.

    Today's last candle is updated with the exact live price, so open entries are marked
    to the real quote and a target or stop loss touched right now is not missed.
    """
    today = current.date()
    api, days_by_security, lot_sizes, warnings = _holdings_market_data(
        path, credentials, records, current
    )
    results = _evaluate_holdings(
        records, days_by_security, lot_sizes, entry_start, current, trailing_cutoff
    )
    live_prices: dict[str, float] = {}
    if api is not None and live_quotes and _live_test_can_start(current):
        needed = [
            record for record, holding in results
            if record["session_date"] == today.isoformat()
            or (holding is not None and holding["outcome"] == "open")
        ]
        live_prices = _holdings_live_prices(api, needed, warnings)
        for security_id, price in live_prices.items():
            days = days_by_security[security_id]
            if days.get(today):
                days[today] = _with_live_quote(days[today], price, current)
        if live_prices:
            results = _evaluate_holdings(
                records, days_by_security, lot_sizes, entry_start, current,
                trailing_cutoff,
            )
    return {
        "results": results,
        "days": days_by_security,
        "lot_sizes": lot_sizes,
        "live_prices": live_prices,
        "warnings": warnings,
    }


def _holding_row(
    record: dict[str, Any], holding: dict[str, Any], current: datetime
) -> dict[str, Any]:
    return {
        **record,
        **{
            key: holding[key]
            for key in (
                "entry_time", "entry_price", "exit_time", "exit_price",
                "exit_reason", "outcome", "last_price", "lot_size", "stop_adjustments",
            )
        },
        "stop": holding["active_stop"],
        "trailing_stop": (
            holding.get("trailing_stop")
            if holding.get("trailing_stop") is not None
            else record.get("trailing_stop")
        ),
        "trailing_stop_as_of": holding.get("trailing_stop_as_of"),
        "planned_stop": record["stop"],
        "stop_adjusted": holding["active_stop"] != record["stop"],
        "market_exit": holding["exit_reason"] == MARKET_EXIT_REASON,
        "pnl_points": round(holding["pnl_points"], 2),
        "pnl": round(holding["pnl"], 2),
        "days_held": (
            datetime.fromisoformat(holding["exit_time"] or current.isoformat()).date()
            - datetime.fromisoformat(holding["entry_time"]).date()
        ).days,
    }


def _holding_chart_leg(
    record: dict[str, Any],
    holding: dict[str, Any] | None,
    days: dict[date, list[dict[str, Any]]],
    lot_size: int,
    current: datetime,
) -> dict[str, Any]:
    """Chart data for one setup; a carried-over entry shows every day up to its exit."""
    today = current.date()
    session_day = date.fromisoformat(record["session_date"])
    last_day = session_day
    if holding is not None:
        last_day = (
            datetime.fromisoformat(holding["exit_time"]).date()
            if holding["exit_time"]
            else max((day for day in days if days[day]), default=session_day)
        )
    candles = [
        candle
        for day in sorted(days)
        if session_day <= day <= max(last_day, session_day)
        for candle in days[day]
    ]
    waiting = session_day == today and current.time() < datetime_time(15, 30)
    last_price = (
        holding["last_price"] if holding else (candles[-1]["close"] if candles else None)
    )
    return {
        **record,
        "lot_size": lot_size,
        "stop": holding["active_stop"] if holding else record["stop"],
        "trailing_stop": (
            (
                holding.get("trailing_stop")
                if holding.get("trailing_stop") is not None
                else record["trailing_stop"]
            )
            if holding else record["trailing_stop"]
        ),
        "planned_stop": record["stop"],
        "stop_adjustments": holding["stop_adjustments"] if holding else [],
        "status": holding["outcome"] if holding else ("waiting" if waiting else "not_entered"),
        "entries": [{**holding, "sequence": 1}] if holding else [],
        "entry_count": 1 if holding else 0,
        "last_price": last_price,
        "pnl_points": round(holding["pnl_points"], 2) if holding else 0.0,
        "pnl": round(holding["pnl"], 2) if holding else 0.0,
        "candles": candles,
    }


def _session_chart_legs(
    resolved: dict[str, Any], session_date: str | None, current: datetime
) -> dict[str, dict[str, Any] | None]:
    charts: dict[str, dict[str, Any] | None] = {"PUT": None, "CALL": None}
    for record, holding in resolved["results"]:
        if record["session_date"] == session_date:
            charts[record["option_type"]] = _holding_chart_leg(
                record,
                holding,
                resolved["days"][record["security_id"]],
                resolved["lot_sizes"][record["security_id"]],
                current,
            )
    return charts


def _load_market_entry_tsl_history(
    db: sqlite3.Connection, start: str, end: str
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    history: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in db.execute(
        """
        SELECT session_date, option_type, data_as_of, trailing_stop, active_stop
        FROM market_entry_tsl_history
        WHERE session_date BETWEEN ? AND ?
        ORDER BY data_as_of DESC
        """,
        (start, end),
    ):
        history.setdefault((row["session_date"], row["option_type"]), []).append(
            {
                "data_as_of": row["data_as_of"],
                "trailing_stop": row["trailing_stop"],
                "active_stop": row["active_stop"],
            }
        )
    return history


@_strategy_job(STRATEGY_ID)
def _market_holdings_chart_payload(
    path: Path = DB_PATH, session_date: str = "", now: datetime | None = None
) -> dict[str, Any]:
    """PUT and CALL charts for any one session, for a clicked holdings row."""
    current = (now or datetime.now(IST)).astimezone(IST)
    session_day = _parse_iso_date(session_date, "Session date")
    if session_day > current.date():
        raise RequestError("Choose today's or an earlier session.")
    with HOLDINGS_LOCK:
        with connect_db(path) as db:
            strategy_settings = _read_strategy_settings(db)
            entry_start = _parse_entry_start(strategy_settings["entry_start_time"])
            trailing_cutoff = _parse_session_cutoff(
                strategy_settings["session_cutoff_time"]
            )
            records = _holdings_session_records(
                db, session_day, current.date(), path, only_day=session_day,
                now=current,
            )
            credentials = _ensure_dhan_credentials(db) if records else None
        if not records:
            raise RequestError(f"No saved or previewed session exists for {session_day.isoformat()}.")
        resolved = _resolve_holdings(
            path, credentials, records, entry_start, current,
            trailing_cutoff=trailing_cutoff,
        )
    return {
        "generated_at": current.isoformat(timespec="seconds"),
        "today": current.date().isoformat(),
        "market_open": _live_test_can_start(current),
        "chart_date": session_day.isoformat(),
        "charts": _session_chart_legs(resolved, session_day.isoformat(), current),
        "warnings": resolved["warnings"],
    }


@_strategy_job(STRATEGY_ID)
def _market_holdings_payload(
    path: Path = DB_PATH,
    lookback_days: int = HOLDINGS_DEFAULT_LOOKBACK_DAYS,
    now: datetime | None = None,
    *,
    live_quotes: bool = True,
    persist: bool = True,
) -> dict[str, Any]:
    """Today's live PUT/CALL charts and the holdings: open entries plus today's activity.

    Earlier sessions are replayed only to find entries that are still open or that hit
    their target or stop loss today.
    """
    current = (now or datetime.now(IST)).astimezone(IST)
    today = current.date()
    lookback_days = max(1, min(int(lookback_days), HOLDINGS_MAX_LOOKBACK_DAYS))
    with HOLDINGS_LOCK:
        with connect_db(path) as db:
            strategy_settings = _read_strategy_settings(db)
            entry_start = _parse_entry_start(strategy_settings["entry_start_time"])
            trailing_cutoff = _parse_session_cutoff(
                strategy_settings["session_cutoff_time"]
            )
            records = _holdings_session_records(
                db, today - timedelta(days=lookback_days), today, path, now=current
            )
            credentials = _ensure_dhan_credentials(db) if records else None
        resolved = _resolve_holdings(
            path, credentials, records, entry_start, current, live_quotes,
            trailing_cutoff,
        )

    all_rows = [
        _holding_row(record, holding, current)
        for record, holding in resolved["results"]
        if holding is not None
    ]
    if persist and all_rows:
        _persist_market_entries(path, all_rows, current)
    if all_rows:
        with connect_db(path) as db:
            history = _load_market_entry_tsl_history(
                db,
                min(row["session_date"] for row in all_rows),
                max(row["session_date"] for row in all_rows),
            )
        for row in all_rows:
            row["trailing_stop_history"] = history.get(
                (row["session_date"], row["option_type"]), []
            )
    holdings: list[dict[str, Any]] = []
    for row in all_rows:
        exit_day = row["exit_time"][:10] if row["exit_time"] else None
        if (
            row["outcome"] == "open"
            or row["entry_time"][:10] == today.isoformat()
            or exit_day == today.isoformat()
        ):
            holdings.append(row)
    open_rows = [row for row in holdings if row["outcome"] == "open"]
    closed_rows = [row for row in holdings if row["outcome"] != "open"]
    open_rows.sort(key=lambda row: (row["entry_time"], row["option_type"]), reverse=True)
    closed_rows.sort(key=lambda row: (row["exit_time"] or "", row["option_type"]), reverse=True)
    holdings = [*open_rows, *closed_rows]

    chart_date = max((record["session_date"] for record in records), default=None)
    summary = {
        "open": len(open_rows),
        "closed": len(closed_rows),
        "taken_today": sum(row["entry_time"][:10] == today.isoformat() for row in holdings),
        "targets": sum(row["outcome"] == "target" for row in closed_rows),
        "stop_losses": sum(row["outcome"] == "stop_loss" for row in closed_rows),
        "expired": sum(row["outcome"] == "expired" for row in closed_rows),
        "open_pnl": round(sum(row["pnl"] for row in open_rows), 2),
        "realized_pnl": round(sum(row["pnl"] for row in closed_rows), 2),
        "total_pnl": round(sum(row["pnl"] for row in holdings), 2),
        "total_points": round(sum(row["pnl_points"] for row in holdings), 2),
    }
    return {
        "generated_at": current.isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "market_open": _live_test_can_start(current),
        "lookback_days": lookback_days,
        "entry_start_time": entry_start.strftime("%H:%M"),
        "chart_date": chart_date,
        "charts": _session_chart_legs(resolved, chart_date, current),
        "holdings": holdings,
        "summary": summary,
        "warnings": resolved["warnings"],
        "has_sessions": bool(records),
    }


def _recalculate_open_holding_stops(
    path: Path, current: datetime
) -> str | None:
    with connect_db(path) as db:
        has_open_holdings = db.execute(
            "SELECT 1 FROM market_entries WHERE outcome = 'open' LIMIT 1"
        ).fetchone()
    if has_open_holdings is None:
        return None
    _market_holdings_payload(
        path,
        HOLDINGS_DEFAULT_LOOKBACK_DAYS,
        current,
        live_quotes=False,
    )
    return None


def _persist_market_entries(
    path: Path, rows: list[dict[str, Any]], current: datetime
) -> None:
    """Saves every taken entry; an entry that has closed is final and is never rewritten."""
    stamp = current.isoformat(timespec="seconds")
    with connect_db(path) as db:
        db.executemany(
            """
            INSERT INTO market_entries
                (session_date, option_type, expiry, strike, security_id, lot_size,
                 entry_level, target, stop, main_stop, trailing_stop, entry_time,
                 entry_price, outcome, exit_time, exit_price, last_price, pnl_points,
                 pnl, created_at, updated_at, active_stop)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_date, option_type) DO UPDATE SET
                outcome = excluded.outcome, exit_time = excluded.exit_time,
                exit_price = excluded.exit_price, last_price = excluded.last_price,
                pnl_points = excluded.pnl_points, pnl = excluded.pnl,
                trailing_stop = excluded.trailing_stop,
                active_stop = excluded.active_stop, updated_at = excluded.updated_at
            WHERE market_entries.outcome = 'open'
            """,
            [
                (
                    row["session_date"], row["option_type"], row["expiry"], row["strike"],
                    row["security_id"], row["lot_size"], row["entry"], row["target"],
                    row.get("planned_stop", row["stop"]), row["main_stop"],
                    row.get("trailing_stop"), row["entry_time"],
                    row["entry_price"], row["outcome"], row["exit_time"], row["exit_price"],
                    row["last_price"], row["pnl_points"], row["pnl"], stamp, stamp, row["stop"],
                )
                for row in rows
            ],
        )
        db.executemany(
            """
            INSERT INTO market_entry_tsl_history
                (session_date, option_type, data_as_of, trailing_stop, active_stop, recorded_at)
            SELECT ?, ?, ?, ?, ?, ?
            WHERE EXISTS (
                SELECT 1 FROM market_entries
                WHERE session_date = ? AND option_type = ? AND outcome = 'open'
            )
            ON CONFLICT(session_date, option_type, data_as_of) DO UPDATE SET
                trailing_stop = excluded.trailing_stop,
                active_stop = excluded.active_stop,
                recorded_at = excluded.recorded_at
            """,
            [
                (
                    row["session_date"], row["option_type"], row["trailing_stop_as_of"],
                    row["trailing_stop"], row["stop"], stamp,
                    row["session_date"], row["option_type"],
                )
                for row in rows
                if row.get("outcome") == "open"
                and row.get("trailing_stop") is not None
                and row.get("trailing_stop_as_of")
            ],
        )
MARKET_ENTRIES_FINALISED: dict[str, str] = {}


def _tick_price(value: float) -> float:
    return round(round(value / OPTION_TICK_SIZE) * OPTION_TICK_SIZE, 2)


DHAN_ACTION_LABELS = {
    "entry": "Make entry",
    "gap_entry": "First-15-minute gap entry",
    "gap_stop": "Gap-up stop loss",
    "gap_target": "Gap-down market exit",
    "recalculated_stop": "Recalculated stop loss",
}


def _dhan_call_counts(db: sqlite3.Connection, call_key: str) -> tuple[int, int]:
    row = db.execute(
        """
        SELECT COALESCE(SUM(status = 'success'), 0) AS ok,
               COALESCE(SUM(status = 'failed'), 0) AS failed
        FROM dhan_api_calls WHERE call_key = ?
        """,
        (call_key,),
    ).fetchone()
    return row["ok"], row["failed"]


def _send_dhan_order_call(
    path: Path,
    api: DhanApi,
    *,
    call_key: str,
    action: str,
    record: dict[str, Any],
    method: str,
    endpoint: str,
    payload: dict[str, Any],
    current: datetime,
    known_order_id: str = "",
) -> bool:
    """One Dhan order call, always logged with its status and order reference ID."""
    order_id, order_status = known_order_id, ""
    try:
        response = api.post(endpoint, payload) if method == "POST" else api.put(endpoint, payload)
        order_id = str(response.get("orderId") or known_order_id)
        order_status = str(response.get("orderStatus") or "")
        if not order_id:
            raise DhanApiError("Dhan accepted the call but returned no order ID.")
        status = "success"
        message = f"{DHAN_ACTION_LABELS[action]} sent to Dhan" + (
            f" ({order_status})." if order_status else "."
        )
    except (DhanApiError, OSError, ValueError) as exc:
        status, message = "failed", str(exc)[:400]
    with connect_db(path) as db:
        db.execute(
            """
            INSERT INTO dhan_api_calls
                (call_key, action, session_date, option_type, security_id, contract,
                 endpoint, request_json, status, order_id, order_status, message, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                call_key, action, record["session_date"], record["option_type"],
                record["security_id"], _contract_label(record), f"{method} {endpoint}",
                json.dumps(payload), status, order_id or None, order_status or None,
                message, current.isoformat(timespec="seconds"),
            ),
        )
        if status == "success" and action in ("entry", "gap_entry"):
            db.execute(
                """
                INSERT OR REPLACE INTO dhan_orders
                    (session_date, option_type, security_id, order_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    record["session_date"], record["option_type"], record["security_id"],
                    order_id, current.isoformat(timespec="seconds"),
                ),
            )
    _console_log(f"Dhan {DHAN_ACTION_LABELS[action]} {record['option_type']}: {status} - {message}")
    return status == "success"


def _gap_final_statuses(
    db: sqlite3.Connection, session_date: str
) -> dict[str, str] | None:
    """Both sides' gap-check statuses, or None while the 09:15-09:30 check is unfinished."""
    scenarios = _read_gap_scenarios(db, session_date)
    if len(scenarios) < 2 or any(
        item["status"] not in GAP_SCENARIO_FINAL_STATUSES for item in scenarios.values()
    ):
        return None
    return {side: item["status"] for side, item in scenarios.items()}


def _place_entry_orders(
    path: Path,
    api: DhanApi,
    current: datetime,
    *,
    gap_regeneration: bool = False,
    gap_entry: bool = False,
) -> None:
    """Places each setup's entry once, as a Dhan super order (entry, target, stop loss).

    Make entry (`gap_entry` False) places the normal two-day setup. When the first-15-minute
    gap regeneration switch is on, it first waits for the gap check and aborts every side
    whose trigger fired, because that side's entry, target and stop loss come from the
    regenerated setup instead. The regenerated order (`gap_entry` True) is placed only for
    triggered sides and never alongside a normal entry call for the same side.

    The order is a SELL LIMIT at the entry level, so it only fills when price rises to the
    level. It is skipped while price is already at or above the level, matching the strategy
    rule that price must be below the level before an entry can trigger.
    """
    today = current.date().isoformat()
    action = "gap_entry" if gap_entry else "entry"
    with connect_db(path) as db:
        if db.execute(
            "SELECT 1 FROM trade_sessions WHERE session_date = ? AND status = 'complete'",
            (today,),
        ).fetchone() is None:
            return
        statuses = None
        if gap_regeneration or gap_entry:
            statuses = _gap_final_statuses(db, today)
            if statuses is None:
                return
        records = [
            record
            for record in _holdings_session_records(
                db, current.date(), current.date(), path, only_day=current.date(),
                now=current, order_setup="gap" if gap_entry else "normal",
            )
            if (statuses is None or gap_entry
                or statuses.get(record["option_type"]) == "not_triggered")
            and _dhan_call_counts(db, f"entry:{today}:{record['option_type']}") == (0, 0)
            and _dhan_call_counts(db, f"gap_entry:{today}:{record['option_type']}") == (0, 0)
        ]
    if not records:
        return
    warnings: list[str] = []
    prices = _holdings_live_prices(api, records, warnings)
    unknown = {item["security_id"] for item in records if item["security_id"] not in HOLDINGS_LOT_SIZES}
    if unknown:
        HOLDINGS_LOT_SIZES.update(
            _resolve_contract_lot_sizes(
                path, [item for item in records if item["security_id"] in unknown]
            )
        )
    for record in records:
        price = prices.get(record["security_id"])
        lot_size = HOLDINGS_LOT_SIZES.get(record["security_id"])
        if price is None or lot_size is None or price >= record["entry"]:
            continue
        payload = {
            "dhanClientId": api.client_id,
            "correlationId": (
                f"kt-gap-{today}-{record['option_type']}" if gap_entry
                else f"kt-{today}-{record['option_type']}"
            ),
            "transactionType": "SELL",
            "exchangeSegment": DHAN_ORDER_SEGMENT,
            "productType": DHAN_ORDER_PRODUCT_TYPE,
            "orderType": "LIMIT",
            "securityId": record["security_id"],
            "quantity": lot_size,
            "price": _tick_price(record["entry"]),
            "targetPrice": _tick_price(record["target"]),
            "stopLossPrice": _tick_price(record["stop"]),
            "trailingJump": 0,
        }
        _send_dhan_order_call(
            path, api,
            call_key=f"{action}:{today}:{record['option_type']}", action=action,
            record=record, method="POST", endpoint="/super/orders", payload=payload,
            current=current,
        )


def _apply_holding_gap_actions(path: Path, api: DhanApi, current: datetime) -> None:
    """Pushes today's gap-up stop loss and gap-down market exit to the holdings' Dhan orders."""
    today = current.date().isoformat()
    with connect_db(path) as db:
        orders = {
            (row["session_date"], row["option_type"]): row["order_id"]
            for row in db.execute("SELECT session_date, option_type, order_id FROM dhan_orders")
        }
    if not orders:
        return
    holdings = _market_holdings_payload(
        path, HOLDINGS_DEFAULT_LOOKBACK_DAYS, current, live_quotes=False, persist=False
    )["holdings"]
    for row in holdings:
        order_id = orders.get((row["session_date"], row["option_type"]))
        if order_id is None:
            continue
        actions: list[tuple[str, float, dict[str, Any]]] = []
        raised = [item for item in row["stop_adjustments"] if item["date"] == today]
        if row["outcome"] == "open" and raised:
            stop = _tick_price(raised[-1]["stop"])
            actions.append(("gap_stop", stop, {"legName": "STOP_LOSS_LEG", "stopLossPrice": stop, "trailingJump": 0}))
        if row["market_exit"] and (row["exit_time"] or "")[:10] == today:
            price = _tick_price(row["exit_price"])
            actions.append(("gap_target", price, {"legName": "TARGET_LEG", "targetPrice": price}))
        for action, value, leg in actions:
            call_key = f"{action}:{row['session_date']}:{row['option_type']}:{today}:{value:.2f}"
            with connect_db(path) as db:
                done, failed = _dhan_call_counts(db, call_key)
            if done or failed >= DHAN_MAX_MODIFY_ATTEMPTS:
                continue
            _send_dhan_order_call(
                path, api,
                call_key=call_key, action=action, record=row, method="PUT",
                endpoint=f"/super/orders/{order_id}",
                payload={"dhanClientId": api.client_id, "orderId": order_id, **leg},
                current=current, known_order_id=order_id,
            )


def _apply_recalculated_stop_orders(
    path: Path, api: DhanApi, current: datetime
) -> None:
    """Tighten linked open Dhan orders to the recalculated minimum stop (never widening it).

    The TSL itself is recalculated when the session is created at the cutoff; this call only
    pushes min(TSL, current stop) to Dhan at the configured recalculated-stop time.
    """
    with connect_db(path) as db:
        orders = {
            (row["session_date"], row["option_type"]): row["order_id"]
            for row in db.execute(
                "SELECT session_date, option_type, order_id FROM dhan_orders"
            )
        }
    if not orders:
        return

    holdings = _market_holdings_payload(
        path, HOLDINGS_DEFAULT_LOOKBACK_DAYS, current, live_quotes=False
    )["holdings"]
    for row in holdings:
        if row["outcome"] != "open":
            continue
        order_id = orders.get((row["session_date"], row["option_type"]))
        if order_id is None:
            continue
        stop_candidates = [
            row.get(key)
            for key in ("stop", "main_stop", "trailing_stop")
            if isinstance(row.get(key), (int, float))
            and math.isfinite(row[key])
            and row[key] > 0
        ]
        if not stop_candidates:
            continue
        calculated_stop = _tick_price(min(stop_candidates))

        with connect_db(path) as db:
            previous = db.execute(
                """
                SELECT request_json FROM dhan_api_calls
                WHERE session_date = ? AND option_type = ? AND status = 'success'
                  AND action IN ('entry', 'gap_stop', 'recalculated_stop')
                ORDER BY call_id DESC LIMIT 1
                """,
                (row["session_date"], row["option_type"]),
            ).fetchone()
            done, failed = _dhan_call_counts(
                db,
                f"recalculated_stop:{row['session_date']}:{row['option_type']}:"
                f"{current.date().isoformat()}:{calculated_stop:.2f}",
            )
        previous_stop = (
            json.loads(previous["request_json"]).get("stopLossPrice")
            if previous is not None
            else row.get("planned_stop")
        )
        if previous_stop is None:
            raise RequestError(
                f"Cannot determine the last Dhan stop price for {row['session_date']} "
                f"{row['option_type']}."
            )
        previous_stop = _tick_price(float(previous_stop))
        stop = min(calculated_stop, previous_stop)
        if stop >= previous_stop or done or failed >= DHAN_MAX_MODIFY_ATTEMPTS:
            continue
        call_key = (
            f"recalculated_stop:{row['session_date']}:{row['option_type']}:"
            f"{current.date().isoformat()}:{stop:.2f}"
        )
        _send_dhan_order_call(
            path,
            api,
            call_key=call_key,
            action="recalculated_stop",
            record=row,
            method="PUT",
            endpoint=f"/super/orders/{order_id}",
            payload={
                "dhanClientId": api.client_id,
                "orderId": order_id,
                "legName": "STOP_LOSS_LEG",
                "stopLossPrice": stop,
                "trailingJump": 0,
            },
            current=current,
            known_order_id=order_id,
        )


@_strategy_job(STRATEGY_ID)
def _dhan_orders_tick(path: Path = DB_PATH, now: datetime | None = None) -> None:
    """Background Dhan order automation. Does nothing unless a switch is turned on.

    Each action runs only from its own configured time (Strategy rules → Start times):
    the recalculated minimum stop, Make entry, the first-15-minute gap regeneration entry,
    and the holdings gap-up / gap-down stop and exit.
    """
    current = (now or datetime.now(IST)).astimezone(IST)

    def due(strategy: dict[str, Any], switch: str, time_key: str) -> bool:
        return bool(strategy[switch]) and current.time() >= datetime_time.fromisoformat(
            strategy[time_key]
        )

    with connect_db(path) as db:
        strategy = _read_strategy_settings(db)
        recalculated_stop = due(strategy, "recalculated_stop_enabled", "recalculated_stop_time")
        make_entry = due(strategy, "make_entry_enabled", "entry_start_time")
        gap_regeneration = due(strategy, "gap_regeneration_enabled", "gap_regeneration_time")
        gap_actions = due(strategy, "holding_gap_actions_enabled", "holding_gap_actions_time")
        if not (recalculated_stop or make_entry or gap_regeneration or gap_actions):
            return
        if not _calendar_status(db, current.date())["is_trading_day"]:
            return
        credentials = _ensure_dhan_credentials(db)
    if credentials is None or not _live_test_can_start(current):
        return
    api = DhanApi(credentials)
    if recalculated_stop:
        _apply_recalculated_stop_orders(path, api, current)
    if make_entry:
        _place_entry_orders(
            path, api, current, gap_regeneration=strategy["gap_regeneration_enabled"]
        )
    if gap_regeneration:
        _place_entry_orders(path, api, current, gap_regeneration=True, gap_entry=True)
    if gap_actions:
        _apply_holding_gap_actions(path, api, current)


def _dhan_calls_payload(db: sqlite3.Connection, limit: int = 50) -> dict[str, Any]:
    calls = []
    for row in db.execute(
        """
        SELECT call_id, action, session_date, option_type, contract, endpoint, request_json,
               status, order_id, order_status, message, created_at
        FROM dhan_api_calls ORDER BY call_id DESC LIMIT ?
        """,
        (limit,),
    ):
        item = dict(row)
        item["request"] = json.loads(item.pop("request_json"))
        item["action_label"] = DHAN_ACTION_LABELS[item["action"]]
        calls.append(item)
    return {"calls": calls}


@_strategy_job(STRATEGY_ID)
def _market_entries_tick(path: Path = DB_PATH, now: datetime | None = None) -> None:
    """Background trigger check: saves entry, target and stop-loss outcomes to the database.

    During market hours it runs every minute. Outside them it runs once per day, so a
    session that ended while the app was off (or after the last in-hours run) is still
    settled in the table the next time the app is running, with no page open.
    """
    current = (now or datetime.now(IST)).astimezone(IST)
    in_hours = datetime_time(9, 15) <= current.time() < datetime_time(15, 45)
    if in_hours:
        with connect_db(path) as db:
            if not _calendar_status(db, current.date())["is_trading_day"]:
                return
    else:
        key = str(path.expanduser().resolve())
        if MARKET_ENTRIES_FINALISED.get(key) == current.date().isoformat():
            return
    _market_holdings_payload(
        path, HOLDINGS_DEFAULT_LOOKBACK_DAYS, current, live_quotes=False
    )
    if not in_hours:
        MARKET_ENTRIES_FINALISED[str(path.expanduser().resolve())] = current.date().isoformat()


def _market_report_payload(
    db: sqlite3.Connection, from_date: str | None = None, to_date: str | None = None
) -> dict[str, Any]:
    """Every saved entry (closed and still open) between two session dates."""
    start = _parse_iso_date(from_date, "From date").isoformat() if from_date else "0000-01-01"
    end = _parse_iso_date(to_date, "To date").isoformat() if to_date else "9999-12-31"
    rows = [
        dict(row)
        for row in db.execute(
            """
            SELECT session_date, option_type, expiry, strike, security_id, lot_size,
                   entry_level AS entry, target, COALESCE(active_stop, stop) AS stop,
                   stop AS planned_stop, main_stop, trailing_stop,
                   entry_time, entry_price, outcome, exit_time, exit_price, last_price,
                   pnl_points, pnl, updated_at
            FROM market_entries WHERE session_date BETWEEN ? AND ?
            ORDER BY entry_time DESC, option_type
            """,
            (start, end),
        )
    ]
    history = _load_market_entry_tsl_history(db, start, end)
    for row in rows:
        row["trailing_stop_history"] = history.get(
            (row["session_date"], row["option_type"]), []
        )
        row["stop_adjusted"] = row["stop"] != row["planned_stop"]
        row["market_exit"] = (
            row["outcome"] == "target"
            and row["exit_price"] is not None
            and row["exit_price"] < row["target"]
        )
        finish = row["exit_time"] or row["updated_at"]
        row["days_held"] = max(
            0, (datetime.fromisoformat(finish).date() - datetime.fromisoformat(row["entry_time"]).date()).days
        )
    closed = [row for row in rows if row["outcome"] != "open"]
    wins = [row for row in closed if row["pnl"] > 0]
    by_day: dict[str, dict[str, Any]] = {}
    for row in rows:
        day = by_day.setdefault(
            row["session_date"],
            {"session_date": row["session_date"], "entries": 0, "open": 0, "targets": 0,
             "stop_losses": 0, "expired": 0, "pnl_points": 0.0, "pnl": 0.0},
        )
        day["entries"] += 1
        day[{"open": "open", "target": "targets", "stop_loss": "stop_losses", "expired": "expired"}[row["outcome"]]] += 1
        day["pnl_points"] = round(day["pnl_points"] + row["pnl_points"], 2)
        day["pnl"] = round(day["pnl"] + row["pnl"], 2)
    return {
        "entries": rows,
        "daily": sorted(by_day.values(), key=lambda item: item["session_date"], reverse=True),
        "summary": {
            "entries": len(rows),
            "open": len(rows) - len(closed),
            "closed": len(closed),
            "targets": sum(row["outcome"] == "target" for row in rows),
            "stop_losses": sum(row["outcome"] == "stop_loss" for row in rows),
            "expired": sum(row["outcome"] == "expired" for row in rows),
            "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
            "open_pnl": round(sum(row["pnl"] for row in rows if row["outcome"] == "open"), 2),
            "realized_pnl": round(sum(row["pnl"] for row in closed), 2),
            "total_pnl": round(sum(row["pnl"] for row in rows), 2),
            "total_points": round(sum(row["pnl_points"] for row in rows), 2),
        },
        "last_updated": max((row["updated_at"] for row in rows), default=None),
    }


REPORT_OUTCOME_LABELS = {
    "open": "Open", "target": "Target", "stop_loss": "Stop loss", "expired": "Expired",
}
REPORT_FILTERS = {"all", *REPORT_OUTCOME_LABELS}


def _report_outcome_label(row: dict[str, Any]) -> str:
    return MARKET_EXIT_REASON if row.get("market_exit") else REPORT_OUTCOME_LABELS[row["outcome"]]


def _report_export_data(
    db: sqlite3.Connection,
    from_date: str | None,
    to_date: str | None,
    outcome: str = "all",
) -> dict[str, Any]:
    """The saved report restricted to one outcome, with totals recomputed for it."""
    if outcome not in REPORT_FILTERS:
        raise RequestError("Choose a valid outcome filter.")
    report = _market_report_payload(db, from_date, to_date)
    entries = [row for row in report["entries"] if outcome in ("all", row["outcome"])]
    closed = [row for row in entries if row["outcome"] != "open"]
    wins = [row for row in closed if row["pnl"] > 0]
    return {
        "entries": entries,
        "daily": report["daily"] if outcome == "all" else _daily_totals(entries),
        "summary": {
            "entries": len(entries),
            "open": len(entries) - len(closed),
            "closed": len(closed),
            "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
            "realized_pnl": round(sum(row["pnl"] for row in closed), 2),
            "open_pnl": round(sum(row["pnl"] for row in entries if row["outcome"] == "open"), 2),
            "total_pnl": round(sum(row["pnl"] for row in entries), 2),
            "total_points": round(sum(row["pnl_points"] for row in entries), 2),
        },
        "from": from_date or "", "to": to_date or "", "outcome": outcome,
    }


def _daily_totals(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    days: dict[str, dict[str, Any]] = {}
    keys = {"open": "open", "target": "targets", "stop_loss": "stop_losses", "expired": "expired"}
    for row in entries:
        day = days.setdefault(
            row["session_date"],
            {"session_date": row["session_date"], "entries": 0, "open": 0, "targets": 0,
             "stop_losses": 0, "expired": 0, "pnl_points": 0.0, "pnl": 0.0},
        )
        day["entries"] += 1
        day[keys[row["outcome"]]] += 1
        day["pnl_points"] = round(day["pnl_points"] + row["pnl_points"], 2)
        day["pnl"] = round(day["pnl"] + row["pnl"], 2)
    return sorted(days.values(), key=lambda item: item["session_date"], reverse=True)


def _report_stamp(value: str | None, *, iso: bool = False) -> str:
    if not value:
        return ""
    moment = datetime.fromisoformat(value)
    return moment.strftime("%Y-%m-%d %H:%M" if iso else "%d %b %H:%M")


def _report_contract(row: dict[str, Any]) -> str:
    return _contract_label(row)


def _xml_text(value: Any) -> str:
    return html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value)), quote=False)


def _xlsx_column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


# Cell style ids defined in _build_xlsx: 0 text, 1 header, 2 number, 3 integer, 4 money, 5 total label.
def _xlsx_sheet(
    headers: list[str],
    rows: list[list[Any]],
    styles: list[int],
    widths: list[int],
    totals: dict[int, float] | None = None,
) -> str:
    def cell(column: int, row_number: int, value: Any, style: int) -> str:
        reference = f"{_xlsx_column(column)}{row_number}"
        if value is None or value == "":
            return f'<c r="{reference}" s="{style}"/>'
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f'<c r="{reference}" s="{style}"><v>{value!r}</v></c>'
        return f'<c r="{reference}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{_xml_text(value)}</t></is></c>'

    body = ['<row r="1">' + "".join(cell(i, 1, name, 1) for i, name in enumerate(headers)) + "</row>"]
    for number, values in enumerate(rows, start=2):
        body.append(
            f'<row r="{number}">'
            + "".join(cell(i, number, value, styles[i]) for i, value in enumerate(values))
            + "</row>"
        )
    last = len(rows) + 1
    if totals is not None and rows:
        total_row = last + 1
        cells = [cell(0, total_row, f"Total · {len(rows)} entries", 5)]
        cells += [cell(i, total_row, "", 5) for i in range(1, len(headers))]
        for column, value in totals.items():
            letter = _xlsx_column(column)
            cells[column] = (
                f'<c r="{letter}{total_row}" s="6"><f>SUM({letter}2:{letter}{last})</f>'
                f"<v>{round(value, 2)!r}</v></c>"
            )
        body.append(f'<row r="{total_row}">{"".join(cells)}</row>')
    columns = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{width}" customWidth="1"/>'
        for i, width in enumerate(widths)
    )
    filter_ref = f"A1:{_xlsx_column(len(headers) - 1)}{max(last, 1)}"
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
        'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f"<cols>{columns}</cols><sheetData>{''.join(body)}</sheetData>"
        f'<autoFilter ref="{filter_ref}"/></worksheet>'
    )


def _build_xlsx(data: dict[str, Any]) -> bytes:
    entry_headers = [
        "Session", "Side", "Contract", "Expiry", "Strike", "Lot size", "Entry time",
        "Entry price", "Target", "Stop loss", "Type", "Exit time", "Exit price",
        "Last price", "Points", "P&L (INR)", "Days held",
    ]
    entry_styles = [0, 0, 0, 0, 2, 3, 0, 2, 2, 2, 0, 0, 2, 2, 2, 4, 3]
    entry_rows = [
        [
            row["session_date"], row["option_type"], _report_contract(row), row["expiry"],
            row["strike"], row["lot_size"], _report_stamp(row["entry_time"], iso=True),
            row["entry_price"], row["target"], row["stop"],
            _report_outcome_label(row), _report_stamp(row["exit_time"], iso=True),
            row["exit_price"], row["last_price"], row["pnl_points"], row["pnl"], row["days_held"],
        ]
        for row in data["entries"]
    ]
    daily_headers = ["Session", "Entries", "Open", "Target", "Stop loss", "Expired", "Points", "P&L (INR)"]
    daily_rows = [
        [d["session_date"], d["entries"], d["open"], d["targets"], d["stop_losses"],
         d["expired"], d["pnl_points"], d["pnl"]]
        for d in data["daily"]
    ]
    summary = data["summary"]
    summary_rows = [
        ["From", data["from"] or "All saved"], ["To", data["to"] or "All saved"],
        ["Outcome filter", REPORT_OUTCOME_LABELS.get(data["outcome"], "All")],
        ["Entries", summary["entries"]], ["Open", summary["open"]], ["Closed", summary["closed"]],
        ["Win rate (%)", summary["win_rate"]], ["Realised P&L (INR)", summary["realized_pnl"]],
        ["Open P&L (INR)", summary["open_pnl"]], ["Total P&L (INR)", summary["total_pnl"]],
        ["Total points", summary["total_points"]],
        ["Basis", "One lot per entry, gross before charges; first entry per PUT/CALL per session."],
    ]
    sheets = [
        ("Entries", _xlsx_sheet(entry_headers, entry_rows, entry_styles,
                                [12, 7, 24, 12, 9, 9, 17, 11, 9, 10, 11, 17, 11, 11, 9, 13, 10],
                                {14: summary["total_points"], 15: sum(r["pnl"] for r in data["entries"])})),
        ("Day by day", _xlsx_sheet(daily_headers, daily_rows, [0, 3, 3, 3, 3, 3, 2, 4],
                                   [12, 9, 7, 8, 10, 9, 10, 13])),
        ("Summary", _xlsx_sheet(["Item", "Value"], summary_rows, [0, 0], [22, 60])),
    ]
    count = len(sheets)
    last_entry_row = max(len(entry_rows) + 1, 1)
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + "".join(
                f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                for i in range(1, count + 1)
            )
            + "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        ),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            + "".join(
                f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>'
                for i, (name, _) in enumerate(sheets, start=1)
            )
            + "</sheets><definedNames>"
            f'<definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">Entries!$A$1:$Q${last_entry_row}</definedName>'
            "</definedNames></workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(
                f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                for i in range(1, count + 1)
            )
            + f'<Relationship Id="rId{count + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>"
        ),
        "xl/styles.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00;[Red]\\-#,##0.00"/></numFmts>'
            '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="4"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/><bgColor indexed="64"/></patternFill></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFEAF1F8"/><bgColor indexed="64"/></patternFill></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="7">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
            '<xf numFmtId="2" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '<xf numFmtId="1" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '<xf numFmtId="0" fontId="2" fillId="3" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
            '<xf numFmtId="164" fontId="2" fillId="3" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1"/>'
            "</cellXfs>"
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
        ),
    }
    for index, (_, xml) in enumerate(sheets, start=1):
        parts[f"xl/worksheets/sheet{index}.xml"] = xml
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return buffer.getvalue()


# Helvetica advance widths (per 1000 em) for the characters a report actually uses.
_PDF_WIDTHS = {**{c: 556 for c in "0123456789"}, ".": 278, ",": 278, "-": 333, "+": 584,
               " ": 278, ":": 278, "/": 278, "(": 333, ")": 333, "%": 889, "&": 667}


def _pdf_text_width(text: str, size: float, bold: bool = False) -> float:
    total = sum(_PDF_WIDTHS.get(char, 600 if char.isupper() else 520) for char in text)
    return total * size / 1000 * (1.06 if bold else 1)


def _pdf_clip(text: str, width: float, size: float, bold: bool = False) -> str:
    if _pdf_text_width(text, size, bold) <= width:
        return text
    while text and _pdf_text_width(text + "...", size, bold) > width:
        text = text[:-1]
    return text + "..."


class _SimplePdf:
    """A tiny PDF writer (Helvetica text, rules and fills) so exports need no library."""

    WIDTH, HEIGHT = 842, 595  # A4 landscape in points

    def __init__(self) -> None:
        self.pages: list[list[str]] = []

    def add_page(self) -> None:
        self.pages.append([])

    def fill(self, x: float, top: float, width: float, height: float, rgb: tuple[float, float, float]) -> None:
        self.pages[-1].append(
            f"{rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg {x:.2f} {self.HEIGHT - top - height:.2f} "
            f"{width:.2f} {height:.2f} re f"
        )

    def rule(self, x1: float, x2: float, top: float, rgb: tuple[float, float, float] = (0.8, 0.8, 0.8)) -> None:
        y = self.HEIGHT - top
        self.pages[-1].append(
            f"{rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG 0.5 w {x1:.2f} {y:.2f} m {x2:.2f} {y:.2f} l S"
        )

    def text(
        self, x: float, baseline: float, text: str, size: float = 8, *, bold: bool = False,
        rgb: tuple[float, float, float] = (0.1, 0.1, 0.1), right: bool = False,
    ) -> None:
        if right:
            x -= _pdf_text_width(text, size, bold)
        data = text.encode("cp1252", "replace").decode("latin-1")
        data = re.sub(r"[\x00-\x1f]", " ", data).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        self.pages[-1].append(
            f"BT /{'F2' if bold else 'F1'} {size:g} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg "
            f"{x:.2f} {self.HEIGHT - baseline:.2f} Td ({data}) Tj ET"
        )

    def render(self, footer: str) -> bytes:
        total = len(self.pages)
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: dict[int, int] = {}

        def add(number: int, body: bytes) -> None:
            offsets[number] = len(out)
            out.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")

        page_ids = [5 + 2 * i for i in range(total)]
        add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(f"{number} 0 R" for number in page_ids)
        add(2, f"<< /Type /Pages /Kids [{kids}] /Count {total} >>".encode())
        for number, name in ((3, "Helvetica"), (4, "Helvetica-Bold")):
            add(number, f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>".encode())
        for index, operations in enumerate(self.pages):
            self.pages_footer(operations, f"{footer}  ·  Page {index + 1} of {total}")
            stream = zlib.compress("\n".join(operations).encode("latin-1"))
            page_number = page_ids[index]
            add(
                page_number,
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.WIDTH} {self.HEIGHT}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {page_number + 1} 0 R >>".encode(),
            )
            add(
                page_number + 1,
                f"<< /Length {len(stream)} /Filter /FlateDecode >>\nstream\n".encode()
                + stream + b"\nendstream",
            )
        size = max(offsets) + 1
        xref = len(out)
        out.extend(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
        for number in range(1, size):
            out.extend(f"{offsets[number]:010d} 00000 n \n".encode())
        out.extend(f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        return bytes(out)

    def pages_footer(self, operations: list[str], text: str) -> None:
        data = text.encode("cp1252", "replace").decode("latin-1").replace("\\", "\\\\")
        data = data.replace("(", "\\(").replace(")", "\\)")
        operations.append(
            f"BT /F1 7 Tf 0.45 0.45 0.45 rg 28 18 Td ({data}) Tj ET"
        )


def _build_pdf(data: dict[str, Any]) -> bytes:
    pdf = _SimplePdf()
    left, right = 28, _SimplePdf.WIDTH - 28
    summary = data["summary"]
    ink, muted, green, red = (0.1, 0.1, 0.1), (0.4, 0.4, 0.4), (0.03, 0.5, 0.35), (0.8, 0.12, 0.17)
    header_fill, stripe, total_fill = (0.12, 0.31, 0.47), (0.95, 0.97, 0.99), (0.9, 0.94, 0.98)

    def tone(value: float) -> tuple[float, float, float]:
        return green if value > 0 else red if value < 0 else ink

    def number(value: Any) -> str:
        return "" if value is None else f"{value:,.2f}"

    columns = [  # title, width, right-aligned
        ("Session", 52, False), ("Side", 34, False), ("Contract", 130, False),
        ("Entry time", 72, False), ("Entry", 46, True), ("Target", 46, True),
        ("Stop loss", 48, True), ("Type", 52, False), ("Exit time", 72, False),
        ("Exit / last", 52, True), ("Points", 50, True), ("P&L (INR)", 70, True),
    ]
    gap = (right - left - sum(width for _, width, _ in columns)) / (len(columns) - 1)

    def column_x(index: int) -> float:
        return left + sum(width for _, width, _ in columns[:index]) + gap * index

    def draw_row(top: float, cells: list[str], *, header: bool = False, fill_rgb=None,
                 colors: dict[int, tuple[float, float, float]] | None = None, bold: bool = False) -> None:
        if fill_rgb is not None:
            pdf.fill(left - 4, top - 11, right - left + 8, 16, fill_rgb)
        for index, (title, width, align_right) in enumerate(columns):
            text = _pdf_clip(cells[index], width, 7.5, header or bold)
            x = column_x(index) + (width if align_right else 0)
            color = (1, 1, 1) if header else (colors or {}).get(index, ink)
            pdf.text(x, top, text, 7.5, bold=header or bold, rgb=color, right=align_right)

    def start_page(first: bool) -> float:
        pdf.add_page()
        if first:
            pdf.text(left, 44, "Kryllix Trade — Market Report", 16, bold=True, rgb=ink)
            window = f"{data['from'] or 'first saved'} to {data['to'] or 'latest'}"
            pdf.text(left, 60, f"{STRATEGY_NAME}  ·  Session dates {window}  ·  "
                     f"Filter: {REPORT_OUTCOME_LABELS.get(data['outcome'], 'All')}  ·  "
                     f"Generated {datetime.now(IST):%d %b %Y %H:%M} IST", 8, rgb=muted)
            win = "—" if summary["win_rate"] is None else f"{summary['win_rate']}%"
            pdf.text(left, 80, f"Entries {summary['entries']} ({summary['open']} open, {summary['closed']} closed)"
                     f"   Win rate {win}   Realised {number(summary['realized_pnl'])}   "
                     f"Open {number(summary['open_pnl'])}", 9, bold=True)
            pdf.text(left, 94, f"Total P&L (INR) {number(summary['total_pnl'])}   Points {number(summary['total_points'])}",
                     9, bold=True, rgb=tone(summary["total_pnl"]))
            return 126
        return 44

    top = start_page(True)
    pdf.text(left, top - 8, "All entries", 11, bold=True)
    top += 10
    draw_row(top, [title for title, _, _ in columns], header=True, fill_rgb=header_fill)
    top += 16
    for index, row in enumerate(data["entries"]):
        if top > _SimplePdf.HEIGHT - 44:
            top = start_page(False)
            draw_row(top, [title for title, _, _ in columns], header=True, fill_rgb=header_fill)
            top += 16
        outcome = row["outcome"]
        open_entry = outcome == "open"
        draw_row(
            top,
            [
                datetime.fromisoformat(row["session_date"]).strftime("%d %b %y"),
                row["option_type"], _report_contract(row), _report_stamp(row["entry_time"]),
                number(row["entry_price"]), number(row["target"]), number(row["stop"]),
                _report_outcome_label(row), "—" if open_entry else _report_stamp(row["exit_time"]),
                number(row["last_price"] if open_entry else row["exit_price"]),
                f"{row['pnl_points']:+,.2f}", number(row["pnl"]),
            ],
            fill_rgb=stripe if index % 2 else None,
            colors={10: tone(row["pnl_points"]), 11: tone(row["pnl"]),
                    7: green if outcome == "target" else red if outcome == "stop_loss" else ink},
        )
        top += 16
    if data["entries"]:
        draw_row(top, ["", "", "", "", "", "", "", "", "", "",
                       f"{summary['total_points']:+,.2f}", number(summary["total_pnl"])],
                 fill_rgb=total_fill, bold=True,
                 colors={10: tone(summary["total_points"]), 11: tone(summary["total_pnl"])})
        pdf.text(left, top, f"Total · {len(data['entries'])} entries", 7.5, bold=True)
        top += 16
    else:
        pdf.text(left, top + 4, "No entries match these filters.", 9, rgb=muted)
        top += 20

    if data["daily"]:
        top += 22
        if top > _SimplePdf.HEIGHT - 110:
            top = start_page(False)
        pdf.text(left, top, "Day by day", 11, bold=True)
        top += 20
        daily_columns = [("Session", 70, False), ("Entries", 50, True), ("Open", 44, True), ("Target", 48, True),
                         ("Stop loss", 56, True), ("Expired", 52, True), ("Points", 60, True), ("P&L (INR)", 78, True)]
        daily_width = sum(w for _, w, _ in daily_columns) + 8

        def daily_header(at: float) -> None:
            x = left
            pdf.fill(left - 4, at - 11, daily_width, 16, header_fill)
            for title, width, align_right in daily_columns:
                pdf.text(x + (width if align_right else 0), at, title, 7.5, bold=True, rgb=(1, 1, 1), right=align_right)
                x += width

        daily_header(top)
        top += 16
        for index, day in enumerate(data["daily"]):
            if top > _SimplePdf.HEIGHT - 44:
                top = start_page(False)
                daily_header(top)
                top += 16
            values = [day["session_date"], str(day["entries"]), str(day["open"]), str(day["targets"]),
                      str(day["stop_losses"]), str(day["expired"]), f"{day['pnl_points']:+,.2f}", number(day["pnl"])]
            if index % 2:
                pdf.fill(left - 4, top - 11, daily_width, 16, stripe)
            x = left
            for (title, width, align_right), value in zip(daily_columns, values):
                color = tone(day["pnl"]) if title in ("Points", "P&L (INR)") else ink
                pdf.text(x + (width if align_right else 0), top, value, 7.5, rgb=color, right=align_right)
                x += width
            top += 16
    return pdf.render("One lot per entry, gross before charges. For research and planning only")


TOAST_APP_ID = "KryllixTrade.App"
ALERT_FRESH_SECONDS = 600
ALERT_KIND_LABELS = {
    "entry": "Entry hit",
    "target": "Target hit",
    "stop_loss": "Stop loss hit",
    "close": "Closed at market close",
}
LIVE_MONITOR_STATE: dict[str, Any] = {"last_error": "", "last_run": ""}


def _inr(value: float) -> str:
    return f"{'-' if value < 0 else ''}₹{abs(value):,.0f}"


def _register_toast_app() -> None:
    """Registers this app's name for Windows toasts (per user, no admin rights)."""
    if os.name != "nt":
        return
    try:
        import winreg

        with winreg.CreateKey(
            winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{TOAST_APP_ID}"
        ) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            icon = ASSET_DIR / "assets" / "KryllixTrade.ico"
            if icon.is_file():
                winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))
    except OSError:
        pass


def _toast_tag(event_key: str) -> str:
    return hashlib.sha1(event_key.encode("utf-8")).hexdigest()[:32]


def _run_toast_script(script: str, env: dict[str, str]) -> bool:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        completed = subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded,
            ],
            env={**os.environ, "KRYLLIX_TOAST_APP": TOAST_APP_ID, **env},
            capture_output=True,
            timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


TOAST_PRELUDE = (
    "$ErrorActionPreference = 'Stop'\n"
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null\n"
    "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null\n"
)


def _send_windows_toast(title: str, message: str, tag: str = "") -> bool:
    """Shows a native Windows notification. Text is passed via the environment, never spliced into the script."""
    if os.name != "nt":
        return False
    _register_toast_app()
    script = (
        TOAST_PRELUDE
        + "$title = [System.Security.SecurityElement]::Escape($env:KRYLLIX_TOAST_TITLE)\n"
        "$body = [System.Security.SecurityElement]::Escape($env:KRYLLIX_TOAST_BODY)\n"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        "$xml.LoadXml(\"<toast><visual><binding template='ToastGeneric'><text>$title</text><text>$body</text></binding></visual></toast>\")\n"
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml\n"
        "if ($env:KRYLLIX_TOAST_TAG) { $toast.Tag = $env:KRYLLIX_TOAST_TAG; $toast.Group = 'kryllix' }\n"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:KRYLLIX_TOAST_APP).Show($toast)\n"
    )
    return _run_toast_script(
        script,
        {"KRYLLIX_TOAST_TITLE": title, "KRYLLIX_TOAST_BODY": message, "KRYLLIX_TOAST_TAG": tag},
    )


def _remove_windows_toasts(tags: list[str] | None) -> bool:
    """Removes this app's notifications from the Windows notification center (all, or by tag)."""
    if os.name != "nt":
        return False
    script = (
        TOAST_PRELUDE
        + "$history = [Windows.UI.Notifications.ToastNotificationManager]::History\n"
        "if ($env:KRYLLIX_TOAST_TAGS) { foreach ($tag in $env:KRYLLIX_TOAST_TAGS.Split(',')) "
        "{ $history.Remove($tag, 'kryllix', $env:KRYLLIX_TOAST_APP) } } "
        "else { $history.Clear($env:KRYLLIX_TOAST_APP) }\n"
    )
    return _run_toast_script(script, {"KRYLLIX_TOAST_TAGS": ",".join(tags or [])})


def _send_desktop_notification(title: str, message: str, tag: str = "") -> bool:
    """Shows a native notification: Windows toast, macOS Notification Center, or notify-send."""
    platform = _platform()
    if platform == "windows":
        return _send_windows_toast(title, message, tag)
    if platform == "macos":
        command = ["/usr/bin/osascript"]
        for line in (
            "on run argv",
            "display notification (item 2 of argv) with title (item 1 of argv)",
            "end run",
        ):
            command += ["-e", line]
        command += [title, message]  # passed as arguments, never spliced into the script
    else:
        command = ["notify-send", title, message]
    try:
        return subprocess.run(command, capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _dispatch_toasts(path: Path, alerts: list[dict[str, Any]]) -> None:
    def deliver() -> None:
        for alert in alerts:
            if _send_desktop_notification(alert["title"], alert["message"], _toast_tag(alert["event_key"])):
                try:
                    with connect_db(path) as db:
                        db.execute(
                            "UPDATE alerts SET delivered = 1 WHERE event_key = ?",
                            (alert["event_key"],),
                        )
                except sqlite3.Error:
                    pass

    if alerts:
        threading.Thread(target=deliver, name="windows-toast", daemon=True).start()


def dismiss_alerts(path: Path, alert_id: int | None = None) -> dict[str, Any]:
    """Hides one alert (or all). Rows are kept so a dismissed event is never announced again."""
    with connect_db(path) as db:
        if alert_id is None:
            tags = None
            cursor = db.execute("UPDATE alerts SET dismissed = 1 WHERE dismissed = 0")
        else:
            row = db.execute(
                "SELECT event_key FROM alerts WHERE alert_id = ? AND dismissed = 0", (alert_id,)
            ).fetchone()
            if row is None:
                raise RequestError("That alert was already cleared.")
            tags = [_toast_tag(row["event_key"])]
            cursor = db.execute("UPDATE alerts SET dismissed = 1 WHERE alert_id = ?", (alert_id,))
    threading.Thread(
        target=_remove_windows_toasts, args=(tags,), name="windows-toast-clear", daemon=True
    ).start()
    return {"cleared": cursor.rowcount}


def _contract_label(leg: dict[str, Any], symbol: str = "NIFTY") -> str:
    expiry = date.fromisoformat(leg["expiry"]).strftime("%d %b").upper()
    suffix = "PE" if leg["option_type"] == "PUT" else "CE"
    return f"{symbol} {expiry} {leg['strike']:g} {suffix}"


def _live_events(session_date: str, legs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every entry and exit recorded so far, each with a stable key so it is announced once."""
    events: list[dict[str, Any]] = []
    for leg in legs:
        contract = _contract_label(leg)
        side = leg["option_type"]
        for entry in leg.get("entries", []):
            sequence = entry["sequence"]
            prefix = f"{session_date}|{side}|{sequence}"
            label = f"{side} re-entry #{sequence}" if sequence > 1 else f"{side} entry"
            events.append(
                {
                    "event_key": f"{prefix}|entry",
                    "kind": "entry",
                    "option_type": side,
                    "event_time": entry["entry_time"],
                    "title": f"{STRATEGY_NAME} · {label}",
                    "message": (
                        f"{contract} sold at {entry['entry_price']:.2f}\n"
                        f"Target {leg['target']:.2f} · Stop loss {leg['stop']:.2f}"
                    ),
                }
            )
            if entry["status"] != "closed":
                continue
            reason = entry["exit_reason"]
            kind = "target" if reason == "Target" else "stop_loss" if reason == "Stop loss" else "close"
            outcome = "profit" if entry["pnl"] > 0 else "loss" if entry["pnl"] < 0 else "P&L"
            events.append(
                {
                    "event_key": f"{prefix}|exit",
                    "kind": kind,
                    "option_type": side,
                    "event_time": entry["exit_time"],
                    "title": f"{STRATEGY_NAME} · {side} {ALERT_KIND_LABELS[kind].lower()}",
                    "message": (
                        f"{contract} closed at {entry['exit_price']:.2f}\n"
                        f"{outcome.capitalize()} {_inr(entry['pnl'])} "
                        f"({entry['pnl_points']:+.2f} pts · 1 lot)"
                    ),
                }
            )
    events.sort(key=lambda item: item["event_time"])
    return events


def _record_live_alerts(
    path: Path, session_date: str, legs: list[dict[str, Any]], current: datetime
) -> None:
    """Stores new events and pops a desktop notification for the fresh ones.

    Events older than ALERT_FRESH_SECONDS (for example replayed when the app starts
    late) are kept in the history without a popup.
    """
    to_notify: list[dict[str, Any]] = []
    with connect_db(path) as db:
        enabled = _read_integration_settings(db)["desktop_alerts"]
        for event in _live_events(session_date, legs):
            cursor = db.execute(
                """
                INSERT OR IGNORE INTO alerts
                    (event_key, session_date, option_type, kind, title, message,
                     event_time, created_at, delivered)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    event["event_key"], session_date, event["option_type"], event["kind"],
                    event["title"], event["message"], event["event_time"],
                    current.isoformat(timespec="seconds"),
                ),
            )
            if not cursor.rowcount or not enabled or event["kind"] == "close":
                continue
            age = (current - datetime.fromisoformat(event["event_time"])).total_seconds()
            if age <= ALERT_FRESH_SECONDS:
                to_notify.append(event)
    _dispatch_toasts(path, to_notify)


def _recent_alerts(db: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            """
            SELECT alert_id, event_key, session_date, option_type, kind, title, message,
                   event_time, delivered
            FROM alerts WHERE dismissed = 0
            ORDER BY event_time DESC, alert_id DESC LIMIT ?
            """,
            (limit,),
        )
    ]


@_strategy_job(STRATEGY_ID)
def _live_monitor_tick(path: Path = DB_PATH, now: datetime | None = None) -> None:
    """Keeps today's live test fresh and starts it by itself once today's session exists."""
    current = (now or datetime.now(IST)).astimezone(IST)
    with connect_db(path) as db:
        row = db.execute(
            "SELECT session_date, status FROM live_tests WHERE test_id = 1"
        ).fetchone()
        enabled = _read_integration_settings(db)["desktop_alerts"]
        trading_day = _calendar_status(db, current.date())["is_trading_day"]
    if row is not None and row["status"] == "running":
        _refresh_live_test(path, current)
        return
    if (
        not enabled
        or not trading_day
        or not _live_test_can_start(current)
        or current.time() < datetime_time(9, 30)
    ):
        return
    with connect_db(path) as db:
        gap_status = _gap_check_status(db, current.date().isoformat())
    if current.time() < datetime_time(9, 30) or gap_status != "ready":
        return
    if row is not None and row["session_date"] == current.date().isoformat():
        return  # already ran or was stopped by the user today
    _start_live_test(path, create_missing=False, now=current)


def _live_monitor(stop_event: threading.Event) -> None:
    last_logged = ""
    entries_logged = ""
    orders_logged = ""
    while not stop_event.is_set():
        if _background_license_active():
            try:
                if not _strategy_enabled_at(DB_PATH, STRATEGY_ID):
                    stop_event.wait(60)
                    continue
                _live_monitor_tick()
                LIVE_MONITOR_STATE.update(
                    last_error="", last_run=datetime.now(IST).isoformat(timespec="seconds")
                )
                last_logged = ""
            except Exception as exc:  # one bad tick must not stop the monitor
                message = str(exc)
                # "no session yet" is the normal state before the morning session exists.
                if "has not been created yet" not in message:
                    LIVE_MONITOR_STATE["last_error"] = message[:300]
                    if message != last_logged:
                        last_logged = message
                        _console_log(f"Live monitor: {message}")
            try:
                _market_entries_tick()
            except Exception as exc:
                message = f"Saving entries: {exc}"
                if message != entries_logged:
                    entries_logged = message
                    _console_log(message)
            else:
                entries_logged = ""
            try:
                _dhan_orders_tick()
            except Exception as exc:
                message = f"Dhan orders: {exc}"
                if message != orders_logged:
                    orders_logged = message
                    _console_log(message)
            else:
                orders_logged = ""
        stop_event.wait(60)


def _live_test_can_start(now: datetime | None = None) -> bool:
    current = (now or datetime.now(IST)).astimezone(IST)
    return datetime_time(9, 15) <= current.time() < datetime_time(15, 30)


def _live_test_payload(db: sqlite3.Connection) -> dict[str, Any]:
    current = datetime.now(IST)
    market_open = _live_test_can_start(current)
    today = current.date().isoformat()
    gap_check_status = _gap_check_status(db, today)
    if current.time() < datetime_time(9, 30):
        gap_check_status = "waiting"
    gap_check_ready = gap_check_status == "ready"
    row = db.execute(
        "SELECT session_date, status, created_at, updated_at, legs_json FROM live_tests WHERE test_id = 1"
    ).fetchone()
    if row is None:
        return {
            "active": False,
            "status": "not_started",
            "can_start": market_open and gap_check_ready,
            "market_open": market_open,
            "gap_check_status": gap_check_status,
            "today": today,
            "legs": [],
            "snapshots": [],
            "pnl_series": [],
            "alerts": [],
            "monitor_error": LIVE_MONITOR_STATE["last_error"],
            "candles": {},
        }
    legs = json.loads(row["legs_json"])
    snapshots = [
        {
            "recorded_at": item["recorded_at"],
            "pnl": item["pnl"],
            "prices": json.loads(item["prices_json"]),
        }
        for item in db.execute(
            """
            SELECT recorded_at, pnl, prices_json FROM live_test_snapshots
            WHERE test_id = 1 ORDER BY id DESC LIMIT 500
            """
        )
    ]
    snapshots.reverse()
    candles: dict[str, list[dict[str, Any]]] = {}
    for leg in legs:
        candles[leg["option_type"]] = [
            {
                "timestamp": item["timestamp"],
                "time": datetime.fromtimestamp(
                    item["timestamp"], timezone.utc
                ).astimezone(IST).isoformat(timespec="seconds"),
                "open": item["open"],
                "high": item["high"],
                "low": item["low"],
                "close": item["close"],
                "volume": item["volume"],
            }
            for item in db.execute(
                """
                SELECT timestamp, open, high, low, close, volume
                FROM live_test_candles
                WHERE test_id = 1 AND security_id = ?
                ORDER BY timestamp
                """,
                (leg["security_id"],),
            )
        ]
    by_security = {leg["security_id"]: candles[leg["option_type"]] for leg in legs}
    return {
        "active": row["status"] == "running",
        "session_date": row["session_date"],
        "status": row["status"],
        "can_start": (
            (row["status"] != "running" or row["session_date"] != today)
            and market_open
            and gap_check_ready
        ),
        "market_open": market_open,
        "gap_check_status": gap_check_status,
        "today": today,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "legs": legs,
        "snapshots": snapshots,
        "pnl_series": _live_pnl_series(legs, by_security),
        "alerts": [
            alert for alert in _recent_alerts(db, 30)
            if alert["session_date"] == row["session_date"]
            and not alert["event_key"].startswith("stock|")
        ],
        "monitor_error": LIVE_MONITOR_STATE["last_error"],
        "entry_start_time": _read_strategy_settings(db)["entry_start_time"],
        "candles": candles,
    }


@_strategy_job(STRATEGY_ID)
def _start_live_test(
    path: Path = DB_PATH,
    *,
    create_missing: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(IST)).astimezone(IST)
    if not _live_test_can_start(now):
        raise RequestError("Start today's live test during market hours (9:15 AM–3:30 PM IST).")
    if now.time() < datetime_time(9, 30):
        raise RequestError(
            "The live test starts after the 09:15–09:30 gap check is complete."
        )
    session_date = now.date()
    with connect_db(path) as db:
        _require_trading_day(db, session_date, "live test")
    preview = _get_session_preview(path, session_date.isoformat())
    if preview is None:
        with connect_db(path) as db:
            saved = db.execute(
                "SELECT 1 FROM trade_sessions WHERE session_date = ? AND status = 'complete'",
                (session_date.isoformat(),),
            ).fetchone()
        if saved is None:
            if not create_missing:
                raise RequestError("Today's session has not been created yet.")
            created = create_next_trade_session(path, now)
            if created["session_date"] != session_date.isoformat():
                raise RequestError("Dhan could not prepare today's session for a live test.")
            preview = _get_session_preview(path, session_date.isoformat())
    with connect_db(path) as db:
        dashboard = _build_dashboard(
            db, session_date, preview=preview, preview_history=_list_session_previews(path)
        )
        if any(
            scenario["status"] in {"not_recorded", "pending", "failed"}
            for scenario in dashboard["gap_scenarios"].values()
        ):
            raise RequestError(
                "The 09:15–09:30 gap check is not complete. Wait for the regenerated setup before starting."
            )
        legs = []
        for option_type in ("PUT", "CALL"):
            recommendation = dashboard["active_recommendations"][option_type]
            if recommendation is None or not recommendation.get("security_id"):
                continue
            level = recommendation["levels"]
            legs.append(
                {
                    "option_type": option_type,
                    "expiry": recommendation["expiry"],
                    "strike": recommendation["strike"],
                    "security_id": recommendation["security_id"],
                    "entry": level["entry"],
                    "target": level["target"],
                    "stop": level["stop_loss"],
                    "main_stop": level["main_stop"],
                    "trailing_stop": level["trailing_stop"],
                    "gap_generated": _is_gap_generated(dashboard, option_type),
                    "status": "waiting",
                    "entry_price": None,
                    "entry_time": None,
                    "exit_price": None,
                    "exit_time": None,
                    "exit_reason": "",
                    "last_price": recommendation.get("last_price"),
                    "last_observed_at": None,
                    "pnl": 0.0,
                    "pnl_points": 0.0,
                }
            )
    if not legs:
        raise RequestError("Today's saved or previewed session has no qualifying options to test.")
    lot_sizes = _resolve_contract_lot_sizes(
        path,
        [{**leg, "session_date": session_date.isoformat()} for leg in legs],
    )
    for leg in legs:
        leg["lot_size"] = lot_sizes[str(leg["security_id"])]
    created_at = now.isoformat(timespec="seconds")
    with connect_db(path) as db:
        db.execute(
            """
            INSERT INTO live_tests (test_id, session_date, status, created_at, updated_at, legs_json)
            VALUES (1, ?, 'running', ?, ?, ?)
            ON CONFLICT(test_id) DO UPDATE SET
                session_date = excluded.session_date, status = 'running',
                created_at = excluded.created_at, updated_at = excluded.updated_at,
                legs_json = excluded.legs_json
            """,
            (session_date.isoformat(), created_at, created_at, json.dumps(legs)),
        )
        db.execute("DELETE FROM live_test_snapshots WHERE test_id = 1")
        db.execute("DELETE FROM live_test_candles WHERE test_id = 1")
    try:
        return _refresh_live_test(path, now)
    except (DhanApiError, RequestError) as exc:
        with connect_db(path) as db:
            result = _live_test_payload(db)
        result["refresh_error"] = str(exc)
        return result


def _live_quote(chain: dict[str, Any], leg: dict[str, Any]) -> float:
    strike_data = next(
        (
            value
            for key, value in chain.items()
            if math.isclose(float(key), float(leg["strike"]), abs_tol=0.001)
        ),
        None,
    )
    quote = strike_data.get("pe" if leg["option_type"] == "PUT" else "ce") if isinstance(strike_data, dict) else None
    if not isinstance(quote, dict) or quote.get("last_price") is None:
        raise DhanApiError(
            f"Dhan returned no live {leg['option_type']} quote for strike {leg['strike']:g}."
        )
    try:
        price = float(quote["last_price"])
    except (TypeError, ValueError) as exc:
        raise DhanApiError("Dhan returned an invalid live option price.") from exc
    if not math.isfinite(price) or price < 0:
        raise DhanApiError("Dhan returned an invalid live option price.")
    return price


def _with_live_quote(
    candles: list[dict[str, Any]],
    price: float,
    current: datetime,
    *,
    previous_price: float | None = None,
) -> list[dict[str, Any]]:
    """Fold the latest quote into its candle without reusing a stale candle close."""
    minute = current.replace(second=0, microsecond=0)
    minute_ts = int(minute.timestamp())
    if candles and candles[-1]["timestamp"] >= minute_ts:
        last = dict(candles[-1])
        last["high"] = max(last["high"], price)
        last["low"] = min(last["low"], price)
        last["close"] = price
        return [*candles[:-1], last]
    open_price = previous_price if previous_price is not None else price
    return [
        *candles,
        {
            "timestamp": minute_ts,
            "time": minute.isoformat(timespec="seconds"),
            "open": open_price,
            "high": max(open_price, price),
            "low": min(open_price, price),
            "close": price,
            "volume": 0,
        },
    ]


def _stored_live_candles(db: sqlite3.Connection, security_id: str) -> list[dict[str, Any]]:
    return [
        {
            "timestamp": row["timestamp"],
            "time": datetime.fromtimestamp(row["timestamp"], timezone.utc)
            .astimezone(IST)
            .isoformat(timespec="seconds"),
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
            "volume": row["volume"],
        }
        for row in db.execute(
            """
            SELECT timestamp, open, high, low, close, volume FROM live_test_candles
            WHERE test_id = 1 AND security_id = ? ORDER BY timestamp
            """,
            (security_id,),
        )
    ]


def _apply_simulation(leg: dict[str, Any], simulation: dict[str, Any], market_closed: bool) -> None:
    leg.update(
        status="closed" if market_closed and simulation["status"] != "open" else simulation["status"],
        entries=simulation["entries"],
        entry_count=simulation["entry_count"],
        entry_price=simulation["entry_price"],
        entry_time=simulation["entry_time"],
        exit_price=simulation["exit_price"],
        exit_time=simulation["exit_time"],
        exit_reason=simulation["exit_reason"],
        pnl_points=simulation["pnl_points"],
        pnl=simulation["pnl"],
    )
    if market_closed and leg["status"] == "not_entered":
        leg["status"] = "closed"


def _live_pnl_series(
    legs: list[dict[str, Any]], candles: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Minute-by-minute day P&L rebuilt from the recorded entries and candles."""
    timeline = sorted({item["timestamp"] for series in candles.values() for item in series})
    prices = {
        security_id: {item["timestamp"]: item["close"] for item in series}
        for security_id, series in candles.items()
    }
    parsed = []
    for leg in legs:
        for entry in leg.get("entries", []):
            parsed.append(
                (
                    str(leg["security_id"]),
                    datetime.fromisoformat(entry["entry_time"]).timestamp(),
                    datetime.fromisoformat(entry["exit_time"]).timestamp() if entry.get("exit_time") else None,
                    entry,
                )
            )
    series = []
    last_price: dict[str, float] = {}
    for timestamp in timeline:
        for security_id, by_time in prices.items():
            if timestamp in by_time:
                last_price[security_id] = by_time[timestamp]
        total = 0.0
        for security_id, started, ended, entry in parsed:
            if timestamp < started:
                continue
            if ended is not None and timestamp >= ended:
                total += entry["pnl"]
            elif security_id in last_price:
                total += (entry["entry_price"] - last_price[security_id]) * entry["lot_size"]
        series.append(
            {
                "recorded_at": datetime.fromtimestamp(timestamp, timezone.utc)
                .astimezone(IST)
                .isoformat(timespec="seconds"),
                "pnl": round(total, 2),
            }
        )
    return series


LIVE_TEST_LOCK = threading.Lock()


@_strategy_job(STRATEGY_ID)
def _refresh_live_test(
    path: Path = DB_PATH, current: datetime | None = None
) -> dict[str, Any]:
    with LIVE_TEST_LOCK:
        return _refresh_live_test_locked(path, current)


def _refresh_live_test_locked(
    path: Path, current: datetime | None
) -> dict[str, Any]:
    with connect_db(path) as db:
        row = db.execute(
            "SELECT session_date, status, legs_json FROM live_tests WHERE test_id = 1"
        ).fetchone()
        if row is None:
            return _live_test_payload(db)
        if row["status"] != "running":
            return _live_test_payload(db)
        legs = json.loads(row["legs_json"])
        credentials = _ensure_dhan_credentials(db)
    if credentials is None:
        raise RequestError("Authorize Dhan before refreshing the live paper test.")
    api = DhanApi(credentials)
    chains: dict[str, dict[str, Any]] = {}
    for expiry in sorted({leg["expiry"] for leg in legs}):
        if chains:
            time.sleep(3.05)
        chains[expiry] = _option_chain(api, int(DEFAULT_SETTINGS["underlying_security_id"]), date.fromisoformat(expiry))

    current = (current or datetime.now(IST)).astimezone(IST)
    now = current.isoformat(timespec="seconds")
    session_day = date.fromisoformat(row["session_date"])
    candle_end = current if current.date() == session_day else datetime.combine(
        session_day, datetime_time(15, 30), IST
    )
    live_candles: dict[str, list[dict[str, Any]]] = {}
    chart_errors: list[str] = []
    requested_security_ids: set[str] = set()
    for leg in legs:
        security_id = leg["security_id"]
        if security_id in requested_security_ids:
            continue
        if requested_security_ids:
            time.sleep(0.21)
        requested_security_ids.add(security_id)
        try:
            # Always replay from the 9:15 open, so entries before the test started are not missed.
            live_candles[security_id] = _dhan_intraday_option_bars(
                api,
                security_id,
                session_day,
                session_day,
                end_time=candle_end,
            ).get(session_day, [])
        except DhanApiError as exc:
            chart_errors.append(f"{leg['option_type']} chart: {exc}")

    market_closed = current.date() != session_day or current.time() >= datetime_time(15, 30)
    with connect_db(path) as db:
        entry_start = _parse_entry_start(_read_strategy_settings(db)["entry_start_time"])
        for leg in legs:
            if leg["security_id"] not in live_candles:
                live_candles[leg["security_id"]] = _stored_live_candles(db, leg["security_id"])
    total_pnl = 0.0
    prices = []
    for leg in legs:
        previous_price = None
        previous_observed_at = leg.get("last_observed_at")
        if previous_observed_at and leg.get("last_price") is not None:
            previous_observed = datetime.fromisoformat(previous_observed_at).astimezone(IST)
            quote_age = (current - previous_observed).total_seconds()
            if 0 < quote_age <= 120:
                previous_price = float(leg["last_price"])
        price = _live_quote(chains[leg["expiry"]], leg)
        leg["last_price"] = price
        leg["last_observed_at"] = now
        candles = live_candles[leg["security_id"]]
        simulated = candles if market_closed else _with_live_quote(
            candles, price, current, previous_price=previous_price
        )
        _apply_simulation(
            leg,
            _simulate_short_option_intraday(
                simulated,
                entry=leg["entry"],
                target=leg["target"],
                stop=leg["stop"],
                lot_size=leg["lot_size"],
                mark_price=price,
                session_over=market_closed,
                close_reason="Market close",
                entry_start=_record_entry_start(leg, entry_start),
            ),
            market_closed,
        )
        total_pnl += leg["pnl"]
        prices.append(
            {"option_type": leg["option_type"], "price": price, "pnl": round(leg["pnl"], 2)}
        )
    status = "complete" if market_closed else "running"
    with connect_db(path) as db:
        for leg in legs:
            for candle in live_candles.get(leg["security_id"], []):
                db.execute(
                    """
                    INSERT OR REPLACE INTO live_test_candles
                        (test_id, security_id, option_type, timestamp, open, high, low,
                         close, volume)
                    VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        leg["security_id"],
                        leg["option_type"],
                        candle["timestamp"],
                        candle["open"],
                        candle["high"],
                        candle["low"],
                        candle["close"],
                        candle["volume"],
                    ),
                )
        db.execute(
            "UPDATE live_tests SET status = ?, updated_at = ?, legs_json = ? WHERE test_id = 1",
            (status, now, json.dumps(legs)),
        )
        db.execute(
            """
            INSERT INTO live_test_snapshots (test_id, recorded_at, pnl, prices_json)
            VALUES (1, ?, ?, ?)
            """,
            (now, round(total_pnl, 2), json.dumps(prices)),
        )
    _record_live_alerts(path, row["session_date"], legs, current)
    with connect_db(path) as db:
        result = _live_test_payload(db)
        if chart_errors:
            result["chart_error"] = "; ".join(chart_errors)
        return result


def save_dhan_credentials(db: sqlite3.Connection, payload: dict[str, Any]) -> None:
    client_id = str(payload.get("client_id") or "").strip()
    if not client_id.isdigit():
        raise RequestError("Dhan client ID must contain only digits.")
    try:
        existing = _load_dhan_credentials(db)
    except RequestError:
        existing = None
    if existing and existing.get("client_id") != client_id:
        existing = None
    existing = existing or {}

    def field(name: str) -> str:
        return str(payload.get(name) or "").strip() or existing.get(name, "")

    api_key = field("api_key")
    api_secret = field("api_secret")
    pin = field("pin")
    totp_secret = field("totp_secret")
    if pin and not re.fullmatch(r"\d{4,8}", pin):
        raise RequestError("Dhan PIN must be 4 to 8 digits.")
    if totp_secret:
        totp_secret = _normalize_totp_secret(totp_secret)
    if bool(pin) != bool(totp_secret):
        raise RequestError(
            "Enter both the Dhan PIN and the TOTP secret to enable automatic authorization."
        )
    auto_authorization = bool(pin and totp_secret)
    if not auto_authorization or api_key or api_secret:
        if (
            not api_key
            or len(api_key) > 512
            or re.search(r"[\x00-\x20\x7f]", api_key)
        ):
            raise RequestError("Enter a valid Dhan API key.")
        if (
            not api_secret
            or len(api_secret) > 2048
            or re.search(r"[\x00-\x20\x7f]", api_secret)
        ):
            raise RequestError("Enter a valid Dhan API secret.")
    credentials = {"client_id": client_id}
    if api_key:
        credentials.update(api_key=api_key, api_secret=api_secret)
    if auto_authorization:
        credentials.update(pin=pin, totp_secret=totp_secret)
    if all(existing.get(name) == value for name, value in credentials.items()):
        for name in ("access_token", "access_token_expiry"):
            if name in existing:
                credentials[name] = existing[name]
    _save_dhan_credentials(db, credentials)


def _automation_status(db: sqlite3.Connection, now: datetime | None = None) -> dict[str, Any]:
    current = (now or datetime.now(IST)).astimezone(IST)
    strategy_settings = _read_strategy_settings(db)
    cutoff = _parse_session_cutoff(strategy_settings["session_cutoff_time"])
    holidays = {
        date.fromisoformat(row["holiday_date"])
        for row in db.execute("SELECT holiday_date FROM holidays")
    }
    scheduled_dates = _scheduled_session_dates(current, holidays, cutoff)
    preferred = scheduled_dates[0]
    last_session = db.execute(
        """
        SELECT session_date, data_as_of, created_at, status, error_message
        FROM trade_sessions ORDER BY session_date DESC LIMIT 1
        """
    ).fetchone()
    if last_session and last_session["status"] == "complete":
        saved_date = date.fromisoformat(last_session["session_date"])
        if saved_date > current.date() or (
            saved_date == current.date() and current.time() < cutoff
        ):
            preferred = saved_date
    session_for_next = db.execute(
        """
        SELECT session_date, data_as_of, created_at, status, error_message
        FROM trade_sessions WHERE session_date = ?
        """,
        (preferred.isoformat(),),
    ).fetchone()
    credentials = _load_dhan_credentials(db)
    auto_authorization = _dhan_auto_authorization_configured(credentials)
    configured = bool(
        credentials
        and credentials.get("client_id")
        and (
            auto_authorization
            or (credentials.get("api_key") and credentials.get("api_secret"))
        )
    )
    token_valid = _dhan_token_is_valid(credentials, current)
    is_market_day = current.weekday() < 5 and current.date() not in holidays
    session_calendar = _calendar_status(db, preferred)
    return {
        "credentials_configured": configured,
        "session_calendar": session_calendar,
        "desktop_alerts": _read_integration_settings(db)["desktop_alerts"],
        "auto_authorization": auto_authorization,
        "session_building": SESSION_LOCK.locked(),
        "auto_authorization_error": DHAN_TOKEN_STATE["last_error"],
        "access_token_valid": token_valid,
        "access_token_expiry": (
            credentials.get("access_token_expiry", "") if credentials else ""
        ),
        "preferred_session_date": preferred.isoformat(),
        "cutoff_reached": current.time() >= cutoff,
        "session_cutoff_time": cutoff.strftime("%H:%M"),
        "auto_generate_session": strategy_settings["auto_generate_session"],
        "auto_save_session": strategy_settings["auto_save_session"],
        "is_market_day": is_market_day,
        "can_create_session": (
            configured
            and session_calendar["is_trading_day"]
            and not SESSION_LOCK.locked()
            and (token_valid or auto_authorization)
            and scheduled_dates is not None
            and not (session_for_next and session_for_next["status"] == "complete")
        ),
        "morning_catch_up": (
            current.time() < SESSION_MORNING_CUTOFF and current.time() < cutoff
        ),
        "current_ist": current.isoformat(timespec="minutes"),
        "cutoff_ist": cutoff.strftime("%H:%M"),
        "latest_session": dict(last_session) if last_session else None,
        "session_for_next": dict(session_for_next) if session_for_next else None,
    }


def _console_log(message: str) -> None:
    if sys.stdout is not None:
        print(message)


@_strategy_job(STRATEGY_ID)
def _session_scheduler_tick(
    path: Path = DB_PATH, current: datetime | None = None
) -> None:
    """Generates (and optionally saves) the session that is due, whenever it is missing.

    There is no time-of-day gate: after the cutoff the next session is due, and if the
    app was off at the cutoff the missing session is generated as soon as it is running
    and Dhan is authorised again. A generated preview is saved automatically only when
    "auto save" is on; otherwise it waits for the user's confirmation.
    """
    current = (current or datetime.now(IST)).astimezone(IST)
    try:
        _refresh_gap_scenarios(path, current)
    except Exception as exc:  # the gap scheduler retries; session creation must still run
        _console_log(f"Gap check: {exc}")
    with connect_db(path) as db:
        strategy = _read_strategy_settings(db)
        cutoff = _parse_session_cutoff(strategy["session_cutoff_time"])
        holidays = {
            date.fromisoformat(row["holiday_date"])
            for row in db.execute("SELECT holiday_date FROM holidays")
        }
        trade_date = _scheduled_session_dates(current, holidays, cutoff)[0]
        row = db.execute(
            "SELECT status FROM trade_sessions WHERE session_date = ?",
            (trade_date.isoformat(),),
        ).fetchone()
        if row is not None and row["status"] == "complete":
            _ensure_gap_scenario_rows(db, trade_date.isoformat(), current)
            if not strategy["auto_generate_session"]:
                return
            return
        if not strategy["auto_generate_session"]:
            return
        try:
            credentials = _ensure_dhan_credentials(db, current)
        except RequestError:
            credentials = None
    session_date = trade_date.isoformat()
    if _get_session_preview(path, session_date) is None:
        if not _dhan_token_is_valid(credentials, current):
            _record_automation_event(
                path, "cutoff", "session_generated", "failed",
                "Waiting for a valid Dhan token; the session will be generated once Dhan is authorised.",
                session_date=session_date, now=current,
            )
            return
        key = _session_state_key(path, session_date)
        with SESSION_PREVIEW_LOCK:
            attempted = SESSION_LAST_ATTEMPT.get(key)
            if attempted and (current - attempted).total_seconds() < SESSION_RETRY_MINUTES * 60:
                return
            SESSION_LAST_ATTEMPT[key] = current
        try:
            result = create_next_trade_session(path, current, trigger="automatic")
        except Exception as exc:
            with SESSION_PREVIEW_LOCK:
                SESSION_LAST_ERROR[key] = str(exc)[:500]
            _console_log(f"Automatic Dhan session preview failed: {exc}")
            return
        with SESSION_PREVIEW_LOCK:
            SESSION_LAST_ERROR.pop(key, None)
        _console_log(
            f"Prepared unsaved Dhan session preview for {result['session_date']} "
            f"using market data through {result.get('data_as_of', current.date())}."
        )
        if result.get("holding_stop_warning"):
            _console_log(
                f"Open holding TSL refresh needs attention: {result['holding_stop_warning']}"
            )
    if strategy["auto_save_session"] and _get_session_preview(path, session_date) is not None:
        try:
            saved = save_next_trade_session(path, session_date, trigger="automatic")
        except (RequestError, sqlite3.Error, OSError, ValueError) as exc:
            _record_automation_event(
                path, "cutoff", "session_saved", "failed", str(exc)[:300],
                session_date=session_date, now=current,
            )
            raise
        _console_log(f"Automatically saved the Dhan session for {saved['session_date']}.")


def _gap_scheduler(stop_event: threading.Event) -> None:
    """Runs the first-15-minute gap check on its own short cadence.

    It must not share the session scheduler's thread: that one refreshes the license over
    the network and sleeps 30 seconds between passes, which delayed the check past the
    configured time. The license state is read from the session scheduler's cache.
    """
    last_logged = ""
    while not stop_event.is_set():
        if _license_snapshot()["active"]:
            try:
                if _strategy_enabled_at(DB_PATH, STRATEGY_ID):
                    _refresh_gap_scenarios()
                    _refresh_missed_gap_scenarios()
                last_logged = ""
            except Exception as exc:  # the check must keep retrying until it succeeds
                message = f"Gap check: {exc}"
                if message != last_logged:
                    last_logged = message
                    _console_log(message)
        stop_event.wait(GAP_SCHEDULER_SECONDS)


def _background_license_active() -> bool:
    """The scheduler loops must outlive any error, including a failed license check."""
    try:
        return bool(_refresh_license_status()["active"])
    except Exception as exc:
        _console_log(f"License check failed: {exc}")
        return False


def _session_scheduler(stop_event: threading.Event) -> None:
    last_logged = ""
    while not stop_event.is_set():
        if not _background_license_active():
            stop_event.wait(30)
            continue
        try:
            if _strategy_enabled_at(DB_PATH, STRATEGY_ID):
                _session_scheduler_tick()
            last_logged = ""
        except Exception as exc:  # a missed run must be retried, never end this loop
            message = f"Automatic Dhan session creation failed: {exc}"
            if message != last_logged:
                last_logged = message
                _console_log(message)
        stop_event.wait(30)


def _dhan_token_scheduler(stop_event: threading.Event) -> None:
    last_logged = ""
    while not stop_event.is_set():
        if _background_license_active():
            try:
                with STRATEGY_ACTIVITY_LOCK, connect_db() as db:
                    credentials = _load_dhan_credentials(db)
                    renewed = (
                        any(_strategy_enabled(db, strategy_id) for strategy_id in STRATEGY_NAMES)
                        and _dhan_auto_authorization_configured(credentials)
                        and not _dhan_token_is_valid(
                            credentials, datetime.now(IST) + DHAN_TOKEN_REFRESH_MARGIN
                        )
                    )
                    if renewed:
                        _ensure_dhan_credentials(db)
                        _console_log("Dhan access token renewed automatically.")
                last_logged = ""
            except Exception as exc:
                if str(exc) != last_logged:
                    last_logged = str(exc)
                    _console_log(str(exc))
        stop_event.wait(DHAN_TOKEN_CHECK_SECONDS)


def _holiday_scheduler(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        if not _background_license_active():
            stop_event.wait(60)
            continue
        try:
            with connect_db() as db:
                last_sync = _read_integration_settings(db)["holiday_last_sync_at"]
            due = not last_sync
            if last_sync:
                try:
                    synced_at = datetime.fromisoformat(last_sync)
                    due = datetime.now(IST) - synced_at >= HOLIDAY_SYNC_INTERVAL
                except ValueError:
                    due = True
            if due:
                result = sync_holidays()
                _console_log(
                    f"Refreshed {result['count']} holidays from {result['source']}."
                )
        except Exception as exc:
            _console_log(f"Automatic holiday refresh failed: {exc}")
            stop_event.wait(300)
            continue
        stop_event.wait(3600)


class HolidayTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join(part for part in self._cell if part))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


class HolidayRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        request: urllib.request.Request,
        response: Any,
        code: int,
        message: str,
        headers: Any,
        new_url: str,
    ) -> urllib.request.Request | None:
        _validate_holiday_source_url(new_url, resolve_host=True)
        return super().redirect_request(request, response, code, message, headers, new_url)


def _holiday_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        pass
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d %b %Y", "%d %B %Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _json_holiday_rows(payload: Any) -> list[tuple[str, str]]:
    if isinstance(payload, dict) and isinstance(payload.get("CM"), list):
        pending: list[Any] = list(payload["CM"])
    else:
        pending = [payload]
    date_keys = {"date", "holidaydate", "tradingdate", "tradingholidaydate"}
    description_keys = {"description", "holiday", "name", "occasion"}
    found: dict[str, str] = {}
    visited = 0
    while pending:
        value = pending.pop()
        visited += 1
        if visited > 100_000:
            raise RequestError("The holiday API response contains too many records.")
        if isinstance(value, list):
            pending.extend(value)
            continue
        if not isinstance(value, dict):
            continue
        normalized = {
            re.sub(r"[_-]", "", str(key)).lower(): item
            for key, item in value.items()
        }
        holiday_date = next(
            (_holiday_date(normalized[key]) for key in date_keys if key in normalized),
            None,
        )
        if holiday_date:
            description = next(
                (
                    item.strip()
                    for key, item in normalized.items()
                    if key in description_keys and isinstance(item, str) and item.strip()
                ),
                "NSE trading holiday",
            )
            found[holiday_date] = description[:160]
            if len(found) > 5000:
                raise RequestError("The holiday API returned more than 5,000 holiday dates.")
            continue
        pending.extend(value.values())
    if not found:
        raise RequestError(
            "The holiday API response did not contain supported trading-date fields."
        )
    return sorted(found.items())


def _parse_holiday_content(content: bytes, content_type: str) -> list[tuple[str, str]]:
    text = content.decode("utf-8-sig", errors="replace")
    if "json" in content_type.lower() or text.lstrip().startswith(("{", "[")):
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise RequestError("The holiday API returned invalid JSON.") from exc
        return _json_holiday_rows(payload)

    parser = HolidayTableParser()
    parser.feed(text)
    matches: dict[str, str] = {}
    for row in parser.rows:
        for cell in row:
            holiday_date = _holiday_date(cell)
            if holiday_date:
                description = next(
                    (item for item in row if item != cell and item.strip()),
                    "NSE trading holiday",
                )
                matches[holiday_date] = description[:160]
                break
    if not matches:
        raise RequestError(
            "The holiday page did not contain a readable date table. Use a JSON API URL or add dates manually."
        )
    return sorted(matches.items())


def fetch_holidays(source_url: str) -> list[tuple[str, str]]:
    source_url = _validate_holiday_source_url(source_url, resolve_host=True)
    parsed = urlparse(source_url)
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    )
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(CookieJar()),
        HolidayRedirectHandler(),
    )
    nse_api = (
        (parsed.hostname or "").lower() in {"nseindia.com", "www.nseindia.com"}
        and parsed.path.startswith("/api/")
    )
    if nse_api:
        page_request = urllib.request.Request(
            HOLIDAY_CALENDAR_PAGE,
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        try:
            with opener.open(page_request, timeout=20) as response:
                response.read(MAX_HOLIDAY_RESPONSE_BYTES + 1)
        except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
            raise RequestError(f"Could not initialize the NSE holiday API session: {exc}") from exc

    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
    }
    if nse_api:
        headers["Referer"] = HOLIDAY_CALENDAR_PAGE
        headers["Origin"] = "https://www.nseindia.com"
    request = urllib.request.Request(source_url, headers=headers)
    try:
        with opener.open(request, timeout=20) as response:
            content = response.read(MAX_HOLIDAY_RESPONSE_BYTES + 1)
            content_type = response.headers.get("Content-Type", "")
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise RequestError(f"Could not fetch holiday data: {exc}") from exc
    if len(content) > MAX_HOLIDAY_RESPONSE_BYTES:
        raise RequestError("The holiday source response exceeded the 2 MB limit.")
    return _parse_holiday_content(content, content_type)


def sync_holidays(path: Path = DB_PATH) -> dict[str, Any]:
    with connect_db(path) as db:
        source_url = _read_integration_settings(db)["holiday_source_url"]
    holidays = fetch_holidays(source_url)
    hostname = (urlparse(source_url).hostname or "custom source").lower()
    source = f"API: {hostname}"
    synced_at = datetime.now(IST).isoformat(timespec="seconds")
    with connect_db(path) as db:
        if _read_integration_settings(db)["holiday_source_url"] != source_url:
            raise RequestError("The holiday source changed during refresh. Please retry.")
        db.execute(
            """
            DELETE FROM holidays
            WHERE source = 'NSE' OR source = 'Workbook 2026' OR source LIKE 'API: %'
            """
        )
        db.executemany(
            """
            INSERT INTO holidays (holiday_date, description, source)
            VALUES (?, ?, ?)
            ON CONFLICT(holiday_date) DO UPDATE SET
                description = excluded.description,
                source = excluded.source
            """,
            [(holiday_date, description, source) for holiday_date, description in holidays],
        )
        db.execute(
            """
            INSERT INTO settings (key, value) VALUES ('holiday_last_sync_at', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (json.dumps(synced_at),),
        )
    return {"ok": True, "count": len(holidays), "source": source, "synced_at": synced_at}


def _json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > 100_000:
            raise RequestError("Request body must be between 1 byte and 100 KB.")
        payload = json.loads(handler.rfile.read(length))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RequestError("Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise RequestError("Request body must be a JSON object.")
    return payload


def _create_database_backup(path: Path | None = None) -> Path:
    database_path = path or DB_PATH
    descriptor, filename = tempfile.mkstemp(prefix="kryllix-backup-", suffix=".sqlite3")
    os.close(descriptor)
    backup_path = Path(filename)
    try:
        with connect_db(database_path) as source, sqlite3.connect(
            backup_path, factory=ClosingConnection
        ) as backup:
            source.backup(backup)
            for table in ("dhan_credentials", "app_license"):
                exists = backup.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (table,),
                ).fetchone()
                if exists:
                    backup.execute(f'DELETE FROM "{table}"')
    except sqlite3.Error as exc:
        backup_path.unlink(missing_ok=True)
        raise RequestError(f"Could not create the database backup: {exc}") from exc
    return backup_path


def _validate_backup_database(path: Path) -> None:
    required_columns = {
        "settings": {"key", "value"},
        "daily_bars": {"session_date", "high", "low"},
        "holidays": {"holiday_date", "description", "source"},
        "option_quotes": {
            "expiry", "option_type", "strike", "high_2d", "low_2d",
            "open_interest", "updated_at",
        },
        "dhan_credentials": {"credential_id", "encrypted_payload", "updated_at"},
        "trade_sessions": {
            "session_date", "data_as_of", "created_at", "status",
            "error_message", "expiries_json",
        },
        "session_option_quotes": {
            "session_date", "expiry", "option_type", "strike", "security_id",
            "last_price", "high_2d", "low_2d", "open_interest", "updated_at",
        },
    }
    try:
        with sqlite3.connect(path, factory=ClosingConnection) as db:
            integrity = db.execute("PRAGMA quick_check").fetchall()
            if not integrity or any(row[0] != "ok" for row in integrity):
                raise RequestError("The selected backup failed its SQLite integrity check.")
            for table, columns in required_columns.items():
                found = {
                    row[1]
                    for row in db.execute(f'PRAGMA table_info("{table}")')
                }
                if not columns.issubset(found):
                    raise RequestError(
                        "The selected file is not a compatible Kryllix Trade backup."
                    )
            strategy_settings = {
                row[1] for row in db.execute('PRAGMA table_info("strategy_settings")')
            }
            if strategy_settings and not {"strategy_id", "key", "value"}.issubset(
                strategy_settings
            ):
                raise RequestError(
                    "The selected file has incompatible strategy settings."
                )
            license_columns = {
                row[1] for row in db.execute('PRAGMA table_info("app_license")')
            }
            if license_columns and not {
                "license_id", "encrypted_payload", "updated_at"
            }.issubset(license_columns):
                raise RequestError("The selected file has incompatible license data.")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise RequestError("The selected backup contains invalid related records.")
            db.execute("DELETE FROM dhan_credentials")
            if license_columns:
                db.execute("DELETE FROM app_license")
    except sqlite3.Error as exc:
        raise RequestError(f"The selected file is not a valid Kryllix Trade backup: {exc}") from exc


def _restore_database_backup(
    payload: bytes, path: Path | None = None
) -> dict[str, Any]:
    if not payload or len(payload) > MAX_BACKUP_BYTES:
        raise RequestError("Choose a backup file smaller than 100 MB.")
    if not payload.startswith(b"SQLite format 3\x00"):
        raise RequestError("The selected file is not a SQLite backup.")
    database_path = path or DB_PATH
    database_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, filename = tempfile.mkstemp(
        prefix="kryllix-restore-", suffix=".sqlite3", dir=database_path.parent
    )
    staged_path = Path(filename)
    try:
        with os.fdopen(descriptor, "wb") as staged:
            staged.write(payload)
        _validate_backup_database(staged_path)
        with sqlite3.connect(
            staged_path, factory=ClosingConnection
        ) as source, connect_db(database_path) as target:
            source.backup(target)
        initialize_db(database_path)
        database_file = str(database_path.expanduser().resolve())
        with SESSION_PREVIEW_LOCK:
            for key in [
                key for key in SESSION_PREVIEWS if key[0] == database_file
            ]:
                SESSION_PREVIEWS.pop(key, None)
                SESSION_LAST_ATTEMPT.pop(key, None)
                SESSION_LAST_ERROR.pop(key, None)
        return {"ok": True, "credentials_included": False}
    except sqlite3.Error as exc:
        raise RequestError(f"Could not restore the selected database backup: {exc}") from exc
    finally:
        staged_path.unlink(missing_ok=True)


DHAN_AUTH_PENDING_SINCE: float | None = None
DHAN_AUTH_PENDING_LOCK = threading.Lock()
DHAN_CALLBACK_SERVER: ThreadingHTTPServer | None = None
DHAN_CALLBACK_THREAD: threading.Thread | None = None
DHAN_CALLBACK_LOCK = threading.Lock()
APP_SHUTDOWN_TOKEN: str | None = None
_APP_MUTEX_HANDLE: Any | None = None


STOCK_STRATEGY_ID = stock.STRATEGY_ID
STOCK_STRATEGY_NAME = stock.STRATEGY_NAME
STOCK_UNIVERSE_URLS = {
    "nifty50": "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
}
STOCK_WARMUP_DAYS = 7
STOCK_TICK_SECONDS = 10
STOCK_RANK_RETRY_SECONDS = 120
STOCK_MASTER_RETRY_SECONDS = 3600
STOCK_SELECTION_DELAY_SECONDS = 15
STOCK_BACKTEST_MAX_DAYS = 31
STOCK_BACKTEST_KEEP_RUNS = 10
STOCK_RANK_SETTINGS = ("improved_mode", "direction", "selection_time", "universe_symbols")
STOCK_STATE: dict[str, Any] = {
    "last_run": "", "last_error": "", "finalized": "", "missing": [],
    "master_at": None, "rank_retry_at": None,
}
STOCK_LOCK = threading.RLock()
STOCK_CANDLE_LOCK = threading.Lock()
STOCK_BACKTESTS: dict[str, dict[str, Any]] = {}
STOCK_TRADE_COLUMNS = (
    "sequence", "side", "entry_time", "entry_price", "stop", "target", "atr", "quantity",
    "status", "exit_time", "exit_price", "exit_reason", "pnl_points", "pnl", "last_price",
)


def _read_stock_settings(db: sqlite3.Connection) -> dict[str, Any]:
    defaults = copy.deepcopy(stock.DEFAULT_SETTINGS)
    stored: dict[str, Any] = {}
    for row in db.execute(
        "SELECT key, value FROM strategy_settings WHERE strategy_id = ?", (STOCK_STRATEGY_ID,)
    ):
        if row["key"] in defaults:
            try:
                stored[row["key"]] = json.loads(row["value"])
            except ValueError:
                continue
    try:
        return stock.validate_settings(stored, defaults)
    except ValueError:
        settings = defaults
        for key, value in stored.items():
            try:
                settings = stock.validate_settings({key: value}, settings)
            except ValueError:
                continue
        return settings


def update_stock_settings(db: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    current = _read_stock_settings(db)
    unknown = sorted(set(payload) - set(current))
    if unknown:
        raise RequestError(f"Unknown strategy setting: {', '.join(unknown)}.")
    if not payload:
        raise RequestError("Choose a strategy setting to save.")
    try:
        merged = stock.validate_settings(payload, current)
    except ValueError as exc:
        raise RequestError(str(exc)) from exc
    for key in payload:
        db.execute(
            """
            INSERT INTO strategy_settings (strategy_id, key, value) VALUES (?, ?, ?)
            ON CONFLICT(strategy_id, key) DO UPDATE SET value = excluded.value
            """,
            (STOCK_STRATEGY_ID, key, json.dumps(merged[key])),
        )
    return merged


def _stock_settings_payload(db: sqlite3.Connection) -> dict[str, Any]:
    return {
        "settings": _read_stock_settings(db),
        "defaults": stock.DEFAULT_SETTINGS,
        "research_profile": stock.RESEARCH_PROFILE,
        "limits": {"max_manual": stock.MAX_MANUAL, "max_universe": stock.MAX_UNIVERSE},
        "timeframes": list(stock.TIMEFRAMES),
    }


def _stock_load_instrument_master() -> dict[str, dict[str, str]]:
    """NSE cash-market (EQ series) equities from Dhan's instrument master, keyed by symbol."""
    request = urllib.request.Request(
        DHAN_INSTRUMENT_MASTER_URL,
        headers={"Accept": "text/csv", "User-Agent": "KryllixTrade/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            content = response.read(MAX_INSTRUMENT_MASTER_BYTES + 1)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise DhanApiError("Could not retrieve Dhan's instrument master for stock symbols.") from exc
    if len(content) > MAX_INSTRUMENT_MASTER_BYTES:
        raise DhanApiError("Dhan's instrument master exceeded the supported file size.")
    instruments: dict[str, dict[str, str]] = {}
    try:
        for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
            if (
                row.get("SEM_EXM_EXCH_ID") == "NSE"
                and row.get("SEM_SEGMENT") == "E"
                and row.get("SEM_INSTRUMENT_NAME") == "EQUITY"
                and row.get("SEM_SERIES") == "EQ"
            ):
                symbol = (row.get("SEM_TRADING_SYMBOL") or "").strip().upper()
                security_id = (row.get("SEM_SMST_SECURITY_ID") or "").strip()
                if symbol and security_id.isdigit():
                    instruments[symbol] = {
                        "security_id": security_id,
                        "name": (row.get("SM_SYMBOL_NAME") or row.get("SEM_CUSTOM_SYMBOL") or "").strip(),
                    }
    except (UnicodeDecodeError, csv.Error) as exc:
        raise DhanApiError("Dhan's instrument master could not be parsed.") from exc
    if not instruments:
        raise DhanApiError("Dhan's instrument master lists no NSE equities.")
    return instruments


def _stock_security_ids(path: Path, symbols: list[str]) -> tuple[dict[str, str], list[str]]:
    """Dhan security IDs for NSE symbols; the instrument master is read only when one is unknown."""
    def lookup() -> tuple[dict[str, str], list[str]]:
        with connect_db(path) as db:
            known = {
                row["symbol"]: row["security_id"]
                for row in db.execute("SELECT symbol, security_id FROM stock_instruments")
            }
        return (
            {symbol: known[symbol] for symbol in symbols if symbol in known},
            [symbol for symbol in symbols if symbol not in known],
        )

    found, missing = lookup()
    checked = STOCK_STATE["master_at"]
    if missing and (checked is None or time.monotonic() - checked > STOCK_MASTER_RETRY_SECONDS):
        instruments = _stock_load_instrument_master()
        STOCK_STATE["master_at"] = time.monotonic()
        stamp = datetime.now(IST).isoformat(timespec="seconds")
        with connect_db(path) as db:
            db.execute("DELETE FROM stock_instruments")
            db.executemany(
                "INSERT INTO stock_instruments (symbol, security_id, name, updated_at) VALUES (?, ?, ?, ?)",
                [(symbol, item["security_id"], item["name"], stamp) for symbol, item in instruments.items()],
            )
        found, missing = lookup()
    return found, missing


def _stock_api(path: Path, current: datetime) -> DhanApi:
    with connect_db(path) as db:
        credentials = _ensure_dhan_credentials(db, current)
    if credentials is None:
        raise DhanApiError("Save and authorize your Dhan credentials in Settings & data first.")
    return DhanApi(credentials)


def _stock_day_candles(
    api: DhanApi, security_id: str, start: date, end: date
) -> dict[date, list[dict[str, Any]]]:
    return _dhan_intraday_bars(
        api, security_id, start, end, exchange_segment="NSE_EQ", instrument="EQUITY"
    )


def _stock_cached_candles(
    path: Path, api: DhanApi, security_id: str, start: date, end: date
) -> dict[date, list[dict[str, Any]]]:
    current = datetime.now(IST)
    with STOCK_CANDLE_LOCK, connect_db(path) as db:
        holidays = {row[0] for row in db.execute("SELECT holiday_date FROM holidays")}
        requested = [
            start + timedelta(days=offset) for offset in range((end - start).days + 1)
            if (start + timedelta(days=offset)).weekday() < 5
            and (start + timedelta(days=offset)).isoformat() not in holidays
        ]
        cached = {
            date.fromisoformat(row["session_date"]): row
            for row in db.execute(
                "SELECT * FROM stock_candle_cache WHERE security_id = ? AND session_date BETWEEN ? AND ?",
                (security_id, start.isoformat(), end.isoformat()),
            )
        }
        days = {}
        missing = []
        for day in requested:
            row = cached.get(day)
            age = (current - datetime.fromisoformat(row["fetched_at"])).total_seconds() if row else None
            if row and (row["complete"] or (
                day == current.date() and 0 <= age < 60
                and current.time() < datetime_time(15, 30)
            )):
                days[day] = json.loads(row["candles_json"])
            else:
                missing.append(day)
        if missing:
            fetched = _stock_day_candles(api, security_id, min(missing), max(missing))
            for day in missing:
                rows = fetched.get(day, [])
                if not rows:
                    continue
                # A live response must never expose candles beyond the current minute.
                if day == current.date():
                    rows = [row for row in rows if row["timestamp"] <= current.timestamp()]
                days[day] = rows
                db.execute(
                    "INSERT INTO stock_candle_cache VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(security_id, session_date) DO UPDATE SET "
                    "fetched_at = excluded.fetched_at, complete = excluded.complete, "
                    "candles_json = excluded.candles_json",
                    (security_id, day.isoformat(), current.isoformat(),
                     int(day < current.date() or current.time() >= datetime_time(15, 30)),
                     json.dumps(rows, separators=(",", ":"), allow_nan=False)),
                )
        return days


def _stock_mark_quotes(
    path: Path, api: DhanApi, ids: dict[str, str], current: datetime
) -> None:
    if not ids or not datetime_time(9, 15) <= current.time() < datetime_time(15, 30):
        return
    response = api.post("/marketfeed/quote", {"NSE_EQ": [int(value) for value in ids.values()]})
    data = response.get("data")
    quotes = data.get("NSE_EQ") if isinstance(data, dict) else None
    validated = []
    for symbol, security_id in ids.items():
        quote = quotes.get(security_id) if isinstance(quotes, dict) else None
        try:
            price = float(quote["last_price"]) if isinstance(quote, dict) else 0.0
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DhanApiError(f"Dhan returned an invalid live stock quote for {symbol}.") from exc
        if not math.isfinite(price) or price <= 0:
            raise DhanApiError(f"Dhan returned no valid live stock quote for {symbol}.")
        quoted_at = str(quote.get("last_trade_time") or "")
        validated.append((symbol, price, quoted_at))
    stamp = current.isoformat(timespec="seconds")
    with connect_db(path) as db:
        for symbol, price, quoted_at in validated:
            db.execute(
                "INSERT INTO stock_live_quotes VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(symbol, session_date) DO UPDATE SET "
                "last_price = excluded.last_price, quoted_at = excluded.quoted_at, "
                "received_at = excluded.received_at",
                (symbol, current.date().isoformat(), price, quoted_at, stamp),
            )
            db.execute(
                "UPDATE stock_trades SET last_price = ?, "
                "pnl_points = ROUND((? - entry_price) * CASE side WHEN 'long' THEN 1 ELSE -1 END, 2), "
                "pnl = ROUND(ROUND((? - entry_price) * CASE side WHEN 'long' THEN 1 ELSE -1 END, 2) * quantity, 2), "
                "updated_at = ? WHERE session_date = ? AND symbol = ? AND status = 'open'",
                (price, price, price, stamp, current.date().isoformat(), symbol),
            )


def _stock_series(
    days: dict[date, list[dict[str, Any]]], session_date: date, minutes: int, *, as_of: int | None
) -> list[stock.Candle]:
    """Candles of the previous available session (indicator warm-up) plus the session day."""
    earlier = [day for day in days if day < session_date and days[day]]
    rows: list[dict[str, Any]] = list(days[max(earlier)]) if earlier else []
    rows += days.get(session_date, [])
    return stock.aggregate_candles(rows, minutes, as_of=as_of)


def _stock_save_picks(
    path: Path, session_date: date, ranked: list[dict[str, Any]], current: datetime,
    settings: dict[str, Any],
) -> None:
    with connect_db(path) as db:
        db.execute(
            "INSERT INTO stock_selection_diagnostics VALUES (?, ?) "
            "ON CONFLICT(session_date) DO UPDATE SET result_json = excluded.result_json",
            (session_date.isoformat(), json.dumps(
                {"settings": {key: settings[key] for key in STOCK_RANK_SETTINGS}, "candidates": ranked},
                separators=(",", ":"), allow_nan=False,
            )),
        )
        db.execute("DELETE FROM stock_picks WHERE session_date = ?", (session_date.isoformat(),))
        db.executemany(
            """
            INSERT INTO stock_picks
                (session_date, symbol, pick_rank, liquidity_rank, volatility_rank, score,
                 turnover, volatility_pct, last_price, ranked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    session_date.isoformat(), item["symbol"], item["rank"], item["liquidity_rank"],
                    item["volatility_rank"], item["score"], item["turnover"], item["volatility_pct"],
                    item["last_price"], current.isoformat(timespec="seconds"),
                )
                for item in ranked
            ],
        )


def _stock_save_trades(
    path: Path, session_date: date, symbol: str, trades: list[dict[str, Any]], timeframe: int, stamp: str
) -> None:
    with connect_db(path) as db:
        db.execute(
            "DELETE FROM stock_trades WHERE session_date = ? AND symbol = ?",
            (session_date.isoformat(), symbol),
        )
        db.executemany(
            f"""
            INSERT INTO stock_trades
                (session_date, symbol, {', '.join(STOCK_TRADE_COLUMNS)}, timeframe, updated_at)
            VALUES (?, ?, {', '.join('?' for _ in STOCK_TRADE_COLUMNS)}, ?, ?)
            """,
            [
                (session_date.isoformat(), symbol, *(trade[column] for column in STOCK_TRADE_COLUMNS), timeframe, stamp)
                for trade in trades
            ],
        )


def _stock_active_symbols(
    db: sqlite3.Connection, session_date: date, settings: dict[str, Any]
) -> list[dict[str, Any]]:
    """The top-ranked stocks for the session plus the manual watchlist."""
    ranked = {
        row["symbol"]: row["pick_rank"]
        for row in db.execute(
            "SELECT symbol, pick_rank FROM stock_picks WHERE session_date = ? ORDER BY pick_rank",
            (session_date.isoformat(),),
        )
    }
    active = {
        symbol: {"symbol": symbol, "source": "auto", "rank": rank}
        for symbol, rank in ranked.items() if rank <= settings["top_n"]
    }
    for symbol in settings["manual_symbols"]:
        if symbol in active:
            active[symbol]["source"] = "both"
        else:
            active[symbol] = {"symbol": symbol, "source": "manual", "rank": ranked.get(symbol)}
    return list(active.values())


def _stock_close_orphans(
    path: Path, session_date: date, active_symbols: set[str], current: datetime
) -> None:
    """Squares off paper trades of a stock that is no longer selected or on the watchlist."""
    stamp = current.isoformat(timespec="seconds")
    with connect_db(path) as db:
        rows = db.execute(
            "SELECT * FROM stock_trades WHERE session_date = ? AND status = 'open'",
            (session_date.isoformat(),),
        ).fetchall()
        for row in rows:
            if row["symbol"] in active_symbols:
                continue
            sign = 1 if row["side"] == "long" else -1
            points = round(sign * (row["last_price"] - row["entry_price"]), 2)
            db.execute(
                """
                UPDATE stock_trades SET status = 'closed', exit_time = ?, exit_price = ?,
                    exit_reason = 'Removed from selection', pnl_points = ?, pnl = ?, updated_at = ?
                WHERE session_date = ? AND symbol = ? AND sequence = ?
                """,
                (
                    stamp, row["last_price"], points, round(points * row["quantity"], 2), stamp,
                    row["session_date"], row["symbol"], row["sequence"],
                ),
            )


def _stock_rank_session(
    path: Path, api: DhanApi, settings: dict[str, Any], session_date: date, current: datetime
) -> list[dict[str, Any]]:
    symbols = settings["universe_symbols"]
    ids, missing = _stock_security_ids(path, symbols)
    STOCK_STATE["missing"] = missing
    cutoff = stock.clock_timestamp(session_date, datetime_time.fromisoformat(settings["selection_time"]))
    metrics: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        if symbol not in ids:
            continue
        start = session_date - timedelta(days=STOCK_WARMUP_DAYS) if settings["improved_mode"] else session_date
        days = _stock_cached_candles(path, api, ids[symbol], start, session_date)
        earlier = [day for day in days if day < session_date and days[day]]
        result = stock.selection_metrics(
            days.get(session_date, []), cutoff, days[max(earlier)] if earlier else []
        )
        if result is not None:
            metrics[symbol] = result
    if not metrics:
        raise DhanApiError(
            "Dhan returned no candle data for the stock universe before the selection time."
        )
    ranked = stock.rank_candidates(
        metrics, settings["top_n"], improved=settings["improved_mode"], direction=settings["direction"]
    )
    _stock_save_picks(path, session_date, ranked, current, settings)
    return ranked


def _stock_alert_events(session_date: str, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for trade in trades:
        symbol, side = trade["symbol"], trade["side"]
        prefix = f"stock|{session_date}|{symbol}|{trade['sequence']}"
        action = "bought" if side == "long" else "sold short"
        events.append(
            {
                "event_key": f"{prefix}|entry",
                "kind": "entry",
                "symbol": symbol,
                "event_time": trade["entry_time"],
                "title": f"{STOCK_STRATEGY_NAME} · {symbol} {side} entry",
                "message": (
                    f"{trade['quantity']} {symbol} {action} at {trade['entry_price']:.2f} (paper)\n"
                    f"Target {trade['target']:.2f} · Stop loss {trade['stop']:.2f}"
                ),
            }
        )
        if trade["status"] != "closed":
            continue
        reason = trade["exit_reason"]
        kind = "target" if reason == stock.EXIT_TARGET else "stop_loss" if reason == stock.EXIT_STOP else "close"
        outcome = "Profit" if trade["pnl"] > 0 else "Loss" if trade["pnl"] < 0 else "P&L"
        events.append(
            {
                "event_key": f"{prefix}|exit",
                "kind": kind,
                "symbol": symbol,
                "event_time": trade["exit_time"],
                "title": f"{STOCK_STRATEGY_NAME} · {symbol} {str(reason).lower()}",
                "message": (
                    f"{symbol} {side} closed at {trade['exit_price']:.2f} ({reason})\n"
                    f"{outcome} {_inr(trade['pnl'])} ({trade['pnl_points']:+.2f} pts × {trade['quantity']})"
                ),
            }
        )
    events.sort(key=lambda item: item["event_time"])
    return events


def _record_stock_alerts(
    path: Path, session_date: date, trades: list[dict[str, Any]], current: datetime, timeframe: int
) -> None:
    """Stores new paper-trade events and pops a desktop notification for the fresh ones."""
    to_notify: list[dict[str, Any]] = []
    with connect_db(path) as db:
        enabled = _read_integration_settings(db)["desktop_alerts"]
        for event in _stock_alert_events(session_date.isoformat(), trades):
            cursor = db.execute(
                """
                INSERT OR IGNORE INTO alerts
                    (event_key, session_date, option_type, kind, title, message,
                     event_time, created_at, delivered)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    event["event_key"], session_date.isoformat(), event["symbol"], event["kind"],
                    event["title"], event["message"], event["event_time"],
                    current.isoformat(timespec="seconds"),
                ),
            )
            if not cursor.rowcount or not enabled or event["kind"] == "close":
                continue
            # Event times are candle starts; the candle closed `timeframe` minutes later.
            age = (current - datetime.fromisoformat(event["event_time"])).total_seconds() - timeframe * 60
            if age <= ALERT_FRESH_SECONDS:
                to_notify.append(event)
    _dispatch_toasts(path, to_notify)


@_strategy_job(stock.STRATEGY_ID)
def _stock_tick(
    path: Path = DB_PATH, now: datetime | None = None, *, force: bool = False, rerank: bool = False
) -> dict[str, Any]:
    """Ranks the stocks once the selection time has passed, then paper-trades the selection.

    The whole session is replayed from Dhan's 1-minute candles on every pass, so a run that
    starts late (or after the close) reaches the same trades as one that ran all day.
    """
    current = (now or datetime.now(IST)).astimezone(IST)
    session_date = current.date()
    with connect_db(path) as db:
        settings = _read_stock_settings(db)
        trading_day = _calendar_status(db, session_date)["is_trading_day"]
    if not trading_day:
        return {"state": "closed"}
    current_ts = int(current.timestamp())
    selection_ts = stock.clock_timestamp(
        session_date, datetime_time.fromisoformat(settings["selection_time"])
    )
    if current_ts < selection_ts + STOCK_SELECTION_DELAY_SECONDS:
        return {"state": "waiting"}
    if not force and not settings["auto_run"]:
        return {"state": "paused"}
    with STOCK_LOCK:
        if force:
            STOCK_STATE["finalized"] = ""
        elif STOCK_STATE["finalized"] == session_date.isoformat():
            return {"state": "finished"}
        retry_at = STOCK_STATE["rank_retry_at"]
        with connect_db(path) as db:
            ranked_today = db.execute(
                "SELECT 1 FROM stock_picks WHERE session_date = ? LIMIT 1", (session_date.isoformat(),)
            ).fetchone() is not None
            diagnostic_row = db.execute(
                "SELECT result_json FROM stock_selection_diagnostics WHERE session_date = ?",
                (session_date.isoformat(),),
            ).fetchone()
            ranking_settings = json.loads(diagnostic_row[0])["settings"] if diagnostic_row else {}
            ranked_today = ranked_today and ranking_settings == {
                key: settings[key] for key in STOCK_RANK_SETTINGS
            }
        if not (ranked_today or force) and retry_at is not None and time.monotonic() < retry_at:
            return {"state": "retrying"}
        api = _stock_api(path, current)
        if rerank or not ranked_today:
            try:
                _stock_rank_session(path, api, settings, session_date, current)
            except Exception:
                STOCK_STATE["rank_retry_at"] = time.monotonic() + STOCK_RANK_RETRY_SECONDS
                raise
            STOCK_STATE["rank_retry_at"] = None
        with connect_db(path) as db:
            active = _stock_active_symbols(db, session_date, settings)
        params = stock.params_from_settings(settings)
        finalize = current_ts >= stock.clock_timestamp(session_date, params.square_off)
        _stock_close_orphans(path, session_date, {item["symbol"] for item in active}, current)
        ids, missing = _stock_security_ids(path, [item["symbol"] for item in active])
        STOCK_STATE["missing"] = sorted(set(STOCK_STATE["missing"]) | set(missing))
        replay_key = (str(path.resolve()), session_date.isoformat(), current_ts // 60)
        if not force and not finalize and STOCK_STATE.get("replay_key") == replay_key:
            _stock_mark_quotes(path, api, ids, current)
            STOCK_STATE["last_run"] = current.isoformat(timespec="seconds")
            STOCK_STATE["last_error"] = ""
            return {"state": "running", "symbols": len(active)}
        stamp = current.isoformat(timespec="seconds")
        all_trades: list[dict[str, Any]] = []
        series: dict[str, list[stock.Candle]] = {}
        for item in active:
            symbol = item["symbol"]
            if symbol not in ids:
                continue
            days = _stock_cached_candles(
                path, api, ids[symbol], session_date - timedelta(days=STOCK_WARMUP_DAYS), session_date
            )
            bars = _stock_series(
                days, session_date, params.timeframe, as_of=None if finalize else current_ts
            )
            if not days.get(session_date):
                raise DhanApiError(f"Dhan returned no session candles for {symbol}; paper replay was not saved.")
            series[symbol] = bars
        simulated = stock.simulate_portfolio(series, session_date, params, finalize=finalize)
        for symbol, trades in simulated.items():
            _stock_save_trades(path, session_date, symbol, trades, params.timeframe, stamp)
            all_trades.extend(trades)
        _record_stock_alerts(path, session_date, all_trades, current, params.timeframe)
        _stock_mark_quotes(path, api, ids, current)
        if finalize:
            STOCK_STATE["finalized"] = session_date.isoformat()
        STOCK_STATE["last_run"] = stamp
        STOCK_STATE["last_error"] = ""
        STOCK_STATE["replay_key"] = replay_key
        return {"state": "finished" if finalize else "running", "symbols": len(active), "trades": len(all_trades)}


def _stock_refresh_after_change(path: Path = DB_PATH, *, rerank: bool = False) -> str:
    """Re-applies a settings/watchlist change to today's session; returns an error text if it fails."""
    try:
        _stock_tick(path, force=True, rerank=rerank)
    except (DhanApiError, RequestError, sqlite3.Error, OSError) as exc:
        return str(exc)
    return ""


def _stock_scheduler(stop_event: threading.Event) -> None:
    last_logged = ""
    while not stop_event.is_set():
        if _background_license_active():
            try:
                if _strategy_enabled_at(DB_PATH, stock.STRATEGY_ID):
                    _stock_tick()
                last_logged = ""
            except Exception as exc:  # one failed pass must not stop the paper-trading loop
                message = str(exc)[:300]
                STOCK_STATE["last_error"] = message
                if message != last_logged:
                    last_logged = message
                    _console_log(f"Stock intraday: {message}")
        stop_event.wait(STOCK_TICK_SECONDS)


def _stock_update_watchlist(path: Path, action: Any, symbol_text: Any) -> dict[str, Any]:
    if action not in ("add", "remove"):
        raise RequestError("Choose whether to add or remove a stock.")
    try:
        symbols = stock.normalize_symbols([symbol_text], limit=1, label="The stock", minimum=1)
    except ValueError as exc:
        raise RequestError(str(exc)) from exc
    symbol = symbols[0]
    with connect_db(path) as db:
        manual = _read_stock_settings(db)["manual_symbols"]
    if action == "add":
        if symbol in manual:
            raise RequestError(f"{symbol} is already on the manual watchlist.")
        _found, missing = _stock_security_ids(path, [symbol])
        if missing:
            raise RequestError(f"{symbol} is not an NSE EQ stock in Dhan's instrument master.")
        manual = [*manual, symbol]
    else:
        if symbol not in manual:
            raise RequestError(f"{symbol} is not on the manual watchlist.")
        manual = [item for item in manual if item != symbol]
    with connect_db(path) as db:
        settings = update_stock_settings(db, {"manual_symbols": manual})
    return {"settings": settings, "refresh_error": _stock_refresh_after_change(path)}


def _stock_update_universe(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    action = payload.get("action")
    if action == "default":
        symbols: Any = list(stock.NIFTY_50)
    elif action == "nse":
        request = urllib.request.Request(
            STOCK_UNIVERSE_URLS["nifty50"],
            headers={"User-Agent": "Mozilla/5.0 KryllixTrade/1.0", "Accept": "text/csv"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                text = response.read(1_000_001)
            if len(text) > 1_000_000:
                raise RequestError("NSE's Nifty 50 file exceeded the supported size.")
            symbols = stock.parse_index_csv(text.decode("utf-8-sig"))
        except (urllib.error.URLError, OSError, UnicodeDecodeError) as exc:
            raise RequestError(f"Could not download the Nifty 50 list from NSE: {exc}") from exc
        except ValueError as exc:
            raise RequestError(f"NSE's Nifty 50 file could not be read: {exc}") from exc
    elif action == "set":
        symbols = payload.get("symbols")
    else:
        raise RequestError("Choose a stock universe action.")
    with connect_db(path) as db:
        settings = update_stock_settings(db, {"universe_symbols": symbols})
    return {"settings": settings}


def _stock_trade_rows(db: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            """
            SELECT session_date, symbol, sequence, side, entry_time, entry_price, stop, target, atr,
                   quantity, status, exit_time, exit_price, exit_reason, pnl_points, pnl, last_price,
                   timeframe, updated_at
            FROM stock_trades WHERE session_date BETWEEN ? AND ?
            ORDER BY session_date DESC, entry_time DESC, symbol
            """,
            (start, end),
        )
    ]


def _stock_trades_payload(path: Path, from_text: Any, to_text: Any) -> dict[str, Any]:
    today = datetime.now(IST).date()
    end = _parse_iso_date(to_text, "End date") if to_text else today
    start = _parse_iso_date(from_text, "Start date") if from_text else end - timedelta(days=29)
    if end < start:
        raise RequestError("The end date must be on or after the start date.")
    if (end - start).days > 366:
        raise RequestError("Choose a range of one year or less.")
    with connect_db(path) as db:
        trades = _stock_trade_rows(db, start.isoformat(), end.isoformat())
    live = _stock_overview_payload(path)
    return {
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "trades": trades,
        "summary": stock.summarize_trades(trades),
        "daily": stock.daily_totals(trades),
        "by_symbol": stock.symbol_totals(trades),
        "live": {"active": live["active"], "status": live["status"], "market_open": live["market_open"],
                 "session_date": live["session_date"], "phase": live["phase"],
                 "rejected": sum(bool(pick["rejection_reasons"]) for pick in live["picks"])},
    }


def _stock_overview_payload(path: Path, date_text: Any = None) -> dict[str, Any]:
    current = datetime.now(IST)
    today = current.date()
    with connect_db(path) as db:
        settings = _read_stock_settings(db)
        holidays = {
            date.fromisoformat(row["holiday_date"])
            for row in db.execute("SELECT holiday_date FROM holidays")
        }
        calendar = _calendar_status(db, today)
        if date_text:
            session_date = _parse_iso_date(date_text, "Date")
        else:
            session_date = today if calendar["is_trading_day"] else _previous_trading_day(today, holidays)
        picks = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM stock_picks WHERE session_date = ? ORDER BY pick_rank",
                (session_date.isoformat(),),
            )
        ]
        diagnostic_row = db.execute(
            "SELECT result_json FROM stock_selection_diagnostics WHERE session_date = ?",
            (session_date.isoformat(),),
        ).fetchone()
        diagnostic_data = json.loads(diagnostic_row[0]) if diagnostic_row else {}
        diagnostics = {item["symbol"]: item for item in diagnostic_data.get("candidates", [])}
        ranking_stale = session_date == today and bool(picks) and diagnostic_data.get("settings") != {
            key: settings[key] for key in STOCK_RANK_SETTINGS
        }
        quotes = {
            row["symbol"]: dict(row) for row in db.execute(
                "SELECT * FROM stock_live_quotes WHERE session_date = ?", (session_date.isoformat(),)
            )
        }
        trades = _stock_trade_rows(db, session_date.isoformat(), session_date.isoformat())
        active = _stock_active_symbols(db, session_date, settings) if (
            not ranking_stale and (picks or settings["manual_symbols"])
        ) else []
        credentials = _load_dhan_credentials(db)
    trades.sort(key=lambda trade: (trade["entry_time"], trade["symbol"]))
    for pick in picks:
        pick["picked"] = pick["pick_rank"] <= settings["top_n"]
        pick["rejection_reasons"] = diagnostics.get(pick["symbol"], {}).get("rejection_reasons", [])
    by_symbol = {item["symbol"]: item for item in stock.symbol_totals(trades)}
    for item in active:
        totals = by_symbol.get(item["symbol"], {})
        item["trades"] = totals.get("trades", 0)
        item["pnl"] = totals.get("pnl", 0.0)
        item["open"] = any(t["symbol"] == item["symbol"] and t["status"] == "open" for t in trades)
        pick = next((entry for entry in picks if entry["symbol"] == item["symbol"]), None)
        item["turnover"] = pick["turnover"] if pick else None
        item["volatility_pct"] = pick["volatility_pct"] if pick else None
        quote = quotes.get(item["symbol"])
        item["last_price"] = quote["last_price"] if quote else (pick["last_price"] if pick else None)
        item["mark_received_at"] = quote["received_at"] if quote else ""
        item["quoted_at"] = quote["quoted_at"] if quote else ""
    now_time = current.time()
    market_open = (
        calendar["is_trading_day"] and datetime_time(9, 15) <= now_time < datetime_time(15, 30)
    )
    selection = datetime_time.fromisoformat(settings["selection_time"])
    square_off = datetime_time.fromisoformat(settings["square_off_time"])
    if session_date != today:
        phase = "history" if picks or trades else "no_data"
    elif not calendar["is_trading_day"]:
        phase = "closed"
    elif now_time < selection:
        phase = "pre_open" if now_time < datetime_time(9, 15) else "selecting"
    elif not picks or ranking_stale:
        phase = "ranking"
    else:
        phase = "finished" if now_time >= square_off else "trading"
    return {
        "strategy": {"id": STOCK_STRATEGY_ID, "name": STOCK_STRATEGY_NAME},
        "session_date": session_date.isoformat(),
        "is_today": session_date == today,
        "phase": phase,
        "ranking_stale": ranking_stale,
        "calendar_reason": calendar["reason"],
        "market_open": market_open,
        "settings": settings,
        "picks": picks,
        "active": active,
        "trades": trades,
        "summary": stock.summarize_trades(trades),
        "status": {
            "auto_run": settings["auto_run"],
            "last_run": STOCK_STATE["last_run"],
            "last_error": STOCK_STATE["last_error"],
            "missing_symbols": STOCK_STATE["missing"],
            "dhan_connected": bool(credentials and credentials.get("access_token")),
        },
    }


def _stock_slim(row: dict[str, Any]) -> tuple[int, float, float, float, float, int]:
    return (row["timestamp"], row["open"], row["high"], row["low"], row["close"], row["volume"])


def _stock_rows(slim: list[tuple[int, float, float, float, float, int]]) -> list[dict[str, Any]]:
    return [
        {"timestamp": t, "open": o, "high": h, "low": l, "close": c, "volume": v}
        for t, o, h, l, c, v in slim
    ]


@_strategy_job(stock.STRATEGY_ID)
def _stock_start_backtest(
    path: Path, start: date, end: date, preview: Any = None
) -> dict[str, Any]:
    if end < start:
        raise RequestError("The backtest end date must be on or after its start date.")
    if (end - start).days + 1 > STOCK_BACKTEST_MAX_DAYS:
        raise RequestError(f"Choose a range of {STOCK_BACKTEST_MAX_DAYS} calendar days or fewer.")
    if end > _backtest_through_date():
        raise RequestError(
            "That session is not available for backtesting yet. Today becomes available "
            "after 3:30 PM IST; the paper-trading view follows today live."
        )
    with connect_db(path) as db:
        settings = _read_stock_settings(db)
    if preview is not None:
        if not isinstance(preview, dict) or set(preview) - set(settings):
            raise RequestError("Backtest preview must contain valid strategy settings.")
        try:
            settings = stock.validate_settings(preview, settings)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
    with STOCK_LOCK:
        if any(job["status"] == "running" for job in STOCK_BACKTESTS.values()):
            raise RequestError("A stock backtest is already running. Wait for it to finish.")
        run_id = uuid.uuid4().hex
        STOCK_BACKTESTS[run_id] = {"status": "running", "done": 0, "total": 0}
    created = datetime.now(IST).isoformat(timespec="seconds")
    with connect_db(path) as db:
        db.execute(
            "INSERT INTO stock_backtest_runs (run_id, created_at, from_date, to_date, status) "
            "VALUES (?, ?, ?, ?, 'running')",
            (run_id, created, start.isoformat(), end.isoformat()),
        )
    threading.Thread(
        target=_stock_backtest_worker, args=(run_id, path, start, end, settings),
        name="stock-backtest", daemon=True,
    ).start()
    return _stock_backtest_payload(path, run_id)


@_strategy_job(stock.STRATEGY_ID, path_index=1)
def _stock_backtest_worker(
    run_id: str, path: Path, start: date, end: date, settings: dict[str, Any] | None = None
) -> None:
    job = STOCK_BACKTESTS[run_id]
    try:
        current = datetime.now(IST)
        with connect_db(path) as db:
            if settings is None:
                settings = _read_stock_settings(db)
            holidays = {
                date.fromisoformat(row["holiday_date"])
                for row in db.execute("SELECT holiday_date FROM holidays")
            }
        days = [
            day for day in (start + timedelta(days=offset) for offset in range((end - start).days + 1))
            if day.weekday() < 5 and day not in holidays
        ]
        if not days:
            raise RequestError("That range has no NSE trading days.")
        symbols = list(dict.fromkeys([*settings["universe_symbols"], *settings["manual_symbols"]]))
        ids, missing = _stock_security_ids(path, symbols)
        if not ids:
            raise RequestError("None of the stock symbols were found in Dhan's instrument master.")
        api = _stock_api(path, current)
        job["total"] = len(ids)
        series: dict[str, dict[date, list[tuple[int, float, float, float, float, int]]]] = {}
        for symbol in symbols:
            if symbol not in ids:
                continue
            fetched = _stock_cached_candles(
                path, api, ids[symbol], start - timedelta(days=STOCK_WARMUP_DAYS), end
            )
            series[symbol] = {day: [_stock_slim(row) for row in rows] for day, rows in fetched.items()}
            job["done"] += 1
        variants = {
            "baseline": {**settings, "improved_mode": False},
            "improved": {**settings, "improved_mode": True},
        }
        results = {
            name: _stock_replay_backtest(series, days, chosen_settings, missing)
            for name, chosen_settings in variants.items()
        }
        result = {**results["improved" if settings["improved_mode"] else "baseline"], "comparison": results}
        status, error = "complete", ""
        serialized: str | None = json.dumps(result, separators=(",", ":"), allow_nan=False)
    except (RequestError, DhanApiError, sqlite3.Error, OSError, ValueError) as exc:
        status, error, serialized = "failed", str(exc)[:500], None
    except Exception as exc:  # the run must always end in a recorded state
        status, error, serialized = "failed", f"Unexpected error: {exc}"[:500], None
    try:
        with connect_db(path) as db:
            db.execute(
                "UPDATE stock_backtest_runs SET status = ?, error_message = ?, result_json = ? WHERE run_id = ?",
                (status, error, serialized, run_id),
            )
            db.execute(
                """
                DELETE FROM stock_backtest_runs WHERE run_id NOT IN
                    (SELECT run_id FROM stock_backtest_runs ORDER BY created_at DESC LIMIT ?)
                """,
                (STOCK_BACKTEST_KEEP_RUNS,),
            )
    finally:
        job["status"] = status


def _stock_replay_backtest(
    series: dict[str, dict[date, list[tuple[int, float, float, float, float, int]]]],
    days: list[date], settings: dict[str, Any], missing: list[str],
) -> dict[str, Any]:
    stock.validate_settings({}, settings)
    params = stock.params_from_settings(settings)
    universe = set(settings["universe_symbols"])
    all_trades: list[dict[str, Any]] = []
    session_log: list[dict[str, Any]] = []
    for day in days:
        cutoff = stock.clock_timestamp(day, params.entry_start)
        metrics = {}
        for symbol, by_day in series.items():
            if symbol not in universe:
                continue  # manual stocks are traded but never take part in the ranking
            earlier = [item for item in by_day if item < day and by_day[item]]
            result = stock.selection_metrics(
                _stock_rows(by_day.get(day, [])), cutoff,
                _stock_rows(by_day[max(earlier)]) if earlier else [],
            )
            if result is not None:
                metrics[symbol] = result
        if not metrics:
            raise DhanApiError(f"No opening stock candles for {day.isoformat()}; comparison cannot be evaluated.")
        ranked = stock.rank_candidates(
            metrics, settings["top_n"], improved=settings["improved_mode"], direction=settings["direction"]
        )
        chosen = {item["symbol"]: "auto" for item in ranked if item["picked"]}
        for symbol in settings["manual_symbols"]:
            chosen[symbol] = "both" if symbol in chosen else "manual"
        day_trades: list[dict[str, Any]] = []
        candle_series: dict[str, list[stock.Candle]] = {}
        for symbol in chosen:
            by_day = series.get(symbol)
            if not by_day or not by_day.get(day):
                if symbol not in missing:
                    raise DhanApiError(f"No session candles for {symbol} on {day.isoformat()}.")
                continue
            earlier = [item for item in by_day if item < day and by_day[item]]
            rows = _stock_rows(by_day[max(earlier)]) if earlier else []
            rows += _stock_rows(by_day[day])
            candle_series[symbol] = stock.aggregate_candles(rows, params.timeframe)
        simulated = stock.simulate_portfolio(candle_series, day, params, finalize=True)
        for trades in simulated.values():
            for trade in trades:
                trade["session_date"] = day.isoformat()
            day_trades.extend(trades)
        all_trades.extend(day_trades)
        rejections: dict[str, int] = {}
        for candidate in ranked:
            for reason in candidate.get("rejection_reasons", []):
                rejections[reason] = rejections.get(reason, 0) + 1
        session_log.append({
            "date": day.isoformat(),
            "picks": [{
                "symbol": symbol, "source": source,
                "rank": next((item["rank"] for item in ranked if item["symbol"] == symbol), None),
            } for symbol, source in chosen.items()],
            "pnl": round(sum(trade["pnl"] for trade in day_trades), 2),
            "trades": len(day_trades),
            "candidates": len(metrics),
            "qualified": sum(item["eligible"] for item in ranked),
            "rejections": rejections,
            "note": (
                "No stocks passed the selection filters." if not chosen
                else "Selected stocks produced no entry passing signal/risk rules." if not day_trades
                else ""
            ),
        })
    net_daily = [
        {"date": day.isoformat(), "pnl": round(sum(
            stock.estimated_net(t, baseline=not params.improved_mode)
            for t in all_trades if t["session_date"] == day.isoformat()), 2)}
        for day in days
    ]
    equity = peak = drawdown = 0.0
    for item in net_daily:
        equity += item["pnl"]
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    closed = [trade for trade in all_trades if trade["status"] == "closed"]
    net_wins = sum(stock.estimated_net(trade, baseline=not params.improved_mode) > 0 for trade in closed)
    return {
        "settings": settings,
        "summary": stock.summarize_trades(all_trades),
        "daily": stock.daily_totals(all_trades, (day.isoformat() for day in days)),
        "by_symbol": stock.symbol_totals(all_trades),
        "sessions": session_log,
        "trades": sorted(all_trades, key=lambda trade: (trade["session_date"], trade["entry_time"], trade["symbol"])),
        "missing_symbols": missing,
        "evaluation": {
            "sessions": len(days),
            "estimated_net_pnl": round(equity, 2),
            "net_win_rate": round(net_wins / len(closed) * 100, 1) if closed else None,
            "net_daily_drawdown": round(drawdown, 2),
            "target_days": sum(item["pnl"] >= settings["daily_profit_target"] for item in net_daily),
            "profitable_days": sum(item["pnl"] > 0 for item in net_daily),
            "net_daily": net_daily,
        },
    }


def _stock_backtest_payload(path: Path, run_id: Any = None) -> dict[str, Any]:
    with connect_db(path) as db:
        if not run_id:
            runs = [
                dict(row)
                for row in db.execute(
                    "SELECT run_id, created_at, from_date, to_date, status, error_message "
                    "FROM stock_backtest_runs ORDER BY created_at DESC"
                )
            ]
            return {
                "runs": runs,
                "through_date": _backtest_through_date().isoformat(),
                "max_days": STOCK_BACKTEST_MAX_DAYS,
            }
        row = db.execute("SELECT * FROM stock_backtest_runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise RequestError("Backtest run not found.")
    job = STOCK_BACKTESTS.get(run_id)
    status, error = row["status"], row["error_message"]
    if status == "running" and job is None:
        status, error = "failed", "The app was closed while this backtest was running. Run it again."
    return {
        "run_id": run_id,
        "created_at": row["created_at"],
        "from_date": row["from_date"],
        "to_date": row["to_date"],
        "status": status,
        "error_message": error,
        "progress": job["done"] if job else 0,
        "total": job["total"] if job else 0,
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
    }


def _stock_candles_payload(path: Path, symbol_text: Any, date_text: Any, run_id: Any = None) -> dict[str, Any]:
    try:
        symbol = stock.normalize_symbols([symbol_text], limit=1, label="The stock", minimum=1)[0]
    except ValueError as exc:
        raise RequestError(str(exc)) from exc
    day = _parse_iso_date(date_text, "Date")
    ids, missing = _stock_security_ids(path, [symbol])
    if missing:
        raise RequestError(f"{symbol} is not an NSE EQ stock in Dhan's instrument master.")
    api = _stock_api(path, datetime.now(IST))
    candles = _stock_cached_candles(path, api, ids[symbol], day, day).get(day, [])
    with connect_db(path) as db:
        quote_row = db.execute(
            "SELECT * FROM stock_live_quotes WHERE symbol = ? AND session_date = ?",
            (symbol, day.isoformat()),
        ).fetchone()
    if run_id:
        run = _stock_backtest_payload(path, run_id)
        source = (run["result"] or {}).get("trades", [])
        trades = [t for t in source if t["symbol"] == symbol and t["session_date"] == day.isoformat()]
    else:
        with connect_db(path) as db:
            trades = [
                trade for trade in _stock_trade_rows(db, day.isoformat(), day.isoformat())
                if trade["symbol"] == symbol
            ]
        trades.sort(key=lambda trade: trade["sequence"])
    return {"symbol": symbol, "session_date": day.isoformat(), "candles": candles, "trades": trades,
            "quote": dict(quote_row) if quote_row and not run_id else None}


def _stock_post(path_name: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if path_name == "/api/stock/settings":
        with connect_db() as db:
            previous = _read_stock_settings(db)
            settings = update_stock_settings(db, payload)
        rerank = any(settings[key] != previous[key] for key in STOCK_RANK_SETTINGS)
        return {"settings": settings, "refresh_error": _stock_refresh_after_change(rerank=rerank)}
    if path_name == "/api/stock/watchlist":
        return _stock_update_watchlist(DB_PATH, payload.get("action"), payload.get("symbol"))
    if path_name == "/api/stock/universe":
        return _stock_update_universe(DB_PATH, payload)
    if path_name == "/api/stock/refresh":
        rerank = payload.get("rerank") is True
        result = _stock_tick(DB_PATH, force=True, rerank=rerank)
        return {"result": result}
    if path_name == "/api/stock/backtest":
        start = _parse_iso_date(payload.get("from_date"), "Start date")
        end = _parse_iso_date(payload.get("to_date"), "End date")
        return _stock_start_backtest(DB_PATH, start, end, payload.get("settings"))
    return None


class AppHandler(BaseHTTPRequestHandler):
    server_version = "KryllixTrade/1.0"

    def _dispatch_strategy_request(self, work: Callable[[], None]) -> None:
        owner = _strategy_for_api(urlparse(self.path).path)
        try:
            if owner:
                if not self._require_active_license():
                    return
                with _strategy_activity(DB_PATH, owner):
                    work()
            else:
                work()
        except StrategyDisabledError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc), "strategy_disabled": owner})
        except sqlite3.Error as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})

    def do_GET(self) -> None:
        self._dispatch_strategy_request(self._do_GET)

    def do_POST(self) -> None:
        self._dispatch_strategy_request(self._do_POST)

    def do_DELETE(self) -> None:
        self._dispatch_strategy_request(self._do_DELETE)

    def _require_active_license(self) -> bool:
        status = _refresh_license_status()
        if status["active"]:
            return True
        self._send_json(
            HTTPStatus.FORBIDDEN,
            {
                "error": status["message"],
                "license_required": True,
            },
        )
        return False

    def _send_json(self, status: HTTPStatus, body: Any) -> None:
        data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_callback_page(
        self, status: HTTPStatus, heading: str, message: str
    ) -> None:
        page = (
            "<!doctype html><html><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Kryllix Trade Dhan authorization</title></head><body>"
            f"<h1>{html.escape(heading)}</h1><p>{html.escape(message)}</p>"
            "<p>You can close this tab and return to Kryllix Trade.</p>"
            "</body></html>"
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page)

    def _send_asset(self, asset: Path) -> None:
        if not asset.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Asset not found."})
            return
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".gs": "text/plain; charset=utf-8",
            ".svg": "image/svg+xml",
        }.get(asset.suffix, "application/octet-stream")
        data = asset.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_download(self, data: bytes, content_type: str, filename: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _send_backup(self, backup_path: Path) -> None:
        filename = f"KryllixTrade-{datetime.now(IST):%Y%m%d-%H%M%S}.sqlite3"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/vnd.sqlite3")
        self.send_header(
            "Content-Disposition", f'attachment; filename="{filename}"'
        )
        self.send_header("Content-Length", str(backup_path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with backup_path.open("rb") as backup:
            while chunk := backup.read(64 * 1024):
                self.wfile.write(chunk)

    def _stock_get(self, parsed: Any) -> None:
        query = parse_qs(parsed.query)

        def one(name: str) -> str | None:
            values = query.get(name, [])
            return values[0] if values else None

        try:
            if parsed.path == "/api/stock/overview":
                body = _stock_overview_payload(DB_PATH, one("date"))
            elif parsed.path == "/api/stock/settings":
                with connect_db() as db:
                    body = _stock_settings_payload(db)
            elif parsed.path == "/api/stock/trades":
                body = _stock_trades_payload(DB_PATH, one("from"), one("to"))
            elif parsed.path == "/api/stock/candles":
                body = _stock_candles_payload(DB_PATH, one("symbol"), one("date"), one("run_id"))
            elif parsed.path == "/api/stock/backtest":
                body = _stock_backtest_payload(DB_PATH, one("run_id"))
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})
                return
            self._send_json(HTTPStatus.OK, body)
        except DhanApiError as exc:
            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
        except (RequestError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except sqlite3.Error as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
        except OSError as exc:
            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": f"External data request failed: {exc}"})

    def _do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.rstrip("/") == DHAN_CALLBACK_PATH.rstrip("/"):
            if not self._require_active_license():
                return
            if self.server.server_port != DHAN_CALLBACK_PORT:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})
                return
            token_ids = parse_qs(parsed.query).get("tokenId", [])
            token_id = token_ids[0] if len(token_ids) == 1 else ""
            try:
                if not token_id:
                    raise RequestError("Dhan did not return the consent token ID.")
                _finish_dhan_authorization(token_id)
                self._send_callback_page(
                    HTTPStatus.OK,
                    "Dhan authorization complete",
                    "The Dhan API credentials were authorized and saved securely.",
                )
            except (RequestError, sqlite3.Error, OSError, ValueError) as exc:
                self._send_callback_page(
                    HTTPStatus.BAD_GATEWAY,
                    "Dhan authorization failed",
                    str(exc),
                )
            return
        if parsed.path == "/":
            self._send_asset(ASSET_DIR / "static" / "index.html")
            return
        if parsed.path.startswith("/static/"):
            relative = Path(unquote(parsed.path.removeprefix("/static/")))
            if relative.is_absolute() or ".." in relative.parts:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Asset not found."})
                return
            self._send_asset(ASSET_DIR / "static" / relative)
            return
        if parsed.path == "/api/version":
            self._send_json(HTTPStatus.OK, {"name": APP_NAME, "version": APP_VERSION})
            return
        if parsed.path == "/api/license/status":
            self._send_json(
                HTTPStatus.OK, _refresh_license_status(force=True)
            )
            return
        if not _strategy_for_api(parsed.path) and not self._require_active_license():
            return
        if parsed.path == "/api/strategies":
            try:
                self._send_json(HTTPStatus.OK, _strategy_controls_payload(DB_PATH))
            except (RequestError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/backtest":
            run_ids = parse_qs(parsed.query).get("run_id", [])
            try:
                with connect_db() as db:
                    if run_ids:
                        result = _backtest_run_payload(db, run_ids[0])
                        if result is None:
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Backtest run not found."})
                        else:
                            self._send_json(HTTPStatus.OK, result)
                    else:
                        self._send_json(HTTPStatus.OK, _backtest_availability(db))
            except (sqlite3.Error, ValueError) as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Could not read backtest data: {exc}"})
            return
        if parsed.path == "/api/backtest/candles":
            query = parse_qs(parsed.query)
            run_ids = query.get("run_id", [])
            dates = query.get("session_date", [])
            option_types = query.get("option_type", [])
            try:
                if not run_ids or not dates or not option_types:
                    raise RequestError("Choose a completed backtest trade to load its chart.")
                option_type = option_types[0].upper()
                if option_type not in {"PUT", "CALL"}:
                    raise RequestError("The selected trade type is invalid.")
                with connect_db() as db:
                    payload = _backtest_candles_payload(
                        db, run_ids[0], dates[0], option_type
                    )
                self._send_json(HTTPStatus.OK, payload)
            except RequestError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except (sqlite3.Error, ValueError) as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Could not read backtest candles: {exc}"},
                )
            return
        if parsed.path == "/api/live-test":
            try:
                with connect_db() as db:
                    self._send_json(HTTPStatus.OK, _live_test_payload(db))
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            return
        if parsed.path == "/api/market-report/export":
            try:
                query = parse_qs(parsed.query)
                file_format = (query.get("format") or [""])[0]
                if file_format not in ("xlsx", "pdf"):
                    raise RequestError("Choose xlsx or pdf as the export format.")
                with connect_db() as db:
                    report = _report_export_data(
                        db,
                        (query.get("from") or [None])[0] or None,
                        (query.get("to") or [None])[0] or None,
                        (query.get("outcome") or ["all"])[0],
                    )
                content = _build_xlsx(report) if file_format == "xlsx" else _build_pdf(report)
                self._send_download(
                    content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    if file_format == "xlsx" else "application/pdf",
                    f"KryllixTrade-Market-Report-{datetime.now(IST):%Y%m%d-%H%M}.{file_format}",
                )
            except RequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            return
        if parsed.path == "/api/market-report":
            try:
                query = parse_qs(parsed.query)
                with connect_db() as db:
                    self._send_json(
                        HTTPStatus.OK,
                        _market_report_payload(
                            db,
                            (query.get("from") or [None])[0],
                            (query.get("to") or [None])[0],
                        ),
                    )
            except RequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            return
        if parsed.path in ("/api/market-holdings", "/api/market-holdings/chart"):
            try:
                query = parse_qs(parsed.query)
                if parsed.path.endswith("/chart"):
                    session_dates = query.get("session_date", [])
                    if not session_dates:
                        raise RequestError("Choose a session to chart.")
                    self._send_json(
                        HTTPStatus.OK, _market_holdings_chart_payload(DB_PATH, session_dates[0])
                    )
                    return
                days = query.get("days", [])
                lookback = (
                    int(days[0]) if days and days[0].isdigit()
                    else HOLDINGS_DEFAULT_LOOKBACK_DAYS
                )
                self._send_json(HTTPStatus.OK, _market_holdings_payload(DB_PATH, lookback))
            except DhanApiError as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            except RequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            except (OSError, ValueError) as exc:
                self._send_json(
                    HTTPStatus.BAD_GATEWAY,
                    {"error": f"External data request failed: {exc}"},
                )
            return
        if parsed.path == "/api/automation-history":
            try:
                with connect_db() as db:
                    self._send_json(HTTPStatus.OK, _automation_history_payload(db))
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            return
        if parsed.path == "/api/dhan-orders":
            try:
                with connect_db() as db:
                    self._send_json(HTTPStatus.OK, _dhan_calls_payload(db, 50))
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            return
        if parsed.path == "/api/alerts":
            try:
                with connect_db() as db:
                    self._send_json(HTTPStatus.OK, {"alerts": _recent_alerts(db, 50)})
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            return
        if parsed.path == "/api/backup":
            try:
                backup_path = _create_database_backup(DB_PATH)
            except (RequestError, sqlite3.Error, OSError) as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Could not download backup: {exc}"},
                )
            else:
                try:
                    self._send_backup(backup_path)
                finally:
                    backup_path.unlink(missing_ok=True)
            return
        if parsed.path == "/api/strategy-settings":
            try:
                with connect_db() as db:
                    self._send_json(
                        HTTPStatus.OK, _read_strategy_settings(db)
                    )
            except (RequestError, sqlite3.Error) as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Could not read strategy settings: {exc}"},
                )
            return
        if parsed.path == "/api/integration-settings":
            try:
                with connect_db() as db:
                    settings = _read_integration_settings(db)
                    settings["holidays"] = [
                        dict(row) for row in db.execute(
                            "SELECT holiday_date AS date, description, source FROM holidays ORDER BY holiday_date"
                        )
                    ]
                    self._send_json(
                        HTTPStatus.OK, settings
                    )
            except sqlite3.Error as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Database error: {exc}"},
                )
            return
        if parsed.path == "/api/status":
            try:
                with connect_db() as db:
                    status = _automation_status(db)
                    session_date = status["preferred_session_date"]
                    preview = _get_session_preview(DB_PATH, session_date)
                    if preview and not (
                        status["session_for_next"]
                        and status["session_for_next"]["status"] == "complete"
                    ):
                        status["session_for_next"] = {
                            "session_date": preview["session_date"],
                            "data_as_of": preview["data_as_of"],
                            "created_at": preview["created_at"],
                            "status": "preview",
                            "error_message": "",
                        }
                    key = _session_state_key(DB_PATH, session_date)
                    with SESSION_PREVIEW_LOCK:
                        status["session_error"] = SESSION_LAST_ERROR.get(key, "")
                    self._send_json(HTTPStatus.OK, status)
            except sqlite3.Error as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Database error: {exc}"},
                )
            except RequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/nifty-live":
            try:
                self._send_json(HTTPStatus.OK, _nifty_live_quote())
            except DhanApiError as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            except RequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.Error as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Database error: {exc}"},
                )
            return
        if parsed.path.startswith("/api/stock/"):
            self._stock_get(parsed)
            return
        if parsed.path != "/api/dashboard":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})
            return
        values = parse_qs(parsed.query).get("date")
        try:
            with connect_db() as db:
                selected = (
                    _parse_iso_date(values[0], "Date")
                    if values
                    else date.fromisoformat(
                        _automation_status(db)["preferred_session_date"]
                    )
                )
                preview = _get_session_preview(DB_PATH, selected.isoformat())
                _validate_dashboard_session_date(
                    db, selected, datetime.now(IST), preview
                )
                self._send_json(
                    HTTPStatus.OK,
                    _build_dashboard(
                        db,
                        selected,
                        preview=preview,
                        preview_history=_list_session_previews(DB_PATH),
                        allow_cached_quotes=(
                            selected <= datetime.now(IST).date() or preview is not None
                        ),
                    ),
                )
        except RequestError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except sqlite3.Error as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})

    def _do_POST(self) -> None:
        global DHAN_AUTH_PENDING_SINCE
        path = urlparse(self.path).path
        try:
            if path == "/api/license/activate":
                result = activate_license(_json_body(self), DB_PATH)
                self._send_json(HTTPStatus.OK, result)
                return
            if path != "/api/shutdown" and not _strategy_for_api(path) and not self._require_active_license():
                return
            if path == "/api/restore":
                content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type not in {
                    "application/vnd.sqlite3",
                    "application/x-sqlite3",
                    "application/octet-stream",
                }:
                    raise RequestError("Upload a Kryllix Trade SQLite backup file.")
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise RequestError("The backup upload size is invalid.") from exc
                if length <= 0 or length > MAX_BACKUP_BYTES:
                    raise RequestError("Choose a backup file smaller than 100 MB.")
                backup = self.rfile.read(length)
                if len(backup) != length:
                    raise RequestError("The backup upload was incomplete. Try again.")
                result = _restore_database_backup(backup, DB_PATH)
                self._send_json(HTTPStatus.OK, result)
                return
            payload = _json_body(self)
            if path == "/api/strategies":
                self._send_json(HTTPStatus.OK, _update_strategy_control(DB_PATH, payload))
                return
            if path == "/api/backtest":
                start = _parse_iso_date(payload.get("from_date"), "Start date")
                end = _parse_iso_date(payload.get("to_date"), "End date")
                if end < start:
                    raise RequestError("The backtest end date must be on or after its start date.")
                if end > _backtest_through_date():
                    raise RequestError(
                        "That session is not available for backtesting yet. Today's saved session "
                        "becomes available after 3:30 PM IST; use Live Test during market hours."
                    )
                run_id = uuid.uuid4().hex
                with connect_db() as db:
                    running = db.execute(
                        "SELECT 1 FROM backtest_runs WHERE status = 'running' LIMIT 1"
                    ).fetchone()
                    if running:
                        raise RequestError("A backtest is already running. Wait for it to finish.")
                    records = _prepare_backtest_records(db, start, end)
                    if not records:
                        raise RequestError(
                            "No saved sessions with qualifying option setups exist in this date range."
                        )
                    total = len({record["security_id"] for record in records})
                    created_at = datetime.now(IST).isoformat(timespec="seconds")
                    db.execute(
                        """
                        INSERT INTO backtest_runs
                            (run_id, status, from_date, to_date, progress, total,
                             created_at, updated_at)
                        VALUES (?, 'running', ?, ?, 0, ?, ?, ?)
                        """,
                        (run_id, start.isoformat(), end.isoformat(), total, created_at, created_at),
                    )
                threading.Thread(
                    target=_run_backtest_worker,
                    args=(run_id, DB_PATH, start, end),
                    daemon=True,
                ).start()
                with connect_db() as db:
                    self._send_json(
                        HTTPStatus.ACCEPTED, _backtest_run_payload(db, run_id)
                    )
                return
            if path == "/api/alerts/test":
                if not _send_desktop_notification(
                    f"{STRATEGY_NAME} · Test alert",
                    "Desktop alerts are working. You will be notified when a setup hits entry, target or stop loss.",
                ):
                    raise RequestError(
                        "The system could not show the notification. Check that notifications "
                        "are allowed for this app (Windows: Focus assist / Do not disturb; "
                        "macOS: System Settings → Notifications → Script Editor)."
                    )
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if path == "/api/market-report/sync":
                _market_holdings_payload(
                    DB_PATH, HOLDINGS_MAX_LOOKBACK_DAYS, live_quotes=False
                )
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if path == "/api/live-test":
                    self._send_json(HTTPStatus.OK, _start_live_test(DB_PATH))
                    return
            if path == "/api/shutdown":
                supplied_token = payload.get("runtime_token")
                if supplied_token is not None and (
                    not APP_SHUTDOWN_TOKEN
                    or not isinstance(supplied_token, str)
                    or not secrets.compare_digest(
                        supplied_token, APP_SHUTDOWN_TOKEN
                    )
                ):
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "The shutdown request is not for this app instance."},
                    )
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if path == "/api/dhan/credentials":
                with connect_db() as db:
                    save_dhan_credentials(db, payload)
                with DHAN_AUTH_PENDING_LOCK:
                    DHAN_AUTH_PENDING_SINCE = None
                result: dict[str, Any] = {"ok": True, "authorized": False}
                with connect_db() as db:
                    auto = _dhan_auto_authorization_configured(
                        _load_dhan_credentials(db)
                    )
                    if auto:
                        try:
                            authorized = _ensure_dhan_credentials(db)
                            result["authorized"] = True
                            result["access_token_expiry"] = authorized[
                                "access_token_expiry"
                            ]
                        except RequestError as exc:
                            result["warning"] = str(exc)
                result["auto_authorization"] = auto
                self._send_json(HTTPStatus.OK, result)
                return
            if path == "/api/dhan/auth/start":
                with connect_db() as db:
                    credentials = _load_dhan_credentials(db)
                if (
                    not credentials
                    or not credentials.get("client_id")
                    or not credentials.get("api_key")
                    or not credentials.get("api_secret")
                ):
                    raise RequestError("Save your Dhan client ID, API key, and API secret first.")
                with DHAN_AUTH_PENDING_LOCK:
                    DHAN_AUTH_PENDING_SINCE = None
                try:
                    _ensure_dhan_callback_server()
                except OSError as exc:
                    raise RequestError(
                        f"Could not start Dhan's local callback on port {DHAN_CALLBACK_PORT}. "
                        "Close the app using that port and retry."
                    ) from exc
                consent_id = _generate_dhan_consent(credentials)
                with DHAN_AUTH_PENDING_LOCK:
                    DHAN_AUTH_PENDING_SINCE = time.monotonic()
                login_query = urlencode({"consentAppId": consent_id})
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "authorization_url": (
                            f"{DHAN_AUTH}/login/consentApp-login?{login_query}"
                        ),
                        "redirect_uri": DHAN_CALLBACK_URI,
                    },
                )
                return
            if path == "/api/dhan/test":
                with connect_db() as db:
                    credentials = _ensure_dhan_credentials(db)
                if credentials is None:
                    raise RequestError("Enter and save your Dhan credentials first.")
                profile = _load_profile(DhanApi(credentials))
                self._send_json(HTTPStatus.OK, {"ok": True, "profile": profile})
                return
            if path == "/api/dhan/create-session":
                result = create_next_trade_session()
                self._send_json(HTTPStatus.OK, result)
                return
            if path == "/api/dhan/save-session":
                session_date = _parse_iso_date(
                    payload.get("session_date"), "Session date"
                ).isoformat()
                result = save_next_trade_session(session_date=session_date)
                self._send_json(HTTPStatus.OK, result)
                return
            if path == "/api/holidays/sync":
                self._send_json(HTTPStatus.OK, sync_holidays())
                return
            if path == "/api/integration-settings":
                with connect_db() as db:
                    settings = update_integration_settings(db, payload)
                self._send_json(HTTPStatus.OK, settings)
                return
            if path == "/api/strategy-settings":
                with connect_db() as db:
                    settings = update_strategy_settings(db, payload)
                self._send_json(HTTPStatus.OK, settings)
                return
            if path.startswith("/api/stock/"):
                result = _stock_post(path, payload)
                if result is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})
                else:
                    self._send_json(HTTPStatus.OK, result)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})
        except DhanApiError as exc:
            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
        except RequestError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except sqlite3.Error as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
        except OSError as exc:
            self._send_json(
                HTTPStatus.BAD_GATEWAY,
                {"error": f"External data request failed: {exc}"},
            )

    def _do_DELETE(self) -> None:
        global DHAN_AUTH_PENDING_SINCE
        path = urlparse(self.path).path
        if path == "/api/license":
            try:
                self._send_json(
                    HTTPStatus.OK, deactivate_license(DB_PATH)
                )
            except sqlite3.Error as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Database error: {exc}"},
                )
            return
        if not _strategy_for_api(path) and not self._require_active_license():
            return
        session_match = re.fullmatch(r"/api/sessions/(\d{4}-\d{2}-\d{2})", path)
        if session_match:
            try:
                result = delete_saved_session(DB_PATH, session_match.group(1))
                self._send_json(HTTPStatus.OK, result)
            except RequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.Error as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Database error: {exc}"},
                )
            return
        if path == "/api/alerts" or re.fullmatch(r"/api/alerts/\d+", path):
            try:
                alert_id = None if path == "/api/alerts" else int(path.rsplit("/", 1)[1])
                self._send_json(HTTPStatus.OK, dismiss_alerts(DB_PATH, alert_id))
            except RequestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.Error as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"}
                )
            return
        if path == "/api/live-test":
            try:
                with connect_db() as db:
                    db.execute(
                        "UPDATE live_tests SET status = 'stopped', updated_at = ? WHERE test_id = 1",
                        (datetime.now(IST).isoformat(timespec="seconds"),),
                    )
                    self._send_json(HTTPStatus.OK, _live_test_payload(db))
            except sqlite3.Error as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Database error: {exc}"})
            return
        if path == "/api/dhan/credentials":
            try:
                with connect_db() as db:
                    _revoke_dhan_credentials(db)
                DHAN_TOKEN_STATE.update(last_attempt=None, last_error="")
                with DHAN_AUTH_PENDING_LOCK:
                    DHAN_AUTH_PENDING_SINCE = None
                self._send_json(HTTPStatus.OK, {"ok": True})
            except sqlite3.Error as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Database error: {exc}"},
                )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})

    def log_message(self, format: str, *args: Any) -> None:
        message = re.sub(
            r"(?i)(tokenId=)[^&\s]+",
            r"\1[REDACTED]",
            format % args,
        )
        _console_log(f"[{self.log_date_time_string()}] {message}")


def _finish_dhan_authorization(token_id: str, path: Path = DB_PATH) -> None:
    global DHAN_AUTH_PENDING_SINCE
    if len(token_id) > 2048 or re.search(r"[\x00-\x20\x7f]", token_id):
        raise RequestError("Dhan returned an invalid consent token ID.")
    with DHAN_AUTH_PENDING_LOCK:
        started = DHAN_AUTH_PENDING_SINCE
        DHAN_AUTH_PENDING_SINCE = None
    if started is None:
        raise RequestError("No Dhan authorization is pending. Start the consent flow again.")
    if time.monotonic() - started > 600:
        raise RequestError("Dhan authorization timed out. Start the consent flow again.")
    with connect_db(path) as db:
        credentials = _load_dhan_credentials(db)
    if not credentials or not credentials.get("api_key") or not credentials.get("api_secret"):
        raise RequestError("Save your Dhan API credentials and restart authorization.")
    authorized = _consume_dhan_consent(credentials, token_id)
    with connect_db(path) as db:
        _save_dhan_credentials(db, authorized)


def _ensure_dhan_callback_server() -> None:
    global DHAN_CALLBACK_SERVER, DHAN_CALLBACK_THREAD
    with DHAN_CALLBACK_LOCK:
        if DHAN_CALLBACK_SERVER is not None:
            return
        server = ThreadingHTTPServer(
            (DHAN_CALLBACK_HOST, DHAN_CALLBACK_PORT), AppHandler
        )
        server.daemon_threads = True
        thread = threading.Thread(
            target=server.serve_forever,
            name="dhan-oauth-callback",
            daemon=True,
        )
        thread.start()
        DHAN_CALLBACK_SERVER = server
        DHAN_CALLBACK_THREAD = thread


def _stop_dhan_callback_server() -> None:
    global DHAN_CALLBACK_SERVER, DHAN_CALLBACK_THREAD
    with DHAN_CALLBACK_LOCK:
        server = DHAN_CALLBACK_SERVER
        thread = DHAN_CALLBACK_THREAD
        DHAN_CALLBACK_SERVER = None
        DHAN_CALLBACK_THREAD = None
    if server is not None:
        server.shutdown()
        server.server_close()
    if thread is not None:
        thread.join(timeout=3)


def _acquire_app_mutex() -> Any | None:
    if os.name != "nt":
        # Single-instance guard for macOS/Linux: an exclusive lock on a file in the data folder.
        import fcntl

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        lock_file = open(DATA_DIR / "app.lock", "w")
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock_file.close()
            return None
        return lock_file  # kept open for the life of the process
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = (
        ctypes.c_void_p,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.LPCWSTR,
    )
    create_mutex.restype = ctypes.wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.wintypes.HANDLE,)
    close_handle.restype = ctypes.wintypes.BOOL
    handle = create_mutex(None, False, APP_MUTEX_NAME)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        close_handle(handle)
        return None
    return handle


def _app_network_url(port: int) -> str:
    try:
        addresses = socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM
        )
        for _family, _type, _proto, _name, sockaddr in addresses:
            address = ipaddress.IPv4Address(sockaddr[0])
            if not (address.is_loopback or address.is_link_local or address.is_unspecified):
                return f"http://{address}:{port}/"
    except OSError as exc:
        _console_log(f"Could not discover this PC's LAN IP: {exc}")
    _console_log("No LAN IPv4 address is available. Connect to Wi-Fi or Ethernet for network access.")
    return f"http://127.0.0.1:{port}/"


def _write_runtime_state(port: int, token: str, *, lan_access: bool = False) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary_path = RUNTIME_PATH.with_suffix(f".{os.getpid()}.tmp")
    temporary_path.write_text(
        json.dumps(
            {"pid": os.getpid(), "port": port, "token": token, "lan_access": lan_access},
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    os.replace(temporary_path, RUNTIME_PATH)

def _read_runtime_state() -> dict[str, Any] | None:
    try:
        state = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise RequestError("The running app state could not be read.") from exc
    if not isinstance(state, dict):
        raise RequestError("The running app state is invalid.")
    pid = state.get("pid")
    port = state.get("port")
    token = state.get("token")
    if (
        not isinstance(pid, int)
        or pid <= 0
        or not isinstance(port, int)
        or not 1 <= port <= 65535
        or not isinstance(token, str)
        or not token
    ):
        raise RequestError("The running app state is invalid.")
    return state


def _remove_runtime_state(token: str) -> None:
    try:
        state = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, json.JSONDecodeError):
        return
    if (
        isinstance(state, dict)
        and state.get("pid") == os.getpid()
        and state.get("token") == token
    ):
        RUNTIME_PATH.unlink(missing_ok=True)


def _open_running_app(timeout: float = 5) -> str:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while True:
        try:
            state = _read_runtime_state()
            if state is not None:
                url = f"http://127.0.0.1:{state['port']}/"
                with urllib.request.urlopen(url, timeout=1) as response:
                    page = response.read(64 * 1024)
                    if (
                        response.status != HTTPStatus.OK
                        or b"<title>Kryllix Trade" not in page
                    ):
                        raise RequestError(
                            "The existing app's local page did not respond correctly."
                        )
                browser_url = _app_network_url(state["port"]) if state.get("lan_access") else url
                webbrowser.open(browser_url)
                return browser_url
        except (RequestError, urllib.error.URLError, OSError) as exc:
            last_error = exc
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    raise RequestError(
        "Kryllix Trade is already running, but its existing page could not be opened."
    ) from last_error


def _wait_for_process_exit(pid: int, timeout: float = 15) -> None:
    if os.name != "nt":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = (
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.DWORD,
    )
    open_process.restype = ctypes.wintypes.HANDLE
    wait_for_single_object = kernel32.WaitForSingleObject
    wait_for_single_object.argtypes = (
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
    )
    wait_for_single_object.restype = ctypes.wintypes.DWORD
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.wintypes.HANDLE,)
    close_handle.restype = ctypes.wintypes.BOOL
    handle = open_process(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = wait_for_single_object(handle, int(timeout * 1000))
        if result == 0x00000102:
            raise RequestError(
                "Kryllix Trade did not close in time. Stop it and retry installation."
            )
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        close_handle(handle)


def _windows_process_image_path(pid: int) -> str | None:
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = (
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.DWORD,
    )
    open_process.restype = ctypes.wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.wintypes.HANDLE,)
    close_handle.restype = ctypes.wintypes.BOOL
    handle = open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return None
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        query_image = kernel32.QueryFullProcessImageNameW
        query_image.argtypes = (
            ctypes.wintypes.HANDLE,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.LPWSTR,
            ctypes.POINTER(ctypes.wintypes.DWORD),
        )
        query_image.restype = ctypes.wintypes.BOOL
        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.wintypes.DWORD(len(buffer))
        if not query_image(handle, 0, buffer, ctypes.byref(length)):
            if ctypes.get_last_error() == 87:
                return None
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value
    finally:
        close_handle(handle)


def _process_parent_id(pid: int) -> int | None:
    if os.name != "nt":
        return None

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.wintypes.DWORD),
            ("cntUsage", ctypes.wintypes.DWORD),
            ("th32ProcessID", ctypes.wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.wintypes.DWORD),
            ("cntThreads", ctypes.wintypes.DWORD),
            ("th32ParentProcessID", ctypes.wintypes.DWORD),
            ("pcPriClassBase", ctypes.wintypes.LONG),
            ("dwFlags", ctypes.wintypes.DWORD),
            ("szExeFile", ctypes.wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot_processes = kernel32.CreateToolhelp32Snapshot
    snapshot_processes.argtypes = (
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
    )
    snapshot_processes.restype = ctypes.wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.wintypes.HANDLE,)
    close_handle.restype = ctypes.wintypes.BOOL
    snapshot = snapshot_processes(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        first_process = kernel32.Process32FirstW
        first_process.argtypes = (
            ctypes.wintypes.HANDLE,
            ctypes.POINTER(ProcessEntry32W),
        )
        first_process.restype = ctypes.wintypes.BOOL
        next_process = kernel32.Process32NextW
        next_process.argtypes = (
            ctypes.wintypes.HANDLE,
            ctypes.POINTER(ProcessEntry32W),
        )
        next_process.restype = ctypes.wintypes.BOOL
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(entry)
        if not first_process(snapshot, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        while True:
            if entry.th32ProcessID == pid:
                return entry.th32ParentProcessID
            if not next_process(snapshot, ctypes.byref(entry)):
                break
        return None
    finally:
        close_handle(snapshot)


def _running_app_bootstrap_pid(pid: int) -> int | None:
    if os.name != "nt":
        return None
    child_image = _windows_process_image_path(pid)
    if not child_image or Path(child_image).name.casefold() != "kryllixtrade.exe":
        return None
    parent_pid = _process_parent_id(pid)
    if not parent_pid or parent_pid == pid:
        return None
    parent_image = _windows_process_image_path(parent_pid)
    if parent_image and os.path.normcase(os.path.abspath(parent_image)) == os.path.normcase(
        os.path.abspath(child_image)
    ):
        return parent_pid
    return None


def _wait_for_running_app_exit(pid: int, bootstrap_pid: int | None) -> None:
    _wait_for_process_exit(pid)
    if bootstrap_pid is not None:
        _wait_for_process_exit(bootstrap_pid)


def _request_running_app_shutdown() -> None:
    state = _read_runtime_state()
    if state is None:
        return
    pid = state.get("pid")
    port = state.get("port")
    token = state.get("token")
    try:
        bootstrap_pid = _running_app_bootstrap_pid(pid)
    except OSError as exc:
        raise RequestError(
            "Could not verify the running app process before shutdown."
        ) from exc
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/shutdown",
        data=json.dumps({"runtime_token": token}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            if response.status != HTTPStatus.OK:
                raise RequestError("The running app rejected the shutdown request.")
    except (urllib.error.URLError, OSError) as exc:
        try:
            _wait_for_running_app_exit(pid, bootstrap_pid)
        except RequestError as wait_error:
            raise RequestError(
                "Could not close the running app. Stop Kryllix Trade and retry."
            ) from wait_error
    else:
        _wait_for_running_app_exit(pid, bootstrap_pid)


def _uninstall_cleanup(*, clear_data: bool, clear_dhan_credentials: bool) -> None:
    if clear_data:
        for path in (
            Path(f"{DB_PATH}-wal"),
            Path(f"{DB_PATH}-shm"),
            DB_PATH,
        ):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        try:
            DATA_DIR.rmdir()
        except FileNotFoundError:
            pass
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise
        return
    if clear_dhan_credentials and DB_PATH.is_file():
        with connect_db(DB_PATH) as db:
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'dhan_credentials'"
            ).fetchone()
            if table:
                _revoke_dhan_credentials(db)


AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "KryllixTrade"


def _autostart_command() -> str | None:
    """Login command for the installed executable; none when running from source."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return None
    return f'"{sys.executable}" --background'


def _autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)[0])
    except OSError:
        return False


def _set_autostart(enabled: bool) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as key:
        if enabled:
            command = _autostart_command()
            if command is None:
                raise RequestError("Start with Windows is available in the installed app.")
            winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except FileNotFoundError:
                pass


class _TrayController:
    """Menu contents and actions for the system-tray icon (no windowing code here)."""

    PAGES = {"open": "", "holdings": "#holdings", "report": "#report"}

    def __init__(self, url: str, shutdown: Any, path: Path | None = None) -> None:
        self.url = url
        self.shutdown = shutdown
        self.path = path or DB_PATH

    def _status(self) -> tuple[str, str]:
        current = datetime.now(IST)
        today = current.date().isoformat()
        with connect_db(self.path) as db:
            open_count = db.execute(
                "SELECT COUNT(*) FROM market_entries WHERE outcome = 'open'"
            ).fetchone()[0]
            pnl = db.execute(
                """
                SELECT COALESCE(SUM(pnl), 0) FROM market_entries
                WHERE substr(entry_time, 1, 10) = ? OR substr(exit_time, 1, 10) = ?
                """,
                (today, today),
            ).fetchone()[0]
            trading_day = _calendar_status(db, current.date())["is_trading_day"]
            automation = _automation_status(db, current)
        market = (
            "NSE open" if trading_day and _live_test_can_start(current)
            else "NSE closed"
        )
        dhan = "Dhan connected" if automation["access_token_valid"] else "Dhan not connected"
        return (
            f"{market} · {dhan}",
            f"Open entries: {open_count} · Today's P&L: {_inr(pnl)}",
        )

    def menu(self) -> list[dict[str, Any]]:
        try:
            lines = list(self._status())
            with connect_db(self.path) as db:
                strategy = _read_strategy_settings(db)
                alerts = _read_integration_settings(db)["desktop_alerts"]
        except (sqlite3.Error, RequestError, OSError, ValueError):
            lines, alerts = ["Status unavailable", ""], True
            strategy = {"auto_generate_session": True, "auto_save_session": False}
        separator: dict[str, Any] = {"separator": True}
        return [
            {"key": "open", "label": f"Open {APP_NAME}", "default": True},
            {"key": "holdings", "label": "Market & Holdings"},
            {"key": "report", "label": "Market Report"},
            separator,
            *({"key": f"status{i}", "label": text, "enabled": False} for i, text in enumerate(lines) if text),
            separator,
            {"key": "alerts", "label": "Desktop alerts", "checked": alerts},
            {"key": "auto_generate", "label": "Generate session automatically after cutoff",
             "checked": strategy["auto_generate_session"]},
            {"key": "auto_save", "label": "Save generated session automatically",
             "checked": strategy["auto_save_session"], "enabled": strategy["auto_generate_session"]},
            separator,
            {"key": "generate_now", "label": "Generate session now"},
            {"key": "sync_entries", "label": "Sync entries now"},
            separator,
            {"key": "autostart", "label": "Start with Windows", "checked": _autostart_enabled(),
             "enabled": _autostart_command() is not None},
            separator,
            {"key": "version", "label": f"{APP_NAME} v{APP_VERSION}", "enabled": False},
            {"key": "exit", "label": "Quit and Exit"},
        ]

    def _toggle_strategy(self, key: str) -> None:
        with connect_db(self.path) as db:
            current = _read_strategy_settings(db)
            update = {key: not current[key]}
            if key == "auto_generate_session" and not update[key]:
                update["auto_save_session"] = False
            update_strategy_settings(db, update)

    def _background(self, work: Any, title: str) -> None:
        def run() -> None:
            try:
                message = work()
            except (RequestError, sqlite3.Error, OSError, ValueError) as exc:
                message = f"Could not finish: {exc}"
            _send_desktop_notification(f"{APP_NAME} · {title}", message, f"tray-{title}")

        threading.Thread(target=run, name="tray-action", daemon=True).start()

    def _generate_now(self) -> str:
        result = create_next_trade_session(self.path)
        if result.get("already_exists"):
            return f"The session for {result['session_date']} is already saved."
        with connect_db(self.path) as db:
            auto_save = _read_strategy_settings(db)["auto_save_session"]
        if auto_save:
            save_next_trade_session(self.path, result["session_date"])
            return f"Session for {result['session_date']} generated and saved."
        return f"Session preview for {result['session_date']} is ready. Open Overview to confirm and save."

    def _sync_entries(self) -> str:
        _market_holdings_payload(self.path, HOLDINGS_MAX_LOOKBACK_DAYS, live_quotes=False)
        with connect_db(self.path) as db:
            count = db.execute("SELECT COUNT(*) FROM market_entries").fetchone()[0]
        return f"Entries synced. {count} saved in the Market Report."

    def invoke(self, key: str) -> None:
        if key in self.PAGES:
            webbrowser.open(self.url + self.PAGES[key])
        elif key == "alerts":
            with connect_db(self.path) as db:
                enabled = _read_integration_settings(db)["desktop_alerts"]
                update_integration_settings(db, {"desktop_alerts": not enabled})
        elif key == "auto_generate":
            self._toggle_strategy("auto_generate_session")
        elif key == "auto_save":
            self._toggle_strategy("auto_save_session")
        elif key == "generate_now":
            self._background(self._generate_now, "Session")
        elif key == "sync_entries":
            self._background(self._sync_entries, "Entries")
        elif key == "autostart":
            try:
                _set_autostart(not _autostart_enabled())
            except (RequestError, OSError) as exc:
                _send_desktop_notification(APP_NAME, str(exc), "tray-autostart")
        elif key == "exit":
            self.shutdown()


class _WindowsTray:
    """Notification-area icon built on ctypes, so no extra package is needed."""

    WM_CLOSE, WM_DESTROY, WM_NULL, WM_USER = 0x0010, 0x0002, 0x0000, 0x0400
    WM_LBUTTONDBLCLK, WM_RBUTTONUP = 0x0203, 0x0205

    def __init__(self, controller: _TrayController) -> None:
        self.controller = controller
        self.hwnd: int | None = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="tray-icon", daemon=True)

    def start(self) -> bool:
        self.thread.start()
        return self.ready.wait(5) and self.hwnd is not None

    def stop(self) -> None:
        if self.hwnd:
            ctypes.WinDLL("user32").PostMessageW(ctypes.c_void_p(self.hwnd), self.WM_CLOSE, 0, 0)
        self.thread.join(timeout=3)

    def _run(self) -> None:
        wt = ctypes.wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        lresult = ctypes.c_ssize_t
        wndproc_type = ctypes.WINFUNCTYPE(lresult, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)

        class WndClass(ctypes.Structure):
            _fields_ = [
                ("style", ctypes.c_uint), ("lpfnWndProc", wndproc_type), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", ctypes.c_wchar_p), ("lpszClassName", ctypes.c_wchar_p),
            ]

        class NotifyIconData(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD), ("hWnd", ctypes.c_void_p), ("uID", ctypes.c_uint),
                ("uFlags", ctypes.c_uint), ("uCallbackMessage", ctypes.c_uint),
                ("hIcon", ctypes.c_void_p), ("szTip", ctypes.c_wchar * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", ctypes.c_wchar * 256),
                ("uTimeout", ctypes.c_uint), ("szInfoTitle", ctypes.c_wchar * 64),
                ("dwInfoFlags", wt.DWORD), ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", ctypes.c_void_p),
            ]

        user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        user32.DefWindowProcW.restype = lresult
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WndClass)]
        user32.CreateWindowExW.argtypes = [
            wt.DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, wt.DWORD, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ]
        user32.CreateWindowExW.restype = ctypes.c_void_p
        user32.DestroyWindow.argtypes = [ctypes.c_void_p]
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
        user32.CreatePopupMenu.restype = ctypes.c_void_p
        user32.AppendMenuW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p]
        user32.SetMenuDefaultItem.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        user32.TrackPopupMenu.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
        ]
        user32.DestroyMenu.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        user32.LoadImageW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.LoadIconW.restype = ctypes.c_void_p
        user32.RegisterWindowMessageW.argtypes = [ctypes.c_wchar_p]
        shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NotifyIconData)]
        shell32.ExtractIconW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
        shell32.ExtractIconW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p

        instance = kernel32.GetModuleHandleW(None)
        icon_file = ASSET_DIR / "assets" / "KryllixTrade.ico"
        icon = None
        if icon_file.is_file():
            icon = user32.LoadImageW(None, str(icon_file), 1, 0, 0, 0x10 | 0x40)
        if not icon and getattr(sys, "frozen", False):
            icon = shell32.ExtractIconW(instance, sys.executable, 0)
            icon = icon if icon and icon != 1 else None
        if not icon:
            icon = user32.LoadIconW(None, ctypes.c_void_p(32512))
        callback_message = self.WM_USER + 20
        taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

        def notify(action: int) -> None:
            data = NotifyIconData()
            data.cbSize = ctypes.sizeof(NotifyIconData)
            data.hWnd = self.hwnd
            data.uID = 1
            data.uFlags = 0x1 | 0x2 | 0x4
            data.uCallbackMessage = callback_message
            data.hIcon = icon
            data.szTip = f"{APP_NAME} — running in the background"
            shell32.Shell_NotifyIconW(action, ctypes.byref(data))

        def show_menu(hwnd: int) -> None:
            items = self.controller.menu()
            menu = user32.CreatePopupMenu()
            keys: dict[int, str] = {}
            try:
                for number, item in enumerate(items, start=1):
                    if item.get("separator"):
                        user32.AppendMenuW(menu, 0x800, 0, None)
                        continue
                    flags = 0x0 | (0x8 if item.get("checked") else 0) | (0 if item.get("enabled", True) else 0x3)
                    user32.AppendMenuW(menu, flags, number, item["label"].replace("&", "&&"))
                    keys[number] = item["key"]
                    if item.get("default"):
                        user32.SetMenuDefaultItem(menu, number, 0)
                point = wt.POINT()
                user32.GetCursorPos(ctypes.byref(point))
                user32.SetForegroundWindow(hwnd)
                chosen = user32.TrackPopupMenu(menu, 0x100 | 0x80 | 0x2 | 0x20, point.x, point.y, 0, hwnd, None)
                user32.PostMessageW(hwnd, self.WM_NULL, 0, 0)
            finally:
                user32.DestroyMenu(menu)
            if chosen in keys:
                self.controller.invoke(keys[chosen])

        def on_message(hwnd: int, message: int, wparam: int, lparam: int) -> int:
            try:
                if message == callback_message:
                    event = lparam & 0xFFFF
                    if event == self.WM_LBUTTONDBLCLK:
                        self.controller.invoke("open")
                    elif event == self.WM_RBUTTONUP:
                        show_menu(hwnd)
                    return 0
                if message == taskbar_created:
                    notify(0)
                    return 0
                if message == self.WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if message == self.WM_DESTROY:
                    notify(2)
                    user32.PostQuitMessage(0)
                    return 0
            except Exception as exc:  # a failing menu action must not kill the icon
                _console_log(f"Tray: {exc}")
                return 0
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        procedure = wndproc_type(on_message)
        window_class = WndClass()
        window_class.lpfnWndProc = procedure
        window_class.hInstance = instance
        window_class.lpszClassName = "KryllixTradeTrayWindow"
        if not user32.RegisterClassW(ctypes.byref(window_class)):
            self.ready.set()
            return
        self.hwnd = user32.CreateWindowExW(
            0, "KryllixTradeTrayWindow", APP_NAME, 0, 0, 0, 0, 0, None, None, instance, None
        )
        if not self.hwnd:
            self.ready.set()
            return
        notify(0)
        self.ready.set()
        message = wt.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        self.hwnd = None


def _start_tray(url: str, shutdown: Any) -> _WindowsTray | None:
    """Shows the notification-area icon on Windows; other systems run without one."""
    if os.name != "nt":
        return None
    try:
        tray = _WindowsTray(_TrayController(url, shutdown))
        return tray if tray.start() else None
    except (OSError, AttributeError, ValueError) as exc:
        _console_log(f"Tray icon unavailable: {exc}")
        return None


def main() -> int:
    global APP_SHUTDOWN_TOKEN, _APP_MUTEX_HANDLE
    arguments = sys.argv[1:]
    background = arguments == ["--background"]
    if background:
        arguments = []
    if arguments:
        if arguments == ["--shutdown"]:
            try:
                _request_running_app_shutdown()
            except RequestError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            return 0
        if arguments == ["--uninstall-clear-data"]:
            _uninstall_cleanup(clear_data=True, clear_dhan_credentials=True)
            return 0
        if arguments == ["--uninstall-clear-dhan-credentials"]:
            _uninstall_cleanup(clear_data=False, clear_dhan_credentials=True)
            return 0
        return 2
    _APP_MUTEX_HANDLE = _acquire_app_mutex()
    if _APP_MUTEX_HANDLE is None:
        if background:
            return 0
        try:
            url = _open_running_app()
        except RequestError as exc:
            if sys.stderr is not None:
                print(str(exc), file=sys.stderr)
            return 1
        if sys.stdout is not None:
            print(f"{APP_NAME} is already running at {url}")
        return 0
    initialize_db()
    _recover_interrupted_backtests()
    server = ThreadingHTTPServer(("0.0.0.0", 0), AppHandler)
    _host, port = server.server_address
    url = _app_network_url(port)
    APP_SHUTDOWN_TOKEN = secrets.token_urlsafe(32)
    _write_runtime_state(port, APP_SHUTDOWN_TOKEN, lan_access=True)
    stop_scheduler = threading.Event()
    session_scheduler = threading.Thread(
        target=_session_scheduler,
        args=(stop_scheduler,),
        name="dhan-session-scheduler",
        daemon=True,
    )
    holiday_scheduler = threading.Thread(
        target=_holiday_scheduler,
        args=(stop_scheduler,),
        name="holiday-calendar-scheduler",
        daemon=True,
    )
    token_scheduler = threading.Thread(
        target=_dhan_token_scheduler,
        args=(stop_scheduler,),
        name="dhan-token-scheduler",
        daemon=True,
    )
    live_monitor = threading.Thread(
        target=_live_monitor,
        args=(stop_scheduler,),
        name="live-monitor",
        daemon=True,
    )
    live_monitor.start()
    session_scheduler.start()
    stock_scheduler = threading.Thread(
        target=_stock_scheduler,
        args=(stop_scheduler,),
        name="stock-intraday-scheduler",
        daemon=True,
    )
    stock_scheduler.start()
    threading.Thread(
        target=_gap_scheduler,
        args=(stop_scheduler,),
        name="gap-check-scheduler",
        daemon=True,
    ).start()
    holiday_scheduler.start()
    token_scheduler.start()
    if sys.stdout is not None:
        print(f"{APP_NAME} is running at {url}")
    if not background:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    tray = _start_tray(
        url, lambda: threading.Thread(target=server.shutdown, daemon=True).start()
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if sys.stdout is not None:
            print("\nShutting down Kryllix Trade.")
    finally:
        if tray is not None:
            tray.stop()
        stop_scheduler.set()
        server.server_close()
        session_scheduler.join(timeout=3)
        holiday_scheduler.join(timeout=3)
        token_scheduler.join(timeout=3)
        live_monitor.join(timeout=3)
        stock_scheduler.join(timeout=3)
        _stop_dhan_callback_server()
        _remove_runtime_state(APP_SHUTDOWN_TOKEN)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
