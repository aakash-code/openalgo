"""The candles of an index's synthetic future, each day from its own options (fork).

A synthetic future is call - put + strike. One contract is a poor history of it: on
15-Dec-2026 the NIFTY 25300 pair of 5-Jan-2027 had a side without a trade in 67 of 77
five-minute candles, and a price hours old put the value up to 113 points off. So each
day is drawn from what was traded that day: the nearest expiry, at the strike nearest
the index's first price. Changing strikes makes no jump, because put-call parity gives
every strike of an expiry the same value.

A minute counts only when both options traded in it, so a quiet market leaves a gap
and never a price made of an old one. Each minute is exact at its open and its close.
The highest and lowest of those make a candle's wicks, because the two options do not
make their own highs and lows at the same moment.

Past days come from the candles OpenAlgo keeps (`options_store_service`), expired weeks
included. Where a day is not kept, the broker is asked for the last week only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from database.market_calendar_db import get_special_session
from services import listed_strikes
from services.history_service import get_history
from services.options_store_service import IST, today_ist
from services.quotes_service import get_quotes
from services.vega_analysis_service import automatic_expiry
from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache
from utils.trading_calendar import is_trading_day, special_sessions

logger = get_logger(__name__)

IST_OFFSET = 19800
DAY_SECONDS = 86400
OPENS = 9 * 3600 + 15 * 60  # 09:15, in seconds of the day
COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]
# Days back the broker is asked for when OpenAlgo did not keep them.
ASKED_DAYS = 7
# Strikes tried on a kept day. The pair traded in the most minutes is drawn.
CANDIDATES = 3
# A kept strike further than this many steps from the index is not at the money.
FURTHEST_STEPS = 5
# A chart of weeks or months asks for 2000 days of daily candles at once.
MOST_DAYS = 2100

# A finished day's minutes never change. One day is about 20 KB.
_finished: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=12 * 3600)
# A day that is not kept is looked for again after ten minutes: the evening save adds it.
_not_held: LockedTTLCache = LockedTTLCache(maxsize=4096, ttl=600)
# The index's first price of a session, which chooses that day's strike.
_first_prices: LockedTTLCache = LockedTTLCache(maxsize=32, ttl=12 * 3600)
_building = KeyedLocks(name="synthetic-future-candles")


class NotAvailable(LookupError):
    """The candles cannot be worked out now; the message is for the trader."""


@dataclass(frozen=True)
class Index:
    """An index whose options trade enough for a synthetic future."""

    name: str
    quoted: str
    options: str
    # Distance between the strikes used: the round ones, where the trading is.
    step: int
    # The most days from the day after one expiry to the next expiry.
    longest: int


@dataclass(frozen=True)
class Contracts:
    """The call and put a synthetic future is made of."""

    index: Index
    expiry: date
    strike: int

    def symbol(self, side: str) -> str:
        return f"{self.index.name}{self.expiry:%d%b%y}{self.strike}{side}".upper()


# FINNIFTY and BANKEX are left out: on 1-Jan-2027 no FINNIFTY strike had its call and put
# trade together in more than 71 of the day's 385 minutes, and no BANKEX strike in any.
INDICES = {
    one.name: one
    for one in (
        Index("NIFTY", "NSE_INDEX", "NFO", 50, 7),
        Index("BANKNIFTY", "NSE_INDEX", "NFO", 500, 37),
        Index("MIDCPNIFTY", "NSE_INDEX", "NFO", 100, 37),
        Index("SENSEX", "BSE_INDEX", "BFO", 100, 7),
    )
}


def candles(name: str, interval: str, first: date, last: date, api_key: str) -> dict[str, Any]:
    """Candles of an index's synthetic future, and the contracts it is made of now.

    The contracts are None when `last` is before today: a page of history asks no broker.

    Args:
        name: One of `INDICES`.
        interval: Minutes or hours ("1m", "15m", "1h"), or "D".
        first: First day asked for.
        last: Last day asked for.
        api_key: The trader's OpenAlgo key, for what the broker has to answer.

    Raises:
        ValueError: The index, the interval or the dates cannot be served.
        NotAvailable: The broker did not answer, or no options are listed.
    """
    index = INDICES.get(name)
    if index is None:
        raise ValueError(f"Choose one of {', '.join(INDICES)}.")
    seconds = _interval_seconds(interval)
    if not 0 <= (last - first).days <= MOST_DAYS:
        raise ValueError("Choose a shorter range of days.")
    today = today_ist()
    days = [first + timedelta(days=n) for n in range((min(last, today) - first).days + 1)]
    now = None
    with _building.hold(name):
        past = _past_days(index, [d for d in days if d < today and is_trading_day(d)], api_key)
        parts = [past[d] for d in sorted(past)]
        if last >= today:
            live, now = _now(index, today, api_key)
            parts.append(live)
    parts = [one for one in parts if len(one)]
    minutes = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLUMNS)
    drawn = _resampled(minutes, seconds, index.options)
    return {"data": drawn.to_dict("records"), "contracts": now}


def _interval_seconds(interval: str) -> int:
    if interval == "D":
        return DAY_SECONDS
    parsed = re.fullmatch(r"([1-9]\d{0,2})([mh])", interval)
    seconds = int(parsed[1]) * (60 if parsed[2] == "m" else 3600) if parsed else 0
    if not 0 < seconds < DAY_SECONDS:
        raise ValueError("Choose a timeframe from 1 minute to 1 day.")
    return seconds


def _opening(exchange: str, day: date) -> int:
    """When a day's candles begin: 09:15, or a special session's own start.

    The Muhurat session of 8-Nov-2026 opened at 14:20. Counted from 09:15 its first
    15-minute candle is 14:15, before the session, and the chart then refuses every
    timeframe it builds from those candles.
    """
    special = get_special_session(day, exchange) if day in special_sessions(day.year) else None
    return int(special["start_ms"]) // 1000 if special else _epoch(day) + OPENS


def _resampled(minutes: pd.DataFrame, seconds: int, exchange: str) -> pd.DataFrame:
    """Candles of `seconds` from each day's opening; a day is stamped as history stamps it."""
    if minutes.empty:
        return minutes
    stamp = minutes["timestamp"]
    day = (stamp + IST_OFFSET) // DAY_SECONDS * DAY_SECONDS
    if seconds == DAY_SECONDS:
        starts = day
    else:
        first = date(1970, 1, 1)
        opened = day.map(
            {d: _opening(exchange, first + timedelta(seconds=int(d))) for d in day.unique()}
        )
        starts = opened + (stamp - opened) // seconds * seconds
    return (
        minutes.groupby(starts.rename("start"))
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .rename_axis("timestamp")
        .reset_index()
    )


