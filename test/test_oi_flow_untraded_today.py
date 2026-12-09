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
# 8-Dec's last recorded reading: (oi, ltp, volume, highest volume).
PREVIOUS = {SYM: (455, 3050.0, 1_235, 1_235)}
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
    assert db.last_readings_before("NIFTY", date(2026, 12, 9)) == {SYM: (455, 3050.0, 1_235, 1_235)}
    assert db.last_readings_before("NIFTY", date(2026, 12, 8)) == {SYM: (400, 2900.0, 900, 900)}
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


# A series' first day: the record followed 08DEC26 on 8 Dec, so it holds no
# 15DEC26 reading, and NSE's 8-Dec file is the only reference.
FILED = {SYM: (3050.0, 1_235.0)}


def test_on_a_series_first_day_the_exchange_file_identifies_it():
    rows = [_row(oi=455), _row(oi=455, volume=0)]
    assert rec.untraded_today(rows, {}, OFFICIAL, FILED) == 2
    assert [(r["oi"], r["volume"]) for r in rows] == [(520, 0), (520, 0)]


@pytest.mark.parametrize(
    "row",
    [
        _row(volume=65),  # traded today at yesterday's last price
        _row(ltp=3051.0),  # a new price is a trade
        _row(ltp=None),  # no price read, nothing to compare
        _row(source="feed"),
    ],
)
def test_on_a_series_first_day_a_traded_contract_is_left_as_reported(row):
    before = dict(row)
    assert rec.untraded_today([row], {}, OFFICIAL, FILED) == 0
    assert row == before


def _file(rows):
    import csv
    import io

    head = "TckrSymb,XpryDt,StrkPric,OptnTp,LastPric,TtlTradgVol,NewBrdLotQty,OpnIntrst"
    out = io.StringIO()
    out.write(head + "\n")
    csv.writer(out).writerows(rows)
    return out.getvalue().encode()


def test_nse_counts_volume_in_contracts_and_bse_in_units():
    import services.nse_oi_bhavcopy as nse

    nfo = _file(
        [
            ["NIFTY", "2026-12-15", "22900.00", "CE", "3137.90", "3", "65", "520"],
            ["NIFTY", "2026-12-15", "23000.00", "CE", "0", "0", "65", "0"],  # no last price
            ["NIFTY", "2026-12-15", "23100.00", "CE", "12.5", "4", "", "0"],  # no lot size
            ["NIFTY", "2026-12-15", "", "XX", "1", "1", "65", "0"],  # not an option
        ]
    )
    assert nse.last_trades(nfo, "NFO") == {"NIFTY15DEC2622900CE": (3137.9, 195.0)}
    bfo = _file([["SENSEX", "2026-12-10", "70800.00", "PE", "1.80", "1080", "20", "4000"]])
    assert nse.last_trades(bfo, "BFO") == {"SENSEX10DEC2670800PE": (1.8, 1080.0)}


def test_the_live_correction_reads_the_file_s_last_trades(monkeypatch):
    import services.nse_oi_bhavcopy as nse

    book = nse.Bhavcopy(
        trade_date=date(2026, 12, 8),
        oi={SYM: 520.0},
        underlyings=frozenset({"NIFTY"}),
        last=FILED,
    )
    monkeypatch.setattr(nse, "cached_previous_session_oi", lambda exchange, session=None: book)
    rec._previous_last.clear()
    rec._previous_last[("NIFTY", date(2026, 12, 9))] = {}
    rows = [{**_row(), "trade_date": date(2026, 12, 9)}]
    rec._correct_untraded(rows, "NIFTY", "NSE_INDEX")
    rec._previous_last.clear()
    assert (rows[0]["oi"], rows[0]["volume"]) == (520, 0)


def test_a_downloaded_file_carries_its_last_trades(monkeypatch):
    import services.nse_oi_bhavcopy as nse

    raw = _file([["NIFTY", "2026-12-15", "22900.00", "CE", "3137.90", "3", "65", "520"]])
    monkeypatch.setattr(nse, "_download", lambda day, *_: raw if day == date(2026, 12, 8) else None)
    book = nse._newest_before(date(2026, 12, 9), "BFO")
    assert book.trade_date == date(2026, 12, 8)
    assert book.last == {"NIFTY15DEC2622900CE": (3137.9, 3.0)}


