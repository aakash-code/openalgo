"""Every F&O stock's option and future candles, collected once a minute (fork).

A stock's vega lines need 33 contracts. Asked for one by one that is 33 history
requests, and Upstox allows about 2,000 in 30 minutes for the whole account.
Where the broker can answer the last finished minute of 500 contracts in one
request (``broker/<name>/api/minute_candles.py``), about 20 requests a minute
cover every stock, and the candles are the broker's own.

* Which contracts: each stock's nearest expiry, the future of that expiry, and
  the calls and puts around it, more of them out of the money than in. The
  recorded indices and commodities are left out: the OI Flow record and
  Historify hold their minutes already. The contracts the tick recorder can
  reach are the exception: their candles make the ticks' volume exact
  (services/exchange_volume.py).
* A contract's day is served from here only when no minute of it is missing.
  One history request fills what was missed, once for the rest of the day, and
  in the evening services/minute_gaps.py fills what nobody asked for.
* It stops while the broker's allowance is low (services/broker_allowance.py):
  its minutes can be filled later, a strategy's price lookup cannot.
* Off unless MINUTE_CANDLES_ENABLED=true, and meant for one instance per broker
  account: the allowance is shared by all of them.
"""

from __future__ import annotations

import importlib
import os
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
import pytz

from database import candle_lake
from services import broker_allowance
from utils import broker_call_stats
from utils.broker_backpressure import BrokerBusyError
from utils.db_sessions import releases_scoped_sessions
from utils.logging import get_logger
from utils.shutdown import register_shutdown_hook
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
EXCHANGE = "NFO"
# Seconds into a minute at which the one before it is asked for: late trades are in by then.
SWEEP_SECOND = 12
FLUSH_MINUTES = 15
NOT_ASKED, NO_TRADE, TRADED = 0, 1, 2
# The tick recorder's window follows the price, and the list here is made once in
# the morning: it reaches this many strikes further, 5% for NIFTY and 4% for BANKNIFTY.
TICK_STRIKES_BEYOND = 25
_PRICES = ("open", "high", "low", "close")

# answer(symbols) -> {symbol: [candle, ...]}, one request's worth
Ask = Callable[[Sequence[str]], dict[str, list[Any]]]


