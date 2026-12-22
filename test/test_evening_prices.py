"""The evening save: what the last session's charts need is on disk before midnight."""

from datetime import date, datetime

import pytest

from services import evening_prices as ep
from services import minute_collector as mc

DAY = date(2026, 12, 14)
FUTURE = "PNB29DEC26FUT"


@pytest.fixture
def broker(monkeypatch):
    """The broker's day and what is on disk: {symbol: closes}, None for a refusal."""
    answers = {"PNB": [139.0, 141.0], FUTURE: [140.0, 142.0]}
    disk: dict = {}
    empty: set = set()
    asked: list = []

    def one_day(symbol, exchange, day):
        asked.append(symbol)
        closes = answers.get(symbol, [1.0])
        if closes is None:
            return False, {}, 503
        return True, {"data": [{"close": c} for c in closes]}, 200

    monkeypatch.setattr(ep.strict_history, "one_day", one_day)
    monkeypatch.setattr(mc, "session_candles", lambda *a: (False, None))
    monkeypatch.setattr(ep.broker_allowance, "spare", lambda keep: True)
    monkeypatch.setattr(ep.store, "holds_day", lambda s, e, d: s in disk)
    monkeypatch.setattr(ep.store, "traded_nothing", lambda s, e, d: s in empty)
    monkeypatch.setattr(ep.store, "mark_traded_nothing", lambda s, e, d: empty.add(s))
    monkeypatch.setattr(ep.store, "keep_day", lambda s, e, d, rows: disk.__setitem__(s, rows))
    monkeypatch.setattr(ep.store, "day_rows", lambda s, e, d: disk.get(s, []))
    monkeypatch.setattr(ep.vega_basis, "never_listed", lambda s, e: s == "PNB29DEC26108PE")
    monkeypatch.setattr(
        ep.vega_basis,
        "same_expiry_future",
        lambda name, e, code, d: FUTURE if code == "29DEC26" else None,
    )
    monkeypatch.setattr("services.option_symbol_service.find_near_month_futures", lambda *a: None)
    monkeypatch.setattr(ep.fno_calendar, "quote_exchange", lambda name: "NSE")
    monkeypatch.setattr(
        ep.fno_calendar, "expiries", lambda *a: [date(2026, 12, 29), date(2027, 1, 25)]
    )
    monkeypatch.setattr(ep.fno_calendar, "strikes", lambda *a: [float(k) for k in range(100, 180)])
    return answers, disk, empty, asked


def test_the_strikes_cover_atm_wherever_it_was_that_day():
    listed = [float(k) for k in range(100, 180)]
    calls, puts = ep.strikes_needed(listed, [139.2, 142.0])
    assert (calls[0], calls[-1]) == (133.0, 159.0)
    assert (puts[0], puts[-1]) == (122.0, 148.0)
    assert ep.strikes_needed(listed, []) == ([], [])


def test_a_stocks_price_future_and_strikes_are_kept_once(broker):
    answers, disk, empty, asked = broker
    answers["PNB29DEC26158CE"] = []
    done = ep.save_name("PNB", DAY)
    # The share, its future, 27 calls (133 to 159) and 27 puts (122 to 148).
    assert done == {"kept": 55, "empty": 1}
    assert {"PNB", FUTURE, "PNB29DEC26159CE", "PNB29DEC26122PE"} <= set(disk)
    assert empty == {"PNB29DEC26158CE"}
    asked.clear()
    assert ep.save_name("PNB", DAY) == {"held": 56}
    assert asked == []


def test_a_refused_contract_is_asked_for_by_the_next_run(broker):
    answers, disk, empty, asked = broker
    answers["PNB29DEC26140CE"] = None
    assert ep.save_name("PNB", DAY)["refused"] == 1
    assert "PNB29DEC26140CE" not in disk | dict.fromkeys(empty)
    del answers["PNB29DEC26140CE"]
    asked.clear()
    ep.save_name("PNB", DAY)
    assert asked == ["PNB29DEC26140CE"]


@pytest.mark.parametrize("answer", [None, []])
def test_without_the_shares_own_price_no_strike_is_called_untraded(broker, answer):
    answers, disk, empty, asked = broker
    answers["PNB"] = answer
    assert ep.save_name("PNB", DAY)["refused"] >= 1
    assert asked == ["PNB"]


def test_an_expired_series_is_followed_by_the_next(broker, monkeypatch):
    monkeypatch.setattr(ep.fno_calendar, "expiries", lambda *a: [DAY, date(2026, 12, 29)])
    assert ep._expiries("PNB", DAY) == [DAY, date(2026, 12, 29)]
    monkeypatch.setattr(ep.fno_calendar, "expiries", lambda *a: [date(2026, 12, 29), DAY])
    assert ep._expiries("PNB", DAY) == [date(2026, 12, 29)]
    assert len(ep._expiries("NIFTY", DAY)) == 2


def test_the_save_waits_for_the_allowance_and_gives_up_late(broker, monkeypatch):
    clock = [datetime(2026, 12, 14, 23, 29, tzinfo=ep.IST)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    waited = []

    def pause(seconds):
        waited.append(seconds)
        clock[0] = datetime(2026, 12, 14, 23, 30, tzinfo=ep.IST)

    monkeypatch.setattr(ep, "datetime", Clock)
    monkeypatch.setattr(ep.stream_registry, "wait_stop", pause)
    monkeypatch.setattr(ep.broker_allowance, "spare", lambda keep: False)
    monkeypatch.setattr(ep.fno_calendar, "symbols", lambda: ["PNB", "SBIN"])
    assert ep.save_evening() == {}
    assert waited == [ep.PAUSE_SECONDS]
    assert broker[3] == []


@pytest.mark.parametrize("hour", [12, 16])
def test_nothing_is_saved_before_the_recorders_have_finished(broker, monkeypatch, hour):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 14, hour, 10, tzinfo=ep.IST)

    monkeypatch.setattr(ep, "datetime", Clock)
    monkeypatch.setattr(ep.fno_calendar, "symbols", lambda: ["PNB"])
    assert bool(ep.save_evening()) is (hour == 16)


def test_a_restart_ends_the_save_at_the_next_request(broker, monkeypatch):
    monkeypatch.setattr(ep.stream_registry, "should_stop", lambda: True)
    with pytest.raises(ep.OutOfTimeError):
        ep.save_name("PNB", DAY)
    assert broker[3] == []
