"""A request budget for each Upstox API, as Upstox counts them (fork).

Upstox's rate-limiting page (read 23-Dec-2026): "Limits apply per API and per
user, so heavy use of one API does not slow down another." ``rate_limiter.py``
keeps one budget for quotes, minute candles, history, positions and funds
together, so the recorders here could use up what a chart needed.

With UPSTOX_SPLIT_LIMITS=true, minute candles and history each get a budget of
their own, at the same pace. Everything else, quotes included, stays on the
standard budget, and orders are not touched.

The page has not been proven on an account. So the first request Upstox itself
refuses ends the split for the rest of the day: the requests already counted
apart are added to the standard budget, which then paces everything as before.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from datetime import date, datetime
from zoneinfo import ZoneInfo

from broker.upstox.api.rate_limiter import LONGEST_WINDOW, STANDARD_LIMITER, SlidingWindowLimiter
from utils.logging import get_logger

logger = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
STANDARD = "standard"
_PATHS = {"/market-quote/ohlc": "candles", "/historical-candle/": "history"}


def _budget(name: str) -> SlidingWindowLimiter:
    pace = STANDARD_LIMITER
    return SlidingWindowLimiter(name, pace.max_per_second, pace.max_per_minute, pace.max_per_30min)


_own = {name: _budget(name) for name in _PATHS.values()}
# Choosing a budget and booking in it are one step, so no request can book in a
# budget that a refusal has just closed.
_lock = threading.Lock()
_refused_on: date | None = None


def enabled() -> bool:
    return os.getenv("UPSTOX_SPLIT_LIMITS", "false").strip().lower() in ("1", "true", "yes")


def _today() -> date:
    return datetime.now(IST).date()


def _limiter(api: str) -> SlidingWindowLimiter:
    if not enabled() or _refused_on == _today():
        return STANDARD_LIMITER
    return _own.get(api, STANDARD_LIMITER)


def api_of(endpoint: str) -> str:
    """Which budget a v3 path belongs to."""
    return next((api for path, api in _PATHS.items() if endpoint.startswith(path)), STANDARD)


def take_turn(endpoint: str) -> None:
    """Wait until this request may be sent.

    Raises:
        BrokerBusyError: under gthread, when its turn is too far away.
    """
    with _lock:
        wait = _limiter(api_of(endpoint)).reserve()
    if wait > 0:
        time.sleep(wait)


def refused(endpoint: str) -> None:
    """Upstox refused a request for its limit: count everything together until tomorrow."""
    global _refused_on
    with _lock:
        if not enabled() or _refused_on == _today():
            return
        _refused_on = _today()
        with STANDARD_LIMITER._lock:
            booked = list(STANDARD_LIMITER._reserved)
            for limiter in _own.values():
                with limiter._lock:
                    booked += limiter._reserved
                    limiter._reserved.clear()
            STANDARD_LIMITER._reserved = deque(sorted(booked))
    logger.warning(
        f"Upstox refused {endpoint.split('?')[0]} for its request limit: "
        "all requests share one budget for the rest of the day"
    )


def room(api: str = STANDARD) -> int:
    """Requests left in the current 30 minutes for one API."""
    with _lock:
        limiter = _limiter(api)
        with limiter._lock:
            since = time.time() - LONGEST_WINDOW
            return limiter.max_per_30min - sum(1 for slot in limiter._reserved if slot > since)