def _combined(strike: int, call: pd.DataFrame, put: pd.DataFrame) -> pd.DataFrame:
    """The synthetic future in every minute both options traded."""
    sides = [one[one["volume"] > 0].set_index("timestamp") for one in (call, put)]
    both = sides[0].join(sides[1], how="inner", lsuffix="_call", rsuffix="_put").sort_index()
    opened = (both["open_call"] - both["open_put"] + strike).round(2)
    closed = (both["close_call"] - both["close_put"] + strike).round(2)
    return pd.DataFrame(
        {
            "timestamp": both.index.astype("int64"),
            "open": opened.to_numpy(),
            "high": np.maximum(opened, closed).to_numpy(),
            "low": np.minimum(opened, closed).to_numpy(),
            "close": closed.to_numpy(),
            "volume": (both["volume_call"] + both["volume_put"]).astype("int64").to_numpy(),
        }
    )


# --------------------------------------------------------------- finished days


def _past_days(index: Index, days: Iterable[date], api_key: str) -> dict[date, pd.DataFrame]:
    """The minutes of every finished day that can be had; the others are left out."""
    found: dict[date, pd.DataFrame] = {}
    wanted = []
    for day in days:
        known = _finished.get((index.name, day))
        if known is not None:
            found[day] = known
        elif (index.name, day) not in _not_held:
            wanted.append(day)
    if not wanted:
        return found
    new = _kept(index, wanted)
    recent = today_ist() - timedelta(days=ASKED_DAYS)
    for day in wanted:
        if day not in new and day >= recent:
            asked = _asked_past(index, day, api_key)
            if asked is not None:
                new[day] = asked
    for day in wanted:
        if day in new:
            _finished[(index.name, day)] = new[day]
        else:
            _not_held[(index.name, day)] = True
    return found | new


