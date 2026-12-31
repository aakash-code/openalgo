"""The index record's minute read as one list of quotes (services/oi_flow_bulk.py)."""

from datetime import date, datetime

import pytest

from services import broker_allowance
from services import oi_flow_bulk as bulk
from services import oi_flow_recorder_service as rec

NIFTY = bulk.Wanted("NIFTY", "NSE_INDEX", "NFO", "22DEC26")
CRUDE = bulk.Wanted("CRUDEOIL", "MCX", "MCX", "15JAN27")


class Broker:
    """Quotes for the contracts asked for, less the ones it is told to leave out."""

    def __init__(self):
        self.asked = []
        self.silent = set()
        self.refuses = False

    def multiquotes(self, symbols, api_key=None):
        self.asked.append([(s["symbol"], s["exchange"]) for s in symbols])
        if self.refuses:
            return False, {"message": "busy"}, 429
        prices = {"NIFTY": 25280.5, "CRUDEOIL18JAN27FUT": 5310.0}
        results = [
            {
                **s,
                "data": {"ltp": prices.get(s["symbol"], 12.5), "oi": 6500, "volume": 1300},
            }
            for s in symbols
            if s["symbol"] not in self.silent
        ]
        return True, {"results": results}, 200


def listed(underlying, expiry, strikes, lot):
    return {
        f"{underlying}{expiry}{k}{side}": (float(k), side, lot)
        for k in strikes
        for side in ("CE", "PE")
    }


@pytest.fixture
def broker(monkeypatch):
    import services.live_option_book as lob
    import services.option_symbol_service as oss
    import services.quotes_service as qs

    fake = Broker()
    chains = {
        "NIFTY": listed("NIFTY", "22DEC26", (25200, 25250, 25300), 65),
        "CRUDEOIL": listed("CRUDEOIL", "15JAN27", (5300, 5350), 100),
    }

    class Book:
        def contracts(self, underlying, _exchange, _expiry):
            return chains[underlying]

    monkeypatch.setattr(lob, "get_book", Book)
    monkeypatch.setattr(qs, "get_multiquotes", fake.multiquotes)
    monkeypatch.setattr(
        oss, "resolve_underlying_quote", lambda *_a, **_k: ("CRUDEOIL18JAN27FUT", "MCX")
    )
    monkeypatch.setattr(broker_allowance, "room", lambda *_: 1900)
    return fake


def test_two_markets_and_their_prices_are_one_list(broker):
    got = bulk.read_chains([NIFTY, CRUDE], "k")
    assert len(broker.asked) == 1
    assert len(broker.asked[0]) == 2 + 6 + 4
    assert ("NIFTY", "NSE_INDEX") in broker.asked[0]
    assert ("CRUDEOIL18JAN27FUT", "MCX") in broker.asked[0]
    assert got["NIFTY"]["underlying_ltp"] == 25280.5
    assert got["CRUDEOIL"]["underlying_ltp"] == 5310.0
    assert [row["strike"] for row in got["NIFTY"]["chain"]] == [25200.0, 25250.0, 25300.0]
    assert got["NIFTY"]["chain"][0]["pe"] == {
        "symbol": "NIFTY22DEC2625200PE",
        "ltp": 12.5,
        "oi": 6500,
        "volume": 1300,
        "lotsize": 65,
    }


def test_a_market_answered_in_part_is_left_out_and_the_others_kept(broker):
    broker.silent = {"NIFTY22DEC2625200CE", "NIFTY22DEC2625200PE"}  # 4 of 6
    assert set(bulk.read_chains([NIFTY, CRUDE], "k")) == {"CRUDEOIL"}


def test_a_market_without_its_price_is_left_out(broker):
    broker.silent = {"NIFTY"}
    assert set(bulk.read_chains([NIFTY, CRUDE], "k")) == {"CRUDEOIL"}


def test_a_refused_list_gives_no_chain(broker):
    broker.refuses = True
    assert bulk.read_chains([NIFTY, CRUDE], "k") == {}


def test_the_last_of_the_allowance_is_left_to_strategies(broker, monkeypatch):
    monkeypatch.setattr(broker_allowance, "room", lambda *_: broker_allowance.KEEP_FROM_PAGES)
    assert bulk.read_chains([NIFTY], "k") == {}
    assert broker.asked == []


@pytest.fixture
def recorder(broker, monkeypatch):
    stored = []
    monkeypatch.setenv("OI_FLOW_RECORD_FULL_CHAIN", "true")
    monkeypatch.setattr(rec, "_api_key", lambda: "k")
    monkeypatch.setattr(
        rec, "recorded_underlyings", lambda: [("NIFTY", "NSE_INDEX"), ("CRUDEOIL", "MCX")]
    )
    monkeypatch.setattr(rec, "within_session", lambda *_a: True)
    expiries = {"NIFTY": "22DEC26", "CRUDEOIL": "15JAN27"}
    monkeypatch.setattr(rec, "nearest_expiry", lambda u, *_a: expiries[u])
    monkeypatch.setattr(rec, "_feed_minute", lambda *_a: ({}, None))
    monkeypatch.setattr(rec, "_correct_untraded", lambda *_a: None)
    monkeypatch.setattr(rec, "_rebuild_watched", lambda *_a: None)

    def insert(rows):
        stored.extend(rows)
        return len(rows)

    monkeypatch.setattr(rec, "insert_samples", insert)
    return stored


BEAT = datetime(2026, 12, 22, 11, 30, 5, tzinfo=rec.IST)


