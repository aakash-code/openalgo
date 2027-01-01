"""A chart gets every minute of every contract or a refusal, never a hole: no broker, no network."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

pytest.importorskip("opengreeks")

from broker.upstox.api import minute_candles
from broker.upstox.api import fork_budgets
from broker.upstox.api.rate_limiter import SlidingWindowLimiter
from services import broker_allowance, live_option_book, stock_oi, strict_history
from services import minute_collector as mc
from services import options_store_service as store
from services import vega_analysis_service as vas
from services import vega_basis as basis
from utils.broker_backpressure import BrokerBusyError

DAY = date(2026, 12, 22)
OPENS = mc.IST.localize(datetime(2026, 12, 22, 9, 15))
CLOSES = OPENS + timedelta(minutes=390)
PNB = "PNB29DEC26139CE"
LISTED = pd.DataFrame(
    [("PNB", "2026-12-29", 139.0, "CE", PNB)],
    columns=["underlying", "expiry", "strike", "side", "symbol"],
)
NIFTY = "NIFTY29DEC2625300CE"


def at(minute, second=30):
    return OPENS + timedelta(minutes=minute, seconds=second)


def candles(minutes, price=5.0):
    index = pd.DatetimeIndex([at(m, 0) for m in minutes], name="datetime")
    columns = ("open", "high", "low", "close")
    return pd.DataFrame(dict.fromkeys(columns, price) | {"volume": 10}, index=index)


class Clock(datetime):
    minute_now = 0

    @classmethod
    def now(cls, tz=None):
        return at(cls.minute_now)


@pytest.fixture
def desk(monkeypatch):
    """The service at a chosen minute of the session, over a broker that counts what it is asked."""
    asked = []
    state = {"traded": lambda minute: True, "refuse": False}

    def history(symbol, exchange, interval, start, end, api_key):
        asked.append(symbol)
        if state["refuse"]:
            raise basis.PricesRefused([symbol])
        finished = [m for m in range(Clock.minute_now) if state["traded"](m)]
        return candles(finished) if finished else None

    monkeypatch.setattr(vas, "datetime", Clock)
    monkeypatch.setattr(vas.time, "monotonic", lambda: Clock.minute_now * 60.0)
    monkeypatch.setattr(vas, "_fetch_history", history)
    monkeypatch.setattr(vas, "session_close", lambda *a: CLOSES)
    monkeypatch.setattr(vas, "_refresh_live_later", lambda key, api_key: asked.append("later"))
    monkeypatch.setattr(vas, "_live_quotes", lambda symbols, api_key: dict.fromkeys(symbols, 6.0))
    monkeypatch.setattr(broker_allowance, "room", lambda *_: 1900)
    monkeypatch.setattr(mc, "datetime", Clock)
    monkeypatch.setattr(mc, "_board", None)
    vas._LIVE_HISTORY.clear()
    vas._LIVE_MINUTES.clear()

    def read(minute, symbol=PNB):
        Clock.minute_now = minute
        frame = vas._history_df(symbol, "NFO", "1m", str(DAY), str(DAY), "k", True)
        live = vas.with_live_minute({(symbol, "NFO"): frame}, "1m", DAY, "NFO", "k")
        return live[(symbol, "NFO")]

    state |= {"read": read, "asked": asked}
    yield state
    vas._LIVE_HISTORY.clear()
    vas._LIVE_MINUTES.clear()


def test_a_stock_reopened_later_has_the_minutes_in_between(desk):
    desk["read"](170)
    frame = desk["read"](208)
    assert list(frame.index) == [at(m, 0) for m in range(209)]
    assert desk["asked"] == [PNB, PNB]


def test_a_page_left_open_is_carried_by_its_quotes(desk):
    for minute in range(170, 190):
        frame = desk["read"](minute)
        assert list(frame.index) == [at(m, 0) for m in range(minute + 1)]
    assert desk["asked"].count(PNB) == 1


def test_a_page_that_stopped_for_a_while_is_read_again(desk):
    for minute in (170, 171, 172, 180):
        frame = desk["read"](minute)
    assert list(frame.index) == [at(m, 0) for m in range(181)]


def test_quotes_with_a_gap_between_them_do_not_join_a_frame(desk):
    key = (PNB, "NFO", "1m", str(DAY))
    Clock.minute_now = 180
    vas._LIVE_MINUTES[key] = {at(m, 0): 6.0 for m in range(170, 181)}
    assert vas._unbroken(PNB, "NFO", "1m", 170 * 60.0)
    vas._LIVE_MINUTES[key] = {at(m, 0): 6.0 for m in (171, 172, 179, 180)}
    assert not vas._unbroken(PNB, "NFO", "1m", 170 * 60.0)


def test_after_the_close_a_whole_day_is_not_asked_for_again(desk):
    desk["read"](395)
    desk["read"](600)
    assert desk["asked"].count(PNB) == 1


def test_a_frame_from_before_the_close_is_read_again_after_it(desk):
    desk["read"](300)
    desk["read"](600)
    assert desk["asked"] == [PNB, PNB]


def test_a_reopened_stock_the_broker_refuses_is_a_refusal_not_an_old_chart(desk):
    desk["read"](170)
    desk["refuse"] = True
    with pytest.raises(basis.PricesRefused):
        desk["read"](208)


def test_a_page_leaves_the_last_requests_to_the_strategies(desk, monkeypatch):
    monkeypatch.setattr(broker_allowance, "room", lambda *_: broker_allowance.KEEP_FROM_PAGES)
    with pytest.raises(basis.PricesRefused, match="request limit is nearly used up"):
        desk["read"](170)
    assert desk["asked"] == []


def test_a_chart_says_whether_the_limit_or_the_broker_kept_its_prices(desk, monkeypatch):
    Clock.minute_now = 170

    def ask():
        wanted = [("a", PNB, "NFO"), ("b", "PNB29DEC26105CE", "NFO")]
        return vas._history_many(wanted, "1m", str(DAY), str(DAY), "k", strict=True)

    desk["refuse"] = True
    with pytest.raises(basis.PricesRefused, match="did not answer") as broker:
        ask()
    monkeypatch.setattr(broker_allowance, "room", lambda *_: broker_allowance.KEEP_FROM_PAGES)
    with pytest.raises(basis.PricesRefused, match="request limit is nearly used up") as limit:
        ask()
    assert "did not answer" not in str(limit.value)
    assert (broker.value.held_back, limit.value.held_back) == (False, True)


def followed(monkeypatch, collected):
    board = mc.Board(DAY, [PNB], OPENS, CLOSES)
    for minute in collected:
        board.record({PNB: [_bulk(minute)]}, minute)
    monkeypatch.setattr(mc, "_board", board)
    return board


def _bulk(minute, close=7.0):
    start = int(at(minute, 0).timestamp())
    return minute_candles.Candle(start, close, close, close, close, 10)


def test_one_history_request_fills_a_followed_contract_for_the_day(desk, monkeypatch):
    # Started at 12:01 and refused for ten minutes, as on 22-Dec-2026.
    board = followed(monkeypatch, [*range(166, 186), *range(197, 208)])
    frame = desk["read"](208)
    assert list(frame.index) == [at(m, 0) for m in range(209)]
    for minute in range(208, 260):
        board.record({PNB: [_bulk(minute)]}, minute)
    frame = desk["read"](260)
    assert desk["asked"] == [PNB]
    # What was collected stays; only what was missing came from history.
    assert list(frame.index) == [at(m, 0) for m in range(261)]
    assert set(frame["close"].iloc[:166]) == {5.0}
    assert set(frame["close"].iloc[166:186]) == {7.0}
    assert set(frame["close"].iloc[186:197]) == {5.0}


def test_a_minute_without_a_trade_is_filled_as_one(desk, monkeypatch):
    followed(monkeypatch, range(100, 120))
    desk["traded"] = lambda minute: minute % 2 == 0
    frame = desk["read"](120)
    assert at(50, 0) in frame.index
    assert at(51, 0) not in frame.index
    assert mc.session_candles(PNB, "NFO", DAY)[0]


def test_history_does_not_speak_for_a_minute_it_was_asked_too_early_for():
    board = mc.Board(DAY, [PNB], OPENS, CLOSES)
    board.heal(PNB, candles(range(9)), 8)
    assert board.missing(8) == []
    assert board.missing(9) == [PNB]


def test_the_minute_before_the_request_is_not_taken_as_untraded(monkeypatch):
    board = followed(monkeypatch, [])
    mc.heal(PNB, "NFO", candles(range(9)), at(10))
    assert board.missing(8) == []
    assert board.missing(9) == [PNB]


def test_the_filled_minutes_are_in_the_finished_day(desk, monkeypatch, tmp_path):
    monkeypatch.setenv("CANDLE_LAKE_DIR", str(tmp_path / "lake"))
    board = followed(monkeypatch, range(200, 390))
    board.flush(390)
    board.heal(PNB, candles(range(200)), 199)
    mc.finish(DAY)
    monkeypatch.setattr(mc, "_board", None)
    monkeypatch.setattr("services.option_greeks_service.session_close", lambda *a: CLOSES)
    Clock.minute_now = 60 * 24
    known, kept = mc.session_candles(PNB, "NFO", DAY)
    assert known
    assert len(kept) == 390


# ---- the index recorder's own gaps -----------------------------------------


def recorded(monkeypatch, minutes, source="feed"):
    rows = [(at(m + 1, 0).replace(tzinfo=None), 9.0, 1, 1, source) for m in minutes]
    monkeypatch.setattr(live_option_book, "enabled", lambda: True)
    monkeypatch.setattr("database.oi_flow_db.contracts_minutes", lambda names, day: {NIFTY: rows})


def many(minute, interval="1m"):
    Clock.minute_now = minute
    wanted = [("leg", NIFTY, "NFO")]
    return vas._history_many(wanted, interval, str(DAY), str(DAY), "k", True)["leg"]


def test_a_whole_record_is_answered_at_once_and_asks_for_its_opening_candle(desk, monkeypatch):
    recorded(monkeypatch, range(168))
    assert many(168)["close"].tolist() == [9.0] * 168
    assert desk["asked"] == ["later"]


def test_the_day_starts_at_the_brokers_opening_candle_and_goes_on_as_recorded(desk, monkeypatch):
    # 1-Jan-2027: the feed's price at 09:16:00 was 1 to 3 percent from the 09:15 candle's.
    monkeypatch.setattr(vas, "_refresh_live_later", lambda key, api_key: vas._pull_live(key, "k"))
    recorded(monkeypatch, range(168))
    many(168)
    assert many(168)["close"].tolist() == [5.0] + [9.0] * 167
    recorded(monkeypatch, range(250))
    assert many(250)["close"].tolist() == [5.0] + [9.0] * 249
    assert desk["asked"] == [NIFTY]


def test_an_opening_candle_that_is_not_final_is_neither_asked_for_nor_used(desk, monkeypatch):
    monkeypatch.setattr(vas, "_refresh_live_later", lambda key, api_key: vas._pull_live(key, "k"))
    recorded(monkeypatch, range(1))
    assert many(1)["close"].tolist() == [9.0]
    assert desk["asked"] == []
    vas._pull_live((NIFTY, "NFO", "1m", str(DAY), str(DAY)), "k")
    recorded(monkeypatch, range(4))
    assert many(4)["close"].tolist() == [9.0] * 4
    assert many(4)["close"].tolist() == [5.0] + [9.0] * 3
    assert desk["asked"] == [NIFTY, NIFTY]


def test_after_the_close_the_answer_waits_for_the_opening_candle(desk, monkeypatch):
    """The evening's answer is the one kept for good."""
    recorded(monkeypatch, range(390))
    assert many(400)["close"].tolist() == [5.0] + [9.0] * 389
    many(460)
    assert desk["asked"] == [NIFTY]


