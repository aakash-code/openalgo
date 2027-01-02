"""When a TradeFinder check has something new to read (fork).

The checks used to ask whenever their last answer was old. Once the market had
closed nothing newer could come, so every refresh of an open panel asked the
broker again for every share on the list, all evening and before the open. These
functions say which five-minute candle is the newest finished one, so a check
reads once for each candle and not at all without one.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from database.market_calendar_db import get_effective_session_window
from utils.trading_calendar import is_trading_day

IST = ZoneInfo("Asia/Kolkata")
CANDLE_SECONDS = 300
# The pool of minutes has read a candle's last minute by now (share_minutes.SWEEP_SECOND).
GRACE_SECONDS = 45


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    """The date in India, whatever time zone the server runs in."""
    return now_ist().date()


def session_open(now: datetime, exchange: str = "NFO") -> float | None:
    """When today's session starts, in epoch seconds; None on a day without one."""
    day = now.astimezone(IST).date()
    if not is_trading_day(day):
        return None
    window = get_effective_session_window(day, exchange)
    return window["start_ms"] / 1000 if window else None


def newest_close(now: datetime, exchange: str = "NFO") -> float | None:
    """When the newest finished five-minute candle of today closed, in epoch seconds.

    None before the first one has closed and on a day without a session. After the
    close it stays at the last candle's.
    """
    opens = session_open(now, exchange)
    window = get_effective_session_window(now.astimezone(IST).date(), exchange)
    if opens is None or window is None:
        return None
    until = min(now.timestamp() - GRACE_SECONDS, window["end_ms"] / 1000)
    finished = int((until - opens) // CANDLE_SECONDS)
    return opens + finished * CANDLE_SECONDS if finished >= 1 else None
