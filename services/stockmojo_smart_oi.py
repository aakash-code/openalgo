"""Smart OI from OpenAlgo's own record, or from StockMojo with OpenAlgo's record behind it (fork).

With VEGA_SOURCE=own (the default) the totals come from OpenAlgo's record
alone: the OI Flow recorder's for the indices, services/stock_oi.py's for the
stocks. VEGA_SOURCE=stockmojo_first asks StockMojo with the trader's login:

StockMojo's Smart OI page adds up the call open interest and the put open
interest of one expiry's strikes, minute by minute, with the call and put
volume traded each minute, and draws the change in put OI less the change in
call OI for every candle under the underlying's price candles. This module asks
StockMojo for the same answer, choosing the strikes exactly as that page does:

- Live: "All" asks for every strike; ATM plus or minus a range sends the range
  and StockMojo picks the ATM itself; a fixed strike plus or minus a range sends
  the call and put option ids of those strikes.
- Historical: the option chain at the session's last minute gives the ATM (the
  rule Premium Decay uses), and the strikes are sent by price, one per strike;
  "All" sends none. The nearest expiry with a future is sent beside the
  expiry, as the page sends it.

The candles, the change lines and the put-call ratios are worked out by the
page from these totals, as StockMojo's page does.

When StockMojo cannot answer (no login, a plan that ended, a day outside the
plan, no answer in time), the same totals are read from OpenAlgo's own option
record (services/smart_oi_service.py), measured from NSE's official close of
the session before, and the answer says so: those totals agree with
StockMojo's to within a hundredth of a percent, but not exactly, because each
side reads the open interest at its own second of the minute.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import pytz

from services import stockmojo_premium_decay as pd
from services import stockmojo_service as sm
from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

# The timeframes StockMojo's Smart OI page offers, in minutes.
TIMEFRAMES = (1, 3, 5, 15)
# Its range menu offers All (0) and 1 to 20 strikes either side.
MAX_RANGE = 20
CALL, PUT = 3, 4
# StockMojo lists NSE and BSE names only, whose sessions open at 09:15.
SESSION_OPEN = "09:15:00"
IST = pytz.timezone("Asia/Kolkata")

_live_cache: LockedTTLCache = LockedTTLCache(maxsize=256, ttl=sm.LIVE_TTL_S)
_past_cache: LockedTTLCache = LockedTTLCache(maxsize=256, ttl=6 * 3600)
_locks = KeyedLocks(name="stockmojo-smart-oi")


class SmartOiUnavailable(Exception):
    """Neither StockMojo nor OpenAlgo's record could answer; the message says why."""


@dataclass(frozen=True)
class SmartOiRequest:
    """One Smart OI view: an underlying, an expiry (None: the nearest), a day
    (None: live), `width` strikes either side (0: every strike) around ATM or,
    with `centre_strike`, around that strike."""

    underlying: str
    expiry: date | None
    day: date | None
    width: int = 0
    centre_strike: float | None = None


def _numbers(values: Any) -> list[float]:
    out: list[float] = []
    for v in values if isinstance(values, list) else []:
        out.append(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0)
    return out


def parse_oi(raw: Any) -> dict[str, Any]:
    """StockMojo's ce-pe-oi-diff answer as {time, co, po, cv, pv}, every series as long as time."""
    if not isinstance(raw, dict) or not isinstance(raw.get("t"), list) or not raw["t"]:
        raise sm.StockMojoUnavailable("StockMojo sent no open interest for that session.")
    times = [str(t) for t in raw["t"]]
    out: dict[str, Any] = {"time": times}
    for key in ("co", "po", "cv", "pv"):
        values = _numbers(raw.get(key))
        out[key] = (values + [0.0] * len(times))[: len(times)]
    return out


