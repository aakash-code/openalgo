"""Morning Delta Spreads: two ready-made 2-leg spreads picked by delta at the open.

At 09:15 IST on trading days (and whenever the trader asks for a re-pick) the
nearest weekly chain of the underlying is read once, with Greeks, and two
spreads are picked:

    Bear call: SELL the call nearest 0.55 delta, BUY the call nearest 0.20 delta
    Bull put:  SELL the put nearest -0.55 delta, BUY the put nearest -0.20 delta

The two deltas are the trader's setting (0.55 and 0.20 by default, saved with
the day's picks); each leg prefers a strike within BAND_HALF_WIDTH of its target.

Delta comes from the option chain service's own Black-76 pass, priced off the
forward from the ATM call-put parity, so a gap open does not skew it the way
yesterday's close would. The hedge is always further out of the money than
the short, so the pair is a real credit spread with a capped loss.

The first minute after the open is thin, so a strike only qualifies when it
has traded today, has a price, and its bid-ask gap is at most MAX_SPREAD_PCT of
the price. Until both legs of a side qualify the side reads "waiting for
prices" and the morning job schedules another try in RETRY_SECONDS, up to the
09:20 pick (or LAST_RETRY when that pick is off). Each try is its own short
job, so no scheduler thread is ever parked in a sleep.

Keeping the rest of OpenAlgo unaffected:
- The morning job does nothing unless a broker session is live (no calls made
  with a stale token), and DELTA_SPREAD_ENABLED=false removes it entirely.
- Picks run one at a time per underlying (single flight) with a cool-down, so
  several open tabs or a polling panel cannot fan out chain requests.
- The day's picks are saved to a small JSON file beside the databases, so a
  restart keeps the 09:15 strikes instead of re-picking at a later price.
  Older days are dropped from memory and disk.

Nothing is ever placed automatically: placing is the trader's click. The hedge
is bought first, its fill is confirmed, then the short is sold; a short that
fails closes the hedge again. One placement per side at a time, and a size
above the exchange freeze limit is refused rather than split silently.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from utils.logging import get_logger

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
SHORT_DELTA = 0.55
HEDGE_DELTA = 0.20
SHORT_BAND = (0.50, 0.60)
HEDGE_BAND = (0.15, 0.25)
BAND_HALF_WIDTH = 0.05
SHORT_DELTA_RANGE = (0.30, 0.80)
HEDGE_DELTA_RANGE = (0.05, 0.45)
MIN_DELTA_GAP = 0.10  # the hedge sits at least this much further out than the short
MAX_SPREAD_PCT = 5.0
STRIKE_COUNT = 20
RETRY_SECONDS = 15
FIRST_PICK = (9, 15, 0)
SETTLED_PICK = (9, 20, 0)
LAST_RETRY = (9, 45)  # morning retries stop here when the 09:20 pick is off
PICK_COOLDOWN_SECONDS = 10  # a re-pick within this of the last one returns the last one
PLACE_COOLDOWN_SECONDS = 5
MAX_LOTS = 50
FILL_WAIT_SECONDS = 6
UNDERLYINGS = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX")
_JOB_PREFIX = "delta_spread_"

_lock = threading.Lock()
_picks: dict[tuple[str, str], dict[str, Any]] = {}  # (underlying, day) -> result
_settings: dict[str, Any] = {
    "repick_at_920": True,
    "short_delta": SHORT_DELTA,
    "hedge_delta": HEDGE_DELTA,
}
_scheduler: BackgroundScheduler | None = None
_pick_locks: dict[str, threading.Lock] = {u: threading.Lock() for u in UNDERLYINGS}
_last_pick_at: dict[str, float] = {}
_place_locks: dict[tuple[str, str], threading.Lock] = {}
_last_place_at: dict[tuple[str, str], float] = {}
_loaded_from_disk = False


class DeltaSpreadError(Exception):
    """A refusal with a sentence a trader can act on, and the HTTP code."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code


# ── small helpers ───────────────────────────────────────────────────────────


def normalise_underlying(raw: Any) -> str:
    u = str(raw or "NIFTY").strip().upper()
    if u not in UNDERLYINGS:
        raise DeltaSpreadError(
            f"{u or 'That underlying'} is not supported here. Choose one of {', '.join(UNDERLYINGS)}."
        )
    return u


def _exchange_for(underlying: str) -> str:
    return "BFO" if underlying in ("SENSEX", "BANKEX") else "NFO"


