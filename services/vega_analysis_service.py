"""
Vega Analysis Service

Intraday Call Vega and Put Vega for an option chain's window of strikes around
ATM, one point per candle, the way the /vegaanalysis page and the chart
indicator draw them.

For every strike in the window (ATM +- N) each candle prices the call and the
put on the front-month future with Black-76, solves each leg's own implied
volatility, and works out its vega (premium points per 1 point of IV). Calls
and puts are summed separately, so the gap between the two lines is the
volatility skew between them. Two readings of the same legs are returned:

- impact: the premium move caused by IV alone, from the session open. Each
  candle adds, per leg, the previous candle's vega times the change in IV.
- level: the window's total vega at that candle.

The strike window is centred on the spot ATM: on the latest candle of the day
(auto, so the whole day is drawn for the strikes that matter now) or on the
first candle (fixed). The synthetic future (ATM strike + ATM call - ATM put)
is returned alongside, as the price line.

The maths below (`compute_vega_series`) performs no I/O; the fetch around it
is the only part that talks to the broker. With VEGA_SOURCE=stockmojo_first
the StockMojo reading of an NFO or BFO underlying comes from StockMojo's own
data instead, and only from there: when StockMojo cannot answer, the request
is refused with the reason, so the reading never shows a calculation that
differs from StockMojo's page.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date as date_type
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytz

from services.expiry_service import get_expiry_dates
from services.history_service import get_history
from services.iv_chart_service import (
    _convert_timestamp_to_ist,
    _get_quote_exchange,
    calculate_time_to_expiry_at,
)
from services.option_greeks_service import (
    DEFAULT_INTEREST_RATES,
    parse_option_symbol,
    session_close,
)
from services.option_symbol_service import (
    NO_SPOT_EXCHANGES,
    construct_option_symbol,
    find_atm_strike_from_actual,
    find_near_month_futures,
    get_available_strikes,
    get_option_exchange,
)
from services import fno_calendar, listed_strikes, stockmojo_service, strict_history, vega_basis
from services.quotes_service import get_multiquotes
from services.strategy_chart_service import _resolve_trading_window
from utils import broker_call_stats
from utils.logging import get_logger
from utils.step_times import StepTimes
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
# An analysis slower than this names its steps in the log.
SLOW_S = 2.0
#: Widest window: 9 strikes x 2 legs plus the future and the spot stay at 20 history requests.
MAX_WINDOW = 4
ALLOWED_INTERVALS = ("1m", "3m", "5m", "15m")
# The two ways a request leaves the expiry to OpenAlgo.
AUTOMATIC = ("", "AUTO")

# Price histories are cached so a page refresh, a timeframe switch back or the
# indicator asking for the same session does not spend the broker's request
# budget again. A finished session never changes and is kept for hours; today's
# is re-pulled at most every LIVE_HISTORY_TTL seconds, and between those pulls
# the current minute is updated from one multi-symbol quote.
_PAST_HISTORY = LockedTTLCache(maxsize=2048, ttl=6 * 3600)
LIVE_HISTORY_TTL = 300
# Today's frames are kept for the whole session as (fetched_at, frame). One
# older than LIVE_HISTORY_TTL is still answered at once and re-pulled in the
# background (one pull per key at a time), so only the day's very first load
# waits on the paced broker queue.
_LIVE_HISTORY = LockedTTLCache(maxsize=1024, ttl=18 * 3600)
STEPS = {"1m": 1, "3m": 3, "5m": 5, "15m": 15}
CANDLE_OF = {"open": "first", "high": "max", "low": "min", "close": "last", "oi": "last"}
# The longest step between two known minutes of a kept frame still joined by quotes.
LONGEST_QUIET = timedelta(minutes=3)
_REFRESHING: set = set()
_REFRESHING_LOCK = threading.Lock()
# Minutes taken from live quotes since the last full pull, per symbol, so the
# minutes between two pulls stay on the chart. Replaced whole on every write.
_LIVE_MINUTES = LockedTTLCache(maxsize=1024, ttl=LIVE_HISTORY_TTL + 120)
# One small shared pool. Every history request in OpenAlgo books a turn in a
# single paced queue (about three a second), so the pace, not the pool, sets
# the speed. Two workers keep that pace while holding at most two turns at a
# time: with more, a 34-history load booked a dozen seconds of the queue at
# once and the chart's own candle request timed out behind it.
_FETCH_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vega-history")


# ---------------------------------------------------------------------------
# Pure maths
# ---------------------------------------------------------------------------


def _leg_iv_vega(price, forward, strike, years, rate, flag):
    """(iv, vega) of one leg, or (None, None) when IV cannot be solved."""
    from opengreeks.black76 import implied_volatility as black_iv
    from opengreeks.black76 import vega as black_vega

    if not (price and price > 0 and forward and forward > 0 and years > 0):
        return None, None
    try:
        iv = black_iv(price, forward, strike, rate, years, flag)
    except Exception:
        return None, None
    if not iv or not math.isfinite(iv) or iv <= 0:
        return None, None
    try:
        v = black_vega(flag, forward, strike, years, rate, iv)
    except Exception:
        return None, None
    return iv, v


def compute_vega_series(times, forward, legs, strikes, expiry_dt, rate):
    """Call and put vega lines for a window of strikes.

    Args:
        times: candle datetimes (IST, naive or aware), ascending.
        forward: underlying price per candle (None where missing).
        legs: {(strike, "CE"|"PE"): [price or None per candle]}.
        strikes: strikes in the window.
        expiry_dt: expiry datetime, naive IST.
        rate: interest rate as a decimal.

    Returns:
        dict with lists ce_impact, pe_impact, ce_level, pe_level and a
        per-strike snapshot of the last candle.
    """
    n = len(times)
    out = {
        "ce_impact": [None] * n,
        "pe_impact": [None] * n,
        "ce_level": [None] * n,
        "pe_level": [None] * n,
    }
    prev = {}  # (strike, side) -> (iv, vega)
    cum = {"CE": 0.0, "PE": 0.0}
    last_seen = {}
    contrib = dict.fromkeys(legs, 0.0)
    snapshot = {}
    for i, ts in enumerate(times):
        F = forward[i]
        years, _ = calculate_time_to_expiry_at(ts.replace(tzinfo=None), expiry_dt)
        level = {"CE": 0.0, "PE": 0.0}
        seen = {"CE": False, "PE": False}
        for k in strikes:
            for side, flag in (("CE", "c"), ("PE", "p")):
                series = legs.get((k, side))
                if series is None:
                    continue
                p = series[i]
                if p is None:
                    p = last_seen.get((k, side))  # carry the last traded price
                else:
                    last_seen[(k, side)] = p
                iv, v = _leg_iv_vega(p, F, k, years, rate, flag) if F else (None, None)
                if iv is None:
                    continue
                seen[side] = True
                level[side] += v
                if (k, side) in prev:
                    piv, pv = prev[(k, side)]
                    step = pv * (iv - piv) * 100.0
                    cum[side] += step
                    contrib[(k, side)] += step
                prev[(k, side)] = (iv, v)
                snapshot[(k, side)] = {"price": p, "iv": round(iv * 100, 2), "vega": round(v, 2)}
        for side, key in (("CE", "ce"), ("PE", "pe")):
            if seen[side]:
                out[f"{key}_impact"][i] = round(cum[side], 2)
                out[f"{key}_level"][i] = round(level[side], 2)
    out["strikes"] = [
        {
            "strike": k,
            "ce": snapshot.get((k, "CE")),
            "pe": snapshot.get((k, "PE")),
            "ce_impact": round(contrib.get((k, "CE"), 0.0), 2),
            "pe_impact": round(contrib.get((k, "PE"), 0.0), 2),
        }
        for k in strikes
    ]
    return out


#: Strikes each side of the StockMojo-method window: ATM and this many listed
#: strikes beyond it (calls upward, puts downward). Fitted against StockMojo's
#: own output on four series (two expiries x Auto/Fixed): the day averages
#: agree to 0.1 and the minute lines to under one point.
STOCKMOJO_OTM_STRIKES = 15
# Raise when the method's rules change: a past day kept under the earlier ones
# is then worked out again instead of being served.
STOCKMOJO_RULES = 3


def _carried_prices(series):
    """One leg's prices as an array, each gap holding the last price before it."""
    prices = np.array([np.nan if p is None else p for p in series], dtype=float)
    known = np.where(np.isnan(prices), 0, np.arange(len(prices)))
    return prices[np.maximum.accumulate(known)] if len(prices) else prices