def parse_spot(raw: Any) -> dict[str, list[Any]]:
    """StockMojo's intraday price answer as {time, open, high, low, close}; empty when it sent none."""
    if not isinstance(raw, dict) or not isinstance(raw.get("t"), list):
        return {"time": [], "open": [], "high": [], "low": [], "close": []}
    times = [str(t) for t in raw["t"]]
    out: dict[str, list[Any]] = {"time": times}
    for key, name in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close")):
        out[name] = (_numbers(raw.get(key)) + [0.0] * len(times))[: len(times)]
    return out


def live_meta(raw: Any, strike_list: Sequence[float]) -> dict[str, Any]:
    """ATM, the strike range named and the data time from a live answer's `c`.

    A range of [0, 0] is StockMojo's "every strike": the page names the expiry's
    lowest and highest strike then. The answer is cut short (the plan's limit)
    when its last minute is not the session's latest.
    """
    meta = raw.get("c") if isinstance(raw, dict) else None
    if not isinstance(meta, list) or len(meta) < 4:
        return {"atm": None, "range": _ends(strike_list), "data_time": None, "limited": False}
    times = meta[1] if isinstance(meta[1], list) else []
    span = meta[3] if isinstance(meta[3], list) and len(meta[3]) >= 2 else [0, 0]
    shown = _ends(strike_list) if 0 in (span[0], span[1]) else [float(span[0]), float(span[1])]
    atm = meta[2][0] if isinstance(meta[2], list) and meta[2] else None
    return {
        "atm": float(atm) if isinstance(atm, (int, float)) else None,
        "range": shown,
        "data_time": str(times[1]) if len(times) >= 2 else None,
        "limited": len(times) >= 3 and times[1] != times[2],
    }


def _ends(strikes: Sequence[float]) -> list[float | None]:
    return [strikes[0], strikes[-1]] if strikes else [None, None]


def fixed_legs(
    legs: dict[float, dict[int, int]], centre: float, width: int
) -> tuple[list[int], list[float]]:
    """The call and put ids of `centre` and `width` strikes either side, and those strikes.

    Live, a fixed strike is sent this way whatever the range, so a range of 0
    sends the one strike, as StockMojo's page does.
    """
    strikes = sorted(legs)
    if centre not in legs:
        return [], []
    at = strikes.index(centre)
    chosen = strikes[max(0, at - width) : at + width + 1]
    ids = [legs[k][kind] for k in chosen for kind in (CALL, PUT) if legs[k].get(kind)]
    return ids, chosen


def monthly_expiry(open_ids: Sequence[int], futures: set[int], exp_id: int) -> int:
    """The first expiry from `exp_id` on that has a future, as the page sends it; else `exp_id`."""
    if exp_id not in open_ids:
        return exp_id
    for candidate in open_ids[open_ids.index(exp_id) :]:
        if candidate in futures:
            return candidate
    return exp_id


def _cached(key: tuple[Any, ...], live: bool, path: str, body: dict[str, Any]) -> Any:
    cache = _live_cache if live else _past_cache
    with _locks.hold(key):
        held = cache.get(key)
        if held is None:
            held = sm.post(path, body, live)
            cache[key] = held
    return held


def _live_answer(
    req: SmartOiRequest, catalogue: dict[str, Any], sym_id: int, exp_id: int
) -> dict[str, Any]:
    legs = catalogue.get("legs", {}).get((sym_id, exp_id), {})
    strike_list = sorted(legs)
    body: dict[str, Any] = {"symbol": sym_id, "expiry": exp_id}
    fixed: list[float] = []
    if req.centre_strike is not None:
        ids, fixed = fixed_legs(legs, req.centre_strike, req.width)
        if not ids:
            raise sm.StockMojoUnavailable("StockMojo does not list that strike for this expiry.")
        body["strikes"] = ids
    else:
        body["range"] = req.width
    raw = _cached(
        ("oi", "live", repr(sorted(body.items()))), True, "/live/multi-strike/ce-pe-oi-diff", body
    )
    spot = _cached(("spot", "live", sym_id), True, "/live/chart/intraday", {"symbol": sym_id})
    meta = live_meta(raw, strike_list)
    if fixed:
        meta["range"] = [fixed[0], fixed[-1]]
    return {**parse_oi(raw), **meta, "spot": parse_spot(spot), "strike_list": strike_list}


