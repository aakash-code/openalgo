"""StockMojo's call and put vega lines, read with the trader's own StockMojo login (fork).

Vega Analysis's StockMojo reading needs about 33 broker histories per
underlying and day, and every history request in OpenAlgo waits its turn in
one paced queue, so a stock opened for the first time took 12 to 25 seconds
and spent the broker's request allowance. StockMojo serves the same two lines
for every F&O stock and index in one small request, so when the trader has
connected a StockMojo account those lines are read from there, and OpenAlgo's
own calculation is the fallback.

The login is the trader's: `db/stockmojo_auth.json` (owner-only, never in
git) holds the access and session tokens StockMojo's own site keeps after a
sign-in. Nothing here signs in, and no value from that file is ever logged.

Off unless VEGA_SOURCE=stockmojo_first, so an install that has not asked for
it computes every line itself exactly as before.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx
import pytz

from utils.httpx_client import get_httpx_client
from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
BASE_URL = "https://data.stockmojo.in"
REQUEST_TIMEOUT_S = 8.0
# StockMojo's own page refreshes its live lines every 30 seconds.
LIVE_TTL_S = 30
# The symbol and expiry lists change once a day at most.
CATALOGUE_TTL_S = 6 * 3600
# After StockMojo refuses the login on a live request (a plan that ended, a
# token revoked), it is not asked again for this long: every chart refresh
# would otherwise send one more refused request.
REFUSED_PAUSE_S = 600
# Spacing between two requests, so a page of charts opening together does not
# arrive at StockMojo as a burst.
MIN_GAP_S = 0.25
SOURCES = ("stockmojo_first", "own")
# A Telegram warning of one kind goes out at most this often.
WARN_EVERY_S = 6 * 3600
# The plan's end is announced once it is this close.
PLAN_ENDING_NOTICE_S = 24 * 3600
MINUTE_FORMAT = "%Y-%m-%d %H:%M:%S"

_DEFAULT_AUTH_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "db", "stockmojo_auth.json"
)

_catalogue_cache: LockedTTLCache = LockedTTLCache(maxsize=1, ttl=CATALOGUE_TTL_S)
_catalogue_lock = threading.Lock()
_live_cache: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=LIVE_TTL_S)
_past_cache: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=6 * 3600)
# A past day StockMojo refused (outside the plan's history) is not asked again
# for an hour.
_past_refused: LockedTTLCache = LockedTTLCache(maxsize=512, ttl=3600)
_fetch_locks = KeyedLocks(name="stockmojo-vega")
_pace_lock = threading.Lock()
_state: dict[str, float] = {"next_request_at": 0.0, "refused_until": 0.0}
_warned_at: dict[str, float] = {}
_warn_lock = threading.Lock()
_WARN_REFUSED = (
    "StockMojo refused the saved login, so Vega Analysis is showing OpenAlgo's own "
    "calculation, which is slower for stocks. Your StockMojo plan may have ended: "
    "renew it, or sign in to StockMojo again so the saved login can be refreshed."
)
_WARN_EXPIRED = (
    "The saved StockMojo login has expired, so Vega Analysis is showing OpenAlgo's own "
    "calculation. Sign in to StockMojo again so the saved login can be refreshed."
)


class StockMojoUnavailable(Exception):
    """StockMojo cannot answer this request; the message is written for the trader."""


@dataclass(frozen=True)
class VegaDay:
    """One session of StockMojo's vega lines, one entry per minute."""

    times: list[str]
    call_change: list[float | None]
    put_change: list[float | None]
    future: list[float | None]
    atm: float | None
    avg_call: float | None
    avg_put: float | None
    expiry: date
    as_of: str | None
    strike_mode: str = "auto"


def vega_source() -> str:
    """Where the StockMojo reading comes from: "stockmojo_first" or "own"."""
    value = os.getenv("VEGA_SOURCE", "own").strip().lower()
    return value if value in SOURCES else "own"


def _auth_file() -> str:
    return os.getenv("STOCKMOJO_AUTH_FILE", "").strip() or _DEFAULT_AUTH_FILE


