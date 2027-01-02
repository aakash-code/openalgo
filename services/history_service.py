import importlib
import os
import re
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
import pytz

from database.auth_db import get_auth_token_broker
from database.token_db import get_token
from services.broker_busy import BrokerBusyError, broker_busy_result
from utils import real_threading, stream_registry
from utils.broker_backpressure import check_queue_wait
from utils.constants import VALID_EXCHANGES
from utils.logging import get_logger

# Initialize logger
logger = get_logger(__name__)

# Rate limiter: max 3 broker history API requests per second, evenly spaced.
#
# Each caller books the next free start time under a lock and then sleeps until
# it arrives, so concurrent callers are spaced one interval apart. The previous
# version read the time of the last call, slept, and wrote it back, all
# unlocked: callers arriving together computed their sleep from the same stale
# value, woke together, and reached the broker as a burst it rejects.
#
# The lock is a real one because the agent's tools reach this from a real OS
# thread. It guards two float operations; the sleep happens after it is released.
_MIN_HISTORY_INTERVAL = 0.35  # 350ms between calls (~3 req/sec, evenly spaced)
# A background caller gives way to charts for at most this long, then books
# its turn like anyone else. One of them (the single-symbol Historify download)
# runs inside a request, and giving way without a bound could hold that
# request for as long as charts keep the queue busy.
_BACKGROUND_YIELD_MAX = 10.0
_next_history_slot: float = 0.0
_history_slot_lock = real_threading.Lock()

# Background calls started in the last minute, guarded by _history_slot_lock.
# Giving way decides who goes first, never how many go: on 19-Oct-2026
# TradeFinder's enrichment and the Writer Flow fill, all background, took every
# free turn of the pacer above, about 3,600 calls in 30 minutes against an
# Upstox allowance of 2,000 requests, and once that ran out every Upstox call
# waited minutes: quotes, the sandbox position book, charts, the minute beat.
# A broker whose allowance is counted over minutes declares how many background
# calls per minute it can afford (BACKGROUND_HISTORY_PER_MINUTE in its data
# module); a broker that declares nothing is not capped.
_background_starts: deque[float] = deque()


def _enforce_rate_limit(*, background: bool = False):
    """Wait for this request's turn (~3 per second).

    A background caller waits until the queue is empty before taking a turn,
    so a chart's request is never queued behind a download or a fill.

    Raises:
        BrokerBusyError: Only under the gthread worker, when the turn would
            come later than the market-data queue ceiling. The check runs
            before the slot is booked, so a refused request delays nobody.
    """
    global _next_history_slot
    give_way_until = time.monotonic() + _BACKGROUND_YIELD_MAX
    while True:
        with _history_slot_lock:
            now = time.monotonic()
            slot = max(now, _next_history_slot)
            wait = slot - now
            # A background caller (Historify downloads, the Writer Flow fill)
            # books a turn only when the queue is empty, so it is never more
            # than one turn ahead of a chart. Booked like everyone else, a
            # restart's 300-call fill sat ahead of the trader's next symbol
            # switch for the whole of it.
            if not background or wait <= 0 or now >= give_way_until:
                if not background:
                    check_queue_wait(wait, kind="data")
                _next_history_slot = slot + _MIN_HISTORY_INTERVAL
                break
        time.sleep(min(wait, _MIN_HISTORY_INTERVAL))
    if wait > 0:
        time.sleep(wait)