def _now() -> datetime:
    return datetime.now(IST)


def _parse_expiry(raw: str) -> date | None:
    for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d%b%y"):
        try:
            return datetime.strptime(raw.strip().upper(), fmt).date()
        except (ValueError, AttributeError):
            continue
    return None


def _store_path() -> Path:
    """delta_spreads.json beside the main database (db/ by default)."""
    url = os.getenv("DATABASE_URL", "")
    if url.startswith("sqlite:///"):
        base = Path(url[len("sqlite:///") :]).parent
    else:
        base = Path("db")
    return base / "delta_spreads.json"


def _save_locked() -> None:
    """Write today's picks and the setting; caller holds _lock. Never raises."""
    try:
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        body = {
            "settings": _settings,
            "picks": [{"key": list(k), "value": v} for k, v in _picks.items()],
        }
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        logger.exception("Delta spreads: could not save the day's picks")


def _load_once() -> None:
    """Read the saved picks on first use, keeping only today's."""
    global _loaded_from_disk
    with _lock:
        if _loaded_from_disk:
            return
        _loaded_from_disk = True
        try:
            path = _store_path()
            if not path.exists():
                return
            body = json.loads(path.read_text(encoding="utf-8"))
            today = _now().date().isoformat()
            saved = body.get("settings")
            if isinstance(saved, dict):
                if "repick_at_920" in saved:
                    _settings["repick_at_920"] = bool(saved["repick_at_920"])
                try:
                    short, hedge = _valid_deltas(saved.get("short_delta"), saved.get("hedge_delta"))
                    _settings["short_delta"], _settings["hedge_delta"] = short, hedge
                except DeltaSpreadError:
                    logger.warning(
                        "Delta spreads: saved delta targets were invalid; using the defaults"
                    )
            for row in body.get("picks") or []:
                key = tuple(row.get("key") or ())
                if len(key) == 2 and key[1] == today and isinstance(row.get("value"), dict):
                    _picks[key] = row["value"]
        except Exception:
            logger.exception("Delta spreads: saved picks could not be read; starting fresh")


def _prune_locked(today: str) -> None:
    for key in [k for k in _picks if k[1] != today]:
        _picks.pop(key, None)


def _friendly(message: str | None, fallback: str) -> str:
    """Broker and service errors as a sentence; the detail stays in the log."""
    text = (message or "").lower()
    if any(s in text for s in ("token", "session", "login", "unauthor", "403", "401")):
        return "The broker session has ended. Log in to the broker again, then pick."
    if "rate" in text or "too many" in text or "busy" in text:
        return "The broker is busy right now. The pick will work again in a few seconds."
    return fallback


def broker_session_live() -> bool:
    """A broker token from today's session exists (no calls with a stale token)."""
    try:
        from database.auth_db import get_first_available_api_key

        return bool(get_first_available_api_key())
    except Exception:
        logger.exception("Delta spreads: could not check the broker session")
        return False


# ── picking ─────────────────────────────────────────────────────────────────


def _nearest_expiry(underlying: str, exchange: str, api_key: str, today: date) -> str | None:
    """Nearest expiry after today (rolled on expiry day), as DDMMMYY."""
    from services.expiry_service import get_expiry_dates

    ok, res, _ = get_expiry_dates(underlying, exchange, "options", api_key)
    if not ok:
        logger.warning(f"Delta spreads: expiry list for {underlying} failed: {res.get('message')}")
        return None
    dates = sorted(d for d in (_parse_expiry(r) for r in res.get("data") or []) if d and d > today)
    return dates[0].strftime("%d%b%y").upper() if dates else None


def _spread_pct(leg: dict) -> float | None:
    bid, ask, ltp = leg.get("bid") or 0, leg.get("ask") or 0, leg.get("ltp") or 0
    if bid <= 0 or ask <= 0 or ltp <= 0 or ask < bid:
        return None
    return (ask - bid) / ltp * 100


def _usable(leg: dict | None) -> tuple[bool, str]:
    """Whether a leg can be traded right now, and why not."""
    if not leg or leg.get("delta") is None:
        return False, "no delta yet"
    if (leg.get("ltp") or 0) <= 0:
        return False, "no price yet"
    if (leg.get("volume") or 0) <= 0:
        return False, "not traded today yet"
    gap = _spread_pct(leg)
    if gap is not None and gap > MAX_SPREAD_PCT:
        return False, f"bid-ask gap {gap:.1f}%"
    return True, ""


