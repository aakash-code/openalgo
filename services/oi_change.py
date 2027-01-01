"""Call and put open interest added or closed on each candle, for the chart (fork).

The chart study "OI Change" (strategies/indicators/oi_change.js) draws one bar for
calls and one for puts on every candle. What travels here is how far each side has
moved since the close of the session before; the study takes the difference from
one candle to the next.

* A minute is labelled by the candle it closes, as Smart OI's are.
* A contract counts from the close before. One that had none there counts from
  its first reading, unless the exchange's own file says it is new: then the whole
  of its open interest is the day's.
* A contract has no change before its first trade of the day.
* A window of strikes is fixed for a day: the strike nearest that day's last price
  and as many either side, among the strikes that expiry has.

Everything but `past` performs no I/O.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from database import oi_history as store

IST_SECONDS = 19_800
# 0 is every strike.
WINDOWS = (0, 15, 10, 5)
MOST_EXPIRIES = 6
MOST_DAYS = 366
# A trader's own strikes are added up contract by contract, a day at a time.
MOST_DAYS_CUSTOM = 45
Contract = tuple[str, float, str]


@dataclass(frozen=True)
class Ask:
    """What a chart asked for. `ranks` are expiries by nearness, 1 the nearest."""

    underlying: str
    first: date
    last: date
    ranks: tuple[int, ...] = (1,)
    window: int = 0
    calls: tuple[float, ...] = field(default=())
    puts: tuple[float, ...] = field(default=())
    minutes: int = 1

    @property
    def custom(self) -> bool:
        """Whether the trader named strikes, which then replace the window."""
        return bool(self.calls or self.puts)


def since_close(
    readings: pd.DataFrame, before: Mapping[Contract, int], whole: bool = False
) -> pd.DataFrame:
    """Each contract's change since the close before: one column a contract, one row a minute.

    Args:
        readings: time (UTC seconds of the candle's start), expiry, strike, side, oi, and
            the day's volume where the reading has one.
        before: Open interest at the close before, by contract.
        whole: `before` names every contract that existed, so one it lacks is new.
    """
    held = readings[readings["oi"] > 0]
    if held.empty:
        return pd.DataFrame()
    # Placed by number rather than through pivot_table, which took over a second on a
    # full day: the server does nothing else meanwhile.
    contract = held.groupby(["expiry", "strike", "side"], sort=True)
    column = contract.ngroup().to_numpy()
    names = pd.MultiIndex.from_tuples(sorted(contract.groups), names=["expiry", "strike", "side"])
    base = np.array([before.get(c, 0 if whole else np.nan) for c in names], dtype=float)
    oi = held["oi"].to_numpy(dtype=float)
    if "volume" in held:
        # Until a contract trades the broker repeats the last figure it saw, which can miss
        # the exchange's settled one: on 31-Dec-2026, 50 NIFTY contracts that never traded
        # showed a change all day.
        close = base[column]
        oi = np.where(held["volume"].eq(0).to_numpy() & ~np.isnan(close), close, oi)
    times, row = np.unique(held["time"].to_numpy(), return_inverse=True)
    grid = np.full((len(times), contract.ngroups), np.nan)
    # The last reading of a minute wins, as they come oldest first.
    grid[row, column] = oi
    wide = pd.DataFrame(grid, index=pd.Index(times, name="time"), columns=names).ffill()
    base = np.where(np.isnan(base), wide.bfill().iloc[0], base)
    return wide.sub(base, axis=1).fillna(0)


def strikes_within(strikes: Collection[float], price: float, window: int) -> list[float]:
    """The strike nearest `price` and `window` either side; every strike for a window of 0."""
    held = sorted(set(strikes))
    if window <= 0 or not held:
        return held
    at = held.index(min(held, key=lambda k: abs(k - price)))
    return held[max(0, at - window) : at + window + 1]


def totals(change: pd.DataFrame, price: float) -> pd.DataFrame:
    """The day's rows for the store: every expiry and every window, minute by minute."""
    frames = []
    for expiry in change.columns.unique("expiry") if len(change.columns) else []:
        one = change[expiry]
        strikes = one.columns.unique("strike")
        for window in WINDOWS:
            chosen = strikes_within(strikes, price, window)
            frames.append(
                pd.DataFrame(
                    {
                        "time": one.index,
                        "expiry": expiry,
                        "window": window,
                        "call": _side(one, "CE", chosen),
                        "put": _side(one, "PE", chosen),
                    }
                )
            )
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=store.TOTALS)


def _side(one: pd.DataFrame, side: str, strikes: Collection[float]) -> list[int]:
    held = [c for c in one.columns if c[1] == side and c[0] in set(strikes)]
    return [int(x) for x in one[held].sum(axis=1)]


def contracts(change: pd.DataFrame) -> pd.DataFrame:
    """The day's rows for the store by contract, only where a contract's change moved."""
    if change.empty:
        return pd.DataFrame(columns=store.CONTRACTS)
    long = change.stack(["expiry", "strike", "side"], future_stack=True).rename("change")
    rows = long.reset_index()
    earlier = rows.groupby(["expiry", "strike", "side"], sort=False)["change"].shift(1)
    return rows[rows["change"] != earlier.fillna(0)].astype({"change": "int64"})


