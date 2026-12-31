"""Vega lines of finished days, worked out once from stored candles (fork).

The live page builds a day from up to 34 price histories, and only while the
contracts are listed. Here the caller hands over a finished day's prices, from
wherever they are kept, and gets the same lines: the rules and the arithmetic
are the page's own (services/vega_basis.py, services/vega_analysis_service.py).

`day_lines` performs no I/O and never asks the broker. A day whose prices are
not all there raises `Incomplete` with the reason, so it is left empty on the
chart instead of drawn from what happened to be found.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import pandas as pd

from database import vega_history as store
from services import vega_basis
from services.option_greeks_service import get_expiry_datetime
from services.option_symbol_service import find_atm_strike_from_actual
from services.stockmojo_service import candle_picks
from services.vega_analysis_service import (
    IST,
    STOCKMOJO_OTM_STRIKES,
    STOCKMOJO_RULES,
    compute_total_vega_lines,
    otm_strikes,
)

Leg = tuple[float, str]
MODES = ("auto", "fixed")
MOST_DAYS = 366
_OPENS = time(9, 15)
_LAST_CASH_MINUTE = time(15, 29)
# Minutes the price line may lack inside a session before the day is not trusted.
_WHOLE_SHARE = 0.95
_MUHURAT_MINUTES = 90
# An index always lists more than 15 strikes each way: fewer kept means some are lost.
_INDEX_STRIKES = 13


class Incomplete(LookupError):
    """A day's prices are not all there; the message is for the trader."""


@dataclass(frozen=True)
class DayPrices:
    """A finished day's one-minute closes, indexed by IST minute.

    `spot` is the index, or for a stock its future. `future` is the one of the
    option's own expiry, None for a weekly. `legs` holds the contracts that
    traded, `before` the close before the day of those that did not trade at the
    open, and `unknown` the contracts nobody could read, which is not the same
    as a contract that did not trade.
    """

    underlying: str
    exchange: str
    day: date
    expiry: date
    index: bool
    spot: pd.Series
    future: pd.Series | None
    strikes: list[float]
    legs: Mapping[Leg, pd.Series]
    before: Mapping[Leg, float]
    unknown: frozenset[Leg] = field(default_factory=frozenset)


def _any_trade(prices: DayPrices) -> pd.Series:
    """The minutes in which any of a stock's contracts traded.

    One stock contract is quiet for minutes at a time, its future included, so
    only a minute with no trade in any of them can be a hole.
    """
    minutes = prices.spot.index
    for leg in prices.legs.values():
        minutes = minutes.union(leg.index)
    return pd.Series(0.0, index=minutes)


