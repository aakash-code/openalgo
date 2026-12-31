"""Option Simulator: the day block, fills' charges, sessions, and no order path."""

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from services import simulator_service as svc

DAY = date(2025, 6, 12)


def _rows():
    start = svc.session_start(DAY)
    idx = [(start + m * 60, 24000 + m) for m in range(svc.MINUTES)]
    opt = []
    for k in (23900, 23950, 24000, 24050, 24100):
        for m in (0, 1, 5):
            opt.append((f"NIFTY19JUN25{k}CE", start + m * 60, max(24100 - k, 0) / 2 + 60))
            opt.append((f"NIFTY19JUN25{k}PE", start + m * 60, max(k - 23900, 0) / 2 + 60))
        opt.append((f"NIFTY26JUN25{k}CE", start, 120.0))
        opt.append((f"NIFTY03JUL25{k}CE", start, 150.0))
    opt.append(("NIFTY05JUN25{24000}CE", start, 1.0))  # expired / unparseable
    opt.append(("NIFTY19JUN2530000CE", start, 0.05))  # far outside the window
    return idx, opt


def test_block_keeps_two_nearest_expiries_and_near_strikes():
    idx, opt = _rows()
    b = svc.build_block(DAY, idx, opt)
    assert [e["code"] for e in b["expiries"]] == ["19JUN25", "26JUN25"]
    e = b["expiries"][0]
    assert 30000 not in e["strikes"]
    assert e["strikes"] == [23900, 23950, 24000, 24050, 24100]
    assert e["lot_size"] == 75


def test_untraded_minutes_stay_null_so_the_page_can_show_staleness():
    idx, opt = _rows()
    e = svc.build_block(DAY, idx, opt)["expiries"][0]
    row = e["ce"]["close"][e["strikes"].index(24000)]
    assert row[0] is not None and row[1] is not None
    assert row[2] is None and row[3] is None and row[5] is not None


def test_iv_and_delta_present_and_carried():
    idx, opt = _rows()
    e = svc.build_block(DAY, idx, opt)["expiries"][0]
    j = e["strikes"].index(24000)
    assert e["ce"]["iv"][j][0] and 0 < e["ce"]["delta"][j][0] < 1
    assert -1 < e["pe"]["delta"][j][0] < 0
    assert e["ce"]["iv"][j][2] is not None  # IV carries on from the last traded price


def test_lot_sizes_follow_revisions():
    assert svc.lot_size_for(date(2021, 6, 24)) == 75
    assert svc.lot_size_for(date(2023, 6, 29)) == 50
    assert svc.lot_size_for(date(2024, 6, 27)) == 25
    assert svc.lot_size_for(date(2025, 6, 26)) == 75
    assert svc.lot_size_for(date(2026, 6, 30)) == 65


def test_parity_forward_uses_strike_nearest_spot():
    assert svc.parity_forward([100, 110], [12, 5], [2, 4], 109) == 111
    assert svc.parity_forward([100], [None], [2], 100) is None


def test_charges_refuse_bad_fills():
    with pytest.raises(svc.SimulatorError):
        svc.charges_for("HOLD", 100, 75)
    with pytest.raises(svc.SimulatorError):
        svc.charges_for("BUY", 100, 0)


def test_a_fill_is_charged_from_the_sandbox_plan(monkeypatch):
    from sandbox import charge_manager

    plan = (True, Decimal("20"), Decimal("0"))
    monkeypatch.setattr(charge_manager, "brokerage_plan", lambda segment: plan)
    charged = svc.charges_for("BUY", 100, 75)
    assert charged["enabled"] is True
    assert 23.6 < charged["total"] < 40  # brokerage and its GST, then the exchange's own lines


def test_sessions_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "_sessions_path", lambda: tmp_path / "s.json")
    saved = svc.save_session({"date": "2025-06-12", "legs": [{"a": 1}], "pnl": 120.5})
    assert svc.load_session(saved["id"])["legs"] == [{"a": 1}]
    assert svc.list_sessions()[0]["pnl"] == 120.5
    svc.delete_session(saved["id"])
    with pytest.raises(svc.SimulatorError):
        svc.load_session(saved["id"])


def test_no_order_path_is_imported():
    root = Path(__file__).resolve().parent.parent
    for f in ("services/simulator_service.py", "blueprints/simulator.py"):
        tree = ast.parse((root / f).read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
        joined = " ".join(names)
        for banned in (
            "place_order",
            "order_router",
            "smart_order",
            "basket_order",
            "sandbox_service",
        ):
            assert banned not in joined, f"{f} imports {banned}"


def test_margin_short_blocks_span_long_blocks_premium(monkeypatch):
    import database.sandbox_db as sdb

    monkeypatch.setattr(sdb, "get_config", lambda key, default=None: default)
    m = svc.margin_for(25000, [{"action": "SELL", "quantity": 75, "price": 100}])
    assert m["total"] == round(0.18 * 25000 * 75, 2)
    m = svc.margin_for(25000, [{"action": "BUY", "quantity": 75, "price": 100}])
    assert m["total"] == 7500
    with pytest.raises(svc.SimulatorError):
        svc.margin_for(0, [])
