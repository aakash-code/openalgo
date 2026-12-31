"""Option Simulator: replay one past NIFTY day minute by minute.

Reads only files already on disk (the 1-minute NIFTY option and index parquet
files, one per year) and never calls a broker. A day is sent to the page in
one block: every minute's spot, and for the near strikes of the two nearest
expiries each minute's traded close (null where it did not trade), IV and
delta. The page steps the clock locally from that block.

Practice trades never reach an order path: this module imports none, and
test/test_simulator_service.py pins that.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
UNDERLYING = "NIFTY"
EXCHANGE = "NFO"
STRIKE_STEP = 50
STRIKES_EACH_SIDE = 30
EXPIRIES = 2
MINUTES = 375  # 09:15 .. 15:29
SESSION_START = (9, 15)
RATE = 0.0  # Black-76 on the parity forward: carry is already in the forward
MAX_SESSIONS = 200

_SYMBOL = re.compile(r"^NIFTY(\d{2}[A-Z]{3}\d{2})(\d+(?:\.\d+)?)(CE|PE)$")

# NIFTY lot size by expiry (NSE revisions). Expiry on or after the date -> lot.
LOT_SIZES = (
    (date(2026, 1, 1), 65),
    (date(2024, 11, 28), 75),
    (date(2024, 4, 26), 25),
    (date(2021, 7, 1), 50),
    (date(2000, 1, 1), 75),
)


class SimulatorError(Exception):
    """A refusal worded for the trader."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code


def data_dir() -> Path:
    return Path(
        os.getenv("SIMULATOR_DATA_DIR", "/Users/Shared/Project/market-data/nifty_bt")
    ).expanduser()


def _file_for(year: int) -> Path:
    return data_dir() / f"nifty_{year}.parquet"


# ---------------------------------------------------------------- pure helpers


def lot_size_for(expiry: date) -> int:
    for start, lot in LOT_SIZES:
        if expiry >= start:
            return lot
    return LOT_SIZES[-1][1]


def parse_symbol(symbol: str) -> tuple[str, date, float, str] | None:
    """NIFTY09JAN2521850PE -> ("09JAN25", date, 21850.0, "PE")."""
    m = _SYMBOL.match(symbol or "")
    if not m:
        return None
    code, strike, kind = m.groups()
    try:
        exp = datetime.strptime(code.title(), "%d%b%y").date()
    except ValueError:
        return None
    return code, exp, float(strike), kind


def session_start(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, *SESSION_START, tzinfo=IST).timestamp())


def minute_index(ts: int, start: int) -> int:
    return (int(ts) - start) // 60


def forward_fill(values: list[float | None]) -> list[float | None]:
    out, last = [], None
    for v in values:
        if v is not None:
            last = v
        out.append(last)
    return out


def parity_forward(
    strikes: list[float], ce: list[float | None], pe: list[float | None], spot: float
) -> float | None:
    """Forward from put-call parity at the strike nearest spot that has both prices."""
    best = None
    for i, k in enumerate(strikes):
        if ce[i] is None or pe[i] is None:
            continue
        d = abs(k - spot)
        if best is None or d < best[0]:
            best = (d, k + ce[i] - pe[i])
    return best[1] if best else None


def years_to_expiry(expiry: date, at_ts: int) -> float:
    cutoff = datetime(expiry.year, expiry.month, expiry.day, 15, 30, tzinfo=IST).timestamp()
    return max((cutoff - at_ts) / (365.0 * 86400), 0.0001)


def pick_expiries(expiries: set[date], day: date, count: int = EXPIRIES) -> list[date]:
    return sorted(e for e in expiries if e >= day)[:count]


def strike_window(strikes: set[float], spot_open: float) -> list[float]:
    span = STRIKES_EACH_SIDE * STRIKE_STEP
    return sorted(k for k in strikes if abs(k - spot_open) <= span)


# ---------------------------------------------------------------- data access

_days_cache = LockedTTLCache(maxsize=1, ttl=3600)
_day_cache = LockedTTLCache(maxsize=3, ttl=1800)
_day_locks: dict[str, threading.Lock] = {}
_day_locks_guard = threading.Lock()


