"""
Previous-session open interest for every NSE F&O contract, from one file.

"Change in OI" is today's open interest minus the previous session's close.
Today's arrives free with the option chain; the anchor used to cost one broker
history call per leg, so opening a chart on an underlying nobody had looked at
yet spent 30-90 seconds on ~80 calls before it could draw its change columns.

NSE publishes that anchor for the whole market after every close: the F&O
bhavcopy, one zipped CSV per trading day, ~1.1 MB, a row per contract carrying
its closing open interest. One download answers every underlying, every expiry
and every strike at once, so switching symbols stops touching the broker.

Verified against the figure `oi_profile_service._previous_session_oi` is pinned
to: NIFTY22SEP2623200PE read 7,467,135 in the 16-Sep-2026 file with a day's
change of 2,914,210, which is exactly the 4,552,925 close of 15-Sep that NSE
reported. Same units as the broker's feed - no lot-size conversion.

BSE publishes the same UDiFF layout for BFO (SENSEX, BANKEX), as a plain CSV
rather than a zip; it is read the same way. Checked 26-Oct to 23-Nov-2026: the
BSE file's SENSEX open interest matched the broker's to a median 0.3%, same
units. Crypto has no file and keeps the per-leg fallback in `oi_profile_service`.
"""

from __future__ import annotations

import csv
import io
import re
import threading
import zipfile
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import NamedTuple

import pytz
from cachetools import TTLCache

from database.market_calendar_db import get_effective_session_window, is_market_holiday
from utils.httpx_client import get_httpx_client
from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger

logger = get_logger(__name__)

_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{day}_F_0000.csv.zip"
_BSE_URL = (
    "https://www.bseindia.com/download/BhavCopy/Derivative/BhavCopy_BSE_FO_0_0_0_{day}_F_0000.CSV"
)
_SOURCES = {
    "NFO": (_URL, "https://www.nseindia.com/"),
    "BFO": (_BSE_URL, "https://www.bseindia.com/"),
}
# nsearchives serves the file to anything with a browser User-Agent; unlike
# www.nseindia.com it needs no warmed cookie (see services/nse_events_service).
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}
_TIMEOUT = 30.0

# How far back to look for the newest published file. Covers a long weekend
# plus consecutive holidays; past that, something is wrong and the per-leg
# fallback should take over rather than a walk down the calendar.
_MAX_LOOKBACK_DAYS = 10

# One parsed file is ~18,000 entries, a few MB. Keyed by the session it anchors
# (exchange, session), never by the date: before the open the session on
# screen is the last one. A key is read for at most a day (from the open
# before, or a load after midnight, to the open after), so the TTL is a day;
# four entries hold NFO's and BFO's sessions either side of the open.
_CACHE_TTL = 24 * 60 * 60
_book_cache: TTLCache = TTLCache(maxsize=4, ttl=_CACHE_TTL)  # (exchange, session)
_lock = threading.Lock()

# A failed resolve must not be retried on every miss - nor cached for the day,
# or an NSE hiccup at 09:15 would cost the whole session.
_RETRY_AFTER_SECONDS = 600
_failed_at: dict[tuple[str, date], float] = {}

# One download per session at a time. After a restart the warm-up, the anchor
# worker and the Writer Flow recorder ask within seconds of each other; on
# 9-Dec-2026 at 13:23 two downloads of one file finished 8 s apart, and a
# caller arriving during the first gained nothing from it.
_loading = KeyedLocks(name="nse_bhavcopy")

_IST = pytz.timezone("Asia/Kolkata")

# NSE and BSE options trade from 09:15; before it the open interest on screen
# is the last session's close.
SESSION_OPEN = dtime(9, 15)
# (exchange, IST date, before the open) -> the session on screen; today's only.
_sessions: dict[tuple[str, date, bool], date] = {}

# The leading name of an OpenAlgo option symbol: everything before its DDMMMYY
# expiry. `NIFTY22SEP2623200PE` -> `NIFTY`, `TVSMOTOR29SEP263850CE` -> `TVSMOTOR`.
# The month is a real one: any three letters read `360ONE29DEC26FUT` as the name `3`.
_UNDERLYING_RE = re.compile(r"^(.+?)\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}")


class Bhavcopy(NamedTuple):
    """One session's closing open interest, keyed by OpenAlgo option symbol."""

    trade_date: date
    oi: dict[str, float]
    # Underlyings the file carries. A contract missing from `oi` whose
    # underlying is here genuinely held no open interest that session; one
    # whose underlying is absent means the file cannot speak for it at all.
    underlyings: frozenset[str]
    # Each option's closing price, for the strikes a live window does not
    # fetch: the levels' gamma solves their volatility from it.
    close: dict[str, float] = {}
    # Each option's last traded price and the session's volume in units (not
    # lots): what the option chain still shows for a contract until it trades.
    last: dict[str, tuple[float, float]] = {}


