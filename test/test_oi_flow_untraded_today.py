"""A contract not traded yet today is stored with today's volume and NSE's open interest.

Until a contract trades, the option chain reports the session before: its whole
volume, and the feed's last open interest, which can differ from NSE's settled
figure. On 9-Dec-2026 at 09:15, 79 of 234 NIFTY contracts carried 8-Dec's
volume, and NIFTY 15DEC26 22900CE read 455 against NSE's 520.
"""

from datetime import date, datetime

import pytest

import database.oi_flow_db as db
import services.oi_flow_recorder_service as rec

SYM = "NIFTY15DEC2622900CE"
# 8-Dec's last recorded reading: (oi, ltp, volume).
PREVIOUS = {SYM: (455, 3050.0, 1_235)}
OFFICIAL = {SYM: 520.0}


def _row(oi=455, ltp=3050.0, volume=1_235, source="live"):
    return {"symbol": SYM, "oi": oi, "ltp": ltp, "volume": volume, "source": source}


def test_the_open_carries_yesterdays_state_and_is_corrected():
    rows = [_row()]
    assert rec.untraded_today(rows, PREVIOUS, OFFICIAL) == 1
    assert (rows[0]["oi"], rows[0]["volume"]) == (520, 0)


def test_after_the_broker_resets_the_volume_the_stale_oi_is_still_corrected():
    rows = [_row(volume=0)]
    assert rec.untraded_today(rows, PREVIOUS, OFFICIAL) == 1
    assert (rows[0]["oi"], rows[0]["volume"]) == (520, 0)


@pytest.mark.parametrize(
    "row",
    [
        _row(volume=65),  # traded today
        _row(oi=520, volume=65),  # traded, and open interest moved
        _row(ltp=3061.5),  # a new price is a trade
        _row(oi=390),  # open interest moved
        _row(source="feed"),  # the live feed holds only contracts traded today
    ],
)
def test_a_contract_that_traded_today_is_left_as_reported(row):
    before = dict(row)
    assert rec.untraded_today([row], PREVIOUS, OFFICIAL) == 0
    assert row == before


def test_without_a_previous_reading_nothing_is_changed():
    row = _row()
    assert rec.untraded_today([row], {}, OFFICIAL) == 0
    assert (row["oi"], row["volume"]) == (455, 1_235)


def test_without_nse_file_the_volume_is_still_today_s():
    row = _row()
    assert rec.untraded_today([row], PREVIOUS, None) == 1
    assert (row["oi"], row["volume"]) == (455, 0)


@pytest.fixture
def record(tmp_path, monkeypatch):
    monkeypatch.setenv("OI_FLOW_DATABASE_PATH", str(tmp_path / "oi_flow.duckdb"))
    db.init_oi_flow_database()
    yield


def _stored(day, hh, mm, oi, ltp, volume, symbol=SYM):
    return {
        "trade_date": day,
        "sample_time": datetime(day.year, day.month, day.day, hh, mm),
        "underlying": "NIFTY",
        "exchange": "NFO",
        "expiry": "15DEC26",
        "strike": 22900.0,
        "side": "CE",
        "symbol": symbol,
        "oi": oi,
        "ltp": ltp,
        "volume": volume,
        "spot": 25900.0,
        "lot_size": 65,
        "source": "live",
    }


def test_the_previous_session_is_the_last_one_recorded_before_the_day(record):
    db.insert_samples(
        [
            _stored(date(2026, 12, 5), 15, 44, 400, 2900.0, 900),
            _stored(date(2026, 12, 8), 15, 40, 450, 3040.0, 1_170),
            _stored(date(2026, 12, 8), 15, 44, 455, 3050.0, 1_235),
            _stored(date(2026, 12, 9), 9, 15, 455, 3050.0, 1_235),
        ]
    )
    assert db.last_readings_before("NIFTY", date(2026, 12, 9)) == {SYM: (455, 3050.0, 1_235)}
    assert db.last_readings_before("NIFTY", date(2026, 12, 8)) == {SYM: (400, 2900.0, 900)}
    assert db.last_readings_before("NIFTY", date(2026, 12, 5)) == {}


@pytest.mark.parametrize("file_day, expected_oi", [(date(2026, 12, 8), 520), (date(2026, 12, 9), 455)])
def test_only_the_previous_session_s_nse_file_sets_the_open_interest(monkeypatch, file_day, expected_oi):
    import services.nse_oi_bhavcopy as nse

    book = nse.Bhavcopy(trade_date=file_day, oi={SYM: 520.0}, underlyings=frozenset({"NIFTY"}))
    monkeypatch.setattr(nse, "cached_previous_session_oi", lambda exchange, session=None: book)
    rec._previous_last.clear()
    rec._previous_last[("NIFTY", date(2026, 12, 9))] = PREVIOUS
    rows = [{**_row(), "trade_date": date(2026, 12, 9)}]
    rec._correct_untraded(rows, "NIFTY", "NSE_INDEX")
    rec._previous_last.clear()
    assert (rows[0]["oi"], rows[0]["volume"]) == (expected_oi, 0)
