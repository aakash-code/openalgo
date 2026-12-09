"""Filled minutes store the day's running volume, as live minutes do.

On 9-Dec-2026 the filled minutes of BHEL 29DEC26 520CE read 2625, 0, 0, 5250
(each candle's own volume) and the next live minute 7875 (the day's total), so
Smart OI and the market read, which difference the day total, counted the
whole morning's trading as traded in that one minute.
"""

from datetime import datetime, time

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
