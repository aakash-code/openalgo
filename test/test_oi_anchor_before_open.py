"""Before the open, the change in OI on screen is the last session's build.

Before 09:15 the open interest a chart shows is still the last session's close.
Anchoring it on that same session's closing file measured a session against
itself: on 9-Dec-2026 at 03:56 the /trading OI Profile for NIFTY 15DEC26 read
calls +1.40 lakh, puts +4.62 lakh, change PCR 3.30, which is only the gap
between the broker's last reading and NSE's settled figure. The broker
fallback already anchored on the session before (it drops the candle copied
onto the new date for exactly this reason); the file path now agrees.

No network: the files are built in memory and the clock is fixed.
"""

import csv
import io
from datetime import date, datetime

import pytest
import pytz

import services.nse_oi_bhavcopy as bhav
import services.oi_profile_service as svc
import services.smart_oi_service as smart

IST = pytz.timezone("Asia/Kolkata")
SYMBOL = "NIFTY15DEC2625900CE"
# Closing OI of one contract in each session's file.
FILES = {date(2026, 12, 7): 1_000_000, date(2026, 12, 8): 1_600_000}


def _file(oi: int) -> bytes:
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(["TckrSymb", "XpryDt", "StrkPric", "OptnTp", "OpnIntrst", "ClsPric"])
    writer.writerow(["NIFTY", "2026-12-15", "25900.00", "CE", str(oi), "120.5"])
    return text.getvalue().encode()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    for store in (
        bhav._book_cache,
        bhav._failed_at,
        bhav._sessions,
        svc._prev_oi_cache,
        smart._books,
    ):
        store.clear()
    downloads: list[date] = []

    def download(day, exchange="NFO"):
        downloads.append(day)
        return _file(FILES[day]) if day in FILES else None

    monkeypatch.setattr(bhav, "_download", download)
    monkeypatch.setattr(bhav, "is_market_holiday", lambda day, exchange=None: day.weekday() >= 5)
    yield downloads
    for store in (
        bhav._book_cache,
        bhav._failed_at,
        bhav._sessions,
        svc._prev_oi_cache,
        smart._books,
    ):
        store.clear()


def _book(exchange="NFO", session=None, *, cached=False) -> bhav.Bhavcopy:
    """The file for `session`, downloaded or (cached=True) only from memory; never None."""
    if cached:
        book = bhav.cached_previous_session_oi(exchange, session)
    else:
        book = bhav.previous_session_oi(exchange, session=session)
    assert book is not None
    return book