def _leg_out(strike: float, leg: dict, d: float, in_band: bool) -> dict:
    return {
        "strike": strike,
        "symbol": leg["symbol"],
        "delta": round(d, 3),
        "ltp": leg["ltp"],
        "bid": leg.get("bid") or 0,
        "ask": leg.get("ask") or 0,
        "iv": leg.get("implied_volatility"),
        "lotsize": leg.get("lotsize") or 0,
        "in_band": in_band,
    }


def pick_leg(
    chain: list[dict],
    side: str,
    target: float,
    band: tuple[float, float],
    beyond: float | None = None,
) -> dict | None:
    """The tradable strike whose |delta| is nearest target, preferring one inside band.

    beyond: when given, only strikes further out of the money than it qualify
    (above it for calls, below it for puts), so a hedge never sits inside its short.
    """
    key = "ce" if side == "CE" else "pe"
    best = None
    for row in chain:
        strike = row.get("strike")
        if strike is None:
            continue
        if beyond is not None and (strike <= beyond if side == "CE" else strike >= beyond):
            continue
        leg = row.get(key)
        ok, _ = _usable(leg)
        if not ok:
            continue
        d = abs(leg["delta"])
        rank = (0 if band[0] <= d <= band[1] else 1, abs(d - target))
        if best is None or rank < best[0]:
            best = (rank, strike, leg, d)
    if best is None:
        return None
    rank, strike, leg, d = best
    return _leg_out(strike, leg, d, rank[0] == 0)


def _band(target: float) -> tuple[float, float]:
    return (round(target - BAND_HALF_WIDTH, 4), round(target + BAND_HALF_WIDTH, 4))


def _valid_deltas(short_raw: Any, hedge_raw: Any) -> tuple[float, float]:
    """Both targets as floats, or DeltaSpreadError saying what to change."""
    try:
        short, hedge = round(float(short_raw), 2), round(float(hedge_raw), 2)
    except (TypeError, ValueError):
        raise DeltaSpreadError(
            "Enter the sell and buy deltas as numbers, for example 0.55 and 0.20."
        ) from None
    lo, hi = SHORT_DELTA_RANGE
    if not lo <= short <= hi:
        raise DeltaSpreadError(f"The sell delta must be between {lo:.2f} and {hi:.2f}.")
    lo, hi = HEDGE_DELTA_RANGE
    if not lo <= hedge <= hi:
        raise DeltaSpreadError(f"The buy delta must be between {lo:.2f} and {hi:.2f}.")
    if short - hedge < MIN_DELTA_GAP - 1e-9:
        raise DeltaSpreadError(
            f"The buy delta must be at least {MIN_DELTA_GAP:.2f} below the sell delta, "
            "so the bought option sits further out than the sold one."
        )
    return short, hedge


def delta_targets() -> dict[str, Any]:
    """The sell and buy delta targets in use, with the band each accepts."""
    _load_once()
    with _lock:
        short, hedge = float(_settings["short_delta"]), float(_settings["hedge_delta"])
    return {"short": short, "hedge": hedge, "short_band": _band(short), "hedge_band": _band(hedge)}


def set_delta_targets(short_raw: Any, hedge_raw: Any) -> dict[str, Any]:
    short, hedge = _valid_deltas(short_raw, hedge_raw)
    _load_once()
    with _lock:
        _settings["short_delta"], _settings["hedge_delta"] = short, hedge
        _save_locked()
    return delta_targets()


def build_pair(chain: list[dict], side: str, targets: dict[str, Any] | None = None) -> dict:
    """One spread for a side, or a waiting state with the reason."""
    name = "Bear call" if side == "CE" else "Bull put"
    t = targets or delta_targets()
    short = pick_leg(chain, side, t["short"], t["short_band"])
    hedge = (
        pick_leg(chain, side, t["hedge"], t["hedge_band"], beyond=short["strike"])
        if short
        else None
    )
    if not short or not hedge:
        return {"side": side, "name": name, "status": "waiting", "message": "Waiting for prices"}
    credit = round(short["ltp"] - hedge["ltp"], 2)
    if credit <= 0:
        return {
            "side": side,
            "name": name,
            "status": "waiting",
            "message": "No credit between the picked strikes yet",
        }
    width = abs(hedge["strike"] - short["strike"])
    lot = short["lotsize"] or hedge["lotsize"]
    breakeven = short["strike"] + credit if side == "CE" else short["strike"] - credit
    return {
        "side": side,
        "name": name,
        "status": "ready",
        "short": short,
        "hedge": hedge,
        "credit": credit,
        "width": width,
        "lotsize": lot,
        "max_profit": round(credit * lot, 2),
        "max_loss": round((width - credit) * lot, 2),
        "breakeven": round(breakeven, 2),
    }


