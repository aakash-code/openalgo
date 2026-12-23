"""What the vega lines are priced on: the future, the ATM strike, the opening prices.

These rules were read off StockMojo's own lines of 11, 14 and 15 December 2026
(225 names, two expiries, both strike modes) against the broker's one-minute
candles, so OpenAlgo's calculation answers the same as that page without it:

* The price line is the future of the option's own expiry. A weekly expiry has
  no such future, and takes strike + call - put of the latest ATM strike.
* A stock's ATM strike is the one nearest that future (60 sessions of 60). An
  index's is the one nearest its spot (51 of 54). Auto takes the session's
  latest price and Fixed the close of the first minute, not its open.
* A contract with no trade in the first minute starts from the previous
  session's close. Leaving it out until it trades steps the whole line up by
  that contract's vega.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

import pandas as pd

from services import strict_history
from services.option_symbol_service import upcoming_futures
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache
from utils.trading_calendar import prev_trading_day

logger = get_logger(__name__)

EXPIRY_FORMAT = "%d%b%y"
QUOTES_PER_REQUEST = 500

# {(symbol, exchange, session): close before that session}. It cannot change
# during the session, so a page's refreshes ask for it once.
_PREVIOUS_CLOSE = LockedTTLCache(maxsize=16384, ttl=18 * 3600)


def is_index(quote_exchange: str) -> bool:
    """Whether the underlying is an index, which has a spot price of its own to pick ATM by."""
    return quote_exchange.upper().endswith("_INDEX")


def same_expiry_future(base: str, exchange: str, expiry: str, today: date) -> str | None:
    """The future expiring on the option's own expiry (DDMMMYY), or None for a weekly.

    An expired contract has left the symbol table, so it is named only when
    the local history holds it; the broker no longer answers for it.
    """
    expires = datetime.strptime(expiry, EXPIRY_FORMAT).date()
    if expires < today:
        from services.options_store_service import holds_day

        symbol = f"{base.upper()}{expiry.upper()}FUT"
        return symbol if holds_day(symbol, exchange, prev_trading_day(expires)) else None
    for listed in upcoming_futures(base, exchange, today):
        if listed["expiry_date"] == expires:
            return str(listed["symbol"])
    return None


def atm_price(spot: pd.Series, future: pd.Series | None, index: bool, strike_mode: str) -> float:
    """The price the ATM strike is nearest to, from the session's one-minute closes."""
    closes = spot if index or future is None or future.empty else future
    return float(closes.iloc[0] if strike_mode == "fixed" else closes.iloc[-1])


class PricesRefused(ConnectionError):
    """Prices a chart needs could not be had; the message is for the trader.

    `held_back`: OpenAlgo did not ask, to leave the last of the broker's request
    allowance to strategies (services/broker_allowance.py). The broker is well,
    and saying it did not answer would send the trader looking for a fault.

    Kept apart from a contract with no trades, which is an empty answer: drawn
    alike, a refusal would become a flat price nobody could tell from a real one.
    """

    def __init__(self, symbols: Sequence[str], held_back: bool = False) -> None:
        self.symbols = tuple(symbols)
        self.held_back = held_back
        named = ", ".join(self.symbols[:3]) + (" and others" if len(self.symbols) > 3 else "")
        if held_back:
            super().__init__(
                f"Your broker's request limit is nearly used up, so the prices of {named} are "
                "waiting and what is left is kept for your strategies. They come back on their "
                "own, within 30 minutes at most. Until then, open fewer new charts."
            )
            return
        super().__init__(
            f"Your broker did not answer for the prices of {named}, so the chart would be "
            "incomplete. Try again in a minute. At night the last session's prices can be "
            "missing until the morning."
        )