def _option_symbol(ticker: str, expiry: str, strike: str, option_type: str) -> str | None:
    """Build the OpenAlgo symbol for one bhavcopy row, or None if unreadable.

    `[Base][DDMMMYY][Strike][CE/PE]`, with the strike written the way the
    symbol master writes it: whole numbers bare, fractions kept (`292.5`).
    """
    try:
        expiry_part = datetime.strptime(expiry, "%Y-%m-%d").strftime("%d%b%y").upper()
        value = float(strike)
    except (TypeError, ValueError):
        return None
    strike_part = int(value) if value == int(value) else value
    return f"{ticker}{expiry_part}{strike_part}{option_type}"


def _rows(raw: bytes):
    """The file's CSV rows: NSE zips it, BSE serves it plain."""
    if raw[:2] != b"PK":
        yield from csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        return
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        name = next((n for n in archive.namelist() if n.lower().endswith(".csv")), None)
        if name is None:
            raise ValueError("bhavcopy archive holds no CSV")
        with archive.open(name) as handle:
            yield from csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8"))


def closing_prices(raw: bytes) -> dict[str, float]:
    """{symbol: closing price} for every option in the file with one."""
    out: dict[str, float] = {}
    for row in _rows(raw):
        option_type = (row.get("OptnTp") or "").strip()
        if option_type not in ("CE", "PE"):
            continue
        symbol = _option_symbol(
            (row.get("TckrSymb") or "").strip(),
            (row.get("XpryDt") or "").strip(),
            row.get("StrkPric"),
            option_type,
        )
        try:
            price = float(row.get("ClsPric") or 0)
        except (TypeError, ValueError):
            continue
        if symbol and price > 0:
            out[symbol] = price
    return out


def last_trades(raw: bytes, exchange: str = "NFO") -> dict[str, tuple[float, float]]:
    """{symbol: (last traded price, volume in units)} for every option with a last price.

    The two exchanges count volume differently, seen in the 8-Dec-2026 files:
    NSE in contracts (NIFTY 15DEC26 22900CE: 3, which the option chain showed
    as 195 at 65 a lot), BSE in units (SENSEX 10DEC26 70800PE: 1080, as the
    chain showed it).
    """
    out: dict[str, tuple[float, float]] = {}
    for row in _rows(raw):
        option_type = (row.get("OptnTp") or "").strip()
        if option_type not in ("CE", "PE"):
            continue
        symbol = _option_symbol(
            (row.get("TckrSymb") or "").strip(),
            (row.get("XpryDt") or "").strip(),
            row.get("StrkPric"),
            option_type,
        )
        try:
            price = float(row.get("LastPric") or 0)
            volume = float(row.get("TtlTradgVol") or 0)
            lot = float(row.get("NewBrdLotQty") or 0)
        except (TypeError, ValueError):
            continue
        if exchange == "NFO":
            if lot <= 0:
                continue
            volume *= lot
        if symbol and price > 0:
            out[symbol] = (price, volume)
    return out


def _parse(raw: bytes) -> tuple[dict[str, float], frozenset[str]]:
    """Read the CSV (zipped or plain) into {symbol: closing OI} plus the names it covers."""
    oi: dict[str, float] = {}
    underlyings: set[str] = set()
    # A ticker with any row whose OI will not parse cannot be spoken for: one of
    # its contracts would be missing from `oi` while the ticker looked covered,
    # which reads as "held no open interest" and anchors it at zero.
    unreadable: set[str] = set()
    for row in _rows(raw):
        option_type = (row.get("OptnTp") or "").strip()
        if option_type not in ("CE", "PE"):
            continue
        ticker = (row.get("TckrSymb") or "").strip()
        symbol = _option_symbol(
            ticker, (row.get("XpryDt") or "").strip(), row.get("StrkPric"), option_type
        )
        if not symbol:
            continue
        underlyings.add(ticker)
        try:
            oi[symbol] = float(row.get("OpnIntrst") or 0)
        except (TypeError, ValueError):
            unreadable.add(ticker)
    return oi, frozenset(underlyings - unreadable)


class _NseUnavailable(Exception):
    """NSE could not be reached or refused the request: not a missing file."""


