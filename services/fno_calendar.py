"""The underlyings, expiries and trading days the vega and premium pages offer (fork).

Read from OpenAlgo's own symbol table, local history and market calendar, in
the shape the pages already take, so they work with no outside login.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from utils.thread_safe_cache import LockedTTLCache
from utils.trading_calendar import is_trading_day, next_trading_day, prev_trading_day

IST = ZoneInfo("Asia/Kolkata")
# The first minute has a price to show from here on.
_FIRST_PRICE = time(9, 16)
INDICES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX")
_BSE = frozenset({"SENSEX", "BANKEX"})


class NotListed(LookupError):
    """The underlying or expiry is not one OpenAlgo can chart; the message is for the trader."""


def options_exchange(underlying: str) -> str:
    """Where an underlying's options trade: BFO for the BSE indices, else NFO."""
    return "BFO" if underlying.upper() in _BSE else "NFO"


def quote_exchange(underlying: str) -> str:
    """Where an underlying itself is quoted."""
    name = underlying.upper()
    if name in _BSE:
        return "BSE_INDEX"
    if name in INDICES:
        return "NSE_INDEX"
    from database.token_db import get_token

    # NSE adds indices with options (NIFTYFPI): one is quoted as an index and not as a share.
    if not get_token(name, "NSE") and get_token(name, "NSE_INDEX"):
        return "NSE_INDEX"
    return "NSE"


def symbols() -> list[str]:
    """Every underlying with options, indices first."""
    from database.symbol import get_distinct_underlyings

    listed = {n.upper() for n in get_distinct_underlyings("NFO")}
    listed |= _BSE & {n.upper() for n in get_distinct_underlyings("BFO")}
    return [n for n in INDICES if n in listed] + sorted(listed.difference(INDICES))


def _listed(underlying: str) -> set[date]:
    from services.expiry_service import get_expiry_dates

    ok, answer, _ = get_expiry_dates(underlying, options_exchange(underlying), "options")
    return (
        {datetime.strptime(d, "%d-%b-%y").date() for d in (answer.get("data") or [])}
        if ok
        else set()
    )


def _held(underlying: str, day: date) -> dict[date, set[float]]:
    """{expiry: strikes} of the options the local history holds for that day."""
    from database.historify_db import get_data_catalog

    name = re.compile(
        rf"^{re.escape(underlying.upper())}(\d{{2}}[A-Z]{{3}}\d{{2}})([\d.]+)(?:CE|PE)$"
    )
    out: dict[date, set[float]] = {}
    for row in get_data_catalog():
        match = name.match(str(row.get("symbol")))
        if match and _covers(row, day):
            expiry = datetime.strptime(match[1], "%d%b%y").date()
            out.setdefault(expiry, set()).add(float(match[2]))
    return out


def _covers(row: dict[str, Any], day: date) -> bool:
    first, last = row.get("first_timestamp"), row.get("last_timestamp")
    if first is None or last is None:
        return False
    held_from, held_to = (datetime.fromtimestamp(int(t), IST).date() for t in (first, last))
    return held_from <= day <= held_to


def expiries(underlying: str, day: date, today: date) -> list[date]:
    """The expiries open on a day, nearest first."""
    found = _listed(underlying)
    if day < today:
        found |= set(_held(underlying, day))
    return sorted(e for e in found if e >= day)


def strikes(underlying: str, expiry: date, day: date) -> list[float]:
    """The strikes of an expiry: the listed ones, or once expired those the history holds."""
    from services.option_symbol_service import get_available_strikes

    code = f"{expiry:%d%b%y}".upper()
    listed = get_available_strikes(underlying.upper(), code, "CE", options_exchange(underlying))
    return sorted(set(listed or []) or _held(underlying, day).get(expiry, set()))


def pick_expiry(underlying: str, wanted: date | None, day: date, today: date) -> date:
    """The chosen expiry, or the nearest one open on that day.

    Raises:
        NotListed: there is none, or the chosen one is not open on that day.
    """
    open_on = expiries(underlying, day, today)
    if not open_on:
        raise NotListed(f"No {underlying.upper()} options are listed for {day:%d %b %Y}.")
    if wanted is None:
        return open_on[0]
    if wanted not in open_on:
        raise NotListed(f"The {wanted:%d %b %Y} expiry of {underlying.upper()} is not listed.")
    return wanted


def latest_session(today: date) -> date:
    """Today, or the last trading day before it."""
    return today if is_trading_day(today) else prev_trading_day(today)


def live_session(now: datetime) -> date:
    """The session a live page shows: today once it has a price, else the last one."""
    today = now.date()
    started = now.time() >= _FIRST_PRICE
    return today if is_trading_day(today) and started else prev_trading_day(today)


def require_session(day: date, now: datetime) -> None:
    """Refuse a day NSE and BSE options have no prices for, saying which kind it is.

    Raises:
        NotListed: the market was closed that day, or has not opened yet.
    """
    if not is_trading_day(day):
        raise NotListed(f"The market was closed on {day:%d %b %Y}. Choose a trading day.")
    if day > live_session(now):
        raise NotListed(f"{day:%d %b %Y} has no prices yet. Choose an earlier day.")


# (underlying, day) whose prices the broker did not have a few minutes ago, so
# a page refreshing through the night does not ask for them every minute.
_missing: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=600)


def note_missing(name: str, day: date) -> None:
    """Remember for ten minutes that the broker has no prices of a finished day."""
    _missing[(name.upper(), day)] = True


def known_missing(name: str, day: date) -> bool:
    """Whether the broker lacked that day's prices in the last ten minutes."""
    return (name.upper(), day) in _missing


def last_days(now: datetime) -> list[date]:
    """The sessions a live page tries while no session is on, newest first; else empty.

    The broker can lack the last session until the morning, and a page then
    shows the one before it and says so.
    """
    last = live_session(now)
    return [] if last == now.date() else [last, prev_trading_day(last)]


def _latest_begun(today: date) -> date:
    """The day Historical opens on: a trading day has nothing to show before its first price."""
    now = datetime.now(IST)
    return live_session(now) if now.date() == today else latest_session(today)


def calendar(underlying: str, day: date | None, today: date) -> dict[str, Any]:
    """The expiries and neighbouring trading days a page offers for an underlying."""
    on = day or today
    open_on = expiries(underlying, on, today)
    if not open_on and day is None:
        raise NotListed(f"{underlying.upper()} has no listed options.")
    latest = _latest_begun(today)
    following = next_trading_day(on)
    return {
        "underlying": underlying.upper(),
        "expiries": [e.isoformat() for e in open_on],
        "days_to_expiry": [(e - on).days for e in open_on],
        "prev_day": prev_trading_day(on).isoformat(),
        "next_day": following.isoformat() if following <= latest else None,
        "first_day": None,
        "last_day": latest.isoformat(),
        "latest_day": latest.isoformat(),
    }
