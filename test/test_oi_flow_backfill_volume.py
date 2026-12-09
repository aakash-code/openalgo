"""Filled minutes store the day's running volume, as live minutes do.

On 9-Dec-2026 the filled minutes of BHEL 29DEC26 520CE read 2625, 0, 0, 5250
(each candle's own volume) and the next live minute 7875 (the day's total), so
Smart OI and the market read, which difference the day total, counted the
whole morning's trading as traded in that one minute.
"""

from datetime import date, datetime, time

import pytest

import database.oi_flow_db as db
import services.oi_flow_recorder_service as rec
from services.oi_flow_recorder_service import IST, history_samples

LEG = {
    "underlying": "BHEL",
    "exchange": "NFO",
    "expiry": "29DEC26",
    "strike": 520.0,
    "side": "CE",
    "symbol": "BHEL29DEC26520CE",
    "lot_size": 2625,
}
SESSION = (time(9, 15), time(15, 44))


def _candle(hh, mm, volume, oi=1_162_875):
    ts = int(datetime(2026, 12, 9, hh, mm, tzinfo=IST).timestamp())
    return {"timestamp": ts, "oi": oi, "close": 0.7, "volume": volume}


CANDLES = [_candle(9, 15, 2625), _candle(9, 16, 0), _candle(9, 17, 0), _candle(9, 18, 5250), _candle(9, 19, 0)]


def _volumes(rows):
    return [(r["sample_time"].strftime("%H:%M"), r["volume"]) for r in rows]


def test_a_filled_minute_holds_the_day_total_through_its_candle():
    rows = history_samples(CANDLES, LEG, {}, None, SESSION)
    assert _volumes(rows) == [("09:16", 2625), ("09:17", 2625), ("09:18", 2625), ("09:19", 7875), ("09:20", 7875)]


def test_minutes_not_wanted_still_count_toward_the_total():
    wanted = {datetime(2026, 12, 9, 9, 19), datetime(2026, 12, 9, 9, 20)}
    rows = history_samples(CANDLES, LEG, {}, wanted, SESSION)
    assert _volumes(rows) == [("09:19", 7875), ("09:20", 7875)]


def test_candles_out_of_order_or_without_volume_are_summed_in_time_order():
    shuffled = [CANDLES[3], {**CANDLES[1], "volume": None}, CANDLES[0], CANDLES[4], CANDLES[2]]
    rows = history_samples(shuffled, LEG, {}, None, SESSION)
    assert _volumes(rows) == [("09:16", 2625), ("09:17", 2625), ("09:18", 2625), ("09:19", 7875), ("09:20", 7875)]


# A filled minute follows the stored reading before its gap. On 9-Dec-2026
# NATURALGAS 23DEC26 370PE read (349, 43.55, 13) live from 12:40 to 13:00 with
# no trade; history's candles summed to 11 and its last one held 351, so the
# filled 12:52 minute drew an open interest change and a volume fall that
# never happened.
NG_LEG = {
    "underlying": "NATURALGAS",
    "exchange": "MCX",
    "expiry": "23DEC26",
    "strike": 370.0,
    "side": "PE",
    "symbol": "NATURALGAS23DEC26370PE",
    "lot_size": 1250,
}
MCX = (time(9, 0), time(23, 55))


def _ng(hh, mm, volume, oi, close=43.55):
    ts = int(datetime(2026, 12, 9, hh, mm, tzinfo=IST).timestamp())
    return {"timestamp": ts, "oi": oi, "close": close, "volume": volume}


NG_HISTORY = [_ng(10, 5, 6, 340, 45.0), _ng(11, 30, 5, 351), _ng(12, 50, 0, 351), _ng(12, 51, 0, 351)]
LIVE_1251 = (datetime(2026, 12, 9, 12, 51), 349, 43.55, 13)


def _at(hh, mm):
    return datetime(2026, 12, 9, hh, mm)


def _readings(rows):
    return [(r["sample_time"].strftime("%H:%M"), r["oi"], r["ltp"], r["volume"]) for r in rows]


def test_a_filled_minute_with_nothing_traded_since_the_stored_reading_repeats_it():
    rows = history_samples(NG_HISTORY, NG_LEG, {}, {_at(12, 52)}, MCX, [LIVE_1251])
    assert _readings(rows) == [("12:52", 349, 43.55, 13)]