def _download(day: date, exchange: str = "NFO") -> bytes | None:
    """The file for one date, or None if NSE published none for it.

    Raises _NseUnavailable when NSE did not answer the question at all, so the
    caller stops searching instead of reading an outage as ten missing dates.
    """
    template, referer = _SOURCES[exchange]
    url = template.format(day=day.strftime("%Y%m%d"))
    try:
        response = get_httpx_client().get(
            url, headers={**_HEADERS, "Referer": referer}, timeout=_TIMEOUT
        )
    except Exception as e:
        logger.warning(f"Could not reach NSE for the {day} bhavcopy", exc_info=True)
        raise _NseUnavailable from e
    if response.status_code == 404:
        return None  # not a trading day, or not published yet
    if response.status_code != 200:
        logger.warning(f"NSE refused the {day} bhavcopy")
        raise _NseUnavailable
    return response.content


def _newest_before(cutoff: date, exchange: str = "NFO") -> Bhavcopy | None:
    """The newest published file strictly before `cutoff`."""
    for back in range(1, _MAX_LOOKBACK_DAYS + 1):
        day = cutoff - timedelta(days=back)
        try:
            raw = _download(day, exchange)
        except _NseUnavailable:
            # The broker fallback is better than walking ten dates of timeouts.
            return None
        if raw is None:
            continue
        try:
            oi, underlyings = _parse(raw)
        except Exception:
            if exchange == "BFO":
                continue  # BSE answers a holiday with a page, not a 404
            logger.exception(f"Could not read the {day} bhavcopy")
            return None
        if not oi:
            continue  # no options in it: a holiday's placeholder, not a session
        logger.info(f"Loaded {exchange} open interest for {day}: {len(oi)} option contracts")
        try:
            close = closing_prices(raw)
        except Exception:
            logger.exception(f"Could not read the closing prices in the {day} file")
            close = {}
        try:
            last = last_trades(raw, exchange)
        except Exception:
            logger.exception(f"Could not read the last trades in the {day} file")
            last = {}
        return Bhavcopy(day, oi, underlyings, close, last)
    return None


def _displayed_session(today: date, exchange: str = "NFO", before_open: bool = False) -> date:
    """The session the chart's *current* open interest belongs to.

    On a trading day that is today once the session has opened, and stays
    today after the close: the anchor is the previous session all day, which
    is what the day's change is measured against. Before the open
    (`before_open`) the open interest on screen is still the last session's
    close, so that session is the one displayed. Anchored on its own file it
    read as no change: at 03:56 on 9-Dec-2026 NIFTY 15DEC26 showed calls +1.40
    lakh, puts +4.62 lakh (change PCR 3.30), only the gap between the broker's
    last reading and NSE's settled figure, where 8 Dec's build was calls +2.95
    Cr, puts +2.75 Cr. On a holiday or weekend it is the last session that
    traded, so a chart opened on a Saturday still shows Friday's build.
    """
    try:
        if not before_open and not is_market_holiday(today, exchange):
            return today
    except Exception:
        # A calendar that will not answer is no reason to skip the anchor; a
        # weekday is the overwhelmingly common case and reads correctly.
        logger.warning("Could not read the market calendar; assuming today trades", exc_info=True)
        return today
    for back in range(1, _MAX_LOOKBACK_DAYS + 1):
        day = today - timedelta(days=back)
        try:
            if not is_market_holiday(day, exchange):
                return day
        except Exception:
            return today
    return today


def _last_opened_session(now: datetime, exchange: str) -> date:
    """The last day whose trading hours have begun, for an exchange with no file (MCX).

    Its hours are the calendar's own: MCX opens at 09:00, and on some holidays
    only for the evening. By the plain date, the close read before the open was
    the one before the last session, and kept under the new day it was still
    used after it: the day's change covered two sessions. The date stands when
    the calendar will not say.
    """
    for back in range(_MAX_LOOKBACK_DAYS + 1):
        day = now.date() - timedelta(days=back)
        window = get_effective_session_window(day, exchange)
        if window and window["start_ms"] <= now.timestamp() * 1000:
            return day
    return now.date()


def displayed_session(exchange: str, now: datetime | None = None) -> date:
    """The session on screen now (_displayed_session), remembered for the day.

    The calendar cannot change within a day, so each answer is kept: a request
    pays the calendar read once per exchange, day and side of the open. An
    exchange the files do not cover (MCX) goes by its own trading hours.
    """
    now = now.astimezone(_IST) if now is not None else datetime.now(_IST)
    if exchange not in _SOURCES:
        return _last_opened_session(now, exchange)
    key = (exchange, now.date(), now.time() < SESSION_OPEN)
    with _lock:
        known = _sessions.get(key)
    if known is not None:
        return known
    session = _displayed_session(now.date(), exchange, key[2])
    with _lock:
        for k in [k for k in _sessions if k[1] != now.date()]:
            del _sessions[k]
        _sessions[key] = session
    return session