@pytest.fixture
def clock(monkeypatch):
    """Set the IST wall clock the module reads."""

    def set_to(*parts):
        moment = IST.localize(datetime(*parts))

        class Fixed(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

        monkeypatch.setattr(bhav, "datetime", Fixed)
        return moment

    return set_to


def test_before_the_open_the_last_session_is_on_screen():
    at = lambda *parts: bhav.displayed_session("NFO", IST.localize(datetime(*parts)))  # noqa: E731
    assert at(2026, 12, 9, 3, 58) == date(2026, 12, 8)
    assert at(2026, 12, 9, 9, 14, 59) == date(2026, 12, 8)
    assert at(2026, 12, 9, 9, 15) == date(2026, 12, 9)
    assert at(2026, 12, 9, 15, 45) == date(2026, 12, 9)
    assert at(2026, 12, 12, 10, 0) == date(2026, 12, 11)  # Saturday shows Friday
    assert at(2026, 12, 14, 8, 0) == date(2026, 12, 11)  # Monday before the open, too


def test_an_exchange_without_a_file_keeps_the_date():
    assert bhav.displayed_session("MCX", IST.localize(datetime(2026, 12, 9, 3, 58))) == date(
        2026, 12, 9
    )


def test_before_the_open_the_anchor_is_the_session_before_the_last(clock):
    clock(2026, 12, 9, 3, 58)
    book = _book()
    assert book.trade_date == date(2026, 12, 7)
    assert book.oi[SYMBOL] == 1_000_000

    # The same process at the open: the file read before it must not answer.
    clock(2026, 12, 9, 9, 20)
    book = _book()
    assert book.trade_date == date(2026, 12, 8)
    assert book.oi[SYMBOL] == 1_600_000


def test_a_page_reads_the_file_of_the_session_it_shows(clock):
    clock(2026, 12, 9, 3, 58)
    bhav.previous_session_oi("NFO")
    bhav.previous_session_oi("NFO", session=date(2026, 12, 9))
    assert _book(session=date(2026, 12, 8), cached=True).trade_date == date(2026, 12, 7)
    assert _book(session=date(2026, 12, 9), cached=True).trade_date == date(2026, 12, 8)
    assert bhav.cached_previous_session_oi("NFO", date(2026, 12, 10)) is None


def test_a_restart_after_midnight_holds_the_anchor_for_the_open(clock, _isolated):
    clock(2026, 12, 9, 0, 10)
    bhav.warm_up("NFO")
    assert sorted(_isolated) == [date(2026, 12, 7), date(2026, 12, 8)]

    _isolated.clear()
    clock(2026, 12, 9, 9, 15)
    assert _book(cached=True).trade_date == date(2026, 12, 8)
    assert _isolated == []


def test_a_warm_up_on_a_trading_afternoon_loads_one_file(clock, _isolated):
    clock(2026, 12, 9, 13, 0)
    bhav.warm_up("NFO")
    assert _isolated == [date(2026, 12, 8)]


def test_the_profile_shows_the_last_sessions_build_before_the_open(clock):
    legs = [{"symbol": SYMBOL, "oi": 1_600_000}]
    clock(2026, 12, 9, 3, 58)
    bhav.previous_session_oi("NFO")
    anchors, pending = svc._fetch_prev_session_oi(legs, "NFO", "key")
    assert (anchors, pending) == ({SYMBOL: 1_000_000}, False)

    clock(2026, 12, 9, 9, 20)
    bhav.previous_session_oi("NFO")
    anchors, pending = svc._fetch_prev_session_oi(legs, "NFO", "key")
    assert (anchors, pending) == ({SYMBOL: 1_600_000}, False)


def test_smart_oi_reads_the_last_sessions_close_before_the_open(clock, monkeypatch):
    fetched: list[date] = []
    monkeypatch.setattr(smart, "_fetch_book", lambda exchange, day: fetched.append(day))
    clock(2026, 12, 9, 3, 58)
    bhav.previous_session_oi("NFO")
    samples = [{"exchange": "NFO", "strike": 25900.0, "side": "CE", "symbol": SYMBOL}]

    official = smart._official_close(date(2026, 12, 8), samples)

    assert official == ({(25900.0, "CE"): 1_000_000}, date(2026, 12, 7))
    assert fetched == []


def _one_strike_chain(underlying, exchange, expiry_date, strike_count, api_key):
    leg = {"oi": 1_600_000, "lotsize": 65}
    row = {
        "strike": 25900,
        "ce": {**leg, "symbol": SYMBOL},
        "pe": {**leg, "symbol": "NIFTY15DEC2625900PE"},
    }
    body = {
        "status": "success",
        "underlying": "NIFTY",
        "underlying_ltp": 25931,
        "atm_strike": 25900,
    }
    return True, {**body, "chain": [row]}, 200


@pytest.mark.parametrize(
    ("moment", "session"),
    [((2026, 12, 9, 3, 58), "2026-12-08"), ((2026, 12, 9, 9, 20), "2026-12-09")],
)
def test_the_profile_names_the_session_its_change_belongs_to(clock, monkeypatch, moment, session):
    monkeypatch.setattr(svc, "get_option_chain", _one_strike_chain)
    monkeypatch.setattr(svc, "_find_futures_symbol", lambda *a, **k: None)
    monkeypatch.setattr(svc, "_fetch_prev_session_oi", lambda *a, **k: ({}, False))
    svc._profile_cache.clear()
    clock(*moment)
    try:
        ok, resp, _ = svc.get_oi_profile_data(
            underlying="NIFTY",
            exchange="NFO",
            expiry_date="15DEC26",
            interval="5m",
            days=1,
            api_key="k",
        )
    finally:
        svc._profile_cache.clear()
    assert ok
    assert resp["change_session"] == session


def test_the_remembered_sessions_never_outgrow_one_day():
    for day in range(1, 31):
        for hour in (3, 9, 16):
            for exchange in ("NFO", "BFO", "MCX"):
                bhav.displayed_session(exchange, IST.localize(datetime(2026, 12, day, hour, 30)))
    assert len(bhav._sessions) <= 4
    assert {key[1] for key in bhav._sessions} == {date(2026, 12, 30)}
