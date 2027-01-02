"""Options store: past option, future and spot candles kept locally (Historify).

The option and vega indicators used to ask the broker for every contract they
draw, through OpenAlgo's one paced history queue (about 3 requests a second,
2-4 s per contract measured). A cold Vega Analysis took 12-20 s, a past Writer
Flow day 2-6 minutes, and scrolling back filled in one session every 15-20 s.

Two parts:

* **The read path** (`stored_history`). A request for whole past days is
  answered from Historify's DuckDB when every trading day in it is there.
  Otherwise the broker answers it, and when it asked for one-minute candles
  of past days, those are stored, so the next read of that contract is local.
  One contract is fetched once however many callers ask at the same moment.
  Today always comes from the broker.

* **The nightly fill** (`run_nightly`). After the close, one Historify job
  downloads today's one-minute candles (with open interest) for the spot,
  front future and the options around the ATM of the nearest expiries, for
  every underlying that was recorded, charted or analysed today. Its progress
  shows on the Historify page like any other job.

OPTIONS_STORE_ENABLED=false turns both off: the read path then answers
nothing and every caller goes to the broker as before.

Limits (all in .env):

* OPTIONS_STORE_UNDERLYINGS: the underlyings the nightly fill covers, e.g.
  "NIFTY:NSE_INDEX,BANKNIFTY:NSE_INDEX". Blank: the Writer Flow recorder's
  list. OPTIONS_STORE_INCLUDE_CHARTED=true adds the ones charted or analysed today.
* OPTIONS_STORE_MAX_CONTRACTS (400): at most this many contracts a night, the
  spot and futures first, then the strikes nearest the money.
* OPTIONS_STORE_KEEP_DAYS (60): days kept; older ones the store added are deleted.
* OPTIONS_STORE_MAX_MB (5000): above this the oldest stored days go first.

Only data the store itself added is ever deleted: every contract-day it
stores is recorded in options_store_days, and nothing else in Historify (a
trader's own downloads) is touched.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd

from services import strict_history
from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger
from utils.shutdown import register_shutdown_hook
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
NIGHTLY_JOB_ID = "options_store_nightly"
NIGHTLY_MCX_JOB_ID = "options_store_nightly_mcx"
CATCHUP_JOB_ID = "options_store_catchup"
# A request spanning more days than this goes to the broker as before: the
# store is for the sessions an indicator draws, not for long chart history.
MAX_STORED_DAYS = 40

# Set while the read path itself asks the broker, so get_history does not send
# that call back here.
_bypass: ContextVar[bool] = ContextVar("options_store_bypass", default=False)
_fetch_locks = KeyedLocks(name="options-store")
# A contract that traded nothing on a day leaves no rows, which would send
# every read of it to the broker again: remembered for a while instead.
_empty_days = LockedTTLCache(maxsize=4096, ttl=6 * 3600)
# Underlyings someone looked at today (Vega Analysis, a chart), for the nightly fill.
_asked = LockedTTLCache(maxsize=256, ttl=20 * 3600)

# Days a chart has just read, waiting to be written: {(symbol, exchange, day): candles}.
# Upstox answers one contract in about 20 ms and writing it takes about 0.4 s, so a chart
# of 35 contracts is answered first and written once nothing more is being read.
_pending: dict[tuple[str, str, date], pd.DataFrame] = {}
_pending_lock = threading.Lock()
_pending_since = 0.0
_draining = False
_stopping = False
# About 40 MB of candles. A day past this is not kept, and is asked for again when needed.
MAX_PENDING = 2000
QUIET_SECONDS = 2.0
_WRITER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="options-store-write")

_scheduler = None
_scheduler_lock = threading.Lock()


def enabled() -> bool:
    raw = os.getenv("OPTIONS_STORE_ENABLED", "true").strip().strip("'\"").lower()
    return raw not in ("0", "false", "no", "off")


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)).strip().strip("'\""))
    except ValueError:
        return default
    return max(low, min(high, value))


def today_ist() -> date:
    return datetime.now(IST).date()


def note_underlying(underlying: str, quote_exchange: str) -> None:
    """Remember that `underlying` was looked at today, so tonight's fill includes it."""
    if underlying and quote_exchange:
        _asked[(underlying.upper(), quote_exchange.upper())] = today_ist()


