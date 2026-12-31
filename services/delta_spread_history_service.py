"""Delta Spreads on a past day: the spreads the live rules would have picked, and how they went.

For a chosen day and time the option chain at that moment is rebuilt from what
OpenAlgo has already stored, then handed to the live picker
(``delta_spread_service.build_pair``) unchanged, so a past pick follows exactly
the rules of the morning panel.

Where the chain comes from, best first:

- the tick lake (``database.ticks_store``): the last tick of every option at or
  before the time, with the best bid and ask, so the live bid-ask check applies;
- Historify 1-minute bars: the close of the last bar finished by that time and
  the volume traded so far. Bars carry no bid or ask, so that check is skipped.

Neither store keeps the broker's Greeks, so delta is worked out with Black-76
off the forward from the call-put parity at the strike where the two prices
are closest. That needs no index price, which Historify often lacks for older
days. A tick that does carry a delta keeps it.

The replay follows both legs minute by minute from the pick to 15:25 (or the
expiry close) and reports the profit or loss of one lot after charges.

Only data already on this server is read: nothing here calls the broker.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytz

from services import delta_spread_service as live
from utils.logging import get_logger
from utils.keyed_locks import KeyedLocks, LockBusy
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
SESSION_OPEN = time(9, 15)
REPLAY_END = time(15, 25)
EXPIRY_CLOSE = time(15, 30)
MIN_STRIKES = 20
# The live job trades the nearest expiry: a weekly where the index has one, else
# the monthly. A day whose store lacks that expiry cannot be picked honestly, so
# an expiry further out than the index's cycle is never used in its place.
WEEKLY_UNDERLYINGS = ("NIFTY", "SENSEX")
# 9, not 7: a holiday moves an expiry a day earlier, and on that expiry day the
# next weekly is then 8 days away (23 Nov 2026 rolled to 1 Dec 2026).
WEEKLY_DAYS = 9
MONTHLY_DAYS = 35
MAX_DAYS_LISTED = 400
BROKERAGE_PER_ORDER = Decimal("20")
_SYMBOL = re.compile(r"^([A-Z&-]+?)(\d{2}[A-Z]{3}\d{2})(\d+(?:\.\d+)?)(CE|PE)$")

_frames: LockedTTLCache = LockedTTLCache(maxsize=8, ttl=900)
_days: LockedTTLCache = LockedTTLCache(maxsize=16, ttl=600)


class HistoryError(live.DeltaSpreadError):
    """A past pick that cannot be made, with a sentence a trader can act on.

    missing: the store lacks the prices, so downloading them from the broker
    (``start_download``) may make the pick possible.
    """

    def __init__(self, message: str, code: int = 400, missing: bool = False):
        super().__init__(message, code)
        self.missing = missing


@dataclass(frozen=True)
class OptionName:
    underlying: str
    expiry: date
    strike: float
    side: str


@dataclass
class Quote:
    """One option at the pick time, from either store."""

    symbol: str
    strike: float
    side: str
    ltp: float
    volume: float
    bid: float = 0.0
    ask: float = 0.0
    delta: float | None = None
    iv: float | None = None
    ts: int | None = None  # epoch seconds of the price, from ticks


def parse_name(symbol: str) -> OptionName | None:
    """NIFTY08DEC2625900CE -> its parts; None for a future or anything else."""
    m = _SYMBOL.match(symbol or "")
    if not m:
        return None
    base, code, strike, side = m.groups()
    try:
        exp = datetime.strptime(code.title(), "%d%b%y").date()
    except ValueError:
        return None
    return OptionName(base, exp, float(strike), side)


# Weekly expiry weekday since SEBI's September 2025 change (Monday is 0).
WEEKLY_WEEKDAY = {"NIFTY": 1, "SENSEX": 3}
WEEKLY_RULE_FROM = date(2025, 9, 1)


def weekly_expiry(underlying: str, day: date) -> date | None:
    """The weekly expiry the live job trades on the day, from the exchange calendar.

    The weekday's contract, moved to the trading day before when it falls on a
    holiday; on the expiry day itself, the next one. None before the current
    weekday rule, where the stored expiries are used instead.
    """
    from utils.trading_calendar import is_trading_day

    weekday = WEEKLY_WEEKDAY.get(underlying)
    if weekday is None or day < WEEKLY_RULE_FROM:
        return None
    nominal = day - timedelta(days=day.weekday()) + timedelta(days=weekday)
    for _ in range(4):
        moved = nominal
        while not is_trading_day(moved):
            moved -= timedelta(days=1)
        if moved > day:
            return moved
        nominal += timedelta(days=7)
    return None


def pick_expiry(expiries: set[date], day: date, underlying: str = "NIFTY") -> date | None:
    """The expiry the live job would trade on the day, when the store holds it.

    Weekly indices follow the exchange calendar: a store missing that week's
    contracts gives None, never a later expiry in its place. Others take the
    nearest stored expiry after the day within their monthly cycle; on expiry
    day itself that is the next one, as the live job rolls.
    """
    expected = weekly_expiry(underlying, day)
    if expected is not None:
        return expected if expected in expiries else None
    horizon = WEEKLY_DAYS if underlying in WEEKLY_UNDERLYINGS else MONTHLY_DAYS
    later = sorted(e for e in expiries if day < e <= day + timedelta(days=horizon))
    return later[0] if later else None


# A tick older than this at the pick time is treated as missing: the recorder
# had stopped (outages of up to 90 minutes were seen in Nov-Dec 2026), and the
# last tick before a gap is not the price at the pick time.
TICK_FRESH_SECONDS = 60
# A replay stretch with no price for longer than this is reported, not hidden.
REPLAY_GAP_SECONDS = 300
TICK_STALE_SECONDS = 300


def _fresh(q: Quote, at_epoch: int | None, seconds: int) -> bool:
    return at_epoch is None or q.ts is None or q.ts >= at_epoch - seconds


def choose_source(
    ticks: list[Quote],
    bars: list[Quote],
    day: date,
    underlying: str = "NIFTY",
    at_epoch: int | None = None,
) -> tuple[list[Quote], str, date | None]:
    """The quotes of the expiry the live rules would trade.

    1-minute bars come first: they are the exchange's own record, while the
    tick recorder samples the feed and can stop. Bid and ask are taken from a
    tick only when it is fresh at the pick time. Ticks alone are used when no
    bars cover the expiry, and only while the recorder was running then.

    The expiry is chosen from both stores together: on an expiry day the tick
    recorder may hold only the expiring contracts while the bars hold the next
    expiry, which is the one the live job rolls to.
    """
    expiry = pick_expiry(
        {n.expiry for q in ticks + bars if (n := parse_name(q.symbol))}, day, underlying
    )
    if expiry is None:
        return [], "", None

    def of_expiry(quotes: list[Quote]) -> list[Quote]:
        return [q for q in quotes if (n := parse_name(q.symbol)) and n.expiry == expiry]

    mine_bars, mine_ticks = of_expiry(bars), of_expiry(ticks)
    if len(mine_bars) >= MIN_STRIKES:
        book = {q.symbol: q for q in mine_ticks if _fresh(q, at_epoch, TICK_FRESH_SECONDS)}
        for q in mine_bars:
            t = book.get(q.symbol)
            if t is not None:
                q.bid, q.ask = t.bid, t.ask
        return mine_bars, "bars", expiry
    running = sum(_fresh(q, at_epoch, TICK_FRESH_SECONDS) for q in mine_ticks) >= MIN_STRIKES
    usable = [q for q in mine_ticks if _fresh(q, at_epoch, TICK_STALE_SECONDS)]
    if running and len(usable) >= MIN_STRIKES:
        return usable, "ticks", expiry
    return [], "", None


def parity_forward(quotes: list[Quote]) -> float | None:
    """Forward from the strike where call and put prices are closest: K + C - P."""
    calls = {q.strike: q.ltp for q in quotes if q.side == "CE" and q.ltp > 0}
    puts = {q.strike: q.ltp for q in quotes if q.side == "PE" and q.ltp > 0}
    both = sorted(set(calls) & set(puts), key=lambda k: abs(calls[k] - puts[k]))
    if not both:
        return None
    k = both[0]
    return k + calls[k] - puts[k]


def years_between(at: datetime, expiry: date) -> float:
    """Calendar years from a moment to the expiry close, never zero."""
    close = datetime.combine(expiry, EXPIRY_CLOSE)
    return max((close - at).total_seconds() / (365.0 * 86400), 1e-4)


def black76_delta(
    price: float, forward: float, strike: float, years: float, side: str
) -> tuple[float | None, float | None]:
    """(delta, iv in percent) from a price, or (None, None) when IV cannot be solved."""
    from opengreeks.black76 import delta as black_delta
    from opengreeks.black76 import implied_volatility as black_iv

    flag = "c" if side == "CE" else "p"
    if price <= 0 or forward <= 0 or years <= 0:
        return None, None
    try:
        iv = float(black_iv(price, forward, strike, 0.0, years, flag))
        d = float(black_delta(flag, forward, strike, years, 0.0, iv))
    except (ValueError, ArithmeticError):
        return None, None
    if not (math.isfinite(iv) and iv > 0 and math.isfinite(d)):
        return None, None
    return d, round(iv * 100, 2)


def build_chain(
    quotes: list[Quote], at: datetime, expiry: date, lotsize: int
) -> tuple[list[dict], float | None]:
    """The chain in the live picker's shape, with delta filled where the store had none."""
    forward = parity_forward(quotes)
    years = years_between(at, expiry)
    rows: dict[float, dict[str, Any]] = {}
    for q in quotes:
        d, iv = q.delta, q.iv
        if d is None and forward:
            d, iv = black76_delta(q.ltp, forward, q.strike, years, q.side)
        leg = {
            "symbol": q.symbol,
            "ltp": q.ltp,
            "bid": q.bid,
            "ask": q.ask,
            "volume": q.volume,
            "delta": d,
            "implied_volatility": iv,
            "lotsize": lotsize,
        }
        rows.setdefault(q.strike, {"strike": q.strike})["ce" if q.side == "CE" else "pe"] = leg
    return [rows[k] for k in sorted(rows)], forward


