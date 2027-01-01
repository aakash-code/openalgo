"""Upstox's live open interest and day volume for up to 500 contracts in one request (fork).

``GET /v3/market-quote/quotes``. Seen on 22-Dec-2026: 496 stock options in 0.1
to 0.4 seconds; a contract nobody holds has an ``oi`` of 0.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Sequence
from datetime import datetime
from typing import Any, NamedTuple

from broker.upstox.api.data import FULL_QUOTE_BATCH_SIZE, get_api_response
from database.market_calendar_db import IST, ist_midnight_ms
from database.token_db import get_tokens_bulk

MAX_CONTRACTS = FULL_QUOTE_BATCH_SIZE


class Reading(NamedTuple):
    """One contract now: last price (0 before any trade), the day's volume, open interest."""

    price: float
    volume: int
    oi: int


def _reading(row: dict[str, Any], day_start_ms: int) -> Reading | None:
    # Absent is not zero: a row without open interest is not an answer.
    if row.get("oi") is None:
        return None
    try:
        # Until a contract trades, Upstox may still send its last day's volume: on
        # 1-Jan-2027 at 09:15, 190 stock options held 1.26 crore of it.
        earlier = 0 < int(row.get("last_trade_time") or 0) < day_start_ms
        return Reading(
            price=float(row.get("last_price") or 0),
            volume=0 if earlier else int(row.get("volume") or 0),
            oi=int(row["oi"]),
        )
    except (TypeError, ValueError):
        return None


def latest_readings(auth_token: str, symbols: Sequence[str], exchange: str) -> dict[str, Reading]:
    """{symbol: its reading now}; a contract Upstox did not answer for is left out.

    Raises:
        ValueError: more contracts than one request may name.
        ConnectionError: Upstox refused the request.
    """
    if len(symbols) > MAX_CONTRACTS:
        raise ValueError(f"at most {MAX_CONTRACTS} contracts a request, not {len(symbols)}")
    found = get_tokens_bulk([(s, exchange) for s in symbols])
    by_key = {key: s for key, s in zip(found, symbols, strict=True) if key}
    if not by_key:
        return {}
    keys = urllib.parse.quote(",".join(by_key))
    answer = get_api_response(f"/market-quote/quotes?instrument_key={keys}", auth_token)
    if answer.get("status") != "success":
        errors = answer.get("errors") or [{}]
        raise ConnectionError(f"Upstox refused the open interest: {errors[0].get('message')}")
    out: dict[str, Reading] = {}
    day_start_ms = ist_midnight_ms(datetime.now(IST).date())
    for row in (answer.get("data") or {}).values():
        symbol, reading = by_key.get(row.get("instrument_token")), _reading(row, day_start_ms)
        if symbol and reading:
            out[symbol] = reading
    return out
