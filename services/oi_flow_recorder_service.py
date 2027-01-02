"""
OI Flow recorder: the per-minute record Writer Flow reads.

Every minute its options market is open (from the market calendar), for each configured
underlying, one option-chain call (the same one /api/v1/optionchain serves), or
with OI_FLOW_RECORD_FULL_CHAIN one list of quotes for all of them together
(services/oi_flow_bulk.py), records the open interest, premium and volume of every contract within
OI_FLOW_STRIKES_AROUND_ATM strikes of ATM into db/oi_flow.duckdb. A chain is
two broker calls, the underlying's price and its contracts: about 9% of
Upstox's half-hour allowance for three underlyings.

Opt-in (OI_FLOW_RECORDER_ENABLED=true, wired in app.py) and fully separate
from the OI Profile: its own scheduler, its own database, no shared state.

Minutes it did not catch are filled from one-minute history, which carries OI
per candle on NFO, BFO and MCX (checked 16-Oct-2026): the morning, once, when
it is started mid-day, and any longer gap after that, every five minutes. A
gap of a few minutes waits for the close: it costs a call per contract, and the
readers carry the reading before over it anyway. A minute is missed when the
process is starved: on 16-Oct-2026 a machine at a load average of 103 held the live beat back for six minutes, and
nothing ever went back for them. The history service paces those calls behind
its shared gate, and rows the live recorder already holds are left alone.

A strike that drifts out of the window as ATM moves keeps what was recorded
for it; it is simply not sampled again until it is back inside.

Charting an underlying that is not listed (TECHM27OCT26FUT on NFO) starts
recording it too: request_recording() adds it for as long as a chart keeps
asking, OI_FLOW_ON_DEMAND_MAX at a time (default 5, 0 turns it off), and
fills its day so far from history straight away. Each one costs the same one
option-chain call a minute as a listed one.
"""

from __future__ import annotations

import bisect
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from database.oi_flow_db import (
    claim_writer,
    contracts_between,
    init_oi_flow_database,
    insert_samples,
    recorded_minutes,
    release_writer,
    spot_between,
)
from services import broker_allowance
from utils import broker_call_stats, stream_registry
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

if TYPE_CHECKING:
    from services.nse_oi_bhavcopy import Bhavcopy

logger = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
TICK_JOB_ID = "oi_flow_tick"
BACKFILL_JOB_ID = "oi_flow_backfill"
GAP_JOB_ID = "oi_flow_gaps"
GAP_CLOSE_JOB_ID = "oi_flow_gaps_close"
LEVELS_JOB_ID = "oi_levels_past_days"
LEVELS_START_JOB_ID = "oi_levels_past_days_start"
# The newest minutes still belong to the live beat (it samples at second 5 and
# can run late), so a gap is only a gap once it is this old.
GAP_SETTLE_MINUTES = 2
# History either has a minute or it does not; asking a third time costs a call
# per contract for nothing. A holiday or a broker outage stops after two.
GAP_MAX_TRIES = 2
# During the session a gap of fewer minutes waits for the close. One lost to a
# restart cost some 60 calls for each of seven underlyings, from the allowance
# strategies share, for minutes load_day leaves out between live readings.
GAP_NOW_MINUTES = 5
# Contracts recorded this close to a gap are the window it is filled for.
GAP_MARGIN_MINUTES = 5
# History calls share one queue of about three a second with the chart's own
# history loads. A fill booking its calls back to back put a newly charted
# underlying's 60-odd calls ahead of the trader's next symbol switch, some 20
# seconds of waiting. Resting this long after each call keeps the fill to about
# one a second, so a chart load waits at most one slot behind it.
FILL_REST_SECONDS = 0.7
_scheduler: BackgroundScheduler | None = None
_lock = threading.Lock()
# (underlying, trade_date) -> expiry, so the expiry list is asked once a day.
_expiry_cache: LockedTTLCache = LockedTTLCache(maxsize=256, ttl=24 * 3600)
# (underlying, minute) -> times a fill has asked history for it. Today only:
# cleared when the day changes, so it holds at most a session of minutes.
_gap_tries: dict[tuple[str, datetime], int] = {}
_gap_day: date | None = None
# The startup fill and the five-minute fill are separate jobs; one at a time,
# or both would ask history for the same contracts.
_fill_lock = threading.Lock()
# (options exchange, day) -> (open, close) or None when shut. Today's only:
# cleared when the day changes, so it holds one entry per exchange.
_sessions: dict[tuple[str, date], tuple[dtime, dtime] | None] = {}
_sessions_lock = threading.Lock()
ON_DEMAND_JOB_PREFIX = "oi_flow_on_demand_"
# A charted underlying is recorded while a chart keeps asking for it (the chart
# asks every minute), and for half an hour after the last chart closes, so a
# trader flicking between symbols does not lose the record on the way back.
ON_DEMAND_TTL_SECONDS = 1800
# Anything charted beyond this many is refused in words rather than dropping
# one somebody is still watching.
ON_DEMAND_CAP = 20


def on_demand_max() -> int:
    try:
        return max(0, min(ON_DEMAND_CAP, int(os.getenv("OI_FLOW_ON_DEMAND_MAX", "5"))))
    except ValueError:
        return 5


# underlying -> its quote exchange, for the charted underlyings being recorded.
_on_demand = LockedTTLCache(maxsize=ON_DEMAND_CAP, ttl=ON_DEMAND_TTL_SECONDS)
# Underlyings checked and found to have no options today: asked about once.
_no_options = LockedTTLCache(maxsize=256, ttl=6 * 3600)
# The full check and the add happen in one hold: two charts asking at once
# under gthread would otherwise both pass the count and exceed it.
_on_demand_lock = threading.Lock()


def configured_underlyings() -> list[tuple[str, str]]:
    """OI_FLOW_UNDERLYINGS as (underlying, its quote exchange) pairs."""
    raw = os.getenv("OI_FLOW_UNDERLYINGS", "NIFTY:NSE_INDEX,BANKNIFTY:NSE_INDEX,SENSEX:BSE_INDEX")
    pairs = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        name, _, exchange = item.partition(":")
        pairs.append((name.strip().upper(), (exchange or "NSE_INDEX").strip().upper()))
    return pairs


def recorded_underlyings() -> list[tuple[str, str]]:
    """The listed underlyings, then the charted ones being recorded on demand."""
    listed = configured_underlyings()
    names = {u for u, _ in listed}
    return listed + [(u, q) for u, q in sorted(_on_demand.items()) if u not in names]


