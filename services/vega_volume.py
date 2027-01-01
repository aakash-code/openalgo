"""An index's traded volume by the minute, taken from its nearest future (fork).

An index has no volume of its own. The Vega Difference indicator marks dark
candles by volume, so on an index chart it reads this instead.

Today's minutes are asked of the broker at most once a minute whatever the
number of open charts; a finished day comes from the prices already kept.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import mode
from typing import Any

import pandas as pd
import pytz

from services import broker_allowance, strict_history
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache
from utils.trading_calendar import is_trading_day, prev_trading_day

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
_TODAY: LockedTTLCache = LockedTTLCache(maxsize=32, ttl=55)
NOT_NOW = "The future's volume is not available now. It is tried again in a minute."
Answer = tuple[bool, dict[str, Any], int]


def _refused(message: str, status: int) -> Answer:
    return False, {"status": "error", "message": message}, status


def was_nearest(expires: date, day: date, weekday: int) -> bool:
    """Whether the monthly future expiring on `expires` was already the nearest on `day`.

    It became so after the expiry of the month before: the last `weekday` of that month, the
    one the futures expire on, or the trading day before it when that is a holiday.
    """
    last = expires.replace(day=1) - timedelta(days=1)
    last -= timedelta(days=(last.weekday() - weekday) % 7)
    if not is_trading_day(last):
        last = prev_trading_day(last)
    return last < day <= expires


def future_on(base: str, exchange: str, day: date) -> str | None:
    """The index's nearest future on a day, or None when that contract has expired since."""
    from services.vega_basis import upcoming_futures

    listed = upcoming_futures(base, exchange, day)
    if not listed:
        return None
    first = min(listed, key=lambda one: one["expiry_date"])
    # A holiday moves one expiry to another weekday (25-Jan-2027, a Monday), so the day most
    # of them fall on is the rule.
    weekday = mode(one["expiry_date"].weekday() for one in listed)
    return str(first["symbol"]) if was_nearest(first["expiry_date"], day, weekday) else None


def _today(symbol: str, exchange: str, day: date) -> pd.Series | None:
    """Today's minutes, asked of the broker; None when it refused or is held back."""
    if not broker_allowance.spare(broker_allowance.KEEP_FROM_PAGES, "history"):
        return None
    answer = strict_history.one_day(symbol, exchange, day)
    if answer is None or not answer[0]:
        return None
    rows = answer[1]["data"]
    return pd.Series({int(r["timestamp"]): int(r["volume"] or 0) for r in rows}, dtype="int64")


def _finished(symbol: str, exchange: str, day: date, api_key: str) -> pd.Series | None:
    from services.vega_analysis_service import _history_df

    text = day.isoformat()
    frame = _history_df(symbol, exchange, "1m", text, text, api_key)
    if frame is None or frame.empty or "volume" not in frame:
        return None
    stamps = [int(when.timestamp()) for when in frame.index]
    return pd.Series(frame["volume"].fillna(0).astype("int64").to_numpy(), index=stamps)


def minute_volume(underlying: str, exchange: str, day_text: str, api_key: str) -> Answer:
    """{time, volume} of an index's nearest future for one day, by the minute."""
    try:
        day = date.fromisoformat(day_text)
    except ValueError:
        return _refused("Choose a date.", 400)
    today = datetime.now(IST).date()
    base, venue = underlying.upper(), exchange.upper()
    if venue not in ("NFO", "BFO") or day > today:
        return _refused("The future's volume is for NSE and BSE indices.", 400)
    symbol = future_on(base, venue, day)
    if symbol is None:
        return _refused(f"The {base} future of that day has expired, so its volume is gone.", 404)
    if day == today:
        volume = _TODAY.get_or_load(
            (symbol, day),
            lambda: _today(symbol, venue, day),
            should_cache=lambda found: found is not None,
        )
    else:
        volume = _finished(symbol, venue, day, api_key)
    if volume is None:
        return _refused(NOT_NOW, 503)
    data = {"symbol": symbol, "time": [int(t) for t in volume.index], "volume": volume.tolist()}
    return True, {"status": "success", "data": data}, 200
