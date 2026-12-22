"""One contract's minutes of one day, where a refusal is never an empty answer.

The shared history call answers with no candles both for a contract that did not
trade and for a request the broker refused. A total over many contracts drawn
from that is wrong without looking wrong. A broker module that can tell the two
apart offers ``day_candles`` in its ``api/minute_candles.py``.
"""

from datetime import date, datetime
from typing import Any

import pytz

from utils.logging import get_logger

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
Answer = tuple[bool, dict[str, Any], int]


def one_day(symbol: str, exchange: str, day: date) -> Answer | None:
    """The answer in get_history's shape, or None when the shared call has to be used."""
    from services.minute_collector import broker_module
    from utils.broker_backpressure import BrokerBusyError

    found = broker_module("minute_candles")
    ask = getattr(found[1], "day_candles", None) if found else None
    if found is None or ask is None:
        return None
    try:
        rows = ask(found[0], symbol.upper(), exchange.upper(), day, datetime.now(IST).date())
    except (ConnectionError, BrokerBusyError) as refused:
        logger.warning(f"{symbol} on {day}: {refused}")
        return False, {"status": "error", "message": str(refused)}, 503
    except Exception:
        logger.exception(f"{symbol} on {day}: the broker's candles could not be read")
        return False, {"status": "error", "message": "The broker did not answer"}, 503
    return None if rows is None else (True, {"status": "success", "data": rows}, 200)
