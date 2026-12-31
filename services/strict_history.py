"""One contract's minutes of one day, where a refusal is never an empty answer.

The shared history call answers with no candles both for a contract that did not
trade and for a request the broker refused. A total over many contracts drawn
from that is wrong without looking wrong. A broker module that can tell the two
apart offers ``day_candles`` in its ``api/minute_candles.py``.

The day before can also be missing for every contract at once: in the night of
23-Dec-2026 Upstox answered for 22-Dec with success and no candles, NIFTY's
included. So an empty finished day is believed only while the
index has candles of that day.
"""

from datetime import date, datetime
from typing import Any

import pytz

from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
Answer = tuple[bool, dict[str, Any], int]
NOT_PUBLISHED = "Your broker's prices for that day are not available now. Try again later."
# An index that trades every minute of every session.
REFERENCE = ("NIFTY", "NSE_INDEX")
# {day: whether the broker has it}, for a minute, since the broker adds a day at a time of its own.
_PUBLISHED: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=60)


def published(day: date) -> bool:
    """Whether the broker's history holds that finished day at all.

    True for a broker whose empty answers cannot be told apart, as before.
    """
    known = _PUBLISHED.get(day)
    if known is not None:
        return bool(known)
    from services.minute_collector import broker_module
    from utils.broker_backpressure import BrokerBusyError

    found = broker_module("minute_candles")
    ask = getattr(found[1], "day_candles", None) if found else None
    if found is None or ask is None:
        return True
    try:
        rows = ask(found[0], *REFERENCE, day, datetime.now(IST).date())
    except (ConnectionError, BrokerBusyError) as refused:
        logger.warning(f"{REFERENCE[0]} on {day}: {refused}")
        return False
    _PUBLISHED[day] = bool(rows)
    return bool(rows)


def one_day(symbol: str, exchange: str, day: date) -> Answer | None:
    """The answer in get_history's shape, or None when the shared call has to be used."""
    from services.minute_collector import broker_module
    from utils.broker_backpressure import BrokerBusyError

    found = broker_module("minute_candles")
    ask = getattr(found[1], "day_candles", None) if found else None
    if found is None or ask is None:
        return None
    today = datetime.now(IST).date()
    try:
        rows = ask(found[0], symbol.upper(), exchange.upper(), day, today)
        if rows == [] and day < today and not published(day):
            logger.warning(f"{symbol} on {day}: the broker's history of that day is missing")
            return False, {"status": "error", "message": NOT_PUBLISHED}, 503
    except (ConnectionError, BrokerBusyError) as refused:
        logger.warning(f"{symbol} on {day}: {refused}")
        return False, {"status": "error", "message": str(refused)}, 503
    except Exception:
        logger.exception(f"{symbol} on {day}: the broker's candles could not be read")
        return False, {"status": "error", "message": "The broker did not answer"}, 503
    return None if rows is None else (True, {"status": "success", "data": rows}, 200)
