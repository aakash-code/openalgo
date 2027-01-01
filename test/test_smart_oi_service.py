"""Smart OI totals (services/smart_oi_service.py): the window, the anchor, the minute labels."""

import time
from datetime import datetime, timedelta

import pytest

from services.smart_oi_service import last_readings, minute_totals, window

T0 = datetime(2026, 12, 1, 9, 15)


def row(minute, strike, side, oi, volume=0):
    return {
        "sample_time": T0 + timedelta(minutes=minute),
        "strike": strike,
        "side": side,
        "symbol": f"NIFTY01DEC26{int(strike)}{side}",
        "oi": oi,
        "volume": volume,
    }


def test_the_window_is_the_nearest_strike_and_n_either_side():
    held = [25800.0, 25850.0, 25900.0, 25950.0, 26000.0, 26050.0]
    assert window(held, 25916.0, 1) == [25850.0, 25900.0, 25950.0]
    # At the edge of what is held, the window is cut, not shifted.
    assert window(held, 25790.0, 2) == [25800.0, 25850.0, 25900.0]


def test_change_is_measured_from_the_previous_close_and_labelled_by_its_candle():
    previous = {(25900.0, "CE"): 1_000, (25900.0, "PE"): 2_000}
    samples = [row(1, 25900.0, "CE", 1_500, 10), row(1, 25900.0, "PE", 1_800, 20)]
    out = minute_totals(samples, [25900.0], previous)["rows"]
    assert out[0]["call_chg"] == 500 and out[0]["put_chg"] == -200
    # Sample 09:16 is the state at the end of the 09:15 candle.
    assert out[0]["time"] == T0


def test_a_contract_new_today_counts_all_its_oi_as_todays_change():
    out = minute_totals([row(1, 26000.0, "CE", 700)], [26000.0], {(25900.0, "CE"): 5})["rows"]
    assert out[0]["call_chg"] == 700


def test_without_a_previous_session_change_starts_from_the_first_reading():
    samples = [row(1, 25900.0, "CE", 1_000), row(2, 25900.0, "CE", 1_250)]
    out = minute_totals(samples, [25900.0], None)["rows"]
    assert [r["call_chg"] for r in out] == [0, 250]


def test_volume_per_minute_is_the_rise_in_day_volume():
    samples = [
        row(1, 25900.0, "CE", 1, 100),
        row(2, 25900.0, "CE", 1, 160),
        row(3, 25900.0, "CE", 1, 150),
    ]
    out = minute_totals(samples, [25900.0], None)["rows"]
    # A smaller day volume (a stale quote) adds nothing, rather than a negative.
    assert [r["call_vol"] for r in out] == [100, 60, 0]


def test_strikes_outside_the_window_are_left_out_and_coverage_is_counted():
    samples = [row(1, 25900.0, "CE", 10), row(1, 26500.0, "CE", 99)]
    out = minute_totals(samples, [25900.0, 25950.0], None)
    assert out["rows"][0]["call_oi"] == 10
    assert out["rows"][0]["held"] == 1 and out["contracts"] == 4


def test_the_previous_close_is_each_contracts_last_reading():
    prev = [row(0, 25900.0, "CE", 5), row(5, 25900.0, "CE", 9), row(6, 25900.0, "CE", 0)]
    assert last_readings(prev) == {(25900.0, "CE"): 9}


def test_a_strike_nobody_holds_is_read_not_missing():
    # Counted as missing, it left every minute of a stock incomplete and its chart blank: on
    # 31-Dec-2026 that was 7 of 8 stocks tried (SBIN 59 of 62 contracts, TATASTEEL 50 of 62).
    samples = [
        row(1, 25900.0, "CE", 1_500, 10),
        row(1, 25900.0, "PE", 0),
        row(2, 25900.0, "PE", 65, 65),
    ]
    out = minute_totals(samples, [25900.0], {(25900.0, "CE"): 1_000, (25900.0, "PE"): 0})["rows"]
    assert [r["held"] for r in out] == [2, 2]
    assert [r["put_oi"] for r in out] == [0, 65]
    assert [r["put_chg"] for r in out] == [0, 65]


