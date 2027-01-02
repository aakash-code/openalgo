"""OI Change: what was added and closed since the close before, by day, expiry and strike."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest
from flask import Flask

import utils.session
from blueprints import writer_flow
from broker.upstox.api.open_interest import Reading
from database import oi_history as store
from services import minute_collector as mc
from services import oi_change as calc
from services import oi_change_days as days
from services import oi_expiries as later

DAY = date(2026, 12, 28)
NEAR, NEXT = "2026-12-29", "2027-01-05"
OPEN = int(datetime(2026, 12, 28, 3, 45).timestamp() - datetime(1970, 1, 1).timestamp())


def row(minute, strike, side, oi, expiry=NEAR):
    return {
        "time": OPEN + minute * 60,
        "expiry": expiry,
        "strike": float(strike),
        "side": side,
        "oi": oi,
    }


READINGS = pd.DataFrame(
    [
        row(0, 100, "CE", 110),
        row(1, 100, "CE", 130),
        row(6, 100, "CE", 90),
        row(0, 100, "PE", 200),
        row(6, 100, "PE", 260),
        row(0, 150, "CE", 50),
        row(1, 150, "CE", 57),
        row(1, 100, "CE", 1000, NEXT),
        row(6, 100, "CE", 1005, NEXT),
    ]
)
BEFORE = {(NEAR, 100.0, "CE"): 100, (NEAR, 100.0, "PE"): 210, (NEXT, 100.0, "CE"): 990}


def ask(**changes):
    return calc.Ask(**{"underlying": "NIFTY", "first": DAY, "last": DAY, **changes})


@pytest.fixture
def kept(tmp_path, monkeypatch):
    monkeypatch.setenv("OI_HISTORY_DIR", str(tmp_path / "history"))
    change = calc.since_close(READINGS, BEFORE)
    store.save_contracts("NIFTY", DAY, calc.contracts(change))
    store.save_totals("NIFTY", calc.totals(change, 100.0))
    return change


def live(**changes):
    return calc.live_day(DAY, calc.since_close(READINGS, BEFORE), 100.0, ask(**changes))


# ---- the arithmetic


def test_a_day_is_measured_from_the_close_before():
    got = live()
    assert got["expiries"] == [NEAR]
    # 100CE: 110, 130, 90 from 100. 150CE has no close before, so it counts from its first reading.
    assert got["call"] == [10, 37, -3]
    assert got["put"] == [-10, -10, 50]


def test_a_new_contract_counts_whole_when_the_exchange_file_lacks_it():
    change = calc.since_close(READINGS, BEFORE, whole=True)
    got = calc.live_day(DAY, change, 100.0, ask())
    assert got is not None
    assert got["call"] == [60, 87, 47]


def test_a_reading_of_zero_is_not_a_position_closed():
    rows = pd.DataFrame([row(0, 100, "CE", 110), row(1, 100, "CE", 0), row(2, 100, "CE", 120)])
    change = calc.since_close(rows, BEFORE)
    got = calc.live_day(DAY, change, 100.0, ask())
    assert got is not None
    assert got["call"] == [10, 20]


def test_a_contract_has_no_change_before_its_first_trade():
    # The broker repeats its last figure until then, which can miss the exchange's close: on
    # 31-Dec-2026 50 NIFTY contracts that never traded were kept with a change, 7,995 closed.
    rows = [
        row(0, 100, "CE", 985, NEXT),
        row(1, 100, "CE", 985, NEXT),
        row(2, 100, "CE", 1040, NEXT),
    ]
    quiet = pd.DataFrame(rows).assign(volume=[0, 0, 50])
    for whole in (False, True):
        change = calc.since_close(quiet, BEFORE, whole)
        assert list(change[(NEXT, 100.0, "CE")]) == [0, 0, 50]
    new = calc.since_close(quiet, {}, whole=True)
    assert list(new[(NEXT, 100.0, "CE")]) == [0, 0, 1040]


def test_expiries_chosen_are_added_up():
    got = live(ranks=(1, 2))
    assert got["expiries"] == [NEAR, NEXT]
    assert got["call"] == [10, 47, 12]


def test_an_expiry_that_is_not_there_is_left_out():
    assert live(ranks=(1, 6))["expiries"] == [NEAR]
    assert live(ranks=(6,)) is None


def test_an_expired_expiry_is_not_the_nearest():
    assert calc.ranked(["2026-12-22", NEXT, NEAR], DAY) == [NEAR, NEXT]
    assert calc.ranked([NEAR], date(2026, 12, 29)) == [NEAR]


def test_longer_candles_hold_their_last_minute():
    got = live(minutes=5)
    assert [t - OPEN for t in got["time"]] == [0, 300]
    assert got["call"] == [37, -3]


@pytest.mark.parametrize(
    ("window", "expected"),
    [(0, [10, 20, 30, 40, 50]), (1, [20, 30, 40]), (9, [10, 20, 30, 40, 50])],
)
def test_a_window_is_the_strikes_either_side_of_the_price(window, expected):
    assert calc.strikes_within([50, 40, 30, 20, 10], 31, window) == expected
    assert calc.strikes_within([], 31, window) == []


@pytest.mark.parametrize(
    ("clock", "candle"), [((9, 15, 2), 0), ((9, 16, 2), 0), ((9, 17, 2), 60), ((15, 30, 5), 22440)]
)
def test_a_reading_belongs_to_the_candle_it_closes(clock, candle):
    assert calc.label(datetime(2026, 12, 28, *clock[:2])) - OPEN == candle


# ---- the days kept


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"ranks": (1, 2)},
        {"ranks": (2,), "minutes": 5},
        {"window": 5},
        {"calls": (150.0,)},
        {"calls": (100.0,), "puts": (100.0,), "ranks": (1, 2)},
    ],
)
def test_a_kept_day_answers_as_the_live_day_did(kept, changes):
    assert calc.past(ask(**changes)) == [live(**changes)]


def test_strikes_chosen_replace_the_window(kept):
    (got,) = calc.past(ask(calls=(150.0,), window=5))
    assert got["call"][-1] == 7
    assert set(got["put"]) == {0}


def test_only_the_days_asked_for_are_answered(kept):
    assert calc.past(ask(first=DAY + timedelta(days=1), last=DAY + timedelta(days=3))) == []
    assert calc.past(ask(underlying="SENSEX")) == []


def test_a_day_saved_twice_is_held_once(kept):
    store.save_totals("NIFTY", calc.totals(kept, 100.0))
    assert calc.past(ask()) == [live()]
    assert store.days_kept("NIFTY") == {DAY}


# ---- today and the evening


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    """The recorder holds DAY, and nothing else; no exchange file is in hand."""
    monkeypatch.setenv("OI_HISTORY_DIR", str(tmp_path / "history"))
    monkeypatch.setitem(later.LAKES, "NIFTY", mc_lake(tmp_path / "later"))
    monkeypatch.setattr(later, "_boards", {})
    days._running.clear()
    from database import oi_flow_db

    start = datetime(2026, 12, 28, 9, 16)
    rows = READINGS[READINGS["expiry"] == NEAR].assign(
        symbol=lambda f: "S" + f["strike"].astype(int).astype(str) + f["side"], spot=100.0
    )
    rows["sample_time"] = [start + timedelta(seconds=int(t) - OPEN) for t in rows["time"]]
    monkeypatch.setattr(oi_flow_db, "expiry_for_day", lambda _n, d: "29DEC26" if d == DAY else None)
    monkeypatch.setattr(
        oi_flow_db, "load_open_interest", lambda *_a: rows.drop(columns=["time", "expiry"])
    )
    monkeypatch.setattr(
        oi_flow_db,
        "last_readings_before",
        lambda *_a: {"S100CE": (100, 1.0, 1, 1), "S100PE": (210, 1.0, 1, 1)},
    )
    monkeypatch.setattr("services.smart_oi_service.official_close_book", lambda *_a: None)


def mc_lake(folder):
    from database.minute_lake import MinuteLake

    return MinuteLake("OI_EXPIRIES_TEST_DIR_UNSET", str(folder), later._COLUMNS)


def test_the_running_day_follows_the_kept_ones(recorded):
    got = days.answer(ask(first=DAY - timedelta(days=30)), DAY)
    assert [d["date"] for d in got["days"]] == ["2026-12-28"]
    assert got["days"][0]["call"] == [10, 37, -3]


def test_a_minute_is_worked_out_once_and_again_when_the_next_is_read(recorded, monkeypatch):
    made = []
    real = days.work_out

    def noted(name, day, nearest_only=False):
        made.append(nearest_only)
        return real(name, day, nearest_only)

    monkeypatch.setattr(days, "work_out", noted)
    monkeypatch.setattr(later, "_last_read", {"NIFTY": 5})
    days.answer(ask(), DAY)
    days.answer(ask(minutes=5), DAY)
    assert made == [True]
    days.answer(ask(ranks=(1, 2)), DAY)
    days.answer(ask(ranks=(2, 3)), DAY)
    assert made == [True, False]
    later._last_read["NIFTY"] = 6
    days.answer(ask(ranks=(1, 2)), DAY)
    assert made == [True, False, False]


def test_a_later_expiry_joins_the_running_day_only_when_asked_for(recorded, monkeypatch):
    rows = READINGS[READINGS["expiry"] == NEXT].assign(symbol="N100CE")
    monkeypatch.setattr(later, "readings", lambda _n, d: rows if d == DAY else rows[:0])
    assert days.answer(ask(), DAY)["days"][0]["expiries"] == [NEAR]
    got = days.answer(ask(ranks=(1, 2)), DAY)["days"][0]
    assert got["expiries"] == [NEAR, NEXT]
    assert got["call"] == [10, 37, 2]


def test_a_later_expiry_not_traded_yet_adds_nothing(recorded, monkeypatch):
    def readings(_name, day):
        rows = READINGS[READINGS["expiry"] == NEXT].assign(symbol="N100CE", volume=0)
        return rows if day == DAY else rows.assign(oi=990)

    monkeypatch.setattr(later, "readings", readings)
    got = days.answer(ask(ranks=(1, 2)), DAY)["days"][0]
    assert got["expiries"] == [NEAR, NEXT]
    assert got["call"] == [10, 37, -3]


def test_the_evening_keeps_a_finished_day_once(recorded, monkeypatch):
    monkeypatch.setattr(days.fno_calendar, "live_session", lambda _now: DAY)
    days.keep_finished_days()
    assert store.days_kept("NIFTY") == {DAY}
    assert calc.past(ask())[0]["call"] == [10, 37, -3]
    asked = []
    real = days.work_out

    def noted(name, day):
        asked.append((name, day))
        return real(name, day)

    monkeypatch.setattr(days, "work_out", noted)
    days.keep_finished_days()
    assert asked
    assert ("NIFTY", DAY) not in asked


# ---- the later expiries


LISTED = pd.DataFrame(
    [("NIFTY", NEXT, 100.0, "CE", "A"), ("NIFTY", NEXT, 100.0, "PE", "B")],
    columns=later._COLUMNS[:5],
)
OPENS = mc.IST.localize(datetime(2026, 12, 28, 9, 15))


def board(folder):
    return later.Board(DAY, LISTED, OPENS, OPENS + timedelta(minutes=390), mc_lake(folder))


def clock(minute, second=8):
    return lambda: OPENS + timedelta(minutes=minute, seconds=second)


def everything(symbols):
    return {s: Reading(5.0, 10, 1000) for s in symbols}


def test_a_minute_is_read_once_it_has_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(later.broker_allowance, "spare", lambda _keep: True)
    b = board(tmp_path)
    assert later.collect(b, everything, 500, clock(0)) == 0
    assert later.collect(b, everything, 500, clock(1)) == 2
    assert set(b.frame()["minute"]) == {pd.Timestamp("2026-12-28 09:15")}


def test_a_low_allowance_leaves_the_minute_out(tmp_path, monkeypatch):
    monkeypatch.setattr(later.broker_allowance, "spare", lambda _keep: False)

    def never(_symbols):
        pytest.fail("the broker must not be asked")

    assert later.collect(board(tmp_path), never, 500, clock(1)) == 0


def test_an_answer_after_the_minute_is_not_kept_as_it(tmp_path, monkeypatch):
    monkeypatch.setattr(later.broker_allowance, "spare", lambda _keep: True)
    now = [clock(1)()]

    def slow(symbols):
        now[0] = clock(2)()
        return everything(symbols)

    b = board(tmp_path)
    assert later.collect(b, slow, 500, lambda: now[0]) == 0
    assert b.frame().empty


def test_a_failed_request_does_not_stop_the_others(tmp_path, monkeypatch):
    monkeypatch.setattr(later.broker_allowance, "spare", lambda _keep: True)

    def half(symbols):
        if symbols == ["A"]:
            raise RuntimeError("no answer")
        return everything(symbols)

    assert later.collect(board(tmp_path), half, 1, clock(1)) == 1


def test_the_minute_job_reads_keeps_and_reports_the_later_expiries(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, _tz=None):
            return clock(5)()

    class Broker:
        MAX_CONTRACTS = 500
        asked: list = []

        @classmethod
        def latest_readings(cls, _token, symbols, exchange):
            cls.asked.append((exchange, list(symbols)))
            return everything(symbols)

    class Book:
        def contracts(self, name, _exchange, expiry):
            return {
                f"{name}{expiry}100CE": (100.0, "CE", 75),
                f"{name}{expiry}100PE": (100.0, "PE", 75),
            }

    expiries = [date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12)]
    monkeypatch.setattr(later, "datetime", Clock)
    monkeypatch.setattr(later, "_boards", {})
    monkeypatch.setattr(later, "_last_read", {})
    monkeypatch.setattr(later.minutes, "broker_module", lambda _name: ("t", Broker))
    monkeypatch.setattr(later.broker_allowance, "spare", lambda _keep: True)
    monkeypatch.setattr(later.fno_calendar, "expiries", lambda *_a: expiries)
    monkeypatch.setattr("services.live_option_book.get_book", Book)
    monkeypatch.setattr(
        "services.option_greeks_service.session_close",
        lambda *_a: OPENS + timedelta(minutes=390),
    )
    for name in later.UNDERLYINGS:
        monkeypatch.setitem(later.LAKES, name, mc_lake(tmp_path / name))
    later.read_later_expiries()
    # The nearest expiry is the recorder's, so it is not asked for again.
    assert Broker.asked == [
        ("NFO", [f"NIFTY{e}100{s}" for e in ("05JAN27", "12JAN27") for s in ("CE", "PE")]),
        ("BFO", [f"SENSEX{e}100{s}" for e in ("05JAN27", "12JAN27") for s in ("CE", "PE")]),
    ]
    assert later.minutes_read("NIFTY") == 5
    got = later.readings("NIFTY", DAY)
    assert set(got["time"]) == {OPEN + 4 * 60}
    assert set(got["expiry"]) == {NEXT, "2027-01-12"}


def test_readings_come_back_from_disk_with_utc_times(tmp_path, monkeypatch):
    kept_in = mc_lake(tmp_path)
    monkeypatch.setitem(later.LAKES, "NIFTY", kept_in)
    monkeypatch.setattr(later, "_boards", {})
    b = later.Board(DAY, LISTED, OPENS, OPENS + timedelta(minutes=390), kept_in)
    b.record(everything(["A", "B"]), 0)
    b.flush(1)
    got = later.readings("NIFTY", DAY)
    assert set(got["time"]) == {OPEN}
    assert set(got["expiry"]) == {NEXT}
    assert set(got["volume"]) == {10}
    assert later.readings("BANKNIFTY", DAY).empty


def test_the_later_expiries_days_past_the_limit_are_dropped(tmp_path, monkeypatch):
    """The other lakes of the collector dropped theirs; this one grew for good."""
    for name in later.UNDERLYINGS:
        monkeypatch.setitem(later.LAKES, name, mc_lake(tmp_path / name))
        for day in ("2026-12-23", "2026-12-24", "2026-12-25"):
            folder = tmp_path / name / f"date={day}"
            folder.mkdir(parents=True)
            (folder / "day.parquet").write_bytes(b"")
    monkeypatch.setattr(later, "_boards", {})
    monkeypatch.setenv("MINUTE_CANDLES_KEEP_DAYS", "2")
    kept_before = {n: later.LAKES[n].days_kept() for n in later.UNDERLYINGS}
    assert all(len(d) == 3 for d in kept_before.values())
    later.finish_later_expiries()
    for name in later.UNDERLYINGS:
        assert later.LAKES[name].days_kept() == [date(2026, 12, 24), date(2026, 12, 25)]


# ---- the address


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(utils.session, "is_session_valid", lambda: True)
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(writer_flow.writer_flow_bp)
    with app.test_client() as c:
        with c.session_transaction() as s:
            s["user"] = "u"
        yield c


GOOD = {"underlying": "nifty", "from": "2026-12-01", "to": "2026-12-28", "expiries": "1,2"}


def test_the_address_answers_what_was_asked(client, monkeypatch):
    seen = []

    def answer(asked, _today):
        seen.append(asked)
        return {"days": []}

    monkeypatch.setattr(days, "answer", answer)
    got = client.get("/writerflow/api/oichange", query_string={**GOOD, "calls": "25000,25100"})
    assert got.status_code == 200
    assert seen[0].underlying == "NIFTY"
    assert (seen[0].ranks, seen[0].calls, seen[0].window) == ((1, 2), (25000, 25100), 0)


@pytest.mark.parametrize(
    "wrong",
    [
        {"underlying": "../x"},
        {"from": "yesterday"},
        {"from": "2026-12-29"},
        {"from": "2020-01-01"},
        {"expiries": "0"},
        {"expiries": "7"},
        {"expiries": ""},
        {"strikes": "7"},
        {"minutes": "0"},
        {"calls": "abc"},
        {"calls": "25000", "from": "2026-10-01"},
    ],
)
def test_a_wrong_request_is_refused_with_a_sentence(client, monkeypatch, wrong):
    monkeypatch.setattr(days, "answer", lambda *_a: pytest.fail("it must not be read"))
    got = client.get("/writerflow/api/oichange", query_string={**GOOD, **wrong})
    assert got.status_code == 400
    assert got.get_json()["message"].startswith("Choose")
