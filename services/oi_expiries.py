"""Open interest of the expiries after the nearest, minute by minute, for OI Change (fork).

The OI Flow recorder holds the nearest expiry of NIFTY and SENSEX. This reads the
five after it, every strike, 500 contracts to a request: two requests a minute for
NIFTY and about four for SENSEX. While the broker's allowance runs low a minute is
left out, and the next one read carries its change.

It runs with the minute candle collector (services/minute_collector.py).
OI_EXPIRIES_ENABLED=false turns it off.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from datetime import date, datetime
from functools import partial
from typing import Any

import pandas as pd

from database.minute_lake import MinuteLake
from services import broker_allowance, fno_calendar
from services import minute_collector as minutes
from services.oi_change import IST_SECONDS, MOST_EXPIRIES
from services.stock_oi import PREPARE_FROM, Board
from utils import broker_call_stats
from utils.broker_backpressure import BrokerBusyError
from utils.db_sessions import releases_scoped_sessions
from utils.logging import get_logger

logger = get_logger(__name__)

IST = minutes.IST
UNDERLYINGS = ("NIFTY", "SENSEX")
# After the nearest expiry's own reading, before the minute candles are asked for.
READ_SECOND = 8
_COLUMNS = ["underlying", "expiry", "strike", "side", "symbol", "minute", "price", "volume", "oi"]
LAKES = {
    name: MinuteLake(f"OI_EXPIRIES_{name}_DIR", f"db/oi_expiries/{name}", _COLUMNS)
    for name in UNDERLYINGS
}

_boards: dict[str, Board] = {}
_last_read: dict[str, int] = {}
_lock = threading.Lock()


def enabled() -> bool:
    """OI_EXPIRIES_ENABLED: on unless switched off."""
    raw = os.getenv("OI_EXPIRIES_ENABLED", "true").strip().strip("'\"").lower()
    return raw not in ("0", "false", "no", "off")


def contracts(name: str, day: date) -> pd.DataFrame:
    """Every strike of the expiries after the nearest, as many as a chart offers."""
    from services.live_option_book import get_book

    rows = []
    exchange = fno_calendar.options_exchange(name)
    for expiry in fno_calendar.expiries(name, day, day)[1:MOST_EXPIRIES]:
        held = get_book().contracts(name, exchange, f"{expiry:%d%b%y}".upper())
        rows += [
            (name, expiry.isoformat(), float(strike), side, symbol)
            for symbol, (strike, side, _lot) in held.items()
        ]
    return pd.DataFrame(rows, columns=_COLUMNS[:5]).drop_duplicates("symbol")


def _board(name: str, now: datetime) -> Board | None:
    """Today's board, made once a day and taken back after a restart."""
    from services.option_greeks_service import session_close

    with _lock:
        held = _boards.get(name)
        if held is not None and held.day == now.date():
            return held
        closes = session_close(fno_calendar.options_exchange(name), now.date())
        opens = IST.localize(datetime(now.year, now.month, now.day, 9, 15))
        if closes is None or closes <= opens:
            return None
        listed = contracts(name, now.date())
        if listed.empty:
            raise LookupError(f"No later expiry of {name} is in the symbol table yet")
        board = Board(now.date(), listed, opens, closes, LAKES[name])
        board.restore(LAKES[name].load_parts(now.date()))
        logger.info(f"later expiries: following {len(board.symbols)} {name} contracts")
        _boards[name] = board
        return board


def collect(board: Board, ask: minutes.Ask, size: int, clock: Callable[[], datetime]) -> int:
    """Read the minute just finished. A contract not answered keeps its reading before."""
    finished = board.minute_of(clock()) - 1
    if not 0 <= finished < board.minutes:
        return 0
    kept = 0
    left = board.missing(finished, None)
    for i in range(0, len(left), size):
        # A later reading is the next minute's: kept as this one, it would be wrong.
        if board.minute_of(clock()) - 1 != finished:
            return kept
        if not broker_allowance.spare(broker_allowance.KEEP_FROM_OPEN_INTEREST):
            logger.warning("later expiries: the broker's allowance is low; minute left out")
            return kept
        asked = left[i : i + size]
        broker_call_stats.note("oi_expiries", "quotes", len(asked))
        try:
            answer = ask(asked)
        except BrokerBusyError as busy:
            logger.warning(f"later expiries: {busy}")
            return kept
        except Exception:
            logger.exception("later expiries: one request failed")
            continue
        if board.minute_of(clock()) - 1 == finished:
            kept += board.record(answer, finished)
    return kept


def _answer(module: Any, token: str, exchange: str, symbols: list[str]) -> dict[str, Any]:
    return dict(module.latest_readings(token, symbols, exchange))


@releases_scoped_sessions
def read_later_expiries() -> None:
    """One minute's reading. Runs on the collector's scheduler; never raises."""
    from utils.trading_calendar import is_trading_day

    now = datetime.now(IST)
    if not enabled() or not is_trading_day(now.date()) or (now.hour, now.minute) < PREPARE_FROM:
        return
    for name in UNDERLYINGS:
        try:
            broker = minutes.broker_module("open_interest")
            board = _board(name, now) if broker else None
            if broker is None or board is None:
                continue
            token, module = broker
            exchange = fno_calendar.options_exchange(name)

            ask = partial(_answer, module, token, exchange)
            collect(board, ask, module.MAX_CONTRACTS, lambda: datetime.now(IST))
            done = board.minute_of(now)
            _last_read[name] = done
            if done > 0 and (done % minutes.FLUSH_MINUTES == 0 or done >= board.minutes):
                board.flush(done)
        except Exception:
            logger.exception(f"later expiries: {name} was not read this minute")


@releases_scoped_sessions
def finish_later_expiries() -> None:
    """After the close: write the last minutes, join the day's file, drop what is too old."""
    for name in UNDERLYINGS:
        try:
            with _lock:
                board = _boards.get(name)
            if board is not None:
                board.flush(board.minutes)
            today = datetime.now(IST).date()
            for day in [*LAKES[name].unfinished_days(today), today]:
                LAKES[name].finish_day(day)
            LAKES[name].prune(minutes.keep_days())
        except Exception:
            logger.exception(f"later expiries: {name}'s day could not be finished")


def keep_unsaved() -> None:
    """At shutdown: put the readings not on disk yet there."""
    for board in list(_boards.values()):
        board.flush(max(0, board.minute_of(datetime.now(IST))))


def minutes_read(name: str) -> int:
    """The last session minute read today, so an answer made from it is made once."""
    return _last_read.get(name, 0)


def readings(name: str, day: date) -> pd.DataFrame:
    """The later expiries' readings of a day: time, expiry, strike, side, symbol, volume, oi."""
    kept = ["expiry", "strike", "side", "symbol", "volume", "oi"]
    lake = LAKES.get(name)
    if lake is None:
        return pd.DataFrame(columns=["time", *kept])
    board = _boards.get(name)
    rows = board.frame() if board is not None and board.day == day else lake.load_parts(day)
    seconds = pd.to_datetime(rows["minute"]).astype("datetime64[s]").astype("int64")
    return pd.DataFrame({"time": seconds - IST_SECONDS, **{k: rows[k] for k in kept}})
