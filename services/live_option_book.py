"""The live option book: one place our own tools read option prices and OI from (fork).

Every OI and option tool this fork adds (OI Flow recorder, OI Profile, Vega
Analysis, Smart OI, the market read) used to ask the broker on its own, so the
same NIFTY chain was fetched several times a minute and each view was only as
fresh as its last poll. The book holds one live subscription to the broker's
WebSocket feed instead (Quote mode, the mode that carries open interest) for:

- each recorded underlying's spot (or MCX front future) and front future;
- its nearest expiry's options within ATM +-OI_BOOK_STRIKES of the price,
  plus any strikes a tool pinned (Smart OI's window for the day).

Every tick updates the book, so a read is as fresh as the feed itself, with
no broker request at all. What the book does not hold, or holds stale, is
fetched once by REST and shared by every caller asking in the same second.

Upstream's tools (Option Chain, GEX, IV Smile and the rest) are untouched:
they keep calling services/option_chain_service.py as upstream ships them.

Off unless OI_BOOK_ENABLED=true, so an install that has not asked for it
behaves exactly as before.

Threading. The websocket client already calls subscribers on the hub (a
green thread under eventlet, a real one under gthread), and the callback only
assigns into a dict: no I/O, no lock, no logging. The window is reconciled by
an APScheduler job each minute; a second job copies the book at each minute
boundary for the recorder. The REST fallback runs on the caller's thread,
single-flight per symbol set.

Capacity. Upstox's Quote (full) feed takes 2,000 instruments (1,500 when
modes are mixed). Seven underlyings at ATM +-20 are about 590; the book never
subscribes more than OI_BOOK_MAX_SYMBOLS (default 900), dropping the farthest
strikes of the last underlyings first, which the REST fallback then serves.
"""

from __future__ import annotations

import math
import os
import threading
import time
from datetime import date, datetime, timedelta

from services import broker_allowance
from services.feed_answers import accepted_keys
from utils import broker_call_stats
from utils.keyed_locks import KeyedLocks
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

MODE = "Quote"
# A tick older than this while its market is open is not live: the caller is
# answered by REST instead, never with a stale value presented as current.
DEFAULT_MAX_AGE_S = 5.0
# REST answers are shared for this long, so tools asking together cost one call.
REST_SHARE_S = 1.0
# The feed is alive while anything at all arrived this recently. It sends a
# contract only when it changes, so a quiet far strike can go minutes without
# a tick and still be current; what says it is not is the whole feed going
# quiet. Judged per contract instead, every quiet strike fell back to REST,
# and Smart OI's two-second live bar asked the broker every two seconds.
FEED_ALIVE_S = 5.0
# Weight of each tick in the running delivery lag: about the last hundred ticks.
LAG_WEIGHT = 0.01
MULTIQUOTE_BATCH = 500


def enabled() -> bool:
    return os.getenv("OI_BOOK_ENABLED", "false").strip().lower() in ("1", "true", "yes")


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(os.getenv(name, str(default)))))
    except ValueError:
        return default


def book_strikes() -> int:
    return _int_env("OI_BOOK_STRIKES", 20, 1, 60)


def max_symbols() -> int:
    return _int_env("OI_BOOK_MAX_SYMBOLS", 900, 50, 1900)


def _key(symbol: str, exchange: str) -> str:
    return f"{exchange}:{symbol}"


def _number(value) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _epoch_ms(value: object) -> int | None:
    """A feed time as epoch milliseconds; a feed that sends seconds is scaled up."""
    t = _number(value)
    if t is None or t <= 0:
        return None
    return int(t * 1000) if t < 1e11 else int(t)


# No option is listed for longer than five years, so an older last trade is told by a clock
# this does not know: some brokers' feeds count seconds from 1980, which reads as ten years ago.
_OLDEST_TRADE_MS = 5 * 366 * 86_400_000