def _connect():
    import duckdb

    return duckdb.connect()


def trading_days() -> list[str]:
    """Every day with NIFTY index data, ascending, as YYYY-MM-DD."""
    cached = _days_cache.get("days")
    if cached is not None:
        return cached
    files = sorted(data_dir().glob("nifty_*.parquet"))
    if not files:
        raise SimulatorError(
            "No NIFTY history files were found for the simulator. "
            "Check SIMULATOR_DATA_DIR in your .env.",
            503,
        )
    con = _connect()
    try:
        days: set[str] = set()
        for f in files:
            rows = con.execute(
                "select distinct cast(to_timestamp(timestamp) at time zone 'Asia/Kolkata' as date) "
                "from read_parquet(?) where exchange = 'NSE_INDEX'",
                [str(f)],
            ).fetchall()
            days.update(r[0].isoformat() for r in rows)
    finally:
        con.close()
    out = sorted(days)
    _days_cache["days"] = out
    return out


def _parse_day(value: str) -> date:
    try:
        return datetime.strptime(str(value or "").strip(), "%Y-%m-%d").date()
    except ValueError as e:
        raise SimulatorError("Choose a date.") from e


def load_day(value: str) -> dict:
    """The whole day block for the page (cached for a few days)."""
    day = _parse_day(value)
    key = day.isoformat()
    cached = _day_cache.get(key)
    if cached is not None:
        return cached
    with _day_locks_guard:
        lock = _day_locks.setdefault(key, threading.Lock())
        if len(_day_locks) > 32:
            for k in [k for k in _day_locks if k != key][:16]:
                _day_locks.pop(k, None)
    with lock:
        cached = _day_cache.get(key)
        if cached is not None:
            return cached
        block = _build_day(day)
        _day_cache[key] = block
        return block


def _build_day(day: date) -> dict:
    f = _file_for(day.year)
    if not f.exists():
        raise SimulatorError(f"There is no NIFTY history for {day.year}.", 404)
    start = session_start(day)
    end = start + MINUTES * 60
    con = _connect()
    try:
        idx = con.execute(
            "select timestamp, close from read_parquet(?) where exchange = 'NSE_INDEX' "
            "and timestamp >= ? and timestamp < ? order by timestamp",
            [str(f), start, end],
        ).fetchall()
        opt = con.execute(
            "select symbol, timestamp, close from read_parquet(?) where exchange = 'NFO' "
            "and timestamp >= ? and timestamp < ?",
            [str(f), start, end],
        ).fetchall()
    finally:
        con.close()
    if not idx:
        raise SimulatorError(f"{day:%d %b %Y} was not a trading day in the history.", 404)
    return build_block(day, idx, opt)