def never_listed(symbol: str, exchange: str) -> bool:
    """Whether only the other side of this strike is listed, so there is no such contract.

    Far strikes of a stock can be listed as calls alone (PNB 108, 113 and 116
    of 29-Dec-2026). With both sides missing it is the symbol table that is
    incomplete, or the contract has expired, and nothing is known.
    """
    from database.token_db import get_token

    other = {"CE": "PE", "PE": "CE"}.get(symbol[-2:])
    if other is None or get_token(symbol, exchange):
        return False
    return bool(get_token(symbol[:-2] + other, exchange))


def untraded_at_open(legs: dict[str, pd.DataFrame | None], opening: datetime) -> list[str]:
    """The contracts with no candle for the session's first minute."""
    return [s for s, df in legs.items() if df is None or opening not in df.index]


def with_opening(
    df: pd.DataFrame | None, opening: datetime, close: float | None
) -> pd.DataFrame | None:
    """The contract's candles, starting from the previous close when it opened untraded."""
    if close is None or (df is not None and opening in df.index):
        return df
    first = pd.DataFrame({"close": [close]}, index=pd.DatetimeIndex([opening]))
    return first if df is None else pd.concat([first, df]).sort_index()


def previous_closes(
    symbols: Sequence[str], exchange: str, session: date, today: date, api_key: str
) -> dict[str, float]:
    """{symbol: its close before `session`}, from the local history, else the broker.

    For today the rest come from one multi-symbol quote per 500 contracts; for
    a past session each is one day of history. A contract neither has is left out.

    Raises:
        PricesRefused: the broker did not answer, so a close may exist unseen.
    """
    out: dict[str, float] = {}
    missing = []
    for symbol in symbols:
        kept = _PREVIOUS_CLOSE.get((symbol, exchange, session))
        if kept is not None:
            out[symbol] = kept
        elif not never_listed(symbol, exchange):
            missing.append(symbol)
    if not missing:
        return out
    found = _last_closes(missing, exchange, prev_trading_day(session), api_key, session == today)
    if session == today:
        rest = [s for s in missing if s not in found]
        found.update(_quoted_closes(rest, exchange, api_key))
    for symbol, close in found.items():
        _PREVIOUS_CLOSE[(symbol, exchange, session)] = close
    return out | found


def _last_closes(
    symbols: Sequence[str], exchange: str, day: date, api_key: str, local_only: bool
) -> dict[str, float]:
    from services.history_service import get_history
    from services.minute_collector import session_candles
    from services.options_store_service import holds_day, stored_history

    out: dict[str, float] = {}
    for symbol in symbols:
        known, candles = session_candles(symbol, exchange, day)
        if known and candles is not None:
            out[symbol] = float(candles["close"].iloc[-1])
            continue
        if local_only and not holds_day(symbol, exchange, day):
            continue
        answer = stored_history(
            symbol, exchange, "1m", day.isoformat(), day.isoformat(), api_key=api_key
        )
        if answer is None:
            answer = strict_history.one_day(symbol, exchange, day)
        if answer is None:
            answer = get_history(
                symbol=symbol,
                exchange=exchange,
                interval="1m",
                start_date=day.isoformat(),
                end_date=day.isoformat(),
                api_key=api_key,
            )
        if not answer[0]:
            raise PricesRefused([symbol])
        rows = answer[1].get("data") or []
        close = max(rows, key=lambda r: r["timestamp"])["close"] if rows else None
        if close is not None and close > 0:
            out[symbol] = float(close)
    return out


def _quoted_closes(symbols: Sequence[str], exchange: str, api_key: str) -> dict[str, float]:
    from services.quotes_service import get_multiquotes

    out: dict[str, float] = {}
    for i in range(0, len(symbols), QUOTES_PER_REQUEST):
        part = [{"symbol": s, "exchange": exchange} for s in symbols[i : i + QUOTES_PER_REQUEST]]
        ok, answer, _ = get_multiquotes(part, api_key=api_key)
        if not ok:
            raise PricesRefused(symbols)
        for result in answer.get("results", []):
            close = (result.get("data") or {}).get("prev_close")
            if close is not None and close > 0:
                out[str(result.get("symbol"))] = float(close)
    return out