def _require_whole(prices: pd.Series, day: date) -> None:
    """Refuse a price line with a hole in it, or one that starts late or stops early."""
    if prices.empty:
        raise Incomplete("The underlying has no prices for this day.")
    first, last = prices.index[0], prices.index[-1]
    if first.date() != day or last.date() != day:
        raise ValueError("prices of another day")
    # The hour of Muhurat trading, in the afternoon or evening, is a session of its own.
    span = int((last - first).total_seconds() // 60) + 1
    muhurat = first.time() >= time(12, 0) and span <= _MUHURAT_MINUTES
    if not muhurat and (first.time() > _OPENS or last.time() < _LAST_CASH_MINUTE):
        raise Incomplete("The underlying's prices do not cover the whole session.")
    if len(prices) < _WHOLE_SHARE * span:
        raise Incomplete("The underlying's prices have a gap in this session.")


def _aligned(prices: pd.Series | None, times: pd.DatetimeIndex) -> list[float | None]:
    if prices is None:
        return [None] * len(times)
    values = prices.reindex(times).to_numpy(dtype=float).tolist()
    return [None if x != x else x for x in values]  # NaN is the one value unlike itself


def _carried(values: list[float | None]) -> list[float | None]:
    out: list[float | None] = []
    last = None
    for value in values:
        last = value if value is not None else last
        out.append(last)
    return out


def _synthetic(
    strike: float, calls: list[float | None], puts: list[float | None]
) -> list[float | None]:
    return [
        None if c is None or p is None else round(strike + c - p, 2)
        for c, p in zip(_carried(calls), _carried(puts), strict=True)
    ]


def _mode_lines(prices: DayPrices, mode: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    """One strike mode's lines by minute, and what they were made from."""
    future = prices.future if prices.future is not None and len(prices.future) else None
    ref = vega_basis.atm_price(prices.spot, future, prices.index, mode)
    atm = find_atm_strike_from_actual(ref, prices.strikes)
    # The synthetic future comes from the pair nearest the latest price, in both modes.
    pair = find_atm_strike_from_actual(float(prices.spot.iloc[-1]), prices.strikes)
    if atm is None or pair is None:
        raise Incomplete("No strikes are known for this day.")
    call_k, put_k = otm_strikes(prices.strikes, atm, STOCKMOJO_OTM_STRIKES)
    if prices.index and min(len(call_k), len(put_k)) < _INDEX_STRIKES:
        raise Incomplete("The strikes kept for this day do not reach far enough.")
    needed = {(k, "CE") for k in call_k} | {(k, "PE") for k in put_k}
    needed |= {(pair, "CE"), (pair, "PE")}
    if lacking := needed & prices.unknown:
        raise Incomplete(f"{len(lacking)} of {len(needed)} option prices are missing.")

    held = {leg: prices.legs[leg] for leg in needed if leg in prices.legs}
    if not held:
        raise Incomplete("No option prices are kept for this day.")
    minutes = {
        t for one in (prices.spot, future, *held.values()) if one is not None for t in one.index
    }
    times = pd.DatetimeIndex(sorted(minutes))
    legs: dict[Leg, list[float | None]] = {}
    for leg in needed:
        series = _aligned(held.get(leg), times)
        if series[0] is None and leg in prices.before:
            series[0] = prices.before[leg]
        if any(x is not None for x in series):
            legs[leg] = series
    if future is None:
        blank: list[float | None] = [None] * len(times)
        forward = _carried(
            _synthetic(pair, legs.get((pair, "CE"), blank), legs.get((pair, "PE"), blank))
        )
    else:
        forward = _carried(_aligned(future, times))

    code = f"{prices.expiry:%d%b%y}".upper()
    expires = get_expiry_datetime(code, prices.exchange, None, prices.underlying).replace(
        tzinfo=None
    )
    stamps = [t.to_pydatetime() for t in times]
    found = compute_total_vega_lines(stamps, forward, legs, call_k, put_k, expires)
    if not any(x is not None for x in found["ce_change"]) or not any(
        x is not None for x in found["pe_change"]
    ):
        raise Incomplete("The option prices of this day give no vega.")
    frame = pd.DataFrame(
        {
            "time": [int(t.timestamp()) for t in stamps],
            f"ce_{mode}": pd.Series(found["ce_change"], dtype=float),
            f"pe_{mode}": pd.Series(found["pe_change"], dtype=float),
        }
    )
    return frame, {
        "atm": atm,
        "low": put_k[0],
        "high": call_k[-1],
        "ce": _average(found["ce_level"]),
        "pe": _average(found["pe_level"]),
        "legs": len(legs),
        "of": len(needed),
    }


def _average(values: list[float | None]) -> float | None:
    known = [x for x in values if x is not None]
    return round(sum(known) / len(known), 2) if known else None


def day_lines(prices: DayPrices) -> tuple[pd.DataFrame, dict[str, Any]]:
    """The lines of one finished day in both strike modes, and the note kept with them.

    Raises:
        Incomplete: something the lines need is missing.
    """
    _require_whole(prices.spot if prices.index else _any_trade(prices), prices.day)
    note: dict[str, Any] = {
        "expiry": f"{prices.expiry:%d%b%y}".upper(),
        "on": "future" if prices.future is not None and len(prices.future) else "synthetic",
        "rules": STOCKMOJO_RULES,
    }
    frames = []
    for mode in MODES:
        frame, made_from = _mode_lines(prices, mode)
        frames.append(frame.set_index("time"))
        note[mode] = made_from
    lines = pd.concat(frames, axis=1).sort_index().reset_index()
    return lines[store.COLUMNS], note


def history(
    underlying: str, first: date, last: date, mode: str = "auto", minutes: int = 1
) -> dict[str, Any]:
    """The kept days between two dates for the chart, each on candles of `minutes`.

    A candle carries the value of its last minute and the time it starts, as on
    the page. Days that were looked at and left out come back with their reason.
    """
    notes = store.day_notes(underlying)
    rows = store.load(underlying, first, last)
    out: list[dict[str, Any]] = []
    missing: dict[str, str] = {}
    by_day = dict(tuple(rows.groupby((rows["time"] + 19_800) // 86_400))) if len(rows) else {}
    day = first
    while day <= last:
        note = notes.get(day.isoformat())
        kept = by_day.get((day - date(1970, 1, 1)).days)
        if note is not None and "missing" in note:
            missing[day.isoformat()] = str(note["missing"])
        elif note is not None and kept is not None:
            out.append(_day_answer(day, note, kept, mode, minutes))
        day += timedelta(days=1)
    return {"underlying": underlying.strip().upper(), "days": out, "missing": missing}


def _day_answer(
    day: date, note: dict[str, Any], kept: pd.DataFrame, mode: str, minutes: int
) -> dict[str, Any]:
    stamps = [int(t) for t in kept["time"]]
    picks = candle_picks([datetime.fromtimestamp(t, IST) for t in stamps], minutes)

    def picked(column: str) -> list[float | None]:
        # On an expiry day the options end before the session does: the last reading stands.
        values = kept[column].ffill().tolist()
        return [None if values[at] != values[at] else round(values[at], 2) for _, at in picks]

    made_from = note[mode]
    return {
        "date": day.isoformat(),
        "expiry": note["expiry"],
        "atm": made_from["atm"],
        "low": made_from["low"],
        "high": made_from["high"],
        "avg_ce_vega": made_from["ce"],
        "avg_pe_vega": made_from["pe"],
        "time": [stamps[label] for label, _ in picks],
        "ce": picked(f"ce_{mode}"),
        "pe": picked(f"pe_{mode}"),
    }
