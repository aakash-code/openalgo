"""Every stock's open interest through the day, and Smart OI read from it: no broker, no network."""

import time
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from broker.upstox.api import open_interest
from broker.upstox.api.open_interest import Reading
from database.stock_oi_lake import lake as day_files
from services import minute_collector as mc
from services import smart_oi_service as soi
from services import stock_oi as so

DAY = date(2026, 12, 21)
OPENS = mc.IST.localize(datetime(2026, 12, 21, 9, 15))
LISTED = pd.DataFrame(
    [
        (name, "29DEC26", strike, side, f"{name}29DEC26{tail}")
        for name in ("PNB", "ABB")
        for strike, side, tail in (
            (0.0, "FUT", "FUT"),
            (100.0, "CE", "100CE"),
            (100.0, "PE", "100PE"),
            (105.0, "CE", "105CE"),
            (105.0, "PE", "105PE"),
        )
    ],
    columns=so._KEYS,
)


def at(minute, second=3):
    return OPENS + timedelta(minutes=minute, seconds=second)


def answer(names, oi, volume=10):
    """Every contract of `names` with the same reading; the future at 104."""
    return {
        s: Reading(104.0 if s.endswith("FUT") else 5.0, volume, oi)
        for s in LISTED["symbol"]
        if s.startswith(tuple(names))
    }


def held(name, day=DAY):
    """The stock's session, which must be there."""
    got = so.session(name, day)
    assert got is not None
    return got


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_OI_DIR", str(tmp_path / "oi"))
    monkeypatch.setattr(so, "_board", None)
    so._watched.clear()
    mc._futures.clear()


@pytest.fixture
def board(monkeypatch):
    made = so.Board(DAY, LISTED, OPENS, OPENS + timedelta(minutes=16))
    monkeypatch.setattr(so, "_board", made)
    return made


def test_every_3_minute_close_is_due_with_the_first_and_the_last():
    assert [m for m in range(17) if so.due(m, 16)] == [0, 2, 5, 8, 11, 14, 16]


@pytest.mark.parametrize(("left", "read"), [(701, [0, 2, 5, 8, 11, 14, 15]), (700, [0, 14, 15])])
def test_a_low_allowance_reads_every_stock_only_at_15_minute_closes(board, monkeypatch, left, read):
    monkeypatch.setattr(so.broker_allowance, "room", lambda *_: left)
    got = []

    def ask(symbols):
        got.append(len(symbols))
        return answer(["PNB", "ABB"], 100)

    rounds = [m for m in range(16) if so.collect(board, ask, 500, lambda m=m: at(m + 1))]
    assert rounds == read
    assert set(got) == {10}


def test_an_open_stock_is_read_every_minute_on_a_low_allowance(board, monkeypatch):
    monkeypatch.setattr(so.broker_allowance, "room", lambda *_: 700)
    so.watch("PNB")
    assert so.collect(board, lambda s: answer(["PNB"], 100), 500, lambda: at(3)) == 5


def test_only_a_stock_somebody_has_open_is_read_in_between(board):
    asked = []

    def ask(symbols):
        asked.append(sorted(symbols))
        return answer(["PNB", "ABB"], 100)

    assert so.collect(board, ask, 500, lambda: at(2)) == 0
    assert asked == []
    so.watch("pnb")
    so.collect(board, ask, 500, lambda: at(2))
    assert asked == [sorted(s for s in LISTED["symbol"] if s.startswith("PNB"))]
    so.collect(board, ask, 4, lambda: at(3))
    assert [len(batch) for batch in asked[1:4]] == [4, 4, 2]


def test_a_refused_request_is_asked_once_more(board):
    tries = []

    def ask(symbols):
        tries.append(len(symbols))
        if len(tries) == 1:
            raise ConnectionError("busy")
        return answer(["PNB", "ABB"], 100)

    assert so.collect(board, ask, 500, lambda: at(1)) == 10
    assert tries == [10, 10]


def test_an_answer_that_came_in_the_next_minute_is_not_kept(board):
    clock = iter([at(1), at(1), at(2)])
    assert so.collect(board, lambda s: answer(["PNB"], 1), 500, lambda: next(clock, at(2))) == 0
    assert so.session("PNB", DAY) is None


def test_a_minute_missing_one_strike_is_not_given_out(board):
    board.record(answer(["PNB"], 100), 0)
    part = answer(["PNB"], 300)
    del part["PNB29DEC26105PE"]
    board.record(part, 2)
    board.record(answer(["PNB"], 500), 4)
    got = held("PNB")
    assert sorted({s["sample_time"] for s in got.samples}) == [
        datetime(2026, 12, 21, 9, 16),
        datetime(2026, 12, 21, 9, 20),
    ]
    assert (got.missed, got.sparse) == (1, True)
    assert {s["spot"] for s in got.samples} == {104.0}
    assert so.session("ABB", DAY) is None


