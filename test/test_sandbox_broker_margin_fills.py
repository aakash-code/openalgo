"""Broker-priced margin, from the order through its fill to the close.

The broker is asked once, when the order is placed. A fill or a change of the
order holds the database write lock, so neither may ask it again.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest
from sandbox_ledger import FUTURE, OPTION, Ledger, close_account, fill_order, open_account
from test_gthread_sandbox_support import run_in_thread

USER = "sandbox_broker_margin"
NFO = {"exchange": "NFO", "product": "NRML"}


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[Ledger]:
    open_account(monkeypatch, USER)
    yield Ledger(USER)
    close_account()


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[list[dict[str, Any]]]:
    """A broker that wants 7 a unit for a long and 11 for a short, and records what it is asked."""
    from sandbox.order_manager import OrderManager

    calls: list[list[dict[str, Any]]] = []

    def price(_self: OrderManager, positions: list[dict[str, Any]]) -> tuple[Decimal, str]:
        calls.append(positions)
        rate = {"BUY": 7, "SELL": 11}
        return Decimal(sum(rate[p["action"]] * p["quantity"] for p in positions)), "ok"

    monkeypatch.setattr(OrderManager, "_calculate_broker_margin_for_positions", price)
    return calls


def fill(orderid: str, price: int) -> None:
    run_in_thread(lambda: fill_order(orderid, Decimal(price)))


def test_a_position_holds_the_broker_margin_until_it_closes(ledger: Ledger, asked: list) -> None:
    ledger.trade("SELL", 10, 100, symbol=OPTION, **NFO)
    assert ledger.position(OPTION) == (-10, Decimal("110.00"))
    ledger.assert_books(used="110.00")

    ledger.trade("BUY", 4, 100, symbol=OPTION, **NFO)
    ledger.assert_books(used="66.00")
    ledger.trade("BUY", 6, 100, symbol=OPTION, **NFO)
    ledger.assert_books(used="0.00")


def test_a_fill_and_a_change_never_ask_the_broker(ledger: Ledger, asked: list) -> None:
    resting = ledger.place("SELL", 10, 120, ltp=100, symbol=OPTION, **NFO)
    asked_to_place = len(asked)
    assert asked_to_place == 2

    ok, response, _ = ledger.modify(resting, quantity=20)
    assert ok, response
    ledger.assert_books(used="220.00")
    fill(resting, 120)
    ledger.assert_books(used="220.00")
    assert len(asked) == asked_to_place


def test_a_reversal_is_priced_without_the_position_it_closes(ledger: Ledger, asked: list) -> None:
    ledger.trade("BUY", 10, 100, symbol=FUTURE, **NFO)
    ledger.assert_books(used="70.00")
    ledger.trade("SELL", 15, 100, symbol=FUTURE, **NFO)
    assert ledger.position(FUTURE) == (-5, Decimal("55.00"))
    ledger.assert_books(used="55.00")


def test_an_order_that_opens_less_by_the_time_it_fills_holds_less(
    ledger: Ledger, asked: list
) -> None:
    resting = ledger.place("SELL", 10, 120, ltp=100, symbol=FUTURE, **NFO)
    ledger.trade("BUY", 4, 100, symbol=FUTURE, **NFO)
    fill(resting, 120)
    assert ledger.position(FUTURE) == (-6, Decimal("66.00"))
    ledger.assert_books(used="66.00", realized="80.00")


def test_a_closing_order_left_without_its_position_still_holds_margin(
    ledger: Ledger, asked: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sandbox.fund_manager import FundManager

    ledger.trade("BUY", 10, 100, symbol=OPTION, **NFO)
    resting = ledger.place("SELL", 10, 120, ltp=100, symbol=OPTION, **NFO)
    ledger.trade("SELL", 10, 100, symbol=OPTION, **NFO)
    ledger.assert_books(used="0.00")

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("a fill asked for a live price")

    monkeypatch.setattr(FundManager, "_try_broker_margin_api", refuse)
    monkeypatch.setattr(FundManager, "_get_underlying_price", refuse)
    before = len(asked)
    fill(resting, 120)
    quantity, margin = ledger.position(OPTION)
    assert quantity == -10
    assert margin > 0
    ledger.assert_books(used=str(margin))
    assert len(asked) == before


def test_the_fallback_price_of_a_sold_option_is_kept_through_its_fill(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sandbox.fund_manager import FundManager
    from sandbox.order_manager import OrderManager

    def down(*_: object) -> tuple[None, str]:
        return None, "broker down"

    prices: Iterator[Decimal] = iter([Decimal("900.00")])
    one_answer: Callable[..., Decimal] = lambda *_: next(prices)  # noqa: E731 (a fake)
    monkeypatch.setattr(OrderManager, "_calculate_broker_margin_for_positions", down)
    monkeypatch.setattr(FundManager, "_try_broker_margin_api", one_answer)
    ledger.trade("SELL", 10, 100, symbol=OPTION, **NFO)
    assert ledger.position(OPTION) == (-10, Decimal("900.00"))
    ledger.assert_books(used="900.00")
