"""The five-minute candles every TradeFinder check reads, asked for once (fork).

Today's come from the shared pool of minutes (services/share_minutes.py), and a
name it does not hold whole is asked of the broker's history once for all the
checks that want it: the second to ask waits for the first one's answer. The days
before today do not change, so they are asked for once a day.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from services import share_minutes, tf_session
from services.history_service import get_history
from utils.keyed_locks import KeyedLocks
from utils.thread_safe_cache import LockedTTLCache

# Long enough for the checks of one page load, short enough that a later refresh reads anew.
SHARE_SECONDS = 60
Row = dict[str, Any]

_answers: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=SHARE_SECONDS)
_past: LockedTTLCache = LockedTTLCache(maxsize=1024, ttl=18 * 3600)
_asking = KeyedLocks()


def _ask(
    symbol: str, exchange: str, interval: str, first: str, last: str, auth_token: str, broker: str
) -> list[Row] | None:
    ok, body, _ = get_history(
        symbol=symbol,
        exchange=exchange,
        interval=interval,
        start_date=first,
        end_date=last,
        auth_token=auth_token,
        broker=broker,
        source="api",
        # A cache fill on its own thread: chart loads go first.
        background=True,
    )
    return (body.get("data") or []) if ok else None


def _fives(minutes: pd.DataFrame | None) -> list[Row]:
    """One-minute candles as five-minute ones, in the shape history gives."""
    if minutes is None or minutes.empty:
        return []
    bars = (
        minutes.groupby(minutes.index.floor("5min"))
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        .sort_index()
    )
    stamps = [int(when.timestamp()) for when in bars.index]
    rows = bars.to_dict("records")
    return [{"timestamp": t, **row} for t, row in zip(stamps, rows, strict=True)]


def _from_minutes(symbol: str, exchange: str, auth_token: str, broker: str) -> list[Row] | None:
    """A followed name with a minute missing: its day from history, which fills the pool."""
    asked = tf_session.now_ist()
    day = asked.date().isoformat()
    rows = _ask(symbol, exchange, "1m", day, day, auth_token, broker)
    if not rows:
        return rows
    stamps = pd.to_datetime([row["timestamp"] for row in rows], unit="s", utc=True)
    columns = ["open", "high", "low", "close", "volume"]
    frame = pd.DataFrame(rows, columns=columns, index=stamps.tz_convert(share_minutes.IST))
    frame = frame.sort_index()
    share_minutes.fill(symbol, exchange, frame, asked)
    return _fives(frame)


def today_candles(symbol: str, exchange: str, auth_token: str, broker: str) -> list[Row] | None:
    """Today's candles so far, oldest first, or None when the broker refused. Do not change them."""
    whole, minutes = share_minutes.today(symbol, exchange)
    if whole:
        return _fives(minutes)
    today = tf_session.today_ist().isoformat()
    key = (broker, exchange, symbol, today)
    with _asking.hold(key):
        held: list[Row] | None = _answers.get(key)
        if held is not None:
            return held
        if share_minutes.follows(symbol, exchange):
            rows = _from_minutes(symbol, exchange, auth_token, broker)
        else:
            rows = _ask(symbol, exchange, "5m", today, today, auth_token, broker)
        if rows is not None:
            _answers[key] = rows
        return rows


def _past_candles(
    symbol: str, exchange: str, days: int, auth_token: str, broker: str
) -> list[Row] | None:
    """The `days` calendar days before today, asked for once a day; None when refused."""
    today = tf_session.today_ist()
    key = (broker, exchange, symbol, today, days)
    with _asking.hold(key):
        held: list[Row] | None = _past.get(key)
        if held is not None:
            return held
        first, last = today - timedelta(days=days), today - timedelta(days=1)
        rows = _ask(symbol, exchange, "5m", first.isoformat(), last.isoformat(), auth_token, broker)
        # Empty is not kept: at night Upstox can answer with success and no candles.
        if rows:
            _past[key] = rows
        return rows


def finished_candles(
    symbol: str, exchange: str, days: int, auth_token: str, broker: str, now: datetime
) -> list[Row] | None:
    """The days before today and today's finished candles, oldest first; None when refused.

    The candle still forming is left out: a signal read from it can be gone by
    the time it closes.
    """
    past = _past_candles(symbol, exchange, days, auth_token, broker)
    if past is None:
        return None
    if tf_session.newest_close(now) is None:
        return list(past)
    today = today_candles(symbol, exchange, auth_token, broker)
    if today is None:
        return None
    until = now.timestamp() - tf_session.CANDLE_SECONDS
    return [*past, *(row for row in today if float(row["timestamp"]) <= until)]