def _kept(index: Index, days: list[date]) -> dict[date, pd.DataFrame]:
    """The days whose index and option candles OpenAlgo holds, read together."""
    from database.historify_db import get_connection

    span = [_epoch(days[0]), _epoch(days[-1]) + DAY_SECONDS - 1]
    with get_connection() as conn:
        names = conn.execute(
            "SELECT symbol FROM data_catalog "
            "WHERE exchange = ? AND interval = '1m' AND starts_with(symbol, ?)",
            [index.options, index.name],
        ).fetchall()
        first_prices = dict(
            conn.execute(
                "SELECT (timestamp + 19800) // 86400, arg_min(open, timestamp) FROM market_data "
                "WHERE symbol = ? AND exchange = ? AND interval = '1m' "
                "AND timestamp BETWEEN ? AND ? GROUP BY 1",
                [index.name, index.quoted, *span],
            ).fetchall()
        )
        plan = _plan(index, days, _held_strikes(index, (n for (n,) in names)), first_prices)
        symbols = {c.symbol(side) for some in plan.values() for c in some for side in ("CE", "PE")}
        if not symbols:
            return {}
        rows = conn.execute(
            "SELECT symbol, timestamp, open, close, volume FROM market_data "
            "WHERE exchange = ? AND interval = '1m' AND timestamp BETWEEN ? AND ? "
            "AND symbol IN (SELECT unnest(?))",
            [index.options, *span, sorted(symbols)],
        ).fetchdf()
    day_of_row = (rows["timestamp"] + IST_OFFSET) // DAY_SECONDS
    by_contract = dict(iter(rows.groupby(["symbol", day_of_row])))
    found = {}
    for day, some in plan.items():
        drawn = []
        for contracts in some:
            sides = [by_contract.get((contracts.symbol(s), _day_number(day))) for s in ("CE", "PE")]
            if sides[0] is not None and sides[1] is not None:
                drawn.append(_combined(contracts.strike, sides[0], sides[1]))
        best = max(drawn, key=len, default=None)
        if best is not None and len(best):
            found[day] = best
    return found


def _held_strikes(index: Index, symbols: Iterable[str]) -> dict[date, set[int]]:
    """{expiry: strikes} of the contracts held with both their call and their put."""
    shape = re.compile(rf"{index.name}(\d\d[A-Z]{{3}}\d\d)(\d+)(CE|PE)")
    sides: dict[tuple[date, int], set[str]] = {}
    for symbol in symbols:
        if parsed := shape.fullmatch(symbol):
            expiry = datetime.strptime(parsed[1], "%d%b%y").date()
            sides.setdefault((expiry, int(parsed[2])), set()).add(parsed[3])
    held: dict[date, set[int]] = {}
    for (expiry, strike), which in sides.items():
        strikes = held.setdefault(expiry, set())
        if len(which) == 2 and strike % index.step == 0:
            strikes.add(strike)
    return held


def _plan(
    index: Index, days: list[date], held: dict[date, set[int]], first_prices: dict[int, float]
) -> dict[date, list[Contracts]]:
    """The contracts to draw each day from, nearest the money first.

    A later expiry never stands in for one that is not held: its value is a different one.
    """
    plan = {}
    for day in days:
        price = first_prices.get(_day_number(day))
        expiry = min((e for e in held if e >= day), default=None)
        if price is None or expiry is None or (expiry - day).days > index.longest:
            continue
        near = sorted(held[expiry], key=lambda k: abs(k - price))[:CANDIDATES]
        chosen = [k for k in near if abs(k - price) <= FURTHEST_STEPS * index.step]
        if chosen:
            plan[day] = [Contracts(index, expiry, k) for k in chosen]
    return plan


