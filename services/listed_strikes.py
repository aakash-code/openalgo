"""The option strikes and expiries an exchange had listed on a past day.

An exchange adds strikes as the price moves, so today's symbol list holds
contracts that did not exist last week. Read against a past day they take the
place of real strikes and never have a price: on 15-Dec-2026 CIPLA's 1700 and
1720 calls were listed and 1650 and 1670 were not, and Vega's call total came
out 5.6% low.

The symbol list also drops a contract once it has expired: on 1-Jan-2027 the
nearest expiry it named for 29-Dec-2026, an expiry day, was the week after's.

The exchange's end-of-day F&O file names every contract listed that day,
traded or not, so it answers exactly. Without the file (not published yet, or
the exchange did not answer) the callers keep the strikes they have. An expiry
has nothing to fall back on: another week's contracts draw a line that looks
right and is not.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

Listing = dict[tuple[str, date], frozenset[float]]

# One day of one exchange is a few hundred expiries of about 60 strikes.
_LISTINGS: LockedTTLCache = LockedTTLCache(maxsize=16, ttl=24 * 3600)
# A day without an answer is asked for again after ten minutes, not on every chart.
_NO_ANSWER: LockedTTLCache = LockedTTLCache(maxsize=64, ttl=600)
_reading = KeyedLocks(name="listed_strikes")


def parse(raw: bytes) -> Listing:
    """{(underlying, expiry): strikes} of every option in an exchange's F&O file."""
    from services.nse_oi_bhavcopy import _rows

    found: dict[tuple[str, date], set[float]] = {}
    for row in _rows(raw):
        if (row.get("OptnTp") or "").strip() not in ("CE", "PE"):
            continue
        try:
            expiry = date.fromisoformat((row.get("XpryDt") or "").strip())
            strike = float(row.get("StrkPric") or 0)
        except ValueError:
            continue
        found.setdefault(((row.get("TckrSymb") or "").strip(), expiry), set()).add(strike)
    return {key: frozenset(strikes) for key, strikes in found.items()}


def _listing(exchange: str, day: date) -> Listing | None:
    from services.nse_oi_bhavcopy import _download, _NseUnavailable

    key = (exchange, day)
    with _reading.hold(key):
        known = _LISTINGS.get(key)
        if known is not None or key in _NO_ANSWER:
            return known
        try:
            raw = _download(day, exchange)
            listing = parse(raw) if raw else {}
        except _NseUnavailable:
            listing = {}
        except Exception:
            logger.exception(f"Listed strikes: the {exchange} file of {day} could not be read")
            listing = {}
        if not listing:
            _NO_ANSWER[key] = True
            return None
        _LISTINGS[key] = listing
        return listing


class ListUnknown(LookupError):
    """The exchange's list of a past day could not be read; the message is for the trader."""


def nearest_expiry(underlying: str, exchange: str, day: date) -> date | None:
    """The nearest expiry open on a past day, or None when the underlying had no options.

    Raises:
        ListUnknown: the exchange's file of that day is not available now.
    """
    listing = _listing(exchange, day)
    if listing is None:
        raise ListUnknown(
            f"The exchange's contract list of {day:%d %b %Y} is not available now, so that day's "
            "expiry is not known. It is asked for again within ten minutes."
        )
    name = underlying.upper()
    return min(
        (expiry for listed, expiry in listing if listed == name and expiry >= day), default=None
    )


def on_day(
    strikes: Sequence[float], underlying: str, exchange: str, expiry: date, day: date, today: date
) -> list[float]:
    """Those of `strikes` that were listed on a past day; all of them when that is not known."""
    if day >= today or exchange not in ("NFO", "BFO"):
        return list(strikes)
    listing = _listing(exchange, day)
    listed = listing.get((underlying.upper(), expiry)) if listing else None
    if not listed:
        return list(strikes)
    return [k for k in strikes if k in listed] or list(strikes)


def of_expiry(underlying: str, exchange: str, expiry: date, day: date) -> list[float] | None:
    """Every strike of an expiry that was listed on a past day, or None when that is not known."""
    listing = _listing(exchange, day)
    listed = listing.get((underlying.upper(), expiry)) if listing else None
    return sorted(listed) if listed else None