def _wait_for_background_budget(per_minute: int, max_wait: float | None = None) -> None:
    """Wait until fewer than `per_minute` background calls started in the last minute.

    `max_wait` bounds the wait for a caller a trader is waiting on (a Historify
    download inside a request); scheduler work passes None and waits its turn.
    """
    deadline = None if max_wait is None else time.monotonic() + max_wait
    while True:
        # Scheduler threads are joined before Python exits: a wait that outlived
        # the stop signal kept OpenAlgo running for minutes on 19-Oct-2026.
        if stream_registry.should_stop():
            return
        with _history_slot_lock:
            now = time.monotonic()
            while _background_starts and now - _background_starts[0] >= 60.0:
                _background_starts.popleft()
            if len(_background_starts) < per_minute or (deadline is not None and now >= deadline):
                _background_starts.append(now)
                return
            wait = 60.0 - (now - _background_starts[0])
        if deadline is not None:
            wait = min(wait, max(deadline - now, 0.0))
        time.sleep(min(max(wait, 0.05), 1.0))


def _background_budget(broker: str | None) -> int | None:
    """The background history calls per minute `broker` declares, or None."""
    if not broker:
        return None
    module = import_broker_module(broker)
    per_minute = getattr(module, "BACKGROUND_HISTORY_PER_MINUTE", None) if module else None
    return per_minute if isinstance(per_minute, int) and per_minute > 0 else None


def validate_symbol_exchange(symbol: str, exchange: str) -> tuple[bool, str | None]:
    """
    Validate that a symbol exists for the given exchange.

    Args:
        symbol: Trading symbol
        exchange: Exchange (e.g., NSE, NFO)

    Returns:
        Tuple of (is_valid, error_message)
    """
    # Validate exchange
    exchange_upper = exchange.upper()
    if exchange_upper not in VALID_EXCHANGES:
        return False, f"Invalid exchange '{exchange}'. Must be one of: {', '.join(VALID_EXCHANGES)}"

    # Validate symbol exists in master contract
    token = get_token(symbol, exchange_upper)
    if token is None:
        return (
            False,
            f"Symbol '{symbol}' not found for exchange '{exchange}'. Please verify the symbol name and ensure master contracts are downloaded.",
        )

    return True, None


def import_broker_module(broker_name: str) -> Any | None:
    """
    Dynamically import the broker-specific data module.

    Args:
        broker_name: Name of the broker

    Returns:
        The imported module or None if import fails
    """
    try:
        module_path = f"broker.{broker_name}.api.data"
        broker_module = importlib.import_module(module_path)
        return broker_module
    except ImportError as error:
        logger.error(f"Error importing broker module '{module_path}': {error}")
        return None


def get_history_with_auth(
    auth_token: str,
    feed_token: str | None,
    broker: str,
    symbol: str,
    exchange: str,
    interval: str,
    start_date: str,
    end_date: str,
) -> tuple[bool, dict[str, Any], int]:
    """
    Get historical data for a symbol using provided auth tokens.

    Args:
        auth_token: Authentication token for the broker API
        feed_token: Feed token for market data (if required by broker)
        broker: Name of the broker
        symbol: Trading symbol
        exchange: Exchange (e.g., NSE, BSE)
        interval: Time interval (e.g., 1m, 5m, 15m, 1h, 1d)
        start_date: Start date in YYYY-MM-DD format
        end_date: End date in YYYY-MM-DD format

    Returns:
        Tuple containing:
        - Success status (bool)
        - Response data (dict)
        - HTTP status code (int)
    """
    # Validate symbol and exchange before making broker API call
    is_valid, error_msg = validate_symbol_exchange(symbol, exchange)
    if not is_valid:
        return False, {"status": "error", "message": error_msg}, 400

    broker_module = import_broker_module(broker)
    if broker_module is None:
        return False, {"status": "error", "message": "Broker-specific module not found"}, 404

    try:
        # Initialize broker's data handler based on broker's requirements
        if hasattr(broker_module.BrokerData.__init__, "__code__"):
            # Check number of parameters the broker's __init__ accepts
            param_count = broker_module.BrokerData.__init__.__code__.co_argcount
            if param_count > 2:  # More than self and auth_token
                data_handler = broker_module.BrokerData(auth_token, feed_token)
            else:
                data_handler = broker_module.BrokerData(auth_token)
        else:
            # Fallback to just auth token if we can't inspect
            data_handler = broker_module.BrokerData(auth_token)

        # Call the broker's get_history method
        df = data_handler.get_history(symbol, exchange, interval, start_date, end_date)

        if not isinstance(df, pd.DataFrame):
            raise ValueError("Invalid data format returned from broker")

        # Ensure all responses include 'oi' field, set to 0 if not present
        if "oi" not in df.columns:
            df["oi"] = 0

        return True, {"status": "success", "data": df.to_dict(orient="records")}, 200
    except BrokerBusyError as e:
        return broker_busy_result(e, f"History request for {exchange}:{symbol}")
    except Exception as e:
        logger.exception(f"Error in broker_module.get_history: {e}")
        return False, {"status": "error", "message": str(e)}, 500