def _past_answer(
    req: SmartOiRequest, catalogue: dict[str, Any], sym_id: int, exp_id: int, today: date
) -> dict[str, Any]:
    day = req.day.isoformat() if req.day else ""
    rows = pd._chain(sym_id, exp_id, day, catalogue.get("sessions", {}), today)
    is_index = sym_id in catalogue.get("indices", set())
    pick = pd.pick_strikes(
        rows, sym_id, exp_id, None, is_index, pd.StrikeChoice(req.width, req.centre_strike)
    )
    chosen = sorted(dict.fromkeys(pick.sent)) if req.width else []
    open_ids = [i for _, i in sorted(sm.expiries_on(catalogue, sym_id, req.day).items())]
    body = {
        "date": day,
        "expiry": exp_id,
        "monthly_expiry": monthly_expiry(
            open_ids, catalogue.get("futures", {}).get(sym_id, set()), exp_id
        ),
        "symbol": sym_id,
        "range": 0,
        "strikes": [int(s) if float(s).is_integer() else s for s in chosen],
    }
    raw = _cached(
        ("oi", day, repr(sorted(body.items()))), False, "/multi-strike/ce-pe-oi-diff", body
    )
    spot = _cached(("spot", day, sym_id), False, "/chart/intraday", {"symbol": sym_id, "dt": day})
    shown = [chosen[0], chosen[-1]] if chosen else _ends(pick.strike_list)
    return {
        **parse_oi(raw),
        "atm": pick.atm,
        "range": shown,
        "data_time": None,
        "limited": False,
        "spot": parse_spot(spot),
        "strike_list": list(pick.strike_list),
    }


def from_stockmojo(req: SmartOiRequest, today: date) -> dict[str, Any]:
    """The Smart OI totals from StockMojo itself.

    Raises:
        StockMojoUnavailable: not connected, refused, not listed, or no answer.
    """
    resolve = pd.DecayRequest(req.underlying, req.expiry, req.day)
    catalogue, sym_id, exp_day, exp_id = pd._resolve(resolve, today)
    if req.day is None:
        body = _live_answer(req, catalogue, sym_id, exp_id)
    else:
        body = _past_answer(req, catalogue, sym_id, exp_id, today)
    return {
        **body,
        "source": "stockmojo",
        "underlying": req.underlying.upper(),
        "live": req.day is None,
        "date": req.day.isoformat() if req.day else body["time"][-1][:10],
        "expiry": exp_day.isoformat(),
    }