def test_without_a_stored_reading_history_stands_alone():
    rows = history_samples(NG_HISTORY, NG_LEG, {}, {_at(12, 52)}, MCX)
    assert _readings(rows) == [("12:52", 351, 43.55, 11)]


def test_a_filled_minute_adds_what_traded_since_the_stored_reading():
    history = [*NG_HISTORY, _ng(12, 52, 2, 353, 44.1), _ng(12, 53, 0, 353, 44.1)]
    wanted = {_at(12, 52), _at(12, 53), _at(12, 54)}
    rows = history_samples(history, NG_LEG, {}, wanted, MCX, [LIVE_1251])
    # Open interest: 349 plus history's move since 12:51 (351 to 353).
    assert _readings(rows) == [
        ("12:52", 349, 43.55, 13),
        ("12:53", 351, 44.1, 15),
        ("12:54", 351, 44.1, 15),
    ]


def test_a_trade_in_the_stored_minute_itself_is_not_counted_twice():
    # The candle labelled 12:50 ends at 12:51, the minute the live reading holds.
    history = [*NG_HISTORY[:2], _ng(12, 50, 3, 351), NG_HISTORY[3]]
    rows = history_samples(history, NG_LEG, {}, {_at(12, 52)}, MCX, [LIVE_1251])
    assert _readings(rows) == [("12:52", 349, 43.55, 13)]


def test_a_stored_reading_after_the_minute_does_not_apply():
    later = (_at(12, 55), 349, 43.55, 13)
    rows = history_samples(NG_HISTORY, NG_LEG, {}, {_at(12, 52)}, MCX, [later])
    assert _readings(rows) == [("12:52", 351, 43.55, 11)]


def test_each_gap_follows_its_own_stored_reading():
    history = [*NG_HISTORY, _ng(12, 55, 0, 351), _ng(12, 56, 4, 357, 42.0)]
    second = (_at(12, 56), 352, 42.5, 20)
    rows = history_samples(history, NG_LEG, {}, {_at(12, 52), _at(12, 57)}, MCX, [second, LIVE_1251])
    # 12:57: 20 at 12:56 plus the 4 that traded in the candle ending at 12:57;
    # open interest 352 plus 357 - 351.
    assert _readings(rows) == [("12:52", 349, 43.55, 13), ("12:57", 358, 42.0, 24)]


def test_gap_starts_are_the_first_minute_of_each_run():
    missing = [_at(12, 57), _at(12, 52), _at(12, 53), _at(13, 5)]
    assert rec.gap_starts(missing) == [_at(12, 52), _at(12, 57), _at(13, 5)]
    assert rec.gap_starts([]) == []


@pytest.fixture
def record(tmp_path, monkeypatch):
    monkeypatch.setenv("OI_FLOW_DATABASE_PATH", str(tmp_path / "oi_flow.duckdb"))
    db.init_oi_flow_database()
    yield


def _stored(hh, mm, oi, volume, source="live", symbol=NG_LEG["symbol"]):
    return {
        **NG_LEG,
        "symbol": symbol,
        "trade_date": date(2026, 12, 9),
        "sample_time": _at(hh, mm),
        "oi": oi,
        "ltp": 43.55,
        "volume": volume,
        "spot": 370.0,
        "source": source,
    }


def test_each_gap_reads_the_last_stored_reading_before_it(record):
    db.insert_samples(
        [
            _stored(12, 40, 349, 13),
            _stored(12, 51, 349, 13),
            _stored(12, 55, 350, 14, "feed"),
            _stored(12, 51, 900, 70, symbol="NATURALGAS23DEC26380PE"),
        ]
    )
    anchors = rec.fill_anchors("NATURALGAS", "23DEC26", date(2026, 12, 9), [_at(12, 52), _at(12, 53), _at(12, 57)])
    assert anchors == {
        "NATURALGAS23DEC26370PE": [(_at(12, 51), 349, 43.55, 13), (_at(12, 55), 350, 43.55, 14)],
        "NATURALGAS23DEC26380PE": [(_at(12, 51), 900, 43.55, 70), (_at(12, 51), 900, 43.55, 70)],
    }
    assert db.readings_before("NATURALGAS", "23DEC26", date(2026, 12, 9), _at(12, 40)) == {}
