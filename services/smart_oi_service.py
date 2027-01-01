"""Smart OI: call and put open interest totals over a strike window, minute by minute.

The chart study "Smart OI" (strategies/indicators/smart_oi.js) draws these:
the change in call and put open interest since the previous session's close,
put minus call, each bar's change in that (the Smart OI bar), call and put
volume, and the day's volume put-call ratio.

The numbers follow the definitions of StockMojo's Smart OI page, checked
against its own answer on 1-Dec-2026 (NIFTY 01DEC26):

- Change = open interest now less the previous session's official close,
  summed over the window. Smart OI's 20.06 Cr of calls at 10:55 is
  373,246,250 less 172,692,910. The official close is NSE's bhavcopy, the
  file the OI Profile anchors on: the record's last live reading (15:40 that
  day) is not final, because NSE settles open interest after it. Over the 31 strikes
  of the check the bhavcopy gave 111,267,325 calls and 137,995,845 puts,
  Smart OI's figures exactly; the 15:40 readings gave 3.5% more.
- The window is fixed for the whole day: the strike nearest the latest price
  and `strikes` either side (its "Auto ATM" with a range of 15 was 25,150 to
  26,650 with NIFTY near 25,916), so a strike does not enter or leave the
  totals as the price moves.
- A minute is labelled by the candle it closes: the recorder reads a minute's
  final state just after it ends (sample 10:55 is the state at the end of
  10:54), so its label is the sample time less one minute. With that, the
  totals agreed with Smart OI's to 0.000% median and 0.001% at most.
- Volume per minute is the change in each contract's day volume.

Pure apart from `smart_oi_payload`, which reads the record.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

LABEL_SHIFT = timedelta(minutes=1)
MAX_STRIKES = 40


def _gap(strikes: list[float]) -> float:
    gaps = sorted(b - a for a, b in zip(strikes, strikes[1:], strict=False) if b > a)
    return gaps[len(gaps) // 2] if gaps else 0.0


def window(held: list[float], price: float, strikes: int) -> list[float]:
    """The strike nearest `price` and `strikes` listed strikes either side."""
    held = sorted(set(held))
    if not held:
        return []
    atm = min(held, key=lambda k: abs(k - price))
    i = held.index(atm)
    return held[max(0, i - strikes) : i + strikes + 1]


def last_readings(samples: list[dict]) -> dict[tuple[float, str], int]:
    """Each contract's last open interest of a session: the previous close."""
    out: dict[tuple[float, str], int] = {}
    for s in sorted(samples, key=lambda r: r["sample_time"]):
        oi = s.get("oi")
        if oi:
            out[(float(s["strike"]), s["side"])] = int(oi)
    return out


def minute_totals(
    samples: list[dict],
    strikes: list[float],
    previous: dict[tuple[float, str], int] | None,
) -> dict:
    """Totals per minute over `strikes`.

    `previous` is the previous session's close per contract; None when the
    record holds no previous session, and then each contract is measured from
    its first reading today. A contract absent from a previous session that
    is held is new today: its whole open interest is today's change.

    A reading of 0 is "not sent", not every position closed. What was last
    known then stands, and before a contract's first reading that is its close:
    a strike nobody holds closed at 0, and is as well read as any other.
    """
    wanted = set(strikes)
    by_time: dict[datetime, list[dict]] = {}
    for s in samples:
        if float(s["strike"]) in wanted:
            by_time.setdefault(s["sample_time"], []).append(s)
    oi: dict[tuple[float, str], int] = {}
    vol: dict[tuple[float, str], int] = {}
    base: dict[tuple[float, str], int] = {}
    rows = []
    for t in sorted(by_time):
        moved = {"CE": 0, "PE": 0}
        for s in by_time[t]:
            key = (float(s["strike"]), s["side"])
            if s.get("oi"):
                oi[key] = int(s["oi"])
            elif previous is not None and key in previous:
                oi.setdefault(key, previous[key])
            if key in oi:
                base.setdefault(key, previous.get(key, 0) if previous is not None else oi[key])
            v = s.get("volume")
            if v is not None:
                v = int(v)
                # Day volume only rises; a smaller figure is a fresh count, not a sale undone.
                moved[s["side"]] += max(0, v - vol.get(key, 0))
                vol[key] = max(v, vol.get(key, 0))
        tot = {"CE": 0, "PE": 0}
        chg = {"CE": 0, "PE": 0}
        held = {"CE": 0, "PE": 0}
        for (k, side), v in oi.items():
            tot[side] += v
            chg[side] += v - base[(k, side)]
            held[side] += 1
        rows.append(
            {
                "time": t - LABEL_SHIFT,
                "call_oi": tot["CE"],
                "put_oi": tot["PE"],
                "call_chg": chg["CE"],
                "put_chg": chg["PE"],
                "call_vol": moved["CE"],
                "put_vol": moved["PE"],
                "held": held["CE"] + held["PE"],
            }
        )
    # Each contract's base and its last day volume, for the live minute (live_point).
    return {"rows": rows, "contracts": 2 * len(strikes), "base": base, "vol": vol}