def test_a_refused_opening_candle_leaves_the_recorded_price(desk, monkeypatch):
    desk["refuse"] = True
    recorded(monkeypatch, range(390))
    assert many(400)["close"].tolist() == [9.0] * 390


def test_minutes_the_recorder_lost_to_a_restart_come_from_the_broker_once(desk, monkeypatch):
    lost = (164, 165)
    recorded(monkeypatch, [m for m in range(168) if m not in lost])
    frame = many(168)
    assert list(frame.index) == [at(m, 0) for m in range(168)]
    assert [m for m, close in enumerate(frame["close"]) if close == 5.0] == [0, *lost]
    recorded(monkeypatch, [m for m in range(250) if m not in lost])
    assert len(many(250)) == 250
    assert desk["asked"] == [NIFTY]


def test_a_restart_soon_after_the_open_keeps_the_recorded_closes(desk, monkeypatch):
    # 23-Dec-2026: four of the first 31 minutes lost. The record was set aside, and
    # finished minutes held a passing quote until the broker's candles were read again.
    lost = (3, 4, 5, 6)
    recorded(monkeypatch, [m for m in range(31) if m not in lost])
    closes = many(31)["close"]
    assert list(closes.index) == [at(m, 0) for m in range(31)]
    assert [m for m, close in enumerate(closes) if close == 5.0] == [0, *lost]
    recorded(monkeypatch, [m for m in range(33) if m not in lost])
    assert many(33)["close"].iloc[31:].tolist() == [9.0, 9.0]
    assert desk["asked"] == [NIFTY]


