"""The live option book (services/live_option_book.py): live from the feed, REST only when not.

The rules a trader relies on: a value is never stale while presented as
live, several tools asking at once cost one broker call, and the budget
drops the farthest strikes first.
"""

import threading
import time

import pytest

import services.live_option_book as lob
from utils import broker_call_stats


@pytest.fixture
def book(monkeypatch):
    b = lob.LiveOptionBook()
    b._wanted = frozenset({"NFO:NIFTY01DEC2625900CE", "NSE_INDEX:NIFTY"})
    b._info = {
        "NFO:NIFTY01DEC2625900CE": {"quote_exchange": "NSE_INDEX", "kind": "option"},
        "NSE_INDEX:NIFTY": {"quote_exchange": "NSE_INDEX", "kind": "spot"},
    }
    monkeypatch.setattr(b, "_market_open", lambda key: True)
    broker_call_stats.reset()
    return b


@pytest.fixture
def rest(monkeypatch):
    """The broker stand-in: counts multiquotes, answers every symbol."""
    calls = []

    def multiquotes(symbols, api_key=None, **_):
        calls.append([s["symbol"] for s in symbols])
        time.sleep(0.05)
        return (
            True,
            {
                "results": [
                    {
                        "symbol": s["symbol"],
                        "exchange": s["exchange"],
                        "data": {"ltp": 101.0, "oi": 5000, "volume": 7},
                    }
                    for s in symbols
                ]
            },
            200,
        )

    monkeypatch.setattr("services.quotes_service.get_multiquotes", multiquotes)
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    return calls


def test_a_fresh_tick_is_answered_from_the_feed_with_no_broker_call(book, rest):
    book.on_tick(
        {
            "symbol": "NIFTY01DEC2625900CE",
            "exchange": "NFO",
            "data": {"ltp": 212.5, "oi": 9_700_000, "volume": 12},
        }
    )
    got = book.quotes(["NFO:NIFTY01DEC2625900CE"])["NFO:NIFTY01DEC2625900CE"]
    assert got["ltp"] == 212.5 and got["oi"] == 9_700_000 and got["source"] == "feed"
    assert rest == []


def test_a_stale_tick_is_never_given_as_live_while_the_market_is_open(book, rest):
    book.apply("NFO:NIFTY01DEC2625900CE", {"ltp": 200.0, "oi": 1}, at=time.time() - 30)
    got = book.quotes(["NFO:NIFTY01DEC2625900CE"], max_age_s=5)["NFO:NIFTY01DEC2625900CE"]
    assert got["source"] == "rest" and got["ltp"] == 101.0
    assert len(rest) == 1


def test_after_the_close_the_last_tick_stands(book, rest, monkeypatch):
    monkeypatch.setattr(book, "_market_open", lambda key: False)
    book.apply("NFO:NIFTY01DEC2625900CE", {"ltp": 200.0, "oi": 1}, at=time.time() - 3600, fed=True)
    book._last_feed_at = time.time() - 3600  # the feed went quiet at the close
    got = book.quotes(["NFO:NIFTY01DEC2625900CE"])["NFO:NIFTY01DEC2625900CE"]
    assert got["source"] == "feed" and got["ltp"] == 200.0 and rest == []