def replay(pair: dict, series: dict[str, list[tuple[int, float]]], lotsize: int) -> dict | None:
    """Minute-by-minute profit of one lot of a ready pair, gross and after charges at the end.

    series: symbol -> [(epoch seconds, close)] from the pick onward.
    """
    if pair.get("status") != "ready":
        return None
    short, hedge = pair["short"]["symbol"], pair["hedge"]["symbol"]
    hedge_at = dict(series.get(hedge) or [])
    points, last_hedge = [], None
    for ts, short_px in series.get(short) or []:
        last_hedge = hedge_at.get(ts, last_hedge)
        if last_hedge is None:
            continue
        value = short_px - last_hedge
        points.append(
            {"t": ts, "value": round(value, 2), "pnl": round((pair["credit"] - value) * lotsize, 2)}
        )
    if not points:
        return None
    end = points[-1]
    gap = max(
        (
            {"from": a["t"], "to": b["t"]}
            for a, b in zip(points, points[1:], strict=False)
            if b["t"] - a["t"] > REPLAY_GAP_SECONDS
        ),
        key=lambda g: g["to"] - g["from"],
        default=None,
    )
    best = max(points, key=lambda p: p["pnl"])
    worst = min(points, key=lambda p: p["pnl"])
    cost = _round_trip_charges(
        pair,
        opened=_ist_day(points[0]["t"]),
        closed=_ist_day(end["t"]),
        short_close=series[short][-1][1],
        hedge_close=last_hedge or 0.0,
        lotsize=lotsize,
    )
    return {
        "points": points,
        "exit_time": end["t"],
        "exit_value": end["value"],
        "gross_pnl": end["pnl"],
        "charges": cost,
        "net_pnl": round(end["pnl"] - cost, 2),
        "best": {"t": best["t"], "pnl": best["pnl"]},
        "worst": {"t": worst["t"], "pnl": worst["pnl"]},
        "gap": gap,
    }