def test_a_record_of_less_than_half_the_session_is_set_aside(desk, monkeypatch):
    recorded(monkeypatch, range(20, 31))
    assert set(many(31)["close"]) == {5.0}


def test_a_reading_not_from_the_feed_is_not_a_close(desk, monkeypatch):
    recorded(monkeypatch, range(60), source="chain")
    assert set(many(60)["close"]) == {5.0}


def test_a_longer_candle_of_the_record_is_its_last_minute(desk, monkeypatch):
    recorded(monkeypatch, range(60))
    frame = many(60, "5m")
    assert list(frame.index) == [at(m, 0) for m in range(0, 60, 5)]


# ---- the index and its future, which the record does not hold ----------------


def feed_closes(monkeypatch, closes):
    book = live_option_book.LiveOptionBook()
    kept = {at(m, 0).replace(tzinfo=None): price for m, price in closes.items()}
    book._closes[f"NFO:{PNB}"] = (DAY, kept)
    monkeypatch.setattr(live_option_book, "enabled", lambda: True)
    monkeypatch.setattr(live_option_book, "get_book", lambda: book)


def test_a_finished_minute_of_the_future_is_the_price_it_ended_on(desk, monkeypatch):
    desk["read"](170)
    # 170 was read as a passing quote, 169 as a candle; the feed closed both elsewhere.
    feed_closes(monkeypatch, {169: 8.0, 170: 9.0})
    closes = desk["read"](171)["close"]
    assert closes.tolist()[168:] == [5.0, 8.0, 9.0, 6.0]