def get_history_from_db(
    symbol: str, exchange: str, interval: str, start_date: str, end_date: str
) -> tuple[bool, dict[str, Any], int]:
    """
    Get historical data from DuckDB/Historify database.

    Args:
        symbol: Trading symbol
        exchange: Exchange (e.g., NSE, BSE)
        interval: Time interval (e.g., 1m, 5m, 15m, 1h, D, W, M, Q, Y)
        start_date: Start date in YYYY-MM-DD format
        end_date: End date in YYYY-MM-DD format

    Returns:
        Tuple containing:
        - Success status (bool)
        - Response data (dict)
        - HTTP status code (int)
    """
    try:
        from datetime import date, datetime

        from database.historify_db import get_ohlcv

        # Convert dates to timestamps (handle both string and date objects)
        if isinstance(start_date, date):
            start_dt = datetime.combine(start_date, datetime.min.time())
        else:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")

        if isinstance(end_date, date):
            end_dt = datetime.combine(end_date, datetime.min.time())
        else:
            end_dt = datetime.strptime(end_date, "%Y-%m-%d")

        # Set end_date to end of day
        end_dt = end_dt.replace(hour=23, minute=59, second=59)

        start_timestamp = int(start_dt.timestamp())
        end_timestamp = int(end_dt.timestamp())

        # Get data from DuckDB
        df = get_ohlcv(
            symbol=symbol,
            exchange=exchange,
            interval=interval,
            start_timestamp=start_timestamp,
            end_timestamp=end_timestamp,
        )

        if df.empty:
            return (
                False,
                {
                    "status": "error",
                    "message": f"No data found for {symbol}:{exchange} interval {interval} in local database. Download data first using Historify.",
                },
                404,
            )

        # Ensure 'oi' column exists
        if "oi" not in df.columns:
            df["oi"] = 0

        # Reorder columns to match API response format
        columns = ["timestamp", "open", "high", "low", "close", "volume", "oi"]
        df = df[columns]

        return True, {"status": "success", "data": df.to_dict(orient="records")}, 200

    except Exception as e:
        logger.exception(f"Error fetching history from DB: {e}")
        return False, {"status": "error", "message": str(e)}, 500


_FNO_EXPIRY = re.compile(r"^[A-Z0-9&-]+?(\d{2}[A-Z]{3}\d{2})(?:\d+(?:\.\d+)?(?:CE|PE)|FUT)$")


def _past_expiry(symbol: str) -> bool:
    """True for a future or option whose expiry date is before today (IST)."""
    m = _FNO_EXPIRY.match(symbol or "")
    if not m:
        return False
    try:
        expiry = datetime.strptime(m.group(1).title(), "%d%b%y").date()
    except ValueError:
        return False
    return expiry < datetime.now(pytz.timezone("Asia/Kolkata")).date()