def _pick_now(api_key: str, underlying: str, now: datetime, reason: str) -> dict:
    from services.option_chain_service import get_option_chain

    exchange = _exchange_for(underlying)
    expiry = _nearest_expiry(underlying, exchange, api_key, now.date())
    if not expiry:
        raise DeltaSpreadError(
            f"No upcoming {underlying} expiry was found. Download the master contract and try again.",
            404,
        )
    ok, res, code = get_option_chain(
        underlying, exchange, expiry, STRIKE_COUNT, api_key, with_greeks=True
    )
    if not ok:
        logger.warning(
            f"Delta spreads: option chain for {underlying} {expiry} failed: {res.get('message')}"
        )
        raise DeltaSpreadError(
            _friendly(
                res.get("message"), "The option chain could not be read. Try again in a moment."
            ),
            502 if code >= 500 else code,
        )
    targets = delta_targets()
    chain = res.get("chain") or []
    return {
        "status": "success",
        "underlying": underlying,
        "deltas": {"short": targets["short"], "hedge": targets["hedge"]},
        "exchange": exchange,
        "expiry": expiry,
        "spot": res.get("underlying_ltp"),
        "atm": res.get("atm_strike"),
        "day": now.date().isoformat(),
        "picked_at": now.strftime("%H:%M:%S"),
        "reason": reason,
        "pairs": [
            build_pair(chain, "CE", targets),
            build_pair(chain, "PE", targets),
        ],
    }


def pick(
    api_key: str,
    underlying: str = "NIFTY",
    now: datetime | None = None,
    reason: str = "manual",
    force: bool = False,
) -> dict:
    """Read the chain once and pick both spreads; stores the result for the day.

    One pick per underlying at a time. A caller arriving while another pick
    runs, or within PICK_COOLDOWN_SECONDS of the last one, gets the stored
    result instead of a second chain read (unless force and the cool-down passed).
    Raises DeltaSpreadError with a trader-readable message.
    """
    _load_once()
    underlying = normalise_underlying(underlying)
    lock = _pick_locks[underlying]
    if not lock.acquire(timeout=30):
        cur = todays(underlying)
        if cur:
            return cur
        raise DeltaSpreadError("A pick is already running. Try again in a few seconds.", 429)
    try:
        last = _last_pick_at.get(underlying, 0.0)
        cur = todays(underlying)
        if cur and time.monotonic() - last < PICK_COOLDOWN_SECONDS:
            return cur
        if cur and not force:
            return cur
        now = now or _now()
        result = _pick_now(api_key, underlying, now, reason)
        _last_pick_at[underlying] = time.monotonic()
        with _lock:
            _prune_locked(now.date().isoformat())
            _picks[(underlying, now.date().isoformat())] = result
            _save_locked()
        return result
    finally:
        lock.release()


def todays(underlying: str = "NIFTY") -> dict | None:
    _load_once()
    with _lock:
        return _picks.get((underlying.upper(), _now().date().isoformat()))


def set_repick_at_920(on: bool) -> None:
    _load_once()
    with _lock:
        _settings["repick_at_920"] = bool(on)
        _save_locked()


def repick_at_920() -> bool:
    _load_once()
    with _lock:
        return bool(_settings["repick_at_920"])


# ── placing (trader action only) ────────────────────────────────────────────


def _order(
    api_key: str, symbol: str, exchange: str, action: str, qty: int, product: str | None = None
) -> tuple[bool | None, dict]:
    """Send one market order.

    Returns:
        True when the broker took it, False when it was refused, None when no clear
        answer came back and it may be in the market, with the order service's reply.
    """
    from services.place_order_service import place_order

    ok, res, status_code = place_order(
        {
            "apikey": api_key,
            "strategy": "DeltaSpread",
            "symbol": symbol,
            "exchange": exchange,
            "action": action,
            "quantity": str(qty),
            "pricetype": "MARKET",
            "product": product or "NRML",
            "price": "0",
            "trigger_price": "0",
            "disclosed_quantity": "0",
        },
        api_key=api_key,
    )
    return (ok if ok or status_code < 500 else None), res