def _quote_exchange_for(underlying: str, chart_exchange: str) -> str | None:
    """Where a charted underlying is quoted: an index if it is one, else the stock.

    The chart says where its own instrument trades (NFO for a stock or index
    future); the master contract says whether the underlying is an index.
    """
    from database.token_db import get_token

    candidates = {
        "NFO": ("NSE_INDEX", "NSE"),
        "NSE": ("NSE",),
        "NSE_INDEX": ("NSE_INDEX",),
        "BFO": ("BSE_INDEX", "BSE"),
        "BSE": ("BSE",),
        "BSE_INDEX": ("BSE_INDEX",),
    }.get(chart_exchange, ())
    if chart_exchange == "MCX":
        return "MCX"
    for exchange in candidates:
        try:
            if get_token(underlying, exchange):
                return exchange
        except Exception:
            logger.exception(f"oi_flow: looking up {underlying} on {exchange} failed")
            return None
    return None


def request_recording(underlying: str, chart_exchange: str) -> str:
    """A chart showing `underlying` asked for its Writer Flow. Never raises.

    Answers what the trader should be told: "listed", "recording", "started",
    "off" (recorder not running, or on demand set to 0), "full",
    "no_options" or "unknown" (nothing tradable by that name).
    """
    underlying = (underlying or "").upper()
    chart_exchange = (chart_exchange or "").upper()
    try:
        if any(u == underlying for u, _ in configured_underlyings()):
            return "listed"
        if _scheduler is None or on_demand_max() == 0:
            return "off"
        if underlying in _no_options:
            return "no_options"
        with _on_demand_lock:
            held = _on_demand.get(underlying)
            if held is not None:
                # Renewed by every ask, so it stays while a chart is open.
                _on_demand[underlying] = held
                return "recording"
            if len(_on_demand) >= on_demand_max():
                return "full"
        quote_exchange = _quote_exchange_for(underlying, chart_exchange)
        if quote_exchange is None:
            return "unknown"
        with _on_demand_lock:
            if underlying in _on_demand:
                return "recording"
            if len(_on_demand) >= on_demand_max():
                return "full"
            _on_demand[underlying] = quote_exchange
        scheduler = _scheduler
        if scheduler is not None:
            scheduler.add_job(
                _start_on_demand,
                trigger=DateTrigger(run_date=datetime.now(IST) + timedelta(seconds=1)),
                args=(underlying, quote_exchange),
                id=ON_DEMAND_JOB_PREFIX + underlying,
                replace_existing=True,
            )
        logger.info(f"oi_flow: recording {underlying} ({quote_exchange}) because a chart asked")
        return "started"
    except Exception:
        logger.exception(f"oi_flow: starting to record {underlying} failed")
        return "off"


def on_demand_state(underlying: str) -> str | None:
    """'recording' or 'no_options' for a charted underlying, else None."""
    if underlying in _no_options:
        return "no_options"
    return "recording" if underlying in _on_demand else None


def _start_on_demand(underlying: str, quote_exchange: str) -> None:
    """First minute and the day so far, for a newly charted underlying. Never raises."""
    try:
        api_key = _api_key()
        if not api_key:
            return
        now_ist = datetime.now(IST)
        if not nearest_expiry(underlying, quote_exchange, api_key, now_ist.date()):
            with _on_demand_lock:
                _on_demand.pop(underlying, None)
            _no_options[underlying] = True
            logger.info(f"oi_flow: {underlying} has no option expiry listed, not recording it")
            return
        if within_session(now_ist, quote_exchange):
            record_once(now_ist, only=underlying)
        fill_gaps(now_ist)
    except Exception:
        logger.exception(f"oi_flow: first recording of {underlying} failed")


def strikes_around_atm() -> int:
    try:
        return max(1, min(50, int(os.getenv("OI_FLOW_STRIKES_AROUND_ATM", "15"))))
    except ValueError:
        return 15


# Strikes asked of the chain when recording the whole of it: more than any
# listed chain has either side (SENSEX lists 243 strikes a weekly).
FULL_CHAIN_STRIKES = 500


def record_full_chain() -> bool:
    """Whether each minute records every listed strike (OI_FLOW_RECORD_FULL_CHAIN).

    Smart OI sums a window fixed for the whole day around the latest price.
    Recording only ATM +-15 around each minute's own price left strikes of
    that window unrecorded for part of the day (1-Dec-2026: NIFTY 25150 until
    10:30), so its totals for those minutes could not be given. The whole
    nearest-expiry chain is one quote call per underlying either way (Upstox
    takes 500 contracts a call; the largest, SENSEX, is 486). Readers still
    see ATM +-OI_FLOW_STRIKES_AROUND_ATM (database.oi_flow_db.load_day).
    """
    return os.getenv("OI_FLOW_RECORD_FULL_CHAIN", "false").strip().lower() in ("1", "true", "yes")


def recorded_strikes() -> int:
    """Strikes either side of ATM asked of the chain each minute."""
    return FULL_CHAIN_STRIKES if record_full_chain() else strikes_around_atm()


def options_exchange(quote_exchange: str) -> str:
    """Where the underlying's options trade (NSE_INDEX -> NFO, MCX -> MCX), as OpenAlgo maps it."""
    from services.option_symbol_service import get_option_exchange

    return get_option_exchange(quote_exchange)


