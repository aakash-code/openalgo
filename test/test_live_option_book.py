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