def test_five_tools_asking_at_once_make_one_broker_call(book, rest):
    keys = ["NFO:NIFTY01DEC2626000CE", "NFO:NIFTY01DEC2626000PE"]
    gate = threading.Barrier(5)
    answers = []

    def ask():
        gate.wait(5)
        answers.append(book.quotes(keys, caller="test"))

    threads = [threading.Thread(target=ask) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(rest) == 1
    assert all(len(a) == 2 for a in answers)
    assert broker_call_stats.snapshot()["by_caller"]["test:multiquote"]["requests"] == 1


def test_an_unsent_open_interest_is_not_taken_as_zero(book):
    book.apply("NFO:NIFTY01DEC2625900CE", {"ltp": 200.0, "oi": 9_000_000})
    book.apply("NFO:NIFTY01DEC2625900CE", {"ltp": 201.0, "oi": 0})
    assert book._ticks["NFO:NIFTY01DEC2625900CE"]["oi"] == 9_000_000


def test_ticks_for_instruments_not_in_the_book_are_ignored(book):
    book.on_tick({"symbol": "RELIANCE", "exchange": "NSE", "data": {"ltp": 1.0}})
    assert "NSE:RELIANCE" not in book._ticks


def test_the_budget_drops_the_farthest_strikes_of_every_underlying_first():
    plan = [
        ("NIFTY", ["NSE_INDEX:NIFTY"], ["n0", "n1", "n2", "n3"]),
        ("BANKNIFTY", ["NSE_INDEX:BANKNIFTY"], ["b0", "b1", "b2", "b3"]),
    ]
    keys = lob.trim_to_budget(plan, 6)
    assert keys == ["NSE_INDEX:NIFTY", "NSE_INDEX:BANKNIFTY", "n0", "b0", "n1", "b1"]


def test_the_window_is_the_nearest_strike_and_n_either_side():
    strikes = [25800.0, 25850.0, 25900.0, 25950.0, 26000.0]
    assert lob.window_by_index(strikes, 25916.0, 1) == [25850.0, 25900.0, 25950.0]


def test_the_recorder_gets_only_contracts_the_feed_spoke_for_this_minute(book):
    book._info = {
        "NFO:NIFTY01DEC2625900CE": {"underlying": "NIFTY", "kind": "option"},
        "NFO:NIFTY01DEC2626000CE": {"underlying": "NIFTY", "kind": "option"},
    }
    book.apply("NFO:NIFTY01DEC2625900CE", {"ltp": 200.0, "oi": 9_000_000, "volume": 5})
    book.apply("NFO:NIFTY01DEC2626000CE", {"ltp": 120.0, "oi": 8_000_000}, at=time.time() - 300)
    book.copy_minute()
    from datetime import datetime

    from services.oi_flow_recorder_service import IST

    minute = datetime.now(IST).replace(tzinfo=None, second=0, microsecond=0)
    state = book.minute_state("NIFTY", minute)
    assert set(state) == {"NIFTY01DEC2625900CE"}
    assert state["NIFTY01DEC2625900CE"]["oi"] == 9_000_000


def _copied(book):
    """What the recorder reads for the minute copy_minute just copied."""
    from datetime import datetime

    from services.oi_flow_recorder_service import IST

    book.copy_minute()
    minute = datetime.now(IST).replace(tzinfo=None, second=0, microsecond=0)
    return book.minute_state("NIFTY", minute), book.minute_spot("NIFTY", minute)


def test_the_index_and_its_future_keep_the_price_each_minute_ended_on(book, monkeypatch):
    from datetime import datetime

    from services.oi_flow_recorder_service import IST

    class Clock(datetime):
        minute = 20

        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 23, 10, cls.minute, 0, 9000, tzinfo=IST)

    monkeypatch.setattr(lob, "datetime", Clock)
    monkeypatch.setattr(lob, "earlier_session", lambda *a: False)
    spot, future, option = "NSE_INDEX:NIFTY", "NFO:NIFTY29DEC26FUT", "NFO:NIFTY29DEC2625400CE"
    book._info = {
        key: {"underlying": "NIFTY", "kind": kind}
        for key, kind in ((spot, "spot"), (future, "future"), (option, "option"))
    }
    for Clock.minute, price in ((20, 25400.0), (21, 25410.0)):
        for key in book._info:
            book.apply(key, {"ltp": price, "oi": 1})
        book.copy_minute()
    book._ticks[future]["at"] = time.time() - 300  # the feed went quiet: no price is made up
    Clock.minute = 22
    book.copy_minute()
    day = Clock.now().date()
    ends = {datetime(2026, 12, 23, 10, 19): 25400.0, datetime(2026, 12, 23, 10, 20): 25410.0}
    assert book.minute_closes(future, day) == ends
    assert book.minute_closes(spot, day) == ends | {datetime(2026, 12, 23, 10, 21): 25410.0}
    assert book.minute_closes(option, day) == {}
    assert book.minute_closes(spot, day.replace(day=24)) == {}


