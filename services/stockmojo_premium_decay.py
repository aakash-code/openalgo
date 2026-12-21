"""StockMojo's Premium Decay, read with the trader's own StockMojo login (fork).

StockMojo's Premium Decay page adds up the call premiums and the put premiums
of the strikes around ATM, minute by minute, and draws how far each total has
moved since the day began. This module asks StockMojo for the same totals and
chooses the strikes exactly as that page does, so the two pages read the same:

- Live: the page reads the live option chain, takes the centre price (the
  future of the chosen expiry, else a synthetic future from the three strikes
  whose call and put prices are closest, else the nearest future, else the
  spot), takes the strike nearest it as ATM and the strikes either side, and
  asks for them by StockMojo's option ids. A refresh keeps the strikes chosen
  when the page opened.
- Historical: the same rule on the option chain at the session's last minute,
  with the strikes asked for by price.

The totals come back raw; the change lines (from the first minute's close or
from the day's open) and the running averages are worked out by the page, as
StockMojo's page does.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from services import stockmojo_service as sm
from utils.keyed_locks import KeyedLocks
from utils.thread_safe_cache import LockedTTLCache

# The timeframes StockMojo's page offers, in minutes.
TIMEFRAMES = (1, 5, 15, 60)
# Its range menus offer All (0) and 1 to 20 strikes either side of ATM.
MAX_RANGE = 20
CALL, PUT = 3, 4
# The last minute of a usual session, from the date it applied: StockMojo's own
# table, which follows NSE's closing time.
_SESSION_ENDS = (("2026-12-07", "15:44:00"), ("2026-08-03", "15:39:00"))
_EARLIEST_END = "15:29:00"
# A synthetic future further than this from the nearest future is not trusted.
_SYNTHETIC_TOLERANCE = 0.05

_chain_cache: LockedTTLCache = LockedTTLCache(maxsize=256, ttl=sm.LIVE_TTL_S)
_live_cache: LockedTTLCache = LockedTTLCache(maxsize=256, ttl=sm.LIVE_TTL_S)
_past_cache: LockedTTLCache = LockedTTLCache(maxsize=256, ttl=6 * 3600)
_locks = KeyedLocks(name="stockmojo-premium-decay")


@dataclass(frozen=True)
class StrikePick:
    """The strikes asked for: `sent` is what StockMojo is sent (option ids live, prices past)."""

    atm: float | None
    low: float | None
    high: float | None
    sent: tuple[float, ...]
    kinds: tuple[int, ...]
    strike_list: tuple[float, ...]
    centre: float


def session_end(day: str, sessions: dict[str, tuple[str, str]]) -> str:
    """The last minute of a day's session, "YYYY-MM-DD HH:MM:SS", as StockMojo's page takes it."""
    if day in sessions:
        return f"{day} {sessions[day][1].split(' ')[-1]}"
    end = next((t for since, t in _SESSION_ENDS if day >= since), _EARLIEST_END)
    return f"{day} {end}"


def _price(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _synthetic(book: dict[float, list[float]], nearest_future: float) -> float:
    """Median of strike + call - put over the three strikes whose call and put are closest."""
    pairs = sorted(
        (abs(ce - pe), strike + ce - pe) for strike, (ce, pe) in book.items() if ce > 0 and pe > 0
    )
    synth = sorted(s for _, s in pairs[:3])
    if not synth:
        return 0.0
    middle = (synth[0] + synth[1]) / 2 if len(synth) == 2 else synth[len(synth) // 2]
    if middle <= 0:
        return 0.0
    if nearest_future > 0 and abs(middle - nearest_future) / nearest_future > _SYNTHETIC_TOLERANCE:
        return 0.0
    return middle


def centre_price(
    rows: Sequence[Any],
    exp_id: int,
    strike_of: Callable[[list[Any]], float | None],
    spot_counts: Callable[[list[Any]], bool],
) -> float:
    """StockMojo's centre price for an option chain (see the module docstring)."""
    spot = same_expiry = nearest = 0.0
    nearest_exp: int | None = None
    book: dict[float, list[float]] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            continue
        kind, ltp = row[0], _price(row[3])
        if kind == 1:
            if spot_counts(row):
                spot = ltp
        elif kind == 2:
            row_exp = int(row[5])
            if row_exp == exp_id:
                same_expiry = ltp
            if ltp > 0 and (nearest_exp is None or row_exp < nearest_exp):
                nearest_exp, nearest = row_exp, ltp
        elif kind in (CALL, PUT) and ltp > 0:
            strike = strike_of(row)
            if strike:
                book.setdefault(strike, [0.0, 0.0])[0 if kind == CALL else 1] = ltp
    if same_expiry > 0:
        return same_expiry
    return _synthetic(book, nearest) or nearest or spot or 0.0


