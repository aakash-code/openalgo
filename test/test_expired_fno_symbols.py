"""The names expired contracts are stored under, and which expiries are weekly: no broker."""

import pytest

from services import expired_fno_service as svc


@pytest.mark.parametrize(
    ("underlying", "option", "future"),
    [
        ("NIFTY", "NIFTY28MAR2420800CE", "NIFTY28MAR24FUT"),
        ("SENSEX50", "SENSEX5028MAR2420800CE", "SENSEX5028MAR24FUT"),
        ("BAJAJ-AUTO", "BAJAJ-AUTO28MAR2420800CE", "BAJAJ-AUTO28MAR24FUT"),
        ("M&M", "M&M28MAR2420800CE", "M&M28MAR24FUT"),
    ],
)
def test_contracts_keep_the_name_of_their_underlying(underlying, option, future):
    assert svc._generate_option_symbol(underlying, "2024-03-28", 20800.0, "CE") == option
    assert svc._generate_future_symbol(underlying, "2024-03-28") == future


def test_a_half_strike_keeps_its_decimal():
    assert svc._generate_option_symbol("VEDL", "2024-04-25", 292.5, "CE") == "VEDL25APR24292.5CE"


@pytest.mark.parametrize("underlying", ["NIFTY", "BAJAJ-AUTO"])
def test_a_dhan_placeholder_gives_its_underlying_back(underlying):
    assert svc._placeholder_underlying(f"{underlying}-MONTH1-ATM-3-CE") == underlying


def test_weekly_expiries_are_told_by_their_month_not_by_the_weekday():
    tuesdays = ["2026-11-03", "2026-11-10", "2026-11-17", "2026-11-24", "2026-12-01", "2026-12-08"]
    assert svc._weekly_expiries(tuesdays) == set(tuesdays) - {"2026-11-24"}
    assert svc._weekly_expiries(["2026-10-27", "2026-11-24"]) == set()
    assert svc._weekly_expiries([]) == set()
    assert svc._weekly_expiries(["2027-02-16", "2027-02-23"]) == {"2027-02-16"}
    assert svc._weekly_expiries(["2027-02-09", "2027-02-16"]) == {"2027-02-09", "2027-02-16"}


@pytest.mark.parametrize("name", ["NIFTY", "NIFTYNXT50", "360ONE", "BAJAJ-AUTO"])
def test_an_expired_contract_is_known_as_one_whatever_its_name_holds(name):
    """Names with digits were not, so their kept candles were never served."""
    from services.history_service import _past_expiry

    assert _past_expiry(f"{name}28MAR2420800CE")
    assert _past_expiry(f"{name}28MAR24FUT")
    assert not _past_expiry(name)