def _record_expiry(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%d%b%y").date()
    except (TypeError, ValueError):
        return None


def _label(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, IST).strftime("%Y-%m-%d %H:%M:%S")


def _record_totals(payload: dict[str, Any]) -> dict[str, Any]:
    """The record's answer in StockMojo's shape, the previous close as its first point.

    StockMojo's first point is the session before's close, which the page
    measures every change from; the record's totals less their change are that
    close. Measured from today's open instead, there is no such point.
    """
    # The sample at the open describes the minute before it, which StockMojo does not draw.
    keep = [i for i, e in enumerate(payload["epochs"]) if _label(e)[11:] >= SESSION_OPEN]
    times = [_label(payload["epochs"][i]) for i in keep]
    co = [payload["call_oi"][i] for i in keep]
    po = [payload["put_oi"][i] for i in keep]
    cv = [payload["call_vol"][i] for i in keep]
    pv = [payload["put_vol"][i] for i in keep]
    if payload.get("anchor") != "open" and times:
        last = len(payload["epochs"]) - 1
        times.insert(0, f"{payload.get('from') or times[0][:10]} 15:30:00")
        co.insert(0, payload["call_oi"][last] - payload["call_chg"][last])
        po.insert(0, payload["put_oi"][last] - payload["put_chg"][last])
        cv.insert(0, 0)
        pv.insert(0, 0)
    return {"time": times, "co": co, "po": po, "cv": cv, "pv": pv}


def _broker_spot(underlying: str, day: str, api_key: str | None) -> dict[str, list[Any]]:
    """The underlying's one-minute candles from the broker, for the record's answer."""
    empty: dict[str, list[Any]] = {"time": [], "open": [], "high": [], "low": [], "close": []}
    if not api_key:
        return empty
    from services.option_greeks_service import get_underlying_exchange
    from services.vega_analysis_service import _history_df

    exchange = "BFO" if underlying in ("SENSEX", "BANKEX") else "NFO"
    frame = _history_df(
        underlying, get_underlying_exchange(underlying, exchange), "1m", day, day, api_key
    )
    if frame is None or frame.empty:
        return empty
    stamps = [t.strftime("%Y-%m-%d %H:%M:%S") for t in frame.index]
    return {
        "time": stamps,
        **{k: [float(v) for v in frame[k]] for k in ("open", "high", "low", "close")},
    }


def from_record(req: SmartOiRequest, api_key: str | None) -> dict[str, Any]:
    """The same totals from OpenAlgo's own option record.

    Raises:
        SmartOiUnavailable: the record holds nothing for that day or that expiry.
    """
    from services import stock_oi
    from services.smart_oi_service import MAX_STRIKES, SmartOiView, smart_oi_payload

    name = req.underlying.upper()
    width = min(req.width, MAX_STRIKES)
    if req.day is None:
        stock_oi.watch(name)
    # Live asks for the latest session recorded, as StockMojo shows the last one out of hours.
    payload = smart_oi_payload(SmartOiView(name, width, req.day, req.centre_strike))
    if payload.get("status") != "success" or not payload.get("epochs"):
        raise SmartOiUnavailable(
            payload.get("message") or f"OpenAlgo has no record of {name} for that day."
        )
    held = _record_expiry(payload.get("expiry", ""))
    if req.expiry is not None and held is not None and held != req.expiry:
        raise SmartOiUnavailable(
            f"OpenAlgo records only the {held:%d %b %Y} expiry of {name}; choose it to see this day."
        )
    strikes = [float(k) for k in payload.get("strikes", [])]
    totals = _record_totals(payload)
    return {
        **totals,
        "source": "openalgo",
        "anchor": payload.get("anchor"),
        "underlying": name,
        "live": req.day is None,
        "date": payload["date"],
        "expiry": held.isoformat() if held else None,
        "atm": req.centre_strike if req.centre_strike is not None else payload.get("atm"),
        "sparse": bool(payload.get("sparse")),
        "missed": int(payload.get("missed") or 0),
        "range": _ends(strikes),
        "strike_list": [float(k) for k in payload.get("all_strikes") or strikes],
        "data_time": totals["time"][-1] if totals["time"] else None,
        "limited": False,
        "spot": _broker_spot(name, payload["date"], api_key),
    }


def smart_oi(req: SmartOiRequest, today: date, api_key: str | None) -> dict[str, Any]:
    """Smart OI from the source VEGA_SOURCE names, StockMojo's with the record behind it.

    Raises:
        SmartOiUnavailable: nothing could answer; the message gives every reason.
    """
    if sm.vega_source() == "own":
        return from_record(req, api_key)
    try:
        return from_stockmojo(req, today)
    except sm.StockMojoUnavailable as refused:
        reason = str(refused)
    try:
        answer = from_record(req, api_key)
    except SmartOiUnavailable as missing:
        raise SmartOiUnavailable(f"{reason} {missing}") from missing
    return {**answer, "fallback_reason": reason}