def atm_index(strikes: Sequence[float], centre: float) -> int:
    """The strike nearest the centre price; the lower one on a tie."""
    if not centre:
        return len(strikes) // 2
    above = next((i for i, s in enumerate(strikes) if s >= centre), -1)
    if above == -1:
        return len(strikes) - 1
    if above == 0:
        return 0
    lower = above - 1
    return lower if abs(strikes[lower] - centre) <= abs(strikes[above] - centre) else above


@dataclass(frozen=True)
class StrikeChoice:
    """Which strikes to take: `width` either side of ATM (0 is StockMojo's "All"),
    around `centre_strike` instead of ATM when one is chosen (Fixed Strike)."""

    width: int = 3
    centre_strike: float | None = None


def _book(
    chain: Sequence[list[Any]], strike_of: Callable[[list[Any]], float | None]
) -> dict[float, dict[int, float]]:
    """{strike: {CALL or PUT: what StockMojo is sent for it}}; the option id or, past, the strike."""
    by_strike: dict[float, dict[int, float]] = {}
    for row in chain:
        if row[0] in (CALL, PUT):
            strike = strike_of(row)
            if strike:
                by_strike.setdefault(strike, {})[row[0]] = float(row[4])
    return by_strike


def pick_strikes(
    rows: Sequence[Any],
    sym_id: int,
    exp_id: int,
    tokens: dict[int, float] | None,
    is_index: bool,
    choice: StrikeChoice,
) -> StrikePick:
    """The strikes StockMojo's page asks for, from the option chain it read.

    tokens: the expiry's option id -> strike map for a live chain, whose rows name
    an option by id; None for a past chain, whose rows carry the strike itself.
    With width 0 no strike list is sent, and StockMojo adds up every strike.
    """
    live = tokens is not None
    # A live chain opens with a short header row, which this leaves out.
    chain = [r for r in rows if isinstance(r, list) and len(r) >= 6]

    def strike_of(row: list[Any]) -> float | None:
        if tokens is not None:
            return tokens.get(int(row[4]))
        return _price(row[4]) or None

    def spot_counts(row: list[Any]) -> bool:
        return row[1] == sym_id and (live or is_index)

    by_strike = _book(chain, strike_of)
    strikes = sorted(by_strike)
    centre = centre_price(chain, exp_id, strike_of, spot_counts)
    if not strikes:
        return StrikePick(None, None, None, (), (), (), centre)
    atm = strikes[atm_index(strikes, centre)]
    if choice.centre_strike is not None and choice.centre_strike in by_strike:
        atm = choice.centre_strike
    if choice.width == 0:
        return StrikePick(atm, strikes[0], strikes[-1], (), (), tuple(strikes), centre)
    at = strikes.index(atm)
    chosen = strikes[max(0, at - choice.width) : min(len(strikes) - 1, at + choice.width) + 1]
    legs = [
        (by_strike[k][kind], kind) for k in chosen for kind in (CALL, PUT) if kind in by_strike[k]
    ]
    return StrikePick(
        atm,
        chosen[0],
        chosen[-1],
        tuple(v for v, _ in legs),
        tuple(kind for _, kind in legs),
        tuple(strikes),
        centre,
    )


def _spot(rows: Sequence[Any], sym_id: int) -> float | None:
    for row in rows:
        if isinstance(row, list) and len(row) >= 4 and row[0] == 1 and row[1] == sym_id:
            value = _price(row[3])
            return value or None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _baselines(by_day: Any) -> dict[str, list[float | None]]:
    if not isinstance(by_day, dict):
        return {}
    out: dict[str, list[float | None]] = {}
    for day, pair in by_day.items():
        if isinstance(pair, list) and len(pair) >= 2:
            out[str(day)] = [_number(pair[0]), _number(pair[1])]
    return out


def parse_decay(raw: Any) -> dict[str, Any]:
    """StockMojo's premium totals; StockMojoUnavailable when they hold no minutes."""
    if not isinstance(raw, dict) or not isinstance(raw.get("t"), list) or not raw["t"]:
        raise sm.StockMojoUnavailable("StockMojo has no premium data for that session.")
    times = [str(t) for t in raw["t"]]

    def column(key: str) -> list[float | None]:
        values = raw.get(key)
        values = values if isinstance(values, list) else []
        return [_number(values[i]) if i < len(values) else None for i in range(len(times))]

    head = raw.get("c")
    as_of = head[2] if isinstance(head, list) and len(head) > 2 and head[2] else None
    return {
        "time": times,
        "call": column("d"),
        "put": column("p"),
        "future": column("s"),
        "day_open": _baselines(raw.get("do")),
        "first_close": _baselines(raw.get("minc")),
        "data_time": str(as_of) if as_of else None,
    }


@dataclass(frozen=True)
class DecayRequest:
    """One Premium Decay request, already validated by the route."""

    underlying: str
    expiry: date | None
    day: date | None
    timeframe: int = 1
    width: int = 3
    centre_strike: float | None = None
    # A live refresh keeps the strikes its page opened with: (sent, kinds).
    keep: tuple[tuple[float, ...], tuple[int, ...]] | None = None


