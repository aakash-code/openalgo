"""Morning Delta Spreads: two ready-made 2-leg spreads picked by delta at the open.

At 09:15 IST on trading days (and whenever the trader asks for a re-pick) the
nearest weekly chain of the underlying is read once, with Greeks, and two
spreads are picked:

    Bear call: SELL the call nearest 0.55 delta, BUY the call nearest 0.20 delta
    Bull put:  SELL the put nearest -0.55 delta, BUY the put nearest -0.20 delta

Delta comes from the option chain service's own Black-76 pass, priced off the
forward from the ATM call-put parity, so a gap open does not skew it the way
yesterday's close would.

The first minute after the open is thin, so a strike only qualifies when it
has traded today (volume above zero), has a price, and its bid-ask gap is at
most MAX_SPREAD_PCT of the price. Until both legs of a side qualify the side
reads "waiting for prices" and the job tries again every RETRY_SECONDS until
LAST_RETRY. A second automatic pick runs at 09:20, once deltas have settled,
unless the trader turned it off.

The day's picks are kept in memory, so the strikes stay fixed until a re-pick.
Nothing is ever placed automatically: placing is the trader's click, hedge
first, and a short that fails closes the hedge again.
"""

from __future__ import annotations

import os
import threading
from datetime import date, datetime, timedelta
from typing import Any

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from utils.logging import get_logger

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
SHORT_DELTA = 0.55
HEDGE_DELTA = 0.20
SHORT_BAND = (0.50, 0.60)
HEDGE_BAND = (0.15, 0.25)
MAX_SPREAD_PCT = 5.0
STRIKE_COUNT = 20
RETRY_SECONDS = 15
FIRST_PICK = (9, 15, 0)
SETTLED_PICK = (9, 20, 0)
LAST_RETRY = (9, 45)  # give up the morning retries after this

_lock = threading.Lock()
_picks: dict[tuple[str, str], dict[str, Any]] = {}  # (underlying, day) -> result
_settings = {"repick_at_920": True}
_scheduler: BackgroundScheduler | None = None


def _exchange_for(underlying: str) -> str:
    return "BFO" if underlying in ("SENSEX", "BANKEX", "SENSEX50") else "NFO"


def _nearest_expiry(underlying: str, exchange: str, api_key: str, today: date) -> str | None:
    """Nearest expiry that is after today (rolled on expiry day), as DDMMMYY."""
    from services.expiry_service import get_expiry_dates

    ok, res, _ = get_expiry_dates(underlying, exchange, "options", api_key)
    if not ok:
        return None
    for raw in res.get("data") or []:
        try:
            d = datetime.strptime(raw, "%d-%b-%y").date()
        except ValueError:
            continue
        if d > today:
            return d.strftime("%d%b%y").upper()
    return None


def _spread_pct(leg: dict) -> float | None:
    bid, ask, ltp = leg.get("bid") or 0, leg.get("ask") or 0, leg.get("ltp") or 0
    if bid <= 0 or ask <= 0 or ltp <= 0:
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


def pick_leg(chain: list[dict], side: str, target: float, band: tuple[float, float]) -> dict | None:
    """The tradable strike whose |delta| is nearest target, preferring one inside band."""
    key = "ce" if side == "CE" else "pe"
    best = None
    for row in chain:
        leg = row.get(key)
        ok, _ = _usable(leg)
        if not ok:
            continue
        d = abs(leg["delta"])
        rank = (0 if band[0] <= d <= band[1] else 1, abs(d - target))
        if best is None or rank < best[0]:
            best = (rank, row["strike"], leg, d)
    if best is None:
        return None
    rank, strike, leg, d = best
    return {
        "strike": strike,
        "symbol": leg["symbol"],
        "delta": round(d, 3),
        "ltp": leg["ltp"],
        "bid": leg.get("bid") or 0,
        "ask": leg.get("ask") or 0,
        "iv": leg.get("implied_volatility"),
        "lotsize": leg.get("lotsize") or 0,
        "in_band": rank[0] == 0,
    }


def build_pair(chain: list[dict], side: str) -> dict:
    """One spread for a side, or a waiting state with the reason."""
    short = pick_leg(chain, side, SHORT_DELTA, SHORT_BAND)
    hedge = pick_leg(chain, side, HEDGE_DELTA, HEDGE_BAND)
    name = "Bear call" if side == "CE" else "Bull put"
    if not short or not hedge or short["strike"] == hedge["strike"]:
        return {"side": side, "name": name, "status": "waiting", "message": "Waiting for prices"}
    credit = round(short["ltp"] - hedge["ltp"], 2)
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


def pick(
    api_key: str, underlying: str = "NIFTY", now: datetime | None = None, reason: str = "manual"
) -> tuple[bool, dict, int]:
    """Read the chain once and pick both spreads; stores the result for the day."""
    from services.option_chain_service import get_option_chain

    now = now or datetime.now(IST)
    underlying = underlying.upper()
    exchange = _exchange_for(underlying)
    expiry = _nearest_expiry(underlying, exchange, api_key, now.date())
    if not expiry:
        return (
            False,
            {"status": "error", "message": f"No upcoming {underlying} expiry was found."},
            404,
        )
    ok, res, code = get_option_chain(
        underlying, exchange, expiry, STRIKE_COUNT, api_key, with_greeks=True
    )
    if not ok:
        return (
            False,
            {
                "status": "error",
                "message": res.get("message") or "The option chain could not be read.",
            },
            code,
        )
    chain = res.get("chain") or []
    result = {
        "status": "success",
        "underlying": underlying,
        "exchange": exchange,
        "expiry": expiry,
        "spot": res.get("underlying_ltp"),
        "atm": res.get("atm_strike"),
        "picked_at": now.strftime("%H:%M:%S"),
        "reason": reason,
        "pairs": [build_pair(chain, "CE"), build_pair(chain, "PE")],
    }
    with _lock:
        _picks[(underlying, now.date().isoformat())] = result
    return True, result, 200