def test_a_strike_the_broker_never_answers_does_not_hide_the_stock(board):
    for minute in (0, 1):
        part = answer(["PNB"], 100)
        del part["PNB29DEC26105PE"]
        board.record(part, minute)
    got = held("PNB", None)
    assert len(got.samples) == 6
    assert (got.missed, got.sparse) == (0, False)


def test_a_restart_takes_the_readings_back_and_a_finished_day_is_read_from_its_file(board):
    board.record(answer(["PNB"], 100, 7), 0)
    board.record(answer(["PNB", "ABB"], 200, 9), 2)
    before = held("PNB")
    board.flush(3)
    again = so.Board(DAY, LISTED, OPENS, OPENS + timedelta(minutes=16))
    again.restore(day_files.load_parts(DAY))
    so._board = again
    assert so.session("PNB", DAY) == before
    day_files.finish_day(DAY)
    so._board = None
    assert so.session("PNB", DAY) == before
    assert so.session("PNB", None) == before
    assert so.session("PNB", date(2026, 12, 18)) is None


# ------------------------------------------------------------------ Smart OI


@pytest.fixture
def smart(monkeypatch, board):
    monkeypatch.setattr("database.oi_flow_db.available_sessions", lambda days=10: [])
    monkeypatch.setattr(soi, "_official_close", lambda day, samples: None)
    return board


def test_smart_oi_of_a_stock_carries_the_reading_before_through_an_unread_minute(smart):
    smart.record(answer(["PNB"], 100, 10), 0)
    smart.record(answer(["PNB"], 150, 40), 2)
    got = soi.smart_oi_payload(soi.SmartOiView("PNB", 0, DAY))
    assert got["call_oi"] == [200, 200, 300]
    assert got["put_oi"] == [200, 200, 300]
    assert got["call_vol"] == [20, 0, 60]
    assert got["epochs"][0] == int(OPENS.timestamp())
    # The future at 104 is nearest 105.
    assert got["atm"] == 105.0
    assert got["all_strikes"] == [100.0, 105.0]
    assert (got["sparse"], got["missed"]) == (True, 0)


@pytest.fixture
def closed_at(monkeypatch):
    """Set what every PNB contract closed the session before with."""

    def set_to(**by_contract):
        close = {(float(k[1:-2]), k[-2:].upper()): oi for k, oi in by_contract.items()}
        monkeypatch.setattr(soi, "_official_close", lambda day, rows: (close, date(2026, 12, 18)))

    return set_to


def test_a_stock_contract_not_traded_yet_holds_its_close(smart, closed_at):
    closed_at(k100ce=90, k100pe=90, k105ce=90, k105pe=90)
    smart.record(answer(["PNB"], 100, volume=0), 0)  # the broker repeats its last figure
    smart.record(answer(["PNB"], 150, volume=40), 1)
    got = soi.smart_oi_payload(soi.SmartOiView("PNB", 0, DAY))
    assert got["call_oi"] == [180, 300]
    assert got["call_chg"] == [0, 120]


def test_a_stock_strike_nobody_holds_does_not_blank_the_stock(smart, closed_at):
    closed_at(k100ce=90, k100pe=90, k105ce=0, k105pe=90)
    reading = answer(["PNB"], 100)
    reading["PNB29DEC26105CE"] = Reading(0.0, 0, 0)
    smart.record(reading, 0)
    got = soi.smart_oi_payload(soi.SmartOiView("PNB", 0, DAY))
    assert got["held"] == [got["contracts"]] == [4]
    assert got["call_chg"] == [10]


def test_a_stock_strike_listed_on_one_side_does_not_blank_the_stock(smart, closed_at):
    # On 31-Dec-2026 DIXON followed 44 contracts on 23 strikes: two sides were never answered.
    closed_at(k100ce=90, k100pe=90, k105ce=90)
    for minute in (0, 1):
        reading = answer(["PNB"], 100)
        del reading["PNB29DEC26105PE"]
        smart.record(reading, minute)
    got = soi.smart_oi_payload(soi.SmartOiView("PNB", 0, DAY))
    assert got["contracts"] == 3
    assert got["held"] == [3, 3]


def test_a_day_nobody_recorded_says_which_day(smart):
    got = soi.smart_oi_payload(soi.SmartOiView("PNB", 0, date(2026, 12, 18)))
    assert got == {"status": "empty", "message": "Nothing recorded for PNB on 18 Dec 2026."}


# ------------------------------------------------------------ the day's round