def _ist_day(epoch: int) -> date:
    return datetime.fromtimestamp(epoch, IST).date()


def _round_trip_charges(
    pair: dict,
    *,
    opened: date,
    closed: date,
    short_close: float,
    hedge_close: float,
    lotsize: int,
) -> float:
    """What the four fills are charged, each at the rates of its own day."""
    from sandbox.charges import classify_segment, compute_charges

    exchange = "BFO" if pair["short"]["symbol"].startswith(("SENSEX", "BANKEX")) else "NFO"
    seg = classify_segment(exchange, "NRML", pair["short"]["symbol"])
    fills = (
        ("SELL", pair["short"]["ltp"], pair["short"]["symbol"], opened),
        ("BUY", pair["hedge"]["ltp"], pair["hedge"]["symbol"], opened),
        ("BUY", short_close, pair["short"]["symbol"], closed),
        ("SELL", hedge_close, pair["hedge"]["symbol"], closed),
    )
    total = Decimal("0")
    for action, px, symbol, day in fills:
        value = Decimal(str(round(px * lotsize, 2)))
        total += compute_charges(
            seg,
            exchange,
            action,
            value,
            BROKERAGE_PER_ORDER,
            Decimal("0"),
            on=day,
            symbol=symbol,
        ).total
    return float(round(total, 2))


# ---------------------------------------------------------------------------
# Store readers
# ---------------------------------------------------------------------------


def _epoch(day: date, t: time) -> int:
    return int(IST.localize(datetime.combine(day, t)).timestamp())


@contextmanager
def _historify() -> Iterator[Any]:
    from database.historify_db import get_connection

    with get_connection() as conn:
        yield conn


def _bars_for_day(underlying: str, exchange: str, day: date) -> list[tuple[str, int, float, int]]:
    """Every 1-minute option bar of the underlying on the day: (symbol, ts, close, volume)."""
    key = (underlying, exchange, day)
    hit = _frames.get(key)
    if hit is not None:
        return hit
    lo, hi = _epoch(day, SESSION_OPEN), _epoch(day, EXPIRY_CLOSE)
    with _historify() as conn:
        rows = conn.execute(
            "SELECT symbol, timestamp, close, volume FROM market_data "
            "WHERE exchange = ? AND interval = '1m' AND timestamp BETWEEN ? AND ? "
            "AND symbol LIKE ? AND (symbol LIKE '%CE' OR symbol LIKE '%PE') ORDER BY symbol, timestamp",
            [exchange, lo, hi, underlying + "%"],
        ).fetchall()
    out = [
        (s, int(ts), float(c), int(v or 0))
        for s, ts, c, v in rows
        if (n := parse_name(s)) and n.underlying == underlying
    ]
    _frames[key] = out
    return out