def _credentials() -> tuple[str, str]:
    """The (access, session) tokens, or StockMojoUnavailable saying what is missing."""
    try:
        with open(_auth_file(), encoding="utf-8") as fh:
            stored = json.load(fh)
    except FileNotFoundError as missing:
        raise StockMojoUnavailable("StockMojo is not connected on this server.") from missing
    except (OSError, ValueError) as unreadable:
        logger.warning("stockmojo: the login file could not be read")
        raise StockMojoUnavailable(
            "The saved StockMojo login could not be read; sign in to StockMojo again."
        ) from unreadable
    access = stored.get("access_token") if isinstance(stored, dict) else None
    session = stored.get("session_token") if isinstance(stored, dict) else None
    if not isinstance(access, str) or not isinstance(session, str) or not access or not session:
        raise StockMojoUnavailable(
            "The saved StockMojo login is incomplete; sign in to StockMojo again."
        )
    expires = stored.get("token_expires")
    if isinstance(expires, (int, float)) and expires <= time.time():
        warn_once("expired", _WARN_EXPIRED)
        raise StockMojoUnavailable(
            "The saved StockMojo login has expired; sign in to StockMojo again."
        )
    _note_plan_end(stored.get("plan_ends"))
    return access, session


def _note_plan_end(plan_ends: Any) -> None:
    """Warn once when the StockMojo plan ends within a day."""
    if not isinstance(plan_ends, str):
        return
    try:
        ends = datetime.fromisoformat(plan_ends.replace("Z", "+00:00"))
    except ValueError:
        return
    if ends.tzinfo is None:
        return
    left = ends.timestamp() - time.time()
    if 0 < left <= PLAN_ENDING_NOTICE_S:
        when = ends.astimezone(IST).strftime("%d %b %H:%M")
        warn_once(
            "plan_ending",
            f"Your StockMojo plan ends on {when} IST. After that Vega Analysis shows "
            "OpenAlgo's own calculation, which is slower for stocks, until the plan is renewed.",
        )


def warn_once(kind: str, text: str) -> bool:
    """Send one Telegram warning of this kind per WARN_EVERY_S. True when it was sent."""
    now = time.monotonic()
    with _warn_lock:
        last = _warned_at.get(kind)
        if last is not None and now - last < WARN_EVERY_S:
            return False
        _warned_at[kind] = now
    _send_telegram(text)
    return True


def _send_telegram(text: str) -> None:
    """To the admin's Telegram, when the bot is on and their notifications are."""
    try:
        from database.auth_db import get_first_available_api_key, verify_api_key
        from database.telegram_db import get_telegram_user_by_username
        from services.telegram_alert_service import alert_executor, telegram_alert_service

        if not telegram_alert_service.is_bot_active():
            return
        api_key = get_first_available_api_key()
        username = verify_api_key(api_key) if api_key else None
        user = get_telegram_user_by_username(username) if username else None
        if not user or not user.get("notifications_enabled"):
            return
        alert_executor.submit(telegram_alert_service.send_alert_sync, user["telegram_id"], text)
    except Exception:
        logger.exception("stockmojo: could not send the Telegram warning")


def _wait_turn() -> None:
    with _pace_lock:
        now = time.monotonic()
        start = max(now, _state["next_request_at"])
        _state["next_request_at"] = start + MIN_GAP_S
    if start > now:
        time.sleep(start - now)


def _get_json(path: str) -> Any:
    _wait_turn()
    response = get_httpx_client().get(f"{BASE_URL}{path}", timeout=REQUEST_TIMEOUT_S)
    response.raise_for_status()
    return response.json()


def _post_json(path: str, body: dict[str, Any], live: bool) -> Any:
    """POST with the saved login. Refusals and failures become StockMojoUnavailable."""
    if live and time.monotonic() < _state["refused_until"]:
        raise StockMojoUnavailable(_REFUSED)
    access, session = _credentials()
    _wait_turn()
    try:
        response = get_httpx_client().post(
            f"{BASE_URL}{path}",
            json=body,
            headers={"j": access, "t": session, "Accept": "application/json"},
            timeout=REQUEST_TIMEOUT_S,
        )
    except httpx.TimeoutException as slow:
        raise StockMojoUnavailable("StockMojo did not answer in time.") from slow
    except httpx.TransportError as down:
        raise StockMojoUnavailable("StockMojo could not be reached.") from down
    if response.status_code in (401, 403):
        if live:
            _state["refused_until"] = time.monotonic() + REFUSED_PAUSE_S
            logger.warning("stockmojo: live request refused (%s); pausing", response.status_code)
            warn_once("refused", _WARN_REFUSED)
        raise StockMojoUnavailable(_REFUSED if live else _PAST_REFUSED)
    if response.status_code != 200:
        logger.warning("stockmojo: %s answered %s", path, response.status_code)
        raise StockMojoUnavailable("StockMojo could not answer just now.")
    try:
        return response.json()
    except ValueError as garbled:
        raise StockMojoUnavailable("StockMojo sent an answer OpenAlgo could not read.") from garbled