def _filled(api_key: str, order_id: str | None) -> bool | None:
    """True once the order is complete, False once it is rejected, None when it may have part traded.

    That is an order still open after the wait, and a cancelled one: the shared
    order status does not say how much of it filled.
    """
    if not order_id:
        return None
    from services.orderstatus_service import get_order_status

    deadline = time.monotonic() + FILL_WAIT_SECONDS
    while True:
        try:
            ok, res, _ = get_order_status(
                {"orderid": str(order_id), "strategy": "DeltaSpread"}, api_key=api_key
            )
            status = (
                str(((res or {}).get("data") or {}).get("order_status") or "").lower() if ok else ""
            )
        except Exception:
            logger.exception("Delta spreads: order status read failed")
            status = ""
        if status in ("complete", "completed", "filled", "traded"):
            return True
        if status == "rejected":
            return False
        if status in ("cancelled", "canceled") or time.monotonic() >= deadline:
            return None
        time.sleep(0.5)


def _freeze_limit(symbol: str, exchange: str) -> int | None:
    try:
        from database.qty_freeze_db import get_freeze_qty_for_option

        q = int(get_freeze_qty_for_option(symbol, exchange) or 0)
        return q if q > 0 else None
    except Exception:
        logger.exception("Delta spreads: freeze limit lookup failed")
        return None


def place_pair(api_key: str, underlying: str, side: str, lots: Any) -> dict:
    """BUY the hedge, confirm it filled, then SELL the short and confirm that.

    A short that was refused or rejected closes the hedge. One that may still fill
    keeps it: selling the hedge then would leave a naked short.
    """
    underlying = normalise_underlying(underlying)
    side = str(side or "").upper()
    if side not in ("CE", "PE"):
        raise DeltaSpreadError("Choose the call spread or the put spread.")
    try:
        lots = int(lots)
    except (TypeError, ValueError):
        raise DeltaSpreadError("Lots must be a whole number.") from None
    if not 1 <= lots <= MAX_LOTS:
        raise DeltaSpreadError(f"Lots must be between 1 and {MAX_LOTS}.")
    cur = todays(underlying)
    pair = next((p for p in (cur or {}).get("pairs", []) if p["side"] == side), None)
    if not pair or pair.get("status") != "ready":
        raise DeltaSpreadError("There is no ready spread for this side. Pick again first.")
    qty = lots * int(pair["lotsize"] or 0)
    if qty <= 0:
        raise DeltaSpreadError(
            "The lot size for these strikes is unknown. Download the master contract and pick again."
        )
    ex = cur["exchange"]
    freeze = _freeze_limit(pair["short"]["symbol"], ex)
    if freeze and qty > freeze:
        raise DeltaSpreadError(
            f"{qty} is above the exchange freeze limit of {freeze} for one order. Use fewer lots."
        )

    key = (underlying, side)
    with _lock:
        plock = _place_locks.setdefault(key, threading.Lock())
    if not plock.acquire(blocking=False):
        raise DeltaSpreadError("This spread is already being placed.", 409)
    try:
        if time.monotonic() - _last_place_at.get(key, 0.0) < PLACE_COOLDOWN_SECONDS:
            raise DeltaSpreadError(
                "This spread was just placed. Check the order book before placing again.", 409
            )
        _last_place_at[key] = time.monotonic()

        ok, res = _order(api_key, pair["hedge"]["symbol"], ex, "BUY", qty)
        if ok is False:
            logger.warning(f"Delta spreads: hedge order refused: {res.get('message')}")
            raise DeltaSpreadError(
                f"The hedge order was not placed: {_friendly(res.get('message'), res.get('message') or 'refused by the broker')}"
            )
        hedge_id = res.get("orderid")
        hedge_fill = _filled(api_key, hedge_id)
        if hedge_fill is False:
            raise DeltaSpreadError(
                "The hedge order was rejected, so the short was not placed. See the order book for the reason."
            )
        if hedge_fill is None:
            # Not confirmed in time: never sell the short against a hedge that may not exist.
            raise DeltaSpreadError(
                "The hedge has not filled yet, so the short was not placed. Check the order book, then place the short yourself or cancel the hedge."
            )

        ok, res = _order(api_key, pair["short"]["symbol"], ex, "SELL", qty)
        short_id = res.get("orderid")
        short_fill = False if ok is False else _filled(api_key, short_id)
        if short_fill is False:
            logger.warning(f"Delta spreads: short order {short_id} refused: {res.get('message')}")
            back_ok, back = _order(api_key, pair["hedge"]["symbol"], ex, "SELL", qty)
            msg = (
                "The short order was rejected. See the order book for the reason. "
                if ok
                else "The short order was not placed. "
            )
            msg += (
                "The hedge was closed again."
                if back_ok and _filled(api_key, back.get("orderid"))
                else "The hedge is not closed: close it from the positions page."
            )
            raise DeltaSpreadError(msg)
        if short_fill is None:
            raise DeltaSpreadError(
                "The short has not filled, and the hedge is still held. Check the order book before you place anything else."
            )
        logger.info(
            f"Delta spreads: {underlying} {side} placed, {qty} qty, hedge {hedge_id}, short {short_id}"
        )
        return {
            "status": "success",
            "hedge_order": hedge_id,
            "short_order": short_id,
            "quantity": qty,
        }
    finally:
        plock.release()