def _leg_iv_vegas(prices, forward, strike, years, rate, flag):
    """_leg_iv_vega for every candle of one leg at once: (iv, vega), NaN where not solvable."""
    from opengreeks.black76 import implied_volatility_array, vega_array

    iv, vega = np.full(len(prices), np.nan), np.full(len(prices), np.nan)
    usable = np.flatnonzero((prices > 0) & (forward > 0) & (years > 0))
    if not len(usable):
        return iv, vega
    p, f, t = prices[usable], forward[usable], years[usable]
    strikes = np.full(len(usable), float(strike))
    found = np.asarray(implied_volatility_array(p, f, strikes, rate, t, flag))
    good = np.isfinite(found) & (found > 0)
    if good.any():
        at = usable[good]
        iv[at] = found[good]
        vega[at] = vega_array(flag, f[good], strikes[good], t[good], rate, found[good])
    return iv, vega


def compute_total_vega_lines(times, forward, legs, call_strikes, put_strikes, expiry_dt, rate=0.0):
    """Total call vega and total put vega per candle, and their change since the open.

    The StockMojo method: calls at ATM and above, puts at ATM and below, each
    leg's IV solved from its own price against `forward`, vega per 1 point of
    IV, summed per side. No I/O.

    Returns:
        dict with ce_level, pe_level, ce_change, pe_change (lists, None where a
        side has no solvable leg yet) and a per-strike snapshot of the last candle.
    """
    n = len(times)
    out = {
        "ce_level": [None] * n,
        "pe_level": [None] * n,
        "ce_change": [None] * n,
        "pe_change": [None] * n,
    }
    snapshot = {}
    fwd = np.array([np.nan if f is None else f for f in forward], dtype=float)
    years = np.array(
        [calculate_time_to_expiry_at(ts.replace(tzinfo=None), expiry_dt)[0] for ts in times],
        dtype=float,
    )
    for side, flag, strikes in (("CE", "c", call_strikes), ("PE", "p", put_strikes)):
        total, seen = np.zeros(n), np.zeros(n, dtype=bool)
        for k in strikes:
            if (k, side) not in legs:
                continue
            prices = _carried_prices(legs[(k, side)])
            iv, vega = _leg_iv_vegas(prices, fwd, k, years, rate, flag)
            solved = np.isfinite(iv)
            if not solved.any():
                continue
            total += np.where(solved, vega, 0.0)
            seen |= solved
            last = int(np.flatnonzero(solved)[-1])
            snapshot[(k, side)] = {
                "price": float(prices[last]),
                "iv": round(float(iv[last]) * 100, 2),
                "vega": round(float(vega[last]), 2),
            }
        at = np.flatnonzero(seen).tolist()
        key = side.lower()
        for i in at:
            out[f"{key}_level"][i] = round(float(total[i]), 2)
            out[f"{key}_change"][i] = round(float(total[i] - total[at[0]]), 2)
    every = sorted(set(call_strikes) | set(put_strikes))
    out["strikes"] = [
        {
            "strike": k,
            "ce": snapshot.get((k, "CE")) if k in call_strikes else None,
            "pe": snapshot.get((k, "PE")) if k in put_strikes else None,
            "ce_impact": 0.0,
            "pe_impact": 0.0,
        }
        for k in every
    ]
    return out


def otm_strikes(available, atm, n):
    """ATM and n listed strikes above it (calls), and ATM and n below it (puts)."""
    ordered = sorted(set(available))
    if atm not in ordered:
        return [atm], [atm]
    i = ordered.index(atm)
    return ordered[i : i + n + 1], ordered[max(0, i - n) : i + 1]


def window_strikes(available, atm, n):
    """The ATM strike and N listed strikes either side of it."""
    ordered = sorted(set(available))
    if atm not in ordered:
        return [atm]
    i = ordered.index(atm)
    return ordered[max(0, i - n) : i + n + 1]


# ---------------------------------------------------------------------------
# Fetch and assemble
# ---------------------------------------------------------------------------


def nearest_expiry(listed, day):
    """The first listed expiry (DD-MMM-YY) on or after `day`, as DDMMMYY; None if none is."""
    best = None
    for text in listed or []:
        try:
            when = datetime.strptime(text, "%d-%b-%y").date()
        except ValueError:
            continue
        if when >= day and (best is None or when < best):
            best = when
    return best.strftime("%d%b%y").upper() if best else None


def automatic_expiry(
    base: str, options_exchange: str, day: date_type, today: date_type
) -> str | None:
    """The nearest expiry open on a session, as DDMMMYY, or None when none is listed.

    The symbol table forgets a contract once it has expired, so an earlier day is asked of the
    exchange's own list of that day. MCX has no such list: there it is the nearest one still
    listed, which for a day before the last expiry is a later one.

    Raises:
        listed_strikes.ListUnknown: the exchange's list of an earlier day is not available now.
    """
    if day < today and options_exchange in ("NFO", "BFO"):
        open_then = listed_strikes.nearest_expiry(base, options_exchange, day)
        return f"{open_then:%d%b%y}".upper() if open_then else None
    ok, answer, _ = get_expiry_dates(base, options_exchange, "options")
    return nearest_expiry(answer.get("data") if ok else None, day)