_REFUSED = (
    "StockMojo refused the saved login; your StockMojo plan may have ended. "
    "Renew it, or sign in to StockMojo again."
)
_PAST_REFUSED = "StockMojo has no data for that day on your plan."


def parse_catalogue(symbols: Any, instruments: Any) -> dict[str, Any]:
    """Name -> StockMojo id, and id -> {expiry date: expiry id}, from the two lists."""
    names: dict[str, int] = {}
    for row in symbols.get("g", []) if isinstance(symbols, dict) else []:
        if isinstance(row, list) and len(row) >= 3 and isinstance(row[0], int):
            names[str(row[2]).upper()] = row[0]
    expiries: dict[int, dict[date, int]] = {}
    listed = instruments.get("k", {}) if isinstance(instruments, dict) else {}
    for sym_id, by_id in listed.items() if isinstance(listed, dict) else []:
        if not isinstance(by_id, dict):
            continue
        dates: dict[date, int] = {}
        for exp_id, day in by_id.items():
            try:
                dates[date.fromisoformat(str(day))] = int(exp_id)
            except ValueError:
                continue
        try:
            expiries[int(sym_id)] = dates
        except ValueError:
            continue
    return {"names": names, "expiries": expiries}


def _catalogue() -> dict[str, Any]:
    held = _catalogue_cache.get("all")
    if held is not None:
        return held
    with _catalogue_lock:
        held = _catalogue_cache.get("all")
        if held is not None:
            return held
        try:
            built = parse_catalogue(_get_json("/symbols"), _get_json("/instruments"))
        except (httpx.HTTPError, ValueError) as failed:
            logger.warning("stockmojo: symbol list could not be loaded: %s", type(failed).__name__)
            raise StockMojoUnavailable("StockMojo's symbol list could not be loaded.") from failed
        if not built["names"]:
            raise StockMojoUnavailable("StockMojo's symbol list came back empty.")
        _catalogue_cache["all"] = built
        return built


def pick_expiry(listed: dict[date, int], wanted: date | None, day: date) -> tuple[date, int] | None:
    """The wanted expiry if StockMojo lists it, else (no wanted one) the nearest on or after day."""
    if wanted is not None:
        exp_id = listed.get(wanted)
        return (wanted, exp_id) if exp_id is not None else None
    later = sorted(d for d in listed if d >= day)
    return (later[0], listed[later[0]]) if later else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def parse_vega_day(raw: Any, expiry: date, strike_mode: str = "auto") -> VegaDay:
    """StockMojo's answer as a VegaDay; StockMojoUnavailable when it holds no minutes."""
    if not isinstance(raw, dict) or not isinstance(raw.get("t"), list) or not raw["t"]:
        raise StockMojoUnavailable("StockMojo has no vega data for that session.")
    times = [str(t) for t in raw["t"]]
    n = len(times)

    def column(key: str) -> list[float | None]:
        values = raw.get(key)
        values = values if isinstance(values, list) else []
        return [_number(values[i]) if i < len(values) else None for i in range(n)]

    lts = raw.get("lts")
    return VegaDay(
        times=times,
        call_change=column("cv"),
        put_change=column("pv"),
        future=column("f"),
        atm=_number(raw.get("atm")),
        avg_call=_number(raw.get("ac")),
        avg_put=_number(raw.get("ap")),
        expiry=expiry,
        as_of=str(lts) if lts else None,
        strike_mode=strike_mode,
    )