def todays(underlying: str = "NIFTY") -> dict | None:
    with _lock:
        return _picks.get((underlying.upper(), datetime.now(IST).date().isoformat()))


def set_repick_at_920(on: bool) -> None:
    with _lock:
        _settings["repick_at_920"] = bool(on)


def repick_at_920() -> bool:
    with _lock:
        return _settings["repick_at_920"]


# ── placing (trader action only) ────────────────────────────────────────────


def _order(
    api_key: str, symbol: str, exchange: str, action: str, qty: int, strategy: str
) -> tuple[bool, dict]:
    from services.place_order_service import place_order

    ok, res, _ = place_order(
        {
            "apikey": api_key,
            "strategy": strategy,
            "symbol": symbol,
            "exchange": exchange,
            "action": action,
            "quantity": str(qty),
            "pricetype": "MARKET",
            "product": "NRML",
            "price": "0",
            "trigger_price": "0",
            "disclosed_quantity": "0",
        },
        api_key=api_key,
    )
    return ok, res


def place_pair(api_key: str, underlying: str, side: str, lots: int) -> tuple[bool, dict, int]:
    """BUY the hedge, then SELL the short. A failed short closes the hedge."""
    cur = todays(underlying)
    pair = next((p for p in (cur or {}).get("pairs", []) if p["side"] == side), None)
    if not pair or pair.get("status") != "ready":
        return (
            False,
            {
                "status": "error",
                "message": "There is no ready spread for this side. Pick again first.",
            },
            400,
        )
    if lots < 1:
        return False, {"status": "error", "message": "Lots must be 1 or more."}, 400
    qty = lots * pair["lotsize"]
    ex = cur["exchange"]
    tag = "DeltaSpread"
    ok, res = _order(api_key, pair["hedge"]["symbol"], ex, "BUY", qty, tag)
    if not ok:
        return (
            False,
            {"status": "error", "message": f"Hedge order was not placed: {res.get('message')}"},
            400,
        )
    hedge_id = res.get("orderid")
    ok, res = _order(api_key, pair["short"]["symbol"], ex, "SELL", qty, tag)
    if not ok:
        back_ok, back = _order(api_key, pair["hedge"]["symbol"], ex, "SELL", qty, tag)
        msg = f"Short order was not placed ({res.get('message')}). "
        msg += (
            "The hedge was closed again."
            if back_ok
            else "Closing the hedge also failed: close it by hand."
        )
        return False, {"status": "error", "message": msg}, 400
    return (
        True,
        {
            "status": "success",
            "hedge_order": hedge_id,
            "short_order": res.get("orderid"),
            "quantity": qty,
        },
        200,
    )


# ── the morning job ─────────────────────────────────────────────────────────


def _morning(reason: str) -> None:
    """Pick, retrying every RETRY_SECONDS while a side still waits for prices."""
    try:
        from utils.trading_calendar import is_trading_day

        now = datetime.now(IST)
        if not is_trading_day(now.date()):
            return
        if reason == "09:20" and not repick_at_920():
            return
        from database.auth_db import get_first_available_api_key

        api_key = get_first_available_api_key()
        if not api_key:
            logger.info("Delta spreads: no API key yet, morning pick skipped")
            return
        underlying = (
            os.getenv("DELTA_SPREAD_UNDERLYING", "NIFTY").strip().strip("'\"").upper() or "NIFTY"
        )
        # The 09:15 retries hand over to the 09:20 pick when that one is on.
        last = SETTLED_PICK[:2] if reason == "09:15" and repick_at_920() else LAST_RETRY
        stop = now.replace(hour=last[0], minute=last[1], second=0, microsecond=0)
        import time

        while True:
            ok, res, _ = pick(api_key, underlying, reason=reason)
            waiting = not ok or any(p["status"] != "ready" for p in res.get("pairs", []))
            if not waiting:
                logger.info(f"Delta spreads: {underlying} picked at {res['picked_at']} ({reason})")
                return
            if datetime.now(IST) + timedelta(seconds=RETRY_SECONDS) > stop:
                logger.info(
                    f"Delta spreads: {underlying} still waiting for prices at the retry limit"
                )
                return
            time.sleep(RETRY_SECONDS)
    except Exception:
        logger.exception("Delta spreads morning pick failed")


def init_delta_spread_scheduler() -> None:
    """Start the 09:15 and 09:20 jobs once per process. DELTA_SPREAD_ENABLED=false turns them off."""
    global _scheduler
    if os.getenv("DELTA_SPREAD_ENABLED", "true").strip().strip("'\"").lower() in (
        "0",
        "false",
        "no",
        "off",
    ):
        return
    with _lock:
        if _scheduler is not None:
            return
        s = BackgroundScheduler(timezone=IST)
        for (h, m, sec), why in ((FIRST_PICK, "09:15"), (SETTLED_PICK, "09:20")):
            s.add_job(
                _morning,
                CronTrigger(day_of_week="mon-fri", hour=h, minute=m, second=sec, timezone=IST),
                args=[why],
                id=f"delta_spread_{why}",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
        s.start()
        _scheduler = s