def _tick_file(underlying: str, day: date) -> Path | None:
    from database import ticks_store

    folder = Path(ticks_store.data_dir()) / f"date={day.isoformat()}" / f"underlying={underlying}"
    files = sorted(folder.glob("*.parquet")) if folder.is_dir() else []
    return folder if files else None


def _tick_quotes(underlying: str, day: date, at_epoch: int) -> list[Quote]:
    """Last tick of each option at or before the moment, from the tick lake."""

    folder = _tick_file(underlying, day)
    if folder is None:
        return []
    pattern = str(folder / "*.parquet").replace("'", "''")
    sql = (
        "SELECT symbol, arg_max(ltp, t), arg_max(volume, t), arg_max(bid_px_1, t), "
        "arg_max(ask_px_1, t), arg_max(delta, t), arg_max(iv, t), max(t) FROM ("
        "  SELECT symbol, ltp, volume, bid_px_1, ask_px_1, delta, iv, coalesce(ts_exch, ts_recv) AS t"
        f"  FROM read_parquet('{pattern}', union_by_name=true)"
        "  WHERE symbol LIKE '%CE' OR symbol LIKE '%PE') "
        "WHERE t <= ? GROUP BY symbol"
    )
    conn = duckdb.connect()
    try:
        rows = conn.execute(sql, [at_epoch * 1000]).fetchall()
    finally:
        conn.close()
    out = []
    for sym, ltp, vol, bid, ask, d, iv, t in rows:
        n = parse_name(sym)
        if n and n.underlying == underlying and ltp:
            out.append(
                Quote(
                    sym,
                    n.strike,
                    n.side,
                    float(ltp),
                    float(vol or 0),
                    float(bid or 0),
                    float(ask or 0),
                    None if d is None else float(d),
                    None if iv is None else float(iv),
                    int(t) // 1000,
                )
            )
    return out


def _bar_quotes(bars: list[tuple[str, int, float, int]], at_epoch: int) -> list[Quote]:
    """Close of the last bar finished by the moment and the volume traded so far."""
    last: dict[str, float] = {}
    vol: dict[str, int] = {}
    for sym, ts, close, v in bars:
        if ts + 60 <= at_epoch:
            last[sym] = close
            vol[sym] = vol.get(sym, 0) + v
    out = []
    for sym, px in last.items():
        n = parse_name(sym)
        if n:
            out.append(Quote(sym, n.strike, n.side, px, float(vol.get(sym, 0))))
    return out


def _lot_size(underlying: str, expiry: date) -> int:
    """The lot the expiry traded in, not today's lot."""
    # The broker's record of an expired contract carries the lot it traded in;
    # today's master contract only knows the current lot.
    try:
        with _historify() as conn:
            got = conn.execute(
                "SELECT lot_size FROM expired_fno_contracts WHERE expiry_date = ? "
                "AND regexp_matches(openalgo_symbol, ?) AND lot_size > 0 LIMIT 1",
                [expiry, f"^{underlying}[0-9]"],
            ).fetchone()
        if got:
            return int(got[0])
    except duckdb.Error as e:
        logger.debug(f"Delta spreads: no expired-contract lot for {underlying} {expiry}: {e}")
    if underlying == "NIFTY":
        from services.simulator_service import lot_size_for

        return lot_size_for(expiry)
    return _master_lot(underlying, expiry)


def lot_by_expiry(listed: list[tuple[date, int]], expiry: date) -> int | None:
    """The lot of that expiry, else of the listed expiry nearest to it in time.

    The master contract can carry two lots at once while the exchange moves an
    index to a new lot (SENSEX in Dec 2026: 20 up to 31 Dec, 25 from 7 Jan).
    """
    if not listed:
        return None
    return min(listed, key=lambda e: abs((e[0] - expiry).days))[1]


def _master_lot(underlying: str, expiry: date) -> int:
    from database.symbol import SymToken

    rows = (
        SymToken.query.with_entities(SymToken.expiry, SymToken.lotsize)
        .filter(
            SymToken.name == underlying,
            SymToken.instrumenttype.in_(("CE", "PE")),
            SymToken.lotsize > 0,
        )
        .distinct()
        .all()
    )
    listed = []
    for raw, lot in rows:
        try:
            listed.append((datetime.strptime(str(raw), "%d-%b-%y").date(), int(lot)))
        except ValueError:
            continue
    return lot_by_expiry(listed, expiry) or 1


