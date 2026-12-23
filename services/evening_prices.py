"""Keep, after the close, every price the last session's charts need (fork).

Upstox can answer for the session just finished with no candles from midnight
until some time in the morning. Vega Analysis and Premium Decay of any F&O name
are drawn from its own price, its futures and the strikes around ATM. The
minute collector already holds most stock options, so this asks the broker for
the rest, once, in the evening: about 700 requests on an ordinary day.

A contract that did not trade is remembered as such, because at night an empty
answer proves nothing. Runs only where the minute collector does
(MINUTE_CANDLES_ENABLED), since the allowance is per broker account.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from services import broker_allowance, fno_calendar, strict_history, vega_basis
from services import options_store_service as store
from utils import stream_registry
from utils.db_sessions import releases_scoped_sessions
from utils.logging import get_logger
from utils.trading_calendar import is_trading_day

logger = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
# The recorders have joined their files by 15:53; the later runs ask for what was refused.
RUNS = ((16, 5), (18, 0), (20, 30))
LAST_MINUTE = (23, 30)
# Strikes beyond ATM on each side: the vega window is 15 out of the money, and
# a weekly's synthetic future reads 5 in.
OUT_OF_THE_MONEY = 17
IN_THE_MONEY = 6
PAUSE_SECONDS = 30.0

Contract = tuple[str, str]


class OutOfTimeError(RuntimeError):
    """The evening ended, or OpenAlgo is stopping, before every name was kept."""


def strikes_needed(
    listed: Sequence[float], prices: Sequence[float]
) -> tuple[list[float], list[float]]:
    """(calls, puts) around ATM, wherever ATM was between the lowest and highest price."""
    ordered = sorted(set(listed))
    if not ordered or not prices:
        return [], []
    near = [min(range(len(ordered)), key=lambda i: abs(ordered[i] - p)) for p in prices]
    low, high = min(near), max(near)
    calls = ordered[max(0, low - IN_THE_MONEY) : high + OUT_OF_THE_MONEY + 1]
    puts = ordered[max(0, low - OUT_OF_THE_MONEY) : high + IN_THE_MONEY + 1]
    return calls, puts


def _held(symbol: str, exchange: str, day: date) -> bool:
    from services.minute_collector import session_candles

    return (
        session_candles(symbol, exchange, day)[0]
        or store.holds_day(symbol, exchange, day)
        or store.traded_nothing(symbol, exchange, day)
    )


def _wait_for_room() -> None:
    while not stream_registry.should_stop():
        if broker_allowance.spare(broker_allowance.KEEP_FROM_FILLS, "history"):
            return
        now = datetime.now(IST)
        if (now.hour, now.minute) >= LAST_MINUTE:
            break
        stream_registry.wait_stop(PAUSE_SECONDS)
    raise OutOfTimeError


def keep(contract: Contract, day: date) -> str:
    """Make sure one contract's day is on disk: "held", "kept", "empty" or "refused"."""
    symbol, exchange = contract
    if _held(symbol, exchange, day):
        return "held"
    if vega_basis.never_listed(symbol, exchange):
        return "held"
    _wait_for_room()
    answer = strict_history.one_day(symbol, exchange, day)
    if answer is None or not answer[0]:
        return "refused"
    rows = answer[1].get("data") or []
    if not rows:
        store.mark_traded_nothing(symbol, exchange, day)
        return "empty"
    store.keep_day(symbol, exchange, day, rows)
    return "kept"


def _prices(symbol: str, exchange: str, day: date) -> list[float]:
    """The first, last, lowest and highest price of a kept day; empty when it has none."""
    from services.minute_collector import session_candles

    known, candles = session_candles(symbol, exchange, day)
    if known:
        closes = [] if candles is None else [float(c) for c in candles["close"]]
    else:
        closes = [float(r["close"]) for r in store.day_rows(symbol, exchange, day)]
    return [min(closes), max(closes)] if closes else []


def _expiries(name: str, day: date) -> list[date]:
    """The expiry charted that night: the next one too, once the nearest has expired."""
    listed = fno_calendar.expiries(name, day, day)
    weekly = name in fno_calendar.INDICES
    return listed[: 2 if weekly or (listed and listed[0] == day) else 1]


def save_name(name: str, day: date) -> dict[str, int]:
    """Keep one underlying's price, futures and strikes. Returns how each contract went."""
    from services.option_symbol_service import construct_option_symbol, find_near_month_futures

    exchange = fno_calendar.options_exchange(name)
    spot = (name, fno_calendar.quote_exchange(name))
    done: dict[str, int] = {}

    def add(contract: Contract) -> str:
        result = keep(contract, day)
        done[result] = done.get(result, 0) + 1
        return result

    # An underlying always trades: with no price of its own, an empty strike proves nothing.
    if add(spot) not in ("held", "kept") or not _prices(*spot, day):
        done["refused"] = done.get("refused", 0) + 1
        return done
    expiries = _expiries(name, day)
    codes = [f"{e:%d%b%y}".upper() for e in expiries]
    futures = {vega_basis.same_expiry_future(name, exchange, code, day) for code in codes}
    nearest: dict[str, Any] | None = find_near_month_futures(name, exchange)
    futures.add(nearest["symbol"] if nearest else None)
    named = sorted(f for f in futures if f)
    for future in named:
        add((future, exchange))
    prices = [p for c in (spot, *((f, exchange) for f in named)) for p in _prices(*c, day)]
    for expiry, code in zip(expiries, codes, strict=True):
        calls, puts = strikes_needed(fno_calendar.strikes(name, expiry, day), prices)
        for side, chosen in (("CE", calls), ("PE", puts)):
            for strike in chosen:
                add((str(construct_option_symbol(name, code, strike, side)), exchange))
    return done


@releases_scoped_sessions
def save_evening(day: date | None = None) -> dict[str, int]:
    """Keep the finished session of every F&O name. Runs on a scheduler; never raises."""
    total: dict[str, int] = {}
    try:
        now = datetime.now(IST)
        day = day or now.date()
        if not is_trading_day(day) or (day == now.date() and (now.hour, now.minute) < RUNS[0]):
            return total
        for name in fno_calendar.symbols():
            try:
                done = save_name(name, day)
            except OutOfTimeError:
                logger.warning("evening prices: stopped before every name was kept")
                break
            except Exception:
                logger.exception(f"evening prices: {name} was not kept")
                done = {"failed": 1}
            for result, count in done.items():
                total[result] = total.get(result, 0) + count
        logger.info(f"evening prices: {day} {total}")
    except Exception:
        logger.exception("evening prices: the evening's save failed")
    return total


def schedule(scheduler: Any) -> None:
    """Add the evening runs, and one soon after a start in the evening."""
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.date import DateTrigger

    from services.minute_collector import enabled

    if not enabled():
        return
    common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 3600}
    for hour, minute in RUNS:
        scheduler.add_job(
            save_evening,
            CronTrigger(hour=hour, minute=minute, timezone=IST),
            id=f"evening_prices_{hour}",
            **common,
        )
    soon = datetime.now(IST) + timedelta(minutes=5)
    if RUNS[0] <= (soon.hour, soon.minute) < LAST_MINUTE:
        scheduler.add_job(
            save_evening, DateTrigger(run_date=soon), id="evening_prices_start", **common
        )
