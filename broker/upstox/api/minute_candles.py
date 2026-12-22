"""Upstox's latest one-minute candles for up to 500 contracts in one request (fork).

``GET /v3/market-quote/ohlc?interval=I1`` answers, per instrument, the candle
forming now (``live_ohlc``) and the one before it (``prev_ohlc``). Seen on
22-Dec-2026: a contract with no trade in the current minute still carries its
last traded minute as the live candle, so the last finished minute can be in
either. Those candles equal the history API's, price and volume; open interest
is not given.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Sequence
from typing import Any, NamedTuple

from broker.upstox.api.data import FULL_QUOTE_BATCH_SIZE, get_api_response
from database.token_db import get_tokens_bulk

MAX_CONTRACTS = FULL_QUOTE_BATCH_SIZE


class Candle(NamedTuple):
    """One minute of one contract; `start` is the minute's epoch second."""

    start: int
    open: float
    high: float
    low: float
    close: float
    volume: int


def _candle(raw: Any) -> Candle | None:
    if not isinstance(raw, dict) or not raw.get("ts"):
        return None
    try:
        candle = Candle(
            start=int(raw["ts"]) // 1000,
            open=float(raw["open"]),
            high=float(raw["high"]),
            low=float(raw["low"]),
            close=float(raw["close"]),
            volume=int(raw.get("volume") or 0),
        )
    except (KeyError, TypeError, ValueError):
        return None
    return candle if min(candle[1:5]) > 0 else None


def latest_minutes(
    auth_token: str, symbols: Sequence[str], exchange: str
) -> dict[str, list[Candle]]:
    """{symbol: its last one or two traded minutes} for up to MAX_CONTRACTS contracts.

    A contract Upstox answered for with no candle has an empty list; one it did
    not answer for is left out.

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
    answer = get_api_response(f"/market-quote/ohlc?instrument_key={keys}&interval=I1", auth_token)
    if answer.get("status") != "success":
        errors = answer.get("errors") or [{}]
        raise ConnectionError(f"Upstox refused the minute candles: {errors[0].get('message')}")
    out: dict[str, list[Candle]] = {}
    for row in (answer.get("data") or {}).values():
        symbol = by_key.get(row.get("instrument_token"))
        if symbol:
            both = (_candle(row.get("prev_ohlc")), _candle(row.get("live_ohlc")))
            out[symbol] = [c for c in both if c is not None]
    return out