def _expired_from_store(
    symbol: str, exchange: str, interval: str, start_date: str, end_date: str
) -> tuple[bool, dict[str, Any], int] | None:
    """Stored bars of an expired contract, or None to carry on to the broker.

    Only a future or option whose expiry has passed qualifies, so a live symbol
    missing because the master contract is not loaded yet is never answered
    with stored bars as if they were current.
    """
    exchange_upper = str(exchange).upper()
    if exchange_upper not in VALID_EXCHANGES or not _past_expiry(symbol):
        return None
    if get_token(symbol, exchange_upper) is not None:
        return None
    ok, body, code = get_history_from_db(symbol, exchange_upper, interval, start_date, end_date)
    if ok:
        return ok, body, code
    if str(interval).upper() != "D":
        return None
    # Expired contracts are stored as 1-minute bars only; a daily bar is built
    # from them, stamped as Historify stamps its own: UTC midnight of the IST date.
    ok, body, code = get_history_from_db(symbol, exchange_upper, "1m", start_date, end_date)
    if not ok:
        return None
    return True, {**body, "data": _daily_from_minutes(body.get("data") or [])}, 200


def _daily_from_minutes(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Daily bars from 1-minute bars, one per IST trading date."""
    days: dict[int, dict[str, Any]] = {}
    for r in sorted(rows, key=lambda r: r["timestamp"]):
        key = (int(r["timestamp"]) + 19800) // 86400 * 86400
        bar = days.get(key)
        if bar is None:
            days[key] = {**r, "timestamp": key}
            continue
        bar["high"] = max(bar["high"], r["high"])
        bar["low"] = min(bar["low"], r["low"])
        bar["close"] = r["close"]
        bar["volume"] = (bar.get("volume") or 0) + (r.get("volume") or 0)
        bar["oi"] = r.get("oi", bar.get("oi"))
    return [days[k] for k in sorted(days)]


def get_history_from_ticks(
    symbol: str, exchange: str, interval: str, start_date: str, end_date: str
) -> tuple[bool, dict[str, Any], int]:
    """Get OHLCV bars resampled from the tick store (``database/ticks_store``).

    Same shape as ``get_history_from_db`` -- bars are derived from raw ticks in
    DuckDB SQL, so the ``[{timestamp,open,high,low,close,volume,oi}]`` response
    is identical and existing consumers work unchanged. The volume is the
    exchange's own where its candles are kept (``services/exchange_volume``).
    """
    try:
        from datetime import date, datetime

        from services.exchange_volume import tick_bars

        if isinstance(start_date, date):
            start_dt = datetime.combine(start_date, datetime.min.time())
        else:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
        if isinstance(end_date, date):
            end_dt = datetime.combine(end_date, datetime.min.time())
        else:
            end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        end_dt = end_dt.replace(hour=23, minute=59, second=59)

        df = tick_bars(
            symbol,
            exchange,
            interval,
            int(start_dt.timestamp()),
            int(end_dt.timestamp()),
        )
        if df.empty:
            return (
                False,
                {
                    "status": "error",
                    "message": f"No tick data found for {symbol}:{exchange} interval {interval}. "
                    "Enable TICKS_RECORDER_ENABLED to capture it.",
                },
                404,
            )
        if "oi" not in df.columns:
            df["oi"] = 0
        df = df[["timestamp", "open", "high", "low", "close", "volume", "oi"]]
        return True, {"status": "success", "data": df.to_dict(orient="records")}, 200
    except Exception as e:
        logger.exception(f"Error fetching history from tick store: {e}")
        return False, {"status": "error", "message": str(e)}, 500


_IST = pytz.timezone("Asia/Kolkata")
_INTRADAY_RE = re.compile(r"^\d+(m|h)$")


def missing_days(bars: list[dict], held: list[str]) -> list[str]:
    """The days the tick store holds that the broker's bars do not. Pure.

    `held` is ISO dates; a bar's day is read in IST.
    """
    have = {
        datetime.fromtimestamp(int(b["timestamp"]), _IST).date().isoformat()
        for b in bars
        if b.get("timestamp") is not None
    }
    return [d for d in held if d not in have]


def _fill_from_ticks(result, symbol, exchange, interval, start_date, end_date):
    """Add the days the broker's answer lacks from the tick store, for intraday bars.

    Upstox serves nothing for the last session between midnight and when it
    publishes the day (23-Nov-2026: from 00:00 both its historical and
    intraday endpoints were empty for 23 Nov), so every chart opened then
    lost the whole last session and Writer Flow's strips sat beyond the
    candles. The tick store recorded that day. Only days the broker returned
    nothing for are filled, so its bars are never replaced; the common path
    costs one directory listing. Recorded symbols only (TICKS_RECORDER_ENABLED).
    """
    ok, body, status = result
    try:
        if (
            not ok
            or not _INTRADAY_RE.match(str(interval).strip().lower())
            or os.getenv("TICKS_RECORDER_ENABLED", "false").strip().lower() != "true"
        ):
            return result
        from database.ticks_store import data_dir
        from services.exchange_volume import tick_bars

        start, end = str(start_date)[:10], str(end_date)[:10]
        root = data_dir()
        held = sorted(
            name[5:]
            for name in (os.listdir(root) if os.path.isdir(root) else [])
            if name.startswith("date=") and start <= name[5:] <= end
        )
        bars = body.get("data") or []
        todo = missing_days(bars, held)
        if not todo:
            return result
        added = []
        for day in todo:
            begin = _IST.localize(datetime.strptime(day, "%Y-%m-%d"))
            df = tick_bars(
                symbol,
                exchange,
                interval,
                int(begin.timestamp()),
                int((begin + timedelta(days=1)).timestamp()) - 1,
            )
            if df is not None and not df.empty:
                if "oi" not in df.columns:
                    df["oi"] = 0
                rows = df[["timestamp", "open", "high", "low", "close", "volume", "oi"]].to_dict(
                    orient="records"
                )
                if str(exchange).upper().endswith("_INDEX"):
                    # The index stops at 15:30; the feed repeats its close after.
                    close = int((begin + timedelta(hours=15, minutes=30)).timestamp())
                    rows = [r for r in rows if int(r["timestamp"]) < close]
                added += rows
        if not added:
            return result
        logger.info(
            f"History {exchange}:{symbol} {interval}: {', '.join(todo)} filled from the tick store"
        )
        merged = sorted(bars + added, key=lambda b: int(b["timestamp"]))
        return ok, {**body, "data": merged}, status
    except Exception:
        logger.exception(f"History {exchange}:{symbol}: tick-store fill failed")
        return result


def get_history(
    symbol: str,
    exchange: str,
    interval: str,
    start_date: str,
    end_date: str,
    api_key: str | None = None,
    auth_token: str | None = None,
    feed_token: str | None = None,
    broker: str | None = None,
    source: str = "api",
    background: bool = False,
) -> tuple[bool, dict[str, Any], int]:
    """
    Get historical data for a symbol.
    Supports both API-based authentication and direct internal calls.

    Args:
        symbol: Trading symbol
        exchange: Exchange (e.g., NSE, BSE)
        interval: Time interval (e.g., 1m, 5m, 15m, 1h, D, W, M, Q, Y)
        start_date: Start date in YYYY-MM-DD format
        end_date: End date in YYYY-MM-DD format
        api_key: OpenAlgo API key (for API-based calls)
        auth_token: Direct broker authentication token (for internal calls)
        feed_token: Direct broker feed token (for internal calls)
        broker: Direct broker name (for internal calls)
        source: Data source - 'api' (broker, default), 'db' (DuckDB/Historify),
            or 'ticks' (bars resampled from the tick-level Parquet store).
            Unsupported values return 400 before a provider is called.

    Returns:
        Tuple containing:
        - Success status (bool)
        - Response data (dict)
        - HTTP status code (int)

        Unsupported source values return a 400 error before either provider is called.
    """
    if not isinstance(source, str) or source not in {"api", "db", "ticks"}:
        return (
            False,
            {"status": "error", "message": "Source must be 'api', 'db' or 'ticks'."},
            400,
        )

    # Sub-minute intervals (1s, 5s, ...) can only come from the tick store -
    # brokers and Historify serve 1m and coarser. Route them there automatically
    # so the chart need not know the source (it sends none). An explicit
    # source="db" is still honoured as asked.
    if source == "api" and str(interval).strip().lower().endswith("s"):
        source = "ticks"

    # Source: 'db' - Fetch from DuckDB/Historify database
    if source == "db":
        return get_history_from_db(
            symbol=symbol,
            exchange=exchange,
            interval=interval,
            start_date=start_date,
            end_date=end_date,
        )

    # Source: 'ticks' - Bars resampled from the tick-level Parquet store
    if source == "ticks":
        return get_history_from_ticks(
            symbol=symbol,
            exchange=exchange,
            interval=interval,
            start_date=start_date,
            end_date=end_date,
        )

    # Source: 'api' (default) - Fetch from broker API.
    # Fork option HISTORY_PREFER_STORE=true: whole past days of one-minute-based
    # intervals are answered from the local options store when it holds them,
    # and kept there when it does not (services/options_store_service.py).
    if os.getenv("HISTORY_PREFER_STORE", "").strip().strip("'\"").lower() in ("1", "true", "yes"):
        from services.options_store_service import stored_history

        hit = stored_history(
            symbol, exchange, interval, start_date, end_date, api_key=api_key, background=background
        )
        if hit is not None:
            return hit

    # Fork: an expired contract has left the master contract, so the broker path
    # refuses it, yet Historify may still hold its bars (expired F&O downloads and
    # the options store). Serve those instead of the refusal; a symbol Historify
    # does not hold is refused exactly as before.
    expired = _expired_from_store(symbol, exchange, interval, start_date, end_date)
    if expired is not None:
        return expired

    # Enforce 3 requests/second rate limit for broker history calls
    try:
        if background and stream_registry.should_stop():
            # Nothing waits for background work once OpenAlgo is stopping, and a
            # call sent now would hold the exit for as long as the broker takes.
            return False, {"status": "error", "message": "OpenAlgo is stopping"}, 503
        if background:
            broker_for_budget = broker
            if not broker_for_budget and api_key:
                broker_for_budget = get_auth_token_broker(api_key)[-1]
            per_minute = _background_budget(broker_for_budget)
            if per_minute:
                from flask import has_request_context

                _wait_for_background_budget(
                    per_minute, max_wait=_BACKGROUND_YIELD_MAX if has_request_context() else None
                )
            _enforce_rate_limit(background=True)
        else:
            _enforce_rate_limit()
    except BrokerBusyError as e:
        return broker_busy_result(e, f"History request for {exchange}:{symbol}")

    # Case 1: API-based authentication
    if api_key and not (auth_token and broker):
        AUTH_TOKEN, FEED_TOKEN, broker_name = get_auth_token_broker(
            api_key, include_feed_token=True
        )
        if AUTH_TOKEN is None:
            return False, {"status": "error", "message": "Invalid openalgo apikey"}, 403
        return _fill_from_ticks(
            get_history_with_auth(
                AUTH_TOKEN,
                FEED_TOKEN,
                broker_name,
                symbol,
                exchange,
                interval,
                start_date,
                end_date,
            ),
            symbol,
            exchange,
            interval,
            start_date,
            end_date,
        )

    # Case 2: Direct internal call with auth_token and broker
    elif auth_token and broker:
        return _fill_from_ticks(
            get_history_with_auth(
                auth_token, feed_token, broker, symbol, exchange, interval, start_date, end_date
            ),
            symbol,
            exchange,
            interval,
            start_date,
            end_date,
        )

    # Case 3: Invalid parameters
    else:
        return (
            False,
            {
                "status": "error",
                "message": "Either api_key or both auth_token and broker must be provided",
            },
            400,
        )