def _ms_days_ago(days: int, seconds: int = 0) -> int:
    return int((time.time() - days * 86400 - seconds) * 1000)


def test_a_contract_last_traded_in_an_earlier_session_is_left_to_the_chain(book):
    # 7-Dec-2026 09:15: the subscription re-sent 4-Dec's state, OI 8,067,735
    # with 4-Dec's whole volume; NSE's file said 7,125,170.
    book._info = {
        "NFO:NIFTY08DEC2625600PE": {"underlying": "NIFTY", "kind": "option"},
        "NFO:NIFTY08DEC2625700PE": {"underlying": "NIFTY", "kind": "option"},
        "NSE_INDEX:NIFTY": {"underlying": "NIFTY", "kind": "spot"},
    }
    book.apply(
        "NFO:NIFTY08DEC2625600PE",
        {"ltp": 77.65, "oi": 8_067_735, "volume": 404_760_330, "ltt": _ms_days_ago(3)},
        fed=True,
    )
    book.apply(
        "NFO:NIFTY08DEC2625700PE",
        {"ltp": 96.8, "oi": 8_684_585, "volume": 5_219_630, "ltt": _ms_days_ago(0)},
        fed=True,
    )
    book.apply("NSE_INDEX:NIFTY", {"ltp": 25_620.0, "ltt": _ms_days_ago(3)}, fed=True)
    state, spot = _copied(book)
    assert set(state) == {"NIFTY08DEC2625700PE"}
    assert state["NIFTY08DEC2625700PE"]["oi"] == 8_684_585
    assert spot is None


def test_an_index_price_from_this_session_is_copied(book):
    book._info = {
        "NSE_INDEX:NIFTY": {"underlying": "NIFTY", "kind": "spot"},
        "NFO:NIFTY08DEC2625700PE": {"underlying": "NIFTY", "kind": "option"},
    }
    book.apply("NSE_INDEX:NIFTY", {"ltp": 25_611.5, "ltt": _ms_days_ago(0)}, fed=True)
    book.apply("NFO:NIFTY08DEC2625700PE", {"ltp": 96.8, "oi": 8_684_585}, fed=True)
    _, spot = _copied(book)
    assert spot == 25_611.5


