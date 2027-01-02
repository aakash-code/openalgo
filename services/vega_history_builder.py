"""Add each finished day to the kept vega lines, in the evening (fork).

* Stocks come from the minute candles OpenAlgo collected itself
  (database/candle_lake.py), and yesterday's closes from one quote. A contract with a minute
  missing is not used, so such a stock waits for the evening gap fill
  (services/minute_gaps.py) and is tried again at the next run. When the price
  left the strikes that were followed, the day is the vega page's own answer.
* NIFTY and SENSEX are not in those candles. Their day is the vega page's own
  answer, in both strike modes.

Each run does only what is not done yet, for the last few days. On with the
minute candles (MINUTE_CANDLES_ENABLED), so on one instance per broker account.
VEGA_HISTORY_ENABLED=false turns it off.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any

import pandas as pd

from database import candle_lake
from database import vega_history as store
from services import broker_allowance, fno_calendar, listed_strikes, minute_collector, vega_basis
from services.vega_history import MODES, STOCKMOJO_RULES, DayPrices, Incomplete, Leg, day_lines
from utils.db_sessions import releases_scoped_sessions
from utils.logging import get_logger
from utils.trading_calendar import prev_trading_day

logger = get_logger(__name__)

DAYS_BACK = 5
INDICES = ("NIFTY", "SENSEX")
SYMBOL = re.compile(r"^(.+?)(\d{2}[A-Z]{3}\d{2})(?:FUT|(\d+(?:\.\d+)?)(CE|PE))$")
# Between two stocks, so requests are answered while a run is on.
_BREATHE_S = 0.05

Candles = Mapping[str, pd.DataFrame | None]


def enabled() -> bool:
    """VEGA_HISTORY_ENABLED: on unless switched off."""
    raw = os.getenv("VEGA_HISTORY_ENABLED", "true").strip().strip("'\"").lower()
    return raw not in ("0", "false", "no", "off")


def by_underlying(symbols: Iterable[str]) -> dict[str, dict[date, list[str]]]:
    """{underlying: {expiry: symbols}} of futures and options."""
    out: dict[str, dict[date, list[str]]] = {}
    for symbol in symbols:
        match = SYMBOL.match(symbol)
        if match:
            expiry = datetime.strptime(match[2], "%d%b%y").date()
            out.setdefault(match[1], {}).setdefault(expiry, []).append(symbol)
    return out


def untraded_at_open(now: Candles, future: str) -> list[str]:
    """The known contracts with no candle in the minute their future opened."""
    price = now.get(future)
    if price is None:
        return []
    opening = price.index[0]
    return [s for s, candles in now.items() if candles is None or opening not in candles.index]


def stock_prices(
    name: str,
    day: date,
    expiry: date,
    strikes: Iterable[float],
    now: Candles,
    closes: Mapping[str, float | None],
) -> DayPrices:
    """One stock's day from its contracts' candles.

    `now` holds every contract that is known: its candles, or None when it did
    not trade. `closes` holds the close of the session before for those that
    did not trade at the open, None when there was none. A contract missing
    from either is unknown, which is not the same as one that did not trade.

    Raises:
        Incomplete: the future's candles are missing.
    """
    code = f"{expiry:%d%b%y}".upper()
    future = now.get(f"{name}{code}FUT")
    if future is None:
        raise Incomplete("The future's prices are missing for this day.")
    price = future["close"]
    opening = price.index[0]
    legs: dict[Leg, pd.Series] = {}
    before: dict[Leg, float] = {}
    unknown: set[Leg] = set()
    wanted = sorted(set(strikes))
    for leg in [(strike, side) for strike in wanted for side in ("CE", "PE")]:
        symbol = f"{name}{code}{leg[0]:g}{leg[1]}"
        candles = now.get(symbol)
        if candles is not None:
            legs[leg] = candles["close"]
        opened = candles is not None and opening in candles.index
        if symbol not in now or not (opened or symbol in closes):
            unknown.add(leg)
        elif not opened and (close := closes[symbol]) is not None:
            before[leg] = close
    return DayPrices(
        underlying=name,
        exchange="NFO",
        day=day,
        expiry=expiry,
        index=False,
        spot=price,
        future=price,
        strikes=wanted,
        legs=legs,
        before=before,
        unknown=frozenset(unknown),
    )


def _undone(name: str, day: date) -> bool:
    note = store.day_notes(name).get(day.isoformat())
    return note is None or "missing" in note


def _closes_before(symbols: list[str], day: date, today: date, key: str) -> dict[str, float | None]:
    """{symbol: its close the session before, None without one}; a symbol not known is left out.

    On the evening itself the broker's quote still names that close, 500
    contracts a request, as on the vega page. It is needed the day after an
    expiry, when the new contracts were not collected yet.
    """
    if day == today:
        try:
            found = vega_basis.previous_closes(symbols, "NFO", day, today, key)
        except vega_basis.PricesRefused as refused:
            raise Incomplete(str(refused)) from refused
        return {symbol: found.get(symbol) for symbol in symbols}
    earlier = minute_collector.finished_day_candles(symbols, prev_trading_day(day))
    return {s: None if c is None else float(c["close"].iloc[-1]) for s, c in earlier.items()}


def _add_stock(
    name: str, expiry: date, symbols: list[str], day: date, today: date, api_key: str
) -> bool:
    """Keep one stock's finished day. False when it has to wait."""
    strikes = None
    now: Candles = {}
    try:
        strikes = listed_strikes.of_expiry(name, "NFO", expiry, day)
        if strikes is None:
            raise Incomplete("The exchange's list of strikes is not available for this day.")
        now = minute_collector.finished_day_candles(symbols, day)
        future = f"{name}{expiry:%d%b%y}FUT".upper()
        closes = _closes_before(untraded_at_open(now, future), day, today, api_key)
        lines, note = day_lines(stock_prices(name, day, expiry, strikes, now, closes))
    except Incomplete as why:
        # Every contract followed is whole, so waiting for the gap fill brings nothing: the
        # price left the strikes followed, or a strike was listed during the day.
        settled = strikes is not None and len(now) == len(symbols)
        if settled and broker_allowance.spare(broker_allowance.KEEP_FROM_FILLS, "history"):
            return add_from_page(name, day, api_key)
        store.save(name, {}, {day: {"missing": str(why)}})
        return False
    store.save(name, {day: lines}, {day: note})
    return True