# ------------------------------------------------------------ ownership


_EMPTY_TABLE = """
    CREATE TABLE IF NOT EXISTS options_store_empty (
        symbol   VARCHAR NOT NULL,
        exchange VARCHAR NOT NULL,
        day      DATE NOT NULL,
        PRIMARY KEY (symbol, exchange, day)
    )
"""


def _owned_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS options_store_days (
            symbol   VARCHAR NOT NULL,
            exchange VARCHAR NOT NULL,
            day      DATE NOT NULL,
            PRIMARY KEY (symbol, exchange, day)
        )
        """
    )


def _mark_owned(pairs: list[tuple[str, str]], days: list[date]) -> None:
    """Record that the store added these contract-days (so it may delete them later)."""
    from database import historify_db as hdb

    rows = [(s.upper(), e.upper(), d) for s, e in pairs for d in days]
    if not rows:
        return

    @hdb._serialized_write
    def write():
        with hdb.get_connection() as conn:
            _owned_table(conn)
            conn.executemany(
                "INSERT INTO options_store_days VALUES (?, ?, ?) ON CONFLICT DO NOTHING", rows
            )

    try:
        write()
    except Exception:
        logger.exception("options store: recording stored days failed")


def _without_day(pairs: list[tuple[str, str]], day: date) -> list[tuple[str, str]]:
    """Those of `pairs` that Historify holds no one-minute candle of for `day`."""
    from database import historify_db as hdb

    lo, hi = _epoch_range(day, day)
    with hdb.get_connection() as conn:
        held = set(
            conn.execute(
                "SELECT DISTINCT symbol, exchange FROM market_data "
                "WHERE interval = '1m' AND timestamp BETWEEN ? AND ?",
                [lo, hi],
            ).fetchall()
        )
    return [(s, e) for s, e in pairs if (s.upper(), e.upper()) not in held]


def mark_traded_nothing(symbol: str, exchange: str, day: date) -> None:
    """Remember for good that a contract had no trade on a finished day."""
    from database import historify_db as hdb

    @hdb._serialized_write
    def write() -> None:
        with hdb.get_connection() as conn:
            conn.execute(_EMPTY_TABLE)
            conn.execute(
                "INSERT INTO options_store_empty VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                [symbol.upper(), exchange.upper(), day],
            )

    write()
    _empty_days[(symbol.upper(), exchange.upper(), day)] = True


def traded_nothing(symbol: str, exchange: str, day: date) -> bool:
    """Whether the broker said after that day's close that the contract had no trade."""
    from database import historify_db as hdb

    key = (symbol.upper(), exchange.upper(), day)
    if key in _empty_days:
        return True
    try:
        with hdb.get_connection() as conn:
            found = conn.execute(
                "SELECT 1 FROM options_store_empty WHERE symbol = ? AND exchange = ? AND day = ?",
                list(key),
            ).fetchone()
    except duckdb.CatalogException:
        return False  # nothing was ever marked
    except Exception:
        logger.exception("options store: reading the days without trades failed")
        return False
    if found:
        _empty_days[key] = True
    return found is not None


def _forget_empty_days(cutoff: date) -> None:
    from database import historify_db as hdb

    @hdb._serialized_write
    def write() -> None:
        with hdb.get_connection() as conn:
            conn.execute(_EMPTY_TABLE)
            conn.execute("DELETE FROM options_store_empty WHERE day < ?", [cutoff])

    write()


def keep_day(symbol: str, exchange: str, day: date, rows: list[dict]) -> None:
    """Write one contract's finished day now."""
    if _store_rows(symbol.upper(), exchange.upper(), rows, [day]):
        _mark_owned([(symbol, exchange)], [day])


def day_rows(symbol: str, exchange: str, day: date) -> list[dict]:
    """One contract's kept one-minute candles of a day, oldest first."""
    return _from_store(symbol.upper(), exchange.upper(), "1m", day, day)[1]["data"]


