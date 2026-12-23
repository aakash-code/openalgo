"""Premium Decay worked out by OpenAlgo from the broker's one-minute candles (fork).

The call premiums and the put premiums of the strikes around ATM, added up
minute by minute. The strikes are chosen by StockMojo's rule
(services/stockmojo_premium_decay.py: the future of the same expiry, else a
synthetic one, else the nearest future, else the spot; the lower strike on a
tie), and the answer has the shape that module gives, so the page draws either.

A contract keeps its last price through minutes it does not trade in, and
starts from the previous session's close when it has not traded yet, as the
vega lines do (services/vega_basis.py). Longer timeframes hold the chosen
session only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any

import pandas as pd

from services import fno_calendar, listed_strikes, vega_basis
from services import vega_analysis_service as vega
from services.option_symbol_service import (
    construct_option_symbol,
    find_near_month_futures,
)
from services.stockmojo_premium_decay import (
    CALL,
    PUT,
    DecayRequest,
    StrikeChoice,
    StrikePick,
    pick_strikes,
)
from services.stockmojo_service import candle_picks

SIDES = {CALL: "CE", PUT: "PE"}
# Strikes either side of the spot read to find a weekly expiry's synthetic
# future: the three whose call and put are closest are always beside it.
SYNTHETIC_REACH = 5
STAMP = "%Y-%m-%d %H:%M:%S"
Leg = tuple[float, int]


@dataclass(frozen=True)
class _Session:
    """One underlying, expiry and day, with the frames already read for it."""

    underlying: str
    expiry: str
    day: date
    today: date
    api_key: str
    frames: dict[str, pd.DataFrame | None]

    @property
    def exchange(self) -> str:
        return fno_calendar.options_exchange(self.underlying)

    def symbol(self, leg: Leg) -> str:
        return str(construct_option_symbol(self.underlying, self.expiry, leg[0], SIDES[leg[1]]))

    def read(self, names: Sequence[tuple[str, str]]) -> None:
        """Read the candles of (symbol, exchange) pairs not read yet, side by side."""
        wanted = [(s, s, e) for s, e in dict.fromkeys(names) if s not in self.frames]
        day = self.day.isoformat()
        fetched = vega._history_many(wanted, "1m", day, day, self.api_key, True) if wanted else {}
        for symbol, frame in fetched.items():
            self.frames[symbol] = vega._one_day(frame, self.day)

    def catch_up(self) -> None:
        """Add the minute in progress, so contracts read at different times agree."""
        index = fno_calendar.quote_exchange(self.underlying)
        frames = {
            (s, index if s == self.underlying else self.exchange): f for s, f in self.frames.items()
        }
        live = vega.with_live_minute(frames, "1m", self.day, self.exchange, self.api_key)
        self.frames.update({symbol: frame for (symbol, _), frame in live.items()})

    def last(self, symbol: str | None) -> float:
        frame = self.frames.get(symbol) if symbol else None
        return 0.0 if frame is None else float(frame["close"].iloc[-1])


def _choose(
    session: _Session, listed: list[float], choice: StrikeChoice
) -> tuple[StrikePick, str | None]:
    """The strikes of StockMojo's rule and the future it centred on, if it was a real one."""
    name, exchange = session.underlying, session.exchange
    spot_exchange = fno_calendar.quote_exchange(name)
    same = vega_basis.same_expiry_future(name, exchange, session.expiry, session.today)
    nearest = find_near_month_futures(name, exchange) if same is None else None
    near = nearest["symbol"] if nearest else None
    futures = [(s, exchange) for s in (same, near) if s]
    session.read([(name, spot_exchange), *futures])
    spot = session.last(name)
    rows: list[list[Any]] = [[1, 0, 0, spot, 0, 0]]
    if session.last(same) > 0:
        rows.append([2, 0, 0, session.last(same), 0, 1])
        beside: list[float] = []
    else:
        rows.append([2, 0, 0, session.last(near), 0, 2])
        at = min(range(len(listed)), key=lambda i: abs(listed[i] - spot))
        beside = listed[max(0, at - SYNTHETIC_REACH) : at + SYNTHETIC_REACH + 1]
        session.read([(session.symbol((k, side)), exchange) for k in beside for side in SIDES])
    for strike in listed:
        for side in SIDES:
            price = session.last(session.symbol((strike, side))) if strike in beside else 0.0
            rows.append([side, 0, 0, price, strike, 1])
    is_index = vega_basis.is_index(spot_exchange)
    pick = pick_strikes(rows, 0, 1, None, is_index, choice)
    return pick, same if session.last(same) > 0 else None


def _legs(req: DecayRequest, pick: StrikePick) -> list[Leg]:
    if req.keep and req.day is None:
        return list(zip(*req.keep, strict=True))
    if not pick.sent:
        return [(k, side) for k in pick.strike_list for side in SIDES]
    return list(zip(pick.sent, pick.kinds, strict=True))