def _session_before(day: date, exchange: str = "NFO") -> date | None:
    """The last trading session strictly before `day`, or None if the calendar
    will not say. Used to check that the file found is the one expected."""
    for back in range(1, _MAX_LOOKBACK_DAYS + 1):
        candidate = day - timedelta(days=back)
        try:
            if not is_market_holiday(candidate, exchange):
                return candidate
        except Exception:
            logger.warning("Could not read the market calendar", exc_info=True)
            return None
    return None


def previous_session_oi(
    exchange: str, record_failure: bool = True, session: date | None = None
) -> Bhavcopy | None:
    """
    Closing open interest for every NSE option, as of the session before the
    one on screen. Downloads once and serves the parsed file thereafter.

    Blocking - call it from the anchor worker, never from a request.

    Args:
        exchange: Options exchange: NFO (NSE's file) or BFO (BSE's). Anything else returns None.
        record_failure: False for a speculative warm-up. A failed warm-up then
            leaves no retry cooldown behind, so the first chart after NSE
            recovers still tries the file instead of falling back per leg.
        session: The session to anchor; the one on screen now when omitted.

    Returns:
        The parsed file, or None when NSE cannot supply one.
    """
    exchange = (exchange or "").upper()
    if exchange not in _SOURCES:
        return None

    displayed = session or displayed_session(exchange)
    # Keyed by the session, not the date: the file read before the open
    # anchors the last session, and must not answer for today's.
    key = (exchange, displayed)
    with _lock:
        cached = _book_cache.get(key)
    if cached is not None:
        return cached
    with _loading.hold(key):
        return _load(exchange, displayed, record_failure)


def _load(exchange: str, displayed: date, record_failure: bool) -> Bhavcopy | None:
    """previous_session_oi's download, run by one caller per session at a time.

    A caller that waited for another's download finds its file here, or the
    failure it recorded.
    """
    key = (exchange, displayed)
    with _lock:
        cached = _book_cache.get(key)
        if cached is not None:
            return cached
        failed = _failed_at.get(key)
    if failed is not None and (datetime.now(_IST).timestamp() - failed) < _RETRY_AFTER_SECONDS:
        return None

    book = _newest_before(displayed, exchange)

    # The walk back takes the newest file it finds. If NSE has not published the
    # session before the one on screen yet, that is an older session's file,
    # and anchoring on it would report two days of build as one, cached for
    # half a day. Refuse it: the per-leg broker fallback has the right anchor.
    expected = _session_before(displayed, exchange)
    if book is not None and expected is not None and book.trade_date < expected:
        logger.warning(
            f"NSE has not published the {expected} bhavcopy yet (newest is "
            f"{book.trade_date}); anchors fall back to per-leg history"
        )
        book = None

    with _lock:
        if book is None:
            if record_failure:
                for k in [k for k in _failed_at if k[1] != displayed]:
                    del _failed_at[k]  # only this session's attempts matter
                _failed_at[key] = datetime.now(_IST).timestamp()
            logger.warning("No NSE bhavcopy available; anchors fall back to per-leg history")
        else:
            _book_cache[key] = book
            _failed_at.pop(key, None)
    return book


def cached_previous_session_oi(exchange: str, session: date | None = None) -> Bhavcopy | None:
    """The parsed file if it is already in hand, without downloading one.

    Safe to call from a request: after the first underlying of the day has
    warmed it, every later symbol switch is answered from here with no network
    at all. `session` names the session it must anchor (the one a page
    shows); without it, the session on screen now.
    """
    exchange = (exchange or "").upper()
    if exchange not in _SOURCES:
        return None
    key = (exchange, session or displayed_session(exchange))
    with _lock:
        return _book_cache.get(key)


def warm_up(exchange: str, now: datetime | None = None) -> None:
    """Load the file for the session on screen, and before the open for today's too.

    Blocking: startup calls it on its own thread. A restart after midnight
    would otherwise hold only the last session's anchor at 09:15, and the
    levels and Smart OI read only what is in memory.
    """
    now = now.astimezone(_IST) if now is not None else datetime.now(_IST)
    shown = displayed_session(exchange, now)
    previous_session_oi(exchange, record_failure=False, session=shown)
    if shown != now.date() and now.time() < SESSION_OPEN:
        try:
            trades_today = not is_market_holiday(now.date(), exchange)
        except Exception:
            logger.warning("Could not read the market calendar for the warm-up", exc_info=True)
            return
        if trades_today:
            previous_session_oi(exchange, record_failure=False, session=now.date())


def underlying_of(symbol: str) -> str | None:
    """The underlying an OpenAlgo option symbol names, or None."""
    match = _UNDERLYING_RE.match(symbol or "")
    return match.group(1) if match else None