def test_a_session_ending_on_a_filled_minute_still_gives_its_total(record):
    # NATURALGAS 23DEC26 380PE, 8-Dec: the 23:55 minute was filled from history
    # and held that candle's volume, 0. The day's total was 975, and 9-Dec
    # opened showing 975 at an unchanged price.
    db.insert_samples(
        [
            _stored(date(2026, 12, 8), 23, 54, 573, 49.1, 975),
            {**_stored(date(2026, 12, 8), 23, 55, 573, 49.1, 0), "source": "backfill"},
        ]
    )
    previous = db.last_readings_before("NIFTY", date(2026, 12, 9))
    assert previous == {SYM: (573, 49.1, 0, 975)}
    rows = [_row(oi=573, ltp=49.1, volume=975)]
    assert rec.untraded_today(rows, previous, None) == 1
    assert rows[0]["volume"] == 0


def test_the_highest_volume_does_not_admit_a_new_trade(record):
    previous = {SYM: (573, 49.1, 0, 975)}
    rows = [_row(oi=573, ltp=49.1, volume=980)]
    assert rec.untraded_today(rows, previous, None) == 0
    assert rows[0]["volume"] == 980


@pytest.fixture
def no_file_in_hand(monkeypatch):
    import services.nse_oi_bhavcopy as nse

    def clear():
        nse._book_cache.clear()
        nse._failed_at.clear()
        rec._file_asked.clear()
        rec._previous_last.clear()

    clear()
    for day in (date(2026, 12, 9), date(2026, 12, 10)):
        rec._previous_last[("NIFTY", day)] = {}
    monkeypatch.setattr(nse, "_session_before", lambda day, *_: day.replace(day=day.day - 1))
    yield nse
    clear()


def _first_day_file(day=date(2026, 12, 8)):
    import services.nse_oi_bhavcopy as nse

    return nse.Bhavcopy(trade_date=day, oi={SYM: 520.0}, underlyings=frozenset({"NIFTY"}), last=FILED)


def _minute(day=date(2026, 12, 9)):
    rows = [{**_row(), "trade_date": day}]
    rec._correct_untraded(rows, "NIFTY", "NSE_INDEX")
    return rows[0]


def test_a_minute_recorded_before_the_file_is_in_hand_fetches_it(no_file_in_hand, monkeypatch):
    # 9-Dec-2026 12:54, the first minute after a restart: the file logged at
    # 12:53:59 was still being parsed, and 20 NIFTY contracts kept the broker's
    # open interest.
    downloads = []

    def newest(day, exchange="NFO"):
        downloads.append((exchange, day))
        return _first_day_file()

    monkeypatch.setattr(no_file_in_hand, "_newest_before", newest)
    row = _minute()
    assert (row["oi"], row["volume"]) == (520, 0)
    row = _minute()
    assert (row["oi"], row["volume"]) == (520, 0)
    assert downloads == [("NFO", date(2026, 12, 9))]


def test_the_recorder_asks_for_a_missing_file_once_a_session(no_file_in_hand, monkeypatch):
    downloads = []
    monkeypatch.setattr(
        no_file_in_hand, "_newest_before", lambda day, exchange="NFO": downloads.append(day)
    )
    for _ in range(3):
        row = _minute()
        assert (row["oi"], row["volume"]) == (455, 1_235)
    assert downloads == [date(2026, 12, 9)]
    # Its failed try holds off nobody: a chart's own request still tries the file.
    assert no_file_in_hand._failed_at == {}
    _minute(date(2026, 12, 10))
    assert downloads == [date(2026, 12, 9), date(2026, 12, 10)]
    # The worker runs for weeks: only the current session is remembered.
    assert rec._file_asked == {("NFO", date(2026, 12, 10))}
