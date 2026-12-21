"""Vega Analysis reads StockMojo's lines first when asked to, and says so when it cannot."""

from datetime import date
from typing import Any

import pytest

from services import stockmojo_service as sm
from services import vega_analysis_service as vega

OWN_DATA: dict[str, Any] = {"underlying": "RELIANCE", "ce_impact": [0.0, 9.9]}


def _lines(day="2026-12-18"):
    return sm.VegaDay(
        times=[f"{day} 09:15:00", f"{day} 09:16:00"],
        call_change=[0.0, 0.5],
        put_change=[0.0, -0.5],
        future=[1250.0, 1251.0],
        atm=1250.0,
        avg_call=4.0,
        avg_put=3.0,
        expiry=date(2026, 12, 29),
        as_of=None,
    )


@pytest.fixture
def calls(tmp_path, monkeypatch):
    monkeypatch.setattr(vega, "RESULTS_DIR", str(tmp_path))
    seen: dict[str, Any] = {"own": 0, "stockmojo": []}

    def own(**kwargs):
        seen["own"] += 1
        return True, {"status": "success", "data": dict(OWN_DATA)}, 200

    def stockmojo(underlying, expiry, day, today, strike_mode="auto"):
        seen["stockmojo"].append((underlying, expiry, day))
        seen["mode"] = strike_mode
        answer = seen.get("answer", _lines())
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(vega, "_build_vega_analysis", own)
    monkeypatch.setattr(sm, "fetch_vega_day", stockmojo)
    monkeypatch.setenv("VEGA_SOURCE", "stockmojo_first")
    return seen


def _ask(**overrides):
    args = {
        "underlying": "RELIANCE",
        "exchange": "NFO",
        "expiry_date": "29DEC26",
        "interval": "1m",
        "api_key": "k",
        "method": "stockmojo",
    }
    args.update(overrides)
    return vega.get_vega_analysis(**args)


def test_stockmojo_lines_are_served_without_the_own_calculation(calls):
    ok, body, status = _ask()
    assert (ok, status) == (True, 200)
    assert body["data"]["source"] == "stockmojo"
    assert body["data"]["ce_impact"] == [0.0, 0.5]
    assert calls["own"] == 0
    assert calls["stockmojo"] == [("RELIANCE", date(2026, 12, 29), None)]


def test_unavailable_falls_back_and_says_why(calls):
    calls["answer"] = sm.StockMojoUnavailable("StockMojo did not answer in time.")
    ok, body, status = _ask()
    assert (ok, status) == (True, 200)
    assert body["data"]["source"] == "own"
    assert body["data"]["source_note"] == (
        "StockMojo did not answer in time. Showing OpenAlgo's own calculation."
    )
    assert body["data"]["ce_impact"] == [0.0, 9.9]
    assert calls["own"] == 1


def test_unexpected_failure_falls_back(calls):
    calls["answer"] = sm.VegaDay([], [], [], [], None, None, None, date(2026, 12, 29), None)
    ok, body, _ = _ask()
    assert ok and body["data"]["source"] == "own" and calls["own"] == 1
    assert "StockMojo" in body["data"]["source_note"]


def test_own_source_never_asks_stockmojo(calls, monkeypatch):
    monkeypatch.setenv("VEGA_SOURCE", "own")
    ok, body, _ = _ask()
    assert ok and body["data"]["source"] == "own" and "source_note" not in body["data"]
    assert calls["stockmojo"] == []


def test_other_readings_and_commodities_never_ask_stockmojo(calls):
    _ask(method="impact")
    _ask(underlying="CRUDEOIL", exchange="MCX", expiry_date="")
    assert calls["stockmojo"] == []
    assert calls["own"] == 2


def test_bad_interval_or_date_is_left_to_the_own_answer(calls):
    _ask(interval="2m")
    _ask(date="21-12-2026")
    assert calls["stockmojo"] == []
    assert calls["own"] == 2


def test_past_day_is_kept_apart_from_the_own_result(calls):
    calls["answer"] = sm.StockMojoUnavailable("StockMojo could not be reached.")
    own = _ask(date="2026-12-18")[1]
    assert own["data"]["source"] == "own" and calls["own"] == 1
    # StockMojo answers later: its lines are served, not the own result kept for that day.
    calls["answer"] = _lines()
    first = _ask(date="2026-12-18")[1]
    assert first["data"]["source"] == "stockmojo"
    # And kept: asked again, nobody is asked.
    calls["answer"] = sm.StockMojoUnavailable("not asked again")
    again = _ask(date="2026-12-18")[1]
    assert again == first
    assert len(calls["stockmojo"]) == 2 and calls["own"] == 1
    assert calls["stockmojo"][0][2] == date(2026, 12, 18)


def test_fixed_strikes_choice_reaches_stockmojo(calls):
    _ask(strike_mode="fixed")
    assert calls["mode"] == "fixed"
    _ask(strike_mode="auto")
    assert calls["mode"] == "auto"
