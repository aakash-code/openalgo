"""Every F&O stock's open interest, read through the day for Smart OI (fork).

The OI Flow recorder holds the indices. This holds the stocks: every strike of
each stock's nearest expiry, about 15,000 contracts, 500 to a request.

* When: at the close of every 3 minute candle, which 15 minute candles close on
  too: 10 rounds in 30 minutes instead of 30. While the broker's allowance runs
  low, only at the close of every 15 minute candle, so charts keep their share.
  A stock somebody has open is read every minute from then on.
* A reading is given out only for minutes in which every contract of the stock
  was answered. A total missing a strike would look like open interest closed.
* It runs with the minute candle collector (services/minute_collector.py), on
  the same setting, and has the same reason to: one broker allowance.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

from database.minute_lake import MinuteLake
from database.stock_oi_lake import lake
from services import broker_allowance
from services import minute_collector as minutes
from utils import broker_call_stats
from utils.broker_backpressure import BrokerBusyError
from utils.db_sessions import releases_scoped_sessions
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = minutes.IST
EXCHANGE = minutes.EXCHANGE
# Seconds into a minute at which the one before it is read, before the candles are asked for.
SWEEP_SECOND = 2
# How often every stock is read, and how often while the broker's allowance runs low.
ROUND_MINUTES = 3
SLOW_ROUND_MINUTES = 15
# The list of contracts is made in the minute before the open, so the first reading is on time.
PREPARE_FROM = (9, 14)
_KEYS = ["underlying", "expiry", "strike", "side", "symbol"]

# Stocks somebody has open, read every minute until half an hour after the last look.
_watched: LockedTTLCache = LockedTTLCache(maxsize=40, ttl=30 * 60)


class Session(NamedTuple):
    """One stock's readings of one day, in the shape of the OI Flow record's samples."""

    expiry: str
    day: date
    samples: list[dict[str, Any]]
    # Minutes that should have been read and were not, and whether any minute is unread.
    missed: int
    sparse: bool


def due(minute: int, last: int, every: int = ROUND_MINUTES) -> bool:
    """Whether a session minute closes an `every` minute candle, or is the first or the last."""
    return minute in (0, last) or minute % every == every - 1


class Board:
    """Today's readings of a fixed list of contracts. Every method takes the lock."""

    def __init__(
        self,
        day: date,
        listed: pd.DataFrame,
        opens: datetime,
        closes: datetime,
        kept_in: MinuteLake = lake,
    ):
        self.day = day
        self._lake = kept_in
        self.listed = listed.reset_index(drop=True)
        self.symbols: list[str] = self.listed["symbol"].tolist()
        self.opens = opens
        self.minutes = max(1, int((closes - opens).total_seconds() // 60))
        self._row = {s: i for i, s in enumerate(self.symbols)}
        self._rows_of = {str(k): v for k, v in self.listed.groupby("underlying").indices.items()}
        shape = (len(self.symbols), self.minutes)
        self._read = np.zeros(shape, dtype=bool)
        self._paise = np.zeros(shape, dtype=np.int32)
        self._volume = np.zeros(shape, dtype=np.int64)
        self._oi = np.zeros(shape, dtype=np.int64)
        self._flushed = 0
        self._lock = threading.Lock()

    def minute_of(self, when: datetime) -> int:
        """The session minute a time falls in, from 0; negative before the open."""
        return int((when - self.opens).total_seconds() // 60)

    def record(self, answer: dict[str, Any], minute: int) -> int:
        """Keep an answer as the state at the end of `minute`."""
        kept = 0
        with self._lock:
            for symbol, reading in answer.items():
                row = self._row.get(symbol)
                if row is None:
                    continue
                self._paise[row, minute] = round(reading.price * 100)
                self._volume[row, minute] = reading.volume
                self._oi[row, minute] = reading.oi
                self._read[row, minute] = True
                kept += 1
        return kept

    def missing(self, minute: int, names: Sequence[str] | None) -> list[str]:
        """The contracts not read for a minute, of `names` only when given."""
        rows = np.arange(len(self.symbols))
        if names is not None:
            held = [self._rows_of[n] for n in names if n in self._rows_of]
            rows = np.sort(np.concatenate(held)) if held else rows[:0]
        with self._lock:
            left = rows[~self._read[rows, minute]]
        return [self.symbols[i] for i in left]

    def frame(self, rows: Any = None, start: int = 0, end: int | None = None) -> pd.DataFrame:
        """The readings kept, one row per contract and minute, in the lake's columns."""
        rows = np.arange(len(self.symbols)) if rows is None else rows
        with self._lock:
            at, minute = np.nonzero(self._read[rows, start:end])
            minute = minute + start
            row = rows[at]
            price = self._paise[row, minute] / 100.0
            volume, oi = self._volume[row, minute], self._oi[row, minute]
        out = self.listed.iloc[row].reset_index(drop=True)
        opens = np.datetime64(self.opens.replace(tzinfo=None), "s")
        out["minute"] = opens + minute.astype("timedelta64[m]")
        out["price"], out["volume"], out["oi"] = price, volume, oi
        return out

    def of(self, underlying: str) -> pd.DataFrame | None:
        """One stock's readings, or None when it is not followed or not read yet."""
        rows = self._rows_of.get(underlying)
        found = None if rows is None else self.frame(rows)
        return None if found is None or found.empty else found

    def flush(self, up_to: int) -> None:
        """Write the minutes before `up_to` that are not on disk yet."""
        end = min(up_to, self.minutes)
        if end <= self._flushed:
            return
        self._lake.write_part(self.day, self.frame(start=self._flushed, end=end))
        self._flushed = end

    def restore(self, rows: pd.DataFrame) -> None:
        """Take back what was on disk, after a restart during the session."""
        known = rows[rows["symbol"].isin(self._row)]
        if known.empty:
            return
        opens = pd.Timestamp(self.opens.replace(tzinfo=None))
        at = ((known["minute"] - opens).dt.total_seconds() // 60).astype(int).to_numpy()
        inside = (at >= 0) & (at < self.minutes)
        known, at = known[inside], at[inside]
        row = known["symbol"].map(self._row).to_numpy()
        with self._lock:
            self._paise[row, at] = np.rint(known["price"].to_numpy() * 100)
            self._volume[row, at] = known["volume"].to_numpy()
            self._oi[row, at] = known["oi"].to_numpy()
            self._read[row, at] = True
        self._flushed = int(at.max()) + 1 if len(at) else 0


_board: Board | None = None
_board_lock = threading.Lock()


def contracts(day: date) -> pd.DataFrame:
    """Every strike of each stock's nearest expiry, and that expiry's future."""
    from services.option_symbol_service import construct_option_symbol, get_available_strikes

    rows: list[tuple[str, str, float, str, str]] = []
    for name, (expiry, future) in sorted(minutes.futures_of_the_expiry(day).items()):
        rows.append((name, expiry, 0.0, "FUT", future))
        for strike in get_available_strikes(name, expiry, "CE", EXCHANGE) or []:
            for side in ("CE", "PE"):
                symbol = construct_option_symbol(name, expiry, strike, side)
                rows.append((name, expiry, float(strike), side, symbol))
    listed = pd.DataFrame(rows, columns=_KEYS).drop_duplicates("symbol")
    return listed[listed["symbol"].isin(minutes.without_unlisted(listed["symbol"]))]


def _today_board(now: datetime) -> Board | None:
    """Today's board, made once a day and taken back after a restart."""
    global _board
    from services.option_greeks_service import session_close

    with _board_lock:
        if _board is not None and _board.day == now.date():
            return _board
        closes = session_close(EXCHANGE, now.date())
        opens = IST.localize(datetime(now.year, now.month, now.day, 9, 15))
        if closes is None or closes <= opens:
            return None
        listed = contracts(now.date())
        if listed.empty:
            raise LookupError("No stock options are in the symbol table yet")
        board = Board(now.date(), listed, opens, closes)
        board.restore(lake.load_parts(now.date()))
        logger.info(f"stock open interest: following {len(board.symbols)} contracts")
        _board = board
        return board


def watch(underlying: str) -> None:
    """Read this stock every minute for the next half hour."""
    _watched[underlying.upper()] = True


def collect(board: Board, ask: minutes.Ask, size: int, clock: Callable[[], datetime]) -> int:
    """Read the minute just finished: every stock when it is due, else the watched ones."""
    finished = board.minute_of(clock()) - 1
    if not 0 <= finished < board.minutes:
        return 0
    plenty = broker_allowance.spare(broker_allowance.KEEP_FROM_FULL_ROUNDS)
    every = ROUND_MINUTES if plenty else SLOW_ROUND_MINUTES
    names = None if due(finished, board.minutes - 1, every) else list(_watched.keys())
    kept = 0
    for _attempt in range(2):
        left = board.missing(finished, names)
        for i in range(0, len(left), size):
            # A later reading is the next minute's: kept as this one, it would be wrong.
            if board.minute_of(clock()) - 1 != finished:
                return kept
            if not broker_allowance.spare(broker_allowance.KEEP_FROM_OPEN_INTEREST):
                logger.warning("stock open interest: the broker's allowance is low; reading left")
                return kept
            try:
                broker_call_stats.note("stock_oi", "quotes", len(left[i : i + size]))
                answer = ask(left[i : i + size])
            except BrokerBusyError as busy:
                logger.warning(f"stock open interest: {busy}")
                return kept
            except Exception:
                logger.exception("stock open interest: one request failed")
                continue
            if board.minute_of(clock()) - 1 == finished:
                kept += board.record(answer, finished)
    return kept


@releases_scoped_sessions
def read_open_interest() -> None:
    """One minute's reading. Runs on the collector's scheduler; never raises."""
    from utils.trading_calendar import is_trading_day

    now = datetime.now(IST)
    if not is_trading_day(now.date()) or (now.hour, now.minute) < PREPARE_FROM:
        return
    try:
        broker = minutes.broker_module("open_interest")
        board = _today_board(now) if broker else None
        if broker is None or board is None:
            return
        token, module = broker

        def ask(symbols: Sequence[str]) -> dict[str, Any]:
            return dict(module.latest_readings(token, symbols, EXCHANGE))

        collect(board, ask, module.MAX_CONTRACTS, lambda: datetime.now(IST))
        done = board.minute_of(now)
        if done > 0 and (done % minutes.FLUSH_MINUTES == 0 or done >= board.minutes):
            board.flush(done)
    except Exception:
        logger.exception("stock open interest: this minute was not read")


@releases_scoped_sessions
def finish_open_interest() -> None:
    """After the close: write the last minutes, join the day's file, drop what is too old."""
    try:
        with _board_lock:
            if _board is not None:
                _board.flush(_board.minutes)
        today = datetime.now(IST).date()
        for day in [*lake.unfinished_days(today), today]:
            rows = lake.finish_day(day)
            if rows:
                logger.info(f"stock open interest: {day} kept, {rows} rows")
        lake.prune(minutes.keep_days())
    except Exception:
        logger.exception("stock open interest: the day could not be finished")


def keep_unsaved() -> None:
    """At shutdown: put the readings not on disk yet there."""
    board = _board
    if board is not None:
        board.flush(max(0, board.minute_of(datetime.now(IST))))


def session(underlying: str, day: date | None) -> Session | None:
    """A stock's readings on `day`, or its latest day read when None. None: nothing held."""
    name = underlying.upper()
    board = _board
    if board is not None and day in (None, board.day):
        found = board.of(name)
        if found is not None:
            return _session(found, board.day)
    kept = [day] if day else list(reversed(lake.days_kept()[-5:]))
    for one in kept:
        found = lake.load(one, name)
        if found is not None:
            return _session(found, one)
    return None


def _session(rows: pd.DataFrame, day: date) -> Session | None:
    """The minutes in which every contract was read. One never answered all day is not listed."""
    counts = rows.groupby("minute").size()
    whole = counts.index[counts == rows["symbol"].nunique()]
    if whole.empty:
        return None
    rows = rows[rows["minute"].isin(whole)].sort_values(["minute", "strike", "side"])
    futures = rows[rows["side"] == "FUT"]
    spot = {t: float(p) for t, p in zip(futures["minute"], futures["price"], strict=True) if p > 0}
    options = rows[rows["side"] != "FUT"]
    samples = [
        {
            # As the recorder's: the time of the reading, a minute after the one it closes.
            "sample_time": r.minute.to_pydatetime() + timedelta(minutes=1),
            "strike": r.strike,
            "side": r.side,
            "oi": int(r.oi),
            "volume": int(r.volume),
            "symbol": r.symbol,
            "exchange": EXCHANGE,
            "spot": spot.get(r.minute),
        }
        for r in options.itertuples(index=False)
    ]
    opens = pd.Timestamp(day) + pd.Timedelta(hours=9, minutes=15)
    held = {int((t - opens).total_seconds() // 60) for t in whole}
    last = max(held)
    missed = sum(1 for m in range(last) if m not in held and due(m, last))
    expiry = str(rows["expiry"].iloc[0])
    return Session(expiry, day, samples, missed, len(held) <= last)
