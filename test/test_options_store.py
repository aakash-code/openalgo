"""The options store read path: past days local, the broker only on a miss, once."""

import threading
from datetime import date, datetime, timedelta

import pytest

import database.historify_db as hdb
import services.history_service as hs
import services.options_store_service as store

IST = store.IST
DAY = date(2026, 11, 27)  # a Friday


def candles(day: date, n: int = 3, oi: int = 1000):
    base = int(datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST).timestamp())
    return [
        {
            "timestamp": base + 60 * i,
            "open": 10.0 + i,
            "high": 11.0 + i,
            "low": 9.0 + i,
            "close": 10.5 + i,
            "volume": 5,
            "oi": oi + i,
        }
        for i in range(n)
    ]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(hdb, "HISTORIFY_DB_PATH", str(tmp_path / "historify.duckdb"))
    hdb.init_database()
    monkeypatch.setenv("OPTIONS_STORE_ENABLED", "true")
    monkeypatch.setattr(store, "today_ist", lambda: date(2026, 11, 30))
    store._empty_days.clear()
    yield


@pytest.fixture
def broker(monkeypatch):
    calls = []

    def get_history(symbol, exchange, interval, start, end, api_key=None, background=False, **_):
        calls.append((symbol, interval, start, end))
        d = date.fromisoformat(start)
        rows = []
        while d <= date.fromisoformat(end):
            if d.weekday() < 5:
                rows += candles(d)
            d += timedelta(days=1)
        return True, {"status": "success", "data": rows}, 200

    monkeypatch.setattr(hs, "get_history", get_history)
    return calls


def test_a_past_day_comes_from_the_broker_once_then_from_the_store(broker):
    first = store.stored_history("NIFTY01DEC2625800CE", "NFO", "1m", "2026-11-27", "2026-11-27")
    assert first[0] and len(first[1]["data"]) == 3
    assert first[1]["data"][0]["oi"] == 1000
    second = store.stored_history("NIFTY01DEC2625800CE", "NFO", "1m", "2026-11-27", "2026-11-27")
    assert second[1]["data"] == first[1]["data"]
    assert len(broker) == 1  # the second read was local


def test_a_coarser_interval_is_built_from_the_stored_minutes(broker):
    store.stored_history("BHEL", "NSE", "1m", "2026-11-27", "2026-11-27")
    five = store.stored_history("BHEL", "NSE", "5m", "2026-11-27", "2026-11-27")
    assert five[0] and len(five[1]["data"]) == 1
    assert len(broker) == 1


def test_today_and_long_ranges_are_left_to_the_broker(broker):
    assert store.stored_history("BHEL", "NSE", "1m", "2026-11-30", "2026-11-30") is None
    assert store.stored_history("BHEL", "NSE", "1m", "2026-08-01", "2026-11-27") is None
    assert store.stored_history("BHEL", "NSE", "D", "2026-11-20", "2026-11-27") is None
    assert broker == []


def test_the_store_off_answers_nothing(broker, monkeypatch):
    monkeypatch.setenv("OPTIONS_STORE_ENABLED", "false")
    assert store.stored_history("BHEL", "NSE", "1m", "2026-11-27", "2026-11-27") is None
    assert broker == []


def test_a_contract_that_never_traded_is_not_asked_for_again(monkeypatch):
    calls = []

    def empty(symbol, exchange, interval, start, end, **_):
        calls.append(symbol)
        return True, {"status": "success", "data": []}, 200

    monkeypatch.setattr(hs, "get_history", empty)
    for _ in range(3):
        ok, body, _ = store.stored_history(
            "NIFTY01DEC2630000CE", "NFO", "1m", "2026-11-27", "2026-11-27"
        )
        assert ok and body["data"] == []
    assert len(calls) == 1


def test_two_callers_at_once_make_one_broker_request(monkeypatch):
    # Both callers start before either can finish: the broker stand-in holds
    # each request until a second one arrives or a second has passed. Without
    # the per-contract lock both reach the broker; with it the second waits at
    # the lock and then reads what the first one stored.
    calls = []
    lock = threading.Lock()
    second = threading.Event()

    def slow(symbol, exchange, interval, start, end, **_):
        with lock:
            calls.append(symbol)
            if len(calls) >= 2:
                second.set()
        second.wait(1.0)
        return True, {"status": "success", "data": candles(DAY)}, 200

    monkeypatch.setattr(hs, "get_history", slow)
    results = []
    gate = threading.Barrier(2)

    def ask():
        gate.wait(5)
        results.append(store.stored_history("BHEL", "NSE", "1m", "2026-11-27", "2026-11-27"))

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(calls) == 1
    assert len(results) == 2 and all(r and r[0] and len(r[1]["data"]) == 3 for r in results)


def test_get_history_uses_the_store_only_when_asked(monkeypatch):
    seen = []
    monkeypatch.setattr(
        store,
        "stored_history",
        lambda *a, **k: seen.append(a) or (True, {"data": [], "source": "store"}, 200),
    )
    monkeypatch.delenv("HISTORY_PREFER_STORE", raising=False)
    # Without the option the broker path runs (it fails here with no broker: that is fine).
    try:
        hs.get_history("BHEL", "NSE", "1m", "2026-11-27", "2026-11-27", api_key="nokey")
    except Exception:
        pass
    assert seen == []
    monkeypatch.setenv("HISTORY_PREFER_STORE", "true")
    ok, body, _ = hs.get_history("BHEL", "NSE", "1m", "2026-11-27", "2026-11-27", api_key="nokey")
    assert ok and body["source"] == "store" and len(seen) == 1