def earlier_session(row: dict, day_start_ms: float) -> bool:
    """Whether the row's last trade was before `day_start_ms`: it holds an earlier session.

    `row` is a book row or an option chain leg. One that does not say when it
    last traded is not called untraded.

    Until a contract trades, Upstox sends its last state again, on the feed and
    in a quote: the last session's trade, its whole volume and the open interest
    it last carried, which NSE's file need not agree with. On 7-Dec-2026 at 09:15
    NIFTY08DEC2625600PE came as 8,067,735 with 4-Dec's full volume, NSE's file
    said 7,125,170, and the next minute read as 750,000 unwound. The first
    trade of the day brings the official figure (8-Dec, NIFTY08DEC2625900PE:
    3,695,835, NSE's exactly), so such a row is not this session's.
    """
    traded = _epoch_ms(row.get("ltt") or row.get("last_trade_time"))
    return traded is not None and day_start_ms - _OLDEST_TRADE_MS < traded < day_start_ms


class Quotes(dict):
    """{key: quote}. `failed` when a broker request for some of the keys did not come back."""

    failed = False


NSE_INDICES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "INDIAVIX")
BSE_INDICES = ("SENSEX", "BANKEX", "SENSEX50")


def quote_exchange_of(underlying: str, exchange: str) -> str | None:
    """Where an underlying's own price is quoted, as option_chain_service decides it.

    Accepts the underlying's exchange (NSE_INDEX, MCX) or its options
    exchange (NFO, BFO). None for exchanges the book does not serve (crypto),
    whose callers keep their own path.
    """
    ex = (exchange or "").upper()
    if ex in ("NSE_INDEX", "BSE_INDEX", "NSE", "BSE", "MCX"):
        return ex
    if ex == "NFO":
        return "NSE_INDEX" if underlying in NSE_INDICES else "NSE"
    if ex == "BFO":
        return "BSE_INDEX" if underlying in BSE_INDICES else "BSE"
    return None


def parse_contracts(rows, prefix: str) -> dict[str, tuple]:
    """{symbol: (strike, side, lotsize)} of the symbol-master rows that are
    exactly `prefix` + strike + CE/PE. Pure.

    The SQL's LIKE 'NIFTY01DEC26%' already excludes FINNIFTY (it does not
    start with NIFTY); this also refuses anything between the expiry and the
    side that is not a strike, such as a longer name sharing the prefix.
    """
    out: dict[str, tuple] = {}
    for sym, strike, lot in rows:
        if not sym.startswith(prefix):
            continue
        side = sym[-2:]
        middle = sym[len(prefix) : -2]
        if side in ("CE", "PE") and middle.replace(".", "", 1).isdigit():
            out[sym] = (float(strike), side, int(lot or 0) or None)
    return out


def window_by_index(strikes: list[float], price: float, n: int) -> list[float]:
    """The strike nearest `price` and `n` listed strikes either side. Pure."""
    if not strikes:
        return []
    atm = min(range(len(strikes)), key=lambda k: abs(strikes[k] - price))
    return strikes[max(0, atm - n) : atm + n + 1]


def trim_to_budget(plan: list[tuple[str, list[str], list[str]]], budget: int) -> list[str]:
    """Keys to subscribe under `budget`. Pure.

    `plan` is, per underlying in priority order: (underlying, base keys,
    option keys ordered nearest the money first). Every underlying's base
    keys come first; then options round-robin by closeness, so when the
    budget binds the farthest strikes of every underlying go before any
    near one does.
    """
    out: list[str] = []
    for _, base, _ in plan:
        out.extend(base)
    queues = [list(opts) for _, _, opts in plan]
    while len(out) < budget and any(queues):
        for q in queues:
            if q and len(out) < budget:
                out.append(q.pop(0))
    return out[:budget]