def day_frames(symbols: Sequence[str], exchange: str, day: date) -> dict[str, pd.DataFrame | None]:
    """Many contracts' kept one-minute candles of a past day, in one read.

    None marks a contract the broker said did not trade that day. One neither
    kept nor marked is left out, and so is everything when the read fails: the
    caller asks for those one by one.
    """
    from database import historify_db as hdb

    if not symbols or not enabled() or _bypass.get() or day >= today_ist():
        return {}
    names, exch = list(dict.fromkeys(s.upper() for s in symbols)), exchange.upper()
    marks = ",".join("?" * len(names))
    try:
        with hdb.get_connection() as conn:
            candles = conn.execute(
                "SELECT symbol, timestamp, open, high, low, close, volume, oi FROM market_data "
                f"WHERE symbol IN ({marks}) AND exchange = ? AND interval = '1m' "
                "AND timestamp >= ? AND timestamp <= ? ORDER BY symbol, timestamp",
                [*names, exch, *_epoch_range(day, day)],
            ).fetchdf()
            has_empty = conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_name = 'options_store_empty'"
            ).fetchone()
            empty = (
                conn.execute(
                    f"SELECT symbol FROM options_store_empty WHERE symbol IN ({marks}) "
                    "AND exchange = ? AND day = ?",
                    [*names, exch, day],
                ).fetchall()
                if has_empty
                else []
            )
    except Exception:
        logger.exception("options store: a day's contracts could not be read together")
        return {}
    out: dict[str, pd.DataFrame | None] = {row[0]: None for row in empty}
    for symbol, frame in candles.groupby("symbol", sort=False):
        out[str(symbol)] = frame.drop(columns="symbol").reset_index(drop=True)
    return out


def _delete_owned_days(cutoff: date | None = None, oldest: int | None = None) -> int:
    """Delete stored candles of owned days before `cutoff`, or the `oldest` owned days."""
    from database import historify_db as hdb

    @hdb._serialized_write
    def write() -> int:
        with hdb.get_connection() as conn:
            _owned_table(conn)
            if cutoff is not None:
                days = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT day FROM options_store_days WHERE day < ? ORDER BY day",
                        [cutoff],
                    ).fetchall()
                ]
            else:
                days = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT day FROM options_store_days ORDER BY day LIMIT ?",
                        [oldest or 1],
                    ).fetchall()
                ]
            removed = 0
            for d in days:
                lo, hi = _epoch_range(d, d)
                before = conn.execute("SELECT count(*) FROM market_data").fetchone()[0]
                conn.execute(
                    """
                    DELETE FROM market_data
                    WHERE interval = '1m' AND timestamp BETWEEN ? AND ?
                      AND (symbol, exchange) IN (
                        SELECT symbol, exchange FROM options_store_days WHERE day = ?
                      )
                    """,
                    [lo, hi, d],
                )
                removed += before - conn.execute("SELECT count(*) FROM market_data").fetchone()[0]
                conn.execute("DELETE FROM options_store_days WHERE day = ?", [d])
            return removed

    return write()


def _rows_held() -> tuple[int, int]:
    """(rows the store added, all rows) in Historify's candles."""
    from database import historify_db as hdb

    with hdb.get_connection() as conn:
        _owned_table(conn)
        total = conn.execute("SELECT count(*) FROM market_data").fetchone()[0] or 0
        owned = (
            conn.execute(
                """
            SELECT count(*) FROM market_data m
            JOIN options_store_days o
              ON m.symbol = o.symbol AND m.exchange = o.exchange
             AND CAST(to_timestamp(m.timestamp) AS DATE) = o.day
            WHERE m.interval = '1m'
            """
            ).fetchone()[0]
            or 0
        )
    return owned, total


def _rows_allowed(megabytes: int) -> tuple[int, float]:
    """(rows the store may keep, megabytes its rows take now).

    A row's size is read once, before anything is deleted: the file does not
    shrink as rows go, so measured again after a delete the store still looked
    too big, and the limit went on to delete every day it held.
    """
    from database import historify_db as hdb

    owned, total = _rows_held()
    if not total:
        return 0, 0.0
    row = os.path.getsize(hdb.get_db_path()) / total
    return int(megabytes * 1e6 / row), owned * row / 1e6


