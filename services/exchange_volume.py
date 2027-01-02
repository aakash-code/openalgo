"""Volume read from ticks, made exact with the exchange's one-minute candles (fork).

Ticks alone cannot give a minute's volume exactly. The feed sends the day's
running total several times a second, so trades at the turn of a minute count
in the next one, and what trades while a contract is not being followed is in
no tick at all. On 31-Dec-2026 and 1-Jan-2027 the ticks of NIFTY's and
BANKNIFTY's contracts held 95% and 97% of the volume the exchange reported.

So once a minute is over, its volume is the exchange's, from the candles
OpenAlgo keeps: the minute collector's (services/minute_collector.py), else the
options store's (services/options_store_service.py). No request is made here.
The ticks say how that volume was split, between the seconds of the minute or
between buyers and sellers, and volume no tick explains is given to neither.

The minute still running, a minute the collector missed, and a contract whose
candles are not kept, stay as the ticks have them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytz

from database import ticks_store
from services import minute_collector, options_store_service

IST = pytz.timezone("Asia/Kolkata")
_IST_SECONDS = 19_800
_DAY_SECONDS = 86_400
_OPENS = 33_300  # 09:15, where the collector's day starts
# Ticks of a contract after which its first candle is settled (with_first_trades).
_SETTLED_AFTER = 3600
_EPOCH = datetime(1970, 1, 1)
# DuckDB's time_bucket counts from here, and the tick bars are cut with it.
_BUCKET_ORIGIN = 946_857_600  # Monday 3-Jan-2000, 00:00 UTC
_CANDLE = ["timestamp", "open", "high", "low", "close", "volume"]
_BAR = [*_CANDLE, "oi"]

# One contract's {minute, IST wall clock: (bought, sold, unplaced)}
Minutes = dict[datetime, tuple[int, int, int]]


@dataclass(frozen=True)
class Known:
    """One contract's candles of a day as the exchange reported them.

    `candles` has the columns of _CANDLE, `timestamp` being the epoch second the
    minute starts at. A minute from `start` and before `until` that has no candle
    is one the contract did not trade in, unless it is in `missed`. `live` ones
    were read while the market ran (with_first_trades).
    """

    candles: pd.DataFrame
    start: int
    until: int
    missed: frozenset[int] = frozenset()
    live: bool = False


def known_minutes(
    symbols: Sequence[str], exchange: str, day: date, now: datetime | None = None
) -> dict[str, Known]:
    """What is kept of each contract's day. One of which nothing is kept is left out.

    Args:
        now: the time to answer for, for tests. Today is known up to the last
            finished minute, which the collector may still be waiting for.
    """
    now = now or datetime.now(IST)
    start = int(IST.localize(datetime(day.year, day.month, day.day)).timestamp())
    out: dict[str, Known] = {}
    if exchange.upper() == minute_collector.EXCHANGE:
        out = _from_collector(symbols, day, start, now)
    rest = [s for s in symbols if s not in out]
    for symbol, candles in options_store_service.day_frames(rest, exchange, day).items():
        # A day downloaded before its session ended says nothing of what came after.
        until = start + _DAY_SECONDS if candles is None else int(candles["timestamp"].iloc[-1]) + 60
        out[symbol] = Known(_by_epoch(candles), start, until)
    return out


def _from_collector(
    symbols: Sequence[str], day: date, start: int, now: datetime
) -> dict[str, Known]:
    """The collector's candles, known no further than the minutes it asked for."""
    until = start + _OPENS + 60 * (minute_collector.session_minutes(day) or 0)
    out = {}
    if day == now.date():
        finished = min(until, int(now.timestamp()) // 60 * 60 - 60)
        for symbol in symbols:
            collected = minute_collector.collected_today(symbol, now)
            if collected is not None:
                missed, candles = collected
                gaps = frozenset(missed)
                out[symbol] = Known(_by_epoch(candles), start, finished, gaps, live=True)
    rest = [s for s in symbols if s not in out]
    kept = minute_collector.finished_day_candles(rest, day) if rest else {}
    for symbol, candles in kept.items():
        out[symbol] = Known(_by_epoch(candles), start, until, live=True)
    return out


def _by_epoch(candles: pd.DataFrame | None) -> pd.DataFrame:
    """Candles with their minute as a `timestamp` column, however they were kept."""
    if candles is None:
        return pd.DataFrame({name: pd.Series(dtype="int64") for name in _CANDLE})
    if "timestamp" in candles:
        return candles[_CANDLE].astype({"timestamp": "int64"})
    values = {name: candles[name].to_numpy() for name in _CANDLE[1:]}
    return pd.DataFrame({"timestamp": pd.DatetimeIndex(candles.index).as_unit("s").asi8, **values})


def with_first_trades(known: Known, totals: dict[int, int], symbol: str) -> Known:
    """Live candles with the trades the contract's first one of the day lacks.

    The broker's live candles leave out what a contract traded before its feed
    first sent it: on 23-Dec-2026 to 1-Jan-2027, 5,920 of 10,561 first candles
    were short, and 4 of 1.3 million later ones. So where the exchange's total of
    the day so far is ahead of the candles, the first one lacks the difference.
    A total trails the candles by what traded after the minute's last tick, so the
    largest difference of the first hour is the right one: within 1% after a
    minute, and mostly to the last unit within half an hour.

    A future's total also counts its spread trades (one month against the next),
    which are in no candle: on 24-Dec-2026 they were nearly as much as the rest of
    NIFTY's day. So a future is read in the minute of its first candle only.

    Args:
        totals: the highest total the ticks of each minute carried, by the epoch
            second the minute starts at.
    """
    by_minute = np.array(sorted(totals.items()), dtype=np.int64).reshape(-1, 2)
    minutes, reported = by_minute[:, 0], by_minute[:, 1]
    stamps = known.candles["timestamp"].to_numpy()
    volume = known.candles["volume"].to_numpy(dtype=np.int64, copy=True)
    # The last candle at or before each total's minute: -1 when it is before the first one.
    candle = np.searchsorted(stamps, minutes, side="right") - 1
    # What traded in a missed minute is in every total after it.
    until = min(known.missed, default=known.until)
    # A total above a later one is the day before's, sent again at the open.
    lowest_from_here = np.minimum.accumulate(reported[::-1])[::-1]
    usable = (candle >= 0) & (minutes < until) & (reported <= lowest_from_here)
    if not usable.any():
        return known
    if symbol.endswith("FUT"):
        usable &= minutes == stamps[0]
    else:
        usable &= minutes < minutes[usable][0] + _SETTLED_AFTER
    ahead = reported[usable] - volume.cumsum()[candle[usable]]
    lacking = ahead.max(initial=0)
    if not lacking:
        return known
    volume[0] += lacking
    return replace(known, candles=known.candles.assign(volume=volume))


def settle_trades(
    trades: dict[str, Minutes], known: dict[str, Known], totals: dict[str, dict[int, int]]
) -> dict[str, Minutes]:
    """Each contract's trades with every finished minute adding up to the exchange's volume.

    Args:
        totals: each contract's `totals`, as with_first_trades takes them.
    """
    out = {}
    for symbol, minutes in trades.items():
        one = known.get(symbol)
        if one is not None and one.live:
            one = with_first_trades(one, totals.get(symbol, {}), symbol)
        out[symbol] = minutes if one is None else _settle(minutes, one)
    return out


def _clock(stamp: int) -> datetime:
    return _EPOCH + timedelta(seconds=int(stamp) + _IST_SECONDS)


def _settle(minutes: Minutes, known: Known) -> Minutes:
    first, until = _clock(known.start), _clock(known.until)
    missed = {_clock(stamp) for stamp in known.missed}
    out = {m: sides for m, sides in minutes.items() if not first <= m < until or m in missed}
    for stamp, volume in zip(known.candles["timestamp"], known.candles["volume"], strict=True):
        minute = _clock(stamp)
        if volume > 0:
            out[minute] = _share(*minutes.get(minute, (0, 0, 0)), int(volume))
    return out


def _share(bought: int, sold: int, unplaced: int, volume: int) -> tuple[int, int, int]:
    """The sides of a minute of `volume`, from what its ticks showed."""
    seen = bought + sold + unplaced
    if seen > volume:
        bought, sold = bought * volume // seen, sold * volume // seen
    return bought, sold, volume - bought - sold


def tick_bars(
    symbol: str, exchange: str, interval: str, start: int | None, end: int | None
) -> pd.DataFrame:
    """The tick store's bars with the exchange's volume, and its candle where no tick was kept."""
    seconds = ticks_store._interval_seconds(interval)
    of_minutes = seconds % 60 == 0
    # An index has no volume, and bars of 45 or 90 seconds cannot be told from whole minutes.
    if exchange.upper().endswith("_INDEX") or not (of_minutes or 60 % seconds == 0):
        return ticks_store.get_ohlcv(symbol, exchange, interval, start, end)[_BAR]
    bars = ticks_store.get_ohlcv(symbol, exchange, "1m" if of_minutes else interval, start, end)
    if bars.empty:
        return bars[_BAR]
    minute = bars["timestamp"] // 60 * 60
    totals = bars.groupby(minute)["total"].max().to_dict()
    known = [
        with_first_trades(one, totals, symbol) if one.live else one
        for day in sorted({_clock(stamp).date() for stamp in minute.unique()})
        for one in known_minutes([symbol], exchange, day).values()
    ]
    for one in known:
        if of_minutes:
            bars = _with_unseen(bars, one.candles, start, end)
        bars = _with_volume(bars, one)
    return _added_up(bars[_BAR], seconds) if seconds > 60 else bars[_BAR]


def _with_unseen(
    bars: pd.DataFrame, candles: pd.DataFrame, start: int | None, end: int | None
) -> pd.DataFrame:
    """One-minute bars with the exchange's candle for each minute no tick was kept of."""
    stamps = candles["timestamp"]
    wanted = (stamps >= (start or 0)) & (candles["volume"] > 0) & ~stamps.isin(bars["timestamp"])
    if end is not None:
        wanted &= stamps <= end
    if not wanted.any():
        return bars
    bars = pd.concat([bars, candles[wanted]], ignore_index=True)
    bars = bars.sort_values("timestamp", ignore_index=True)
    # The exchange's candle has no open interest: it stands until the next tick changes it.
    return bars.assign(oi=bars["oi"].ffill().bfill().astype("int64"))


def _with_volume(bars: pd.DataFrame, known: Known) -> pd.DataFrame:
    """Bars of a minute or less, each known minute's adding up to the exchange's volume."""
    minute = bars["timestamp"] // 60 * 60
    exact = minute.map(known.candles.set_index("timestamp")["volume"])
    empty = (minute >= known.start) & (minute < known.until) & ~minute.isin(known.missed)
    exact = exact.where(exact.notna() | ~empty, 0)
    seen = bars.groupby(minute)["volume"].transform("sum")
    last = ~minute.duplicated(keep="last")
    # Shared out as the ticks show, and rounded as a running total: the bars add up exactly.
    running = bars.groupby(minute)["volume"].cumsum() * exact / seen.where(seen > 0)
    running = running.round().where(~last, exact).fillna(0)
    shared = running.groupby(minute).diff().fillna(running)
    return bars.assign(volume=shared.where(exact.notna(), bars["volume"]).astype("int64"))


def _added_up(minutes: pd.DataFrame, seconds: int) -> pd.DataFrame:
    """Bars of several minutes, from one-minute bars, cut where the tick store cuts them."""
    start = _BUCKET_ORIGIN + (minutes["timestamp"] - _BUCKET_ORIGIN) // seconds * seconds
    bars = minutes.groupby(start).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        oi=("oi", "last"),
    )
    return bars.reset_index()