def _asked_past(index: Index, day: date, api_key: str) -> pd.DataFrame | None:
    """A recent day's minutes from the broker, or None when they cannot be had."""
    try:
        price = _first_price(index, day, api_key)
        code = automatic_expiry(index.name, index.options, day, today_ist()) if price else None
        if price is None or code is None:
            return None
        contracts = _at_the_money(index, code, price)
        return _combined(contracts.strike, *_sides(contracts, day, api_key)) if contracts else None
    except (NotAvailable, listed_strikes.ListUnknown) as reason:
        logger.info(f"Synthetic future: {index.name} of {day} is left out: {reason}")
        return None


# ------------------------------------------------------------------------ now


def _now(index: Index, today: date, api_key: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Today's minutes, and the contracts the live price is made of."""
    price = _first_price(index, today, api_key) if is_trading_day(today) else None
    code = automatic_expiry(index.name, index.options, today, today)
    if code is None:
        raise NotAvailable(
            f"No {index.name} options are listed. Log in to your broker so today's contract "
            "list is downloaded."
        )
    contracts = _at_the_money(index, code, price or _last_price(index, api_key))
    minutes = pd.DataFrame(columns=COLUMNS)
    if price is not None:
        minutes = _combined(contracts.strike, *_sides(contracts, today, api_key))
    return minutes, {
        "exchange": index.options,
        "expiry": code,
        "strike": contracts.strike,
        "call": contracts.symbol("CE"),
        "put": contracts.symbol("PE"),
    }


def _at_the_money(index: Index, code: str, price: float) -> Contracts:
    strike = int(price / index.step + 0.5) * index.step
    return Contracts(index, datetime.strptime(code, "%d%b%y").date(), strike)


def _first_price(index: Index, day: date, api_key: str) -> float | None:
    """The index's first price of a session, or None before it has one."""
    known = _first_prices.get((index.name, day))
    if known is not None:
        return known
    rows = _history(index.name, index.quoted, day, api_key)
    if rows.empty:
        return None
    price = float(rows["open"].iloc[0])
    _first_prices[(index.name, day)] = price
    return price


def _last_price(index: Index, api_key: str) -> float:
    ok, answer, _ = get_quotes(index.name, index.quoted, api_key=api_key)
    price = (answer.get("data") or {}).get("ltp") if ok else None
    if not isinstance(price, int | float) or not price > 0:
        raise NotAvailable(
            f"Your broker did not send the price of {index.name}. Try again in a moment."
        )
    return float(price)


def _sides(contracts: Contracts, day: date, api_key: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    call, put = (
        _history(contracts.symbol(side), contracts.index.options, day, api_key)
        for side in ("CE", "PE")
    )
    return call, put


def _history(symbol: str, exchange: str, day: date, api_key: str) -> pd.DataFrame:
    """One day's one-minute candles, oldest first; empty when nothing traded."""
    text = day.isoformat()
    ok, answer, _ = get_history(symbol, exchange, "1m", text, text, api_key=api_key)
    if not ok:
        logger.warning(f"Synthetic future: no candles of {symbol}: {answer.get('message')}")
        raise NotAvailable(
            f"Your broker did not send the prices of {symbol}. Try again in a moment."
        )
    rows = pd.DataFrame(answer.get("data") or [], columns=COLUMNS)
    priced = rows[(rows["open"] > 0) & (rows["close"] > 0)]
    return priced.sort_values("timestamp").reset_index(drop=True)


def _epoch(day: date) -> int:
    return int(datetime.combine(day, datetime.min.time(), tzinfo=IST).timestamp())


def _day_number(day: date) -> int:
    return (day - date(1970, 1, 1)).days