def _totals(
    session: _Session, legs: list[Leg]
) -> tuple[list[datetime], dict[int, list[float]], dict[int, float], list[str]]:
    """The session's minutes, each side's total premium and its total at the day's open.

    Last, the contracts that joined late: no trade at the open and no close the
    day before, so a total leaves them out until they first trade.
    """
    names = {leg: session.symbol(leg) for leg in legs}
    frames = {s: session.frames.get(s) for s in names.values()}
    traded = [f for f in frames.values() if f is not None]
    if not traded:
        raise fno_calendar.NotListed(
            f"No option prices for {session.underlying} on {session.day:%d %b %Y}."
        )
    times = sorted(set().union(*(f.index for f in traded)))
    opening = times[0]
    late = vega_basis.untraded_at_open(frames, opening)
    before = vega_basis.previous_closes(
        late, session.exchange, session.day, session.today, session.api_key
    )
    totals, opens = {}, {}
    for side in SIDES:
        total, at_open = pd.Series(0.0, index=times), 0.0
        for leg in (one for one in legs if one[1] == side):
            symbol = names[leg]
            frame = vega_basis.with_opening(frames[symbol], opening, before.get(symbol))
            if frame is None:
                continue
            total += frame["close"].reindex(times).ffill().fillna(0.0)
            raw = frames[symbol]
            first = raw["open"].iloc[0] if raw is not None and symbol not in late else None
            at_open += float(first if first is not None else before.get(symbol, 0.0))
        totals[side] = [round(v, 2) for v in total]
        opens[side] = round(at_open, 2)
    return times, totals, opens, [s for s in late if s not in before]


def _future_line(
    session: _Session, future: str | None, atm: float | None, times: list[datetime]
) -> list[float | None]:
    """The future the strikes are centred on, or the synthetic one of the ATM strike."""
    if future:
        closes = session.frames[future]["close"].reindex(times).ffill()  # type: ignore[index]  # _choose read it
        return [None if pd.isna(v) else float(v) for v in closes]
    if atm is None:
        return [None] * len(times)
    session.read([(session.symbol((atm, side)), session.exchange) for side in SIDES])
    call, put = (session.frames.get(session.symbol((atm, side))) for side in SIDES)
    if call is None or put is None:
        return [None] * len(times)
    line = atm + call["close"].reindex(times).ffill() - put["close"].reindex(times).ffill()
    return [None if pd.isna(v) else round(float(v), 2) for v in line]


def premium_decay(req: DecayRequest, now: datetime, api_key: str) -> dict[str, Any]:
    """The asked day, or live: today, else the last session the broker has prices for.

    When the last session is missing the one before it is given, with the
    missing day in ``missing_day`` so the page can say so. Raises as `_one_session`.
    """
    days = [] if req.day else fno_calendar.last_days(now)
    if not days:
        return _one_session(req, now, api_key)
    refused = None
    if not fno_calendar.known_missing(req.underlying, days[0]):
        try:
            return _one_session(req, now, api_key)
        except vega_basis.PricesRefused as why:
            refused = why
    try:
        older = _one_session(replace(req, day=days[1]), now, api_key)
    except (vega_basis.PricesRefused, fno_calendar.NotListed) as why:
        raise (refused or why) from None
    fno_calendar.note_missing(req.underlying, days[0])
    return older | {"live": True, "missing_day": days[0].isoformat()}


def _one_session(req: DecayRequest, now: datetime, api_key: str) -> dict[str, Any]:
    """One session's call and put premium totals, in the Premium Decay page's shape.

    Raises:
        fno_calendar.NotListed: no such expiry, or no prices for that session.
        vega_basis.PricesRefused: the broker did not answer for some of them.
    """
    name = req.underlying.upper()
    today = now.date()
    day = req.day or fno_calendar.live_session(now)
    fno_calendar.require_session(day, now)
    expiry = fno_calendar.pick_expiry(name, req.expiry, day, today)
    code = f"{expiry:%d%b%y}".upper()
    session = _Session(name, code, day, today, api_key, {})
    listed = listed_strikes.on_day(
        fno_calendar.strikes(name, expiry, day),
        name,
        fno_calendar.options_exchange(name),
        expiry,
        day,
        today,
    )
    if not listed:
        raise fno_calendar.NotListed(f"No strikes are listed for {name} {expiry:%d %b %Y}.")
    pick, future = _choose(session, listed, StrikeChoice(req.width, req.centre_strike))
    legs = _legs(req, pick)
    session.read([(session.symbol(leg), session.exchange) for leg in legs])
    session.catch_up()
    times, totals, opens, unpriced = _totals(session, legs)
    line = _future_line(session, future, pick.atm, times)
    first = [totals[side][0] for side in SIDES]
    picks = candle_picks(times, req.timeframe)
    chosen = sorted({strike for strike, _ in legs})
    atm = pick.atm
    if atm is not None and not chosen[0] <= atm <= chosen[-1]:
        atm = chosen[len(chosen) // 2]
    is_index = vega_basis.is_index(fno_calendar.quote_exchange(name))
    return {
        "time": [times[label].strftime(STAMP) for label, _ in picks],
        "call": [totals[CALL][at] for _, at in picks],
        "put": [totals[PUT][at] for _, at in picks],
        "future": [line[at] for _, at in picks],
        "day_open": {day.isoformat(): [opens[side] for side in SIDES]},
        "first_close": {day.isoformat(): first},
        "data_time": times[-1].strftime(STAMP),
        "underlying": name,
        "live": req.day is None,
        "date": day.isoformat(),
        "expiry": expiry.isoformat(),
        "timeframe": req.timeframe,
        "atm": atm,
        "range": [chosen[0], chosen[-1]],
        "strike_list": list(pick.strike_list),
        "strikes": [strike for strike, _ in legs],
        "instruments": [side for _, side in legs],
        "unpriced": unpriced,
        "spot": session.last(name) or None if is_index else None,
        "source": "own",
    }