def ranked(expiries: Collection[str], day: date) -> list[str]:
    """The expiries still to come on `day`, nearest first."""
    return sorted(e for e in set(expiries) if e >= day.isoformat())


def _at_candles(minute: pd.Series, call: pd.Series, put: pd.Series, minutes: int) -> dict[str, Any]:
    """Each candle's start and where its last minute left each side."""
    opens = int(minute.iloc[0] + IST_SECONDS) // 86_400 * 86_400 - IST_SECONDS + (9 * 60 + 15) * 60
    start = opens + (minute - opens) // (minutes * 60) * (minutes * 60)
    last = ~start.duplicated(keep="last")
    return {
        "time": [int(t) for t in start[last]],
        "call": [int(x) for x in call[last]],
        "put": [int(x) for x in put[last]],
    }


def day_answer(day: date, rows: pd.DataFrame, ask: Ask) -> dict[str, Any] | None:
    """One day of the answer from its rows in one window; None when no asked expiry is held."""
    held = ranked(rows["expiry"], day)[:MOST_EXPIRIES]
    chosen = [held[r - 1] for r in ask.ranks if r <= len(held)]
    rows = rows[rows["expiry"].isin(chosen)]
    if rows.empty:
        return None
    wide = rows.pivot(index="time", columns="expiry", values=["call", "put"]).sort_index()
    wide = wide.ffill().fillna(0)
    minute = pd.Series(wide.index)
    call = wide["call"].sum(axis=1).reset_index(drop=True)
    put = wide["put"].sum(axis=1).reset_index(drop=True)
    return {
        "date": day.isoformat(),
        "expiries": chosen,
        **_at_candles(minute, call, put, ask.minutes),
    }


def _chosen_strikes(day: date, ask: Ask, grid: pd.Series) -> pd.DataFrame:
    """A kept day's totals over the trader's own strikes, on the day's minutes."""
    rows = store.load_contracts(ask.underlying, day, sorted({*ask.calls, *ask.puts}))
    wanted = (rows["side"].eq("CE") & rows["strike"].isin(ask.calls)) | (
        rows["side"].eq("PE") & rows["strike"].isin(ask.puts)
    )
    frames = []
    for expiry, one in rows[wanted].groupby("expiry"):
        wide = one.pivot(index="time", columns=["side", "strike"], values="change")
        wide = wide.reindex(grid).ffill().fillna(0)
        side = wide.T.groupby(level="side").sum().T.reindex(columns=["CE", "PE"], fill_value=0)
        frames.append(
            pd.DataFrame(
                {
                    "time": grid,
                    "expiry": expiry,
                    "call": side["CE"].values,
                    "put": side["PE"].values,
                }
            )
        )
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=store.TOTALS)


def past(ask: Ask) -> list[dict[str, Any]]:
    """The kept days of the answer."""
    kept = store.load_totals(ask.underlying, ask.first, ask.last, 0 if ask.custom else ask.window)
    out = []
    for number, rows in kept.groupby(store.day_number(kept["time"])) if len(kept) else []:
        day = date(1970, 1, 1) + timedelta(days=int(number))
        if ask.custom:
            grid = pd.Series(sorted(rows["time"].unique()))
            # An expiry's place among the others comes from all that were held, not from
            # those that happen to have the strikes chosen.
            allowed = ranked(rows["expiry"], day)[:MOST_EXPIRIES]
            wanted = [allowed[r - 1] for r in ask.ranks if r <= len(allowed)]
            found = _chosen_strikes(day, ask, grid)
            rows = found[found["expiry"].isin(wanted)]
            one = _named(day, rows, wanted, ask)
        else:
            one = day_answer(day, rows, ask)
        if one:
            out.append(one)
    return out


def _named(
    day: date, rows: pd.DataFrame, expiries: Sequence[str], ask: Ask
) -> dict[str, Any] | None:
    """`day_answer` for expiries already chosen."""
    everything = tuple(range(1, MOST_EXPIRIES + 1))
    return day_answer(day, rows[rows["expiry"].isin(expiries)], replace(ask, ranks=everything))


def live_day(day: date, change: pd.DataFrame, price: float, ask: Ask) -> dict[str, Any] | None:
    """A day still being recorded, from its contracts' changes."""
    if change.empty:
        return None
    held = ranked(change.columns.unique("expiry"), day)[:MOST_EXPIRIES]
    frames = []
    for rank in ask.ranks:
        if rank > len(held):
            continue
        one = change[held[rank - 1]]
        within = strikes_within(one.columns.unique("strike"), price, ask.window)
        frames.append(
            pd.DataFrame(
                {
                    "time": one.index,
                    "expiry": held[rank - 1],
                    "call": _side(one, "CE", ask.calls if ask.custom else within),
                    "put": _side(one, "PE", ask.puts if ask.custom else within),
                }
            )
        )
    if not frames:
        return None
    return _named(day, pd.concat(frames, ignore_index=True), held, ask)


def label(sample_time: datetime) -> int:
    """UTC seconds of the candle a reading closes: it is taken just after the minute ends.

    The reading at the opening bell closes no candle; it belongs to the first.
    """
    opens = sample_time.replace(hour=9, minute=15, second=0, microsecond=0)
    naive = max(sample_time - timedelta(minutes=1), opens)
    return int((naive - datetime(1970, 1, 1)).total_seconds()) - IST_SECONDS