def prune(today: date | None = None) -> dict:
    """Apply the keep-days and size limits. Never raises; returns what it did."""
    out = {"expired_rows": 0, "size_rows": 0, "mb": 0.0}
    if not enabled():
        return out
    try:
        today = today or today_ist()
        keep = _int_env("OPTIONS_STORE_KEEP_DAYS", 60, 1, 3650)
        out["expired_rows"] = _delete_owned_days(cutoff=today - timedelta(days=keep))
        _forget_empty_days(today - timedelta(days=keep))
        cap = _int_env("OPTIONS_STORE_MAX_MB", 5000, 50, 500000)
        allowed, out["mb"] = _rows_allowed(cap)
        owned = before = _rows_held()[0]
        for _ in range(400):  # one oldest day at a time, bounded
            if owned <= allowed:
                break
            removed = _delete_owned_days(oldest=1)
            out["size_rows"] += removed
            owned -= removed
            if not removed:
                break
        out["mb"] = round(out["mb"] * owned / before, 1) if before else 0.0
        logger.info(f"options store: limits applied {out}")
    except Exception:
        logger.exception("options store: applying its limits failed")
    return out


# ---------------------------------------------------------------- read path


def _trading_days(start: date, end: date) -> list[date]:
    from utils.trading_calendar import is_trading_day

    out = []
    d = start
    while d <= end:
        try:
            if is_trading_day(d):
                out.append(d)
        except Exception:
            if d.weekday() < 5:
                out.append(d)
        d += timedelta(days=1)
    return out


def _epoch_range(start: date, end: date) -> tuple[int, int]:
    first = datetime.combine(start, datetime.min.time(), tzinfo=IST)
    last = datetime.combine(end, datetime.max.time(), tzinfo=IST)
    return int(first.timestamp()), int(last.timestamp())


def _stored_days(symbol: str, exchange: str, start: date, end: date) -> set[date]:
    from database.historify_db import get_existing_dates

    lo, hi = _epoch_range(start, end)
    return get_existing_dates(symbol, exchange, "1m", lo, hi)


def holds_day(symbol: str, exchange: str, day: date) -> bool:
    """Whether the local history has that contract's candles for the day."""
    return day in _stored_days(symbol.upper(), exchange.upper(), day, day)


def _from_store(symbol: str, exchange: str, interval: str, start: date, end: date):
    from database.historify_db import get_ohlcv

    lo, hi = _epoch_range(start, end)
    df = get_ohlcv(symbol, exchange, interval, lo, hi)
    rows = [] if df is None or df.empty else df.to_dict("records")
    for r in rows:
        r["timestamp"] = int(r["timestamp"])
    return True, {"status": "success", "data": rows, "source": "store"}, 200


def _store_rows(symbol: str, exchange: str, rows: list[dict], days: list[date]) -> int:
    """Keep the broker's one-minute candles of finished days."""
    from database.historify_db import upsert_market_data

    if not rows:
        return 0
    df = pd.DataFrame(rows)
    if "timestamp" not in df:
        return 0
    if "oi" not in df:
        df["oi"] = 0
    lo, hi = _epoch_range(days[0], days[-1]) if days else (0, 0)
    df = df[(df["timestamp"] >= lo) & (df["timestamp"] <= hi)]
    if df.empty:
        return 0
    return upsert_market_data(
        df[["timestamp", "open", "high", "low", "close", "volume", "oi"]], symbol, exchange, "1m"
    )


def _keep_later(symbol: str, exchange: str, day: date, candles: pd.DataFrame) -> None:
    """Have a day's candles written once the charts have stopped reading."""
    global _pending_since, _draining
    with _pending_lock:
        if _stopping or len(_pending) >= MAX_PENDING:
            return
        _pending[(symbol, exchange, day)] = candles
        _pending_since = time.monotonic()
        if _draining:
            return
        _draining = True
    _WRITER.submit(_write_pending)