def test_a_zero_leaves_what_was_last_known_standing():
    # 0 is "not sent". Read as a figure, 2,000 held would show as closed and then opened again.
    samples = [row(m, 25900.0, "PE", oi) for m, oi in ((1, 0), (2, 1_900), (3, 0), (4, 1_950))]
    out = minute_totals(samples, [25900.0], {(25900.0, "PE"): 2_000})["rows"]
    assert [r["put_oi"] for r in out] == [2_000, 1_900, 1_900, 1_950]
    assert [r["put_chg"] for r in out] == [0, -100, -100, -50]
    # Without a close to stand on, a contract is not held until it is answered.
    out = minute_totals(samples, [25900.0], None)["rows"]
    assert [r["held"] for r in out] == [0, 1, 1, 1]
    assert [r["put_chg"] for r in out] == [0, 0, 0, 50]


# --- the record may hold the whole chain; readers still see ATM +-15 ---------

from database.oi_flow_db import near_money  # noqa: E402


def chain_minute(minute, spot, strikes, source="live"):
    return [
        {**row(minute, k, side, 100), "spot": spot, "source": source}
        for k in strikes
        for side in ("CE", "PE")
    ]


def test_a_whole_chain_minute_reads_as_the_window_the_recorder_used_to_fetch():
    chain = [24000.0 + 50 * i for i in range(80)]  # 24000..27950
    rows = chain_minute(1, 25966.0, chain)
    kept = sorted({r["strike"] for r in near_money(rows, 15)})
    # ATM 25950 (nearest to 25966), fifteen listed strikes either side.
    assert kept[0] == 25200.0 and kept[-1] == 26700.0 and len(kept) == 31


def test_each_minute_takes_its_own_atm():
    chain = [24000.0 + 50 * i for i in range(80)]
    rows = chain_minute(1, 25966.0, chain) + chain_minute(2, 25520.0, chain)
    out = near_money(rows, 2)
    by_minute = {}
    for r in out:
        by_minute.setdefault(r["sample_time"].minute, set()).add(r["strike"])
    assert by_minute[16] == {25850.0, 25900.0, 25950.0, 26000.0, 26050.0}
    assert by_minute[17] == {25400.0, 25450.0, 25500.0, 25550.0, 25600.0}


def test_a_gap_fill_is_kept_whole_as_readers_always_saw_it():
    chain = [25000.0 + 50 * i for i in range(40)]
    rows = chain_minute(1, 25966.0, chain, source="backfill")
    assert len(near_money(rows, 2)) == len(rows)


def test_the_recorder_asks_for_the_whole_chain_only_when_told(monkeypatch):
    from services import oi_flow_recorder_service as rec

    monkeypatch.setenv("OI_FLOW_STRIKES_AROUND_ATM", "15")
    monkeypatch.delenv("OI_FLOW_RECORD_FULL_CHAIN", raising=False)
    assert rec.recorded_strikes() == 15
    monkeypatch.setenv("OI_FLOW_RECORD_FULL_CHAIN", "true")
    assert rec.recorded_strikes() == rec.FULL_CHAIN_STRIKES


def test_minutes_taken_from_the_feed_are_windowed_like_live_ones():
    chain = [24000.0 + 50 * i for i in range(80)]
    rows = chain_minute(1, 25966.0, chain, source="feed")
    assert len({r["strike"] for r in near_money(rows, 15)}) == 31


# --- the live minute ----------------------------------------------------------