def test_the_recorder_stores_every_market_from_the_one_list(broker, recorder):
    assert rec.record_once(BEAT) == 10
    assert len(broker.asked) == 1
    row = next(r for r in recorder if r["symbol"] == "CRUDEOIL15JAN275350PE")
    assert (row["exchange"], row["strike"], row["side"], row["oi"], row["spot"]) == (
        "MCX",
        5350.0,
        "PE",
        6500,
        5310.0,
    )
    assert row["trade_date"] == date(2026, 12, 22)
    assert row["sample_time"] == datetime(2026, 12, 22, 11, 30)


def test_a_refused_list_leaves_each_market_to_the_live_feed(broker, recorder, monkeypatch):
    broker.refuses = True
    fed = []

    def from_feed(underlying, *_a):
        fed.append(underlying)
        return 0

    monkeypatch.setattr(rec, "_record_from_feed", from_feed)
    assert rec.record_once(BEAT) == 0
    assert fed == ["NIFTY", "CRUDEOIL"] and recorder == []


# ------------------------------------------------ what the live feed already told

FEED = {
    "NIFTY22DEC2625200CE": {"ltp": 90.0, "oi": 7000, "volume": 40},
    "NIFTY22DEC2625250PE": {"ltp": 31.0, "oi": 8000, "volume": 50},
}


def test_a_contract_the_feed_told_is_not_asked_for_again(broker):
    got = bulk.read_chains([NIFTY], "k", {"NIFTY": (FEED, 25281.0)})
    asked = [symbol for symbol, _ in broker.asked[0]]
    assert len(asked) == 4
    assert not set(asked) & {*FEED, "NIFTY"}
    chain = got["NIFTY"]["chain"]
    assert got["NIFTY"]["underlying_ltp"] == 25281.0
    assert (chain[0]["ce"]["ltp"], chain[0]["ce"]["oi"], chain[0]["ce"]["volume"]) == (
        90.0,
        7000,
        40,
    )
    assert (chain[0]["pe"]["ltp"], chain[0]["pe"]["oi"]) == (12.5, 6500)


@pytest.mark.parametrize("lacks", ["ltp", "oi", "volume"])
def test_a_contract_the_feed_told_in_part_is_asked_for(broker, lacks):
    part = {"NIFTY22DEC2625200CE": {**FEED["NIFTY22DEC2625200CE"], lacks: None}}
    bulk.read_chains([NIFTY], "k", {"NIFTY": (part, 25281.0)})
    assert ("NIFTY22DEC2625200CE", "NFO") in broker.asked[0]


def test_nothing_is_asked_when_the_feed_told_everything(broker):
    whole = {
        s: {"ltp": 5.0, "oi": 65, "volume": 1}
        for s in listed("NIFTY", "22DEC26", (25200, 25250, 25300), 65)
    }
    got = bulk.read_chains([NIFTY], "k", {"NIFTY": (whole, 25281.0)})
    assert broker.asked == []
    assert len(got["NIFTY"]["chain"]) == 3


def test_a_refused_list_with_little_from_the_feed_gives_no_chain(broker):
    broker.refuses = True
    assert bulk.read_chains([NIFTY], "k", {"NIFTY": (FEED, 25281.0)}) == {}


def test_the_record_is_the_same_whether_or_not_the_feed_is_left_out(broker, recorder, monkeypatch):
    monkeypatch.setattr(
        rec, "_feed_minute", lambda u, _t: (FEED, 25281.0) if u == "NIFTY" else ({}, None)
    )
    rec.record_once(BEAT)
    shared = sorted(recorder, key=lambda r: r["symbol"])
    recorder.clear()
    # As before the change: everything asked for, the feed's values laid over it.
    whole = bulk.read_chains
    monkeypatch.setattr(bulk, "read_chains", lambda wanted, key, *_: whole(wanted, key))
    rec.record_once(BEAT)
    before = sorted(recorder, key=lambda r: r["symbol"])
    assert len(before) == 10
    assert shared == before
    # Two contracts and NIFTY's price came from the feed; VIX and NIFTY ride for the market read.
    assert [len(asked) for asked in broker.asked] == [11, 12]


# ------------------------------------------------ the market read's quotes in the same list

MINUTE = datetime(2026, 12, 22, 11, 30)
VIX = ("INDIAVIX", "NSE_INDEX")


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(bulk, "_beside", (None, {}))
    now = {"at": datetime(2026, 12, 22, 11, 30, 7)}
    monkeypatch.setattr(bulk, "_now", lambda: now["at"])
    return now


def test_quotes_asked_beside_the_chains_are_handed_on_for_that_minute_only(broker, clock):
    bulk.read_chains([NIFTY], "k", None, [VIX], MINUTE)
    assert len(broker.asked) == 1 and VIX in broker.asked[0]
    assert bulk.minute_quotes(MINUTE, [VIX]) == {VIX: {"ltp": 12.5, "oi": 6500, "volume": 1300}}
    assert bulk.minute_quotes(datetime(2026, 12, 22, 11, 31), [VIX]) is None


def test_quotes_answered_in_the_next_minute_are_not_handed_on(broker, clock):
    clock["at"] = datetime(2026, 12, 22, 11, 31, 1)
    bulk.read_chains([NIFTY], "k", None, [VIX], MINUTE)
    assert bulk.minute_quotes(MINUTE, [VIX]) is None


def test_quotes_answered_in_part_are_not_handed_on(broker, clock):
    broker.silent = {"INDIAVIX"}
    other = ("NIFTY29DEC26FUT", "NFO")
    bulk.read_chains([NIFTY], "k", None, [VIX, other], MINUTE)
    assert bulk.minute_quotes(MINUTE, [VIX, other]) is None
    assert bulk.minute_quotes(MINUTE, [other]) is not None
