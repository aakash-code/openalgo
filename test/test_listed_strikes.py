"""Strikes listed on a past day (services/listed_strikes) and the combined read of kept candles."""

from __future__ import annotations

import threading
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from database import historify_db as hdb
from services import listed_strikes, nse_oi_bhavcopy
from services import options_store_service as store
from services import vega_analysis_service as vega

DAY, TODAY, EXPIRY = date(2026, 12, 15), date(2026, 12, 23), date(2026, 12, 29)
HEADER = "TckrSymb,XpryDt,StrkPric,OptnTp,TtlTradgVol\n"
FILE = (
    HEADER + "CIPLA,2026-12-29,1640.00,CE,0\nCIPLA,2026-12-29,1660.00,PE,4\n"
    "CIPLA,2027-01-25,1650.00,CE,0\nCIPLA,2026-12-29,,XX,0\nPNB,2026-12-29,142.50,CE,9\n"
).encode()


@pytest.fixture
def exchange_file(monkeypatch):
    """The exchange's file; `answer` is its bytes, None for no file, or an exception."""
    listed_strikes._LISTINGS.clear()
    listed_strikes._NO_ANSWER.clear()
    asked: list[tuple[date, str]] = []
    state = {"answer": FILE, "asked": asked}

    def download(day, exchange="NFO"):
        asked.append((day, exchange))
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return state["answer"]

    monkeypatch.setattr(nse_oi_bhavcopy, "_download", download)
    yield state
    listed_strikes._LISTINGS.clear()
    listed_strikes._NO_ANSWER.clear()


def ask(strikes=(1630.0, 1640.0, 1650.0, 1660.0), day=DAY, exchange="NFO", name="CIPLA"):
    return listed_strikes.on_day(strikes, name, exchange, EXPIRY, day, TODAY)


def test_a_strike_listed_later_is_not_used_for_an_earlier_day(exchange_file):
    assert ask() == [1640.0, 1660.0]


def test_a_strike_listed_but_never_traded_stays(exchange_file):
    assert ask(strikes=(1640.0,)) == [1640.0]


def test_today_and_other_exchanges_are_left_alone(exchange_file):
    assert ask(day=TODAY) == [1630.0, 1640.0, 1650.0, 1660.0]
    assert ask(exchange="MCX") == [1630.0, 1640.0, 1650.0, 1660.0]
    assert exchange_file["asked"] == []


@pytest.mark.parametrize("answer", [None, b"<html></html>", nse_oi_bhavcopy._NseUnavailable()])
def test_without_the_file_every_strike_stays_and_it_is_not_asked_for_on_each_chart(
    exchange_file, answer
):
    exchange_file["answer"] = answer
    assert ask() == [1630.0, 1640.0, 1650.0, 1660.0]
    assert ask() == [1630.0, 1640.0, 1650.0, 1660.0]
    assert exchange_file["asked"] == [(DAY, "NFO")]


@pytest.mark.parametrize(
    ("day", "expiry"),
    [(DAY, EXPIRY), (EXPIRY, EXPIRY), (date(2026, 12, 30), date(2027, 1, 25))],
)
def test_the_expiry_of_a_past_day_is_the_nearest_one_listed_then(exchange_file, day, expiry):
    assert listed_strikes.nearest_expiry("cipla", "NFO", day) == expiry


def test_a_name_without_options_that_day_has_no_expiry(exchange_file):
    assert listed_strikes.nearest_expiry("TCS", "NFO", DAY) is None


def test_without_the_file_the_expiry_is_unknown_and_says_so(exchange_file):
    exchange_file["answer"] = None
    for _ in range(2):
        with pytest.raises(listed_strikes.ListUnknown, match="contract list of 15 Dec 2026"):
            listed_strikes.nearest_expiry("CIPLA", "NFO", DAY)
    assert exchange_file["asked"] == [(DAY, "NFO")]


def test_a_name_the_file_does_not_hold_keeps_its_strikes(exchange_file):
    assert ask(name="TCS") == [1630.0, 1640.0, 1650.0, 1660.0]


