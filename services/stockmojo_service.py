"""StockMojo's call and put vega lines, read with the trader's own StockMojo login (fork).

Vega Analysis's StockMojo reading needs about 33 broker histories per
underlying and day, and every history request in OpenAlgo waits its turn in
one paced queue, so a stock opened for the first time took 12 to 25 seconds
and spent the broker's request allowance. StockMojo serves the same two lines
for every F&O stock and index in one small request, so when the trader has
connected a StockMojo account those lines are read from there, exactly as
StockMojo's own page shows them: the same minutes, candles, expiry and price
line. When StockMojo cannot answer, the reading says why instead of drawing a
different calculation that would not match StockMojo's page.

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
_state: dict[str, float] = {"next_request_at": 0.0, "refused_until": 0.0, "refused_login_at": 0.0}
_warned_at: dict[str, float] = {}
_warn_lock = threading.Lock()
_WARN_REFUSED = (
    "StockMojo refused the saved login, so Vega Analysis cannot show the StockMojo "
    "reading. Your StockMojo plan may have ended: renew it, or sign in to StockMojo "
    "again so the saved login can be refreshed."
)
_WARN_EXPIRED = (
    "The saved StockMojo login has expired, so Vega Analysis cannot show the StockMojo "
    "reading. Sign in to StockMojo again so the saved login can be refreshed."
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
    # StockMojo prices on the future ("fut") or on a synthetic future ("synth"),
    # and its page names the price line after it.
    price_label: str = "Future"


def vega_source() -> str:
    """Where the StockMojo reading comes from: "stockmojo_first" or "own"."""
    value = os.getenv("VEGA_SOURCE", "own").strip().lower()
    return value if value in SOURCES else "own"


def _auth_file() -> str:
    return os.getenv("STOCKMOJO_AUTH_FILE", "").strip() or _DEFAULT_AUTH_FILE


def _login_saved_at() -> float:
    """When the login file was last written; 0.0 when it is missing or unreadable."""
    try:
        return os.stat(_auth_file()).st_mtime
    except OSError:
        return 0.0


def _paused_for_refusal() -> bool:
    """True while a refused login holds back live requests.

    A login saved after the refusal (the server's automatic StockMojo sign-in, or
    one saved by hand) ends the pause at once, so the page does not wait it out.
    """
    if time.monotonic() >= _state["refused_until"]:
        return False
    if _login_saved_at() != _state["refused_login_at"]:
        _state["refused_until"] = 0.0
        return False
    return True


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
            f"Your StockMojo plan ends on {when} IST. After that Vega Analysis cannot show "
            "the StockMojo reading until the plan is renewed.",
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


def _read_int(text: str) -> int | float:
    """A JSON integer; StockMojo's bare "-0" stays a negative zero, as its page reads it.

    Its page prints that value as "-0.00", so turning it into 0 would print "0.00".
    """
    value = int(text)
    return -0.0 if value == 0 and text.startswith("-") else value


def _post_json(path: str, body: dict[str, Any], live: bool) -> Any:
    """POST with the saved login. Refusals and failures become StockMojoUnavailable."""
    if live and _paused_for_refusal():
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
            _state["refused_login_at"] = _login_saved_at()
            logger.warning("stockmojo: live request refused (%s); pausing", response.status_code)
            warn_once("refused", _WARN_REFUSED)
        raise StockMojoUnavailable(_REFUSED if live else _PAST_REFUSED)
    if response.status_code != 200:
        logger.warning("stockmojo: %s answered %s", path, response.status_code)
        raise StockMojoUnavailable("StockMojo could not answer just now.")
    try:
        return json.loads(response.text, parse_int=_read_int)
    except ValueError as garbled:
        raise StockMojoUnavailable("StockMojo sent an answer OpenAlgo could not read.") from garbled


_REFUSED = (
    "StockMojo refused the saved login; your StockMojo plan may have ended. "
    "Renew it, or sign in to StockMojo again."
)
_PAST_REFUSED = "StockMojo has no data for that day on your plan."


def _dated(by_id: Any) -> dict[int, date]:
    """{expiry id: "YYYY-MM-DD"} as {id: date}, skipping anything unreadable."""
    out: dict[int, date] = {}
    for exp_id, day in by_id.items() if isinstance(by_id, dict) else []:
        try:
            out[int(exp_id)] = date.fromisoformat(str(day))
        except ValueError:
            continue
    return out


def _open_on(by_day: Any) -> dict[str, dict[int, tuple[int, ...]]]:
    """{"YYYY-MM-DD": {symbol id: [expiry id, ...]}}: the expiries open on each day."""
    out: dict[str, dict[int, tuple[int, ...]]] = {}
    for day, by_sym in by_day.items() if isinstance(by_day, dict) else []:
        if not isinstance(by_sym, dict):
            continue
        row: dict[int, tuple[int, ...]] = {}
        for sym_id, ids in by_sym.items():
            if isinstance(ids, list):
                try:
                    row[int(sym_id)] = tuple(int(i) for i in ids)
                except (TypeError, ValueError):
                    continue
        out[str(day)] = row
    return out


def _option_tokens(listed: Any) -> dict[tuple[int, int], dict[int, float]]:
    """{"symbol:type:expiry:token": strike} as {(symbol id, expiry id): {token: strike}}."""
    out: dict[tuple[int, int], dict[int, float]] = {}
    for key, strike in listed.items() if isinstance(listed, dict) else []:
        parts = str(key).split(":")
        if len(parts) != 4:
            continue
        try:
            sym_id, kind, exp_id, token = (int(p) for p in parts)
            value = float(strike)
        except (TypeError, ValueError):
            continue
        if kind in (3, 4):
            out.setdefault((sym_id, exp_id), {})[token] = value
    return out


def _option_legs(listed: Any) -> dict[tuple[int, int], dict[float, dict[int, int]]]:
    """{"symbol:type:expiry:token": strike} as {(symbol id, expiry id): {strike: {3 or 4: token}}}."""
    out: dict[tuple[int, int], dict[float, dict[int, int]]] = {}
    for key, strike in listed.items() if isinstance(listed, dict) else []:
        parts = str(key).split(":")
        if len(parts) != 4:
            continue
        try:
            sym_id, kind, exp_id, token = (int(p) for p in parts)
            value = float(strike)
        except (TypeError, ValueError):
            continue
        if kind in (3, 4):
            out.setdefault((sym_id, exp_id), {}).setdefault(value, {})[kind] = token
    return out


def _future_expiries(listed: Any) -> dict[int, set[int]]:
    """{"symbol:2:expiry:token": ...} as {symbol id: the expiry ids with a future listed now}."""
    out: dict[int, set[int]] = {}
    for key in listed if isinstance(listed, dict) else []:
        parts = str(key).split(":")
        if len(parts) == 4 and parts[1] == "2":
            try:
                out.setdefault(int(parts[0]), set()).add(int(parts[2]))
            except ValueError:
                continue
    return out


def _special_sessions(by_day: Any) -> dict[str, tuple[str, str]]:
    """{"YYYY-MM-DD": [start, end]}: sessions outside the usual hours (Muhurat)."""
    out: dict[str, tuple[str, str]] = {}
    for day, bounds in by_day.items() if isinstance(by_day, dict) else []:
        if isinstance(bounds, list) and len(bounds) == 2:
            out[str(day)] = (str(bounds[0]), str(bounds[1]))
    return out


def parse_catalogue(symbols: Any, instruments: Any) -> dict[str, Any]:
    """StockMojo's symbol and expiry lists, as the vega page reads them.

    names: symbol -> id. expiries: id -> {expiry date: expiry id}, the expiries
    listed now (the Live list). history: id -> {expiry id: date} for every
    expiry, expired ones included, and open_on: day -> id -> the expiry ids
    open that day (the Historical list). days: the trading days, oldest first.
    ranges: id -> (first, last) day StockMojo has data for. indices: the ids
    StockMojo marks as an index. tokens: (id, expiry
    id) -> {option token: strike} for the expiries listed now, and legs: (id,
    expiry id) -> {strike: {3 (call) or 4 (put): token}}. futures: id ->
    the expiry ids with a future listed now. sessions: the
    days whose session is not the usual one, with their first and last minute.
    """
    symbols = symbols if isinstance(symbols, dict) else {}
    names: dict[str, int] = {}
    ranges: dict[int, tuple[str, str]] = {}
    indices: set[int] = set()
    for row in symbols.get("g", []):
        if isinstance(row, list) and len(row) >= 3 and isinstance(row[0], int):
            names[str(row[2]).upper()] = row[0]
            if len(row) >= 4 and row[3] is True:
                indices.add(row[0])
            if len(row) >= 7:
                ranges[row[0]] = (str(row[5]), str(row[6]))
    expiries: dict[int, dict[date, int]] = {}
    listed = instruments.get("k", {}) if isinstance(instruments, dict) else {}
    for sym_id, by_id in listed.items() if isinstance(listed, dict) else []:
        try:
            expiries[int(sym_id)] = {d: i for i, d in _dated(by_id).items()}
        except ValueError:
            continue
    history: dict[int, dict[int, date]] = {}
    for sym_id, by_id in (symbols.get("k") or {}).items():
        try:
            history[int(sym_id)] = _dated(by_id)
        except ValueError:
            continue
    days = sorted(str(d) for d in symbols.get("e", []) if isinstance(d, str))
    return {
        "names": names,
        "expiries": expiries,
        "history": history,
        "open_on": _open_on(symbols.get("h")),
        "days": days,
        "ranges": ranges,
        "tokens": _option_tokens(instruments.get("q") if isinstance(instruments, dict) else None),
        "legs": _option_legs(instruments.get("q") if isinstance(instruments, dict) else None),
        "futures": _future_expiries(
            instruments.get("q") if isinstance(instruments, dict) else None
        ),
        "sessions": _special_sessions(symbols.get("x")),
        "indices": indices,
    }


def expiries_on(catalogue: dict[str, Any], sym_id: int, day: date | None) -> dict[date, int]:
    """The expiries StockMojo's page offers: listed now (day None), or open on that day.

    A day StockMojo has no list for yet (today before its list updates) takes
    the expiries listed now that are on or after it.
    """
    listed: dict[date, int] = catalogue["expiries"].get(sym_id, {})
    if day is None:
        return dict(listed)
    ids = catalogue.get("open_on", {}).get(day.isoformat(), {}).get(sym_id)
    if not ids:
        return {d: i for d, i in listed.items() if d >= day}
    dated = catalogue.get("history", {}).get(sym_id, {})
    return {dated[i]: i for i in ids if i in dated and dated[i] >= day}


def catalogue() -> dict[str, Any]:
    """StockMojo's symbol, expiry and option lists (see parse_catalogue), kept for hours.

    Raises:
        StockMojoUnavailable: the lists could not be loaded.
    """
    return _catalogue()


def post(path: str, body: dict[str, Any], live: bool) -> Any:
    """POST to StockMojo with the saved login, paced and paused like every vega request.

    Raises:
        StockMojoUnavailable: not connected, refused, or no answer.
    """
    return _post_json(path, body, live)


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
        price_label="Future" if raw.get("src") == "fut" else "Synth Future",
    )


def fetch_vega_day(
    underlying: str,
    expiry: date | None,
    day: date | None,
    today: date,
    strike_mode: str = "auto",
) -> VegaDay:
    """One session of StockMojo's vega lines: its Live lines (day None) or a day's.

    A day, today included, is read from StockMojo's historical lines, as its own
    page does in Historical mode; they can differ from the Live lines of the
    same day. strike_mode is StockMojo's own: "auto" re-centres the strikes on
    the latest minute's ATM, "fixed" keeps the opening minute's.

    Raises:
        StockMojoUnavailable: not connected, refused, not listed, or no answer.
    """
    catalogue = _catalogue()
    sym_id = catalogue["names"].get(underlying.upper())
    if sym_id is None:
        raise StockMojoUnavailable(f"StockMojo has no vega data for {underlying.upper()}.")
    live = day is None
    chosen = pick_expiry(expiries_on(catalogue, sym_id, day), expiry, day or today)
    if chosen is None:
        raise StockMojoUnavailable(f"StockMojo does not list that {underlying.upper()} expiry.")
    exp_day, exp_id = chosen
    mode = "fixed" if strike_mode == "fixed" else "auto"
    key = (sym_id, exp_id, day, mode)
    # Today's historical lines still grow, so they are kept no longer than the live ones.
    cache = _live_cache if live or (day is not None and day >= today) else _past_cache
    with _fetch_locks.hold(key):
        held = cache.get(key)
        if held is not None:
            return held
        if not live and key in _past_refused:
            raise StockMojoUnavailable(_PAST_REFUSED)
        body: dict[str, Any] = {"symbol": sym_id, "expiry": exp_id, "mode": mode}
        if day is not None:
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


def calendar(underlying: str, day: date | None, today: date) -> dict[str, Any]:
    """What StockMojo's page offers for an underlying: its expiries and trading days.

    Live (day None) lists the expiries listed now; a day lists those open on it.
    prev_day and next_day step over weekends and holidays, as its page does, and
    latest_day is the day Historical mode opens on.

    Raises:
        StockMojoUnavailable: the lists could not be loaded, or the name is not on StockMojo.
    """
    catalogue = _catalogue()
    sym_id = catalogue["names"].get(underlying.upper())
    if sym_id is None:
        raise StockMojoUnavailable(f"StockMojo does not list {underlying.upper()}.")
    on = day or today
    expiries = sorted(expiries_on(catalogue, sym_id, day))
    first, last = catalogue.get("ranges", {}).get(sym_id, ("", ""))
    days: list[str] = [d for d in catalogue.get("days", []) if (not first or d >= first)]
    if last:
        days = [d for d in days if d <= last]
    stamp = on.isoformat()
    earlier = [d for d in days if d < stamp]
    later = [d for d in days if d > stamp and d <= today.isoformat()]
    return {
        "underlying": underlying.upper(),
        "expiries": [e.isoformat() for e in expiries],
        "days_to_expiry": [(e - on).days for e in expiries],
        "prev_day": earlier[-1] if earlier else None,
        "next_day": later[0] if later else None,
        "first_day": days[0] if days else None,
        "last_day": days[-1] if days else None,
        # The day Historical mode opens on: today, or the last trading day before it.
        "latest_day": next((d for d in reversed(days) if d <= today.isoformat()), None),
    }


def candle_picks(stamps: list[datetime], minutes: int) -> list[tuple[int, int]]:
    """(label minute, value minute) of each candle, exactly as StockMojo's page builds them.

    A candle starts at every minute whose distance from the first minute
    divides by `minutes`, and takes the value of the minute before the next
    candle starts (the last minute for the last candle). A day of two minutes
    or fewer is left as it is. So a starting minute StockMojo did not send
    folds its candle into the one before, as on StockMojo's own page.
    """
    if minutes <= 1 or len(stamps) <= 2:
        return [(i, i) for i in range(len(stamps))]
    first = stamps[0]
    labels = [
        i for i, t in enumerate(stamps) if int((t - first).total_seconds() // 60) % minutes == 0
    ]
    ends = [*labels[1:], len(stamps)]
    return [(start, max(start, end - 1)) for start, end in zip(labels, ends, strict=True)]


def to_vega_data(day_lines: VegaDay, underlying: str, interval: str) -> dict[str, Any]:
    """The /vegaanalysis "data" answer built from StockMojo's lines.

    The lines are changes since the open, so a longer candle takes its last
    minute's value, and each time is the candle's start: the candles StockMojo's
    own page builds from the same minutes.
    """
    minutes = int(interval.rstrip("m"))
    stamps = [IST.localize(datetime.strptime(t, MINUTE_FORMAT)) for t in day_lines.times]
    picks = [
        (label, value)
        for label, value in candle_picks(stamps, minutes)
        if day_lines.call_change[value] is not None or day_lines.put_change[value] is not None
    ]
    if not picks:
        raise StockMojoUnavailable("StockMojo has no vega minutes for that session yet.")
    pick = [value for _, value in picks]
    call = [day_lines.call_change[i] for i in pick]
    put = [day_lines.put_change[i] for i in pick]
    future = [day_lines.future[i] for i in pick]
    empty: list[float | None] = [None] * len(pick)
    starts = [int(stamps[label].timestamp()) for label, _ in picks]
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
        "time": starts,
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
        "price_label": day_lines.price_label,
        "data_time": day_lines.as_of or day_lines.times[pick[-1]],
    }