@pytest.mark.parametrize(
    "ltt, kept",
    [
        (_ms_days_ago(1) // 1000, False),  # a feed that sends seconds
        (str(_ms_days_ago(1)), False),  # Upstox renders int64 as a string
        (_ms_days_ago(0) // 1000, True),
        ("2026-12-08 15:29:59", True),  # unreadable: judged by arrival alone, as before
    ],
)
def test_the_last_trade_time_is_read_in_the_units_a_feed_sends(book, ltt, kept):
    book._info = {"NFO:NIFTY08DEC2625700PE": {"underlying": "NIFTY", "kind": "option"}}
    book.apply("NFO:NIFTY08DEC2625700PE", {"ltp": 96.8, "oi": 8_684_585, "ltt": ltt}, fed=True)
    state, _ = _copied(book)
    assert ("NIFTY08DEC2625700PE" in state) is kept


# 9-Dec-2026 09:00 IST, as the feed's clocks read it.
ARRIVED = 1_796_786_400.0
SENT_MS = 1_796_786_400_000


def test_the_feed_delivery_lag_is_the_arrival_less_the_send_time(book):
    key = "NFO:NIFTY01DEC2625900CE"
    book.apply(
        key, {"ltp": 200.0, "oi": 9_000_000, "timestamp": SENT_MS - 2500}, at=ARRIVED, fed=True
    )
    assert book.health()["delivery_lag_s"] == 2.5
    book.apply(
        key, {"ltp": 201.0, "oi": 9_000_000, "timestamp": SENT_MS + 500}, at=ARRIVED + 1, fed=True
    )
    health = book.health()
    assert health["delivery_lag_s"] == 2.48  # 2.5 moved a hundredth of the way to 0.5
    assert health["delivery_lag_worst_s"] == 2.5


@pytest.mark.parametrize(
    "sent, counted",
    [
        (SENT_MS + 3_600_000, False),  # an hour ahead of arrival: clocks disagree
        (SENT_MS - 600_001, False),  # past ten minutes behind: not a delivery delay
        (SENT_MS // 1000 - 1, True),  # a feed that sends seconds
        (None, False),
    ],
)
def test_only_a_plausible_delay_is_counted(book, sent, counted):
    book.apply(
        "NFO:NIFTY01DEC2625900CE", {"ltp": 200.0, "oi": 1, "timestamp": sent}, at=ARRIVED, fed=True
    )
    assert (book.health()["delivery_lag_s"] is not None) is counted


def test_a_rest_quote_is_not_a_feed_delay(book):
    book.apply(
        "NFO:NIFTY01DEC2625900CE", {"ltp": 200.0, "oi": 1, "timestamp": SENT_MS - 3000}, at=ARRIVED
    )
    assert book.health()["delivery_lag_s"] is None


def test_the_report_logs_the_delay_and_starts_the_worst_again(book, caplog):
    book.apply(
        "NFO:NIFTY01DEC2625900CE",
        {"ltp": 200.0, "oi": 1, "timestamp": SENT_MS - 4000},
        at=ARRIVED,
        fed=True,
    )
    with caplog.at_level("INFO", logger="services.live_option_book"):
        book._log_calls()
    assert "arrived 4.00s after they were sent (running), worst 4.00s" in caplog.text
    assert book.health()["delivery_lag_worst_s"] == 0.0


def test_the_quote_exchange_follows_the_option_chain_services_rule():
    assert lob.quote_exchange_of("NIFTY", "NFO") == "NSE_INDEX"
    assert lob.quote_exchange_of("BHEL", "NFO") == "NSE"
    assert lob.quote_exchange_of("SENSEX", "BFO") == "BSE_INDEX"
    assert lob.quote_exchange_of("CRUDEOIL", "MCX") == "MCX"
    assert lob.quote_exchange_of("BTC", "DELTAIN") is None


def test_a_symbols_only_chain_makes_no_broker_call(book, rest, monkeypatch):
    legs = {
        f"NIFTY01DEC26{k}{s}": (float(k), s, 65)
        for k in range(25800, 26050, 50)
        for s in ("CE", "PE")
    }
    monkeypatch.setattr(book, "contracts", lambda u, ex, e: legs)
    monkeypatch.setattr("services.oi_flow_recorder_service.options_exchange", lambda q: "NFO")
    book.on_tick({"symbol": "NIFTY", "exchange": "NSE_INDEX", "data": {"ltp": 25916.0}})
    ok, chain, _ = book.option_chain(
        "NIFTY", "NSE_INDEX", "01DEC26", 1, caller="t", with_quotes=False
    )
    assert ok and [r["strike"] for r in chain["chain"]] == [25850.0, 25900.0, 25950.0]
    assert chain["atm_strike"] == 25900.0
    assert rest == []


def test_a_quiet_contract_is_current_while_the_feed_is_alive(book, rest):
    # The feed sends a contract only when it changes: a far strike can be
    # minutes old and still current, while anything else keeps arriving.
    book.apply("NFO:NIFTY01DEC2625900CE", {"ltp": 3.5, "oi": 100}, at=time.time() - 300, fed=True)
    book.on_tick({"symbol": "NIFTY", "exchange": "NSE_INDEX", "data": {"ltp": 25916.0}})
    got = book.quotes(["NFO:NIFTY01DEC2625900CE"])["NFO:NIFTY01DEC2625900CE"]
    assert got["source"] == "feed" and got["ltp"] == 3.5
    assert rest == []


def test_when_the_whole_feed_goes_quiet_in_market_hours_rest_takes_over(book, rest):
    book.apply("NFO:NIFTY01DEC2625900CE", {"ltp": 3.5, "oi": 100}, at=time.time() - 300, fed=True)
    book._last_feed_at = time.time() - 60
    got = book.quotes(["NFO:NIFTY01DEC2625900CE"])["NFO:NIFTY01DEC2625900CE"]
    assert got["source"] == "rest" and len(rest) == 1


def test_feed_only_reads_never_ask_the_broker(book, rest):
    assert book.quotes(["NFO:NIFTY01DEC2626500CE"], rest=False) == {}
    assert rest == []


# --- review claims, as tests (1-Dec-2026) -------------------------------------


class _Master:
    """The symbol table: its rows, and something to do between a read and its answer."""

    def __init__(self, *symbols):
        self.symbols = list(symbols)
        self.after_read = lambda: None

    def query(self, *columns):
        return self

    filter = query

    def all(self):
        rows = [(s, float(s[len("NIFTY01DEC26") : -2]), 65) for s in self.symbols]
        self.after_read()
        return rows

    def remove(self):
        pass


@pytest.fixture
def master(monkeypatch):
    master = _Master("NIFTY01DEC2626000CE")
    monkeypatch.setattr("database.symbol.db_session", master)
    monkeypatch.setattr(lob, "_book", lob.LiveOptionBook())
    return master


def test_new_strikes_are_seen_as_soon_as_a_new_contract_list_is_loaded(master, monkeypatch):
    from database import master_contract_cache_hook as hook

    monkeypatch.setattr("database.token_db_enhanced.load_cache_for_broker", lambda broker: True)
    monkeypatch.setattr(
        "database.token_db_enhanced.get_cache_stats",
        lambda: {"total_symbols": 2, "stats": {"memory_usage_mb": "0"}},
    )
    monkeypatch.setattr("utils.gc_freeze.freeze_long_lived", lambda why: None)
    monkeypatch.setattr(hook.socketio, "emit", lambda *a, **k: None)
    book = lob.get_book()
    assert set(book.contracts("NIFTY", "NFO", "01DEC26")) == {"NIFTY01DEC2626000CE"}
    master.symbols.append("NIFTY01DEC2626050CE")
    assert hook.load_symbols_to_cache("upstox") is True
    assert set(book.contracts("NIFTY", "NFO", "01DEC26")) == {
        "NIFTY01DEC2626000CE",
        "NIFTY01DEC2626050CE",
    }


def test_strikes_read_while_the_new_list_arrives_are_not_kept(master):
    def new_list():
        master.symbols.append("NIFTY01DEC2626050CE")
        lob.forget_contracts()

    master.after_read = new_list
    book = lob.get_book()
    book.contracts("NIFTY", "NFO", "01DEC26")
    master.after_read = lambda: None
    assert len(book.contracts("NIFTY", "NFO", "01DEC26")) == 2


def test_contracts_are_exactly_the_underlying_and_expiry_asked():
    rows = [
        ("NIFTY01DEC2625900CE", 25900.0, 65),
        ("NIFTY01DEC2625900PE", 25900.0, 65),
        ("NIFTYNXT5001DEC2670000CE", 70000.0, 25),  # a longer name: refused
        ("NIFTY01DEC26FUT", 0.0, 65),  # the future: not an option
    ]
    out = lob.parse_contracts(rows, "NIFTY01DEC26")
    assert set(out) == {"NIFTY01DEC2625900CE", "NIFTY01DEC2625900PE"}
    # FINNIFTY never starts with "NIFTY01DEC26", whatever the SQL returned.
    assert lob.parse_contracts([("FINNIFTY01DEC2628700CE", 28700.0, 60)], "NIFTY01DEC26") == {}


def test_mcx_decimal_strikes_are_read():
    out = lob.parse_contracts([("NATURALGAS23DEC26317.5CE", 317.5, 1250)], "NATURALGAS23DEC26")
    assert out == {"NATURALGAS23DEC26317.5CE": (317.5, "CE", 1250)}


def test_the_recorder_ignores_a_feed_copy_from_another_minute(monkeypatch):
    from datetime import datetime

    import services.oi_flow_recorder_service as rec

    b = lob.LiveOptionBook()
    b._minute["NIFTY"] = (
        datetime(2026, 12, 1, 10, 55),
        [{"symbol": "S", "ltp": 9.0, "oi": 99, "volume": 1}],
        25900.0,
    )
    monkeypatch.setenv("OI_BOOK_ENABLED", "true")
    monkeypatch.setattr(lob, "get_book", lambda: b)
    chain = {
        "underlying_ltp": 25888.0,
        "chain": [{"strike": 1.0, "ce": {"symbol": "S", "ltp": 5.0, "oi": 50}}],
    }
    # Late: the recorder's minute is 10:56, the copy is 10:55. Nothing taken.
    assert rec._overlay_feed(chain, "NIFTY", datetime(2026, 12, 1, 10, 56)) == 0
    assert chain["chain"][0]["ce"]["oi"] == 50 and chain["underlying_ltp"] == 25888.0
    # The right minute: the feed's values and the index from the same instant.
    assert rec._overlay_feed(chain, "NIFTY", datetime(2026, 12, 1, 10, 55)) == 1
    leg = chain["chain"][0]["ce"]
    assert (leg["ltp"], leg["oi"], leg["_source"]) == (9.0, 99, "feed")
    assert chain["underlying_ltp"] == 25900.0


def test_mcx_smart_oi_never_takes_nse_s_file():
    from datetime import date

    import services.smart_oi_service as soi

    samples = [
        {"exchange": "MCX", "symbol": "CRUDEOIL16DEC267800CE", "strike": 7800.0, "side": "CE"}
    ]
    assert soi._official_close(date(2026, 12, 1), samples) is None


# --- a contract that has not traded, and a request that failed ----------------


@pytest.fixture
def chain_book(book, monkeypatch):
    """A book of three strikes the feed does not hold, NIFTY at 25,916."""
    legs = {
        f"NIFTY02FEB27{k}{s}": (float(k), s, 65)
        for k in (25850, 25900, 25950)
        for s in ("CE", "PE")
    }
    monkeypatch.setattr(book, "contracts", lambda u, ex, e: legs)
    monkeypatch.setattr("services.oi_flow_recorder_service.options_exchange", lambda q: "NFO")
    book.on_tick({"symbol": "NIFTY", "exchange": "NSE_INDEX", "data": {"ltp": 25916.0}})
    return book


def test_a_chain_says_when_each_contract_last_traded(chain_book, monkeypatch):
    def multiquotes(symbols, api_key=None, **_):
        data = {"ltp": 567.0, "oi": 1430, "volume": 0, "last_trade_time": 1798709443000}
        return True, {"results": [{**s, "data": data} for s in symbols]}, 200

    monkeypatch.setattr("services.quotes_service.get_multiquotes", multiquotes)
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    ok, chain, _ = chain_book.option_chain("NIFTY", "NSE_INDEX", "02FEB27", 1, caller="t")
    assert ok
    times = {leg["last_trade_time"] for row in chain["chain"] for leg in (row["ce"], row["pe"])}
    assert times == {1798709443000}


@pytest.mark.parametrize(
    ("row", "earlier"),
    [
        ({"ltt": 1_798_741_799_999}, True),
        ({"ltt": 1_798_741_800_000}, False),
        ({"last_trade_time": 1_798_709_443_000}, True),
        ({"last_trade_time": 1_798_709_443}, True),  # in seconds, as some brokers send it
        ({"ltt": 1_483_200_000}, False),  # seconds since 1980: this morning, not 2017
        ({"ltt": None}, False),
        ({}, False),
    ],
)
def test_only_a_known_earlier_trade_makes_a_contract_untraded(row, earlier):
    start_of_1_jan_2027 = 1_798_741_800_000
    assert lob.earlier_session(row, start_of_1_jan_2027) is earlier


def test_a_failed_request_is_not_a_chain_with_strikes_missing(chain_book, monkeypatch, caplog):
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    monkeypatch.setattr(
        "services.quotes_service.get_multiquotes",
        lambda symbols, api_key=None, **_: (False, {"message": "Too many requests"}, 500),
    )
    ok, answer, status = chain_book.option_chain("NIFTY", "NSE_INDEX", "02FEB27", 1, caller="t")
    assert (ok, status) == (False, 502)
    assert answer["status"] == "error"
    assert "Too many requests" in caplog.text


def test_a_contract_the_broker_does_not_know_is_left_out_of_the_chain(chain_book, monkeypatch):
    def multiquotes(symbols, api_key=None, **_):
        data = {"ltp": 5.0, "oi": 65, "volume": 1}
        known = [s for s in symbols if not s["symbol"].endswith("25950PE")]
        return True, {"results": [{**s, "data": data} for s in known]}, 200

    monkeypatch.setattr("services.quotes_service.get_multiquotes", multiquotes)
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    ok, chain, _ = chain_book.option_chain("NIFTY", "NSE_INDEX", "02FEB27", 1, caller="t")
    assert ok
    assert [sorted(r) for r in chain["chain"]] == [
        ["ce", "pe", "strike"],
        ["ce", "pe", "strike"],
        ["ce", "strike"],
    ]


def test_contracts_the_feed_refused_are_sent_again_until_taken(book, monkeypatch):
    """Started before the broker login, every subscription is refused."""
    recorder = "services.oi_flow_recorder_service"
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    monkeypatch.setattr(f"{recorder}.configured_underlyings", lambda: [("NIFTY", "NSE_INDEX")])
    monkeypatch.setattr(f"{recorder}.nearest_expiry", lambda *_: "01DEC26")
    monkeypatch.setattr("services.option_symbol_service.near_month_futures", lambda *_, **__: [])
    monkeypatch.setattr(book, "contracts", lambda *_: {"NIFTY01DEC2625900CE": (25900.0, "CE", 65)})
    book._wanted = frozenset()
    book._ticks = {"NSE_INDEX:NIFTY": {"ltp": 25900.0}}
    answers = [{"status": "error", "message": "no broker login"}]
    sent = []

    class Feed:
        def subscribe(self, symbols, mode):
            sent.append(sorted(s["symbol"] for s in symbols))
            return answers.pop(0) if answers else {"status": "success"}

    monkeypatch.setattr(book, "_client", Feed)
    for _ in range(3):
        book._refresh()
    everything = ["NIFTY", "NIFTY01DEC2625900CE"]
    assert sent == [everything, everything]
    book._on_auth({"status": "success"})
    assert sent[2:] == [everything]


def test_a_minute_without_an_expiry_keeps_the_window(book, monkeypatch):
    recorder = "services.oi_flow_recorder_service"
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    monkeypatch.setattr(f"{recorder}.configured_underlyings", lambda: [("NIFTY", "NSE_INDEX")])
    monkeypatch.setattr(f"{recorder}.nearest_expiry", lambda *_: None)
    for meta in book._info.values():
        meta["underlying"] = "NIFTY"
    held, book._taken = book._wanted, book._wanted
    dropped = []
    monkeypatch.setattr(book, "_unsubscribe", dropped.extend)
    book._refresh()
    assert book._wanted == held
    assert dropped == []


def test_a_first_minute_without_a_price_still_asks_for_the_index(book, rest, monkeypatch):
    """The price the window needs comes from the feed this asks for."""
    recorder = "services.oi_flow_recorder_service"
    monkeypatch.setattr(f"{recorder}.configured_underlyings", lambda: [("NIFTY", "NSE_INDEX")])
    monkeypatch.setattr(f"{recorder}.nearest_expiry", lambda *_: "01DEC26")
    monkeypatch.setattr("services.option_symbol_service.near_month_futures", lambda *_, **__: [])
    monkeypatch.setattr(book, "contracts", lambda *_: {})
    monkeypatch.setattr(book, "quotes", lambda *_, **__: lob.Quotes())
    book._wanted, book._info = frozenset(), {}
    sent = []
    monkeypatch.setattr(book, "_subscribe", sent.extend)
    book._refresh()
    assert sent == ["NSE_INDEX:NIFTY"]
