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


def test_a_day_the_broker_does_not_have_now_is_asked_for_again(monkeypatch):
    # 23-Dec-2026, 01:20: Upstox answered 22-Dec with success and no candles at all.
    calls = []

    def empty(symbol, exchange, interval, start, end, **_):
        calls.append(symbol)
        return True, {"status": "success", "data": []}, 200

    monkeypatch.setattr(hs, "get_history", empty)
    monkeypatch.setattr("services.strict_history.published", lambda day: False)
    for _ in range(2):
        store.stored_history(
            "NIFTY01DEC2630000CE", "NFO", "1m", "2026-11-27", "2026-11-27", background=True
        )
    assert len(calls) == 2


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


# ------------------------------------------------------------------- limits


def _put(symbol, exchange, day, n=3):
    import pandas as pd

    hdb.upsert_market_data(pd.DataFrame(candles(day, n)), symbol, exchange, "1m")


def _rows(symbol, exchange, day):
    lo, hi = store._epoch_range(day, day)
    df = hdb.get_ohlcv(symbol, exchange, "1m", lo, hi)
    return 0 if df is None else len(df)


def test_old_days_the_store_added_are_deleted_and_nothing_else(monkeypatch):
    monkeypatch.setenv("OPTIONS_STORE_KEEP_DAYS", "10")
    old, recent = date(2026, 10, 1), date(2026, 11, 27)
    _put("NIFTY01DEC2625800CE", "NFO", old)
    _put("NIFTY01DEC2625800CE", "NFO", recent)
    store._mark_owned([("NIFTY01DEC2625800CE", "NFO")], [old, recent])
    # A trader's own Historify download of the same contract and day: never touched.
    _put("NIFTY01DEC2626000CE", "NFO", old)
    out = store.prune(today=date(2026, 11, 30))
    assert out["expired_rows"] == 3
    assert _rows("NIFTY01DEC2625800CE", "NFO", old) == 0
    assert _rows("NIFTY01DEC2625800CE", "NFO", recent) == 3
    assert _rows("NIFTY01DEC2626000CE", "NFO", old) == 3


def test_over_the_size_cap_the_oldest_stored_days_go_first(monkeypatch):
    monkeypatch.setenv("OPTIONS_STORE_KEEP_DAYS", "3650")
    days = [date(2026, 11, 25), date(2026, 11, 26), date(2026, 11, 27)]
    for d in days:
        _put("BHEL", "NSE", d)
    store._mark_owned([("BHEL", "NSE")], days)
    # 100 MB a day against a 150 MB cap, in a file that does not shrink as rows are
    # deleted: measured again after each delete, the limit went on to erase every day.
    monkeypatch.setenv("OPTIONS_STORE_MAX_MB", "150")
    monkeypatch.setattr(store.os.path, "getsize", lambda path: 300_000_000)
    store.prune(today=date(2026, 11, 30))
    assert [_rows("BHEL", "NSE", d) for d in days] == [0, 0, 3]


def test_a_broker_miss_stored_by_the_read_path_is_owned(broker):
    store.stored_history("BHEL", "NSE", "1m", "2026-11-27", "2026-11-27")
    with hdb.get_connection() as conn:
        owned = conn.execute("SELECT symbol, exchange, day FROM options_store_days").fetchall()
    assert owned == [("BHEL", "NSE", DAY)]


def test_the_nightly_fill_covers_only_the_listed_underlyings(monkeypatch):
    import services.oi_flow_recorder_service as rec

    monkeypatch.setattr(rec, "configured_underlyings", lambda: [("NIFTY", "NSE_INDEX")])
    monkeypatch.setattr(rec, "recorded_underlyings", lambda: [("NIFTY", "NSE_INDEX"), ("BHEL", "NSE")])
    store.note_underlying("LUPIN", "NSE")
    monkeypatch.delenv("OPTIONS_STORE_UNDERLYINGS", raising=False)
    monkeypatch.delenv("OPTIONS_STORE_INCLUDE_CHARTED", raising=False)
    assert store._underlyings() == [("NIFTY", "NSE_INDEX")]
    monkeypatch.setenv("OPTIONS_STORE_UNDERLYINGS", "SENSEX:BSE_INDEX")
    assert store._underlyings() == [("SENSEX", "BSE_INDEX")]
    monkeypatch.setenv("OPTIONS_STORE_INCLUDE_CHARTED", "true")
    assert [u for u, _ in store._underlyings()] == ["SENSEX", "NIFTY", "BHEL", "LUPIN"]