def _history_df(symbol, exchange, interval, start, end, api_key, strict=False):
    """One symbol's candles as an IST-indexed frame, from the cache when it can.

    None when it has no candles, and when the broker refused, unless `strict`,
    which raises vega_basis.PricesRefused for a refusal.
    """
    try:
        return _read_history(symbol, exchange, interval, start, end, api_key)
    except vega_basis.PricesRefused:
        if strict:
            raise
        return None


def _read_history(symbol, exchange, interval, start, end, api_key):
    if interval == "1m" and start == end:
        # Every F&O stock's contracts are collected each minute where that is on.
        from services.minute_collector import session_candles

        known, kept = session_candles(symbol, exchange, date_type.fromisoformat(start))
        if known:
            return kept
    today = datetime.now(IST).strftime("%Y-%m-%d")
    live = end >= today
    key = (symbol, exchange, interval, start, end)
    if not live:
        hit = _PAST_HISTORY.get(key)
        if hit is not None:
            return hit.copy()
        df = _fetch_history(symbol, exchange, interval, start, end, api_key)
        if df is not None:
            _PAST_HISTORY[key] = df
            return df.copy()
        return None

    hit = _LIVE_HISTORY.get(key)
    if hit is not None and _unbroken(symbol, exchange, interval, hit[0]):
        if time.monotonic() - hit[0] >= LIVE_HISTORY_TTL:
            _refresh_live_later(key, api_key)
        return None if hit[1] is None else hit[1].copy()
    return _pull_live(key, api_key)


def _asked_at(fetched_at):
    """The time of day a frame kept with a monotonic stamp was asked for."""
    return datetime.now(IST) - timedelta(seconds=time.monotonic() - fetched_at)


def _unbroken(symbol, exchange, interval, fetched_at):
    """Whether quotes carry a kept frame from when it was asked for up to now.

    Reopened after a quiet spell, a kept frame ends where it was left and only
    the newest minute is added to it: the minutes between would be missing, and
    the strikes chosen from it old. Such a frame is asked for again instead.
    """
    now = datetime.now(IST)
    asked = _asked_at(fetched_at)
    closes_at = session_close(exchange, now.date())
    if closes_at is not None:
        # Two minutes on, the last candle is in: nothing after that is missing.
        now = min(now, closes_at + timedelta(minutes=2))
    quiet = LONGEST_QUIET + timedelta(minutes=int(interval.rstrip("m")) - 1)
    quoted = _LIVE_MINUTES.get((symbol, exchange, interval, now.date().isoformat())) or {}
    last = asked
    for when in sorted(quoted):
        if when > last:
            if when - last > quiet:
                return False
            last = when
    return now - last <= quiet


def _pull_live(key, api_key):
    """Fetch one of today's frames now and keep it; None when the broker has none."""
    symbol, exchange, interval, start, end = key
    from services import broker_allowance, minute_collector

    if not broker_allowance.spare(broker_allowance.KEEP_FROM_PAGES, "history"):
        raise vega_basis.PricesRefused([symbol], held_back=True)
    # Stamped before the request waits its turn: it may hold no more than this.
    asked = time.monotonic()
    df = _fetch_history(symbol, exchange, interval, start, end, api_key)
    if interval == "1m" and start == end:
        minute_collector.heal(symbol, exchange, df, _asked_at(asked))
    # None is kept too: a contract with no trade yet is not asked for every refresh.
    _LIVE_HISTORY[key] = (asked, df)
    return None if df is None else df.copy()


def _refresh_live_later(key, api_key):
    """Re-pull a stale frame on the pool, once per key however many ask."""
    with _REFRESHING_LOCK:
        if key in _REFRESHING:
            return
        _REFRESHING.add(key)

    def run():
        try:
            _pull_live(key, api_key)
        except vega_basis.PricesRefused as refused:
            # The frame already held stays, and the next refresh asks again.
            logger.warning(f"Vega analysis: {refused}")
        except Exception:
            logger.exception("Vega analysis: a background history refresh failed")
        finally:
            with _REFRESHING_LOCK:
                _REFRESHING.discard(key)

    try:
        _FETCH_POOL.submit(run)
    except RuntimeError:  # pool shut down at exit
        with _REFRESHING_LOCK:
            _REFRESHING.discard(key)


# This long after a minute began, its candle is final.
FINISHED = timedelta(minutes=2)


def _settled(key, minute):
    """A `_LIVE_HISTORY` entry asked for after `minute`'s candle was final, or None."""
    hit = _LIVE_HISTORY.get(key)
    return hit if hit is not None and _asked_at(hit[0]) >= minute + FINISHED else None


def _with_candles(frame, candles, minutes):
    """The recorded closes, with the broker's candles for `minutes`."""
    if candles is None:
        return frame
    use = candles[candles.index.isin(minutes)]
    return pd.concat([use, frame[~frame.index.isin(use.index)]]).sort_index()


# Below this share of the session's minutes so far a record is not worth filling:
# the broker's candles are used instead. Filling costs the one request those would,
# and the recorded closes are final, while a minute newer than the broker's last
# answer holds a passing quote until it is asked again.
RECORD_COMPLETE_SHARE = 0.5


def _record_frames(requests, interval, start, end):
    """{key: (frame, missing minutes)} for today's legs the OI Flow record holds (fork).

    The recorder already reads every contract of the nearest expiry each
    minute, so today's minutes need not be asked of the broker again, one
    history call per leg per refresh. A record minute stamped t holds the
    state at the end of minute t-1. Only minutes taken from the live feed at
    the minute boundary (source "feed") are that candle's close: the chain
    call's own reading comes a few seconds later and, measured on 1-Dec-2026
    against the broker's candles over 56 contracts, was 1.2% off at the
    median and 12% at the 99th percentile. So a minute from anywhere else
    counts as missing, as one lost to a restart does, and the caller fills it.
    One-minute candles whatever the interval asked for. Only with the live option book on
    (OI_BOOK_ENABLED); a leg with too little recorded goes to the broker.
    """
    from services.live_option_book import enabled

    today = datetime.now(IST).date()
    if not enabled() or start != end or start != today.isoformat() or interval not in STEPS:
        return {}
    from database.oi_flow_db import contracts_minutes

    wanted = {sym: (key, exch) for key, sym, exch in requests if exch in ("NFO", "BFO", "MCX")}
    held = contracts_minutes(list(wanted), today)
    now = datetime.now(IST).replace(second=0, microsecond=0)
    out = {}
    for sym, rows in held.items():
        key, exch = wanted[sym]
        opens = now.replace(hour=9, minute=0 if exch == "MCX" else 15)
        closes_at = session_close(exch, today)
        # The minute just finished may not be recorded yet, so it is not required.
        end_at = (
            now - timedelta(minutes=1)
            if closes_at is None
            else min(now - timedelta(minutes=1), closes_at)
        )
        # The calendar's close has another time zone object, which pandas refuses to mix.
        due = pd.date_range(opens, end_at.astimezone(IST), freq="1min", inclusive="left")
        rows = [r for r in rows if r[1] and r[1] > 0 and r[4] == "feed"]
        if not rows or not len(due):
            continue
        frame = pd.DataFrame(
            {"close": [r[1] for r in rows], "oi": [r[2] or 0 for r in rows]},
            index=pd.DatetimeIndex([IST.localize(r[0]) for r in rows]) - pd.Timedelta(minutes=1),
        )
        frame.index.name = "datetime"
        frame["open"] = frame["high"] = frame["low"] = frame["close"]
        missing = due.difference(frame.index)
        if len(missing) <= (1 - RECORD_COMPLETE_SHARE) * len(due):
            out[key] = (frame, missing)
    return out


