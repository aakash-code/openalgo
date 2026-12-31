"""Where the OI Change chart's days come from: today's record, and the days kept (fork).

A day still running is read from the OI Flow recorder (nearest expiry) and the later
expiries' readings. In the evening each finished day of NIFTY and SENSEX is worked
out once and kept (database/oi_history.py). No broker is asked for anything here.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pandas as pd

from database import oi_history as store
from services import fno_calendar, oi_expiries
from services import oi_change as calc
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache
from utils.trading_calendar import prev_trading_day

logger = get_logger(__name__)

DAYS_BACK = 5
_running: LockedTTLCache = LockedTTLCache(maxsize=8, ttl=120)
Day = tuple[pd.DataFrame, float]


def _nearest(name: str, day: date) -> pd.DataFrame:
    """The recorder's nearest expiry on a day; empty when it has none."""
    from database.oi_flow_db import expiry_for_day, load_open_interest

    code = expiry_for_day(name, day)
    if code is None:
        return pd.DataFrame(columns=["sample_time", "expiry", "strike", "side", "symbol", "oi"])
    rows = load_open_interest(name, code, day)
    return rows.assign(expiry=datetime.strptime(code, "%d%b%y").date().isoformat())


def _closes(name: str, day: date, rows: pd.DataFrame) -> tuple[dict[calc.Contract, int], bool]:
    """Open interest at the close before, and whether that names every contract there was.

    The exchange's file when it is in hand; else the record's last readings.
    """
    from database.oi_flow_db import last_readings_before
    from services.smart_oi_service import official_close_book

    keys = {
        r.symbol: (r.expiry, float(r.strike), r.side)
        for r in rows[["symbol", "expiry", "strike", "side"]].drop_duplicates().itertuples()
    }
    book = official_close_book(fno_calendar.options_exchange(name), day)
    if book is not None and name in book.underlyings:
        return {key: int(book.oi.get(symbol, 0)) for symbol, key in keys.items()}, True
    before = {s: int(last[0]) for s, last in last_readings_before(name, day).items() if last[0]}
    later = oi_expiries.readings(name, prev_trading_day(day))
    if len(later):
        last = later[later["oi"] > 0].sort_values("time").groupby("symbol")["oi"].last()
        before |= {str(symbol): int(oi) for symbol, oi in last.items()}
    return {key: before[symbol] for symbol, key in keys.items() if symbol in before}, False


def work_out(name: str, day: date, nearest_only: bool = False) -> Day | None:
    """Every contract's change through a day, and the underlying's last price; None without any."""
    near = _nearest(name, day)
    price = near["spot"].dropna() if "spot" in near else pd.Series(dtype=float)
    price = price[price > 0]
    if near.empty or price.empty:
        return None
    labels = {t: calc.label(t.to_pydatetime()) for t in near["sample_time"].unique()}
    near = near.assign(time=near["sample_time"].map(labels))
    columns = ["time", "expiry", "strike", "side", "symbol", "oi"]
    later = near[columns][:0] if nearest_only else oi_expiries.readings(name, day)
    later = later[later["expiry"] != near["expiry"].iloc[0]]
    rows = pd.concat([near[columns], later], ignore_index=True) if len(later) else near[columns]
    before, whole = _closes(name, day, rows)
    return calc.since_close(rows, before, whole), float(price.iloc[-1])


def _today(name: str, day: date, nearest_only: bool) -> Day | None:
    """`work_out` for a day not kept yet, once for each minute read."""
    from database.oi_flow_db import generation

    # The five later expiries are most of the work, so a chart without them does not pay for it.
    read = 0 if nearest_only else oi_expiries.minutes_read(name)
    key = (name, day, nearest_only, generation(name), read)
    held = _running.get(key)
    if held is None:
        held = _running[key] = (work_out(name, day, nearest_only),)
    return held[0]


def answer(ask: calc.Ask, today: date) -> dict[str, Any]:
    """The days between two dates for the chart: the kept ones, then the one not kept yet."""
    days = calc.past(ask)
    held = {d["date"] for d in days}
    day = min(ask.last, today)
    # A finished day stays in the record until the evening run has kept it.
    for _ in range(DAYS_BACK):
        if day < ask.first or day.isoformat() in held:
            break
        found = _today(ask.underlying, day, max(ask.ranks) == 1)
        one = calc.live_day(day, found[0], found[1], ask) if found else None
        if one:
            days.append(one)
        day = prev_trading_day(day)
    return {"underlying": ask.underlying, "days": sorted(days, key=lambda d: d["date"])}


def keep_finished_days() -> None:
    """The evening run: the last few days that are not kept yet. Never raises."""
    try:
        now = datetime.now(fno_calendar.IST)
        for name in oi_expiries.UNDERLYINGS:
            held = store.days_kept(name)
            day = fno_calendar.live_session(now)
            for _ in range(DAYS_BACK):
                found = work_out(name, day) if day not in held else None
                if found and len(found[0]):
                    change, price = found
                    store.save_contracts(name, day, calc.contracts(change))
                    store.save_totals(name, calc.totals(change, price))
                    logger.info(f"oi history: {name} {day} kept")
                day = prev_trading_day(day)
    except Exception:
        logger.exception("oi history: this run stopped; the next one goes on")