def _write_pending() -> None:
    """Write what waits, one contract at a time, pausing while a chart is being read."""
    global _draining
    while True:
        with _pending_lock:
            if _stopping or not _pending:
                _draining = False
                return
            quiet = time.monotonic() - _pending_since >= QUIET_SECONDS
            crowded = len(_pending) >= MAX_PENDING // 2
            key = next(iter(_pending))
            candles = _pending[key]
        if not quiet and not crowded:
            time.sleep(0.1)
            continue
        symbol, exchange, day = key
        try:
            if _store_rows(symbol, exchange, candles.to_dict("records"), [day]):
                _mark_owned([(symbol, exchange)], [day])
        except Exception:
            logger.exception(f"options store: {symbol} {day} could not be kept")
        with _pending_lock:
            _pending.pop(key, None)


def _stop_writing() -> None:
    """At shutdown: what still waits is only a copy of the broker's history."""
    global _stopping
    with _pending_lock:
        _stopping = True


register_shutdown_hook(_stop_writing, name="options_store_writer", budget_s=1.0)


def _just_read(symbol: str, exchange: str, day: date):
    """The answer for a day that is still waiting to be written, or None."""
    with _pending_lock:
        candles = _pending.get((symbol, exchange, day))
    return None if candles is None else _answer(candles)


def _answer(candles: pd.DataFrame):
    rows = candles.to_dict("records")
    return True, {"status": "success", "data": rows, "source": "store"}, 200


def _read_first(symbol: str, exchange: str, day: date, rows: list[dict]):
    """Answer with the broker's candles of one finished day now, and write them later."""
    candles = pd.DataFrame(rows)[["timestamp", "open", "high", "low", "close", "volume", "oi"]]
    candles = candles[(candles[["open", "high", "low", "close"]] > 0).all(axis=1)]
    _keep_later(symbol, exchange, day, candles)
    return _answer(candles)


def stored_history(
    symbol: str,
    exchange: str,
    interval: str,
    start_date: str,
    end_date: str,
    api_key: str | None = None,
    background: bool = False,
):
    """Past days from the store, else from the broker and kept. None: not for the store.

    Answers the same (ok, body, status) as get_history, or None when the
    request is not one the store serves (today included, too long a range, a
    sub-minute or daily interval, the store off): the caller then asks the
    broker exactly as before.
    """
    if _bypass.get() or not enabled():
        return None
    try:
        start = date.fromisoformat(str(start_date)[:10])
        end = date.fromisoformat(str(end_date)[:10])
    except ValueError:
        return None
    iv = str(interval).strip()
    if end >= today_ist() or start > end or (end - start).days > MAX_STORED_DAYS:
        return None
    if not iv.endswith("m") and not iv.endswith("h"):
        return None
    days = _trading_days(start, end)
    if not days:
        return None
    sym, exch = symbol.upper(), exchange.upper()
    key = (sym, exch, start, end)

    def wanted() -> list[date]:
        held = _stored_days(sym, exch, start, end)
        return [d for d in days if d not in held and not traded_nothing(sym, exch, d)]

    try:
        if not wanted():
            return _from_store(sym, exch, iv, start, end)
        # One fetch per contract and range: a second caller waits, then reads
        # what the first one stored.
        with _fetch_locks.hold(key):
            if iv == "1m" and start == end:
                waiting = _just_read(sym, exch, start)
                if waiting is not None:
                    return waiting
            missing = wanted()
            if not missing:
                return _from_store(sym, exch, iv, start, end)
            from services.history_service import get_history

            token = _bypass.set(True)
            try:
                # Background work keeps to the paced call and its own share.
                strict = None
                if len(missing) == 1 and not background:
                    strict = strict_history.one_day(sym, exch, missing[0])
                ok, body, status = strict or get_history(
                    sym,
                    exch,
                    "1m",
                    missing[0].isoformat(),
                    missing[-1].isoformat(),
                    api_key=api_key,
                    background=background,
                )
            finally:
                _bypass.reset(token)
            if not ok:
                return ok, body, status
            rows = body.get("data") or []
            if strict and rows and iv == "1m" and start == end:
                return _read_first(sym, exch, start, rows)
            if _store_rows(sym, exch, rows, missing):
                _mark_owned([(sym, exch)], missing)
            held = _stored_days(sym, exch, start, end)
            for d in missing:
                if d not in held and strict_history.published(d):
                    _empty_days[(sym, exch, d)] = True
            return _from_store(sym, exch, iv, start, end)
    except Exception:
        logger.exception(f"options store: reading {sym} {exch} {start}..{end} failed")
        return None