def _default_window(day: date, exchange: str) -> tuple[dtime, dtime] | None:
    """The calendar module's own default hours, for when its database cannot be read."""
    from database.market_calendar_db import DEFAULT_MARKET_TIMINGS

    timings = DEFAULT_MARKET_TIMINGS.get(exchange)
    if day.weekday() >= 5 or not timings:
        return None

    def at(ms: int) -> dtime:
        return dtime(ms // 3_600_000, ms // 60_000 % 60)

    return at(timings["start_offset"]), at(timings["end_offset"])


def _calendar_window(day: date, exchange: str) -> tuple[dtime, dtime] | None:
    """The calendar's session for an exchange on a day, or None when it is shut."""
    from database.market_calendar_db import db_session, get_effective_session_window

    try:
        window = get_effective_session_window(day, exchange)
    finally:
        # A scheduler thread outlives any request, so nothing else removes it.
        db_session.remove()
    if window is None:
        return None
    start = datetime.fromtimestamp(window["start_ms"] / 1000, IST)
    end = datetime.fromtimestamp(window["end_ms"] / 1000, IST)
    return start.time().replace(second=0, microsecond=0), end.time().replace(
        second=0, microsecond=0
    )


def session_for(quote_exchange: str, day: date) -> tuple[dtime, dtime] | None:
    """Where the underlying's options trade, when that market is open on `day`; None when shut."""
    exchange = options_exchange(quote_exchange)
    key = (exchange, day)
    # The live beat and the gap filler run on separate scheduler threads, real
    # ones under gthread: check, clear and fill under one lock, or one thread
    # clearing for a new day drops what the other just stored. Held through
    # the calendar read, which happens once per exchange per day.
    with _sessions_lock:
        if any(d != day for _, d in _sessions):
            _sessions.clear()
        if key not in _sessions:
            try:
                _sessions[key] = _calendar_window(day, exchange)
            except Exception:
                logger.exception(f"oi_flow: reading the {exchange} trading hours failed")
                return _default_window(day, exchange)
            if _sessions[key] is None:
                logger.info(f"oi_flow: {exchange} is not trading on {day}, nothing to record there")
        return _sessions[key]


def within_session(now_ist: datetime, quote_exchange: str = "NSE_INDEX") -> bool:
    session = session_for(quote_exchange, now_ist.date())
    return session is not None and session[0] <= now_ist.time() <= session[1]


def _api_key() -> str | None:
    from database.auth_db import get_first_available_api_key

    return get_first_available_api_key()


def nearest_expiry(underlying: str, quote_exchange: str, api_key: str, today: date) -> str | None:
    """Nearest option expiry as DDMMMYY, asked once per underlying per day."""
    key = (underlying, today)
    held = _expiry_cache.get(key)
    if held is not None:
        return held
    from services.expiry_service import get_expiry_dates

    ok, body, _ = get_expiry_dates(underlying, options_exchange(quote_exchange), "options", api_key)
    expiries = body.get("data") if ok else None
    if not expiries:
        return None
    expiry = str(expiries[0]).replace("-", "").upper()
    _expiry_cache[key] = expiry
    return expiry


def _finite(value) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def chain_legs(chain: dict, quote_exchange: str) -> list[dict]:
    """The contracts of one option-chain answer, without needing their quotes.

    The history fill asks the chain for its contracts only (with_quotes=False),
    so a leg carries no open interest or price yet; chain_samples skips such a
    leg as "no reading", which left every cold fill with no contracts at all
    (30-Nov-2026: BHEL, 385 missed minutes, 0 filled). History supplies the rest.
    """
    legs = []
    for row in chain.get("chain") or []:
        strike = _finite(row.get("strike"))
        if strike is None:
            continue
        for side in ("ce", "pe"):
            leg = row.get(side) or {}
            if not leg.get("symbol"):
                continue
            legs.append(
                {
                    "exchange": options_exchange(quote_exchange),
                    "strike": strike,
                    "side": side.upper(),
                    "symbol": leg["symbol"],
                    "lot_size": int(leg.get("lotsize") or 0) or None,
                }
            )
    return legs


def chain_samples(
    chain: dict,
    underlying: str,
    quote_exchange: str,
    expiry: str,
    sample_time: datetime,
    source: str,
) -> list[dict]:
    """Rows for insert_samples from one option-chain answer."""
    spot = _finite(chain.get("underlying_ltp"))
    rows = []
    for row in chain.get("chain") or []:
        strike = _finite(row.get("strike"))
        if strike is None:
            continue
        for side in ("ce", "pe"):
            leg = row.get(side) or {}
            if not leg.get("symbol"):
                continue
            oi = _finite(leg.get("oi"))
            ltp = _finite(leg.get("ltp"))
            # The option chain answers 0 for a contract whose quote did not come
            # back. With neither open interest nor a price there is no reading,
            # so nothing is stored and the minute stays a gap for that contract,
            # which the analysis bridges, instead of a 0 it would read as every
            # writer leaving.
            if oi is None or ltp is None or (oi <= 0 and ltp <= 0):
                continue
            rows.append(
                {
                    "trade_date": sample_time.date(),
                    "sample_time": sample_time,
                    "underlying": underlying,
                    "exchange": options_exchange(quote_exchange),
                    "expiry": expiry,
                    "strike": strike,
                    "side": side.upper(),
                    "symbol": leg["symbol"],
                    "oi": int(oi),
                    "ltp": ltp,
                    "volume": int(_finite(leg.get("volume")) or 0),
                    "spot": spot if spot and spot > 0 else None,
                    "lot_size": int(leg.get("lotsize") or 0) or None,
                    # "feed" where _overlay_feed took the leg from the live feed
                    # at the minute boundary, else the caller's source.
                    "source": leg.get("_source") or source,
                }
            )
    return rows


# Each contract's last reading on the session before, per (underlying, day):
# what a contract not traded yet today still reports (see untraded_today).
_previous_last: LockedTTLCache = LockedTTLCache(maxsize=64, ttl=24 * 3600)


# Two prices closer than this are the same trade's (the smallest tick is 0.05).
SAME_PRICE = 0.001


def _not_traded_yet(r: dict, was: tuple | None, filed: tuple[float, float] | None) -> bool:
    if was is not None:
        oi, ltp, volume, highest = was
        if r["oi"] == oi and r["ltp"] == ltp and r["volume"] in (0, volume, highest):
            return True
    if filed is None or r["ltp"] is None:
        return False
    price, volume = filed
    return abs(r["ltp"] - price) < SAME_PRICE and r["volume"] in (0, volume)


def untraded_today(
    rows: list[dict],
    previous: dict[str, tuple],
    official: dict[str, float] | None,
    last: dict[str, tuple[float, float]] | None = None,
) -> int:
    """Correct, in place, the chain rows of contracts not traded yet today.

    Until a contract trades, the option chain reports its state from the
    session before: that day's whole volume, and the feed's last open interest,
    which can differ from NSE's settled figure. On 9-Dec-2026 at 09:15, 78 of
    234 NIFTY contracts showed 8-Dec's last price and whole volume, and NIFTY
    15DEC26 22900CE read 455 against NSE's 520. Smart OI counted that volume as
    traded at the open, and the first trade drew a jump in open interest that
    never happened.

    A row has not traded today when its volume is the previous session's
    total, or zero once the broker resets it, and either its open interest and
    price are the record's last reading of that session (`previous`, whose
    total is its last volume or its highest: NATURALGAS 23DEC26 380PE ended
    8-Dec on a filled minute holding 0, and opened 9-Dec at 975), or its
    price is the session's last trade in the exchange's file (`last`). The
    file is what covers a series' first day: the record follows the nearest
    expiry, so on 9-Dec it held no 15DEC26 reading from 8-Dec at all. Such a
    row's volume becomes 0, and its open interest the exchange's close where
    `official` holds it. Returns how many rows were corrected.
    """
    corrected = 0
    for r in rows:
        # A row the live feed supplied traded today: the book keeps no other.
        if r.get("source") != "live":
            continue
        filed = last.get(r["symbol"]) if last else None
        if not _not_traded_yet(r, previous.get(r["symbol"]), filed):
            continue
        r["volume"] = 0
        settled = official.get(r["symbol"]) if official else None
        if settled is not None and settled > 0:
            r["oi"] = int(settled)
        corrected += 1
    return corrected


# (exchange, session) whose file the recorder has asked for itself.
_file_asked: set[tuple[str, date]] = set()
_file_lock = threading.Lock()


def _exchange_file(exchange: str, trade_date: date) -> Bhavcopy | None:
    """The exchange's file of the session before `trade_date`, for the correction.

    Startup loads it and the charts keep it, so it is normally in hand. A
    minute recorded while startup was still reading it was stored as the
    broker sent it: on 9-Dec-2026 the first minute after a restart (12:54)
    kept the broker's open interest on 20 NIFTY contracts not traded that day
    (15DEC26 23950CE 325, NSE's close 455), as the file logged at 12:53:59 was
    still being parsed. So the recorder asks for it itself, joining a download
    already running, but once per exchange and session: while NSE is down, a
    minute must not wait on it again.
    """
    from services.nse_oi_bhavcopy import cached_previous_session_oi, previous_session_oi

    book = cached_previous_session_oi(exchange, trade_date)
    if book is not None:
        return book
    with _file_lock:
        if (exchange, trade_date) in _file_asked:
            return None
        for old in [k for k in _file_asked if k[1] != trade_date]:
            _file_asked.discard(old)
        _file_asked.add((exchange, trade_date))
    return previous_session_oi(exchange, record_failure=False, session=trade_date)


def _correct_untraded(rows: list[dict], underlying: str, quote_exchange: str) -> None:
    """untraded_today with the record's previous session and the exchange's file. Never raises."""
    if not rows:
        return
    trade_date = rows[0]["trade_date"]
    key = (underlying, trade_date)
    try:
        previous = _previous_last.get(key)
        if previous is None:
            from database.oi_flow_db import last_readings_before

            previous = _previous_last[key] = last_readings_before(underlying, trade_date)
        book = _exchange_file(options_exchange(quote_exchange), trade_date)
        usable = book is not None and book.trade_date < trade_date
        official = book.oi if usable else None
        last = book.last if usable else None
        untraded_today(rows, previous, official, last)
    except Exception:
        # Stored as the chain reported it, as before: a correction is never
        # worth a lost minute.
        logger.exception(f"oi_flow: could not check {underlying}'s untraded contracts")


def record_once(now_ist: datetime | None = None, only: str | None = None) -> int:
    """One sample of every recorded underlying, or of `only`. Never raises: a
    scheduler job that raised would stop the minute beat for the rest of the day."""
    now_ist = now_ist or datetime.now(IST)
    # Each underlying records while its own market is open, and the minute
    # decides, not the seconds the beat runs at: the closing minute (F&O's
    # 15:45, MCX's 23:55) is read at 15:45:05, after its own close. Testing
    # that moment against the close left every session's final reading to a
    # history fill, so the next session's open, which still shows that final
    # state until a contract trades, matched no stored reading: on 9-Dec-2026
    # 44 MCX contracts kept 8-Dec's whole volume at 09:00 (CRUDEOIL 16DEC26
    # 8350CE 3295 at 31.5, the record's last 3290 at 30.5 from 23:54).
    minute = now_ist.replace(second=0, microsecond=0)
    active = [
        (u, q)
        for u, q in recorded_underlyings()
        if (only is None or u == only) and within_session(minute, q)
    ]
    if not active:
        return 0
    api_key = _api_key()
    if not api_key:
        logger.debug("oi_flow: no API key yet, skipping this minute")
        return 0
    from services.option_chain_service import get_option_chain

    sample_time = now_ist.replace(second=0, microsecond=0, tzinfo=None)
    started = time.monotonic()
    # The feed's state at this minute's boundary, taken before any chain call:
    # the book keeps only the latest boundary, so an underlying whose chain
    # comes back after the next one could no longer reach its own minute.
    fed = {u: _feed_minute(u, sample_time) for u, _ in active}
    written = 0
    bulk = _bulk_chains(active, api_key, sample_time, fed) if record_full_chain() else None
    for underlying, quote_exchange in active:
        if stream_registry.should_stop():
            break  # this runs on a scheduler thread, which Python waits for at exit
        try:
            expiry = nearest_expiry(underlying, quote_exchange, api_key, sample_time.date())
            if not expiry:
                logger.warning(
                    f"oi_flow: no option expiry found for {underlying}, skipping it this minute"
                )
                continue
            if bulk is not None:
                chain = bulk.get(underlying)
                ok = chain is not None
            else:
                ok, chain, _ = get_option_chain(
                    underlying, quote_exchange, expiry, recorded_strikes(), api_key
                )
                broker_call_stats.note("oi_flow_recorder", "option_chain")
            # A chain that came back after its minute ended holds a later
            # minute's open interest. Stored under this one it drew a jump that
            # never happened (19-Oct-2026, NIFTY 09:59 and 10:00, when Upstox
            # calls waited minutes).
            late = ok and now_ist.second + (time.monotonic() - started) >= 60
            if ok and not late:
                _overlay_feed(chain, underlying, sample_time, fed[underlying])
                rows = chain_samples(chain, underlying, quote_exchange, expiry, sample_time, "live")
                _correct_untraded(rows, underlying, quote_exchange)
                written += insert_samples(rows)
            else:
                written += _record_from_feed(
                    underlying, quote_exchange, expiry, sample_time, fed[underlying], late
                )
                continue
        except Exception:
            logger.exception(f"oi_flow: recording {underlying} failed this minute")
            continue
        # Announced the moment its own minute is stored. Waiting for the whole
        # loop, one option chain after another, held NIFTY's chart 2.4-2.7 s
        # behind the beat on 19-Oct-2026 while four other underlyings recorded.
        _rebuild_watched({underlying})
    return written


def _bulk_chains(
    active: list[tuple[str, str]],
    api_key: str,
    minute: datetime,
    fed: dict[str, tuple[dict[str, dict], float | None]],
) -> dict[str, dict] | None:
    """Every active underlying's chain from one list of quotes; empty when it failed."""
    from services.market_read_service import quotes_wanted
    from services.oi_flow_bulk import Wanted, read_chains

    wanted = []
    try:
        for underlying, quote_exchange in active:
            expiry = nearest_expiry(underlying, quote_exchange, api_key, minute.date())
            if expiry:
                exchange = options_exchange(quote_exchange)
                wanted.append(Wanted(underlying, quote_exchange, exchange, expiry))
        beside = quotes_wanted({u for u, _ in active})
        return read_chains(wanted, api_key, fed, beside, minute)
    except Exception:
        # Each underlying then stores what the live feed held at the minute.
        logger.exception("oi_flow: the minute's chains could not be read")
        return {}


def _feed_minute(underlying: str, sample_time: datetime) -> tuple[dict[str, dict], float | None]:
    """The live feed's {symbol: {ltp, oi, volume}} at `sample_time`'s boundary
    and the underlying's price then; ({}, None) when the book is off or holds
    another minute."""
    try:
        from services.live_option_book import enabled, get_book
    except ImportError:
        return {}, None
    if not enabled():
        return {}, None
    book = get_book()
    return book.minute_state(underlying, sample_time), book.minute_spot(underlying, sample_time)


def _feed_chain(
    underlying: str,
    quote_exchange: str,
    expiry: str,
    fed: tuple[dict[str, dict], float | None],
) -> dict | None:
    """An option chain of the contracts the feed spoke for at the minute's
    boundary, or None when it held none or no price for the underlying then.

    Contracts come from the symbol master, so this makes no broker call.
    """
    state, spot = fed
    if not state or not spot:
        return None
    from services.live_option_book import get_book

    listed = get_book().contracts(underlying, options_exchange(quote_exchange), expiry)
    rows: dict[float, dict] = {}
    for symbol, leg in state.items():
        meta = listed.get(symbol)
        if meta is None:
            continue
        strike, side, lot = meta
        rows.setdefault(strike, {"strike": strike})[side.lower()] = {
            "symbol": symbol,
            "ltp": leg["ltp"],
            "oi": leg["oi"],
            "volume": leg.get("volume"),
            "lotsize": lot,
            "_source": "feed",
        }
    if not rows:
        return None
    return {"underlying_ltp": spot, "chain": [rows[k] for k in sorted(rows)]}


def _record_from_feed(
    underlying: str,
    quote_exchange: str,
    expiry: str,
    sample_time: datetime,
    fed: tuple[dict[str, dict], float | None],
    late: bool,
) -> int:
    """Store a minute whose option chain failed or came back late from the feed alone.

    The feed holds the contracts around the price (OI_BOOK_STRIKES), which is
    every one the Writer Flow readers use. Dropped instead, the minute waited
    for the gap fill, which asks history once per contract from the same
    Upstox allowance the chains wait on. On 7-Dec-2026, with seven
    underlyings recorded whole one after another, NIFTY had no live reading
    for 48 of 385 minutes and MIDCPNIFTY, fifth in line, for 325.
    """
    what = "arrived after its minute" if late else "was not available"
    chain = _feed_chain(underlying, quote_exchange, expiry, fed)
    if chain is None:
        logger.warning(
            f"oi_flow: option chain for {underlying} {what} ({sample_time:%H:%M}) and the "
            "live feed held nothing for it; the gap fill will take that minute from history"
        )
        return 0
    logger.warning(
        f"oi_flow: option chain for {underlying} {what} ({sample_time:%H:%M}); "
        "stored the contracts the live feed held at the minute"
    )
    return insert_samples(
        chain_samples(chain, underlying, quote_exchange, expiry, sample_time, "feed")
    )


def _overlay_feed(
    chain: dict,
    underlying: str,
    sample_time: datetime,
    fed: tuple[dict[str, dict], float | None] | None = None,
) -> int:
    """Put the live feed's state at the minute boundary over the chain's values.

    The chain call answers a few seconds after the minute ends, so its open
    interest can already hold the next minute's first update. The live option
    book (OI_BOOK_ENABLED) copies the feed at the boundary itself; for every
    contract the feed updated during the minute, that is the state the minute
    ended with. Contracts the feed did not speak for keep the chain's values.
    Returns how many legs were taken from the feed. `fed` is the state as
    _feed_minute took it; read now when not given.
    """
    state, spot = fed if fed is not None else _feed_minute(underlying, sample_time)
    if not state:
        return 0
    # The index at the same instant, so a premium move and the index move
    # read against it come from one moment.
    if spot:
        chain["underlying_ltp"] = spot
    taken = 0
    for row in chain.get("chain") or []:
        for side in ("ce", "pe"):
            leg = row.get(side) or {}
            fed = state.get(leg.get("symbol") or "")
            if fed:
                leg["ltp"] = fed["ltp"]
                leg["oi"] = fed["oi"]
                if fed.get("volume") is not None:
                    leg["volume"] = fed["volume"]
                leg["_source"] = "feed"
                taken += 1
    return taken


# The Socket.IO event an open chart listens for: a new minute is recorded.
UPDATE_EVENT = "writer_flow_update"


def _rebuild_watched(underlyings: set[str]) -> None:
    """After a write: rebuild the views someone is watching, then tell open charts.

    The rebuild comes first, so the fetch a chart makes on hearing the event is
    served from memory. Charts used to find a new minute only at their own
    60-second poll, anywhere from 5 to 60 seconds after it was recorded.
    """
    if not underlyings:
        return
    from services.market_read_service import on_minute
    from services.oi_levels_service import rebuild_watched as rebuild_levels
    from services.writer_flow_service import rebuild_watched

    rebuild_watched(underlyings)
    _announce(underlyings)
    # After the announcement: the levels take longer than the flow, and the
    # strips should not wait for them. A chart that asks meanwhile waits for
    # this same build rather than starting another.
    rebuild_levels(underlyings)
    # Only queued: the read runs on its own thread, never on this beat.
    for underlying in underlyings:
        on_minute(underlying)


def _announce(underlyings: set[str]) -> None:
    """Tell open charts which underlyings have a new minute. Never raises."""
    try:
        from extensions import emit_from_any_thread

        for underlying in sorted(underlyings):
            emit_from_any_thread(UPDATE_EVENT, {"underlying": underlying})
    except Exception:
        # A chart that misses this still finds the minute at its next poll.
        logger.exception("oi_flow: could not announce the new minute to open charts")


def history_samples(
    records: list[dict],
    leg: dict,
    spot_by_minute: dict[datetime, float],
    wanted: set[datetime] | None = None,
    session: tuple[dtime, dtime] | None = None,
    anchors: list[tuple] | None = None,
) -> list[dict]:
    """Backfill rows from one contract's one-minute history, for `wanted` minutes only if given.

    `records` is the whole day's history, oldest first or not: each row's
    volume is the day's total through its candle, as the live recorder stores
    it and every reader differences it.

    `anchors` are the contract's stored readings, (sample_time, oi, ltp,
    volume), that the filled minutes follow (fill: the last one before each
    gap). A minute after one starts from it and adds only what history says
    traded since: history's own running total and open interest disagree
    with the live record. On 9-Dec-2026 NATURALGAS 23DEC26 370PE read
    (349, 43.55, 13) live from 12:40 to 13:00 with no trade, and the filled
    12:52 minute read (351, 43.55, 11) from history: an open interest change
    and a volume fall that never happened. With nothing traded since its
    anchor a minute repeats it; otherwise it takes the price and open
    interest of the last candle that traded.
    """
    # A candle's volume is its own minute's. Stored as it was, the filled
    # minutes of BHEL 29DEC26 520CE on 9-Dec-2026 read 2625, 0, 0, 5250 and the
    # next live minute 7875, the morning's day total: Smart OI and the market
    # read took the whole morning's trading as traded in that one minute.
    candles: list[tuple[datetime, int, int, float | None, float | None]] = []
    day_volume = 0
    for r in sorted(records, key=lambda x: _finite(x.get("timestamp")) or 0):
        ts = r.get("timestamp")
        if ts is None:
            continue
        traded = _finite(r.get("volume"))
        traded_lots = int(traded) if traded is not None and traded > 0 else 0
        day_volume += traded_lots
        # A candle holds the state at the END of its minute, which is what
        # the live recorder reads a minute later: measured on 16-Oct-2026,
        # NIFTY 23100 CE, live OI at t equalled the candle labelled t-1 in 25
        # of 35 minutes and the candle labelled t in 7. So a candle is stored
        # at its minute plus one, or every filled minute sat a minute early.
        t = datetime.fromtimestamp(int(ts), IST).replace(
            tzinfo=None, second=0, microsecond=0
        ) + timedelta(minutes=1)
        candles.append((t, traded_lots, day_volume, _finite(r.get("oi")), _finite(r.get("close"))))
    since = _SinceAnchor(candles, anchors)
    rows = []
    for i, (t, _traded, total, oi, close) in enumerate(candles):
        if session is not None and not (session[0] <= t.time() <= session[1]):
            continue
        if wanted is not None and t not in wanted:
            continue
        # A candle with no OI reading is not a reading of zero: stored as 0 it
        # read as every writer leaving the strike in one minute.
        if oi is None or close is None:
            continue
        reading = since.reading(i) or (int(oi), close, total)
        rows.append(
            {
                **leg,
                "trade_date": t.date(),
                "sample_time": t,
                "oi": reading[0],
                "ltp": reading[1],
                "volume": reading[2],
                # The underlying's own candle for the same minute, shifted alike.
                "spot": spot_by_minute.get(t),
                "source": "backfill",
            }
        )
    return rows


class _SinceAnchor:
    """history_samples' readings for minutes that follow a stored reading."""

    def __init__(
        self,
        candles: list[tuple[datetime, int, int, float | None, float | None]],
        anchors: list[tuple] | None,
    ) -> None:
        self.candles = candles
        self.times = [c[0] for c in candles]
        self.anchors = sorted(a for a in anchors or [] if a[1] is not None and a[3] is not None)
        self.anchor_times = [a[0] for a in self.anchors]
        # Per candle: the last one at or before it that traded, and the last
        # one with an open interest reading; -1 for none.
        self.last_traded: list[int] = []
        self.last_oi: list[int] = []
        traded, with_oi = -1, -1
        for i, c in enumerate(candles):
            traded = i if c[1] > 0 else traded
            with_oi = i if c[3] is not None else with_oi
            self.last_traded.append(traded)
            self.last_oi.append(with_oi)

    def reading(self, i: int) -> tuple[int, float, int] | None:
        """(oi, ltp, volume) at candle `i` from the last anchor before it; None without one.

        The volume is the anchor's plus what traded since; the open interest
        the anchor's plus history's change since; the price the last trade's.
        """
        t = self.times[i]
        k = bisect.bisect_left(self.anchor_times, t) - 1
        if k < 0:
            return None
        at, oi, ltp, volume = self.anchors[k][:4]
        before = bisect.bisect_right(self.times, at) - 1
        traded = self.candles[i][2] - (self.candles[before][2] if before >= 0 else 0)
        last = self.last_traded[i]
        close = self.candles[i][4]
        if traded <= 0 or last < 0 or self.times[last] <= at:
            return int(oi), ltp if ltp is not None else close, int(volume)
        then = self.last_oi[before] if before >= 0 else -1
        now_oi = self.candles[i][3]
        moved = now_oi - self.candles[then][3] if then >= 0 and now_oi is not None else 0
        last_close = self.candles[last][4]
        return (
            max(0, int(oi + moved)),
            last_close if last_close is not None else close,
            int(volume) + traded,
        )


def missing_minutes(
    held: set[datetime],
    today: date,
    now: datetime,
    session: tuple[dtime, dtime],
) -> list[datetime]:
    """Session minutes after the open, up to GAP_SETTLE_MINUTES ago, that hold no sample.

    The opening minute itself is never one: a candle is stored at its minute
    plus one, so the opening minute would need the candle before the open,
    which does not exist. Asking for it cost one history call per contract,
    twice a day and again after every restart, some 630 calls a day for five
    underlyings, every one of them answered with nothing. Only the live beat
    records it.
    """
    last = min(
        now.replace(second=0, microsecond=0) - timedelta(minutes=GAP_SETTLE_MINUTES),
        datetime.combine(today, session[1]),
    )
    out = []
    t = datetime.combine(today, session[0]) + timedelta(minutes=1)
    while t <= last:
        if t not in held:
            out.append(t)
        t += timedelta(minutes=1)
    return out


def gap_starts(missing: list[datetime]) -> list[datetime]:
    """The first minute of each run of consecutive missing minutes."""
    ordered = sorted(missing)
    return [
        m for i, m in enumerate(ordered) if i == 0 or m - ordered[i - 1] != timedelta(minutes=1)
    ]


def longest_gap(missing: list[datetime]) -> int:
    """Minutes in the longest unbroken run of missing minutes."""
    held = set(missing)
    longest = 0
    for start in gap_starts(missing):
        length = 1
        while start + timedelta(minutes=length) in held:
            length += 1
        longest = max(longest, length)
    return longest


def fill_anchors(
    underlying: str, expiry: str, day: date, missing: list[datetime]
) -> dict[str, list[tuple]]:
    """{symbol: [(sample_time, oi, ltp, volume), ...]}, the stored reading before each gap.

    One read per gap, not per minute: every minute of a gap follows the same
    reading, and the history between them supplies the rest.
    """
    from database.oi_flow_db import readings_before

    out: dict[str, list[tuple]] = {}
    for start in gap_starts(missing):
        for symbol, reading in readings_before(underlying, expiry, day, start).items():
            out.setdefault(symbol, []).append(reading)
    return out


def fill_gaps(now_ist: datetime | None = None) -> int:
    """Fill today's missing minutes from one-minute history. Never raises.

    The startup backfill is this with the whole morning missing. Returns the
    number of rows offered for storage.
    """
    global _gap_day
    now_ist = now_ist or datetime.now(IST)
    if not _fill_lock.acquire(blocking=False):
        return 0
    try:
        today = now_ist.date()
        if _gap_day != today:
            _gap_tries.clear()
            _gap_day = today
        api_key = _api_key()
        if not api_key:
            return 0
        written = 0
        stored: set[str] = set()
        for underlying, quote_exchange in recorded_underlyings():
            if stream_registry.should_stop():
                break  # a scheduler thread: Python waits for it before exiting
            try:
                filled = _fill_underlying(underlying, quote_exchange, api_key, now_ist)
                written += filled
                if filled:
                    stored.add(underlying)
            except Exception:
                logger.exception(f"oi_flow: filling missed minutes of {underlying} failed")
        _rebuild_watched(stored)
        return written
    finally:
        _fill_lock.release()


def _fill_underlying(
    underlying: str,
    quote_exchange: str,
    api_key: str,
    now_ist: datetime,
    past_day: date | None = None,
) -> int:
    """Fill missed minutes of today, or of a whole past session when `past_day` is given."""
    from services.history_service import get_history
    from services.option_chain_service import get_option_chain

    today = past_day or now_ist.date()
    session = session_for(quote_exchange, today)
    if session is None:
        return 0
    if past_day is None:
        now = now_ist.replace(tzinfo=None)
        if now.time() < session[0]:
            return 0
    else:
        # A finished session: every minute of it, as if asked just after the close.
        now = datetime.combine(today, session[1]) + timedelta(minutes=GAP_SETTLE_MINUTES + 1)
    # The nearest expiry listed now. For a past day that is the contract the
    # broker can still serve: an expired weekly has left the symbol master.
    expiry = nearest_expiry(underlying, quote_exchange, api_key, now_ist.date())
    if not expiry:
        return 0
    held = recorded_minutes(underlying, expiry, today)
    if past_day is None:
        missing = [
            m
            for m in missing_minutes(held, today, now, session)
            if _gap_tries.get((underlying, m), 0) < GAP_MAX_TRIES
        ]
        if now.time() <= session[1] and longest_gap(missing) < GAP_NOW_MINUTES:
            return 0
        if not broker_allowance.spare(broker_allowance.KEEP_FROM_FILLS, "history"):
            return 0  # before the tries are counted: it was not tried
        for m in missing:
            _gap_tries[(underlying, m)] = _gap_tries.get((underlying, m), 0) + 1
    else:
        missing = missing_minutes(held, today, now, session)
    if not missing:
        return 0

    margin = timedelta(minutes=GAP_MARGIN_MINUTES)
    legs = contracts_between(underlying, expiry, today, missing[0] - margin, missing[-1] + margin)
    if legs and record_full_chain():
        # The whole chain is recorded, but a gap is filled for the window
        # around the price then: every listed strike would be a history call
        # each (316 for NIFTY) for minutes no reader needs whole.
        price = spot_between(underlying, expiry, today, missing[0] - margin, missing[-1] + margin)
        if price is not None:
            listed = sorted({float(leg["strike"]) for leg in legs})
            atm = min(range(len(listed)), key=lambda k: abs(listed[k] - price))
            n = strikes_around_atm()
            keep = set(listed[max(0, atm - n) : atm + n + 1])
            legs = [leg for leg in legs if float(leg["strike"]) in keep]
    if not legs:
        # Nothing recorded near the gap (a cold start): the window as it is now.
        ok, chain, _ = get_option_chain(
            underlying, quote_exchange, expiry, strikes_around_atm(), api_key, with_quotes=False
        )
        if not ok:
            return 0
        legs = chain_legs(chain, quote_exchange)

    day = today.strftime("%Y-%m-%d")
    spot_symbol, spot_exchange = underlying, quote_exchange
    if quote_exchange == "MCX":
        # MCX lists no spot: its options are priced against the near-month
        # future, which is what the live chain reports as the underlying too.
        from services.option_symbol_service import resolve_underlying_quote

        resolved = resolve_underlying_quote(underlying, "MCX")
        if resolved:
            spot_symbol, spot_exchange = resolved

    def history(symbol: str, exchange: str):
        # A past day reads the local options store first (instant once the
        # nightly fill has run) and keeps what the broker sends; today goes
        # to the broker as always.
        if past_day is not None:
            from services.options_store_service import stored_history

            hit = stored_history(symbol, exchange, "1m", day, day, api_key=api_key, background=True)
            if hit is not None:
                return hit
        return get_history(symbol, exchange, "1m", day, day, api_key=api_key, background=True)

    ok, spot_body, _ = history(spot_symbol, spot_exchange)
    spot_by_minute = {}
    for r in (spot_body.get("data") or []) if ok else []:
        close = _finite(r.get("close"))
        if close is None or close <= 0:
            continue
        t = datetime.fromtimestamp(int(r["timestamp"]), IST).replace(
            tzinfo=None, second=0, microsecond=0
        ) + timedelta(minutes=1)
        spot_by_minute[t] = close

    wanted = set(missing)
    anchors = fill_anchors(underlying, expiry, today, missing)
    written = 0
    for leg in legs:
        # Hundreds of legs, each waiting its turn for history: a fill that
        # ignored the stop signal kept OpenAlgo alive for minutes after it.
        if stream_registry.should_stop():
            break
        if not broker_allowance.spare(broker_allowance.KEEP_FROM_FILLS, "history"):
            break
        base = {
            "underlying": underlying,
            "exchange": leg["exchange"],
            "expiry": expiry,
            "strike": leg["strike"],
            "side": leg["side"],
            "symbol": leg["symbol"],
            "lot_size": leg["lot_size"],
        }
        ok, body, _ = history(leg["symbol"], leg["exchange"])
        if ok:
            written += insert_samples(
                history_samples(
                    body.get("data") or [],
                    base,
                    spot_by_minute,
                    wanted,
                    session,
                    anchors.get(leg["symbol"]),
                )
            )
        if body.get("source") != "store":
            time.sleep(FILL_REST_SECONDS)  # the rest is for the broker, not for a local read
    filled = len(wanted & recorded_minutes(underlying, expiry, today))
    logger.info(
        f"oi_flow: {underlying} {expiry} had {len(missing)} missed minutes, "
        f"filled {filled} from history"
    )
    return written


# Past sessions rebuilt from broker history on request (Load Past Sessions on
# a chart whose underlying was not being recorded that day). One worker, so
# the rebuilds take their turns in the history queue one day at a time; each
# (underlying, day) is tried once per process.
PAST_DAYS_MAX = 10
_past_states = LockedTTLCache(maxsize=256, ttl=6 * 3600)
_past_lock = threading.Lock()
_past_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="oi-flow-past")


