"""Today's candles of a share are asked for once for every TradeFinder check: no broker."""

import threading
import time
from datetime import date, datetime
from typing import Any

import pytest

from services import tf_directional_score_service as direction
from services import tf_first_candle_service as first
from services import tf_today_candles as shared

# 09:30 IST on the day the checks call today. From UTC's own date this was yesterday until
# 05:30 IST, and the checks found no candle of today.
NOW = int(datetime.fromisoformat(f"{date.today()}T04:00:00+00:00").timestamp())
ROWS = [
    {"timestamp": NOW, "open": 100.0, "high": 103.0, "low": 99.0, "close": 102.0},
    {"timestamp": NOW + 300, "open": 102.0, "high": 105.0, "low": 102.0, "close": 104.0},
]


@pytest.fixture
def broker(monkeypatch):
    shared._answers.clear()
    monkeypatch.setattr(shared.share_minutes, "_boards", {})
    calls: dict[str, Any] = {"asked": [], "ok": True}

    def history(**asked):
        calls["asked"].append(asked["symbol"])
        time.sleep(0.05)  # long enough for the other thread to arrive meanwhile
        return calls["ok"], {"data": [dict(r) for r in ROWS]}, 200

    monkeypatch.setattr(shared, "get_history", history)
    return calls


def test_two_checks_at_the_same_moment_cost_one_request(broker):
    together = threading.Barrier(2)
    got = {}

    def run(name, check):
        together.wait()
        got[name] = check("PNB", "NSE", "token", "upstox")

    threads = [
        threading.Thread(target=run, args=("first", first._compute_first_candle_range_pct)),
        threading.Thread(target=run, args=("direction", direction._compute_directional_score)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert broker["asked"] == ["PNB"]
    assert got["first"] == pytest.approx(4.0)
    assert got["direction"] == (100.0, "up", 0)


def test_another_share_is_asked_for_on_its_own(broker):
    shared.today_candles("PNB", "NSE", "token", "upstox")
    shared.today_candles("ABB", "NSE", "token", "upstox")
    assert broker["asked"] == ["PNB", "ABB"]


def test_a_refusal_is_not_kept(broker):
    broker["ok"] = False
    assert shared.today_candles("PNB", "NSE", "token", "upstox") is None
    broker["ok"] = True
    assert shared.today_candles("PNB", "NSE", "token", "upstox") == ROWS
    assert broker["asked"] == ["PNB", "PNB"]