def test_the_nightly_fill_is_capped_nearest_the_money_first(monkeypatch):
    import services.historify_service as hsvc

    monkeypatch.setattr(store, "_underlyings", lambda: [("NIFTY", "NSE_INDEX"), ("BHEL", "NSE")])
    contracts = {
        "NIFTY": [{"symbol": "NIFTY", "exchange": "NSE_INDEX"}]
        + [{"symbol": f"N{k}", "exchange": "NFO", "atm_gap": k} for k in range(5)],
        "BHEL": [{"symbol": "BHEL", "exchange": "NSE"}]
        + [{"symbol": f"B{k}", "exchange": "NFO", "atm_gap": k} for k in range(5)],
    }
    monkeypatch.setattr(store, "_contracts", lambda u, q, k: contracts[u])
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")
    sent = {}

    def job(kind, symbols, *a, **k):
        sent["symbols"] = [s["symbol"] for s in symbols]
        return True, {"job_id": "j"}, 200

    monkeypatch.setattr(hsvc, "create_and_start_job", job)
    monkeypatch.setenv("OPTIONS_STORE_MAX_CONTRACTS", "10")
    assert store.run_nightly(DAY) == "j"
    assert sent["symbols"][:2] == ["NIFTY", "BHEL"]
    assert sorted(sent["symbols"][2:]) == sorted(["N0", "B0", "N1", "B1", "N2", "B2", "N3", "B3"])


def test_the_nightly_fill_does_not_claim_a_day_the_trader_downloaded(monkeypatch):
    import services.historify_service as hsvc

    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "key")
    monkeypatch.setattr(store, "_underlyings", lambda: [("BHEL", "NSE")])
    both = [{"symbol": "BHEL", "exchange": "NSE"}, {"symbol": "PNB", "exchange": "NSE"}]
    monkeypatch.setattr(store, "_contracts", lambda *_: both)
    monkeypatch.setattr(hsvc, "create_and_start_job", lambda *_, **__: (True, {"job_id": "j"}, 200))
    _put("BHEL", "NSE", DAY)
    assert store.run_nightly(DAY) == "j"
    with hdb.get_connection() as conn:
        owned = conn.execute("SELECT symbol FROM options_store_days").fetchall()
    assert owned == [("PNB",)]


# ------------------------------------------------------ answer first, write later


@pytest.fixture
def one_day(monkeypatch):
    asked = []

    def answer(symbol, exchange, day):
        asked.append(symbol)
        return True, {"status": "success", "data": candles(day)}, 200

    monkeypatch.setattr("services.strict_history.one_day", answer)
    monkeypatch.setattr(store, "_pending", {})
    monkeypatch.setattr(store, "QUIET_SECONDS", 0.0)
    started = []
    monkeypatch.setattr(store._WRITER, "submit", lambda job: started.append(job))
    monkeypatch.setattr(store, "_draining", False)
    # A test of the app's shutdown, run before this one, leaves the writer stopped.
    monkeypatch.setattr(store, "_stopping", False)
    return asked, started


def read(symbol="PNB29DEC26140CE", day="2026-11-27"):
    return store.stored_history(symbol, "NFO", "1m", day, day)


def test_a_day_is_answered_before_it_is_written_and_asked_for_once(one_day):
    asked, started = one_day
    day = date(2026, 11, 27)
    first = read()
    assert [r["close"] for r in first[1]["data"]] == [10.5, 11.5, 12.5]
    assert not store.holds_day("PNB29DEC26140CE", "NFO", day)
    assert read() == first
    read("PNB29DEC26140PE")
    assert asked == ["PNB29DEC26140CE", "PNB29DEC26140PE"]
    assert len(started) == 1  # one writer, however many contracts wait
    started[0]()
    assert store._pending == {}
    assert store.holds_day("PNB29DEC26140CE", "NFO", day)
    assert [r["close"] for r in read()[1]["data"]] == [10.5, 11.5, 12.5]
    assert len(asked) == 2
    read("PNB29DEC26145CE")
    assert len(started) == 2  # the next chart starts the writer again


def test_the_writer_waits_while_a_chart_is_being_read(one_day, monkeypatch, module_sleep):
    _, started = one_day
    read()
    monkeypatch.setattr(store, "QUIET_SECONDS", 60.0)
    pauses = []

    def pause(seconds):
        pauses.append(len(store._pending))
        monkeypatch.setattr(store, "QUIET_SECONDS", 0.0)

    module_sleep(store, pause)
    started[0]()
    assert pauses == [1]
    assert store._pending == {}


def test_a_full_queue_still_answers_and_a_shutdown_ends_the_writer(one_day, monkeypatch):
    _, started = one_day
    monkeypatch.setattr(store, "MAX_PENDING", 1)
    read()
    assert read("PNB29DEC26140PE")[0] is True
    assert len(store._pending) == 1
    monkeypatch.setattr(store, "_stopping", True)
    started[0]()
    assert len(store._pending) == 1


def test_a_day_without_trades_is_remembered_across_a_restart(broker):
    day = date(2026, 11, 27)
    assert not store.traded_nothing("X29DEC26100CE", "NFO", day)
    store.mark_traded_nothing("X29DEC26100CE", "NFO", day)
    store._empty_days.clear()
    ok, body, _ = store.stored_history("X29DEC26100CE", "NFO", "1m", str(day), str(day))
    assert (ok, body["data"], broker) == (True, [], [])
    store._empty_days.clear()
    store._forget_empty_days(date(2026, 11, 28))
    assert not store.traded_nothing("X29DEC26100CE", "NFO", day)