class LiveOptionBook:
    def __init__(self) -> None:
        # key -> {"ltp", "oi", "volume", "at" (wall seconds the tick arrived), "ts" (feed ms),
        # "ltt" (last trade, epoch ms)}
        self._ticks: dict[str, dict] = {}
        # Swapped whole, so the callback's membership test needs no lock.
        self._wanted: frozenset[str] = frozenset()
        # What the feed accepted. A wanted key that is not here is sent again at
        # the next refresh: until then each read of it costs a broker call.
        # Replaced whole on every change, as _wanted is.
        self._taken: frozenset[str] = frozenset()
        self._refused: frozenset[str] = frozenset()
        # key -> {"underlying", "quote_exchange", "kind", "strike", "side", "expiry", "lotsize"}
        self._info: dict[str, dict] = {}
        # underlying -> strikes a tool asked to keep live (Smart OI's window)
        self._pinned: dict[str, frozenset[float]] = {}
        # underlying -> (minute, rows, spot) copied at the last minute boundary
        self._minute: dict[str, tuple[datetime, list[dict]]] = {}
        # key of an index or its front future -> (day, {minute start: price at its end}).
        # The record holds options only. Replaced whole on every write.
        self._closes = LockedTTLCache(maxsize=32, ttl=18 * 3600)
        self._ws = None
        self._ws_lock = threading.Lock()
        self._scheduler = None
        self._started = False
        self._ticks_seen = 0
        # When the feed last delivered anything (wall seconds).
        self._last_feed_at = 0.0
        # Seconds from the feed sending a tick to the book holding it: running
        # and worst since the last log. Plain floats, assigned whole, so the
        # health reader on another thread needs no lock.
        self._lag_s: float | None = None
        self._lag_worst_s = 0.0
        self._rest_share = LockedTTLCache(maxsize=4096, ttl=REST_SHARE_S)
        self._rest_locks = KeyedLocks(name="live_option_book")
        # (underlying, exchange, expiry) -> {symbol: (strike, side, lotsize)} from the
        # symbol master; forget_contracts drops them when a new one is loaded.
        self._contracts = LockedTTLCache(maxsize=64, ttl=6 * 3600)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> bool:
        if self._started or not enabled():
            return self._started
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger

        from services.oi_flow_recorder_service import IST

        self._scheduler = BackgroundScheduler(timezone=IST)
        # The window, before the recorder's second=5 beat reads the minute.
        self._scheduler.add_job(
            self.refresh,
            trigger=CronTrigger(hour="8-23", minute="*", second=50, timezone=IST),
            id="oi_book_refresh",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
        )
        # The book's state at each minute boundary, for the recorder.
        self._scheduler.add_job(
            self.copy_minute,
            trigger=CronTrigger(hour="8-23", minute="*", second=0, timezone=IST),
            id="oi_book_minute",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=5,
        )
        self._scheduler.add_job(
            self._log_calls,
            trigger=CronTrigger(minute="*/15", timezone=IST),
            id="oi_book_calls",
            max_instances=1,
            coalesce=True,
        )
        self._scheduler.start()
        self._started = True
        threading.Thread(target=self.refresh, name="oi-book-prime", daemon=True).start()
        logger.info(
            f"Live option book started: ATM +-{book_strikes()} strikes, at most {max_symbols()} instruments"
        )
        return True

    def stop(self) -> None:
        scheduler, self._scheduler = self._scheduler, None
        if scheduler is not None:
            try:
                scheduler.shutdown(wait=False)
            except Exception:
                pass
        wanted, self._wanted = self._wanted, frozenset()
        self._taken = frozenset()
        self._unsubscribe(list(wanted))
        with self._ws_lock:
            ws, self._ws = self._ws, None
        if ws is not None:
            try:
                ws.unregister_callback("market_data", self.on_tick)
                ws.unregister_callback("auth", self._on_auth)
            except Exception:
                pass
        self._started = False

    # -------------------------------------------------------------- the feed

    def on_tick(self, payload: dict) -> None:
        """One feed tick. Called on the hub: dict work only."""
        if not isinstance(payload, dict):
            return
        symbol, exchange = payload.get("symbol"), payload.get("exchange")
        if not symbol or not exchange:
            return
        key = f"{exchange}:{symbol}"
        if key not in self._wanted:
            return
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        self.apply(key, data, fed=True)

    def feed_alive(self, now: float | None = None) -> bool:
        """Whether the feed delivered anything in the last FEED_ALIVE_S."""
        return ((now or time.time()) - self._last_feed_at) <= FEED_ALIVE_S

    def feed_lag(self, now: float | None = None) -> float:
        """Seconds since the feed last delivered anything."""
        return round((now or time.time()) - self._last_feed_at, 2)

    def apply(self, key: str, data: dict, at: float | None = None, fed: bool = False) -> None:
        """Fold one tick (fed=True) or one REST quote into the book."""
        row = dict(self._ticks.get(key) or {})
        if fed:
            row["fed"] = True
            self._last_feed_at = time.time()
        ltp = _number(data.get("ltp"))
        if ltp is not None and ltp > 0:
            row["ltp"] = ltp
        oi = _number(data.get("oi"))
        # 0 open interest from a tick is "not sent", not every position closed.
        if oi is not None and oi > 0:
            row["oi"] = int(oi)
        vol = _number(data.get("volume"))
        if vol is not None and vol >= 0:
            row["volume"] = int(vol)
        ts = _number(data.get("timestamp"))
        if ts:
            row["ts"] = int(ts)
        traded = _epoch_ms(data.get("ltt") or data.get("last_trade_time"))
        if traded is not None:
            row["ltt"] = traded
        row["at"] = at if at is not None else time.time()
        self._ticks[key] = row
        self._ticks_seen += 1
        if fed:
            self._note_delivery(row["at"], data.get("timestamp"))

    def _note_delivery(self, arrived: float, sent: object) -> None:
        """Track how long the feed's ticks take to reach the book.

        The minute copy matched the tick record's state of about ten seconds
        earlier on 7 and 8-Dec-2026, more often than the state at the
        boundary itself; this measures the delay instead of inferring it.
        """
        sent_ms = _epoch_ms(sent)
        if sent_ms is None:
            return
        lag = arrived - sent_ms / 1000.0
        # Below zero or past ten minutes is a clock or unit mismatch, not a delay.
        if not -2.0 <= lag <= 600.0:
            return
        held = self._lag_s
        self._lag_s = lag if held is None else held + LAG_WEIGHT * (lag - held)
        if lag > self._lag_worst_s:
            self._lag_worst_s = lag

    def _on_auth(self, data: dict) -> None:
        if isinstance(data, dict) and data.get("status") == "success":
            self._taken = frozenset()  # a new connection holds no subscription yet
            self._subscribe(list(self._wanted))

    def _client(self):
        with self._ws_lock:
            if self._ws is not None:
                return self._ws
            try:
                from database.auth_db import get_first_available_api_key
                from services.websocket_client import get_websocket_client

                api_key = get_first_available_api_key()
                client = get_websocket_client(api_key) if api_key else None
            except Exception:
                logger.debug("live option book: feed not available yet", exc_info=True)
                return None
            if client is None:
                return None
            if not client.has_callback("market_data", self.on_tick):
                client.register_callback("market_data", self.on_tick)
            if not client.has_callback("auth", self._on_auth):
                client.register_callback("auth", self._on_auth)
            self._ws = client
            return client

    def _pairs(self, keys: list[str]) -> list[dict]:
        out = []
        for k in keys:
            exchange, _, symbol = k.partition(":")
            out.append({"symbol": symbol, "exchange": exchange})
        return out

    def _subscribe(self, keys: list[str]) -> None:
        if not keys:
            return
        client = self._client()
        if client is None:
            return
        try:
            answer = client.subscribe(self._pairs(keys), mode=MODE)
        except Exception:
            logger.exception(f"live option book: subscribing {len(keys)} instruments failed")
            return
        accepted = accepted_keys(answer, keys)
        self._taken |= accepted
        refused = frozenset(keys) - accepted
        if refused and not refused <= self._refused:
            # The feed refuses while it has no broker login; the next refresh asks again.
            logger.warning(
                f"live option book: the feed took {len(accepted)} of {len(keys)} instruments; "
                "the rest are sent again next minute"
            )
        self._refused = refused

    def _unsubscribe(self, keys: list[str]) -> None:
        if not keys or self._ws is None:
            return
        try:
            self._ws.unsubscribe(self._pairs(keys), mode=MODE)
        except Exception:
            logger.debug("live option book: unsubscribe failed", exc_info=True)

    # ------------------------------------------------------------ the window

    def contracts(self, underlying: str, options_exchange: str, expiry: str) -> dict[str, tuple]:
        """{symbol: (strike, side, lotsize)} of one expiry, from the symbol master (no broker)."""
        key = (underlying, options_exchange, expiry)
        held = self._contracts.get(key)
        if held is not None:
            return held
        generation = self._contracts.generation
        from database.symbol import SymToken, db_session

        master_expiry = f"{expiry[:2]}-{expiry[2:5]}-{expiry[5:]}"
        prefix = f"{underlying}{expiry}"
        try:
            rows = (
                db_session.query(SymToken.symbol, SymToken.strike, SymToken.lotsize)
                .filter(
                    SymToken.exchange == options_exchange,
                    SymToken.expiry == master_expiry,
                    SymToken.symbol.like(f"{prefix}%"),
                )
                .all()
            )
        finally:
            db_session.remove()
        out = parse_contracts(rows, prefix)
        if out:
            self._contracts.fill(key, out, generation)
        return out

    def pin(self, underlying: str, strikes: list[float]) -> None:
        """Keep these strikes of `underlying`'s nearest expiry live from the next refresh."""
        self._pinned[underlying] = frozenset(float(k) for k in strikes)

    def refresh(self) -> None:
        """Reconcile the subscription with each underlying's window. Never raises."""
        try:
            self._refresh()
        except Exception:
            logger.exception("live option book: refresh failed")

    def _refresh(self) -> None:
        from database.auth_db import get_first_available_api_key
        from services.oi_flow_recorder_service import (
            IST,
            configured_underlyings,
            nearest_expiry,
            options_exchange,
        )
        from services.option_symbol_service import near_month_futures, resolve_underlying_quote

        api_key = get_first_available_api_key()
        if not api_key:
            return
        today = datetime.now(IST).date()
        plan = []
        info: dict[str, dict] = {}
        for underlying, quote_exchange in configured_underlyings():
            opt_exch = options_exchange(quote_exchange)
            expiry = nearest_expiry(underlying, quote_exchange, api_key, today)
            if not expiry:
                plan.append(self._window_held(underlying, info))
                continue
            base: list[str] = []
            if quote_exchange == "MCX":
                resolved = resolve_underlying_quote(underlying, "MCX")
                price_key = _key(*resolved) if resolved else None
            else:
                price_key = _key(underlying, quote_exchange)
            if price_key:
                base.append(price_key)
                info[price_key] = {
                    "underlying": underlying,
                    "quote_exchange": quote_exchange,
                    "kind": "spot",
                }
            for fut in near_month_futures(underlying, opt_exch, count=1) or []:
                if fut.get("symbol"):
                    k = _key(fut["symbol"], opt_exch)
                    if k not in info:
                        base.append(k)
                        info[k] = {
                            "underlying": underlying,
                            "quote_exchange": quote_exchange,
                            "kind": "future",
                        }
            legs = self.contracts(underlying, opt_exch, expiry)
            price = self._price(price_key) if price_key else None
            if price is None and price_key:
                got = self.quotes([price_key], caller="oi_book_window")
                price = (got.get(price_key) or {}).get("ltp")
            if not price:
                _, _, options = self._window_held(underlying, info)
                plan.append((underlying, base, options))
                continue
            strikes = sorted({v[0] for v in legs.values()})
            near = window_by_index(strikes, price, book_strikes())
            wanted = set(near) | set(self._pinned.get(underlying, ()))
            by_strike = sorted(wanted, key=lambda k: abs(k - price))
            order = {k: n for n, k in enumerate(by_strike)}
            opts = sorted(
                (_key(sym, opt_exch) for sym, (k, _, _) in legs.items() if k in wanted),
                key=lambda key: order[legs[key.partition(":")[2]][0]],
            )
            for k in opts:
                strike, side, lot = legs[k.partition(":")[2]]
                info[k] = {
                    "underlying": underlying,
                    "quote_exchange": quote_exchange,
                    "kind": "option",
                    "strike": strike,
                    "side": side,
                    "expiry": expiry,
                    "lotsize": lot,
                }
            plan.append((underlying, base, opts))
        keys = trim_to_budget(plan, max_symbols())
        wanted = frozenset(keys)
        add = [k for k in keys if k not in self._taken]
        drop = [k for k in self._wanted if k not in wanted]
        self._info = {k: info[k] for k in keys}
        self._wanted = wanted
        self._taken &= wanted
        self._subscribe(add)
        self._unsubscribe(drop)
        for k in drop:
            self._ticks.pop(k, None)

    def _window_held(
        self, underlying: str, info: dict[str, dict]
    ) -> tuple[str, list[str], list[str]]:
        """The underlying's plan as it stands, for a minute its expiry or price is not known.

        Dropped instead, all its contracts were unsubscribed and taken again a
        minute later, and every tool asked the broker for them meanwhile.
        """
        held = {k: m for k, m in self._info.items() if m["underlying"] == underlying}
        for key, meta in held.items():
            info.setdefault(key, meta)
        options = [k for k, m in held.items() if m["kind"] == "option"]
        return underlying, [k for k in held if k not in options], options

    def _price(self, key: str) -> float | None:
        row = self._ticks.get(key)
        return row.get("ltp") if row else None

    # ----------------------------------------------------------------- reads

    def _live(self, key: str, max_age_s: float, now: float) -> dict | None:
        row = self._ticks.get(key)
        if not row or row.get("ltp") is None:
            return None
        age = now - row.get("at", 0)
        # A subscribed contract the feed has spoken for is current while the
        # feed is alive, however long since it last changed.
        if row.get("fed") and key in self._wanted and self.feed_alive(now):
            return {**row, "age": round(age, 3), "source": "feed"}
        if age > max_age_s and self._market_open(key):
            return None
        return {**row, "age": round(age, 3), "source": "feed" if row.get("fed") else "rest"}

    def _market_open(self, key: str) -> bool:
        from services.oi_flow_recorder_service import IST, within_session

        quote_exchange = (self._info.get(key) or {}).get("quote_exchange") or key.partition(":")[0]
        try:
            return within_session(datetime.now(IST), quote_exchange)
        except Exception:
            return True

    def quotes(
        self,
        keys: list[str],
        max_age_s: float = DEFAULT_MAX_AGE_S,
        caller: str = "unknown",
        rest: bool = True,
    ) -> Quotes:
        """Latest {ltp, oi, volume, ltt, age, source} per "EXCHANGE:SYMBOL" key.

        From the feed when its tick is fresh; otherwise from one REST
        multiquote shared with every caller asking for the same symbols within
        REST_SHARE_S. A symbol neither can price is absent from the answer,
        and the answer's `failed` says whether that is because the broker's
        request did not come back.
        """
        now = time.time()
        out = Quotes()
        missing: list[str] = []
        for k in keys:
            live = self._live(k, max_age_s, now)
            if live is not None:
                out[k] = live
                continue
            shared = self._rest_share.get(k)
            if shared is not None:
                out[k] = shared
            else:
                missing.append(k)
        # rest=False: the feed only. For callers that ask every few seconds,
        # where a REST fallback would be a broker call every few seconds.
        if missing and rest:
            fetched = self._rest(missing, caller)
            out.update(fetched)
            out.failed = fetched.failed
        return out

    def _rest(self, keys: list[str], caller: str) -> Quotes:
        from database.auth_db import get_first_available_api_key
        from services.quotes_service import get_multiquotes

        lock_key = "|".join(sorted(keys))
        with self._rest_locks.hold(lock_key):
            # Another caller may have fetched them while this one waited.
            out = Quotes({k: v for k in keys if (v := self._rest_share.get(k)) is not None})
            todo = [k for k in keys if k not in out]
            api_key = get_first_available_api_key() if todo else None
            for i in range(0, len(todo), MULTIQUOTE_BATCH):
                chunk = todo[i : i + MULTIQUOTE_BATCH]
                broker_call_stats.note(caller, "multiquote", len(chunk))
                try:
                    ok, resp, _ = get_multiquotes(self._pairs(chunk), api_key=api_key)
                except Exception:
                    logger.exception(f"live option book: REST quotes for {caller} failed")
                    out.failed = True
                    continue
                if not ok:
                    logger.warning(
                        f"live option book: {len(chunk)} REST quotes for {caller} refused: "
                        f"{resp.get('message')}"
                    )
                    out.failed = True
                    continue
                now = time.time()
                for item in resp.get("results") or resp.get("data") or []:
                    sym, exch = item.get("symbol"), item.get("exchange")
                    data = item.get("data") or {}
                    if not sym or not exch or not data:
                        continue
                    k = _key(sym, exch)
                    row = {
                        "ltp": _number(data.get("ltp")),
                        "oi": int(_number(data.get("oi")) or 0),
                        "volume": int(_number(data.get("volume")) or 0),
                        "ltt": _epoch_ms(data.get("last_trade_time")),
                        "at": now,
                        "age": 0.0,
                        "source": "rest",
                    }
                    self._rest_share[k] = row
                    if k in self._wanted:
                        self.apply(k, data, at=now)
                    out[k] = row
        return out

    def option_chain(
        self,
        underlying: str,
        quote_exchange: str,
        expiry: str,
        strike_count: int,
        caller: str,
        max_age_s: float = DEFAULT_MAX_AGE_S,
        with_quotes: bool = True,
    ) -> tuple[bool, dict, int]:
        """An option chain shaped like option_chain_service's, live from the book.

        `underlying_ltp`, `atm_strike` and per strike `ce`/`pe` legs with
        `symbol`, `ltp`, `oi`, `volume`, `last_trade_time` (epoch ms, None when
        not known), `lotsize`. Contracts come from the symbol master; prices and
        OI from the feed, or one shared REST call for what the feed does not
        hold fresh. When that call fails the chain does: strikes left out of it
        would read as holding nothing.
        """
        from services.oi_flow_recorder_service import options_exchange
        from services.option_symbol_service import resolve_underlying_quote

        quote_exchange = quote_exchange_of(underlying, quote_exchange)
        if quote_exchange is None:
            return False, {"status": "error", "message": "Not served by the live option book."}, 400
        opt_exch = options_exchange(quote_exchange)
        legs = self.contracts(underlying, opt_exch, expiry)
        if not legs:
            return (
                False,
                {"status": "error", "message": f"No {underlying} {expiry} options listed."},
                404,
            )
        if quote_exchange == "MCX":
            resolved = resolve_underlying_quote(underlying, "MCX")
            price_key = _key(*resolved) if resolved else None
        else:
            price_key = _key(underlying, quote_exchange)
        spot = self.quotes([price_key], max_age_s, caller).get(price_key) if price_key else None
        price = (spot or {}).get("ltp")
        if not price:
            return (
                False,
                {"status": "error", "message": f"No price for {underlying} right now."},
                503,
            )
        strikes = sorted({v[0] for v in legs.values()})
        near = window_by_index(strikes, price, strike_count)
        atm = window_by_index(strikes, price, 0)[0]
        symbols = [s for s, (k, _, _) in legs.items() if k in set(near)]
        # Without quotes: the window's symbols only, priced from nothing (no broker call).
        got = (
            self.quotes([_key(s, opt_exch) for s in symbols], max_age_s, caller)
            if with_quotes
            else Quotes({_key(s, opt_exch): {} for s in symbols})
        )
        if got.failed:
            return (
                False,
                {
                    "status": "error",
                    "message": f"The broker did not send {underlying}'s option prices just now.",
                },
                502,
            )
        rows: dict[float, dict] = {}
        oldest = 0.0
        for s in symbols:
            k, side, lot = legs[s]
            q = got.get(_key(s, opt_exch))
            row = rows.setdefault(k, {"strike": k})
            if q is None:
                continue
            oldest = max(oldest, q.get("age") or 0.0)
            row[side.lower()] = {
                "symbol": s,
                "exchange": opt_exch,
                "ltp": q.get("ltp") or 0,
                "oi": q.get("oi") or 0,
                "volume": q.get("volume") or 0,
                "last_trade_time": q.get("ltt"),
                "lotsize": lot,
            }
        return (
            True,
            {
                "status": "success",
                "underlying": underlying,
                "expiry_date": expiry,
                "underlying_ltp": price,
                "atm_strike": atm,
                "chain": [rows[k] for k in sorted(rows)],
                # Seconds since the oldest value in this answer was current.
                "age": round(oldest, 3),
            },
            200,
        )

    # ------------------------------------------------------ the recorder's minute

    def copy_minute(self) -> None:
        """Copy each underlying's options at this minute boundary. Never raises."""
        try:
            from services.oi_flow_recorder_service import IST

            now = datetime.now(IST).replace(tzinfo=None, second=0, microsecond=0)
            cutoff = time.time() - 60
            day_start_ms = datetime.combine(now.date(), datetime.min.time(), IST).timestamp() * 1000
            per: dict[str, list[dict]] = {}
            spots: dict[str, float] = {}
            for k, meta in list(self._info.items()):
                if meta.get("kind") in ("spot", "future"):
                    row = self._ticks.get(k)
                    if (
                        row
                        and row.get("at", 0) >= cutoff
                        and row.get("ltp")
                        and not earlier_session(row, day_start_ms)
                    ):
                        self._keep_close(k, now, row["ltp"])
                        if meta["kind"] == "spot":
                            spots[meta["underlying"]] = row["ltp"]
                    continue
                if meta.get("kind") != "option":
                    continue
                row = self._ticks.get(k)
                # Only contracts the feed spoke for within the minute, in this
                # session: an old value is left to the REST chain rather than
                # stored as now.
                if (
                    not row
                    or row.get("at", 0) < cutoff
                    or row.get("ltp") is None
                    or not row.get("oi")
                    or earlier_session(row, day_start_ms)
                ):
                    continue
                per.setdefault(meta["underlying"], []).append(
                    {
                        "symbol": k.partition(":")[2],
                        "ltp": row["ltp"],
                        "oi": row["oi"],
                        "volume": row.get("volume"),
                    }
                )
            for underlying, rows in per.items():
                self._minute[underlying] = (now, rows, spots.get(underlying))
        except Exception:
            logger.exception("live option book: copying the minute failed")

    def _keep_close(self, key: str, boundary: datetime, price: float) -> None:
        held = self._closes.get(key)
        kept = held[1] if held and held[0] == boundary.date() else {}
        start = boundary - timedelta(minutes=1)
        self._closes[key] = (boundary.date(), {**kept, start: price})

    def minute_closes(self, key: str, day: date) -> dict[datetime, float]:
        """{minute start (IST, no zone): the price at its end} of an index or its front future."""
        held = self._closes.get(key)
        return held[1] if held and held[0] == day else {}

    def minute_state(self, underlying: str, minute: datetime) -> dict[str, dict]:
        """{symbol: {ltp, oi, volume}} as the feed stood at `minute`'s boundary, or {}."""
        held = self._minute.get(underlying)
        if not held or held[0] != minute.replace(second=0, microsecond=0, tzinfo=None):
            return {}
        return {r["symbol"]: r for r in held[1]}

    def minute_spot(self, underlying: str, minute: datetime) -> float | None:
        """The underlying's price at `minute`'s boundary, when the feed sent one that minute."""
        held = self._minute.get(underlying)
        if not held or held[0] != minute.replace(second=0, microsecond=0, tzinfo=None):
            return None
        return held[2]

    # ----------------------------------------------------------------- health

    def health(self) -> dict:
        now = time.time()
        ages = [now - r.get("at", 0) for k, r in list(self._ticks.items()) if k in self._wanted]
        return {
            "enabled": enabled(),
            "started": self._started,
            "subscribed": len(self._wanted),
            "with_ticks": len(ages),
            "ticks_seen": self._ticks_seen,
            "median_age_s": round(sorted(ages)[len(ages) // 2], 2) if ages else None,
            "feed_lag_s": self.feed_lag(now),
            "delivery_lag_s": None if self._lag_s is None else round(self._lag_s, 2),
            "delivery_lag_worst_s": round(self._lag_worst_s, 2),
            "budget": max_symbols(),
            "calls": broker_call_stats.snapshot(),
        }

    def _log_calls(self) -> None:
        snap = broker_call_stats.snapshot()
        logger.info(
            f"Broker calls by our option tools in the last {snap['seconds']}s: "
            f"{snap['requests']} ({snap['by_caller']}); the broker would take "
            f"{broker_allowance.room()} more now, {broker_allowance.room('candles')} for "
            f"minute candles and {broker_allowance.room('history')} for history"
        )
        lag, worst = self._lag_s, self._lag_worst_s
        self._lag_worst_s = 0.0
        if lag is not None:
            logger.info(
                f"Live option book: feed ticks arrived {lag:.2f}s after they were sent "
                f"(running), worst {worst:.2f}s since the last report"
            )


_book: LiveOptionBook | None = None
_book_lock = threading.Lock()


def get_book() -> LiveOptionBook:
    global _book
    with _book_lock:
        if _book is None:
            _book = LiveOptionBook()
        return _book


def forget_contracts() -> None:
    """After a new contract list: read each expiry's contracts again. Starts nothing."""
    book = _book
    if book is not None:
        book._contracts.clear()


def init_live_option_book() -> None:
    """Start the book when OI_BOOK_ENABLED, after the recorder. Never raises."""
    if not enabled():
        return
    try:
        get_book().start()
    except Exception:
        logger.exception("live option book: start failed")


def today_ist() -> date:
    from services.oi_flow_recorder_service import IST

    return datetime.now(IST).date()