def test_the_future_opens_where_its_options_do_at_the_finished_candle(desk, monkeypatch):
    feed_closes(monkeypatch, {0: 8.0, 1: 8.5})
    # Asked for as the opening minute ended, its candle is not final yet.
    assert desk["read"](1)["close"].tolist() == [8.0, 6.0]
    vas._LIVE_HISTORY.clear()
    assert desk["read"](3)["close"].tolist() == [5.0, 8.5, 5.0, 6.0]


def test_the_minute_in_progress_is_never_a_kept_close(desk, monkeypatch):
    feed_closes(monkeypatch, {170: 9.0})
    assert desk["read"](170)["close"].iloc[-1] == 6.0


def test_a_longer_candle_of_the_future_ends_on_its_last_minute(desk, monkeypatch):
    feed_closes(monkeypatch, {3: 7.0, 4: 8.0, 8: 9.0})
    Clock.minute_now = 12
    frame = candles([0, 5, 10])
    live = vas.with_live_minute({(PNB, "NFO"): frame}, "5m", DAY, "NFO", "k")[(PNB, "NFO")]
    # 5 to 9 has no price for its last minute, so its own candle stays.
    assert live["close"].tolist() == [8.0, 5.0, 5.0]


# ---- a refusal is not an empty answer --------------------------------------