def fetch_vega_day(
    underlying: str,
    expiry: date | None,
    day: date | None,
    today: date,
    strike_mode: str = "auto",
) -> VegaDay:
    """One session of StockMojo's vega lines: the latest one when day is None or today.

    strike_mode is StockMojo's own: "auto" re-centres the strikes on the latest
    minute's ATM, "fixed" keeps the opening minute's.

    Raises:
        StockMojoUnavailable: not connected, refused, not listed, or no answer.
    """
    catalogue = _catalogue()
    sym_id = catalogue["names"].get(underlying.upper())
    if sym_id is None:
        raise StockMojoUnavailable(f"StockMojo has no vega data for {underlying.upper()}.")
    live = day is None or day >= today
    chosen = pick_expiry(catalogue["expiries"].get(sym_id, {}), expiry, day or today)
    if chosen is None:
        raise StockMojoUnavailable(f"StockMojo does not list that {underlying.upper()} expiry.")
    exp_day, exp_id = chosen
    mode = "fixed" if strike_mode == "fixed" else "auto"
    key = (sym_id, exp_id, None if live else day, mode)
    cache = _live_cache if live else _past_cache
    with _fetch_locks.hold(key):
        held = cache.get(key)
        if held is not None:
            return held
        if not live and key in _past_refused:
            raise StockMojoUnavailable(_PAST_REFUSED)
        body: dict[str, Any] = {"symbol": sym_id, "expiry": exp_id, "mode": mode}
        if not live and day is not None:
            body["dt"] = day.isoformat()
        try:
            raw = _post_json("/live/vega/analysis" if live else "/vega/analysis", body, live)
        except StockMojoUnavailable as refused:
            if not live and str(refused) == _PAST_REFUSED:
                _past_refused[key] = True
            raise
        parsed = parse_vega_day(raw, exp_day, mode)
        cache[key] = parsed
        return parsed


def _bucket_ends(times: list[datetime], minutes: int) -> list[int]:
    """Index of the last minute in each candle of `minutes`, candles counted from 09:15."""
    ends: list[int] = []
    last_bucket = None
    for i, t in enumerate(times):
        since_open = (t.hour * 60 + t.minute) - (9 * 60 + 15)
        bucket = since_open // minutes
        if bucket == last_bucket:
            ends[-1] = i
        else:
            ends.append(i)
            last_bucket = bucket
    return ends


def to_vega_data(day_lines: VegaDay, underlying: str, interval: str) -> dict[str, Any]:
    """The /vegaanalysis "data" answer built from StockMojo's lines.

    The lines are changes since the open, so a longer candle takes its last
    minute's value. Each time is the candle's start, as OpenAlgo's own
    calculation sends it.
    """
    minutes = int(interval.rstrip("m"))
    rows = [
        i
        for i in range(len(day_lines.times))
        if day_lines.call_change[i] is not None or day_lines.put_change[i] is not None
    ]
    if not rows:
        raise StockMojoUnavailable("StockMojo has no vega minutes for that session yet.")
    stamps = [IST.localize(datetime.strptime(day_lines.times[i], MINUTE_FORMAT)) for i in rows]
    ends = _bucket_ends(stamps, minutes)
    starts = [0] + [e + 1 for e in ends[:-1]]
    pick = [rows[e] for e in ends]
    call = [day_lines.call_change[i] for i in pick]
    put = [day_lines.put_change[i] for i in pick]
    future = [day_lines.future[i] for i in pick]
    empty: list[float | None] = [None] * len(pick)
    return {
        "underlying": underlying.upper(),
        "date": day_lines.times[0][:10],
        "expiry": day_lines.expiry.strftime("%d%b%y").upper(),
        "interval": interval,
        "atm": day_lines.atm,
        "strike_mode": day_lines.strike_mode,
        "method": "stockmojo",
        "window": 15,
        "call_strikes": [],
        "put_strikes": [],
        "strikes": [],
        "future_symbol": None,
        "priced_on": "future",
        "rate": 0.0,
        "time": [int(stamps[s].timestamp()) for s in starts],
        "spot": list(empty),
        "future": future,
        "synthetic_future": list(future),
        "ce_impact": call,
        "pe_impact": put,
        "ce_change": list(call),
        "pe_change": list(put),
        "ce_level": list(empty),
        "pe_level": list(empty),
        "avg_ce_vega": day_lines.avg_call,
        "avg_pe_vega": day_lines.avg_put,
        "strike_table": [],
        "missing_legs": [],
        "source": "stockmojo",
        "data_time": day_lines.as_of or day_lines.times[rows[-1]],
    }