def available_days(underlying: str = "NIFTY") -> list[str]:
    """Past days with enough stored strikes for a pick, newest first."""
    underlying = live.normalise_underlying(underlying)
    hit = _days.get(underlying)
    if hit is not None:
        return hit
    exchange = live._exchange_for(underlying)
    # Historify's catalogue holds each symbol's first and last bar, so the day
    # list costs a few thousand rows instead of a scan of every stored minute.
    with _historify() as conn:
        spans = conn.execute(
            "SELECT symbol, first_timestamp, last_timestamp FROM data_catalog "
            "WHERE exchange = ? AND interval = '1m' AND symbol LIKE ? "
            "AND (symbol LIKE '%CE' OR symbol LIKE '%PE')",
            [exchange, underlying + "%"],
        ).fetchall()
    today = datetime.now(IST).date()
    rows = list(_days_held(spans, today))
    days = {d for d in pickable_days(rows, underlying) if d < today}
    from database import ticks_store

    for d in ticks_store.available_days():
        day = date.fromisoformat(d)
        if day < today and _tick_file(underlying, day):
            days.add(day)
    out = [d.isoformat() for d in sorted(days, reverse=True)[:MAX_DAYS_LISTED]]
    _days[underlying] = out
    return out


def _why_no_pick(
    underlying: str, day: date, at: time, bars: list[tuple[str, int, float, int]]
) -> str:
    """The refusal for a day and time with no pick, naming what the trader can do."""
    when = f"{day:%d %b %Y}"
    near = pick_expiry({n.expiry for s, *_ in bars if (n := parse_name(s))}, day, underlying)
    if not bars or near is None:
        expected = weekly_expiry(underlying, day)
        which = f"{expected:%d %b %Y} expiry" if expected else "expiry"
        return (
            f"OpenAlgo has no stored prices of the {underlying} {which} traded on {when}. "
            "Download them from the broker (Upstox or Dhan), or choose another day."
        )
    first = min(ts for s, ts, *_ in bars if (n := parse_name(s)) and n.expiry == near)
    start = datetime.fromtimestamp(first + 60, IST)
    if start.time() > at:
        return f"Stored {underlying} option prices for {when} start at {start:%H:%M}. Choose a later time."
    return (
        f"Too few {underlying} strikes had traded by {at:%H:%M} on {when} to pick by delta. "
        "Choose a later time."
    )


def _days_held(
    spans: list[tuple[str, int | None, int | None]], today: date
) -> Iterator[tuple[date, str]]:
    """(trading day, symbol) for every trading day inside each symbol's stored span."""
    from utils.trading_calendar import is_trading_day

    trading: dict[date, bool] = {}
    for symbol, first, last in spans:
        if first is None or last is None:
            continue
        d = datetime.fromtimestamp(first, IST).date()
        end = min(datetime.fromtimestamp(last, IST).date(), today)
        while d <= end:
            if d not in trading:
                trading[d] = bool(is_trading_day(d))
            if trading[d]:
                yield d, symbol
            d += timedelta(days=1)


def pickable_days(rows: list[tuple[date, str]], underlying: str) -> set[date]:
    """Days holding calls and puts of the expiry the live job would trade, enough of each.

    Both sides are needed: delta is worked out from the call-put parity forward.
    """
    per_day: dict[date, dict[date, dict[str, int]]] = {}
    for day, symbol in rows:
        n = parse_name(symbol)
        if n and n.underlying == underlying:
            sides = per_day.setdefault(day, {}).setdefault(n.expiry, {"CE": 0, "PE": 0})
            sides[n.side] += 1
    out = set()
    for day, counts in per_day.items():
        expiry = pick_expiry(set(counts), day, underlying)
        if expiry is not None and min(counts[expiry].values()) >= MIN_STRIKES // 2:
            out.add(day)
    return out


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIME = re.compile(r"\d{1,2}:\d{2}")


def _parse_when(day_raw: Any, time_raw: Any) -> tuple[date, time]:
    raw_day = day_raw if isinstance(day_raw, str) else ""
    raw_time = time_raw if isinstance(time_raw, str) else ("09:20" if time_raw is None else "")
    try:
        if not _DATE.fullmatch(raw_day.strip()):
            raise ValueError
        day = date.fromisoformat(raw_day.strip())
    except ValueError:
        raise HistoryError("Choose a date, for example 2026-12-04.", 400) from None
    try:
        if not _TIME.fullmatch(raw_time.strip()):
            raise ValueError
        hh, mm = (int(x) for x in raw_time.strip().split(":"))
        at = time(hh, mm)
    except ValueError:
        raise HistoryError("Enter the time as HH:MM, for example 09:20.", 400) from None
    if day >= datetime.now(IST).date():
        raise HistoryError("Pick a past day. Today's spreads are on the Live tab.", 400)
    from utils.trading_calendar import is_trading_day

    if not is_trading_day(day):
        raise HistoryError(
            f"The market was closed on {day:%a %d %b %Y}. Choose a trading day.", 400
        )
    if not (time(9, 16) <= at <= time(15, 20)):
        raise HistoryError("Choose a time between 09:16 and 15:20.", 400)
    return day, at