@pytest.fixture
def upstox(monkeypatch):
    answer = {}
    monkeypatch.setattr(minute_candles, "get_tokens_bulk", lambda pairs: [answer.get("key", "K|1")])

    def respond(path, auth):
        answer["path"] = path
        if isinstance(answer["body"], Exception):
            raise answer["body"]
        return answer["body"]

    monkeypatch.setattr(minute_candles, "get_api_response", respond)
    return answer


def _ask(day=DAY):
    return minute_candles.day_candles("t", PNB, "NFO", day, DAY)


def test_the_candles_of_today_come_oldest_first_without_the_session_before(upstox):
    rows = [
        ["2026-12-22T09:16:00+05:30", 2, 3, 1, 2.5, 20, 200],
        ["2026-12-22T09:15:00+05:30", 1, 2, 1, 1.5, 10, 100],
        ["2026-12-21T15:29:00+05:30", 9, 9, 9, 9, 9, 9],
    ]
    upstox["body"] = {"status": "success", "data": {"candles": rows}}
    got = _ask()
    assert [r["close"] for r in got] == [1.5, 2.5]
    assert got[0]["timestamp"] == int(at(0, 0).timestamp())
    assert upstox["path"] == "/historical-candle/intraday/K%7C1/minutes/1"


def test_no_trades_is_an_empty_answer(upstox):
    upstox["body"] = {"status": "success", "data": {"candles": []}}
    assert _ask() == []


def test_a_refusal_is_raised(upstox):
    upstox["body"] = {"status": "error", "errors": [{"message": "no"}]}
    with pytest.raises(ConnectionError):
        _ask()


def test_a_contract_no_longer_listed_is_left_to_the_other_sources(upstox):
    upstox["key"] = None
    assert _ask() is None


@pytest.mark.parametrize("error", [BrokerBusyError("later"), ConnectionError("no"), OSError("x")])
def test_whatever_stops_the_request_is_a_refused_answer(upstox, monkeypatch, error):
    upstox["body"] = error
    monkeypatch.setattr(mc, "broker_module", lambda name: ("t", minute_candles))
    ok, _, status = strict_history.one_day(PNB, "NFO", DAY)
    assert (ok, status) == (False, 503)
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: None)
    # What the shared call says of the same refusal: a contract that never traded.
    monkeypatch.setattr(vas, "get_history", lambda **k: (True, {"data": []}, 200))
    with pytest.raises(basis.PricesRefused):
        vas._fetch_history(PNB, "NFO", "1m", str(DAY), str(DAY), "k")


# ---- a day the broker does not have now --------------------------------------

YESTERDAY = date(2026, 12, 21)


@pytest.fixture
def history_of_the_day(monkeypatch):
    """A broker's history by symbol, counting what it is asked."""
    held, asked = {}, []

    class Module:
        @staticmethod
        def day_candles(_auth, symbol, _exchange, _day, _today):
            asked.append(symbol)
            if isinstance(held.get(symbol), Exception):
                raise held[symbol]
            return held.get(symbol, [])

    Clock.minute_now = 60
    monkeypatch.setattr(strict_history, "datetime", Clock)
    monkeypatch.setattr(mc, "broker_module", lambda name: ("t", Module))
    strict_history._PUBLISHED.clear()
    yield held, asked
    strict_history._PUBLISHED.clear()


def test_a_day_missing_for_the_index_too_is_not_a_day_without_trades(history_of_the_day):
    held, asked = history_of_the_day
    ok, body, status = strict_history.one_day(PNB, "NFO", YESTERDAY)
    assert (ok, status) == (False, 503)
    assert "not available now" in body["message"]
    strict_history.one_day("PNB29DEC26140CE", "NFO", YESTERDAY)
    assert asked.count("NIFTY") == 1  # one look serves every contract of a chart


