"""Whether an exchange is in session now, for the feed watchdog.

The majority-stale check counts a subscribed instrument as dead when it has
not ticked for a while. An instrument on a closed exchange is silent because
nothing trades, not because the feed died: on 9-Dec-2026, after NSE closed,
72% of the subscriptions were NSE and BSE contracts, so the watchdog rebuilt
the broker connection every three minutes through the MCX evening session.
This answers, once a minute per exchange, whether the market calendar has the
exchange open, so only instruments that should be ticking are judged.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from database.market_calendar_db import is_market_open
from utils.db_sessions import session_cleanup

# An index trades in its exchange's session; the calendar keeps no window
# for the index codes themselves.
_INDEX_SESSIONS = {"NSE_INDEX": "NSE", "BSE_INDEX": "BSE", "MCX_INDEX": "MCX"}


def calendar_exchange(exchange: str) -> str:
    """The exchange code the market calendar keeps the session under."""
    code = exchange.upper()
    return _INDEX_SESSIONS.get(code, code)


class SessionGate:
    """Answers whether an exchange is trading, read at most once a minute each.

    A calendar that cannot be read answers closed (``is_market_open`` logs the
    error and returns False), so the instruments of that exchange are left out
    of the majority-stale judgement; the whole-feed silence check still runs.
    """

    def __init__(
        self,
        is_open: Callable[[str], bool] = is_market_open,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._is_open = is_open
        self._clock = clock
        self._minute: int | None = None
        self._answers: dict[str, bool] = {}

    def in_session(self, exchange: str) -> bool:
        """Whether ``exchange`` is in session at this minute."""
        minute = int(self._clock() // 60)
        if minute != self._minute:
            self._minute = minute
            self._answers = {}
        code = calendar_exchange(exchange)
        if code not in self._answers:
            # The calendar reads the database through a scoped session; this
            # runs in the proxy's own long-lived process, outside any request.
            with session_cleanup():
                self._answers[code] = bool(self._is_open(code))
        return self._answers[code]