def missing_neighbour(chain: list[dict], side: str, leg: dict, band: tuple[float, float]) -> bool:
    """Whether a leg outside its delta band sits next to a strike the store lacks.

    Live, the full chain is there and a strike outside the band is picked only
    when none falls inside. From the store, an option nobody downloaded looks
    the same as one that does not exist, so the next strike towards the target
    delta must be stored before an out-of-band leg is trusted.
    """
    d = abs(leg.get("delta") or 0.0)
    if band[0] <= d <= band[1]:
        return False
    key = "ce" if side == "CE" else "pe"
    # A call's delta rises as the strike falls; a put's as the strike rises.
    towards_higher = (side == "PE") == (d < band[0])
    strikes = sorted(r["strike"] for r in chain)
    beyond = [k for k in strikes if (k > leg["strike"] if towards_higher else k < leg["strike"])]
    if not beyond:
        return True
    near = min(beyond, key=lambda k: abs(k - leg["strike"]))
    row = next(r for r in chain if r["strike"] == near)
    return not (row.get(key) or {}).get("ltp")


def _checked_pair(chain: list[dict], side: str, underlying: str) -> dict:
    targets = live.delta_targets()
    pair = live.build_pair(chain, side, targets)
    if pair.get("status") != "ready":
        return pair
    gaps = [
        name
        for name, band in (("short", targets["short_band"]), ("hedge", targets["hedge_band"]))
        if missing_neighbour(chain, side, pair[name], band)
    ]
    if not gaps:
        return pair
    kind = "calls" if side == "CE" else "puts"
    return {
        "side": side,
        "name": pair.get("name"),
        "status": "missing",
        "message": (
            f"The stored {underlying} {kind} lack the strikes near the "
            f"{' and '.join(f'{targets[g]:.2f}' for g in gaps)} delta, so this "
            "spread would differ from the live pick. Download the day from the broker to fill them."
        ),
    }


def historical_pick(underlying: str, day_raw: Any, time_raw: Any) -> dict:
    """Both spreads the live rules would have picked at that moment, each with its replay."""
    underlying = live.normalise_underlying(underlying)
    exchange = live._exchange_for(underlying)
    day, at = _parse_when(day_raw, time_raw)
    at_epoch = _epoch(day, at)
    bars = _bars_for_day(underlying, exchange, day)
    quotes, source, expiry = choose_source(
        _tick_quotes(underlying, day, at_epoch),
        _bar_quotes(bars, at_epoch),
        day,
        underlying,
        at_epoch,
    )
    if expiry is None:
        raise HistoryError(_why_no_pick(underlying, day, at, bars), 404, missing=True)
    lotsize = _lot_size(underlying, expiry)
    chain, forward = build_chain(quotes, datetime.combine(day, at), expiry, lotsize)
    if forward is None:
        raise HistoryError(
            f"The stored {underlying} prices for {day:%d %b %Y} at {at:%H:%M} hold calls or puts "
            "but not both at one strike, so delta cannot be worked out. Choose a later time or another day.",
            404,
            missing=True,
        )
    pairs = [_checked_pair(chain, "CE", underlying), _checked_pair(chain, "PE", underlying)]
    end_epoch = _epoch(day, REPLAY_END)
    for pair in pairs:
        pair["replay"] = replay(
            pair, _series(pair, bars, underlying, day, at_epoch, end_epoch), lotsize
        )
    return {
        "status": "success",
        "underlying": underlying,
        "exchange": exchange,
        "day": day.isoformat(),
        "picked_at": at.strftime("%H:%M"),
        "expiry": expiry.strftime("%d%b%y").upper(),
        "forward": round(forward, 2) if forward else None,
        "source": source,
        "lotsize": lotsize,
        "pairs": pairs,
        "missing": any(p.get("status") == "missing" for p in pairs),
    }


def _series(
    pair: dict,
    bars: list[tuple[str, int, float, int]],
    underlying: str,
    day: date,
    start: int,
    end: int,
) -> dict[str, list[tuple[int, float]]]:
    """Minute closes of the two legs from the pick to the end, bars first, ticks otherwise."""
    if pair.get("status") != "ready":
        return {}
    wanted = {pair["short"]["symbol"], pair["hedge"]["symbol"]}
    out: dict[str, list[tuple[int, float]]] = {s: [] for s in wanted}
    for sym, ts, close, _v in bars:
        if sym in wanted and start <= ts + 60 <= end:
            out[sym].append((ts + 60, close))
    if all(out.values()):
        return out
    return _tick_series(underlying, day, sorted(wanted), start, end)


def _tick_series(
    underlying: str, day: date, symbols: list[str], start: int, end: int
) -> dict[str, list[tuple[int, float]]]:

    folder = _tick_file(underlying, day)
    if folder is None:
        return {}
    pattern = str(folder / "*.parquet").replace("'", "''")
    sql = (
        "SELECT symbol, (t // 60000 + 1) * 60 AS m, arg_max(ltp, t) FROM ("
        "  SELECT symbol, ltp, coalesce(ts_exch, ts_recv) AS t"
        f"  FROM read_parquet('{pattern}', union_by_name=true) WHERE symbol IN (?, ?)) "
        "WHERE t BETWEEN ? AND ? GROUP BY 1, 2 ORDER BY 1, 2"
    )
    conn = duckdb.connect()
    try:
        rows = conn.execute(sql, [symbols[0], symbols[-1], start * 1000, end * 1000]).fetchall()
    finally:
        conn.close()
    out: dict[str, list[tuple[int, float]]] = {s: [] for s in symbols}
    for sym, m, px in rows:
        if px:
            out[sym].append((int(m), float(px)))
    return out


