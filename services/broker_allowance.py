"""Keep part of the broker's request allowance free for whoever trades.

A broker that counts requests over half an hour shares one total between
strategies, open pages and the recorders here. On 22-Dec-2026 the recorders and
a run of page loads used all of Upstox's, and for ten minutes a strategy's
price lookups were refused. So the ones that can wait stop first: the index
record's fills from history, then most rounds of the open interest recorder
(services/stock_oi.py), then the candle recorder, whose missed minutes
history fills later, then the open interest recorder, then a page's own history. What is left below that is for strategies.

A broker says what it has left with ``standard_room()`` in its
``api/rate_limiter.py``. One without it is not limited here.
"""

from utils.logging import get_logger

logger = get_logger(__name__)

KEEP_FROM_FILLS = 900
KEEP_FROM_FULL_ROUNDS = 700
KEEP_FROM_CANDLES = 500
KEEP_FROM_OPEN_INTEREST = 350
KEEP_FROM_PAGES = 200


def room() -> int | None:
    """Requests the broker would still take now, or None when it does not say."""
    from services.minute_collector import broker_module

    found = broker_module("rate_limiter")
    count = getattr(found[1], "standard_room", None) if found else None
    return None if count is None else int(count())


def spare(keep: int) -> bool:
    """Whether a request can be sent and still leave `keep` for the others."""
    left = room()
    return left is None or left > keep
