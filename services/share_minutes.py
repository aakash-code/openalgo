"""One pool of today's one-minute candles for every F&O share and its future (fork).

TradeFinder's checks read five-minute candles of about 190 names. Asked for one
name at a time that was two history requests a name every five minutes, while
background history may start 15 a minute: one round took 25 minutes, so a badge
could be that late, and every other background read waited behind it. A broker
that answers the last finished minute of 500 names in one request
(``broker/<name>/api/minute_candles.py``) fills this pool with one request a
minute for the shares and one for the futures.

* The futures are read here only while the minute candle collector is off: it
  already holds them (services/minute_collector.py).
* A name with a minute missing, after a restart for example, is asked of history
  once and its gaps are filled, by services/tf_today_candles.py.
* Runs on the TradeFinder recorder's scheduler, so it stops with the panel's
  switch. Nothing is written to disk: history has these candles.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from services import minute_collector
from services.minute_collector import IST, Board
from services.tf_session import GRACE_SECONDS, session_open
from utils.db_sessions import releases_scoped_sessions
from utils.logging import get_logger

logger = get_logger(__name__)

SHARES, FUTURES = "NSE", "NFO"
# After the minute candle collector's own requests (its SWEEP_SECOND).
SWEEP_SECOND = 20

_boards: dict[str, Board] = {}
_lock = threading.Lock()


def _names(exchange: str, now: datetime) -> list[str]:
    """What to follow on one exchange today, only what the contract list knows."""
    from database.token_db import get_tokens_bulk

    held = minute_collector.futures_of_the_expiry(now.date())
    names = sorted(held) if exchange == SHARES else sorted(f for _, f in held.values())
    tokens = get_tokens_bulk([(name, exchange) for name in names])
    return [name for name, token in zip(names, tokens, strict=True) if token]


def _board(exchange: str, now: datetime) -> Board | None:
    """Today's board of one exchange, made at the first sweep of the session."""
    from database.market_calendar_db import get_effective_session_window

    with _lock:
        held = _boards.get(exchange)
        if held is not None and held.day == now.date():
            return held
        window = get_effective_session_window(now.date(), exchange)
        if window is None:
            return None
        names = _names(exchange, now)
        if not names:
            return None
        opens, closes = (
            datetime.fromtimestamp(window[k] / 1000, IST) for k in ("start_ms", "end_ms")
        )
        board = Board(now.date(), names, opens, closes)
        logger.info(f"share minutes: following {len(names)} names on {exchange}")
        _boards[exchange] = board
        return board


def _exchanges() -> tuple[str, ...]:
    return (SHARES,) if minute_collector.enabled() else (SHARES, FUTURES)


@releases_scoped_sessions
def sweep() -> None:
    """One minute's reading. Runs on the scheduler; never raises."""
    now = datetime.now(IST)
    opens = session_open(now)
    if opens is None or now.timestamp() < opens:
        return
    for exchange in _exchanges():
        try:
            broker = minute_collector.broker_module("minute_candles")
            board = _board(exchange, now) if broker else None
            if broker is None or board is None:
                return
            token, module = broker

            def ask(symbols: Sequence[str], venue: str = exchange) -> dict[str, list[Any]]:
                return dict(module.latest_minutes(token, symbols, venue))  # noqa: B023 - called in this turn

            minute_collector.collect(board, ask, module.MAX_CONTRACTS, lambda: datetime.now(IST))
        except Exception:
            logger.exception(f"share minutes: {exchange} was not read this minute")


def follows(symbol: str, exchange: str) -> bool:
    """Whether the pool keeps this name today, its minutes whole or not."""
    if exchange == FUTURES and minute_collector.enabled():
        return True
    board = _boards.get(exchange)
    return board is not None and board.day == datetime.now(IST).date() and symbol in board.symbols


def today(symbol: str, exchange: str) -> tuple[bool, pd.DataFrame | None]:
    """(whole, candles) of one name today. Not whole: a minute is missing, ask history.

    A board lets its newest minute be on its way. From GRACE_SECONDS on that minute is
    wanted too, or a five-minute candle was kept without its last minute.
    """
    now = datetime.now(IST) + timedelta(seconds=60 - GRACE_SECONDS)
    if exchange == FUTURES and minute_collector.enabled():
        return minute_collector.session_candles(symbol, exchange, now.date(), now)
    board = _boards.get(exchange)
    if board is None or board.day != now.date():
        return False, None
    return board.session(symbol, now)


def fill(symbol: str, exchange: str, candles: pd.DataFrame, asked: datetime) -> None:
    """Fill a name's missing minutes from history, no further than its last candle.

    The history call answers a refused request with no candles or fewer, so a
    minute after the last one it gave is left missing, never marked untraded.
    """
    if candles.empty:
        return
    reached = candles.index[-1].to_pydatetime() + timedelta(minutes=2)
    until = min(asked, reached)
    if exchange == FUTURES and minute_collector.enabled():
        minute_collector.heal(symbol, exchange, candles, until)
        return
    board = _boards.get(exchange)
    if board is not None and board.day == asked.date():
        board.heal(symbol, candles, board.minute_of(until) - 2)