def _at_close_until_traded(samples: list[dict], close: dict[tuple[float, str], int]) -> list[dict]:
    """A stock's readings, with each contract at its close until its first trade of the day.

    Until then the broker repeats the last figure it saw, which can miss the
    exchange's settled one. The OI Flow recorder corrects its own readings
    (oi_flow_recorder_service.untraded_today), so the indices need nothing here.
    """
    return [
        {**s, "oi": close[key]}
        if not s["volume"] and (key := (float(s["strike"]), s["side"])) in close
        else s
        for s in samples
    ]


def every_minute(rows: list[dict]) -> list[dict]:
    """The rows with each minute between two readings filled from the earlier one.

    Longer candles are counted by their first minute, which may not be one that
    was read. Nothing traded in a filled minute: its volume is in the next reading.
    """
    out: list[dict] = []
    for row in rows:
        while out and out[-1]["time"] + LABEL_SHIFT < row["time"]:
            before = out[-1]
            out.append(
                {**before, "time": before["time"] + LABEL_SHIFT, "call_vol": 0, "put_vol": 0}
            )
        out.append(row)
    return out


@dataclass(frozen=True)
class SmartOiView:
    """underlying and day; `strikes` either side of the strike nearest `centre`
    (the latest price when None), or every strike the record holds when 0."""

    underlying: str
    strikes: int = 15
    day: date | None = None
    centre: float | None = None


def smart_oi_payload(view: SmartOiView) -> dict:
    """The day's totals for the chart, from the live record.

    Not from the broker's one-minute candles: their open interest is another
    series. Checked on 1-Dec-2026 over the same 62 contracts, the candles'
    totals were 7 lakh from Smart OI's at the median and 177 lakh at worst,
    at every alignment tried, while the record's readings matched it exactly
    on most minutes. Smart OI reads the live chain each minute, as the
    recorder does.
    """
    import pytz

    from database.oi_flow_db import available_sessions, load_day
    from services import stock_oi

    # A past day is looked for as far back as it is.
    back = max(10, (_today() - view.day).days + 10) if view.day else 10
    held = [s for s in available_sessions(back) if s["underlying"] == view.underlying]
    today = [s for s in held if not view.day or s["trade_date"] == view.day]
    # The recorder holds the indices and commodities; the stocks are read apart.
    stock = None if held else stock_oi.session(view.underlying, view.day)
    if stock is not None:
        chosen = {"expiry": stock.expiry, "trade_date": stock.day}
        samples = stock.samples
    elif today:
        chosen = today[0]
        # The whole record: a fixed window needs every strike, not each minute's own ATM +-15.
        samples = load_day(view.underlying, chosen["expiry"], chosen["trade_date"], full_chain=True)
    else:
        when = f" on {view.day:%d %b %Y}" if view.day else " yet"
        return {"status": "empty", "message": f"Nothing recorded for {view.underlying}{when}."}
    day = chosen["trade_date"]
    before = [s for s in held if s["expiry"] == chosen["expiry"] and s["trade_date"] < day]
    previous = None
    prev_date = None
    anchor = "open"
    official = _official_close(day, samples)
    if official is not None:
        previous, prev_date = official
        anchor = "official close"
    elif before:
        prev_date = max(s["trade_date"] for s in before)
        # Every strike: a window wider than the near-money minutes would otherwise
        # count a contract's whole open interest as today's change.
        previous = last_readings(
            load_day(view.underlying, chosen["expiry"], prev_date, full_chain=True)
        )
        anchor = "last reading"
    spots = [s["spot"] for s in samples if s.get("spot")]
    every = sorted({float(s["strike"]) for s in samples})
    price = view.centre or (spots[-1] if spots else None)
    strikes = (
        window(every, price, min(view.strikes, MAX_STRIKES)) if price and view.strikes else every
    )
    if stock is not None and previous is not None:
        samples = _at_close_until_traded(samples, previous)
    live = minute_totals(samples, strikes, previous)
    if stock is not None:
        # Only what is followed: a side that is not listed, or that the broker never
        # answers, would leave every minute incomplete and the stock's chart blank.
        shown = set(strikes)
        live["contracts"] = len(
            {(k, s["side"]) for s in samples if (k := float(s["strike"])) in shown}
        )
    # A minute the recorder lost keeps the reading before it, and is counted for
    # the page to say so: history's open interest is another series (above).
    rows = every_minute(live["rows"])
    ist = pytz.timezone("Asia/Kolkata")
    if day == _today() and stock is None:
        symbols = {
            (float(s["strike"]), s["side"]): (s["symbol"], s.get("exchange") or "")
            for s in samples
            if float(s["strike"]) in set(strikes) and s.get("symbol")
        }
        _live_anchors[(view.underlying, view.strikes)] = {
            "symbols": symbols,
            "previous": previous,
            "base": dict(live["base"]),
            "vol": dict(live["vol"]),
            "contracts": live["contracts"],
            "last": rows[-1]["time"] if rows else None,
        }
        _pin(view.underlying, strikes)
    return {
        "status": "success",
        "underlying": view.underlying,
        "expiry": chosen["expiry"],
        "date": day.isoformat(),
        "from": prev_date.isoformat() if prev_date else None,
        # What the change is measured from: "official close" (NSE's file for
        # the session before), "last reading" (the record's previous session,
        # when the file cannot be had) or "open" (today's first reading).
        "anchor": anchor,
        "strikes": strikes,
        "all_strikes": every,
        "atm": min(every, key=lambda k: abs(k - price)) if price else None,
        # A stock is read at each 3 minute candle's close, and every
        # minute once somebody has it open: `sparse` when any minute is
        # carried from the reading before, `missed` the readings that were lost.
        "sparse": stock.sparse if stock is not None else False,
        "missed": stock.missed if stock is not None else len(rows) - len(live["rows"]),
        "gap": _gap(strikes),
        "contracts": live["contracts"],
        "oi_unit": "lots" if str(samples[0].get("exchange", "")).upper() == "MCX" else "quantity",
        "epochs": [int(ist.localize(r["time"]).timestamp()) for r in rows],
        **{
            k: [r[k] for r in rows]
            for k in ("call_oi", "put_oi", "call_chg", "put_chg", "call_vol", "put_vol", "held")
        },
    }