def add_stocks(day: date, today: date, api_key: str) -> tuple[int, int]:
    """(stocks added, stocks still waiting) for a finished day."""
    kept = by_underlying(candle_lake.minutes_of(day))
    added = waiting = 0
    for name, expiries in sorted(kept.items()):
        if fno_calendar.quote_exchange(name) != "NSE" or not _undone(name, day):
            continue
        expiry = min((e for e in expiries if e >= day), default=None)
        if expiry is None:
            continue
        try:
            done = _add_stock(name, expiry, expiries[expiry], day, today, api_key)
        except Exception:
            # One stock with odd data must not keep every later one out, night after night.
            logger.exception(f"vega history: {name} {day} could not be added; the rest go on")
            done = False
        added += done
        waiting += not done
        time.sleep(_BREATHE_S)
    return added, waiting


def from_page(
    answers: Mapping[str, dict[str, Any]], index: bool
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """The kept form of the vega page's answers for one day, {strike mode: data}.

    Raises:
        Incomplete: an index's page was built from a shortened list of strikes,
            as it is for an expired contract. A stock can have few strikes.
    """
    frames = []
    note: dict[str, Any] = {"rules": STOCKMOJO_RULES}
    for mode in MODES:
        data = answers[mode]
        calls, puts = data["call_strikes"], data["put_strikes"]
        if index and min(len(calls), len(puts)) < 1 + data["window"]:
            raise Incomplete("The strikes kept for this day do not reach far enough.")
        frames.append(
            pd.DataFrame(
                {f"ce_{mode}": data["ce_change"], f"pe_{mode}": data["pe_change"]},
                index=pd.Index(data["time"], name="time"),
                dtype=float,
            )
        )
        note |= {"expiry": data["expiry"], "on": data["priced_on"]}
        note[mode] = {
            "atm": data["atm"],
            "low": min(puts),
            "high": max(calls),
            "ce": data["avg_ce_vega"],
            "pe": data["avg_pe_vega"],
            "legs": len(calls) + len(puts) - len(data["missing_legs"]),
            "of": len(calls) + len(puts),
        }
    lines = pd.concat(frames, axis=1).sort_index().reset_index()
    return lines[store.COLUMNS], note


def add_from_page(name: str, day: date, api_key: str) -> bool:
    """Keep the vega page's answer for one finished day. Whether it was kept."""
    from services.vega_analysis_service import get_vega_analysis

    answers = {}
    try:
        expiry = fno_calendar.pick_expiry(name, None, day, datetime.now(fno_calendar.IST).date())
        for mode in MODES:
            ok, body, _ = get_vega_analysis(
                underlying=name,
                exchange=fno_calendar.options_exchange(name),
                expiry_date=f"{expiry:%d%b%y}".upper(),
                interval="1m",
                api_key=api_key,
                date=day.isoformat(),
                strike_mode=mode,
                method="stockmojo",
            )
            if not ok:
                raise Incomplete(str(body.get("message")))
            answers[mode] = body["data"]
        lines, note = from_page(answers, name in INDICES)
    except (Incomplete, fno_calendar.NotListed) as why:
        store.save(name, {}, {day: {"missing": str(why)}})
        return False
    store.save(name, {day: lines}, {day: note})
    return True


@releases_scoped_sessions
def add_finished_days() -> None:
    """The evening run: what is not kept yet of the last few days, newest first."""
    if not enabled():
        return
    try:
        from database.auth_db import get_first_available_api_key

        key = get_first_available_api_key()
        if not key:
            return
        now = datetime.now(fno_calendar.IST)
        day = fno_calendar.live_session(now)
        for _ in range(DAYS_BACK):
            added, waiting = add_stocks(day, now.date(), key)
            for name in INDICES:
                if _undone(name, day):
                    added += add_from_page(name, day, key)
            if added or waiting:
                logger.info(f"vega history: {day}: {added} added, {waiting} waiting")
            day = prev_trading_day(day)
    except Exception:
        logger.exception("vega history: this run stopped; the next one goes on")
