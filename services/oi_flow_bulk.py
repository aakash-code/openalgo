"""Every recorded chain of a minute from one list of quotes (fork).

An option chain asks for its underlying's price and then for its contracts, so
seven recorded markets were at least fourteen requests a minute, about 420 of
the 2,000 Upstox takes in half an hour. The contracts come from the symbol
master, so all of them, and the underlyings, fit one list the broker answers
500 at a time. The readings are the same ones, in the shape the option chain
gives.

What the live feed already told is not asked for again: the recorder stores the
feed's value for those contracts whatever the list answers. The market read's
quotes ride in the same list (`minute_quotes`), instead of a request of its own.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, NamedTuple

import pytz

from services import broker_allowance
from utils import broker_call_stats
from utils.logging import get_logger

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
Pair = tuple[str, str]
# What the feed held at the minute: ({symbol: {ltp, oi, volume}}, the underlying's price).
Fed = tuple[dict[str, dict[str, Any]], float | None]

PER_REQUEST = 500
# With fewer of a chain's contracts answered, the live feed's own minute is used instead.
WHOLE_SHARE = 0.8


class Wanted(NamedTuple):
    """One market to read: the underlying, its quote exchange, options exchange and expiry."""

    underlying: str
    quote_exchange: str
    options_exchange: str
    expiry: str


# The minute last read and the quotes answered beside its chains. Replaced whole, never changed.
_beside: tuple[datetime | None, dict[Pair, dict[str, Any]]] = (None, {})


def _now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def minute_quotes(minute: datetime, pairs: Sequence[Pair]) -> dict[Pair, dict[str, Any]] | None:
    """The quotes of `pairs` answered in `minute`, or None unless every one was."""
    held_minute, quotes = _beside
    if held_minute != minute or any(p not in quotes for p in pairs):
        return None
    return {p: quotes[p] for p in pairs}


def _priced_on(want: Wanted) -> Pair | None:
    """Where the underlying's price comes from: itself, or its future where there is no spot."""
    if want.quote_exchange != "MCX":
        return want.underlying, want.quote_exchange
    from services.option_symbol_service import resolve_underlying_quote

    found = resolve_underlying_quote(want.underlying, "MCX", expiry=want.expiry)
    return (found[0], found[1]) if found else None


def _quotes(pairs: Sequence[tuple[str, str]], api_key: str) -> dict[tuple[str, str], Any]:
    from services.quotes_service import get_multiquotes

    asked = [{"symbol": s, "exchange": e} for s, e in dict.fromkeys(pairs)]
    for start in range(0, len(asked), PER_REQUEST):
        size = len(asked[start : start + PER_REQUEST])
        broker_call_stats.note("oi_flow_recorder", "multiquote", size)
    ok, answer, _ = get_multiquotes(asked, api_key=api_key)
    if not ok:
        logger.warning(f"oi_flow: the minute's quotes were refused: {answer.get('message')}")
        return {}
    return {
        (r.get("symbol"), r.get("exchange")): r["data"]
        for r in answer.get("results") or []
        if r.get("data")
    }


def _told(state: Mapping[str, dict[str, Any]], symbol: str) -> dict[str, Any] | None:
    """The feed's reading of a contract, when it holds everything the record stores."""
    leg = state.get(symbol)
    return leg if leg and all(leg.get(k) is not None for k in ("ltp", "oi", "volume")) else None


def _keep_beside(minute: datetime | None, beside: Sequence[Pair], got: dict[Pair, Any]) -> None:
    global _beside
    # An answer that came in the next minute is not this minute's price.
    if minute is not None and _now().replace(second=0, microsecond=0) == minute:
        _beside = (minute, {p: got[p] for p in beside if p in got})


def read_chains(
    wanted: Sequence[Wanted],
    api_key: str,
    fed: Mapping[str, Fed] | None = None,
    beside: Sequence[Pair] = (),
    minute: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """{underlying: its whole chain}; one the broker did not answer whole is left out.

    Args:
        wanted: The markets to read.
        api_key: The OpenAlgo API key.
        fed: {underlying: what the live feed held at the minute}, not asked for again.
        beside: Other quotes to ask for in the same list, kept for `minute_quotes`.
        minute: The minute being read; needed to keep `beside`.
    """
    from services.live_option_book import get_book

    states = {w: (fed or {}).get(w.underlying) or ({}, None) for w in wanted}
    listed = {w: get_book().contracts(w.underlying, w.options_exchange, w.expiry) for w in wanted}
    priced = {w: _priced_on(w) for w, (_, spot) in states.items() if not spot}
    pairs = [p for p in priced.values() if p]
    pairs += [
        (symbol, w.options_exchange)
        for w, held in listed.items()
        for symbol in held
        if _told(states[w][0], symbol) is None
    ]
    if (pairs or beside) and not broker_allowance.spare(broker_allowance.KEEP_FROM_PAGES):
        return {}
    got = _quotes([*pairs, *beside], api_key) if pairs or beside else {}
    _keep_beside(minute, beside, got)
    out: dict[str, dict[str, Any]] = {}
    for want, held in listed.items():
        state, spot = states[want]
        rows: dict[float, dict[str, Any]] = {}
        answered = 0
        for symbol, (strike, side, lot) in held.items():
            quote = _told(state, symbol) or got.get((symbol, want.options_exchange))
            if quote is None:
                continue
            answered += 1
            rows.setdefault(strike, {"strike": strike})[side.lower()] = {
                "symbol": symbol,
                "ltp": quote.get("ltp"),
                "oi": quote.get("oi"),
                "volume": quote.get("volume"),
                "lotsize": lot,
            }
        price = spot or got.get(priced.get(want) or ("", ""), {}).get("ltp")
        if not held or not price or answered < WHOLE_SHARE * len(held):
            logger.warning(
                f"oi_flow: {want.underlying} answered {answered} of {len(held)} contracts"
            )
            continue
        chain = [rows[strike] for strike in sorted(rows)]
        out[want.underlying] = {"underlying_ltp": price, "chain": chain}
    return out