# ── the morning job ─────────────────────────────────────────────────────────


def _morning_underlying() -> str:
    raw = os.getenv("DELTA_SPREAD_UNDERLYING", "NIFTY").strip().strip("'\"").upper() or "NIFTY"
    return raw if raw in UNDERLYINGS else "NIFTY"


def _retry_until(reason: str, now: datetime) -> datetime:
    last = SETTLED_PICK[:2] if reason == "09:15" and repick_at_920() else LAST_RETRY
    return now.replace(hour=last[0], minute=last[1], second=0, microsecond=0)


def _morning(reason: str, stop_at: str | None = None) -> None:
    """One try of the morning pick; schedules the next try while a side still waits."""
    try:
        from utils.trading_calendar import is_trading_day

        now = _now()
        if not is_trading_day(now.date()):
            return
        if reason == "09:20" and not repick_at_920():
            return
        from database.auth_db import get_first_available_api_key

        api_key = get_first_available_api_key()
        if not api_key:
            logger.info("Delta spreads: no broker session today, morning pick skipped")
            return
        stop = datetime.fromisoformat(stop_at) if stop_at else _retry_until(reason, now)
        underlying = _morning_underlying()
        waiting = True
        try:
            res = pick(api_key, underlying, reason=reason, force=True)
            waiting = any(p["status"] != "ready" for p in res.get("pairs", []))
            if not waiting:
                logger.info(f"Delta spreads: {underlying} picked at {res['picked_at']} ({reason})")
        except DeltaSpreadError as e:
            logger.info(f"Delta spreads: morning pick not ready ({e.message})")
        if not waiting:
            return
        nxt = _now() + timedelta(seconds=RETRY_SECONDS)
        if nxt >= stop:
            logger.info(f"Delta spreads: {underlying} still waiting for prices at the retry limit")
            return
        with _lock:
            sched = _scheduler
        if sched is not None:
            sched.add_job(
                _morning,
                DateTrigger(run_date=nxt, timezone=IST),
                args=[reason, stop.isoformat()],
                id=f"{_JOB_PREFIX}retry",
                replace_existing=True,
                max_instances=1,
                misfire_grace_time=30,
            )
    except Exception:
        logger.exception("Delta spreads morning pick failed")


def _enabled() -> bool:
    raw = os.getenv("DELTA_SPREAD_ENABLED", "true").strip().strip("'\"").lower()
    return raw not in ("0", "false", "no", "off")


def init_delta_spread_scheduler() -> None:
    """Start the 09:15 and 09:20 jobs once per process. DELTA_SPREAD_ENABLED=false turns them off."""
    global _scheduler
    if not _enabled():
        logger.debug("Delta spreads morning pick off (DELTA_SPREAD_ENABLED)")
        return
    with _lock:
        if _scheduler is not None:
            return
        s = BackgroundScheduler(timezone=IST, job_defaults={"coalesce": True, "max_instances": 1})
        for (h, m, sec), why in ((FIRST_PICK, "09:15"), (SETTLED_PICK, "09:20")):
            s.add_job(
                _morning,
                CronTrigger(day_of_week="mon-fri", hour=h, minute=m, second=sec, timezone=IST),
                args=[why],
                id=f"{_JOB_PREFIX}{why}",
                replace_existing=True,
                misfire_grace_time=120,
            )
        s.start()
        _scheduler = s