# ------------------------------------------------------------- nightly fill


def _underlyings() -> list[tuple[str, str]]:
    """The nightly fill's underlyings, in priority order: (underlying, quote exchange).

    OPTIONS_STORE_UNDERLYINGS if set, else the Writer Flow recorder's list;
    plus those charted or analysed today only with OPTIONS_STORE_INCLUDE_CHARTED=true.
    """
    from services.oi_flow_recorder_service import configured_underlyings, recorded_underlyings

    seen: dict[str, str] = {}
    raw = os.getenv("OPTIONS_STORE_UNDERLYINGS", "").strip().strip("'\"")
    if raw:
        for item in raw.split(","):
            name, _, exch = item.strip().partition(":")
            if name.strip():
                seen.setdefault(name.strip().upper(), (exch or "NSE_INDEX").strip().upper())
    else:
        for u, q in configured_underlyings():
            seen.setdefault(u, q)
    if os.getenv("OPTIONS_STORE_INCLUDE_CHARTED", "").strip().strip("'\"").lower() in (
        "1",
        "true",
        "yes",
    ):
        for u, q in recorded_underlyings():
            seen.setdefault(u, q)
        today = today_ist()
        for (u, q), day in list(_asked.items()):
            if day == today:
                seen.setdefault(u, q)
    return list(seen.items())