def _folded(frame, interval):
    """One-minute closes as candles of `interval`: the last minute of each, from 09:15."""
    if STEPS[interval] == 1:
        return frame
    open_t = frame.index[0].normalize() + pd.Timedelta(hours=9, minutes=15)
    rule = {c: how for c, how in CANDLE_OF.items() if c in frame}
    return (
        frame.resample(f"{STEPS[interval]}min", origin=open_t, label="left", closed="left")
        .agg(rule)
        .dropna(subset=["close"])
    )


def _filled(record, symbol, exchange, start, end, api_key):
    """A recorded frame with its opening minute and its missing ones from the broker's candles."""
    frame, missing = record
    key = (symbol, exchange, "1m", start, end)
    opening = frame.index[0]
    until = missing[-1] if len(missing) else opening
    hit = _LIVE_HISTORY.get(key)
    # A pull from after the last gap has it for good: a finished candle never
    # changes. Newer gaps wait for the next pull, one every LIVE_HISTORY_TTL.
    if not _settled(key, until) and (hit is None or time.monotonic() - hit[0] >= LIVE_HISTORY_TTL):
        try:
            _pull_live(key, api_key)
        except vega_basis.PricesRefused as refused:
            # A few minutes read on at the last price, and the next refresh asks again.
            logger.warning(f"Vega analysis: {refused}")
        hit = _LIVE_HISTORY.get(key)
    if hit is None:
        return frame
    return _with_candles(
        frame, hit[1], missing.union([opening]) if _settled(key, opening) else missing
    )


def _whole(frame, symbol, exchange, start, end, api_key):
    """A recorded frame with nothing missing, or None when it has to wait for its opening candle.

    A recorded close is the feed's price as the minute turned, which can be a second away from
    the candle's. In a quiet minute that is nothing; in the opening one it was 1 to 3 percent of
    a NIFTY option's price (1-Jan-2027), and every vega change of the day is measured from there.
    The candle is asked for once a day per contract: behind the answer while the session runs,
    before it after the close, because that answer is the one kept in the evening.
    """
    key = (symbol, exchange, "1m", start, end)
    opening = frame.index[0]
    hit = _settled(key, opening)
    if hit is not None:
        return _with_candles(frame, hit[1], [opening])
    now = datetime.now(IST)
    closes_at = session_close(exchange, now.date())
    if closes_at is not None and now >= closes_at:
        return None
    if now >= opening + FINISHED:
        _refresh_live_later(key, api_key)
    return frame


def _read_together(requests, day, out):
    """Put the kept candles of a past day into `out`, one database read per exchange."""
    from services.minute_collector import past_day_candles
    from services.options_store_service import day_frames

    when = date_type.fromisoformat(day)
    by_exchange: dict[str, list] = {}
    for key, symbol, exchange in requests:
        hit = _PAST_HISTORY.get((symbol, exchange, "1m", day, day))
        if hit is not None:
            out[key] = hit.copy()
        else:
            by_exchange.setdefault(exchange.upper(), []).append((key, symbol, exchange))
    for exchange, wanted in by_exchange.items():
        # The minute collection's own file of the day comes first, as it does one by one.
        if exchange == "NFO":
            whole = past_day_candles([symbol for _, symbol, _ in wanted], when)
            out.update({key: whole[symbol] for key, symbol, _ in wanted if symbol in whole})
            wanted = [one for one in wanted if one[1] not in whole]
        frames = day_frames([symbol for _, symbol, _ in wanted], exchange, when)
        for key, symbol, asked in wanted:
            if symbol.upper() not in frames:
                continue
            rows = frames[symbol.upper()]
            df = None if rows is None else _convert_timestamp_to_ist(rows)
            if df is not None:
                _PAST_HISTORY[(symbol, asked, "1m", day, day)] = df
            out[key] = None if df is None else df.copy()


def _history_many(requests, interval, start, end, api_key, strict=False, unanswered=None):
    """{key: frame or None} for [(key, symbol, exchange)], fetched side by side.

    With `strict`, prices the broker refused raise vega_basis.PricesRefused
    naming them, instead of reading as contracts that never traded. Without it
    their frames are None, and their symbols are added to the set `unanswered`
    when one is given.
    """
    from_record = _record_frames(requests, interval, start, end)
    out = {}
    for key, symbol, exchange in requests:
        if key in from_record and not len(from_record[key][1]):
            whole = _whole(from_record[key][0], symbol, exchange, start, end, api_key)
            if whole is not None:
                out[key] = whole
    if interval == "1m" and start == end:
        _read_together([r for r in requests if r[0] not in from_record], start, out)
    futures = {
        key: _FETCH_POOL.submit(_filled, from_record[key], sym, exch, start, end, api_key)
        if key in from_record
        else _FETCH_POOL.submit(_history_df, sym, exch, interval, start, end, api_key, True)
        for key, sym, exch in requests
        if key not in out
    }
    refused: list[str] = []
    held_back = False
    for key, fut in futures.items():
        try:
            out[key] = fut.result()
        except vega_basis.PricesRefused as refusal:
            refused.extend(refusal.symbols)
            held_back = held_back or refusal.held_back
            out[key] = None
        except Exception:
            logger.exception("Vega analysis: a price history request failed")
            if strict:
                raise
            refused.extend(sym for k, sym, _ in requests if k == key)
            out[key] = None
    if refused and strict:
        raise vega_basis.PricesRefused(refused, held_back=held_back)
    if unanswered is not None:
        unanswered.update(refused)
    return {k: _folded(df, interval) if k in from_record else df for k, df in out.items()}