def rebuild_past_day(underlying: str, chart_exchange: str, day: date) -> str:
    """Start rebuilding one past session from history. Never raises.

    Answers "rebuilding" (started now or already running), "done", "empty"
    (tried, nothing the broker could serve), "too_old", "closed" (no session
    that day), "unknown" (no options by that name) or "off".
    """
    try:
        today = datetime.now(IST).date()
        if not (today - timedelta(days=PAST_DAYS_MAX * 2) <= day < today):
            return "too_old"
        quote_exchange = dict(recorded_underlyings()).get(underlying) or _quote_exchange_for(
            underlying, chart_exchange
        )
        if not quote_exchange:
            return "unknown"
        if session_for(quote_exchange, day) is None:
            return "closed"
        key = (underlying, day)
        with _past_lock:
            state = _past_states.get(key)
            if state is not None:
                return state
            _past_states[key] = "rebuilding"
        _past_pool.submit(_rebuild_past, underlying, quote_exchange, day)
        return "rebuilding"
    except Exception:
        logger.exception(f"oi_flow: starting a rebuild of {underlying} {day} failed")
        return "off"


def past_day_rebuilding(underlying: str, day: date) -> bool:
    """Whether a rebuild of that day is running now: its rows are not all in yet."""
    return _past_states.get((underlying, day)) == "rebuilding"