def stop_delta_spread_scheduler() -> None:
    global _scheduler
    with _lock:
        s, _scheduler = _scheduler, None
    if s is not None:
        s.shutdown(wait=False)


# ── open spreads: exit and flip (trader actions only) ───────────────────────
#
# Open spreads are read from the position book, not from a record of what was
# placed, so they survive a restart, a re-pick, and spreads placed by hand. In
# each underlying-expiry-type-product group every short is paired with the long that
# sits further out of the money (the nearest one), for the smaller quantity.
#
# Exit is the entry reversed: BUY back the short first and confirm the fill,
# then SELL the hedge, so the position is never short without its hedge. A
# buy-back that does not confirm stops there and keeps the hedge.

_OPT = __import__("re").compile(r"^([A-Z]+)(\d{2}[A-Z]{3}\d{2})(\d+(?:\.\d+)?)(CE|PE)$")


def _positions(api_key: str) -> list[dict]:
    from services.positionbook_service import get_positionbook

    ok, res, _ = get_positionbook(api_key=api_key)
    if not ok:
        logger.warning(f"Delta spreads: position book read failed: {res.get('message')}")
        raise DeltaSpreadError(
            _friendly(
                res.get("message"), "The positions could not be read. Try again in a moment."
            ),
            502,
        )
    return res.get("data") or []


def pair_positions(rows: list[dict], underlying: str) -> list[dict]:
    """Credit spreads of one underlying found in position-book rows."""
    groups: dict[tuple[str, str, str, str], dict[str, list]] = {}
    for r in rows:
        m = _OPT.match(str(r.get("symbol") or ""))
        try:
            qty = int(float(r.get("quantity") or 0))
        except (TypeError, ValueError):
            continue
        if not m or m.group(1) != underlying or qty == 0:
            continue
        # A long held under another product is no hedge the exit can sell: sent with the
        # short's product, its sale would open a new short and leave the long held.
        product = str(r.get("product") or "NRML")
        g = groups.setdefault(
            (m.group(2), m.group(4), str(r.get("exchange") or ""), product),
            {"short": [], "long": []},
        )
        leg = {
            "symbol": r["symbol"],
            "strike": float(m.group(3)),
            "qty": abs(qty),
            "avg": float(r.get("average_price") or 0),
            "ltp": float(r.get("ltp") or 0),
            "pnl": float(r.get("pnl") or 0),
            "product": product,
        }
        g["short" if qty < 0 else "long"].append(leg)
    out = []
    for (expiry, side, exchange, _product), g in groups.items():
        longs = sorted(g["long"], key=lambda x: x["strike"], reverse=side == "PE")
        for s in sorted(g["short"], key=lambda x: x["strike"]):
            beyond = [
                h
                for h in longs
                if h["qty"] > 0
                and (h["strike"] > s["strike"] if side == "CE" else h["strike"] < s["strike"])
            ]
            if not beyond:
                continue
            h = beyond[0]
            qty = min(s["qty"], h["qty"])
            h["qty"] -= qty
            entry = round(s["avg"] - h["avg"], 2)
            now = round(s["ltp"] - h["ltp"], 2)
            out.append(
                {
                    "side": side,
                    "name": "Bear call" if side == "CE" else "Bull put",
                    "expiry": expiry,
                    "exchange": exchange,
                    "product": s["product"],
                    "short": {"symbol": s["symbol"], "strike": s["strike"]},
                    "hedge": {"symbol": h["symbol"], "strike": h["strike"]},
                    "qty": qty,
                    "entry_credit": entry,
                    "now": now,
                    "pnl": round((entry - now) * qty, 2),
                }
            )
    return out


def open_spreads(api_key: str, underlying: str) -> list[dict]:
    return pair_positions(_positions(api_key), normalise_underlying(underlying))


def _chunks(qty: int, limit: int | None) -> list[int]:
    if not limit or qty <= limit:
        return [qty]
    out = []
    while qty > 0:
        out.append(min(limit, qty))
        qty -= out[-1]
    return out