def test_the_live_minute_needs_every_contract_and_uses_the_same_base(monkeypatch):
    import services.live_option_book as lob
    import services.smart_oi_service as soi

    monkeypatch.setenv("OI_BOOK_ENABLED", "true")
    view = soi.SmartOiView(underlying="NIFTY", strikes=0)
    soi._live_anchors[("NIFTY", 0)] = {
        "symbols": {(25900.0, "CE"): ("C", "NFO"), (25900.0, "PE"): ("P", "NFO")},
        "previous": {(25900.0, "CE"): 1000, (25900.0, "PE"): 2000},
        "base": {(25900.0, "CE"): 1000, (25900.0, "PE"): 2000},
        "vol": {(25900.0, "CE"): 50, (25900.0, "PE"): 80},
        "contracts": 2,
        "last": None,
    }
    answers = {"NFO:C": {"ltp": 1.0, "oi": 1500, "volume": 60, "age": 0.3}}

    class Book:
        def quotes(self, keys, max_age, caller, rest=True):
            assert rest is False  # asked every two seconds: never the broker
            return {k: answers[k] for k in keys if k in answers}

        def feed_lag(self):
            return 0.4

    monkeypatch.setattr(lob, "get_book", lambda: Book())
    assert soi.live_point(view)["status"] == "incomplete"
    answers["NFO:P"] = {"ltp": 2.0, "oi": 1700, "volume": 100, "age": 1.1}
    got = soi.live_point(view)
    assert got["status"] == "success"
    assert got["call_chg"] == 500 and got["put_chg"] == -300
    assert got["call_vol"] == 10 and got["put_vol"] == 20 and got["age"] == 0.4


@pytest.fixture
def live(monkeypatch):
    """The live minute of one strike: the call closed at 1,000 and nobody held the put."""
    import services.live_option_book as lob
    import services.smart_oi_service as soi

    monkeypatch.setenv("OI_BOOK_ENABLED", "true")
    soi._live_anchors[("NIFTY", 0)] = {
        "symbols": {(25900.0, "CE"): ("C", "NFO"), (25900.0, "PE"): ("P", "NFO")},
        "previous": {(25900.0, "CE"): 1000, (25900.0, "PE"): 0},
        "base": {(25900.0, "CE"): 1000, (25900.0, "PE"): 0},
        "vol": {(25900.0, "CE"): 0, (25900.0, "PE"): 0},
        "contracts": 2,
        "last": None,
    }

    def answer(call, put):
        rows = {"NFO:C": call, "NFO:P": put}

        class Book:
            def quotes(self, keys, max_age, caller, rest=True):
                return {k: rows[k] for k in keys if rows[k]}

            def feed_lag(self):
                return 0.4

        monkeypatch.setattr(lob, "get_book", Book)
        return soi.live_point(soi.SmartOiView(underlying="NIFTY", strikes=0))

    yield answer
    soi._live_anchors.clear()


AN_HOUR_MS = 3_600_000


def test_the_live_minute_leaves_out_what_an_earlier_session_traded(live):
    # Until it trades, the feed repeats the contract's last session: its last open interest,
    # which can miss the exchange's close, and that whole day's volume.
    now = time.time() * 1000
    call = {"ltp": 1.0, "oi": 1195, "volume": 9000, "ltt": now - 48 * AN_HOUR_MS}
    got = live(call, {"ltp": 2.0, "oi": 65, "volume": 65, "ltt": now + AN_HOUR_MS})
    assert got["status"] == "success"
    assert (got["call_oi"], got["call_chg"], got["call_vol"]) == (1000, 0, 0)
    assert (got["put_oi"], got["put_chg"], got["put_vol"]) == (65, 65, 65)


def test_a_strike_nobody_holds_does_not_stop_the_live_minute(live):
    traded = {"ltp": 1.0, "oi": 1195, "volume": 90, "ltt": time.time() * 1000 + AN_HOUR_MS}
    got = live(traded, {"ltp": 2.0, "volume": 0})
    assert got["status"] == "success"
    assert (got["call_chg"], got["put_oi"], got["put_chg"]) == (195, 0, 0)
    assert live(traded, None)["status"] == "incomplete"


