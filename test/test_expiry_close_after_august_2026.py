"""When an NSE or BSE option series stops trading on its expiry day.

Three schedules: 15:30 until 2-Aug-2026; 15:40 for every series from
3-Aug-2026, when SEBI's cash auction moved the derivatives close; and from
7-Dec-2026 (SEBI's circular of 15-Oct-2026) 15:30 for an expiring index
series and 15:45 for an expiring stock series. The record shows both: NIFTY
01DEC26 traded every minute to 15:39 on its expiry day, and NIFTY 08DEC26
stopped at 15:30. Read at the wrong time, the last minutes of an expiry day
had the wrong time left in them, and the chart called a series expired while
it traded, or trading after it had stopped.
"""

from datetime import datetime

import pytest

from services.oi_flow_analysis import INDEX_UNDERLYINGS, expiry_close, index_paused
from services.oi_profile_service import BSE_INDEX_SYMBOLS, NSE_INDEX_SYMBOLS


@pytest.mark.parametrize(
    ("expiry", "exchange", "underlying", "closes"),
    [
        ("08DEC26", "NFO", "NIFTY", datetime(2026, 12, 8, 15, 30)),
        ("08DEC26", "NFO", None, datetime(2026, 12, 8, 15, 30)),
        ("10DEC26", "BFO", "SENSEX", datetime(2026, 12, 10, 15, 30)),
        ("29DEC26", "NFO", "RELIANCE", datetime(2026, 12, 29, 15, 45)),
        ("07DEC26", "NFO", "NIFTY", datetime(2026, 12, 7, 15, 30)),
        ("01DEC26", "NFO", "NIFTY", datetime(2026, 12, 1, 15, 40)),
        ("24NOV26", "NFO", "RELIANCE", datetime(2026, 11, 24, 15, 40)),
        ("03AUG26", "NFO", "NIFTY", datetime(2026, 8, 3, 15, 40)),
        ("28JUL26", "NFO", "NIFTY", datetime(2026, 7, 28, 15, 30)),
        ("29DEC26", "CDS", "USDINR", datetime(2026, 12, 29, 12, 30)),
        ("17DEC26", "MCX", "CRUDEOIL", datetime(2026, 12, 17, 23, 55)),
        ("20OCT26", "MCX", "CRUDEOIL", datetime(2026, 10, 20, 23, 30)),
    ],
)
def test_each_series_stops_when_its_exchange_stops_trading_it(expiry, exchange, underlying, closes):
    assert expiry_close(expiry, exchange, underlying) == closes


def test_an_unreadable_expiry_has_no_close():
    assert expiry_close("DEC26", "NFO") is None


def test_the_index_list_matches_the_oi_profiles():
    assert INDEX_UNDERLYINGS == NSE_INDEX_SYMBOLS | BSE_INDEX_SYMBOLS


@pytest.mark.parametrize(
    ("at", "paused"),
    [
        (datetime(2026, 7, 31, 15, 20), False),  # both markets closed at 15:30
        (datetime(2026, 11, 30, 15, 14), False),
        (datetime(2026, 11, 30, 15, 15), True),  # cash auction from 15:15
        (datetime(2026, 12, 8, 15, 20), False),  # NIFTY moved every minute to 15:30
        (datetime(2026, 12, 8, 15, 29), False),
        (datetime(2026, 12, 8, 15, 30), True),  # cash auction from 15:30
    ],
)
def test_the_index_has_no_price_of_its_own_only_in_the_cash_auction(at, paused):
    assert index_paused(at, "NFO") is paused
