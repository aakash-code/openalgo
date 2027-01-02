"""The hosted ATM straddle strategy: no leg is ever left open and forgotten (fork).

A fake broker keeps positions and fills, refuses or delays orders; nothing
here reaches OpenAlgo or a broker.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SOURCE = (
    Path(__file__).resolve().parents[1]
    / "workspace"
    / "execution"
    / "straddle_vwap"
    / "straddle_vwap.py"
)
CE = "NIFTY05JAN2724000CE"
PE = "NIFTY05JAN2724000PE"


class Broker:
    """Positions by symbol. `outcome` maps (symbol, action) to a list of results,
    one per order: "complete", "rejected" or "late" (fills, never confirmed)."""

    def __init__(self, outcome: dict[tuple[str, str], list[str]] | None = None) -> None:
        self.held: dict[str, int] = {}
        self.outcome = outcome or {}
        self.orders: dict[str, str] = {}
        self.sent: list[tuple[str, str]] = []
        self.cancelled: list[str] = []
        self.price = 100.0

    def placesmartorder(self, **o: Any) -> dict[str, Any]:
        sym, held = o["symbol"], self.held.get(o["symbol"], 0)
        change = o["position_size"] - held
        if change == 0:
            return {"status": "success", "message": "Positions Already Matched."}
        side = "BUY" if change > 0 else "SELL"
        self.sent.append((sym, side))
        queue = self.outcome.get((sym, side), [])
        result = queue.pop(0) if queue else "complete"
        order_id = str(len(self.orders) + 1)
        self.orders[order_id] = result
        if result in ("complete", "late"):
            self.held[sym] = o["position_size"]
        return {"status": "success", "orderid": order_id}

    def orderstatus(self, order_id: str, strategy: str) -> dict[str, Any]:
        result = self.orders[order_id]
        status = "open" if result in ("late", "working") else result
        return {
            "status": "success",
            "data": {"order_status": status, "average_price": self.price},
        }

    def cancelorder(self, order_id: str, strategy: str) -> dict[str, Any]:
        self.cancelled.append(order_id)
        return {"status": "success"}

    def openposition(self, symbol: str, **_: Any) -> dict[str, Any]:
        return {"status": "success", "quantity": self.held.get(symbol, 0)}

    def positionbook(self) -> dict[str, Any]:
        rows = [
            {
                "symbol": s,
                "exchange": "NFO",
                "product": "NRML",
                "quantity": q,
                "average_price": self.price,
            }
            for s, q in self.held.items()
            if q
        ]
        return {"status": "success", "data": rows}

    def open_legs(self) -> dict[str, int]:
        return {s: q for s, q in self.held.items() if q}


@pytest.fixture
def strategy(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("straddle_vwap_under_test", SOURCE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # An order is confirmed on its first answer or not at all: no real waiting.
    real_confirm = module.confirm
    monkeypatch.setattr(
        module, "confirm", lambda c, n, oid, timeout=0.01: real_confirm(c, n, oid, 0.01)
    )
    return module


def run_day(
    strategy: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    broker: Broker,
    candles: list[tuple[float, float]],
    start: str = "09:20",
) -> None:
    """Run run_live over (straddle, vwap) candles, one a minute from `start`."""
    begin = datetime.strptime(f"2027-01-04 {start}", "%Y-%m-%d %H:%M").replace(tzinfo=strategy.IST)
    step = {"i": -1}

    def now() -> datetime:
        return begin + timedelta(minutes=max(step["i"], 0), seconds=5)

    def pause(_seconds: float) -> bool:
        step["i"] += 1
        return step["i"] >= len(candles)

    def leg(_client: Any, _symbol: str, _today: Any) -> tuple[float, float]:
        straddle, vwap = candles[step["i"]]
        broker.price = straddle / 2
        return straddle / 2, vwap / 2

    monkeypatch.setattr(strategy, "now_ist", now)
    monkeypatch.setattr(strategy, "connect", lambda: broker)
    monkeypatch.setattr(strategy, "check_connection", lambda _c: None)
    monkeypatch.setattr(strategy, "check_calendar", lambda _e: None)
    monkeypatch.setattr(strategy, "pick_expiry", lambda *_a, **_k: "05JAN27")
    monkeypatch.setattr(strategy, "instrument", lambda *_a: (65, 0.05))
    monkeypatch.setattr(strategy, "_spot", lambda _c: 24001.0)
    monkeypatch.setattr(strategy, "_leg_vwap", leg)
    # Only the candle wait ends the run; the order confirmation keeps its own.
    real_confirm_pause = strategy.pause
    monkeypatch.setattr(
        strategy, "pause", lambda s: pause(s) if s >= 1.0 else real_confirm_pause(0)
    )
    strategy.run_live()


BELOW, ABOVE = (200.0, 210.0), (220.0, 210.0)


def test_enters_below_vwap_and_exits_after_ten_minutes_above(strategy, monkeypatch):
    broker = Broker()
    run_day(strategy, monkeypatch, broker, [BELOW] + [ABOVE] * 9)
    assert broker.open_legs() == {CE: -65, PE: -65}
    broker = Broker()
    run_day(strategy, monkeypatch, broker, [BELOW] + [ABOVE] * 10)
    assert broker.open_legs() == {}


def test_a_put_that_fills_without_an_answer_is_kept_as_the_straddle(strategy, monkeypatch):
    broker = Broker({(PE, "SELL"): ["late"]})
    run_day(strategy, monkeypatch, broker, [BELOW])
    assert broker.open_legs() == {CE: -65, PE: -65}, "one leg was closed and the other forgotten"


def test_an_unfilled_put_order_is_cancelled_before_the_call_is_bought_back(strategy, monkeypatch):
    broker = Broker({(PE, "SELL"): ["working"]})
    run_day(strategy, monkeypatch, broker, [BELOW])
    assert broker.open_legs() == {}
    assert broker.cancelled == ["2"], "the put could still fill on its own"


def test_a_call_that_cannot_be_bought_back_is_retried_and_blocks_new_trades(strategy, monkeypatch):
    broker = Broker({(PE, "SELL"): ["rejected"], (CE, "BUY"): ["rejected", "rejected"]})
    run_day(strategy, monkeypatch, broker, [BELOW, BELOW])
    assert broker.open_legs() == {CE: -65}
    assert broker.sent.count((CE, "SELL")) == 1, "a new trade was opened over the loose leg"

    broker = Broker({(PE, "SELL"): ["rejected"], (CE, "BUY"): ["rejected"]})
    run_day(strategy, monkeypatch, broker, [BELOW, ABOVE])
    assert broker.open_legs() == {}, "the naked call was never closed"


def test_a_failed_exit_is_tried_again_on_the_next_candle(strategy, monkeypatch):
    broker = Broker({(PE, "BUY"): ["rejected"]})
    run_day(strategy, monkeypatch, broker, [BELOW] + [ABOVE] * 11)
    assert broker.open_legs() == {}, "the put waited another ten minutes"


def test_a_failed_day_limit_close_is_tried_again_and_ends_the_day(strategy, monkeypatch):
    crash = (400.0, 410.0)  # below VWAP, so only the loss limit can close it: 200 x 65
    broker = Broker({(CE, "BUY"): ["rejected"]})
    run_day(strategy, monkeypatch, broker, [BELOW, crash, crash, BELOW, BELOW])
    assert broker.open_legs() == {}, "the loss limit was never tried again"
    assert broker.sent.count((CE, "SELL")) == 1, "a new trade was opened after the day limit"


def test_square_off_is_retried_until_both_legs_are_closed(strategy, monkeypatch):
    broker = Broker({(CE, "BUY"): ["rejected"]})
    run_day(strategy, monkeypatch, broker, [BELOW] * 4, start="15:23")
    assert broker.open_legs() == {}


def test_a_stop_during_a_half_done_exit_finishes_it(strategy, monkeypatch):
    broker = Broker({(PE, "BUY"): ["rejected"]})
    run_day(strategy, monkeypatch, broker, [BELOW] + [ABOVE] * 10)
    assert broker.open_legs() == {}


def test_a_stop_with_no_exit_decided_keeps_the_straddle(strategy, monkeypatch):
    broker = Broker()
    run_day(strategy, monkeypatch, broker, [BELOW, BELOW])
    assert broker.open_legs() == {CE: -65, PE: -65}
