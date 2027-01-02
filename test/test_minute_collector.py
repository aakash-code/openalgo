"""The bulk one-minute candle collector and its Parquet lake: no broker, no network."""

from datetime import date, datetime, timedelta

import pytest

from broker.upstox.api import minute_candles
from broker.upstox.api.minute_candles import Candle
from database import candle_lake
from services import minute_collector as mc

DAY = date(2026, 12, 21)
OPENS = mc.IST.localize(datetime(2026, 12, 21, 9, 15))
A, B = "PNB29DEC26140CE", "PNB29DEC26140PE"


def at(minute, second=12):
    return OPENS + timedelta(minutes=minute, seconds=second)


def closes(session):
    """The closes of a (whole, candles) answer that must be whole."""
    whole, candles = session
    assert whole
    return list(candles["close"])


def candle(minute, close, volume=10):
    return Candle(int(at(minute, 0).timestamp()), close, close + 1, close - 1, close, volume)


@pytest.fixture(autouse=True)
def lake(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDLE_LAKE_DIR", str(tmp_path / "lake"))
    monkeypatch.setattr(mc, "_board", None)
    mc._futures.clear()


@pytest.fixture
def board():
    return mc.Board(DAY, [A, B], OPENS, OPENS + timedelta(minutes=5))


def test_a_minute_without_a_trade_is_not_a_missing_minute(board):
    board.record({A: [candle(0, 5.05)], B: []}, 0)
    board.record({A: [candle(0, 5.05), candle(1, 6.0)], B: [candle(1, 3.0)]}, 1)
    whole, candles = board.session(B, at(2, 30))
    assert whole
    assert list(candles["close"]) == [3.0]
    assert candles.index[0] == at(1, 0)
    whole, candles = board.session(A, at(2, 30))
    assert whole
    assert list(candles["close"]) == [5.05, 6.0]
    assert list(candles["volume"]) == [10, 10]


def test_a_contract_with_a_minute_never_asked_for_is_not_served(board):
    board.record({A: [candle(1, 6.0)]}, 1)
    assert board.session(A, at(3)) == (False, None)
    assert board.session("PNB29DEC26999CE", at(3)) == (False, None)


def test_the_minute_that_just_finished_may_still_be_on_its_way(board):
    board.record({A: [candle(0, 5.0)]}, 0)
    assert board.session(A, at(2, 1))[0]
    assert not board.session(A, at(3, 1))[0]


def test_the_forming_minute_is_not_kept(board):
    board.record({A: [candle(0, 5.0), candle(1, 9.0)]}, 0)
    assert closes(board.session(A, at(2, 1))) == [5.0]
    board.record({A: [candle(1, 6.0)]}, 1)
    assert closes(board.session(A, at(2, 30))) == [5.0, 6.0]


def test_a_failed_request_is_asked_once_more_in_the_same_minute(board):
    asked = []

    def ask(symbols):
        asked.append(list(symbols))
        if len(asked) == 1:
            raise ConnectionError("refused")
        return {s: [candle(0, 5.0)] for s in symbols}

    assert mc.collect(board, ask, 1, lambda: at(1)) == 2
    assert asked == [[A], [B], [A]]
    assert board.missing(0) == []


def test_an_answer_that_arrives_in_the_next_minute_is_dropped(board):
    clock = iter([at(1), at(1, 58), at(2, 1), at(2, 2)])
    kept = mc.collect(board, lambda s: {A: [candle(1, 9.0)], B: []}, 500, lambda: next(clock))
    assert kept == 0
    assert board.missing(0) == [A, B]


def test_nothing_is_asked_before_the_first_minute_ends_or_after_the_last(board):
    def refuse(symbols):
        pytest.fail("asked outside the session")

    assert mc.collect(board, refuse, 500, lambda: at(0)) == 0
    assert mc.collect(board, refuse, 500, lambda: at(6)) == 0


def test_a_restart_takes_back_what_was_on_disk(board):
    board.record({A: [candle(0, 5.05)], B: []}, 0)
    board.flush(1)
    again = mc.Board(DAY, [A, B], OPENS, OPENS + timedelta(minutes=5))
    again.restore(candle_lake.load_parts(DAY))
    assert again.missing(0) == []
    again.record({A: [candle(1, 6.0)], B: [candle(1, 3.0)]}, 1)
    again.flush(2)
    assert closes(again.session(A, at(2, 30))) == [5.05, 6.0]
    assert closes(again.session(B, at(2, 30))) == [3.0]
    assert len(candle_lake.load_parts(DAY)) == 4


def fill_day(board, minutes):
    for m in range(minutes):
        board.record({A: [candle(m, 5.0 + m)], B: []}, m)
    board.flush(minutes)
    return candle_lake.finish_day(DAY)


def served(monkeypatch, symbol, minutes=5):
    monkeypatch.setattr(
        "services.option_greeks_service.session_close",
        lambda exchange, day: OPENS + timedelta(minutes=minutes),
    )
    return mc.session_candles(symbol, "NFO", DAY)


def test_a_finished_day_is_one_file_and_is_read_back_exactly(board, monkeypatch):
    assert fill_day(board, 5) == 10
    assert candle_lake.days_kept() == [DAY]
    assert candle_lake.unfinished_days(date(2026, 12, 22)) == []
    known, candles = served(monkeypatch, A)
    assert known
    assert list(candles["close"]) == [5.0, 6.0, 7.0, 8.0, 9.0]
    assert candles.index[0] == OPENS
    # Followed all day and never traded: known, so the broker is not asked.
    assert served(monkeypatch, B) == (True, None)
    assert served(monkeypatch, "PNB29DEC26150CE") == (False, None)


def test_a_restart_in_the_evening_reads_the_day_from_its_file(board, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at(420)

    fill_day(board, 5)
    monkeypatch.setattr(mc, "_board", None)
    monkeypatch.setattr(mc, "datetime", Clock)
    assert list(served(monkeypatch, A)[1]["close"]) == [5.0, 6.0, 7.0, 8.0, 9.0]


def test_a_past_day_with_a_minute_missing_goes_to_the_broker(board, monkeypatch):
    fill_day(board, 4)
    assert served(monkeypatch, A) == (False, None)


def test_only_the_oldest_days_are_dropped(board):
    fill_day(board, 2)
    for day in (date(2026, 12, 17), date(2026, 12, 18)):
        candle_lake.write_part(day, candle_lake.load_parts(DAY))
        candle_lake.finish_day(day)
    assert candle_lake.prune(2) == 1
    assert candle_lake.days_kept() == [date(2026, 12, 18), DAY]


def test_the_band_leans_out_of_the_money():
    legs = mc.band([90, 95, 100, 105, 110], 101, otm=2, itm=1)
    assert [k for k, side in legs if side == "CE"] == [95, 100, 105, 110]
    assert [k for k, side in legs if side == "PE"] == [90, 95, 100, 105]
    assert mc.band([], 100, 2, 1) == []


def test_collection_is_off_unless_asked_for(monkeypatch):
    monkeypatch.delenv("MINUTE_CANDLES_ENABLED", raising=False)
    assert not mc.enabled()
    mc.init_minute_collector()
    assert mc._scheduler is None


def test_upstox_answers_are_matched_by_token_and_bad_candles_left_out(monkeypatch):
    raw = {"open": 5, "high": 6, "low": 4, "close": 5.5, "volume": 7, "ts": 1797916500000}
    answer = {
        "status": "success",
        "data": {
            "x": {"instrument_token": "NSE_FO|1", "prev_ohlc": raw, "live_ohlc": None},
            "y": {"instrument_token": "NSE_FO|2", "prev_ohlc": {**raw, "close": 0}},
        },
    }
    monkeypatch.setattr(minute_candles, "get_api_response", lambda *a: answer)

    def lookup(symbol, exchange):
        return {A: "NSE_FO|1", B: "NSE_FO|2"}.get(symbol)

    monkeypatch.setattr(
        minute_candles, "get_tokens_bulk", lambda pairs: [lookup(*pair) for pair in pairs]
    )
    got = minute_candles.latest_minutes("t", [A, B, "GONE"], "NFO")
    assert got == {A: [Candle(1797916500, 5.0, 6.0, 4.0, 5.5, 7)], B: []}


def test_an_upstox_refusal_is_an_error_not_an_empty_answer(monkeypatch):
    monkeypatch.setattr(minute_candles, "get_tokens_bulk", lambda pairs: ["NSE_FO|1"])
    refused = {"status": "error", "errors": [{"message": "Invalid token"}]}
    monkeypatch.setattr(minute_candles, "get_api_response", lambda *a: refused)
    with pytest.raises(ConnectionError, match="Invalid token"):
        minute_candles.latest_minutes("t", [A], "NFO")
    with pytest.raises(ValueError, match="at most 500"):
        minute_candles.latest_minutes("t", [A] * 501, "NFO")


@pytest.fixture
def running(monkeypatch):
    """A trading minute of the scheduler, with a broker that answers and a clock that stands still."""
    clock = {"now": at(1)}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"]

    monkeypatch.setattr(mc, "datetime", Clock)
    monkeypatch.setattr("utils.trading_calendar.is_trading_day", lambda day: True)
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    monkeypatch.setattr("database.auth_db.get_auth_token_broker", lambda key: ("token", "upstox"))
    monkeypatch.setattr(
        "services.option_greeks_service.session_close", lambda *a: OPENS + timedelta(minutes=5)
    )
    monkeypatch.setattr(mc, "contracts", lambda day, key: [A, B])

    def answer(token, symbols, exchange):
        minute = int((clock["now"] - OPENS).total_seconds() // 60) - 1
        return {s: [candle(minute, 5.0 + minute)] for s in symbols}

    monkeypatch.setattr(minute_candles, "latest_minutes", answer)
    return clock


def test_a_session_is_collected_kept_and_finished(running):
    for minute in range(1, 6):
        running["now"] = at(minute)
        mc.sweep()
    assert closes(mc.session_candles(A, "NFO", DAY)) == [5.0, 6.0, 7.0, 8.0, 9.0]
    running["now"] = at(400)
    mc.finish()
    assert candle_lake.days_kept() == [DAY]
    # The next day it is read from the file, not from yesterday's board.
    running["now"] = at(24 * 60)
    assert closes(mc.session_candles(A, "NFO", DAY)) == [5.0, 6.0, 7.0, 8.0, 9.0]
    assert mc.session_candles(A, "BFO", DAY) == (False, None)


def test_a_broker_without_the_bulk_request_is_left_alone(running, monkeypatch):
    monkeypatch.setattr("database.auth_db.get_auth_token_broker", lambda key: ("t", "zerodha"))
    mc.sweep()
    assert mc._board is None


def test_a_holiday_is_not_collected(running, monkeypatch):
    monkeypatch.setattr("utils.trading_calendar.is_trading_day", lambda day: False)
    mc.sweep()
    assert mc._board is None


def test_the_contracts_are_each_stocks_future_and_the_band_around_it(monkeypatch):
    found = {"PNB": ("29DEC26", "PNB29DEC26FUT"), "HALTED": ("29DEC26", "HALTED29DEC26FUT")}
    quotes = {"results": [{"symbol": "PNB29DEC26FUT", "data": {"ltp": 0, "prev_close": 141}}]}
    monkeypatch.setattr(mc, "_futures_of_the_expiry", lambda day: found)
    monkeypatch.setattr(
        "services.quotes_service.get_multiquotes", lambda *a, **k: (True, quotes, 200)
    )
    monkeypatch.setattr(
        "services.option_symbol_service.get_available_strikes", lambda *a: [135.0, 140.0, 145.0]
    )
    monkeypatch.setenv("MINUTE_CANDLES_OTM", "1")
    monkeypatch.setenv("MINUTE_CANDLES_ITM", "0")
    assert mc.contracts(DAY, "k") == [
        "PNB29DEC26FUT",
        "PNB29DEC26140CE",
        "PNB29DEC26145CE",
        "PNB29DEC26135PE",
        "PNB29DEC26140PE",
    ]


def test_no_futures_prices_is_an_error_so_the_next_minute_tries_again(monkeypatch):
    monkeypatch.setattr(mc, "_futures_of_the_expiry", lambda day: {"PNB": ("29DEC26", "F")})
    monkeypatch.setattr("services.quotes_service.get_multiquotes", lambda *a, **k: (False, {}, 500))
    with pytest.raises(ConnectionError):
        mc.contracts(DAY, "k")


@pytest.fixture
def recorder(monkeypatch):
    """The tick recorder on for NIFTY (NFO) and SENSEX (BFO), with one stock collected beside it."""
    from services import oi_flow_recorder_service, option_symbol_service, tick_capture_service

    monkeypatch.setenv("TICKS_RECORDER_ENABLED", "true")
    monkeypatch.setenv("TICKS_UNDERLYINGS", "NIFTY:NSE_INDEX,SENSEX:BSE_INDEX")
    monkeypatch.setenv("MINUTE_CANDLES_OTM", "1")
    monkeypatch.setenv("MINUTE_CANDLES_ITM", "0")
    monkeypatch.setattr(mc, "_futures_of_the_expiry", lambda day: {"PNB": ("29DEC26", "PNBFUT")})
    monkeypatch.setattr(mc, "without_unlisted", list)
    monkeypatch.setattr(tick_capture_service, "strikes_around_atm", lambda: 1)
    monkeypatch.setattr(mc, "TICK_STRIKES_BEYOND", 1)
    monkeypatch.setattr(oi_flow_recorder_service, "nearest_expiry", lambda *_: "22DEC26")
    monkeypatch.setattr(
        option_symbol_service,
        "near_month_futures",
        lambda name, _e, count: [{"symbol": f"{name}FUT{n}"} for n in range(1, count + 1)],
    )
    strikes = {"PNB": [135.0, 140.0], "NIFTY": [25000.0 + 50 * n for n in range(9)]}
    monkeypatch.setattr(option_symbol_service, "get_available_strikes", lambda n, *_: strikes[n])
    prices = {"PNBFUT": 141, "NIFTYFUT1": 25210}

    def quotes(wanted, api_key):
        found = [{"symbol": w["symbol"], "data": {"ltp": prices.get(w["symbol"])}} for w in wanted]
        return True, {"results": found}, 200

    monkeypatch.setattr("services.quotes_service.get_multiquotes", quotes)
    return prices


STOCK = ["PNBFUT", "PNB29DEC26140CE", "PNB29DEC26135PE", "PNB29DEC26140PE"]


def test_every_contract_the_tick_recorder_can_reach_is_collected_first(recorder):
    near = [25100, 25150, 25200, 25250, 25300]
    options = [f"NIFTY22DEC26{k}{side}" for side in ("CE", "PE") for k in near]
    assert mc.contracts(DAY, "k") == ["NIFTYFUT1", "NIFTYFUT2", *options, *STOCK]


def test_nothing_is_added_while_the_tick_recorder_is_off(recorder, monkeypatch):
    monkeypatch.setenv("TICKS_RECORDER_ENABLED", "false")
    assert mc.contracts(DAY, "k") == STOCK


def test_a_recorded_index_that_cannot_be_listed_does_not_stop_the_stocks(recorder, monkeypatch):
    from services import oi_flow_recorder_service

    def unreadable(*_):
        raise RuntimeError("the symbol table could not be read")

    monkeypatch.setattr(oi_flow_recorder_service, "nearest_expiry", unreadable)
    assert mc.contracts(DAY, "k") == STOCK
    monkeypatch.setattr(oi_flow_recorder_service, "nearest_expiry", lambda *_: "22DEC26")
    recorder["NIFTYFUT1"] = None  # no price to centre the strikes on
    assert mc.contracts(DAY, "k") == STOCK


def test_a_missed_minute_is_named_and_the_others_are_served(board, monkeypatch):
    for m in (0, 2, 3):
        board.record({A: [candle(m, 5.0 + m)], B: []}, m)
    monkeypatch.setattr(mc, "_board", board)
    missed, candles = mc.collected_today(A, at(4, 30))
    assert missed == [int(at(1, 0).timestamp())]
    assert list(candles["close"]) == [5.0, 7.0, 8.0]
    assert mc.collected_today(B, at(4, 30)) == (missed, None)
    assert board.session(A, at(4, 30)) == (False, None)
    # Minute 2 has only just ended at 3:30: it may still be on its way, and is not missed.
    assert mc.collected_today(A, at(3, 30))[0] == missed
    assert mc.collected_today("PNB29DEC26999CE", at(4, 30)) is None
    assert mc.collected_today(A, at(4, 30) + timedelta(days=1)) is None
