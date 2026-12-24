"""Fill the minutes the candle collector missed, in the evening (fork).

A contract's kept day is used only when no minute of it is missing, so one
missed minute sends that contract back to the broker each time a chart first
opens the day. After the close, this asks the broker's history for the
contracts with a gap, one request each, and writes them into the day's file.

* Only the missing minutes are filled: a recorded one is never changed.
* It stops while the broker's allowance is low (KEEP_FROM_FILLS) and goes on at
  the next run, newest day first.
* On with MINUTE_CANDLES_ENABLED; MINUTE_CANDLES_FILL_GAPS=false turns it off.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from itertools import batched
from typing import Any

import pandas as pd

from database import candle_lake
from services import broker_allowance, minute_collector, strict_history
from services.minute_collector import EXCHANGE, IST, Board
from utils.db_sessions import releases_scoped_sessions
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

# Days looked back over. An expired contract has no history left to ask for.
DAYS_BACK = 5
# Contracts filled between two writes of the day's file, and what a stop can lose.
BATCH = 1000
# Refusals in a row after which the broker is left alone until the next run.
REFUSALS = 3
# Contracts whose history cannot fill them, not asked for again until tomorrow.
_unfillable: LockedTTLCache = LockedTTLCache(maxsize=50_000, ttl=20 * 3600)


def enabled() -> bool:
    """MINUTE_CANDLES_FILL_GAPS: on unless switched off."""
    raw = os.getenv("MINUTE_CANDLES_FILL_GAPS", "true").strip().strip("'\"").lower()
    return raw not in ("0", "false", "no", "off")


def with_gaps(day: date) -> list[str]:
    """The contracts of a finished day with a minute missing that history may still fill."""
    minutes = minute_collector.session_minutes(day) or 0
    kept = candle_lake.minutes_of(day)
    return sorted(s for s, n in kept.items() if n < minutes and (day, s) not in _unfillable)


def _history(symbol: str, day: date) -> pd.DataFrame | None:
    """The broker's candles of one contract's day, or None when it lists none any more.

    Raises:
        ConnectionError: the broker refused, which is not a contract without trades.
    """
    answer = strict_history.one_day(symbol, EXCHANGE, day)
    if answer is None:
        return None
    ok, body, _ = answer
    if not ok:
        raise ConnectionError(body.get("message"))
    rows: list[dict[str, Any]] = body["data"]
    stamps = pd.to_datetime([row["timestamp"] for row in rows], unit="s", utc=True)
    columns = ["open", "high", "low", "close", "volume"]
    return pd.DataFrame(rows, columns=columns, index=stamps.tz_convert(IST))


def _reaches(candles: pd.DataFrame, recorded: pd.DataFrame) -> bool:
    """Whether history goes as far as the trades recorded: a cut-off answer proves no gap empty."""
    traded = recorded.loc[recorded["close"].notna(), "minute"]
    if traded.empty:
        return True
    return not candles.empty and candles.index[-1] >= traded.max().tz_localize(IST)


def _fill(day: date, symbols: Sequence[str]) -> tuple[int, bool]:
    """Fill one batch of a day. Returns (contracts filled, whether to go on)."""
    minutes = minute_collector.session_minutes(day)
    if not minutes:
        return 0, False
    opens = IST.localize(datetime(day.year, day.month, day.day, 9, 15))
    rows = candle_lake.load_contracts(day, symbols)
    recorded = dict(tuple(rows.groupby("symbol", observed=True)))
    filled = []
    answers: dict[str, pd.DataFrame] = {}
    refusals = 0
    go_on = True
    for symbol in symbols:
        if not broker_allowance.spare(broker_allowance.KEEP_FROM_FILLS, "history"):
            go_on = False
            break
        try:
            candles = _history(symbol, day)
        except ConnectionError as refused:
            refusals += 1
            if refusals >= REFUSALS:
                logger.warning(f"minute gaps: stopped for now: {refused}")
                go_on = False
                break
            continue
        refusals = 0
        if candles is None or not _reaches(candles, recorded[symbol]):
            _unfillable[(day, symbol)] = True
            continue
        answers[symbol] = candles
        filled.append(symbol)
    if filled:
        board = Board(day, filled, opens, opens + timedelta(minutes=minutes))
        board.restore(rows)
        for symbol in filled:
            board.heal(symbol, answers[symbol], minutes - 1)
        board.flush_whole()
        candle_lake.finish_day(day)
    return len(filled), go_on


@releases_scoped_sessions
def fill_gaps() -> None:
    """One evening run. Runs on the collector's scheduler; never raises."""
    if not enabled():
        return
    try:
        # Logged out, every contract would read as one the broker no longer lists.
        if minute_collector.broker_module("minute_candles") is None:
            return
        for day in reversed(candle_lake.days_kept()[-DAYS_BACK:]):
            left = with_gaps(day)
            for batch in batched(left, BATCH):
                filled, go_on = _fill(day, batch)
                if filled:
                    logger.info(f"minute gaps: {day}: {filled} contracts filled")
                if not go_on:
                    return
    except Exception:
        logger.exception("minute gaps: this run stopped; the next one goes on")