def _exit_one(api_key: str, sp: dict) -> int:
    """Close one spread, short first. Returns the quantity closed; raises on a stop."""
    ex = sp["exchange"]
    freeze = _freeze_limit(sp["short"]["symbol"], ex)
    closed = 0
    for q in _chunks(sp["qty"], freeze):
        ok, res = _order(api_key, sp["short"]["symbol"], ex, "BUY", q, sp.get("product"))
        if ok is False:
            logger.warning(f"Delta spreads: buy-back refused: {res.get('message')}")
            raise DeltaSpreadError(
                f"The short buy-back was not placed, so the hedge was kept. {closed} qty closed before this. "
                f"Reason: {_friendly(res.get('message'), res.get('message') or 'refused by the broker')}"
            )
        fill = _filled(api_key, res.get("orderid"))
        if fill is not True:
            raise DeltaSpreadError(
                "The short buy-back has not filled, so the hedge was kept. Check the order book, then sell the hedge yourself once the short is closed."
            )
        ok, res = _order(api_key, sp["hedge"]["symbol"], ex, "SELL", q, sp.get("product"))
        if ok is False:
            logger.warning(f"Delta spreads: hedge sale refused: {res.get('message')}")
            raise DeltaSpreadError(
                "The short is closed but the hedge sale was refused. The hedge is still held: sell it from the positions page."
            )
        if not _filled(api_key, res.get("orderid")):
            raise DeltaSpreadError(
                "The short is closed, but the hedge sale has not filled. Check the order book, and sell the hedge from the positions page if it is still held."
            )
        closed += q
    return closed


def _side_lock(underlying: str, side: str) -> threading.Lock:
    with _lock:
        return _place_locks.setdefault((underlying, side), threading.Lock())


def exit_side(api_key: str, underlying: str, side: str) -> dict:
    """Close every open spread of one side (call or put), each short first."""
    underlying = normalise_underlying(underlying)
    side = str(side or "").upper()
    if side not in ("CE", "PE"):
        raise DeltaSpreadError("Choose the call spread or the put spread.")
    lock = _side_lock(underlying, side)
    if not lock.acquire(blocking=False):
        raise DeltaSpreadError("An order for this spread is already going through.", 409)
    try:
        spreads = [s for s in open_spreads(api_key, underlying) if s["side"] == side]
        if not spreads:
            raise DeltaSpreadError("There is no open spread on this side.", 404)
        total = sum(_exit_one(api_key, s) for s in spreads)
        logger.info(f"Delta spreads: {underlying} {side} exited, {total} qty")
        return {"status": "success", "closed_qty": total}
    finally:
        lock.release()


def _refuse_unopenable(qty: int, lot: int, freeze: int | None) -> None:
    """Stop a flip whose other side could not be opened, before anything is closed."""
    if lot <= 0 or qty % lot:
        raise DeltaSpreadError(
            f"The open spread is {qty} qty, not a whole number of lots of the other side. "
            "Nothing was closed."
        )
    most = MAX_LOTS * lot if not freeze else min(MAX_LOTS * lot, freeze)
    if qty > most:
        raise DeltaSpreadError(
            f"The open spread is {qty} qty and at most {most} can be opened in one order, "
            "so it was not flipped. Nothing was closed: use Exit, then place the other side."
        )


def flip_side(api_key: str, underlying: str, side: str) -> dict:
    """Exit the open spread on side, then open the other side for the same lots."""
    underlying = normalise_underlying(underlying)
    side = str(side or "").upper()
    if side not in ("CE", "PE"):
        raise DeltaSpreadError("Choose the call spread or the put spread.")
    other = "PE" if side == "CE" else "CE"
    cur = todays(underlying)
    target = next((p for p in (cur or {}).get("pairs", []) if p["side"] == other), None)
    if not target or target.get("status") != "ready":
        raise DeltaSpreadError(
            "The other side has no ready spread to flip into. Re-pick first; nothing was closed."
        )
    lot = int(target["lotsize"] or 0)
    held = sum(s["qty"] for s in open_spreads(api_key, underlying) if s["side"] == side)
    _refuse_unopenable(held, lot, _freeze_limit(target["short"]["symbol"], cur["exchange"]))
    closed = exit_side(api_key, underlying, side)["closed_qty"]
    if lot <= 0 or closed % lot:
        raise DeltaSpreadError(
            f"Closed {closed} qty, but it is not a whole number of lots, so nothing new was opened."
        )
    _last_place_at.pop((underlying, other), None)  # a flip is one deliberate action
    opened = place_pair(api_key, underlying, other, closed // lot)
    return {
        "status": "success",
        "closed_qty": closed,
        "opened_qty": opened["quantity"],
        "opened_side": other,
    }