def test_an_empty_answer_of_a_day_the_index_has_is_a_day_without_trades(history_of_the_day):
    held, _ = history_of_the_day
    held["NIFTY"] = [{"close": 1.0}]
    assert strict_history.one_day(PNB, "NFO", YESTERDAY) == (
        True,
        {"status": "success", "data": []},
        200,
    )


def test_an_empty_answer_of_today_is_not_questioned(history_of_the_day):
    held, asked = history_of_the_day
    assert strict_history.one_day(PNB, "NFO", DAY)[0] is True
    assert asked == [PNB]


def test_an_index_the_broker_refuses_proves_nothing_and_is_asked_again(history_of_the_day):
    held, asked = history_of_the_day
    held["NIFTY"] = ConnectionError("no")
    assert strict_history.published(YESTERDAY) is False
    held["NIFTY"] = [{"close": 1.0}]
    assert strict_history.published(YESTERDAY) is True


def test_a_broker_that_cannot_tell_is_believed(monkeypatch):
    monkeypatch.setattr(mc, "broker_module", lambda name: None)
    assert strict_history.published(YESTERDAY) is True


def test_after_the_close_the_calendars_own_time_zone_is_no_error(desk, monkeypatch):
    # 22-Dec-2026, 17:00: every index chart failed once the session was over.
    zone = ZoneInfo("Asia/Kolkata")
    monkeypatch.setattr(vas, "session_close", lambda *a: CLOSES.astimezone(zone))
    recorded(monkeypatch, range(390))
    assert len(many(465)) == 390
    assert desk["asked"] == [NIFTY]


def test_background_history_keeps_to_the_paced_call(monkeypatch, tmp_path):
    monkeypatch.setattr(strict_history, "one_day", lambda *a: pytest.fail("not paced"))
    paced = []

    def history(*args, **kwargs):
        paced.append(kwargs["background"])
        return False, {}, 503

    monkeypatch.setattr(store, "enabled", lambda: True)
    monkeypatch.setattr(store, "today_ist", lambda: DAY)
    monkeypatch.setattr(store, "_trading_days", lambda start, end: [start])
    monkeypatch.setattr(store, "_stored_days", lambda *a: set())
    monkeypatch.setattr("services.history_service.get_history", history)
    store.stored_history(PNB, "NFO", "1m", "2026-12-21", "2026-12-21", background=True)
    assert paced == [True]


# ---- the allowance ---------------------------------------------------------


def test_room_counts_only_the_last_half_hour(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("broker.upstox.api.rate_limiter.time.time", lambda: now[0])
    limiter = SlidingWindowLimiter("t", 100, 100, 10)
    monkeypatch.setattr(fork_budgets, "STANDARD_LIMITER", limiter)
    for _ in range(4):
        limiter.reserve()
    assert fork_budgets.room() == 6
    now[0] += 1801
    assert fork_budgets.room() == 10


def test_a_broker_that_does_not_count_is_not_held_back(monkeypatch):
    monkeypatch.setattr(mc, "broker_module", lambda name: None)
    assert broker_allowance.spare(10_000)


@pytest.mark.parametrize(
    ("collect", "board", "keep"),
    [
        (mc.collect, mc.Board, broker_allowance.KEEP_FROM_CANDLES),
        (stock_oi.collect, stock_oi.Board, broker_allowance.KEEP_FROM_OPEN_INTEREST),
    ],
)
def test_a_recorder_stops_before_the_strategies_share(monkeypatch, collect, board, keep):
    # At the close of a 15 minute candle, which both read on a low allowance too.
    asked = []
    made = (
        board(DAY, [PNB], OPENS, CLOSES) if board is mc.Board else board(DAY, LISTED, OPENS, CLOSES)
    )

    def ask(symbols):
        asked.append(symbols)
        raise BrokerBusyError("later")

    monkeypatch.setattr(broker_allowance, "room", lambda *_: keep)
    collect(made, ask, 500, lambda: at(15))
    assert asked == []
    # With room again it asks, and a broker that is busy is not asked twice.
    monkeypatch.setattr(broker_allowance, "room", lambda *_: keep + 1)
    collect(made, ask, 500, lambda: at(15))
    assert len(asked) == 1
