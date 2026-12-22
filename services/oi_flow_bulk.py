"""Every recorded chain of a minute from one list of quotes (fork).

An option chain asks for its underlying's price and then for its contracts, so
seven recorded markets were at least fourteen requests a minute, about 420 of
the 2,000 Upstox takes in half an hour. The contracts come from the symbol
master, so all of them, and the underlyings, fit one list the broker answers
500 at a time. The readings are the same ones, in the shape the option chain
gives.
"""

from collections.abc import Sequence
from typing import Any, NamedTuple

from services import broker_allowance
from utils import broker_call_stats
from utils.logging import get_logger

logger = get_logger(__name__)

PER_REQUEST = 500
# With fewer of a chain's contracts answered, the live feed's own minute is used instead.
WHOLE_SHARE = 0.8


class Wanted(NamedTuple):
    """One market to read: the underlying, its quote exchange, options exchange and expiry."""

    underlying: str
    quote_exchange: str
    options_exchange: str
    expiry: str


def _priced_on(want: Wanted) -> tuple[str, str] | None:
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


def read_chains(wanted: Sequence[Wanted], api_key: str) -> dict[str, dict[str, Any]]:
    """{underlying: its whole chain}; one the broker did not answer whole is left out."""
    from services.live_option_book import get_book

    listed = {w: get_book().contracts(w.underlying, w.options_exchange, w.expiry) for w in wanted}
    priced = {w: _priced_on(w) for w in wanted}
    pairs = [p for p in priced.values() if p]
    pairs += [(symbol, w.options_exchange) for w, held in listed.items() for symbol in held]
    if not pairs or not broker_allowance.spare(broker_allowance.KEEP_FROM_PAGES):
        return {}
    got = _quotes(pairs, api_key)
    out: dict[str, dict[str, Any]] = {}
    for want, held in listed.items():
        rows: dict[float, dict[str, Any]] = {}
        answered = 0
        for symbol, (strike, side, lot) in held.items():
            quote = got.get((symbol, want.options_exchange))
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
        spot = got.get(priced[want] or ("", ""), {}).get("ltp")
        if not held or not spot or answered < WHOLE_SHARE * len(held):
            logger.warning(
                f"oi_flow: {want.underlying} answered {answered} of {len(held)} contracts"
            )
            continue
        chain = [rows[strike] for strike in sorted(rows)]
        out[want.underlying] = {"underlying_ltp": spot, "chain": chain}
    return out
