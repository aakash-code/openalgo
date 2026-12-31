"""Today's 5-minute candles of a share, asked for once for every TradeFinder check (fork).

The first-candle and the direction checks run on their own threads and need the
same candles at the same moment, so each asked the broker for them. The second
to ask now waits for the first one's answer.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from services.history_service import get_history
from utils.keyed_locks import KeyedLocks
from utils.thread_safe_cache import LockedTTLCache

# Long enough for the checks of one page load, short enough that a later refresh reads anew.
SHARE_SECONDS = 60

_answers: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=SHARE_SECONDS)
_asking = KeyedLocks()


def today_candles(
    symbol: str, exchange: str, auth_token: str, broker: str
) -> list[dict[str, Any]] | None:
    """Today's candles so far, oldest first, or None when the broker refused. Do not change them."""
    today = date.today().isoformat()
    key = (broker, exchange, symbol, today)
    with _asking.hold(key):
        held: list[dict[str, Any]] | None = _answers.get(key)
        if held is not None:
            return held
        ok, body, _ = get_history(
            symbol=symbol,
            exchange=exchange,
            interval="5m",
            start_date=today,
            end_date=today,
            auth_token=auth_token,
            broker=broker,
            source="api",
            # A cache fill on its own thread: chart loads go first.
            background=True,
        )
        if not ok:
            return None
        rows: list[dict[str, Any]] = body.get("data") or []
        _answers[key] = rows
        return rows