def test_a_session_is_read_and_kept(monkeypatch):
    clock = {"now": OPENS - timedelta(seconds=58)}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"]

    monkeypatch.setattr(so, "datetime", Clock)
    monkeypatch.setattr("utils.trading_calendar.is_trading_day", lambda day: True)
    monkeypatch.setattr(mc, "broker_module", lambda name: ("token", open_interest))
    monkeypatch.setattr(
        "services.option_greeks_service.session_close", lambda *a: OPENS + timedelta(minutes=5)
    )
    made, asked = [], []

    def contracts(day):
        made.append(day)
        return LISTED

    monkeypatch.setattr(so, "contracts", contracts)

    def readings(token, symbols, exchange):
        asked.append(int((clock["now"] - OPENS).total_seconds() // 60) - 1)
        return answer(["PNB", "ABB"], 100)

    monkeypatch.setattr(open_interest, "latest_readings", readings)
    # The list is made in the minute before the open, and nothing is read then.
    so.read_open_interest()
    assert (made, asked) == ([DAY], [])
    for minute in range(1, 7):
        clock["now"] = at(minute)
        so.read_open_interest()
    assert (made, asked) == ([DAY], [0, 2, 4])
    so.finish_open_interest()
    assert day_files.days_kept() == [DAY]
    assert day_files.unfinished_days(date(2026, 12, 22)) == []


def test_the_contracts_are_the_future_and_every_strike(monkeypatch):
    monkeypatch.setattr(
        mc, "_futures_of_the_expiry", lambda day: {"PNB": ("29DEC26", "PNB29DEC26FUT")}
    )
    monkeypatch.setattr(
        "services.option_symbol_service.get_available_strikes", lambda *a: [100.0, 102.5]
    )
    got = so.contracts(DAY)
    assert list(got["symbol"]) == [
        "PNB29DEC26FUT",
        "PNB29DEC26100CE",
        "PNB29DEC26100PE",
        "PNB29DEC26102.5CE",
        "PNB29DEC26102.5PE",
    ]


def test_the_side_of_a_strike_that_is_not_listed_is_not_followed(monkeypatch):
    listed = {"PNB29DEC26FUT", "PNB29DEC26108CE"}
    monkeypatch.setattr(
        mc, "_futures_of_the_expiry", lambda day: {"PNB": ("29DEC26", "PNB29DEC26FUT")}
    )
    monkeypatch.setattr("services.option_symbol_service.get_available_strikes", lambda *a: [108.0])
    monkeypatch.setattr(
        "database.token_db.get_tokens_bulk",
        lambda pairs: [s if s in listed else None for s, _ in pairs],
    )
    monkeypatch.setattr("database.token_db.get_token", lambda s, e: s if s in listed else None)
    assert list(so.contracts(DAY)["symbol"]) == ["PNB29DEC26FUT", "PNB29DEC26108CE"]
    listed.clear()  # nothing known: the symbol table is incomplete, and all are kept
    assert len(so.contracts(DAY)) == 3


# ------------------------------------------------------------------- Upstox


@pytest.fixture
def upstox(monkeypatch):
    monkeypatch.setattr(
        open_interest, "get_tokens_bulk", lambda pairs: [f"NSE_FO|{s}" for s, _ in pairs]
    )

    def reply(body):
        monkeypatch.setattr(open_interest, "get_api_response", lambda url, token: body)
        return lambda *names: open_interest.latest_readings("t", names, "NFO")

    return reply


def test_a_row_without_open_interest_is_not_a_zero(upstox):
    rows = {
        "x": {"instrument_token": "NSE_FO|A", "last_price": 0.57, "volume": 20, "oi": 0.0},
        "y": {"instrument_token": "NSE_FO|B", "last_price": 1.5, "volume": 20, "oi": None},
    }
    assert upstox({"status": "success", "data": rows})("A", "B") == {"A": Reading(0.57, 20, 0)}


def test_the_volume_of_an_earlier_day_is_not_todays(upstox):
    # Before a contract's first trade of the day Upstox may still send the last day's count:
    # on 1-Jan-2027 the first reading of the stocks held 1.26 crore of it, on 190 contracts.
    now = int(time.time() * 1000)
    rows = {
        name: {
            "instrument_token": f"NSE_FO|{name}",
            "last_price": 5.0,
            "volume": 900,
            "oi": 65.0,
            "last_trade_time": str(traded),
        }
        for name, traded in (("A", now - 48 * 3_600_000), ("B", now + 3_600_000))
    }
    got = upstox({"status": "success", "data": rows})("A", "B")
    assert got == {"A": Reading(5.0, 0, 65), "B": Reading(5.0, 900, 65)}


def test_a_refusal_is_an_error_not_an_empty_answer(upstox):
    with pytest.raises(ConnectionError, match="Too many"):
        upstox({"status": "error", "errors": [{"message": "Too many requests"}]})("A")
    with pytest.raises(ValueError, match="at most 500"):
        upstox({})(*[f"S{i}" for i in range(501)])