# --- the day's answer ---------------------------------------------------------


def _sample(day, hhmm, strike, side, oi, spot=25500.0):
    from datetime import datetime

    h, m = (int(x) for x in hhmm.split(":"))
    return {
        "trade_date": day,
        "sample_time": datetime(day.year, day.month, day.day, h, m),
        "strike": strike,
        "side": side,
        "symbol": f"NIFTY22DEC26{int(strike)}{side}",
        "exchange": "NFO",
        "oi": oi,
        "volume": 0,
        "spot": spot,
    }


def test_the_last_reading_close_covers_every_strike_not_only_the_near_money_ones(monkeypatch):
    from datetime import date

    import database.oi_flow_db as db
    import services.smart_oi_service as soi

    today, before = date(2026, 12, 21), date(2026, 12, 18)
    strikes = [25000.0, 25500.0, 26000.0]
    whole = {
        before: [_sample(before, "15:30", k, s, 100) for k in strikes for s in ("CE", "PE")],
        today: [_sample(today, "09:16", k, s, 110) for k in strikes for s in ("CE", "PE")],
    }

    def load_day(underlying, expiry, day, pause=None, full_chain=False):
        rows = whole[day]
        # Outside the whole chain, only the strike nearest the price is kept.
        return rows if full_chain else [r for r in rows if r["strike"] == 25500.0]

    monkeypatch.setattr(db, "load_day", load_day)
    monkeypatch.setattr(
        db,
        "available_sessions",
        lambda days=10: [
            {"underlying": "NIFTY", "expiry": "22DEC26", "trade_date": today},
            {"underlying": "NIFTY", "expiry": "22DEC26", "trade_date": before},
        ],
    )
    monkeypatch.setattr(soi, "_official_close", lambda day, samples: None)
    monkeypatch.setattr(soi, "_today", lambda: date(2026, 12, 22))
    got = soi.smart_oi_payload(soi.SmartOiView("NIFTY", strikes=0, day=today))
    assert got["anchor"] == "last reading"
    # Each of three calls rose from 100 to 110: a change of 30, not 230.
    assert got["call_chg"] == [30] and got["put_chg"] == [30]


def test_an_index_minute_the_recorder_lost_keeps_the_reading_before_and_is_counted(monkeypatch):
    # 22-Dec-2026: NIFTY had no 09:44, 09:45, 11:59, 12:00 or 13:06 after three
    # restarts, and the page said nothing was missed.
    from datetime import date

    import database.oi_flow_db as db
    import services.smart_oi_service as soi

    day = date(2026, 12, 21)
    read = [("09:16", 100, 5), ("09:17", 110, 9), ("09:20", 150, 30)]
    samples = [
        {**_sample(day, at, 25500.0, side, oi), "volume": volume}
        for at, oi, volume in read
        for side in ("CE", "PE")
    ]
    monkeypatch.setattr(db, "load_day", lambda *_a, **_k: samples)
    monkeypatch.setattr(
        db,
        "available_sessions",
        lambda _days=10: [{"underlying": "NIFTY", "expiry": "22DEC26", "trade_date": day}],
    )
    monkeypatch.setattr(soi, "_official_close", lambda *_a: None)
    monkeypatch.setattr(soi, "_today", lambda: date(2026, 12, 22))
    got = soi.smart_oi_payload(soi.SmartOiView("NIFTY", strikes=0, day=day))
    assert got["missed"] == 2 and got["sparse"] is False
    assert [b - a for a, b in zip(got["epochs"], got["epochs"][1:], strict=False)] == [60] * 4
    assert got["call_oi"] == [100, 110, 110, 110, 150]
    # What traded meanwhile is in the reading after the gap, never lost or doubled.
    assert got["call_vol"] == [5, 4, 0, 0, 21]