def test_charts_opened_together_download_the_file_once(exchange_file, monkeypatch):
    start = threading.Barrier(6)
    second = threading.Event()
    quick = nse_oi_bhavcopy._download

    def slow(day, exchange="NFO"):
        raw = quick(day, exchange)
        if len(exchange_file["asked"]) > 1:
            second.set()
        second.wait(0.5)  # room for another chart to ask while this one is reading
        return raw

    monkeypatch.setattr(nse_oi_bhavcopy, "_download", slow)
    answers = []

    def chart():
        start.wait()
        answers.append(ask())

    threads = [threading.Thread(target=chart) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert answers == [[1640.0, 1660.0]] * 6
    assert len(exchange_file["asked"]) == 1


# The combined read -------------------------------------------------------------------------


@pytest.fixture
def kept(tmp_path, monkeypatch):
    monkeypatch.setattr(hdb, "HISTORIFY_DB_PATH", str(tmp_path / "historify.duckdb"))
    hdb.init_database()
    monkeypatch.setenv("OPTIONS_STORE_ENABLED", "true")
    monkeypatch.setenv("CANDLE_LAKE_DIR", str(tmp_path / "lake"))
    monkeypatch.setattr(store, "today_ist", lambda: TODAY)
    store._empty_days.clear()
    vega._PAST_HISTORY.clear()
    yield
    vega._PAST_HISTORY.clear()


def rows(close: float, day: date = DAY):
    at = datetime(day.year, day.month, day.day, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    first = int(at.timestamp())
    return [
        {
            "timestamp": first + 60 * i,
            "open": close,
            "high": close,
            "low": close,
            "close": close + i,
            "volume": 1,
            "oi": 7,
        }
        for i in range(3)
    ]


def closes(frames, symbol) -> list[float]:
    frame = frames[symbol]
    assert frame is not None
    return frame["close"].tolist()


def test_many_contracts_come_from_one_read_and_unknown_ones_are_left_out(kept):
    store.keep_day("A29DEC2610CE", "NFO", DAY, rows(10.0))
    store.keep_day("B29DEC2610CE", "NFO", DAY, rows(20.0))
    store.keep_day("A29DEC2610CE", "NFO", date(2026, 12, 14), rows(99.0, date(2026, 12, 14)))
    store.mark_traded_nothing("C29DEC2610CE", "NFO", DAY)
    got = store.day_frames(
        ["A29DEC2610CE", "B29DEC2610CE", "C29DEC2610CE", "D29DEC2610CE"], "NFO", DAY
    )
    assert set(got) == {"A29DEC2610CE", "B29DEC2610CE", "C29DEC2610CE"}
    assert closes(got, "A29DEC2610CE") == [10.0, 11.0, 12.0]
    assert closes(got, "B29DEC2610CE") == [20.0, 21.0, 22.0]
    assert got["C29DEC2610CE"] is None


def test_the_combined_read_needs_no_table_of_empty_days_and_never_serves_today(kept):
    store._store_rows("A29DEC2610CE", "NFO", rows(10.0), [DAY])
    assert closes(store.day_frames(["A29DEC2610CE"], "NFO", DAY), "A29DEC2610CE") == [
        10.0,
        11.0,
        12.0,
    ]
    store._store_rows("A29DEC2610CE", "NFO", rows(10.0, TODAY), [TODAY])
    assert store.day_frames(["A29DEC2610CE"], "NFO", TODAY) == {}
    assert store.day_frames([], "NFO", DAY) == {}


def test_a_chart_asks_one_by_one_only_for_what_is_not_kept(kept, monkeypatch):
    store.keep_day("A29DEC2610CE", "NFO", DAY, rows(10.0))
    store.mark_traded_nothing("C29DEC2610CE", "NFO", DAY)
    asked = []
    monkeypatch.setattr(vega, "_record_frames", lambda *a: {})
    monkeypatch.setattr(vega, "_history_df", lambda sym, *a: asked.append(sym))
    wanted = [(s, f"{s}29DEC2610CE", "NFO") for s in "ACD"]
    got = vega._history_many(wanted, "1m", str(DAY), str(DAY), "key", True)
    assert asked == ["D29DEC2610CE"]
    assert got["A"]["close"].tolist() == [10.0, 11.0, 12.0]
    assert got["C"] is None and got["D"] is None


def test_the_combined_read_equals_the_reads_one_by_one(kept, monkeypatch):
    for i, name in enumerate("AB"):
        store.keep_day(f"{name}29DEC2610CE", "NFO", DAY, rows(10.0 * (i + 1)))
    monkeypatch.setattr(vega, "_record_frames", lambda *a: {})
    wanted = [(s, f"{s}29DEC2610CE", "NFO") for s in "AB"]
    together = vega._history_many(wanted, "1m", str(DAY), str(DAY), "key", True)
    vega._PAST_HISTORY.clear()
    for key, symbol, exchange in wanted:
        alone = vega._history_df(symbol, exchange, "1m", str(DAY), str(DAY), "key", True)
        assert together[key]["close"].equals(alone["close"])
        assert list(together[key].columns) == list(alone.columns)