def clear_caches() -> None:
    _frames.clear()
    _days.clear()


# ---------------------------------------------------------------------------
# Downloading a missing expiry from the broker
# ---------------------------------------------------------------------------

# Strikes kept around the day's index range, as a share of the index level. A
# 0.20 delta weekly hedge sits well inside 3%; the rest of the chain would only
# spend the broker's request allowance.
STRIKE_BAND = 0.03
_downloads: dict[tuple[str, str], str] = {}  # (underlying, expiry) -> running job id
_downloads_lock = threading.Lock()
_starting = KeyedLocks(name="delta-spread-download")


def _index_exchange(underlying: str) -> str:
    return "BSE_INDEX" if underlying in ("SENSEX", "BANKEX") else "NSE_INDEX"


def _broker_expiry(api_key: str, underlying: str, day: date) -> date | None:
    """The expiry the live job would have traded on the day, from the broker's own list."""
    from services import expired_fno_service as fno

    def listed(body: dict) -> set[date]:
        out = set()
        for e in body.get("expiries") or []:
            raw = e.get("expiry_date") if isinstance(e, dict) else e
            try:
                out.add(date.fromisoformat(str(raw)[:10]))
            except ValueError:
                continue
        return out

    ok, body, _ = fno.get_cached_expiries(underlying, api_key)
    expiry = pick_expiry(listed(body), day, underlying) if ok else None
    if expiry is None:
        ok, body, _ = fno.fetch_expiries(underlying, api_key)
        if not ok:
            raise HistoryError(
                body.get("message") or "The broker's expiry list could not be read.", 502
            )
        expiry = pick_expiry(listed(body), day, underlying)
    return expiry


def _index_range(api_key: str, underlying: str, day: date) -> tuple[float, float]:
    from services.history_service import get_history

    iso = day.isoformat()
    ok, body, _ = get_history(
        underlying, _index_exchange(underlying), "D", iso, iso, api_key=api_key
    )
    rows = body.get("data") or [] if ok else []
    if not rows:
        raise HistoryError(
            f"The {underlying} index level for {day:%d %b %Y} could not be read, so the strikes to "
            "download are unknown. Try again in a moment.",
            502,
        )
    return float(min(r["low"] for r in rows)), float(max(r["high"] for r in rows))


def start_download(api_key: str, underlying: str, day_raw: Any) -> dict:
    """Start (or join) the download a past pick needs; see ``_start_download``."""
    underlying = live.normalise_underlying(underlying)
    try:
        # One start per index at a time: two requests at once would otherwise
        # both find no running job and download the same contracts twice.
        with _starting.hold(underlying, timeout=60):
            return _start_download(api_key, underlying, day_raw)
    except LockBusy:
        raise HistoryError(
            "Another download for this index is starting. Press Show again in a moment.", 409
        ) from None


def _start_download(api_key: str, underlying: str, day_raw: Any) -> dict:
    """Download the calls and puts a past pick needs, near that day's price, into Historify.

    One download per expiry at a time: a second request while one runs gets
    the same job. Needs a broker with expired-contract history (Upstox, Dhan).
    """
    from services import expired_fno_service as fno

    underlying = live.normalise_underlying(underlying)
    day, _ = _parse_when(day_raw, "09:20")
    current = weekly_expiry(underlying, day) if underlying in WEEKLY_WEEKDAY else None
    if current is not None and current >= _today():
        return _start_live_download(api_key, underlying, day, current)
    ok, cap, _ = fno.get_expired_fno_capability(api_key)
    if not (ok and cap.get("supported")):
        raise HistoryError(
            "Downloading past option prices needs a login to a broker that keeps expired "
            "contracts (Upstox or Dhan). Log in to one and try again.",
            400,
        )
    expiry = _broker_expiry(api_key, underlying, day)
    if expiry is None:
        raise HistoryError(
            f"The broker lists no {underlying} expiry the morning rules would trade on {day:%d %b %Y}.",
            404,
        )
    key = (underlying, expiry.isoformat())
    with _downloads_lock:
        running = _downloads.get(key)
    if running:
        okj, job, _ = fno.get_job_status(running)
        if okj and (job.get("job") or job).get("status") in ("pending", "running"):
            return {
                "status": "success",
                "job_id": running,
                "expiry": expiry.isoformat(),
                "reused": True,
            }
    low, high = _index_range(api_key, underlying, day)
    pad = high * STRIKE_BAND
    okc, cached, _ = fno.get_cached_contracts(underlying, [expiry.isoformat()], api_key)
    if not (okc and cached.get("contracts")):
        okc, body, _ = fno.fetch_contracts_for_expiry(
            underlying, [expiry.isoformat()], ["CE", "PE"], api_key
        )
        if not okc:
            raise HistoryError(
                body.get("message") or "The broker's contract list could not be read.", 502
            )
    ok, body, _ = fno.start_expired_fno_download(
        underlying,
        [expiry.isoformat()],
        ["CE", "PE"],
        api_key,
        look_back="1M",
        incremental=True,
        strike_range=(low - pad, high + pad),
        # A day can be missing between stored days; only a full refetch fills it.
        fill_gaps=True,
    )
    if not ok:
        raise HistoryError(body.get("message") or "The download could not be started.", 502)
    with _downloads_lock:
        _downloads[key] = body["job_id"]
    return {
        "status": "success",
        "job_id": body["job_id"],
        "expiry": expiry.isoformat(),
        "total_contracts": body.get("total_contracts"),
        "reused": False,
    }