def _rebuild_past(underlying: str, quote_exchange: str, day: date) -> None:
    key = (underlying, day)
    written = 0
    try:
        api_key = _api_key()
        if api_key and not stream_registry.should_stop():
            # insert_samples bumps the record's generation, so the next read of
            # that day is built fresh; today's views and the market read are
            # not touched by a past day.
            written = _fill_underlying(underlying, quote_exchange, api_key, datetime.now(IST), day)
    except Exception:
        logger.exception(f"oi_flow: rebuilding {underlying} {day} from history failed")
    finally:
        _past_states[key] = "done" if written else "empty"
        logger.info(f"oi_flow: rebuilt {underlying} {day} from history, {written} rows")


def backfill_today(now_ist: datetime | None = None) -> int:
    """The startup fill: every minute since the open that is not held. Never raises."""
    return fill_gaps(now_ist)


def _prepare_levels() -> None:
    """Have the option levels' past days ready before a chart asks. Never raises."""
    from services.oi_levels_service import prepare_past_days

    prepare_past_days([underlying for underlying, _ in configured_underlyings()])


def init_oi_flow_recorder() -> None:
    """Idempotent start: database, minute beat, and one backfill shortly after."""
    global _scheduler
    with _lock:
        if _scheduler is not None:
            return
        if not claim_writer():
            logger.warning(
                "Writer Flow recorder not started: another OpenAlgo process is already "
                "recording into the same Writer Flow database. Stop the other copy, "
                "or give each its own OI_FLOW_DATABASE_PATH, and restart."
            )
            return
        init_oi_flow_database()
        _scheduler = BackgroundScheduler(timezone=IST)
        _scheduler.add_job(
            record_once,
            # Every minute from 09:00 to 23:59, any day: the market calendar
            # decides which underlyings are open (weekends, holidays, the MCX
            # evening session and special sessions included).
            trigger=CronTrigger(hour="9-23", minute="*", second=5, timezone=IST),
            id=TICK_JOB_ID,
            # The same reasoning as the TradeFinder snapshot: with one slot, a
            # minute that overran silently took the next minute with it.
            max_instances=2,
            coalesce=True,
            misfire_grace_time=50,
        )
        _scheduler.add_job(
            backfill_today,
            trigger=DateTrigger(run_date=datetime.now(IST) + timedelta(seconds=20)),
            id=BACKFILL_JOB_ID,
        )
        # Minutes the beat missed, every five minutes through every session
        # (the run after F&O's 15:45 close checks its last minutes), and once
        # at 23:58 for MCX's 23:55 close, which the 23:55 run cannot reach
        # past its settle time. No gaps, no broker calls.
        for job_id, minute in ((GAP_JOB_ID, "*/5"), (GAP_CLOSE_JOB_ID, "58")):
            _scheduler.add_job(
                fill_gaps,
                trigger=CronTrigger(
                    hour="23" if job_id == GAP_CLOSE_JOB_ID else "9-23",
                    minute=minute,
                    second=35,
                    timezone=IST,
                ),
                id=job_id,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=240,
            )
        # The chart's option levels count every recorded day of the month, and a
        # day is finished at midnight. Also soon after a start, for a day that
        # ended while OpenAlgo was stopped.
        for job_id, trigger in (
            (LEVELS_JOB_ID, CronTrigger(hour=0, minute=20, timezone=IST)),
            (LEVELS_START_JOB_ID, DateTrigger(datetime.now(IST) + timedelta(seconds=90))),
        ):
            _scheduler.add_job(
                _prepare_levels,
                trigger=trigger,
                id=job_id,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=3600,
            )
        _scheduler.start()
        logger.info(
            f"OI Flow recorder started: {', '.join(u for u, _ in configured_underlyings())}, "
            + (
                "the whole chain"
                if record_full_chain()
                else f"ATM +-{strikes_around_atm()} strikes"
            )
            + ", every minute each one's market is open"
        )


def shutdown_oi_flow_recorder() -> None:
    global _scheduler
    with _on_demand_lock:
        _on_demand.clear()
    with _lock:
        if _scheduler is not None:
            _scheduler.shutdown(wait=False)
            _scheduler = None
        release_writer()
    from services.market_read_service import stop_worker
    from services.writer_flow_service import stop_builder

    stop_builder()
    stop_worker()