# What the live minute is measured against, per (underlying, strikes): the
# window's contracts, their base (the previous close) and their day volume
# at the last recorded minute. Written by every payload built for today.
_live_anchors = LockedTTLCache(maxsize=32, ttl=3600)


def _pin(underlying: str, strikes: list[float]) -> None:
    """Keep Smart OI's window live in the option book (when it is on)."""
    try:
        from services.live_option_book import enabled, get_book

        if enabled():
            get_book().pin(underlying, strikes)
    except Exception:
        logger.debug("Smart OI: could not pin the window", exc_info=True)


def live_point(view: SmartOiView) -> dict:
    """The minute in progress, from the live option book's ticks.

    The same totals as a recorded minute (change from the same base, over the
    same window), but from the feed right now, so the chart's last bar moves
    with the market instead of once a minute. Given only when every contract
    of the window has a fresh tick: otherwise its total would be missing a
    strike, and nothing is returned (with the reason).

    A contract that has not traded today holds its base, as the recorder has
    it: the feed repeats its last session, whole volume and all.
    """
    import pytz

    from database.market_calendar_db import ist_midnight_ms
    from services.live_option_book import (
        DEFAULT_MAX_AGE_S,
        earlier_session,
        enabled,
        get_book,
    )

    if not enabled():
        return {"status": "off", "message": "The live option book is off (OI_BOOK_ENABLED)."}
    anchors = _live_anchors.get((view.underlying, view.strikes))
    if not anchors or not anchors["symbols"]:
        return {"status": "waiting", "message": "Smart OI has not been read for today yet."}
    keys = {key: f"{exch}:{sym}" for key, (sym, exch) in anchors["symbols"].items()}
    book = get_book()
    # The feed only: this is asked every two seconds per open chart, and a
    # REST fallback here would be a broker call every two seconds.
    got = book.quotes(list(keys.values()), DEFAULT_MAX_AGE_S, caller="smart_oi_live", rest=False)
    base, last_vol = anchors["base"], anchors["vol"]
    previous = anchors["previous"]
    day_start_ms = ist_midnight_ms(_today())
    held = 0
    tot = {"CE": 0, "PE": 0}
    chg = {"CE": 0, "PE": 0}
    vol = {"CE": 0, "PE": 0}
    for key, k in keys.items():
        q = got.get(k)
        if not q:
            continue
        b = base.get(key, previous.get(key, 0) if previous is not None else None)
        untraded = b is not None and earlier_session(q, day_start_ms)
        # No open interest sent is a strike nobody holds only where nobody held it.
        oi = b if untraded else q.get("oi") or (0 if b == 0 else None)
        if oi is None:
            continue
        side = key[1]
        held += 1
        tot[side] += int(oi)
        chg[side] += int(oi) - (int(oi) if b is None else b)
        vol[side] += 0 if untraded else max(0, int(q.get("volume") or 0) - last_vol.get(key, 0))
    if held < anchors["contracts"]:
        return {
            "status": "incomplete",
            "message": f"{held} of {anchors['contracts']} contracts have a live reading right now.",
        }

    ist = pytz.timezone("Asia/Kolkata")
    now = datetime.now(ist).replace(second=0, microsecond=0)
    return {
        "status": "success",
        "epoch": int(now.timestamp()),
        "call_oi": tot["CE"],
        "put_oi": tot["PE"],
        "call_chg": chg["CE"],
        "put_chg": chg["PE"],
        # Volume since the last recorded minute: the minute in progress.
        "call_vol": vol["CE"],
        "put_vol": vol["PE"],
        "held": held,
        # Seconds since the feed last delivered anything: how live this is.
        "age": book.feed_lag(),
    }