LIVE_JOB = "h:"


def _today() -> date:
    return datetime.now(IST).date()


def _start_live_download(api_key: str, underlying: str, day: date, expiry: date) -> dict:
    """Download a day of an expiry that has not passed yet.

    Its contracts are still in the master contract, so Historify's own job
    fetches them through the logged-in broker's ordinary history; the expired
    contract service only knows contracts that have expired.
    """
    from database.symbol import SymToken, db_session
    from services import historify_service as historify

    # One job covers one day here, so a job for another day is not reused.
    key = (underlying, f"{expiry.isoformat()}|{day.isoformat()}")
    with _downloads_lock:
        running = _downloads.get(key)
    if running and running.startswith(LIVE_JOB):
        okj, body, _ = historify.get_job_status(running[len(LIVE_JOB) :])
        if okj and (body.get("job") or {}).get("status") in ("pending", "running"):
            return {
                "status": "success",
                "job_id": running,
                "expiry": expiry.isoformat(),
                "reused": True,
            }
    low, high = _index_range(api_key, underlying, day)
    pad = high * STRIKE_BAND
    exchange = "BFO" if underlying in ("SENSEX", "BANKEX") else "NFO"
    prefix = f"{underlying}{expiry:%d%b%y}".upper()
    rows = (
        db_session.query(SymToken.symbol)
        .filter(
            SymToken.exchange == exchange,
            SymToken.symbol.like(f"{prefix}%"),
            SymToken.strike.between(low - pad, high + pad),
        )
        .all()
    )
    symbols = [{"symbol": r[0], "exchange": exchange} for r in rows if r[0].endswith(("CE", "PE"))]
    if not symbols:
        raise HistoryError(
            f"The master contract lists no {underlying} {expiry:%d %b %Y} options. "
            "Download the master contract and try again.",
            404,
        )
    ok, body, _ = historify.create_and_start_job(
        "custom", symbols, "1m", day.isoformat(), day.isoformat(), api_key
    )
    if not ok:
        raise HistoryError(
            body.get("message") or "The download could not start. Try again in a moment.", 502
        )
    job_id = LIVE_JOB + str(body.get("job_id"))
    with _downloads_lock:
        _downloads[key] = job_id
    return {"status": "success", "job_id": job_id, "expiry": expiry.isoformat()}


def _live_status(job_id: str) -> dict:
    from services import historify_service as historify

    ok, body, _ = historify.get_job_status(job_id)
    if not ok:
        raise HistoryError("That download is no longer known. Press Show to start again.", 404)
    job = body.get("job") or {}
    state = job.get("status")
    # Historify's start-up zombie sweep, run in another process, can label a
    # job failed while this process is still downloading it; the in-memory
    # running set is the truth.
    if job_id in historify._running_jobs:
        state = "running"
    if state in ("completed", "failed", "cancelled"):
        clear_caches()
    return {
        "status": "success",
        "state": state,
        "total": job.get("total_symbols") or 0,
        "done": (job.get("completed_symbols") or 0) + (job.get("failed_symbols") or 0),
        "failed": job.get("failed_symbols") or 0,
        "message": job.get("error_message"),
    }


def download_status(job_id: Any) -> dict:
    """Progress of a download; stored prices are re-read once it has finished."""
    from services import expired_fno_service as fno

    if str(job_id or "").startswith(LIVE_JOB):
        return _live_status(str(job_id)[len(LIVE_JOB) :])
    ok, body, code = fno.get_job_status(str(job_id or ""))
    if not ok:
        raise HistoryError("That download is no longer known. Press Show to start again.", 404)
    job = body.get("job") or body
    state = job.get("status")
    if state in ("completed", "failed", "cancelled"):
        clear_caches()
    return {
        "status": "success",
        "state": state,
        "total": job.get("total_contracts") or 0,
        "done": (job.get("completed_contracts") or 0) + (job.get("failed_contracts") or 0),
        "failed": job.get("failed_contracts") or 0,
        "message": job.get("error_message"),
    }