def build_block(day: date, idx_rows: list, opt_rows: list) -> dict:
    """Pure: index and option rows of one day -> the page's day block."""
    start = session_start(day)
    spot: list[float | None] = [None] * MINUTES
    for ts, close in idx_rows:
        i = minute_index(ts, start)
        if 0 <= i < MINUTES:
            spot[i] = round(float(close), 2)
    spot = forward_fill(spot)
    first = next((s for s in spot if s is not None), None)
    if first is None:
        raise SimulatorError("The index has no prices for this day.", 404)
    spot = [s if s is not None else first for s in spot]

    parsed: dict[str, tuple] = {}
    expiries: set[date] = set()
    for sym, _, _ in opt_rows:
        if sym not in parsed:
            p = parse_symbol(sym)
            parsed[sym] = p
            if p:
                expiries.add(p[1])
    chosen = pick_expiries(expiries, day)
    if not chosen:
        raise SimulatorError("No option expiries were trading on this day.", 404)

    by_exp: dict[date, dict] = {e: {"strikes": set(), "px": {}} for e in chosen}
    for sym, ts, close in opt_rows:
        p = parsed.get(sym)
        if not p or p[1] not in by_exp:
            continue
        i = minute_index(ts, start)
        if not 0 <= i < MINUTES:
            continue
        slot = by_exp[p[1]]
        slot["strikes"].add(p[2])
        slot["px"].setdefault((p[2], p[3]), [None] * MINUTES)[i] = round(float(close), 2)

    from services.option_greeks_service import calculate_chain_greeks

    out_exp = []
    for e in chosen:
        slot = by_exp[e]
        strikes = strike_window(slot["strikes"], first)
        if not strikes:
            continue
        raw = {
            kind: [slot["px"].get((k, kind), [None] * MINUTES) for k in strikes]
            for kind in ("CE", "PE")
        }
        filled = {kind: [forward_fill(r) for r in raw[kind]] for kind in raw}
        iv = {kind: [[None] * MINUTES for _ in strikes] for kind in raw}
        delta = {kind: [[None] * MINUTES for _ in strikes] for kind in raw}
        forward: list[float | None] = [None] * MINUTES
        for m in range(MINUTES):
            ce = [filled["CE"][j][m] for j in range(len(strikes))]
            pe = [filled["PE"][j][m] for j in range(len(strikes))]
            fwd = parity_forward(strikes, ce, pe, spot[m])
            if fwd is None:
                continue
            forward[m] = round(fwd, 2)
            t = years_to_expiry(e, start + (m + 1) * 60)  # the clock reads the bar end
            cg, pg = calculate_chain_greeks(
                strikes, [c or 0 for c in ce], [p or 0 for p in pe], fwd, t, RATE
            )
            for j in range(len(strikes)):
                for kind, g in (("CE", cg[j]), ("PE", pg[j])):
                    if g and (ce if kind == "CE" else pe)[j]:
                        iv[kind][j][m] = round(float(g.get("iv") or 0), 2)
                        delta[kind][j][m] = round(float(g.get("delta") or 0), 3)
        out_exp.append(
            {
                "code": e.strftime("%d%b%y").upper(),
                "date": e.isoformat(),
                "expiry_ts": int(datetime(e.year, e.month, e.day, 15, 30, tzinfo=IST).timestamp()),
                "lot_size": lot_size_for(e),
                "strikes": strikes,
                "forward": forward,
                "ce": {"close": raw["CE"], "iv": iv["CE"], "delta": delta["CE"]},
                "pe": {"close": raw["PE"], "iv": iv["PE"], "delta": delta["PE"]},
            }
        )
    if not out_exp:
        raise SimulatorError("No option prices were found near the money on this day.", 404)
    return {
        "underlying": UNDERLYING,
        "exchange": EXCHANGE,
        "date": day.isoformat(),
        "start": start,
        "step": STRIKE_STEP,
        "spot": spot,
        "expiries": out_exp,
        "has_oi": False,
    }


# ---------------------------------------------------------------- charges


def charges_for(action: str, price: float, quantity: int) -> dict:
    """What one practice fill is charged, from the trader's own Sandbox plan."""
    from sandbox.charge_manager import brokerage_plan
    from sandbox.charges import compute_charges

    action = str(action or "").upper()
    if action not in ("BUY", "SELL"):
        raise SimulatorError("A fill is a BUY or a SELL.")
    try:
        price = float(price)
        quantity = int(quantity)
    except (TypeError, ValueError) as e:
        raise SimulatorError("Send a price and a quantity.") from e
    if price < 0 or quantity <= 0:
        raise SimulatorError("Send a price and a quantity.")
    enabled, flat, percent = brokerage_plan("fno_options")
    if not enabled:
        return {"total": 0.0, "enabled": False}
    value = Decimal(str(price)) * quantity
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    c = compute_charges("fno_options", EXCHANGE, action, value, flat, percent, on=today)
    return {"total": float(c.total), "enabled": True}