def _chain(
    sym_id: int, exp_id: int, day: str | None, sessions: dict[str, tuple[str, str]], today: date
) -> Any:
    key = (sym_id, exp_id, day)
    # Today's chain still moves, so it is kept no longer than a live one.
    cache = _past_cache if day and day < today.isoformat() else _chain_cache
    held = cache.get(("chain", *key))
    if held is not None:
        return held
    if day is None:
        rows = sm.post("/live/simulator/oc", {"symbol": sym_id, "expiry": exp_id, "ts": None}, True)
    else:
        ts = session_end(day, sessions)
        rows = sm.post("/simulator/oc", {"symbol": sym_id, "expiry": exp_id, "ts": ts}, False)
    if not isinstance(rows, list) or not rows:
        raise sm.StockMojoUnavailable("StockMojo has no option chain for that session.")
    cache[("chain", *key)] = rows
    return rows


def _resolve(req: DecayRequest, today: date) -> tuple[dict[str, Any], int, date, int]:
    catalogue = sm.catalogue()
    name = req.underlying.upper()
    sym_id = catalogue["names"].get(name)
    if sym_id is None:
        raise sm.StockMojoUnavailable(f"StockMojo does not list {name}.")
    chosen = sm.pick_expiry(
        sm.expiries_on(catalogue, sym_id, req.day), req.expiry, req.day or today
    )
    if chosen is None:
        raise sm.StockMojoUnavailable(f"StockMojo does not list that {name} expiry.")
    return catalogue, sym_id, chosen[0], chosen[1]


def _kept_window(
    pick: StrikePick, sent: Sequence[float], tokens: dict[int, float] | None
) -> tuple[float | None, float | None, float | None]:
    """ATM and range of the strikes a live page opened with, which a refresh keeps drawing.

    The market may have moved since, so today's ATM window would name other strikes.
    """
    kept = sorted({tokens[int(t)] for t in sent if tokens and int(t) in tokens})
    if not kept:
        return pick.atm, pick.low, pick.high
    low, high = kept[0], kept[-1]
    atm = pick.atm if pick.atm is not None and low <= pick.atm <= high else kept[len(kept) // 2]
    return atm, low, high


def fetch_premium_decay(req: DecayRequest, today: date) -> dict[str, Any]:
    """One session of StockMojo's call and put premium totals, with the strikes behind them.

    Raises:
        StockMojoUnavailable: not connected, refused, not listed, or no answer.
    """
    catalogue, sym_id, exp_day, exp_id = _resolve(req, today)
    # StockMojo's page reads the spot into a past centre price, and shows it, for an index only.
    is_index = sym_id in catalogue.get("indices", set())
    live = req.day is None
    day = req.day.isoformat() if req.day else None
    rows = _chain(sym_id, exp_id, day, catalogue.get("sessions", {}), today)
    tokens = catalogue.get("tokens", {}).get((sym_id, exp_id), {}) if live else None
    pick = pick_strikes(
        rows,
        sym_id,
        exp_id,
        tokens,
        is_index,
        StrikeChoice(req.width, req.centre_strike),
    )
    sent, kinds = req.keep if live and req.keep else (pick.sent, pick.kinds)
    atm, low, high = (
        _kept_window(pick, sent, tokens)
        if live and req.keep
        else (
            pick.atm,
            pick.low,
            pick.high,
        )
    )
    body: dict[str, Any] = {
        "symbol": sym_id,
        "dt": day,
        "expiry": exp_id,
        "strikes": [int(s) if float(s).is_integer() else s for s in sent],
        "instruments": list(kinds),
    }
    if req.timeframe != 1:
        body["timeframe"] = req.timeframe
    key = (sym_id, exp_id, day, tuple(sent), tuple(kinds), req.timeframe)
    cache = _live_cache if live or (req.day is not None and req.day >= today) else _past_cache
    with _locks.hold(key):
        parsed = cache.get(key)
        if parsed is None:
            path = "/live/multi-strike/premium-decay" if live else "/multi-strike/premium-decay"
            parsed = parse_decay(sm.post(path, body, live))
            cache[key] = parsed
    return {
        **parsed,
        "underlying": req.underlying.upper(),
        "live": live,
        "date": day or parsed["time"][-1][:10],
        "expiry": exp_day.isoformat(),
        "timeframe": req.timeframe,
        "atm": atm,
        "range": [low, high],
        "strike_list": list(pick.strike_list),
        "strikes": list(sent),
        "instruments": list(kinds),
        # A stock's spot in StockMojo's chain is often stale, and its page leaves it out.
        "spot": _spot(rows, sym_id) if is_index else None,
    }


def symbols() -> list[str]:
    """The names StockMojo lists with option expiries, in StockMojo's own order.

    Raises:
        StockMojoUnavailable: the lists could not be loaded.
    """
    catalogue = sm.catalogue()
    listed = catalogue["expiries"]
    return [name for name, sym_id in catalogue["names"].items() if listed.get(sym_id)]
