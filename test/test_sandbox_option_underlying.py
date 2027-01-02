"""The price a Sandbox option sale's margin is worked out on: no broker."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from sandbox import execution_engine
from sandbox.fund_manager import FundManager


@pytest.mark.parametrize(
    ("option", "exchange", "asked"),
    [
        ("NIFTY29DEC2624000CE", "NFO", ("NIFTY", "NSE_INDEX")),
        ("SENSEX31DEC2680000PE", "BFO", ("SENSEX", "BSE_INDEX")),
        ("PNB29DEC26140CE", "NFO", ("PNB", "NSE")),
    ],
)
def test_the_underlying_is_asked_for_where_it_is_quoted(monkeypatch, option, exchange, asked):
    calls = []

    class Engine:
        def _fetch_quote(self, symbol, venue):
            calls.append((symbol, venue))
            return {"ltp": 25950.5} if (symbol, venue) == asked else None

    monkeypatch.setattr(execution_engine, "ExecutionEngine", Engine)
    monkeypatch.setattr("database.token_db.get_token", lambda name, venue: "1")
    row = SimpleNamespace(name="PUNJAB NATIONAL BANK" if "PNB" in option else asked[0])
    manager = FundManager.__new__(FundManager)
    assert manager._get_underlying_price(option, exchange, row) == Decimal("25950.5")
    assert calls == [asked]