def margin_for(spot: float, legs: list) -> dict:
    """Margin estimate by the Sandbox's offline rule, per open leg.

    A short option blocks max(SPAN + exposure, minimum) percent of the
    underlying's notional; a long option blocks its premium. No hedge benefit
    is given, as in the Sandbox, so a hedged spread reads high.
    """
    from database.sandbox_db import get_config

    try:
        spot = float(spot)
    except (TypeError, ValueError) as e:
        raise SimulatorError("Send the spot price.") from e
    if spot <= 0 or not isinstance(legs, list) or len(legs) > 200:
        raise SimulatorError("Send the spot price and the open legs.")
    span = Decimal(get_config("span_margin_pct", "15")) / 100
    exposure = Decimal(get_config("exposure_margin_pct", "3")) / 100
    minimum = Decimal(get_config("min_margin_pct", "7.5")) / 100
    total = Decimal(0)
    for leg in legs:
        if not isinstance(leg, dict):
            continue
        qty = Decimal(str(int(leg.get("quantity") or 0)))
        if qty <= 0:
            continue
        if str(leg.get("action")).upper() == "SELL":
            notional = Decimal(str(spot)) * qty
            total += max((span + exposure) * notional, minimum * notional)
        else:
            total += Decimal(str(float(leg.get("price") or 0))) * qty
    return {"total": float(round(total, 2)), "rule": "sandbox"}


# ---------------------------------------------------------------- sessions

_sessions_lock = threading.Lock()


def _sessions_path() -> Path:
    url = os.getenv("DATABASE_URL", "sqlite:///db/openalgo.db")
    base = Path(url.replace("sqlite:///", "")).parent if url.startswith("sqlite") else Path("db")
    return base / "simulator_sessions.json"


def _read_sessions() -> list[dict]:
    p = _sessions_path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        logger.exception("simulator sessions file unreadable")
        return []


def _write_sessions(rows: list[dict]) -> None:
    p = _sessions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows), encoding="utf-8")
    os.replace(tmp, p)


def list_sessions() -> list[dict]:
    with _sessions_lock:
        rows = _read_sessions()
    return [
        {k: r.get(k) for k in ("id", "name", "date", "saved_at", "pnl", "legs_count")}
        for r in sorted(rows, key=lambda r: r.get("saved_at", ""), reverse=True)
    ]


def save_session(body: dict) -> dict:
    name = str(body.get("name") or "").strip()[:80]
    day = _parse_day(body.get("date")).isoformat()
    legs = body.get("legs")
    if not isinstance(legs, list) or len(legs) > 200:
        raise SimulatorError("Nothing to save.")
    payload = json.dumps(legs)
    if len(payload) > 200_000:
        raise SimulatorError("This session is too large to save.")
    row = {
        "id": str(body.get("id") or uuid.uuid4().hex)[:32],
        "name": name or f"NIFTY {day}",
        "date": day,
        "clock": int(body.get("clock") or 0),
        "settings": body.get("settings") if isinstance(body.get("settings"), dict) else {},
        "legs": legs,
        "pnl": float(body.get("pnl") or 0),
        "legs_count": len(legs),
        "saved_at": datetime.now(IST).isoformat(timespec="seconds"),
    }
    with _sessions_lock:
        rows = [r for r in _read_sessions() if r.get("id") != row["id"]]
        rows.append(row)
        rows = sorted(rows, key=lambda r: r.get("saved_at", ""))[-MAX_SESSIONS:]
        _write_sessions(rows)
    return {"id": row["id"], "name": row["name"]}


def load_session(session_id: str) -> dict:
    with _sessions_lock:
        for r in _read_sessions():
            if r.get("id") == session_id:
                return r
    raise SimulatorError("That saved session was not found.", 404)


def delete_session(session_id: str) -> None:
    with _sessions_lock:
        rows = _read_sessions()
        keep = [r for r in rows if r.get("id") != session_id]
        if len(keep) == len(rows):
            raise SimulatorError("That saved session was not found.", 404)
        _write_sessions(keep)


def calendar() -> dict:
    days = trading_days()
    return {"underlying": UNDERLYING, "first": days[0], "last": days[-1], "days": days}


__all__ = [
    "SimulatorError",
    "calendar",
    "charges_for",
    "delete_session",
    "list_sessions",
    "load_day",
    "load_session",
    "save_session",
]
