"""A Sandbox book with more legs than the broker prices at once is still priced by it.

Upstox prices at most 20 instruments in one request. On 1 January 2027 a book
past that turned every order's margin into the fallback, which charges a hedged
option as if it stood alone.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from sandbox.margin_basket import comparable_baskets
from sandbox.order_manager import OrderManager
from services.margin_service import max_margin_legs

LIMIT = 20
NEW_CALL = "NIFTY05JAN2725500CE"


def leg(symbol: str, quantity: int = 65, **fields: Any) -> dict[str, Any]:
    return {
        "exchange": "NFO",
        "symbol": symbol,
        "action": "SELL",
        "quantity": quantity,
        "product": "NRML",
        "pricetype": "MARKET",
        "price": 100.0,
        **fields,
    }


def puts(count: int, underlying: str = "NIFTY") -> list[dict[str, Any]]:
    """``count`` sold puts, each 65 larger than the one before it."""
    return [leg(f"{underlying}05JAN27{24000 + 50 * i}PE", 65 * (i + 1)) for i in range(count)]


def test_a_book_the_broker_takes_is_sent_whole() -> None:
    before = [*puts(18), leg("BANKNIFTY25JAN2758000CE")]
    after = [*before, leg(NEW_CALL)]
    assert len(after) == LIMIT
    assert comparable_baskets(before, after, LIMIT) == (before, after)


def test_a_broker_without_a_limit_is_sent_the_whole_book() -> None:
    before = puts(40)
    after = [*before, leg(NEW_CALL)]
    assert comparable_baskets(before, after, None) == (before, after)


def test_legs_of_another_underlying_are_left_out_first() -> None:
    nifty, bank = puts(8), [leg(p["symbol"], 9000) for p in puts(15, "BANKNIFTY")]
    before, after = comparable_baskets([*bank, *nifty], [*bank, *nifty, leg(NEW_CALL)], LIMIT)
    assert before == nifty
    assert after == [*nifty, leg(NEW_CALL)]


def test_past_the_limit_the_smallest_legs_are_left_out() -> None:
    """The large ones carry the risk: dropping a large hedge misprices the order most."""
    book = puts(25)
    before, after = comparable_baskets(book, [*book, leg(NEW_CALL)], LIMIT)
    assert before == book[6:]
    assert after == [*book[6:], leg(NEW_CALL)]
    assert len(after) == LIMIT


def test_a_leg_the_order_grows_stays_in_both_baskets_however_small() -> None:
    book = puts(25)
    grown = {**book[0], "quantity": 130}
    before, after = comparable_baskets(book, [grown, *book[1:]], LIMIT)
    assert before == [book[0], *book[6:]]
    assert after == [grown, *book[6:]]


def test_a_leg_the_order_closes_stays_in_the_basket_before_it() -> None:
    book = puts(25)
    before, after = comparable_baskets(book, book[1:], LIMIT)
    assert before == [book[0], *book[6:]]
    assert after == book[6:]


def test_one_contract_under_two_products_is_two_legs() -> None:
    book = puts(25)
    intraday = {**book[24], "product": "MIS", "quantity": 65}
    before, after = comparable_baskets([intraday, *book], [{**intraday, "quantity": 130}, *book], 3)
    assert before == [intraday, *book[23:]]
    assert after == [{**intraday, "quantity": 130}, *book[23:]]


def test_a_basket_order_longer_than_the_limit_is_sent_as_it_is() -> None:
    """Nothing in it can be left out, so the broker refuses it and the fallback prices it."""
    orders = puts(LIMIT + 1)
    assert comparable_baskets(puts(3, "BANKNIFTY"), [*puts(3, "BANKNIFTY"), *orders], LIMIT) == (
        [],
        orders,
    )


@pytest.mark.parametrize(
    ("broker", "limit"), [("upstox", LIMIT), ("zerodha", None), ("no_such_broker", None)]
)
def test_a_broker_names_its_own_limit(broker: str, limit: int | None) -> None:
    assert max_margin_legs(broker) == limit


@pytest.fixture
def upstox_book(monkeypatch: pytest.MonkeyPatch) -> tuple[OrderManager, list[int]]:
    """A Sandbox account holding 25 legs, and an Upstox that refuses more than 20."""
    asked: list[int] = []

    def price(positions: list, *_: object) -> tuple[bool, dict[str, Any], int]:
        asked.append(len(positions))
        if len(positions) > LIMIT:
            return False, {"message": "too many instruments"}, 400
        return True, {"data": {"total_margin_required": sum(p["quantity"] for p in positions)}}, 200

    monkeypatch.setattr("sandbox.order_manager.calculate_margin_with_auth", price)
    monkeypatch.setattr("sandbox.order_manager.get_config", lambda _key, default=None: default)
    manager = OrderManager.__new__(OrderManager)  # its __init__ opens a funds row
    manager.user_id = "margin_basket"
    monkeypatch.setattr(manager, "_get_broker_margin_context", lambda: ("token", "upstox", None))
    monkeypatch.setattr(manager, "_get_derivative_margin_positions", lambda: puts(25))
    return manager, asked


def test_an_order_on_a_long_book_is_priced_by_the_broker(
    upstox_book: tuple[OrderManager, list[int]],
) -> None:
    manager, asked = upstox_book
    margin, source, snapshot, _ = manager._price_opening(
        symbol=NEW_CALL,
        exchange="NFO",
        product="NRML",
        action="SELL",
        closing=0,
        opening=65,
        price=Decimal(100),
        price_type="MARKET",
    )
    assert (margin, source) == (Decimal("65.00"), "broker_api")
    assert asked == [LIMIT - 1, LIMIT]
    assert len(snapshot["projected_positions"]) == LIMIT


def test_a_basket_order_on_a_long_book_is_checked_by_the_broker(
    upstox_book: tuple[OrderManager, list[int]],
) -> None:
    manager, asked = upstox_book
    orders = [leg(NEW_CALL, 65, price=10), leg("NIFTY05JAN2726000CE", 130, price=5)]
    ok, reply, _ = manager.precheck_orders(orders)
    assert ok
    assert (reply["margin_source"], reply["required_margin"]) == ("broker_api", "195")
    assert asked == [LIMIT - 2, LIMIT]
