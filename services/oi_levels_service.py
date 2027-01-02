"""Option levels for the chart: support and resistance zones from the Writer Flow record.

Reads the recorded day and hands it to the pure core in services/oi_levels/.
Built on the Writer Flow builder thread and kept until the recorder writes the
underlying again, the same way the Writer Flow view is: a chart asking every
minute costs one build a minute, not one per chart. Earlier days never change:
each is worked out once and kept, after midnight (prepare_past_days) or for the
first chart that needs it.

The builder is a real OS thread under eventlet, so everything here stays on
DuckDB reads and pure computation: no scoped sessions, no broker or HTTP call.
Writer Flow waits for the same thread, so a job on it never works out more than
one past day.
"""

from __future__ import annotations

import gzip
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache

import pytz

from database.oi_flow_db import available_sessions, generation, load_day
from services.oi_flow_analysis import expiry_close
from services.oi_levels.core import LevelInputs, build_levels
from services.writer_flow_service import Built, _on_builder, _pause, recorder_enabled
from utils import stream_registry
from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
PAST_DAYS = 10  # earlier recorded days counted in the hold rates
CYCLE_DAYS = 30  # recorded days the rolling-month level strength is built from
HALF_LIFE_DAYS = 7.0  # a day this old counts half as much, so positions can roll

_views = LockedTTLCache(maxsize=64, ttl=600)
_asked = LockedTTLCache(maxsize=64, ttl=150)  # views a chart asked for lately
_past = LockedTTLCache(maxsize=256, ttl=7 * 86400)  # (underlying, day, expiry) -> touches
_day_oi = LockedTTLCache(
    maxsize=512, ttl=7 * 86400
)  # (underlying, day, expiry) -> {strike: (put, call)}
_building = KeyedLocks(name="oi_levels")
_beyond = LockedTTLCache(maxsize=32, ttl=12 * 3600)  # (underlying, expiry, file day) -> legs


@dataclass(frozen=True)
class LevelsView:
    underlying: str
    day: date | None = None
    expiry: str | None = None


def _hhmm(t: datetime) -> str:
    return t.strftime("%H:%M")


def _epoch(t: datetime) -> int:
    return int(IST.localize(t).timestamp())


# Finished days' results, kept on disk so a restart does not work out twenty
# past days again. The file name carries the
# day's row count, so a day filled or rebuilt later is worked out afresh;
# bump PAST_CACHE_VERSION when the calculation changes.
PAST_CACHE_VERSION = 1


def _past_dir() -> str:
    """Beside the record itself, so a test's record keeps its own."""
    from database.oi_flow_db import DEFAULT_DB_PATH

    record = os.getenv("OI_FLOW_DATABASE_PATH", DEFAULT_DB_PATH)
    return os.path.join(os.path.dirname(os.path.abspath(record)), "levels_past")


def _past_file(kind: str, underlying: str, day: date, expiry: str) -> str:
    from database.oi_flow_db import day_row_count

    rows = day_row_count(underlying, expiry, day)
    name = f"{kind}-v{PAST_CACHE_VERSION}-{underlying}-{expiry}-{day.isoformat()}-{rows}.json"
    return os.path.join(_past_dir(), name)


