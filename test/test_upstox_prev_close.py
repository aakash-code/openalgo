"""Upstox's full quote: the previous close is the previous session's, never today's running
close, and the last trade says which session the rest of the quote belongs to."""

import pytest

from broker.upstox.api.data import BrokerData, _previous_close

# A real v2 answer: ohlc.close follows the last price intraday, net_change is right.
RUNNING = {"last_price": 293.5, "net_change": 7.5, "ohlc": {"open": 286.8, "close": 293.5}}


@pytest.mark.parametrize("v3_previous", [None, {}])
def test_net_change_gives_the_previous_close_when_v3_omits_it(v3_previous):
    assert _previous_close(RUNNING, v3_previous) == 286.0


def test_the_v3_previous_close_is_used_when_present():
    assert _previous_close(RUNNING, {"close": 285.4}) == 285.4


def test_a_zero_net_change_is_a_value_not_a_missing_one():
    flat = {"last_price": 100.0, "net_change": 0.0, "ohlc": {"close": 90.0}}
    assert _previous_close(flat, None) == 100.0


def test_the_day_close_is_used_before_the_market_opens():
    assert _previous_close({"last_price": 0, "ohlc": {"close": 286.0}}, None) == 286.0


@pytest.mark.parametrize("empty", [None, {}])
def test_nothing_usable_gives_zero(empty):
    assert _previous_close(empty, empty) == 0.0


def test_unreadable_numbers_fall_back_to_the_day_close():
    junk = {"last_price": "abc", "net_change": "x", "ohlc": {"close": 12}}
    assert _previous_close(junk, None) == 12.0


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        # As Upstox sends it (1-Jan-2027): NIFTY02FEB2725650PE, last traded the day before.
        ("1798709443000", 1798709443000),
        (1798709443000, 1798709443000),
        ("0", None),
        ("", None),
        (None, None),
    ],
)
def test_the_last_trade_is_passed_on_when_there_is_one(sent, kept):
    quote = {"last_price": 567.0, "volume": 0, "oi": 1430.0, "last_trade_time": sent}
    got = BrokerData.__new__(BrokerData)._quote_from_full_v3(quote)
    assert got.get("last_trade_time") == kept
    assert got["oi"] == 1430