# NSE's file for the session before a day, per (exchange, day). A handful of
# days at most is ever looked at, so the bound is small.
_books = LockedTTLCache(maxsize=16, ttl=12 * 3600)
_fetching: set[tuple[str, date]] = set()
_fetching_lock = threading.Lock()
# A file NSE could not give is not asked for again for this long.
_failed = LockedTTLCache(maxsize=16, ttl=15 * 60)


def official_close_book(exchange: str, day: date):
    """The exchange's file for the session before `day`, or None while it is not in hand.

    Never downloads in a request: it is then fetched in the background and used
    from the next refresh.
    """
    from services.nse_oi_bhavcopy import cached_previous_session_oi

    book = _books.get((exchange, day)) or cached_previous_session_oi(exchange, day)
    if book is None:
        _fetch_book(exchange, day)
    return book


def _official_close(day: date, samples: list[dict]):
    """(close per contract, its date) from NSE's file for the session before `day`, or None.

    The record's last live reading of a session is not final: NSE settles
    open interest after the session's last trade. Never downloads in a request: a file not in
    hand is fetched in the background and used from the next refresh.
    """
    from services.nse_oi_bhavcopy import underlying_of

    exchange = str(samples[0].get("exchange") or "").upper() if samples else ""
    book = official_close_book(exchange, day)
    if book is None:
        return None
    symbols = {(float(s["strike"]), s["side"]): s["symbol"] for s in samples if s.get("symbol")}
    if not symbols or underlying_of(next(iter(symbols.values()))) not in book.underlyings:
        return None
    return {key: int(book.oi.get(sym, 0)) for key, sym in symbols.items()}, book.trade_date


def _today() -> date:
    import pytz

    return datetime.now(pytz.timezone("Asia/Kolkata")).date()


def _fetch_book(exchange: str, day: date) -> None:
    """Fetch NSE's file for the session before `day` in the background, once at a time."""
    from services.nse_oi_bhavcopy import _newest_before, _session_before

    key = (exchange, day)
    with _fetching_lock:
        if key in _fetching or key in _failed or exchange not in ("NFO", "BFO"):
            return
        _fetching.add(key)

    def run():
        try:
            book = _newest_before(day, exchange)
            # The walk back takes the newest file it finds; when NSE has not
            # published the session before yet, that is an older session's,
            # and anchoring on it would count two days' build as one.
            expected = _session_before(day, exchange)
            if book is not None and (expected is None or book.trade_date == expected):
                _books[key] = book
            else:
                _failed[key] = True
                logger.warning(
                    f"Smart OI: NSE's {exchange} close for the session before {day} is not available yet"
                )
        except Exception:
            _failed[key] = True
            logger.exception(f"Smart OI: fetching the {exchange} close before {day} failed")
        finally:
            with _fetching_lock:
                _fetching.discard(key)

    threading.Thread(target=run, name="smart-oi-close", daemon=True).start()


def smart_oi_json(view: SmartOiView) -> bytes:
    return json.dumps(smart_oi_payload(view), separators=(",", ":"), default=str).encode()