def _disk_read(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except Exception:
        logger.warning(f"Option levels: could not read {path}; working it out again")
        return None


def _disk_write(path: str, value) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(value, f, default=str)
        os.replace(tmp, path)
    except Exception:
        logger.exception(f"Option levels: could not keep {path}")


def _day_rows(underlying: str, expiry: str, day: date) -> Callable[[], list[dict]]:
    """Reads a day's samples when first asked, and once: two results are made from them."""
    return cache(lambda: load_day(underlying, expiry, day, pause=_pause))


def _past_touches(underlying: str, today: date, sessions: list[dict]) -> list[dict]:
    """Touches on earlier recorded days, each worked out once (and kept on disk)."""
    out: list[dict] = []
    for s in _before(underlying, today, sessions):
        expiry, day = s["expiry"], s["trade_date"]
        out.extend(_day_touches(underlying, expiry, day, _day_rows(underlying, expiry, day)))
    return out


def _day_touches(
    underlying: str, expiry: str, day: date, rows: Callable[[], list[dict]]
) -> list[dict]:
    """How price met the levels on one finished day."""
    key = (underlying, day, expiry)
    touches = _past.get(key)
    if touches is None:
        path = _past_file("touches", underlying, day, expiry)
        kept = _disk_read(path)
        if kept is not None:
            touches = [{**t, "time": datetime.fromisoformat(t["time"])} for t in kept]
        else:
            read = build_levels(LevelInputs(underlying, rows()))
            touches = read["touches"] if read else []
            _disk_write(path, touches)
        _past[key] = touches
    return touches


def _before(underlying: str, day: date, sessions: list[dict]) -> list[dict]:
    """The underlying's recorded days before `day`."""
    return [s for s in sessions if s["underlying"] == underlying and s["trade_date"] < day]


def _work_out_day(underlying: str, expiry: str, day: date) -> None:
    """Both results of one finished day, from one read of it. Runs on the builder."""
    rows = _day_rows(underlying, expiry, day)
    _day_touches(underlying, expiry, day, rows)
    _day_strikes(underlying, expiry, day, rows)


def _not_held(underlying: str, before: date, sessions: list[dict]) -> list[tuple[str, date]]:
    """(expiry, day) of the finished days not in memory, newest first."""
    out = []
    for s in _before(underlying, before, sessions):
        key = (underlying, s["trade_date"], s["expiry"])
        if _past.get(key) is None or _day_oi.get(key) is None:
            out.append((s["expiry"], s["trade_date"]))
    return out


def prepare_past_days(underlyings: list[str]) -> int:
    """Work out the finished days of each underlying ahead of the first chart. Never raises.

    Returns how many days were not in memory and now are.
    """
    done = 0
    try:
        sessions = _on_builder(available_sessions, CYCLE_DAYS + 1)
    except Exception:
        logger.exception("Option levels: the recorded days could not be listed")
        return 0
    today = datetime.now(IST).date()
    for underlying in underlyings:
        for expiry, day in _not_held(underlying, today, sessions):
            if stream_registry.should_stop():
                return done
            try:
                _on_builder(_work_out_day, underlying, expiry, day)
                done += 1
            except Exception:
                logger.exception(f"Option levels: {underlying} {day} could not be prepared")
    if done:
        logger.info(f"Option levels: {done} past days ready for {', '.join(underlyings)}")
    return done


def _day_strikes(
    underlying: str, expiry: str, day: date, rows: Callable[[], list[dict]] | None = None
) -> dict[float, tuple[float, float]]:
    """Each strike's final-minute put and call open interest for one recorded day.
    Cached: a finished day never changes, so it is read from DuckDB once."""
    from services.market_read.core import _book

    key = (underlying, day, expiry)
    held = _day_oi.get(key)
    if held is not None:
        return held
    finished = day < datetime.now(IST).date()
    path = _past_file("strikes", underlying, day, expiry) if finished else ""
    kept = _disk_read(path) if finished else None
    if kept is not None:
        out = {float(k): (float(p), float(c)) for k, p, c in kept}
        _day_oi[key] = out
        return out
    book = _book((rows or _day_rows(underlying, expiry, day))())
    out: dict[float, tuple[float, float]] = {}
    if book is not None:
        legs = book.legs[book.times[-1]]
        strikes = {k for (_, k) in legs}
        out = {k: (legs.get(("PE", k), (0.0,))[0], legs.get(("CE", k), (0.0,))[0]) for k in strikes}
    _day_oi[key] = out
    if finished:
        _disk_write(path, [[k, p, c] for k, (p, c) in out.items()])
    return out


def _normalise(day_oi: dict[float, tuple[float, float]]) -> dict[float, tuple[float, float]]:
    """Each day's open interest as a share of that day's biggest put and call wall,
    so a quiet weekly expiry and a heavy monthly one count on the same scale."""
    mp = max((p for p, _ in day_oi.values()), default=0.0) or 1.0
    mc = max((c for _, c in day_oi.values()), default=0.0) or 1.0
    return {k: (p / mp, c / mc) for k, (p, c) in day_oi.items()}


def _cycle_strength(
    underlying: str, today: date, sessions: list[dict], today_walls: list[dict]
) -> dict[float, tuple[float, float]]:
    """How strongly each strike has held put and call writers over the recorded
    month, across weekly and monthly expiries, recent days weighted more. The
    result is 0..1 against the strongest wall, so the overlay ranks the levels
    where the majority of positions have built, not only where they sit today."""
    acc: dict[float, list[float]] = {}
    # Today, from the live walls already built, at full weight.
    today_norm = _normalise({w["strike"]: (w["put"], w["call"]) for w in today_walls})
    for k, (p, c) in today_norm.items():
        acc.setdefault(k, [0.0, 0.0])
        acc[k][0] += p
        acc[k][1] += c
    # Earlier recorded days, across every expiry, fading with age.
    for s in _before(underlying, today, sessions):
        age = (today - s["trade_date"]).days
        if age > CYCLE_DAYS:
            continue
        weight = 0.5 ** (age / HALF_LIFE_DAYS)
        for k, (p, c) in _normalise(_day_strikes(underlying, s["expiry"], s["trade_date"])).items():
            acc.setdefault(k, [0.0, 0.0])
            acc[k][0] += weight * p
            acc[k][1] += weight * c
    peak = max((max(v) for v in acc.values()), default=1.0) or 1.0
    return {k: (round(v[0] / peak, 3), round(v[1] / peak, 3)) for k, v in acc.items()}


def _beyond_legs(
    underlying: str, expiry: str, exchange: str, trade_date: date, expiry_at: datetime | None
) -> list[tuple[float, str, float, float]]:
    """The previous session's chain, from its closing file: (strike, side, oi, iv).

    Only the copy already in memory is read (the OI Profile and startup load
    it), so the builder thread makes no network call. Used only when that file
    is the session before the day shown: a later file would be look-ahead.
    """
    from services.nse_oi_bhavcopy import cached_previous_session_oi
    from services.oi_flow_analysis import option_delta

    options_exchange = {"NSE_INDEX": "NFO", "BSE_INDEX": "BFO"}.get(exchange, exchange)
    book = cached_previous_session_oi(options_exchange, trade_date)
    if book is None or expiry_at is None or book.trade_date >= trade_date or not book.close:
        return []
    key = (underlying, expiry, book.trade_date)
    held = _beyond.get(key)
    if held is not None:
        return held
    prefix = f"{underlying}{expiry}".upper()
    chain: dict[float, dict[str, tuple[float, float]]] = {}
    for symbol, oi in book.oi.items():
        if not symbol.startswith(prefix) or symbol[-2:] not in ("CE", "PE"):
            continue
        try:
            strike = float(symbol[len(prefix) : -2])
        except ValueError:
            continue
        chain.setdefault(strike, {})[symbol[-2:]] = (oi, book.close.get(symbol, 0.0))
    # The forward at that close, by put-call parity where the two sides are nearest.
    pairs = sorted(
        (abs(v["CE"][1] - v["PE"][1]), k + v["CE"][1] - v["PE"][1])
        for k, v in chain.items()
        if "CE" in v and "PE" in v and v["CE"][1] > 0 and v["PE"][1] > 0
    )[:3]
    out: list[tuple[float, str, float, float]] = []
    if pairs:
        forward = sorted(f for _, f in pairs)[len(pairs) // 2]
        close_at = datetime.combine(book.trade_date, expiry_at.time())
        years = (expiry_at - close_at).total_seconds() / (365.0 * 86400.0)
        if years > 0:
            for strike, sides in chain.items():
                for side, (oi, price) in sides.items():
                    if oi <= 0 or price <= 0:
                        continue
                    _, vol = option_delta(price, forward, strike, years, side)
                    if vol is not None and vol < 3.0:
                        out.append((strike, side, oi, vol))
    _beyond[key] = out
    return out


def _held(view: LevelsView, sessions: list[dict]) -> list[dict]:
    """The recorded days the view can be drawn from, the one it shows first."""
    return [
        s
        for s in sessions
        if s["underlying"] == view.underlying
        and (not view.day or s["trade_date"] == view.day)
        and (not view.expiry or s["expiry"] == view.expiry)
    ]


def levels_payload(view: LevelsView, sessions: list[dict] | None = None) -> dict:
    """The zones for the chart. Raises on a read failure."""
    from services.option_greeks_service import calculate_chain_greeks
    from services.strike_profile_service import find_gamma_flip

    if sessions is None:
        sessions = available_sessions(CYCLE_DAYS + 1)
    held = _held(view, sessions)
    if not held:
        reason = (
            "Nothing recorded for this yet. Turn Writer Flow on for this chart to start recording it."
            if recorder_enabled()
            else "The Writer Flow recorder is off. Set OI_FLOW_RECORDER_ENABLED=true in .env and restart OpenAlgo."
        )
        return {"status": "empty", "message": reason}
    chosen = held[0]
    rows = load_day(view.underlying, chosen["expiry"], chosen["trade_date"], pause=_pause)
    exchange = rows[0].get("exchange") if rows else "NFO"
    expiry_at = expiry_close(chosen["expiry"], exchange, view.underlying)
    read = build_levels(
        LevelInputs(
            underlying=view.underlying,
            samples=rows,
            expiry_at=expiry_at,
            expiry_day=bool(expiry_at and expiry_at.date() == chosen["trade_date"]),
            greeks=calculate_chain_greeks,
            flip=find_gamma_flip,
            past_touches=_past_touches(view.underlying, chosen["trade_date"], sessions),
            beyond=_beyond_legs(
                view.underlying, chosen["expiry"], exchange, chosen["trade_date"], expiry_at
            ),
        )
    )
    if read is None:
        return {
            "status": "empty",
            "message": "Too few minutes recorded today to place a level yet.",
        }

    def touch(x):
        return {**x, "time": _hhmm(x["time"]), "epoch": _epoch(x["time"])}

    # Rank each strike by how strongly it has held writers over the recorded
    # month (today live, earlier days fading), so the overlay draws the levels
    # where the majority of positions have built, not only today's snapshot.
    cycle = _cycle_strength(view.underlying, chosen["trade_date"], sessions, read["walls"])
    walls = [
        {
            **w,
            "persist_put": cycle.get(w["strike"], (0.0, 0.0))[0],
            "persist_call": cycle.get(w["strike"], (0.0, 0.0))[1],
        }
        for w in read["walls"]
    ]
    days = len({s["trade_date"] for s in sessions if s["underlying"] == view.underlying})
    return {
        "status": "success",
        "underlying": view.underlying,
        "expiry": chosen["expiry"],
        # When the series stops trading, so a chart can say a session it shows
        # after that belongs to an expired series.
        "expiry_close": _epoch(expiry_at) if expiry_at else None,
        "date": chosen["trade_date"].isoformat(),
        "minute": _hhmm(read["minute"]),
        "epoch": _epoch(read["minute"]),
        "spot": read["spot"],
        "step": read["step"],
        # As the broker quotes it: lots on MCX, quantity on NSE and BSE.
        "oi_unit": "lots" if exchange == "MCX" else "quantity",
        "thresholds": read["thresholds"],
        "zones": [
            {
                **{k: v for k, v in z.items() if k not in ("since", "touches_today")},
                "since": _hhmm(z["since"]),
                "since_epoch": _epoch(z["since"]),
                "touches_today": [touch(x) for x in z["touches_today"]],
            }
            for z in read["zones"]
        ],
        "walls": walls,
        "history": {
            "epochs": [_epoch(r["time"]) for r in read["history"]],
            "support": [r["support"] for r in read["history"]],
            "resistance": [r["resistance"] for r in read["history"]],
        },
        "changes": [
            {**c, "time": _hhmm(c["time"]), "epoch": _epoch(c["time"])} for c in read["changes"]
        ],
        "gamma": {
            **{k: v for k, v in read["gamma"].items() if k != "series"},
            "epochs": [_epoch(g["time"]) for g in read["gamma"]["series"]],
            "flips": [g["flip"] for g in read["gamma"]["series"]],
        },
        "touches": [touch(x) for x in read["touches"]],
        "stats": {**read["stats"], "days": days},
    }


def _build(view: LevelsView, gen: int, sessions: list[dict]) -> Built:
    payload = levels_payload(view, sessions)
    body = json.dumps(payload, separators=(",", ":")).encode()
    return Built(
        generation=gen,
        status=200,
        body=body,
        gzipped=gzip.compress(body, 6),
        empty=payload.get("status") == "empty",
    )


def levels_answer(view: LevelsView) -> Built:
    """From memory while nothing new is recorded, else built once. Raises when the record cannot be read."""
    _asked[view] = True
    return _answer(view)


def _answer(view: LevelsView) -> Built:
    held = _views.get(view)
    if held is not None and held.generation == generation(view.underlying):
        return held
    with _building.hold(view):
        gen = generation(view.underlying)
        held = _views.get(view)
        if held is not None and held.generation == gen:
            return held
        sessions = _on_builder(available_sessions, CYCLE_DAYS + 1)
        # A job for each past day not kept yet, so a Writer Flow build waits for
        # one day and not for a month of them: on 1-Jan-2027 both gave up.
        for shown in _held(view, sessions)[:1]:
            for expiry, day in _not_held(view.underlying, shown["trade_date"], sessions):
                _on_builder(_work_out_day, view.underlying, expiry, day)
        built = _on_builder(_build, view, gen, sessions)
        _views[view] = built
        return built


def rebuild_watched(underlyings: set[str]) -> int:
    """After a write: rebuild the levels a chart is showing, so its next fetch is served from memory. Never raises."""
    rebuilt = 0
    for view in list(_asked.keys()):
        if view.underlying not in underlyings:
            continue
        try:
            _answer(view)
            rebuilt += 1
        except Exception:
            logger.exception(f"Option levels: rebuilding {view.underlying} failed")
    return rebuilt


def forget_views() -> None:
    """Drops every kept answer. For tests."""
    _views.clear()
    _asked.clear()
    _past.clear()
    _day_oi.clear()
    _beyond.clear()
