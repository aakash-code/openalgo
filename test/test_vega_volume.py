"""An index's volume from its nearest future, for the Vega Difference indicator: no broker."""

from datetime import date, datetime

import pandas as pd
import pytest

from services import (
    broker_allowance,
    strict_history,
    vega_analysis_service,
    vega_basis,
    vega_volume,
)

TODAY = datetime.now(vega_volume.IST).date()
FUTURE = {"symbol": "NIFTY29DEC26FUT", "expiry_date": date(2026, 12, 29)}


@pytest.fixture(autouse=True)
def one_future(monkeypatch):
    vega_volume._TODAY.clear()
    monkeypatch.setattr(broker_allowance, "spare", lambda keep, api="standard": True)
    monkeypatch.setattr(vega_volume, "was_nearest", lambda expires, day, weekday: True)
    monkeypatch.setattr(vega_basis, "upcoming_futures", lambda base, exchange, day: [FUTURE])


@pytest.fixture
def asked(monkeypatch):
    calls = []

    def one_day(symbol, exchange, day):
        calls.append((symbol, exchange, day))
        rows = [{"timestamp": 60, "volume": 75}, {"timestamp": 120, "volume": None}]
        return True, {"data": rows}, 200

    monkeypatch.setattr(strict_history, "one_day", one_day)
    return calls


def test_todays_volume_is_asked_for_once_a_minute_for_all_charts(asked):
    first = vega_volume.minute_volume("NIFTY", "NFO", TODAY.isoformat(), "key")
    second = vega_volume.minute_volume("nifty", "nfo", TODAY.isoformat(), "key")
    assert first == second
    assert first[1]["data"] == {"symbol": "NIFTY29DEC26FUT", "time": [60, 120], "volume": [75, 0]}
    assert asked == [("NIFTY29DEC26FUT", "NFO", TODAY)]


def test_a_refusal_is_said_and_not_kept(monkeypatch, asked):
    working = strict_history.one_day
    monkeypatch.setattr(strict_history, "one_day", lambda *a: (False, {"message": "limit"}, 503))
    ok, body, status = vega_volume.minute_volume("NIFTY", "NFO", TODAY.isoformat(), "key")
    assert (ok, body["message"], status) == (False, vega_volume.NOT_NOW, 503)
    monkeypatch.setattr(strict_history, "one_day", working)
    assert vega_volume.minute_volume("NIFTY", "NFO", TODAY.isoformat(), "key")[0]


def test_nothing_is_asked_while_the_allowance_is_low(monkeypatch, asked):
    monkeypatch.setattr(broker_allowance, "spare", lambda keep, api="standard": False)
    assert vega_volume.minute_volume("NIFTY", "NFO", TODAY.isoformat(), "key")[2] == 503
    assert asked == []


def test_a_finished_day_comes_from_the_kept_prices(monkeypatch, asked):
    index = pd.DatetimeIndex(["2026-12-22 09:15", "2026-12-22 09:16"], tz="Asia/Kolkata")
    frame = pd.DataFrame({"close": [1.0, 2.0], "volume": [150, 75]}, index=index)
    monkeypatch.setattr(vega_analysis_service, "_history_df", lambda *a: frame)
    ok, body, _ = vega_volume.minute_volume("NIFTY", "NFO", "2026-12-22", "key")
    assert ok
    assert body["data"]["volume"] == [150, 75]
    assert body["data"]["time"] == [1797911100, 1797911160]
    assert asked == []


@pytest.mark.parametrize(
    ("exchange", "day"), [("MCX", "2026-12-22"), ("NFO", "22-12-2026"), ("NFO", "2099-01-01")]
)
def test_a_wrong_request_is_refused(asked, exchange, day):
    assert vega_volume.minute_volume("NIFTY", exchange, day, "key")[2] == 400
    assert asked == []


@pytest.mark.parametrize(
    ("day", "nearest"),
    [("2026-12-29", True), ("2026-11-25", True), ("2026-11-24", False), ("2026-12-30", False)],
)
def test_a_future_is_the_nearest_from_the_day_after_the_last_expiry(monkeypatch, day, nearest):
    monkeypatch.undo()
    assert vega_volume.was_nearest(date(2026, 12, 29), date.fromisoformat(day), 1) is nearest


@pytest.mark.parametrize(
    ("day", "symbol"),
    [("2026-12-29", None), ("2026-12-30", "NIFTY25JAN27FUT"), ("2027-01-25", "NIFTY25JAN27FUT")],
)
def test_a_holiday_expiry_does_not_take_the_expiry_day_before_it(monkeypatch, day, symbol):
    """26-Jan-2027 is a holiday: that month's future expires on Monday, the others on Tuesday."""
    monkeypatch.undo()
    expiries = [date(2027, 1, 25), date(2027, 2, 23), date(2027, 3, 30)]
    listed = [{"symbol": f"NIFTY{e:%d%b%y}FUT".upper(), "expiry_date": e} for e in expiries]
    monkeypatch.setattr(vega_basis, "upcoming_futures", lambda base, exchange, on: listed)
    assert vega_volume.future_on("NIFTY", "NFO", date.fromisoformat(day)) == symbol


def test_the_month_after_a_holiday_expiry_starts_the_day_after_it(monkeypatch):
    monkeypatch.undo()
    assert vega_volume.was_nearest(date(2027, 2, 23), date(2027, 1, 25), 1) is False
    assert vega_volume.was_nearest(date(2027, 2, 23), date(2027, 1, 27), 1) is True


def test_a_day_whose_future_has_expired_is_refused(monkeypatch, asked):
    monkeypatch.setattr(vega_volume, "was_nearest", lambda expires, day, weekday: False)
    assert vega_volume.minute_volume("NIFTY", "NFO", "2026-11-20", "key")[2] == 404