def _contracts(underlying: str, quote_exchange: str, api_key: str) -> list[dict]:
    """Spot, front future and the options around the ATM of the nearest expiries."""
    from services.expiry_service import get_expiry_dates
    from services.oi_flow_recorder_service import chain_legs, options_exchange
    from services.option_chain_service import get_option_chain
    from services.option_symbol_service import find_near_month_futures

    out: list[dict] = []
    opt_exch = options_exchange(quote_exchange)
    if quote_exchange != "MCX":
        out.append({"symbol": underlying, "exchange": quote_exchange})
    fut = find_near_month_futures(underlying, opt_exch)
    if fut and fut.get("symbol"):
        out.append({"symbol": fut["symbol"], "exchange": opt_exch})
    ok, body, _ = get_expiry_dates(underlying, opt_exch, "options", api_key)
    expiries = (body.get("data") or []) if ok else []
    strikes = _int_env("OPTIONS_STORE_STRIKES", 15, 1, 50)
    for raw in expiries[: _int_env("OPTIONS_STORE_EXPIRIES", 2, 1, 4)]:
        expiry = str(raw).replace("-", "").upper()
        ok, chain, _ = get_option_chain(
            underlying, quote_exchange, expiry, strikes, api_key, with_quotes=False
        )
        if ok:
            spot = chain.get("underlying_ltp") or 0
            legs = sorted(
                chain_legs(chain, quote_exchange),
                key=lambda leg: abs(leg["strike"] - spot) if spot else 0,
            )
            # Rank within this underlying (0 = nearest the money), so the
            # nightly cap is shared fairly between a 26000 index and a 430 stock.
            out.extend(
                {"symbol": leg["symbol"], "exchange": leg["exchange"], "atm_gap": n // 2}
                for n, leg in enumerate(legs)
            )
    return out


def run_nightly(day: date | None = None, only_mcx: bool | None = None) -> str | None:
    """Start one Historify job for `day`'s candles. Returns its job id, or None. Never raises."""
    if not enabled():
        return None
    try:
        from database.auth_db import get_first_available_api_key
        from services.historify_service import create_and_start_job

        day = day or today_ist()
        api_key = get_first_available_api_key()
        if not api_key:
            logger.info("options store: no API key, nightly fill skipped")
            return None
        symbols: list[dict] = []
        for underlying, quote_exchange in _underlyings():
            if only_mcx is not None and (quote_exchange == "MCX") != only_mcx:
                continue
            try:
                symbols.extend(_contracts(underlying, quote_exchange, api_key))
            except Exception:
                logger.exception(f"options store: listing {underlying} contracts failed")
        unique = list({(s["symbol"], s["exchange"]): s for s in symbols}.values())
        # The broker allowance: at most OPTIONS_STORE_MAX_CONTRACTS a night.
        # Spot and futures first (every indicator needs them), then the
        # strikes nearest the money, across underlyings in priority order.
        cap = _int_env("OPTIONS_STORE_MAX_CONTRACTS", 400, 10, 5000)
        if len(unique) > cap:
            base = [s for s in unique if "atm_gap" not in s]
            opts = sorted((s for s in unique if "atm_gap" in s), key=lambda s: s["atm_gap"])
            unique = (base + opts)[:cap]
            logger.info(f"options store: nightly fill capped at {cap} contracts")
        unique = [{"symbol": s["symbol"], "exchange": s["exchange"]} for s in unique]
        if not unique:
            return None
        # A day the trader downloaded already is theirs, and the limits never delete it.
        pairs = [(s["symbol"], s["exchange"]) for s in unique]
        _mark_owned(_without_day(pairs, day), [day])
        ok, body, _ = create_and_start_job(
            "option_chain",
            unique,
            "1m",
            day.isoformat(),
            day.isoformat(),
            api_key,
            config={"source": "options_store"},
            incremental=True,
        )
        job_id = body.get("job_id") if ok else None
        logger.info(
            f"options store: {day} fill started for {len(unique)} contracts"
            if job_id
            else f"options store: {day} fill not started: {body.get('message')}"
        )
        return job_id
    except Exception:
        logger.exception("options store: nightly fill failed")
        return None


def _nightly_fo() -> None:
    from utils.trading_calendar import is_trading_day

    if is_trading_day(today_ist()):
        run_nightly(only_mcx=False)


def _nightly_mcx() -> None:
    from utils.trading_calendar import is_trading_day

    if is_trading_day(today_ist()):
        run_nightly(only_mcx=True)


def _catch_up() -> None:
    """At startup: if the last trading day was not filled (the server was down at 15:50), fill it."""
    from utils.trading_calendar import is_trading_day

    now = datetime.now(IST)
    day = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
    for _ in range(7):
        if is_trading_day(day):
            break
        day -= timedelta(days=1)
    from services.oi_flow_recorder_service import configured_underlyings

    probe = next(iter(configured_underlyings()), None)
    if probe and day in _stored_days(probe[0], probe[1], day, day):
        return
    run_nightly(day, only_mcx=False)


def init_options_store_scheduler() -> None:
    """Start the nightly jobs once per process. Idempotent."""
    global _scheduler
    if not enabled():
        logger.debug("Options store off (OPTIONS_STORE_ENABLED)")
        return
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.date import DateTrigger

    with _scheduler_lock:
        if _scheduler is not None:
            return
        scheduler = BackgroundScheduler(timezone=IST)
        common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 3600}
        scheduler.add_job(
            _nightly_fo, CronTrigger(hour=15, minute=50, timezone=IST), id=NIGHTLY_JOB_ID, **common
        )
        scheduler.add_job(
            _nightly_mcx,
            CronTrigger(hour=23, minute=58, timezone=IST),
            id=NIGHTLY_MCX_JOB_ID,
            **common,
        )
        scheduler.add_job(
            prune, CronTrigger(hour=6, minute=30, timezone=IST), id="options_store_prune", **common
        )
        scheduler.add_job(
            _catch_up,
            DateTrigger(run_date=datetime.now(IST) + timedelta(minutes=3)),
            id=CATCHUP_JOB_ID,
        )
        from services import evening_prices

        evening_prices.schedule(scheduler)
        scheduler.start()
        _scheduler = scheduler
        logger.info("Options store: nightly fill at 15:50 (F&O) and 23:58 (MCX)")