class Board:
    """Today's minutes of a fixed list of contracts. Every method takes the lock."""

    def __init__(self, day: date, symbols: Sequence[str], opens: datetime, closes: datetime):
        self.day = day
        self.symbols = list(symbols)
        self.opens = opens
        self.minutes = max(1, int((closes - opens).total_seconds() // 60))
        self._row = {s: i for i, s in enumerate(self.symbols)}
        shape = (len(self.symbols), self.minutes)
        self._state = np.zeros(shape, dtype=np.uint8)
        # Paise fit 32 bits and are exact, where a 32-bit float is not.
        self._paise = np.zeros((*shape, len(_PRICES)), dtype=np.int32)
        self._volume = np.zeros(shape, dtype=np.int64)
        self._flushed = 0
        self._lock = threading.Lock()

    def minute_of(self, when: datetime) -> int:
        """The session minute a time falls in, from 0; outside 0..minutes when it is not in one."""
        return int((when - self.opens).total_seconds() // 60)

    def record(self, answer: dict[str, list[Any]], finished: int) -> int:
        """Keep an answer's candles. `finished` is the minute it was asked for.

        A contract answered for with no candle in that minute did not trade in it.
        """
        first = int(self.opens.timestamp())
        kept = 0
        with self._lock:
            for symbol, candles in answer.items():
                row = self._row.get(symbol)
                if row is None:
                    continue
                for candle in candles:
                    at = (candle.start - first) // 60
                    # The minute still forming is not kept: its close can move.
                    if not 0 <= at <= finished:
                        continue
                    self._paise[row, at] = [round(p * 100) for p in candle[1:5]]
                    self._volume[row, at] = candle.volume
                    self._state[row, at] = TRADED
                    kept += 1
                if self._state[row, finished] == NOT_ASKED:
                    self._state[row, finished] = NO_TRADE
        return kept

    def missing(self, minute: int) -> list[str]:
        """The contracts a minute has not been answered for."""
        with self._lock:
            rows = np.flatnonzero(self._state[:, minute] == NOT_ASKED)
        return [self.symbols[i] for i in rows]

    def session(self, symbol: str, now: datetime) -> tuple[bool, pd.DataFrame | None]:
        """(whole, candles): whole is False when any finished minute was not collected."""
        collected = self.collected(symbol, now)
        if collected is None or collected[0]:
            return False, None
        return True, collected[1]

    def collected(self, symbol: str, now: datetime) -> tuple[list[int], pd.DataFrame | None] | None:
        """(the epoch seconds of finished minutes not collected, candles), or None: not followed.

        The last finished minute may still be on its way, so it is not missed yet.
        """
        row = self._row.get(symbol)
        due = min(self.minutes, self.minute_of(now) - 1)
        if row is None or due < 1:
            return None
        with self._lock:
            state = self._state[row].copy()
            traded = np.flatnonzero(state == TRADED)
            prices = self._paise[row, traded] / 100.0
            volume = self._volume[row, traded]
        first = int(self.opens.timestamp())
        missed = [first + 60 * int(m) for m in np.flatnonzero(state[:due] == NOT_ASKED)]
        return missed, _frame(self._times(traded), prices, volume)

    def _times(self, minutes: np.ndarray) -> pd.DatetimeIndex:
        """When these session minutes started. At once: one by one took 1 ms a contract."""
        return pd.Timestamp(self.opens).as_unit("ns") + pd.to_timedelta(minutes, unit="m")

    def heal(self, symbol: str, candles: pd.DataFrame | None, through: int) -> None:
        """Fill the minutes up to `through` that were not collected, from the broker's history.

        `through` is the last minute that history was complete for. A minute it
        has no candle for is one the contract did not trade in.
        """
        row = self._row.get(symbol)
        end = min(through + 1, self.minutes)
        if row is None or end < 1:
            return
        found: dict[int, int] = {}
        if candles is not None and not candles.empty:
            minutes = (candles.index - pd.Timestamp(self.opens)) // pd.Timedelta(minutes=1)
            found = {int(minute): i for i, minute in enumerate(minutes)}
            prices = candles[list(_PRICES)].to_numpy(dtype=float)
            volumes = candles["volume"].fillna(0).to_numpy() if "volume" in candles else None
        with self._lock:
            for at in np.flatnonzero(self._state[row, :end] == NOT_ASKED):
                i = found.get(int(at))
                if i is None:
                    self._state[row, at] = NO_TRADE
                    continue
                self._paise[row, at] = [round(p * 100) for p in prices[i].tolist()]
                self._volume[row, at] = 0 if volumes is None else int(volumes[i])
                self._state[row, at] = TRADED

    def _rows(self, start: int, end: int) -> pd.DataFrame:
        with self._lock:
            rows, at = np.nonzero(self._state[:, start:end])
            at = at + start
            traded = self._state[rows, at] == TRADED
            prices = np.where(traded[:, None], self._paise[rows, at] / 100.0, np.nan)
            volume = self._volume[rows, at]
        opens = np.datetime64(self.opens.replace(tzinfo=None), "s")
        frame = pd.DataFrame(prices, columns=list(_PRICES))
        frame.insert(0, "symbol", np.array(self.symbols, dtype=object)[rows])
        frame.insert(1, "minute", opens + at.astype("timedelta64[m]"))
        frame["volume"] = volume
        return frame

    def flush(self, up_to: int) -> None:
        """Write the minutes before `up_to` that are not on disk yet."""
        end = min(up_to, self.minutes)
        if end <= self._flushed:
            return
        candle_lake.write_part(self.day, self._rows(self._flushed, end))
        self._flushed = end

    def flush_whole(self) -> None:
        """Write the whole day again, with the minutes history filled after they were missed."""
        candle_lake.write_part(self.day, self._rows(0, self.minutes))
        self._flushed = self.minutes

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
        traded = known["close"].notna().to_numpy()
        with self._lock:
            self._state[row, at] = np.where(traded, TRADED, NO_TRADE)
            paise = np.nan_to_num(known[list(_PRICES)].to_numpy() * 100)
            self._paise[row, at] = np.rint(paise)
            self._volume[row, at] = known["volume"].to_numpy()
        self._flushed = int(at.max()) + 1 if len(at) else 0


def _frame(times: list[Any], prices: Any, volume: Any) -> pd.DataFrame | None:
    if not len(times):
        return None
    index = pd.DatetimeIndex(times, name="datetime")
    frame = pd.DataFrame(prices, columns=list(_PRICES), index=index)
    frame["volume"] = volume
    return frame


_board: Board | None = None
_board_lock = threading.Lock()
_scheduler: Any = None
_scheduler_lock = threading.Lock()
# By day. The walk through every name is slow, and two boards are made from it.
_futures: LockedTTLCache = LockedTTLCache(maxsize=2, ttl=12 * 3600)
_futures_lock = threading.Lock()


def enabled() -> bool:
    """MINUTE_CANDLES_ENABLED: off unless asked for, since the allowance is per account."""
    raw = os.getenv("MINUTE_CANDLES_ENABLED", "false").strip().strip("'\"").lower()
    return raw in ("1", "true", "yes", "on")


def _count(name: str, default: int, low: int, high: int) -> int:
    try:
        return min(high, max(low, int(os.getenv(name, "").strip().strip("'\"") or default)))
    except ValueError:
        logger.warning(f"minute candles: {name} is not a whole number; using {default}")
        return default


def band(strikes: Sequence[float], centre: float, otm: int, itm: int) -> list[tuple[float, str]]:
    """The calls and puts to follow: `otm` strikes out of the money and `itm` in, and ATM."""
    ordered = sorted(set(strikes))
    if not ordered:
        return []
    at = min(range(len(ordered)), key=lambda i: abs(ordered[i] - centre))
    calls = ordered[max(0, at - itm) : at + otm + 1]
    puts = ordered[max(0, at - otm) : at + itm + 1]
    return [(k, "CE") for k in calls] + [(k, "PE") for k in puts]


def futures_of_the_expiry(day: date) -> dict[str, tuple[str, str]]:
    """{stock: (nearest expiry, the future of that expiry)}, worked out once a day."""
    with _futures_lock:
        found = _futures.get(day)
        if not found:
            found = _futures_of_the_expiry(day)
            _futures[day] = found
        return dict(found)


def _futures_of_the_expiry(day: date) -> dict[str, tuple[str, str]]:
    """The same, from the symbol table, the recorded names left out."""
    from database.symbol import get_distinct_underlyings
    from services.expiry_service import get_expiry_dates
    from services.oi_flow_recorder_service import configured_underlyings
    from services.vega_analysis_service import nearest_expiry
    from services.vega_basis import same_expiry_future

    recorded = {name for name, _ in configured_underlyings()}
    out = {}
    for name in get_distinct_underlyings(EXCHANGE):
        if name.upper() in recorded:
            continue
        ok, answer, _ = get_expiry_dates(name, EXCHANGE, "options")
        expiry = nearest_expiry(answer.get("data") if ok else None, day)
        future = same_expiry_future(name, EXCHANGE, expiry, day) if expiry else None
        if expiry and future:
            out[name.upper()] = (expiry, future)
    return out


def _tick_contracts(
    day: date, api_key: str, futures: dict[str, list[str]], prices: dict[str, float]
) -> list[str]:
    """Every contract the tick recorder can reach today, {underlying: its futures} given."""
    from services.fno_calendar import quote_exchange
    from services.oi_flow_recorder_service import nearest_expiry
    from services.option_symbol_service import construct_option_symbol, get_available_strikes
    from services.tick_capture_service import strikes_around_atm

    reach = strikes_around_atm() + TICK_STRIKES_BEYOND
    out: list[str] = []
    for name, listed in futures.items():
        centre = prices.get(listed[0])
        expiry = nearest_expiry(name, quote_exchange(name), api_key, day)
        if centre is None or expiry is None:
            logger.warning(f"minute candles: {name} has no price or expiry; left out today")
            continue
        strikes = get_available_strikes(name, expiry, "CE", EXCHANGE) or []
        out += listed
        out += [
            construct_option_symbol(name, expiry, strike, side)
            for strike, side in band(strikes, centre, reach, reach)
        ]
    return out


def _tick_futures() -> dict[str, list[str]]:
    """{underlying: the futures the tick recorder follows}, for those with options on NFO."""
    from services.oi_flow_recorder_service import options_exchange
    from services.option_symbol_service import near_month_futures
    from services.tick_capture_service import (
        configured_underlyings,
        futures_months,
        recorder_enabled,
    )

    if not recorder_enabled():
        return {}
    found = {
        name: [f["symbol"] for f in near_month_futures(name, EXCHANGE, count=futures_months() or 1)]
        for name, quoted in configured_underlyings()
        if options_exchange(quoted) == EXCHANGE
    }
    return {name: listed for name, listed in found.items() if listed}


def contracts(day: date, api_key: str) -> list[str]:
    """Every contract to follow today, centred on each future's price now."""
    from services.option_symbol_service import construct_option_symbol, get_available_strikes
    from services.quotes_service import get_multiquotes

    otm = _count("MINUTE_CANDLES_OTM", 18, 1, 60)
    itm = _count("MINUTE_CANDLES_ITM", 5, 0, 60)
    futures = futures_of_the_expiry(day)
    ticked = _tick_futures()
    names = [f for _, f in futures.values()] + [listed[0] for listed in ticked.values()]
    wanted = [{"symbol": f, "exchange": EXCHANGE} for f in names]
    ok, answer, _ = get_multiquotes(wanted, api_key=api_key) if wanted else (False, {}, 0)
    if not ok:
        raise ConnectionError("The futures' prices were not answered")
    prices = {}
    for result in answer.get("results", []):
        quote = result.get("data") or {}
        price = quote.get("ltp") or quote.get("prev_close")
        if price:
            prices[result.get("symbol")] = float(price)
    out: list[str] = []
    try:
        # First, so they are asked for while the broker's allowance lasts.
        out = _tick_contracts(day, api_key, ticked, prices)
    except Exception:
        logger.exception("minute candles: the tick recorder's contracts are left out today")
    for name, (expiry, future) in sorted(futures.items()):
        centre = prices.get(future)
        if centre is None:
            logger.info(f"minute candles: {name} has no future price; left out today")
            continue
        out.append(future)
        strikes = get_available_strikes(name, expiry, "CE", EXCHANGE) or []
        for strike, side in band(strikes, centre, otm, itm):
            out.append(construct_option_symbol(name, expiry, strike, side))
    return without_unlisted(dict.fromkeys(out))


def without_unlisted(symbols: Iterable[str]) -> list[str]:
    """The contracts that exist: a far strike can be listed as a call alone.

    The broker never answers for the other side, so it would be asked for twice
    in every sweep.
    """
    from database.token_db import get_tokens_bulk
    from services.vega_basis import never_listed

    names = list(symbols)
    found = get_tokens_bulk([(s, EXCHANGE) for s in names])
    return [s for s, t in zip(names, found, strict=True) if t or not never_listed(s, EXCHANGE)]


def broker_module(name: str) -> tuple[str, Any] | None:
    """The broker's token and its ``broker/<broker>/api/<name>.py``, or None without either."""
    from database.auth_db import get_auth_token_broker, get_first_available_api_key

    api_key = get_first_available_api_key()
    token, broker = get_auth_token_broker(api_key)[:2] if api_key else (None, None)
    if not token or not broker:
        return None
    try:
        return token, importlib.import_module(f"broker.{broker}.api.{name}")
    except ModuleNotFoundError:
        return None


def keep_days() -> int:
    """How many finished days the two lakes keep (MINUTE_CANDLES_KEEP_DAYS)."""
    return _count("MINUTE_CANDLES_KEEP_DAYS", 1000, 1, 100_000)


def _asker() -> tuple[Ask, int] | None:
    """The logged-in broker's bulk candle request and its size, or None when it has none."""
    found = broker_module("minute_candles")
    if found is None:
        return None
    token, module = found
    return (lambda symbols: module.latest_minutes(token, symbols, EXCHANGE)), module.MAX_CONTRACTS


def _today_board(now: datetime, api_key: str) -> Board | None:
    """Today's board, built at the first sweep of the session and taken back after a restart."""
    global _board
    from services.option_greeks_service import session_close

    with _board_lock:
        if _board is not None and _board.day == now.date():
            return _board
        closes = session_close(EXCHANGE, now.date())
        opens = IST.localize(datetime(now.year, now.month, now.day, 9, 15))
        if closes is None or closes <= opens:
            return None
        board = Board(now.date(), contracts(now.date(), api_key), opens, closes)
        board.restore(candle_lake.load_parts(now.date()))
        logger.info(f"minute candles: following {len(board.symbols)} contracts")
        _board = board
        return board


def collect(board: Board, ask: Ask, size: int, clock: Callable[[], datetime]) -> int:
    """Ask for the minute just finished, once per batch and once more for what is left."""
    finished = board.minute_of(clock()) - 1
    if not 0 <= finished < board.minutes:
        return 0
    kept = 0
    for _attempt in range(2):
        left = board.missing(finished)
        if not left:
            break
        for i in range(0, len(left), size):
            if board.minute_of(clock()) - 1 != finished:
                return kept
            if not broker_allowance.spare(broker_allowance.KEEP_FROM_CANDLES, "candles"):
                logger.info("minute candles: the broker's allowance is low; this minute waits")
                return kept
            try:
                broker_call_stats.note("minute_candles", "ohlc", len(left[i : i + size]))
                answer = ask(left[i : i + size])
            except BrokerBusyError as busy:
                logger.warning(f"minute candles: {busy}")
                return kept
            except Exception:
                logger.exception("minute candles: one request failed")
                continue
            # An answer that arrived in the next minute may be about that one.
            if board.minute_of(clock()) - 1 == finished:
                kept += board.record(answer, finished)
    return kept


@releases_scoped_sessions
def sweep() -> None:
    """One minute's collection. Runs on the scheduler; never raises."""
    from database.auth_db import get_first_available_api_key
    from utils.trading_calendar import is_trading_day

    now = datetime.now(IST)
    if not is_trading_day(now.date()) or not (9, 15) <= (now.hour, now.minute):
        return
    try:
        api_key = get_first_available_api_key()
        asker = _asker() if api_key else None
        board = _today_board(now, api_key) if asker else None
        if asker is None or board is None:
            return
        collect(board, *asker, lambda: datetime.now(IST))
        done = board.minute_of(now)
        if done % FLUSH_MINUTES == 0 or done >= board.minutes:
            board.flush(done)
    except Exception:
        logger.exception("minute candles: this minute was not collected")


@releases_scoped_sessions
def finish(day: date | None = None) -> None:
    """After the close: write the last minutes, join the day's file, drop what is too old."""
    global _board
    try:
        with _board_lock:
            board = _board
            if board is not None and (day is None or board.day == day):
                board.flush_whole()
        today = datetime.now(IST).date()
        for unfinished in [*candle_lake.unfinished_days(today), day or today]:
            rows = candle_lake.finish_day(unfinished)
            if rows:
                logger.info(f"minute candles: {unfinished} kept, {rows} rows")
        candle_lake.prune(keep_days())
    except Exception:
        logger.exception("minute candles: the day could not be finished")


def heal(symbol: str, exchange: str, candles: pd.DataFrame | None, asked: datetime) -> None:
    """Fill a followed contract's missed minutes from history the broker was `asked` for."""
    board = _board
    if board is None or exchange.upper() != EXCHANGE or board.day != asked.date():
        return
    # The minute before the one it was asked in may not have been in the answer yet.
    board.heal(symbol, candles, board.minute_of(asked) - 2)


def session_candles(
    symbol: str, exchange: str, day: date, at: datetime | None = None
) -> tuple[bool, pd.DataFrame | None]:
    """(known, candles) of one contract on one day, today's as of `at` (now when omitted).

    known False: not collected whole, ask the broker. known True with None: it
    was followed all day and never traded.
    """
    if exchange.upper() != EXCHANGE:
        return False, None
    now = at or datetime.now(IST)
    if day == now.date():
        board = _board
        if board is not None and board.day == day:
            return board.session(symbol, now)
        # After a restart in the evening the day is in its file, written after the close.
    try:
        rows = candle_lake.load_contract(day, symbol)
    except (OSError, ValueError):
        logger.exception(f"minute candles: {symbol} on {day} could not be read")
        return False, None
    if rows is None:
        return False, None
    if len(rows) < (session_minutes(day) or len(rows) + 1):
        return False, None
    return True, _traded(rows)


def collected_today(symbol: str, now: datetime) -> tuple[list[int], pd.DataFrame | None] | None:
    """Board.collected for one contract's day so far; None when it is not followed today."""
    board = _board
    if board is None or board.day != now.date():
        return None
    return board.collected(symbol, now)


def session_minutes(day: date) -> int | None:
    """How many minutes the session of a day has, or None when its close is not known."""
    from services.option_greeks_service import session_close

    closes = session_close(EXCHANGE, day)
    if closes is None:
        return None
    opens = IST.localize(datetime(day.year, day.month, day.day, 9, 15))
    return int((closes - opens).total_seconds() // 60)


def _traded(rows: pd.DataFrame) -> pd.DataFrame | None:
    """The candles among one contract's kept rows, oldest first; None when it never traded."""
    traded = rows[rows["close"].notna()]
    times = pd.DatetimeIndex(traded["minute"]).tz_localize(IST)
    return _frame(times, traded[list(_PRICES)].to_numpy(), traded["volume"].to_numpy())


def past_day_candles(symbols: Sequence[str], day: date) -> dict[str, pd.DataFrame | None]:
    """session_candles for many contracts of a finished day, in one read of its file.

    A contract with a minute missing is left out: ask the broker for that one.
    """
    return finished_day_candles(symbols, day) if day < datetime.now(IST).date() else {}


def finished_day_candles(symbols: Sequence[str], day: date) -> dict[str, pd.DataFrame | None]:
    """past_day_candles, for today as well once its session is over and on disk."""
    minutes = session_minutes(day)
    if not minutes:
        return {}
    try:
        rows = candle_lake.load_contracts(day, symbols)
    except (OSError, ValueError):
        logger.exception(f"minute candles: {day} could not be read")
        return {}
    return {
        str(symbol): _traded(kept.sort_values("minute"))
        for symbol, kept in rows.groupby("symbol", sort=False, observed=True)
        if len(kept) >= minutes
    }


def init_minute_collector() -> None:
    """Start the collection once per process. Idempotent; does nothing unless enabled."""
    global _scheduler
    if not enabled():
        return
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    from services import minute_gaps, oi_change_days, oi_expiries, stock_oi, vega_history_builder

    with _scheduler_lock:
        if _scheduler is not None:
            return
        scheduler = BackgroundScheduler(timezone=IST)
        jobs: list[tuple[Callable[[], None], dict[str, Any]]] = [
            (stock_oi.read_open_interest, {"hour": "9-15", "second": stock_oi.SWEEP_SECOND}),
            (oi_expiries.read_later_expiries, {"hour": "9-15", "second": oi_expiries.READ_SECOND}),
            (sweep, {"hour": "9-15", "second": SWEEP_SECOND}),
            (finish, {"hour": 15, "minute": 52}),
            (stock_oi.finish_open_interest, {"hour": 15, "minute": 53}),
            (oi_expiries.finish_later_expiries, {"hour": 15, "minute": 54}),
            (minute_gaps.fill_gaps, {"hour": "16-23", "minute": "20,50"}),
            # After the first gap fills: a day whose candles are whole is added to the vega history.
            (vega_history_builder.add_finished_days, {"hour": "20-23", "minute": 35}),
            (oi_change_days.keep_finished_days, {"hour": "20-23", "minute": 45}),
        ]
        for job, when in jobs:
            scheduler.add_job(
                job,
                CronTrigger(day_of_week="mon-fri", timezone=IST, **when),
                id=job.__name__,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=30,
            )
        scheduler.start()
        _scheduler = scheduler


def stop_minute_collector() -> None:
    """Stop collecting and keep the minutes not on disk yet."""
    global _scheduler
    with _scheduler_lock:
        scheduler, _scheduler = _scheduler, None
    if scheduler is None:
        return
    scheduler.shutdown(wait=False)
    from services import oi_expiries, stock_oi

    board = _board
    try:
        if board is not None:
            board.flush(max(0, board.minute_of(datetime.now(IST))))
        stock_oi.keep_unsaved()
        oi_expiries.keep_unsaved()
    except OSError:
        logger.exception("minute candles: the last minutes could not be kept")


register_shutdown_hook(stop_minute_collector, name="minute_collector", budget_s=5.0)