def _live_quotes(symbols, api_key):
    """{(symbol, exchange): ltp} from the live option book, or multi-symbol quotes; empty on any failure."""
    from services.live_option_book import enabled, get_book

    if enabled():
        got = get_book().quotes([f"{e}:{s}" for s, e in symbols], caller="vega_analysis")
        return {(s, e): q["ltp"] for s, e in symbols if (q := got.get(f"{e}:{s}")) and q.get("ltp")}
    out = {}
    for i in range(0, len(symbols), 50):
        chunk = [{"symbol": s, "exchange": e} for s, e in symbols[i : i + 50]]
        broker_call_stats.note("vega_analysis", "multiquote", len(chunk))
        try:
            ok, resp, _ = get_multiquotes(chunk, api_key=api_key)
        except Exception:
            logger.exception("Vega analysis: live quotes failed")
            return out
        if not ok:
            return out
        for r in resp.get("results", []):
            ltp = (r.get("data") or {}).get("ltp")
            if ltp:
                out[(r.get("symbol"), r.get("exchange"))] = float(ltp)
    return out


def with_live_minute(frames, interval, day, exchange, api_key):
    """Today's frames, {(symbol, exchange): candles}, with the minute in progress added.

    Quotes taken on earlier refreshes stay, so a frame the broker answered
    minutes ago keeps up with one collected just now. A real candle wins over a
    quote taken for the same minute, and the feed's price at the end of a minute
    wins over both: a candle read before its minute ended is not final. The
    opening minute is the finished candle's, as the options' is. Outside the
    session the frames come back as they are.
    """
    now = datetime.now(IST)
    closes_at = session_close(exchange, day)
    open_t = now.replace(hour=9, minute=15, second=0, microsecond=0)
    if day != now.date() or now < open_t or (closes_at is not None and now >= closes_at):
        return frames
    step = {"1m": 1, "3m": 3, "5m": 5, "15m": 15}[interval]
    bucket = open_t + pd.Timedelta(minutes=((now - open_t).seconds // 60 // step) * step)
    quoted = _live_quotes(list(frames), api_key)
    out = {}
    for (symbol, exch), df in frames.items():
        key = (symbol, exch, interval, day.isoformat())
        seen = dict(_LIVE_MINUTES.get(key) or {})
        price = quoted.get((symbol, exch))
        if price is not None:
            seen[bucket] = price
            _LIVE_MINUTES[key] = seen
        extra = {t: p for t, p in seen.items() if df is None or t not in df.index}
        if extra:
            add = pd.DataFrame({"close": list(extra.values())}, index=pd.DatetimeIndex(list(extra)))
            df = add if df is None else pd.concat([df, add]).sort_index()
        out[(symbol, exch)] = _with_finished_closes(df, symbol, exch, step, bucket)
    return out


def _with_finished_closes(df, symbol, exchange, step, current):
    """An index's or its future's candles before `current`, each at the feed's price at its end."""
    from services.live_option_book import enabled, get_book

    closes = get_book().minute_closes(f"{exchange}:{symbol}", current.date()) if enabled() else {}
    if df is None or not closes:
        return df
    to_last = pd.Timedelta(minutes=step - 1)
    final = {
        at: closes[last]
        for at in df.index
        if at < current and (last := (at + to_last).tz_localize(None).to_pydatetime()) in closes
    }
    day = current.date().isoformat()
    hit = _settled((symbol, exchange, "1m", day, day), df.index[0]) if step == 1 else None
    if hit is not None and hit[1] is not None:
        final[df.index[0]] = hit[1]["close"].iloc[0]
    if final:
        df = df.copy()
        df.loc[list(final), "close"] = list(final.values())
    return df


def _fetch_history(symbol, exchange, interval, start, end, api_key):
    # Past days from the local options store when it has them (and kept there
    # when it does not); today, and anything the store does not serve, from the broker.
    from services.options_store_service import stored_history

    stored = stored_history(symbol, exchange, interval, start, end, api_key=api_key)
    if stored is not None:
        ok, resp, _ = stored
        if not ok:
            if vega_basis.never_listed(symbol, exchange):
                return None
            raise vega_basis.PricesRefused([symbol])
        df = pd.DataFrame(resp.get("data", []))
        return None if df.empty else _convert_timestamp_to_ist(df)
    broker_call_stats.note("vega_analysis", "history")
    strict = None
    if interval == "1m" and start == end:
        strict = strict_history.one_day(symbol, exchange, date_type.fromisoformat(start))
    ok, resp, _ = strict or get_history(
        symbol=symbol,
        exchange=exchange,
        interval=interval,
        start_date=start,
        end_date=end,
        api_key=api_key,
    )
    if not ok:
        if vega_basis.never_listed(symbol, exchange):
            return None
        raise vega_basis.PricesRefused([symbol])
    df = pd.DataFrame(resp.get("data", []))
    if df.empty:
        return None
    return _convert_timestamp_to_ist(df)


def _may_answer_later(symbols: set[str], exchange: str, expiry: str) -> list[str]:
    """Those of the refused contracts worth asking for again.

    Once an expiry has passed and its contracts have left the contract list, the
    broker refuses them for good: the day is as whole as it will ever be.
    """
    from database.token_db import get_token

    over = datetime.strptime(expiry, vega_basis.EXPIRY_FORMAT).date() < datetime.now(IST).date()
    return sorted(s for s in symbols if not over or get_token(s, exchange))


def _one_day(df, day):
    if df is None:
        return None
    sel = df[df.index.date == day]
    return sel if not sel.empty else None


# Finished past days, kept on disk so a restart or deploy does not recompute
# them (each is up to 34 histories and a full vega solve). One small gzipped
# JSON per request; the oldest are dropped past RESULTS_MAX.
RESULTS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "db", "vega_results"
)
RESULTS_MAX = 2000


def _result_path(params: dict) -> str:
    key = json.dumps(params, sort_keys=True, default=str)
    return os.path.join(RESULTS_DIR, hashlib.sha256(key.encode()).hexdigest()[:32] + ".json.gz")


def _load_result(path: str):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except Exception:
        logger.exception("Vega analysis: a kept result could not be read")
        return None


def _keep_result(path: str, body: dict) -> None:
    try:
        os.makedirs(RESULTS_DIR, exist_ok=True)
        tmp = f"{path}.tmp"
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(body, fh)
        os.replace(tmp, path)
        names = [n for n in os.listdir(RESULTS_DIR) if n.endswith(".json.gz")]
        if len(names) > RESULTS_MAX:
            names.sort(key=lambda n: os.path.getmtime(os.path.join(RESULTS_DIR, n)))
            for n in names[: len(names) - RESULTS_MAX]:
                os.remove(os.path.join(RESULTS_DIR, n))
    except Exception:
        logger.exception("Vega analysis: a result could not be kept")


def get_vega_analysis(
    underlying,
    exchange,
    expiry_date,
    interval,
    api_key,
    date=None,
    window=2,
    strike_mode="auto",
    price_on="spot",
    method="impact",
):
    """Vega Analysis for one session; a finished past day is computed once and kept.

    With VEGA_SOURCE=stockmojo_first the StockMojo reading of an NFO or BFO
    underlying is StockMojo's own data (services/stockmojo_service.py); when
    StockMojo cannot answer, the answer is a 503 whose message says why, never
    this service's own calculation. Other exchanges, and VEGA_SOURCE=own, use
    this service's calculation. See _build_vega_analysis for the arguments
    and the answer.
    """
    args = {
        "underlying": underlying,
        "exchange": exchange,
        "expiry_date": expiry_date,
        "interval": interval,
        "date": date,
        "window": window,
        "strike_mode": strike_mode,
        "price_on": price_on,
        "method": method,
    }
    past = False
    if date:
        try:
            past = datetime.strptime(str(date), "%Y-%m-%d").date() < datetime.now(IST).date()
        except ValueError:
            past = False
    if (
        str(method).lower() == "stockmojo"
        and stockmojo_service.vega_source() == "stockmojo_first"
        and str(exchange).upper() not in STOCKMOJO_UNCOVERED
    ):
        answer, why = _stockmojo_vega(args, past)
        if answer is not None:
            return True, answer, 200
        return False, {"status": "error", "message": why}, 503
    if not date and str(exchange).upper() in _NSE_BSE:
        days = fno_calendar.last_days(datetime.now(IST))
        if days:
            return _last_session(args, days, api_key)
    own_key = args
    if str(method).lower() == "stockmojo":
        own_key = {**args, "rules": STOCKMOJO_RULES}
    if str(expiry_date or "").strip().upper() in AUTOMATIC:
        # Results kept before the expiry came from the day's own list can hold another week's.
        own_key = {**own_key, "expiry_from": "the day's list"}
    path = _result_path(own_key) if past else None
    if path:
        kept = _load_result(path)
        if kept is not None:
            return True, _with_source(kept), 200
    ok, body, status = _build_vega_analysis(api_key=api_key, **args)
    # A contract the broker did not answer for is not one that never traded: kept,
    # the day would be drawn without it for good.
    if path and ok and status == 200 and not (body.get("data") or {}).get("refused_legs"):
        _keep_result(path, body)
    if ok and status == 200:
        body = _with_source(body)
    return ok, body, status


def _last_session(args, days, api_key):
    """The newest of `days` the broker has prices for, naming the one that is missing."""
    name, last = args["underlying"], days[0]
    refused = None
    if not fno_calendar.known_missing(name, last):
        answer = get_vega_analysis(**{**args, "date": last.isoformat()}, api_key=api_key)
        if answer[2] != 503:
            return answer
        refused = answer
    older = get_vega_analysis(**{**args, "date": days[1].isoformat()}, api_key=api_key)
    if not older[0]:
        return refused or older
    fno_calendar.note_missing(name, last)
    older[1]["data"]["missing_day"] = last.isoformat()
    return older


def _with_source(body: dict) -> dict:
    """Mark an answer as OpenAlgo's own calculation."""
    data = body.get("data")
    if isinstance(data, dict):
        data["source"] = "own"
    return body


# Where a live chart outside the session shows the last one.
_NSE_BSE = frozenset({"NFO", "BFO", "NSE", "BSE", "NSE_INDEX", "BSE_INDEX"})
# StockMojo carries no commodity or currency options.
STOCKMOJO_UNCOVERED = ("MCX", "CDS", "BCD")


def _stockmojo_vega(args: dict, past: bool) -> tuple[dict | None, str]:
    """StockMojo's lines in this service's answer, or (None, why not) for the trader.

    A finished past day is kept on disk apart from OpenAlgo's own result for
    the same day, so it can be served again without asking StockMojo.
    """
    if args["interval"] not in ALLOWED_INTERVALS:
        return None, f"Choose a timeframe of {', '.join(ALLOWED_INTERVALS)}."
    try:
        day = datetime.strptime(str(args["date"]), "%Y-%m-%d").date() if args["date"] else None
        expiry = (
            datetime.strptime(args["expiry_date"].strip().upper(), "%d%b%y").date()
            if (args.get("expiry_date") or "").strip()
            else None
        )
    except ValueError:
        return None, "Choose a valid date and expiry."
    path = _result_path({**args, "source": "stockmojo"}) if past else None
    if path:
        kept = _load_result(path)
        if kept is not None:
            return kept, ""
    try:
        lines = stockmojo_service.fetch_vega_day(
            args["underlying"],
            expiry,
            day,
            datetime.now(IST).date(),
            "fixed" if str(args.get("strike_mode")).lower() == "fixed" else "auto",
        )
        data = stockmojo_service.to_vega_data(lines, args["underlying"], args["interval"])
    except stockmojo_service.StockMojoUnavailable as unavailable:
        logger.info(f"stockmojo: no lines for {args['underlying']}: {unavailable}")
        return None, str(unavailable)
    except Exception:
        logger.exception("stockmojo: vega lines could not be used")
        return None, "StockMojo's answer could not be read. The details are in the error log."
    body = {"status": "success", "data": data}
    if path:
        _keep_result(path, body)
    return body, ""


def _build_vega_analysis(
    underlying,
    exchange,
    expiry_date,
    interval,
    api_key,
    date=None,
    window=2,
    strike_mode="auto",
    price_on="spot",
    method="impact",
):
    """Vega Analysis for one session.

    Args:
        underlying: e.g. "NIFTY".
        exchange: the option exchange or the index exchange (NFO, BFO, NSE_INDEX ...).
        expiry_date: DDMMMYY, e.g. "01DEC26".
        interval: one of ALLOWED_INTERVALS.
        api_key: OpenAlgo API key.
        date: "YYYY-MM-DD" for a past session; None for the latest session.
        window: strikes either side of ATM, 0..MAX_WINDOW.
        strike_mode: "auto" (latest-candle ATM) or "fixed" (first-candle ATM).
        price_on: what IV is solved against: "spot" (spot carried to expiry at the
            exchange rate), "future" (front-month future) or "synthetic"
            (ATM strike + ATM call - ATM put, which makes call and put IV equal).
        method: "impact" (vega x IV change and vega level over ATM +- window) or
            "stockmojo" (total vega of ATM and the 15 strikes above for calls and
            below for puts, minus the open, priced at rate 0 on the future of the
            same expiry, or a weekly's synthetic one; the rules are in
            services/vega_basis.py; window and price_on are not used).

    Returns:
        (success, response_dict, status_code)
    """
    try:
        import opengreeks.black76  # noqa: F401
    except ImportError:
        return (
            False,
            {
                "status": "error",
                "message": "The opengreeks library is missing. Run uv sync, then restart OpenAlgo.",
            },
            500,
        )

    try:
        if interval not in ALLOWED_INTERVALS:
            return (
                False,
                {
                    "status": "error",
                    "message": f"Choose a timeframe of {', '.join(ALLOWED_INTERVALS)}.",
                },
                400,
            )
        try:
            window = max(0, min(MAX_WINDOW, int(window)))
        except (TypeError, ValueError):
            window = 2
        strike_mode = "fixed" if str(strike_mode).lower() == "fixed" else "auto"
        price_on = str(price_on).lower()
        if price_on not in ("spot", "future", "synthetic"):
            price_on = "spot"
        method = "stockmojo" if str(method).lower() == "stockmojo" else "impact"

        base = underlying.upper()
        asked_interval = interval
        if method == "stockmojo":
            # The lines are changes since the first minute, so a longer candle is
            # its last minute's value: a 5m chart starts from the same base as a 1m one.
            interval = "1m"
        expiry = (expiry_date or "").strip().upper()
        quote_exchange = _get_quote_exchange(base, exchange)
        options_exchange = get_option_exchange(quote_exchange)
        if quote_exchange == "NSE":
            quote_exchange = fno_calendar.quote_exchange(base)
        from services.options_store_service import note_underlying

        note_underlying(base, quote_exchange)

        # The session: a chosen date, or the latest one with data.
        if date:
            try:
                day = datetime.strptime(date, "%Y-%m-%d").date()
            except ValueError:
                return False, {"status": "error", "message": "Pick the date as YYYY-MM-DD."}, 400
            if options_exchange in ("NFO", "BFO"):
                try:
                    fno_calendar.require_session(day, datetime.now(IST))
                except fno_calendar.NotListed as closed:
                    return False, {"status": "error", "message": str(closed)}, 404
            start = end = day.strftime("%Y-%m-%d")
        else:
            day = None
            start, end = _resolve_trading_window(1, IST)

        # Spot (for ATM) and the front-month future (to price on).
        fut = find_near_month_futures(base, options_exchange)
        fut_symbol = fut["symbol"] if fut else None
        if quote_exchange.upper() in NO_SPOT_EXCHANGES:
            spot_symbol, spot_exchange = fut_symbol, options_exchange
        else:
            spot_symbol, spot_exchange = base, quote_exchange
        if not spot_symbol:
            return (
                False,
                {"status": "error", "message": f"No unexpired future found for {base}."},
                404,
            )

        steps = StepTimes()
        df_spot = _history_df(spot_symbol, spot_exchange, interval, start, end, api_key, True)
        steps.done("spot")
        if df_spot is None:
            return (
                False,
                {
                    "status": "error",
                    "message": f"No price history for {base} on that day. Check the broker is logged in.",
                },
                404,
            )
        if day is None:
            day = df_spot.index[-1].date()
        df_spot = _one_day(df_spot, day)
        if df_spot is None:
            return (
                False,
                {
                    "status": "error",
                    "message": f"No {base} candles on {day}. It may have been a holiday.",
                },
                404,
            )
        day_str = day.strftime("%Y-%m-%d")

        # A blank expiry is the nearest one open on the session: a weekly for
        # NIFTY and SENSEX, the monthly for BANKNIFTY, whatever day each
        # exchange uses.
        if expiry in AUTOMATIC:
            expiry = automatic_expiry(base, options_exchange, day, datetime.now(IST).date())
            if not expiry:
                return (
                    False,
                    {
                        "status": "error",
                        "message": f"No {base} expiry on or after {day_str} is listed. Its contracts have expired.",
                    },
                    404,
                )

        available = get_available_strikes(base, expiry, "CE", options_exchange)
        if not available:
            expires = datetime.strptime(expiry, vega_basis.EXPIRY_FORMAT).date()
            available = fno_calendar.strikes(base, expires, day)
        if available and method == "stockmojo":
            available = listed_strikes.on_day(
                available,
                base,
                options_exchange,
                datetime.strptime(expiry, vega_basis.EXPIRY_FORMAT).date(),
                day,
                datetime.now(IST).date(),
            )
        if not available:
            return (
                False,
                {
                    "status": "error",
                    "message": f"No strikes listed for {base} {expiry}. The expiry may have passed.",
                },
                404,
            )

        now = datetime.now(IST)
        df_fut = None
        if method == "stockmojo":
            fut_symbol = vega_basis.same_expiry_future(base, options_exchange, expiry, now.date())
            if fut_symbol:
                df_fut = _one_day(
                    _history_df(
                        fut_symbol, options_exchange, interval, day_str, day_str, api_key, True
                    ),
                    day,
                )
            ref_price = vega_basis.atm_price(
                df_spot["close"],
                None if df_fut is None else df_fut["close"],
                vega_basis.is_index(quote_exchange),
                strike_mode,
            )
        else:
            ref_price = float(
                df_spot["close"].iloc[-1] if strike_mode == "auto" else df_spot["open"].iloc[0]
            )
        atm = find_atm_strike_from_actual(ref_price, available)
        # The latest candle's ATM: the strike pair the synthetic future comes from.
        latest_atm = find_atm_strike_from_actual(float(df_spot["close"].iloc[-1]), available)
        if method == "stockmojo":
            call_k, put_k = otm_strikes(available, atm, STOCKMOJO_OTM_STRIKES)
            needed = {(k, "CE") for k in call_k} | {(k, "PE") for k in put_k}
            needed |= {(latest_atm, "CE"), (latest_atm, "PE")}
            strikes = sorted(set(call_k) | set(put_k))
        else:
            strikes = window_strikes(available, atm, window)
            needed = {(k, side) for k in strikes for side in ("CE", "PE")}
            call_k = put_k = strikes

        steps.done("future and strikes")
        # Every leg (and the future, when it is used) in one parallel batch.
        want_future = bool(fut_symbol) and method != "stockmojo"
        requests = [
            ((k, side), construct_option_symbol(base, expiry, k, side), options_exchange)
            for k, side in sorted(needed)
        ]
        if want_future:
            requests.append((("FUT", ""), fut_symbol, options_exchange))
        unanswered: set[str] = set()
        fetched = _history_many(
            requests, interval, day_str, day_str, api_key, method == "stockmojo", unanswered
        )
        steps.done("options")
        if want_future:
            df_fut = _one_day(fetched.get(("FUT", "")), day)
        legs_df = {
            key: (sym, _one_day(fetched.get(key), day))
            for key, sym, _ in requests
            if key != ("FUT", "")
        }

        # Live: the minute in progress comes from one multi-symbol quote, so the
        # chart moves every refresh without pulling every history again.
        frames = {(sym, options_exchange): d for sym, d in legs_df.values()}
        frames[(spot_symbol, spot_exchange)] = df_spot
        if df_fut is not None:
            frames[(fut_symbol, options_exchange)] = df_fut
        frames = with_live_minute(frames, interval, day, options_exchange, api_key)
        steps.done("live quotes")
        df_spot = frames[(spot_symbol, spot_exchange)]
        if df_fut is not None:
            df_fut = frames[(fut_symbol, options_exchange)]
        legs_df = {key: (sym, frames[(sym, options_exchange)]) for key, (sym, _) in legs_df.items()}
        if all(d is None for _, d in legs_df.values()):
            return (
                False,
                {
                    "status": "error",
                    "message": f"No option prices for {base} {expiry} on {day_str}. Expired contracts are not served by the broker.",
                },
                404,
            )

        _, expiry_dt, _, _ = parse_option_symbol(next(iter(legs_df.values()))[0], options_exchange)
        rate = DEFAULT_INTEREST_RATES.get(options_exchange, 0) / 100.0

        times = list(df_spot.index)
        if method == "stockmojo":
            # The option session runs past the cash close, where an index has no candle.
            traded = [d.index for d in (df_fut, *(d for _, d in legs_df.values())) if d is not None]
            times = sorted(set(times).union(*traded))
            opening = times[0]
            unpriced = vega_basis.untraded_at_open(dict(legs_df.values()), opening)
            before = vega_basis.previous_closes(
                unpriced, options_exchange, day, now.date(), api_key
            )
            legs_df = {
                key: (sym, vega_basis.with_opening(d, opening, before.get(sym)))
                for key, (sym, d) in legs_df.items()
            }

        at_times = pd.DatetimeIndex(times)

        def aligned(df):
            if df is None:
                return [None] * len(times)
            closes = df["close"].reindex(at_times).to_numpy(dtype=float).tolist()
            return [None if x != x else x for x in closes]  # NaN is the one value unlike itself

        fut_px = aligned(df_fut)
        spot_px = aligned(df_spot)
        legs = {key: aligned(d) for key, (_, d) in legs_df.items()}

        # The synthetic future, carried forward. The StockMojo method takes the pair
        # nearest the latest spot in both strike modes; the impact method the window's.
        pair = latest_atm if method == "stockmojo" else atm
        ce_atm, pe_atm = legs.get((pair, "CE")), legs.get((pair, "PE"))
        synth, last_c, last_p = [], None, None
        for i in range(len(times)):
            last_c = ce_atm[i] if ce_atm and ce_atm[i] is not None else last_c
            last_p = pe_atm[i] if pe_atm and pe_atm[i] is not None else last_p
            synth.append(
                round(pair + last_c - last_p, 2)
                if last_c is not None and last_p is not None
                else None
            )

        def carried(xs):
            out, last = [], None
            for x in xs:
                last = x if x is not None else last
                out.append(last)
            return out

        if method == "stockmojo":
            rate = 0.0
            price_on = "future" if df_fut is not None else "synthetic"
            forward = carried(fut_px if df_fut is not None else synth)
        elif price_on == "future" and df_fut is not None:
            forward = carried(fut_px)
        elif price_on == "synthetic":
            forward = carried(synth)
        else:
            # Spot carried to expiry: the weekly options' own forward, without the
            # month of carry a front-month future holds over a weekly expiry.
            price_on = "spot"
            forward = []
            for ts, s in zip(times, carried(spot_px), strict=True):
                yrs, _ = calculate_time_to_expiry_at(ts.replace(tzinfo=None), expiry_dt)
                forward.append(s * math.exp(rate * yrs) if s else None)
        if method == "stockmojo":
            series = compute_total_vega_lines(times, forward, legs, call_k, put_k, expiry_dt, rate)
            series["ce_impact"], series["pe_impact"] = series["ce_change"], series["pe_change"]
        else:
            series = compute_vega_series(times, forward, legs, strikes, expiry_dt, rate)

        steps.done("sums")
        if took := steps.slow(SLOW_S):
            logger.info(f"Vega analysis: {base} {day_str} took {took}")

        averages = {side: series[f"{side}_level"] for side in ("ce", "pe")}
        if asked_interval != interval:
            picks = stockmojo_service.candle_picks(times, int(asked_interval.rstrip("m")))
            at = [value for _, value in picks]
            times = [times[label] for label, _ in picks]
            spot_px, fut_px, synth, forward = (
                [xs[i] for i in at] for xs in (spot_px, fut_px, synth, forward)
            )
            series = {k: v if k == "strikes" else [v[i] for i in at] for k, v in series.items()}
            interval = asked_interval

        def avg(xs):
            vals = [x for x in xs if x is not None]
            return round(sum(vals) / len(vals), 2) if vals else None

        return (
            True,
            {
                "status": "success",
                "data": {
                    "underlying": base,
                    "date": day_str,
                    "expiry": expiry,
                    "interval": interval,
                    "atm": atm,
                    "strike_mode": strike_mode,
                    "method": method,
                    "window": STOCKMOJO_OTM_STRIKES if method == "stockmojo" else window,
                    "call_strikes": call_k,
                    "put_strikes": put_k,
                    "strikes": strikes,
                    "future_symbol": fut_symbol if df_fut is not None else None,
                    "priced_on": price_on,
                    "price_label": "Future" if price_on == "future" else "Synth Future",
                    "rate": rate,
                    "time": [int(t.timestamp()) for t in times],
                    "spot": spot_px,
                    "future": fut_px,
                    # The price line the page draws: what the vegas were solved against.
                    "synthetic_future": forward if method == "stockmojo" else synth,
                    "ce_impact": series["ce_impact"],
                    "pe_impact": series["pe_impact"],
                    "ce_change": series.get("ce_change"),
                    "pe_change": series.get("pe_change"),
                    "ce_level": series["ce_level"],
                    "pe_level": series["pe_level"],
                    "avg_ce_vega": avg(averages["ce"]),
                    "avg_pe_vega": avg(averages["pe"]),
                    "strike_table": series["strikes"],
                    "missing_legs": [sym for (sym, d) in legs_df.values() if d is None],
                    "refused_legs": _may_answer_later(unanswered, options_exchange, expiry),
                },
            },
            200,
        )
    except (vega_basis.PricesRefused, listed_strikes.ListUnknown) as refused:
        logger.warning(f"Vega analysis: {refused}")
        return False, {"status": "error", "message": str(refused)}, 503
    except Exception:
        logger.exception("Error building vega analysis")
        return (
            False,
            {
                "status": "error",
                "message": "Vega analysis could not be built. The details are in the error log.",
            },
            500,
        )
