"""The OI Flow recorder and its database, with the broker replaced by fakes.

What has to hold: a minute is recorded only inside the session, one failed
call never stops the beat, a minute stored twice stays one row, and a backfill
fills gaps without overwriting what the live recorder caught.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

import database.oi_flow_db as db
import services.oi_flow_recorder_service as rec

IST = ZoneInfo("Asia/Kolkata")
FRIDAY_1031 = datetime(2026, 10, 16, 10, 31, 5, tzinfo=IST)


def _default_calendar(day, exchange):
    """The platform's default hours on weekdays, shut at weekends: no database needed."""
    from datetime import time

    from database.market_calendar_db import DEFAULT_MARKET_TIMINGS

    if day.weekday() >= 5:
        return None
    t = DEFAULT_MARKET_TIMINGS[exchange]
    as_time = lambda ms: time(ms // 3_600_000, ms // 60_000 % 60)  # noqa: E731
    return as_time(t["start_offset"]), as_time(t["end_offset"])


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OI_FLOW_DATABASE_PATH", str(tmp_path / "oi_flow.duckdb"))
    monkeypatch.setenv("OI_FLOW_UNDERLYINGS", "NIFTY:NSE_INDEX")
    monkeypatch.setenv("OI_FLOW_STRIKES_AROUND_ATM", "1")
    # A past day reads the options store first, which is the operator's own
    # Historify: on a machine holding 16-Oct-2026 the rebuild read real open
    # interest instead of the fake broker's, and on a miss it would keep the
    # fake candles there.
    monkeypatch.setenv("OPTIONS_STORE_ENABLED", "false")
    monkeypatch.setattr(rec, "_api_key", lambda: "k")
    rec._expiry_cache.clear()
    rec._gap_tries.clear()
    rec._sessions.clear()
    rec._previous_last.clear()
    monkeypatch.setattr(rec, "_calendar_window", _default_calendar)
    monkeypatch.setattr(rec, "_gap_day", None)
    monkeypatch.setattr(rec, "FILL_REST_SECONDS", 0)
    db.init_oi_flow_database()
    yield


AFTER_CLOSE = datetime(2026, 10, 16, 15, 50, 35, tzinfo=IST)


def chain(oi_ce=1_000_000, oi_pe=800_000, ltp=100.0):
    return {
        "underlying_ltp": 23110.0,
        "chain": [
            {
                "strike": k,
                "ce": {
                    "symbol": f"NIFTY19OCT26{k}CE",
                    "oi": oi_ce,
                    "ltp": ltp,
                    "volume": 10,
                    "lotsize": 65,
                },
                "pe": {
                    "symbol": f"NIFTY19OCT26{k}PE",
                    "oi": oi_pe,
                    "ltp": ltp,
                    "volume": 10,
                    "lotsize": 65,
                },
            }
            for k in (23050, 23100, 23150)
        ],
    }


@pytest.fixture
def fake_broker(monkeypatch):
    calls = {"expiry": 0, "chain": 0, "history": []}

    def get_expiry_dates(symbol, exchange, instrumenttype, api_key=None):
        calls["expiry"] += 1
        assert (symbol, exchange, instrumenttype) == ("NIFTY", "NFO", "options")
        return True, {"status": "success", "data": ["19-OCT-26", "27-OCT-26"]}, 200

    def get_option_chain(
        underlying, exchange, expiry, strike_count, api_key, with_quotes=True, **_
    ):
        calls["chain"] += 1
        assert (underlying, exchange, expiry, strike_count) == ("NIFTY", "NSE_INDEX", "19OCT26", 1)
        return True, chain(), 200

    import services.expiry_service as es
    import services.history_service as hs
    import services.option_chain_service as ocs

    monkeypatch.setattr(es, "get_expiry_dates", get_expiry_dates)
    monkeypatch.setattr(ocs, "get_option_chain", get_option_chain)

    def get_history(symbol, exchange, interval, start, end, api_key=None, background=False, **_):
        calls["history"].append((symbol, background))
        base = int(datetime(2026, 10, 16, 9, 15, tzinfo=IST).timestamp())
        return (
            True,
            {
                "data": [
                    {
                        "timestamp": base + 60 * i,
                        "close": 90.0 + i,
                        "oi": 500_000 + 1000 * i,
                        "volume": 5,
                    }
                    for i in range(3)
                ]
            },
            200,
        )

    monkeypatch.setattr(hs, "get_history", get_history)
    return calls


def test_a_minute_records_every_contract_in_the_window(fake_broker):
    assert rec.record_once(FRIDAY_1031) == 6
    rows = db.load_day("NIFTY", "19OCT26", date(2026, 10, 16))
    assert len(rows) == 6
    assert {r["sample_time"] for r in rows} == {datetime(2026, 10, 16, 10, 31)}
    ce = next(r for r in rows if r["symbol"] == "NIFTY19OCT2623100CE")
    assert (
        ce["side"],
        ce["strike"],
        ce["oi"],
        ce["spot"],
        ce["lot_size"],
        ce["source"],
        ce["exchange"],
    ) == ("CE", 23100.0, 1_000_000, 23110.0, 65, "live", "NFO")


@pytest.mark.parametrize(
    "when",
    [
        datetime(2026, 10, 16, 9, 14, 5, tzinfo=IST),
        datetime(2026, 10, 16, 15, 46, 5, tzinfo=IST),  # F&O closes 15:45
        datetime(2026, 10, 17, 10, 31, 5, tzinfo=IST),  # Saturday
    ],
)
def test_nothing_is_recorded_outside_the_session(fake_broker, when):
    assert rec.record_once(when) == 0
    assert fake_broker["chain"] == 0


def test_the_same_minute_twice_is_one_row_and_the_expiry_is_asked_once(fake_broker):
    rec.record_once(FRIDAY_1031)
    rec.record_once(FRIDAY_1031)
    assert len(db.load_day("NIFTY", "19OCT26", date(2026, 10, 16))) == 6
    assert fake_broker["expiry"] == 1


def test_a_failed_minute_never_raises(monkeypatch, fake_broker):
    import services.option_chain_service as ocs

    def boom(*a, **k):
        raise RuntimeError("broker down")

    monkeypatch.setattr(ocs, "get_option_chain", boom)
    assert rec.record_once(FRIDAY_1031) == 0


def test_backfill_fills_gaps_from_history_without_overwriting_live_minutes(fake_broker):
    # The live recorder caught 09:16 with its own numbers.
    live = rec.chain_samples(
        chain(oi_ce=777), "NIFTY", "NSE_INDEX", "19OCT26", datetime(2026, 10, 16, 9, 16), "live"
    )
    db.insert_samples(live)
    rec.backfill_today(FRIDAY_1031)
    rows = db.load_day("NIFTY", "19OCT26", date(2026, 10, 16))
    at_0916 = [
        r
        for r in rows
        if r["sample_time"] == datetime(2026, 10, 16, 9, 16) and r["symbol"].endswith("23100CE")
    ]
    assert [(r["oi"], r["source"]) for r in at_0916] == [(777, "live")]
    # A candle is the state at the end of its minute, which the live beat reads
    # a minute later: the 09:16 candle is stored at 09:17. The filled minute
    # follows the live 09:16 reading (777) by history's change since (the 09:16
    # candle's 501,000 against the 09:15 candle's 500,000), at the 09:16 close.
    at_0917 = [
        r
        for r in rows
        if r["sample_time"] == datetime(2026, 10, 16, 9, 17) and r["symbol"].endswith("23100CE")
    ]
    assert [(r["oi"], r["ltp"], r["source"]) for r in at_0917] == [(1_777, 91.0, "backfill")]
    # Nothing in history is the state at 09:15 (its candle ends at 09:16).
    assert not any(r["sample_time"] == datetime(2026, 10, 16, 9, 15) for r in rows)
    # Every history call goes through the shared, paced background gate.
    assert fake_broker["history"] and all(bg for _, bg in fake_broker["history"])


@pytest.mark.parametrize(
    "underlying, expiry",
    [
        ("NIFTY' OR '1'='1", "19OCT26"),
        ("NIFTY", "19OCT26' OR '1'='1"),
        ("", "19OCT26"),
        ("NIFTY\n", "19OCT26"),
        ("NIFTY", "19OCT26\n"),
    ],
)
def test_a_day_is_only_read_for_a_well_formed_name(underlying, expiry):
    # The day filter is written into the SQL as literals, for speed; this is
    # the guard that keeps anything else out of it.
    with pytest.raises(ValueError):
        db.load_day(underlying, expiry, date(2026, 10, 16))
    with pytest.raises(ValueError):
        db.recorded_minutes(underlying, expiry, date(2026, 10, 16))


def test_a_minute_is_stored_whole_or_not_at_all():
    # The second row breaks a NOT NULL column. Committed row by row, the first
    # would stay behind and a reader would see half a minute.
    good = dict.fromkeys(db.SAMPLE_COLUMNS) | {
        "trade_date": date(2026, 10, 16),
        "sample_time": datetime(2026, 10, 16, 10, 31),
        "underlying": "NIFTY",
        "exchange": "NFO",
        "expiry": "19OCT26",
        "strike": 23000.0,
        "side": "CE",
        "symbol": "NIFTY19OCT2623000CE",
        "oi": 1,
        "source": "live",
    }
    bad = good | {"symbol": "NIFTY19OCT2623000PE", "side": None}
    import duckdb

    with pytest.raises(duckdb.ConstraintException):
        db.insert_samples([good, bad])
    assert db.load_day("NIFTY", "19OCT26", date(2026, 10, 16)) == []


def _minute(hh, mm):
    return datetime(2026, 10, 16, hh, mm)


def test_missed_minutes_stop_short_of_the_live_beat_and_at_the_close():
    held = {_minute(9, 15), _minute(9, 17)}
    nfo = (time(9, 15), time(15, 30))
    assert rec.missing_minutes(held, date(2026, 10, 16), _minute(9, 20), nfo) == [
        _minute(9, 16),
        _minute(9, 18),
    ]
    late = rec.missing_minutes(set(), date(2026, 10, 16), datetime(2026, 10, 16, 15, 45, 30), nfo)
    assert late[0] == _minute(9, 16) and late[-1] == _minute(15, 30) and len(late) == 375
    mcx = rec.missing_minutes(
        set(), date(2026, 10, 16), datetime(2026, 10, 16, 23, 58, 35), (time(9, 0), time(23, 55))
    )
    assert mcx[0] == _minute(9, 1) and mcx[-1] == _minute(23, 55)


def test_the_opening_minute_is_never_asked_of_history(fake_broker):
    """History cannot hold it, and asking cost a call per contract, twice a day."""
    nfo = (time(9, 15), time(15, 30))
    assert rec.missing_minutes(set(), date(2026, 10, 16), _minute(9, 18), nfo) == [_minute(9, 16)]
    # Everything held except the opening minute: nothing to ask the broker.
    held = {_minute(9, m) for m in range(16, 60)}
    assert _minute(9, 15) not in rec.missing_minutes(held, date(2026, 10, 16), _minute(9, 50), nfo)


def _stored_sources(minute):
    """The source of every row stored at `minute`, as written, before any reader filters."""
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT source FROM oi_flow_samples WHERE sample_time = ?", [minute]
        ).fetchall()
    return [source for (source,) in rows]


def test_a_short_gap_is_filled_after_the_close_for_the_contracts_recorded_around_it(fake_broker):
    # The beat caught 09:15 and 09:18, then missed 09:16 and 09:17.
    for m in (15, 18):
        db.insert_samples(
            rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, m), "live")
        )
    rec.nearest_expiry("NIFTY", "NSE_INDEX", "k", date(2026, 10, 16))
    rec.fill_gaps(AFTER_CLOSE)

    held = db.recorded_minutes("NIFTY", "19OCT26", date(2026, 10, 16))
    assert {_minute(9, 16), _minute(9, 17)} <= held
    filled = _stored_sources(_minute(9, 16))
    assert len(filled) == 6 and set(filled) == {"backfill"}
    rows = db.load_day("NIFTY", "19OCT26", date(2026, 10, 16))
    # Stored, but between two live readings 3 minutes apart: the reader trusts
    # the live ones (database.oi_flow_db._day_rows).
    assert not [r for r in rows if r["sample_time"] == _minute(9, 16)]
    # 09:15 is the beat's own, and stays so.
    assert {r["source"] for r in rows if r["sample_time"] == _minute(9, 15)} == {"live"}
    # The contracts came from the record; nobody asked for today's chain.
    assert fake_broker["chain"] == 0
    assert all(bg for _, bg in fake_broker["history"])


def test_a_gap_of_a_few_minutes_costs_no_request_during_the_session(fake_broker):
    # 22-Dec-2026: two minutes lost to each restart cost some 60 history calls
    # for each of seven underlyings, while a strategy's price lookups were refused.
    lost = (16, 17, 20, 21, 24, 25)  # six minutes, never more than two together
    for m in range(15, 29):
        if m not in lost:
            db.insert_samples(
                rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, m), "live")
            )
    assert rec.fill_gaps(datetime(2026, 10, 16, 9, 30, 35, tzinfo=IST)) == 0
    assert fake_broker["history"] == [] and rec._gap_tries == {}


def test_a_short_gap_alone_is_filled_once_the_session_is_over(fake_broker):
    whole = [_minute(9, 15) + timedelta(minutes=i) for i in range(391)]  # to 15:45
    rows = []
    for t in whole:
        if t not in (_minute(9, 16), _minute(9, 17)):
            rows += rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", t, "live")
    db.insert_samples(rows)
    rec.fill_gaps(datetime(2026, 10, 16, 15, 45, 0, tzinfo=IST))
    assert fake_broker["history"] == []
    rec.fill_gaps(AFTER_CLOSE)
    assert len(_stored_sources(_minute(9, 16))) == 6


def test_a_gap_of_five_minutes_is_filled_at_once(fake_broker):
    for m in (15, 21):
        db.insert_samples(
            rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, m), "live")
        )
    rec.fill_gaps(datetime(2026, 10, 16, 9, 23, 35, tzinfo=IST))
    assert len(_stored_sources(_minute(9, 16))) == 6


def test_a_fill_leaves_the_allowance_to_strategies_and_is_not_counted_as_tried(
    fake_broker, monkeypatch
):
    keep = rec.broker_allowance.KEEP_FROM_FILLS
    monkeypatch.setattr(rec.broker_allowance, "room", lambda *_: keep)
    rec.fill_gaps(AFTER_CLOSE)
    assert fake_broker["history"] == [] and rec._gap_tries == {}
    monkeypatch.setattr(rec.broker_allowance, "room", lambda *_: keep + 1)
    rec.fill_gaps(AFTER_CLOSE)
    assert fake_broker["history"]


def test_with_nothing_missing_the_broker_is_not_asked(fake_broker):
    for m in range(15, 19):
        db.insert_samples(
            rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, m), "live")
        )
    rec.nearest_expiry("NIFTY", "NSE_INDEX", "k", date(2026, 10, 16))
    assert rec.fill_gaps(datetime(2026, 10, 16, 9, 20, 35, tzinfo=IST)) == 0
    assert fake_broker["history"] == [] and fake_broker["chain"] == 0


def test_a_minute_history_cannot_supply_is_asked_for_twice_then_left(fake_broker):
    # History in the fake only reaches 09:17, so 09:18 to 09:28 stay missing.
    db.insert_samples(
        rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, 15), "live")
    )
    when = datetime(2026, 10, 16, 9, 30, 35, tzinfo=IST)
    rec.fill_gaps(when)
    first = len(fake_broker["history"])
    rec.fill_gaps(when)
    second = len(fake_broker["history"])
    rec.fill_gaps(when)
    assert first > 0 and second == 2 * first
    assert len(fake_broker["history"]) == second


def test_a_candle_without_open_interest_is_not_stored_as_zero(monkeypatch, fake_broker):
    import services.history_service as hs

    base = int(datetime(2026, 10, 16, 9, 16, tzinfo=IST).timestamp())

    def get_history(symbol, exchange, interval, start, end, api_key=None, background=False, **_):
        return True, {"data": [{"timestamp": base, "close": 91.0, "oi": None, "volume": 5}]}, 200

    monkeypatch.setattr(hs, "get_history", get_history)
    db.insert_samples(
        rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, 15), "live")
    )
    rec.fill_gaps(datetime(2026, 10, 16, 9, 20, 35, tzinfo=IST))
    # The 09:16 candle would be stored at 09:17.
    assert _minute(9, 17) not in db.recorded_minutes("NIFTY", "19OCT26", date(2026, 10, 16))


def test_a_contract_whose_quote_did_not_come_back_is_not_stored_as_zero():
    # The option chain answers 0 for both when a quote is missing.
    answer = chain()
    answer["chain"][0]["ce"].update(oi=0, ltp=0)
    answer["chain"][1]["pe"].update(oi=float("nan"))
    rows = rec.chain_samples(answer, "NIFTY", "NSE_INDEX", "19OCT26", _minute(10, 31), "live")
    symbols = {r["symbol"] for r in rows}
    assert "NIFTY19OCT2623050CE" not in symbols and "NIFTY19OCT2623100PE" not in symbols
    assert len(rows) == 4


def test_a_contract_not_traded_yet_with_a_price_is_still_stored():
    # Zero open interest with a quoted premium is a real reading: nobody holds it yet.
    answer = chain()
    answer["chain"][0]["ce"].update(oi=0, ltp=12.5)
    rows = rec.chain_samples(answer, "NIFTY", "NSE_INDEX", "19OCT26", _minute(10, 31), "live")
    row = next(r for r in rows if r["symbol"] == "NIFTY19OCT2623050CE")
    assert (row["oi"], row["ltp"]) == (0, 12.5)


def test_only_one_process_records(tmp_path):
    # A second OpenAlgo process on the same record must not start writing.
    import subprocess
    import sys

    path = str(tmp_path / "oi_flow.duckdb")
    holder = (
        "import os, sys, time; os.environ['OI_FLOW_DATABASE_PATH']=sys.argv[1];"
        "import database.oi_flow_db as d; print(d.claim_writer(), flush=True); time.sleep(30)"
    )
    proc = subprocess.Popen([sys.executable, "-c", holder, path], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "True"
        probe = subprocess.run(
            [sys.executable, "-c", holder.replace("time.sleep(30)", "pass"), path],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert probe.stdout.strip() == "False"
    finally:
        proc.kill()
        proc.wait()
    # Once the holder is gone, the claim is free again.
    probe = subprocess.run(
        [sys.executable, "-c", holder.replace("time.sleep(30)", "pass"), path],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.stdout.strip() == "True"


def test_each_underlying_records_while_its_own_market_is_open(monkeypatch, fake_broker):
    # 17:00: F&O is shut, MCX is trading. Only CRUDEOIL is asked for.
    monkeypatch.setenv("OI_FLOW_UNDERLYINGS", "NIFTY:NSE_INDEX,CRUDEOIL:MCX")
    asked = []
    import services.option_chain_service as ocs

    def chain_for(underlying, exchange, expiry, strike_count, api_key, **_):
        asked.append((underlying, exchange))
        return True, chain(), 200

    monkeypatch.setattr(ocs, "get_option_chain", chain_for)
    monkeypatch.setattr(rec, "nearest_expiry", lambda *a: "19OCT26")
    rec.record_once(datetime(2026, 10, 16, 17, 0, 5, tzinfo=IST))
    assert asked == [("CRUDEOIL", "MCX")]
    rows = db.load_day("CRUDEOIL", "19OCT26", date(2026, 10, 16))
    assert rows and {r["exchange"] for r in rows} == {"MCX"}
    asked.clear()
    # 23:56: MCX has closed too.
    rec.record_once(datetime(2026, 10, 16, 23, 56, 5, tzinfo=IST))
    assert asked == []
    # 15:35: F&O still trading (closing auction to 15:40), MCX too.
    rec.record_once(datetime(2026, 10, 16, 15, 35, 5, tzinfo=IST))
    assert asked == [("NIFTY", "NSE_INDEX"), ("CRUDEOIL", "MCX")]


def test_a_closed_day_records_nothing_and_a_special_session_records(monkeypatch, fake_broker):
    # The calendar decides: a holiday shuts F&O; an MCX evening-only day opens at 17:00.
    windows = {"NFO": None, "MCX": (time(17, 0), time(23, 55))}
    monkeypatch.setattr(rec, "_calendar_window", lambda day, exch: windows[exch])
    monkeypatch.setenv("OI_FLOW_UNDERLYINGS", "NIFTY:NSE_INDEX,CRUDEOIL:MCX")
    assert rec.within_session(datetime(2026, 10, 16, 10, 0, tzinfo=IST), "NSE_INDEX") is False
    assert rec.within_session(datetime(2026, 10, 16, 10, 0, tzinfo=IST), "MCX") is False
    assert rec.within_session(datetime(2026, 10, 16, 17, 30, tzinfo=IST), "MCX") is True


def test_the_closing_minute_is_recorded_live(monkeypatch, fake_broker):
    # The beat runs five seconds into its minute: 23:55:05 is past MCX's close
    # but is the close's own minute, whose reading the next session's open is
    # checked against. 23:56 is not.
    monkeypatch.setattr(rec, "_calendar_window", lambda day, exch: (time(9, 0), time(23, 55)))
    monkeypatch.setenv("OI_FLOW_UNDERLYINGS", "CRUDEOIL:MCX")
    asked = []
    import services.option_chain_service as ocs

    def chain_for(underlying, exchange, expiry, strike_count, api_key, **_):
        asked.append(underlying)
        return True, chain(), 200

    monkeypatch.setattr(ocs, "get_option_chain", chain_for)
    monkeypatch.setattr(rec, "nearest_expiry", lambda *a: "19OCT26")
    rec.record_once(datetime(2026, 10, 16, 23, 55, 5, tzinfo=IST))
    assert asked == ["CRUDEOIL"]
    stored = {r["sample_time"] for r in db.load_day("CRUDEOIL", "19OCT26", date(2026, 10, 16))}
    assert stored == {datetime(2026, 10, 16, 23, 55)}
    rec.record_once(datetime(2026, 10, 16, 23, 56, 5, tzinfo=IST))
    rec.record_once(datetime(2026, 10, 16, 8, 59, 5, tzinfo=IST))
    assert asked == ["CRUDEOIL"]


def test_two_threads_asking_for_the_hours_read_the_calendar_once(monkeypatch):
    # The live beat and the gap filler can ask at the same moment (real
    # threads under gthread); the calendar is read once, not once each.
    import threading

    reads = []
    start = threading.Barrier(2)

    def slow_calendar(day, exchange):
        reads.append(exchange)
        import time as _t

        _t.sleep(0.2)
        return time(9, 15), time(15, 40)

    monkeypatch.setattr(rec, "_calendar_window", slow_calendar)
    answers = []

    def ask():
        start.wait()
        answers.append(rec.session_for("NSE_INDEX", date(2026, 10, 16)))

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert answers == [(time(9, 15), time(15, 40))] * 2
    assert reads == ["NFO"]


def test_open_charts_are_told_of_a_new_minute_after_it_is_rebuilt(fake_broker, monkeypatch):
    """A chart used to find a new minute only at its own 60-second poll."""
    import extensions
    import services.writer_flow_service as svc

    order = []
    monkeypatch.setattr(svc, "rebuild_watched", lambda u: order.append(("rebuild", sorted(u))))
    monkeypatch.setattr(
        extensions, "emit_from_any_thread", lambda event, data, **_: order.append((event, data))
    )
    rec.record_once(FRIDAY_1031)
    assert order == [
        ("rebuild", ["NIFTY"]),
        (rec.UPDATE_EVENT, {"underlying": "NIFTY"}),
    ]


def test_a_failed_announcement_never_stops_the_minute_beat(fake_broker, monkeypatch):
    import extensions

    def broken(*_a, **_k):
        raise RuntimeError("no socket server")

    monkeypatch.setattr(extensions, "emit_from_any_thread", broken)
    assert rec.record_once(FRIDAY_1031) > 0


def test_the_announcement_reaches_a_connected_socketio_client(monkeypatch):
    """End to end through Flask-SocketIO: what the recorder emits is what a
    browser connected to the app receives, under the name the chart listens for."""
    from flask import Flask
    from flask_socketio import SocketIO

    import extensions

    app = Flask(__name__)
    app.config["SECRET_KEY"] = "writer-flow-announce-test"
    server = SocketIO(app, async_mode="threading")
    monkeypatch.setattr(extensions, "socketio", server)
    client = server.test_client(app)
    assert client.is_connected()

    rec._announce({"CRUDEOIL", "NIFTY"})

    received = [(m["name"], m["args"][0]) for m in client.get_received()]
    assert received == [
        ("writer_flow_update", {"underlying": "CRUDEOIL"}),
        ("writer_flow_update", {"underlying": "NIFTY"}),
    ]
    client.disconnect()


def test_a_minute_holding_only_some_strikes_is_filled_again(fake_broker):
    # 19-Oct-2026: a fill failed partway when another process held the record,
    # leaving 09:19-09:24 and 09:29-09:38 with 12 of 31 NIFTY strikes. Because
    # any row made a minute count as held, the other 19 were never asked for,
    # and most strips on the chart stayed blank through those minutes.
    for m in (15, 18):
        db.insert_samples(
            rec.chain_samples(chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, m), "live")
        )
    partial = [
        r
        for r in rec.chain_samples(
            chain(), "NIFTY", "NSE_INDEX", "19OCT26", _minute(9, 16), "backfill"
        )
        if r["strike"] == 23050
    ]
    db.insert_samples(partial)  # 2 of the 6 contracts
    assert _minute(9, 16) not in db.recorded_minutes("NIFTY", "19OCT26", date(2026, 10, 16))
    rec.nearest_expiry("NIFTY", "NSE_INDEX", "k", date(2026, 10, 16))
    rec.fill_gaps(AFTER_CLOSE)
    assert len(_stored_sources(_minute(9, 16))) == 6


def test_a_chain_that_arrives_after_its_minute_is_not_stored_under_it(fake_broker, monkeypatch):
    # 19-Oct-2026: the 09:59 and 10:00 beats waited minutes for Upstox while its
    # allowance was used up. Each was stamped at its start and filled with the
    # open interest of minutes later: NIFTY 23100 CE read 19.55M at both, then
    # 18.53M from history at 10:01, a jump that never happened.
    clock = [1000.0]
    monkeypatch.setattr(rec.time, "monotonic", lambda: clock[0])
    import services.option_chain_service as ocs

    real = ocs.get_option_chain

    def slow(*a, **k):
        clock[0] += 120.0  # the chain comes back two minutes later
        return real(*a, **k)

    monkeypatch.setattr(ocs, "get_option_chain", slow)
    assert rec.record_once(FRIDAY_1031) == 0
    assert db.load_day("NIFTY", "19OCT26", date(2026, 10, 16)) == []


def test_each_underlying_is_announced_as_soon_as_its_own_minute_is_stored(monkeypatch):
    # Measured live on 19-Oct-2026: the NIFTY chart heard its minute 2.4-2.7 s
    # after the beat, because the announcement waited for every underlying to
    # be recorded, one option chain after another. NIFTY is recorded first and
    # need not wait for the four behind it.
    import extensions
    import services.option_chain_service as ocs
    import services.writer_flow_service as svc

    monkeypatch.setenv("OI_FLOW_UNDERLYINGS", "NIFTY:NSE_INDEX,BANKNIFTY:NSE_INDEX")
    monkeypatch.setattr(rec, "nearest_expiry", lambda *a, **k: "19OCT26")
    order = []

    def get_option_chain(underlying, exchange, expiry, strike_count, api_key, **_):
        order.append(("chain", underlying))
        return True, chain(), 200

    monkeypatch.setattr(ocs, "get_option_chain", get_option_chain)
    monkeypatch.setattr(svc, "rebuild_watched", lambda u: order.append(("rebuild", sorted(u))))
    monkeypatch.setattr(
        extensions,
        "emit_from_any_thread",
        lambda event, data, **_: order.append(("announce", data["underlying"])),
    )
    rec.record_once(FRIDAY_1031)
    assert order == [
        ("chain", "NIFTY"),
        ("rebuild", ["NIFTY"]),
        ("announce", "NIFTY"),
        ("chain", "BANKNIFTY"),
        ("rebuild", ["BANKNIFTY"]),
        ("announce", "BANKNIFTY"),
    ]


def test_a_past_session_is_rebuilt_from_history_on_request(fake_broker, monkeypatch):
    # Nothing was recorded on Friday 16 Oct; asked on the Monday after.
    friday = date(2026, 10, 16)
    monkeypatch.setattr(rec, "PAST_DAYS_MAX", 100)
    monkeypatch.setattr(rec._past_pool, "submit", lambda fn, *a: fn(*a))
    rec._past_states.clear()
    assert db.load_day("NIFTY", "19OCT26", friday) == []

    assert rec.rebuild_past_day("NIFTY", "NFO", friday) == "rebuilding"
    rows = db.load_day("NIFTY", "19OCT26", friday)
    at_0917 = [
        r
        for r in rows
        if r["sample_time"] == datetime(2026, 10, 16, 9, 17) and r["symbol"].endswith("23100CE")
    ]
    assert [(r["oi"], r["source"]) for r in at_0917] == [(501_000, "backfill")]
    # Tried once: asking again answers from memory and calls no broker.
    calls = len(fake_broker["history"])
    assert rec.rebuild_past_day("NIFTY", "NFO", friday) == "done"
    assert len(fake_broker["history"]) == calls


def test_a_past_day_with_no_session_is_not_rebuilt(fake_broker, monkeypatch):
    monkeypatch.setattr(rec, "PAST_DAYS_MAX", 100)
    rec._past_states.clear()
    assert rec.rebuild_past_day("NIFTY", "NFO", date(2026, 10, 17)) == "closed"  # Saturday
    assert fake_broker["history"] == []


def test_a_rebuild_works_from_a_chain_without_quotes(fake_broker, monkeypatch):
    # The fill asks the chain for its contracts only (with_quotes=False), and a
    # real broker answers those with no open interest or price. Read as "no
    # reading", that left a cold fill with no contracts at all: 385 missed
    # minutes, 0 filled (BHEL, 30-Nov-2026).
    import services.option_chain_service as ocs

    def bare_chain(underlying, exchange, expiry, strike_count, api_key, with_quotes=True, **_):
        assert with_quotes is False
        body = chain()
        for row in body["chain"]:
            for side in ("ce", "pe"):
                row[side] = {"symbol": row[side]["symbol"], "lotsize": 65}
        return True, body, 200

    monkeypatch.setattr(ocs, "get_option_chain", bare_chain)
    monkeypatch.setattr(rec, "PAST_DAYS_MAX", 100)
    monkeypatch.setattr(rec._past_pool, "submit", lambda fn, *a: fn(*a))
    rec._past_states.clear()
    friday = date(2026, 10, 16)
    rec.rebuild_past_day("NIFTY", "NFO", friday)
    rows = db.load_day("NIFTY", "19OCT26", friday)
    assert len({r["symbol"] for r in rows}) == 6
    assert rec._past_states.get(("NIFTY", friday)) == "done"


# The full suite runs test_graceful_shutdown first, which leaves
# stream_registry's drain flag and STOP set for the rest of the process (filed
# upstream). Then this file's workers correctly see "OpenAlgo is stopping" and
# do nothing, and their tests fail only in a full run. Each test here starts
# from a running process.
@pytest.fixture(autouse=True)
def _not_shutting_down():
    from utils import stream_registry

    stream_registry._drain_requested = False
    stream_registry.STOP.clear()
    yield


# --- a minute whose option chain failed or came back late: stored from the feed


@pytest.fixture
def fed_book(monkeypatch):
    """A live option book holding NIFTY 23100's call and put at 10:31's boundary."""
    import services.live_option_book as lob

    book = lob.LiveOptionBook()
    monkeypatch.setenv("OI_BOOK_ENABLED", "true")
    monkeypatch.setattr(lob, "get_book", lambda: book)
    book._contracts[("NIFTY", "NFO", "19OCT26")] = {
        f"NIFTY19OCT26{k}{side}": (float(k), side, 65)
        for k in (23050, 23100, 23150)
        for side in ("CE", "PE")
    }
    book._minute["NIFTY"] = (
        datetime(2026, 10, 16, 10, 31),
        [
            {"symbol": "NIFTY19OCT2623100CE", "ltp": 101.5, "oi": 1_100_000, "volume": 12},
            {"symbol": "NIFTY19OCT2623100PE", "ltp": 98.0, "oi": 900_000, "volume": 7},
            # Another expiry's contract the book also carries: not this chain's.
            {"symbol": "NIFTY27OCT2623100CE", "ltp": 150.0, "oi": 50_000, "volume": 1},
        ],
        23111.0,
    )
    return book


def _stored_at(minute):
    return sorted(
        (r["symbol"], r["oi"], r["ltp"], r["spot"], r["source"])
        for r in db.load_day("NIFTY", "19OCT26", date(2026, 10, 16), full_chain=True)
        if r["sample_time"] == minute
    )


def test_a_minute_whose_chain_failed_is_stored_from_the_feed(fake_broker, fed_book, monkeypatch):
    # 7-Dec-2026: NIFTY had no live reading for 48 minutes and MIDCPNIFTY for
    # 325, every one left to the gap fill's history calls.
    import services.option_chain_service as ocs

    monkeypatch.setattr(ocs, "get_option_chain", lambda *a, **k: (False, {"status": "error"}, 429))
    assert rec.record_once(FRIDAY_1031) == 2
    assert _stored_at(_minute(10, 31)) == [
        ("NIFTY19OCT2623100CE", 1_100_000, 101.5, 23111.0, "feed"),
        ("NIFTY19OCT2623100PE", 900_000, 98.0, 23111.0, "feed"),
    ]


def test_a_late_chain_is_replaced_by_the_feed_as_it_stood_at_the_minute(
    fake_broker, fed_book, monkeypatch
):
    # The book keeps only the latest boundary: by the time a late chain is
    # back, it holds the next minute, so the state is taken before the call.
    clock = [1000.0]
    monkeypatch.setattr(rec.time, "monotonic", lambda: clock[0])
    import services.option_chain_service as ocs

    real = ocs.get_option_chain

    def slow(*a, **k):
        clock[0] += 70.0
        fed_book._minute["NIFTY"] = (datetime(2026, 10, 16, 10, 32), [], 23200.0)
        return real(*a, **k)

    monkeypatch.setattr(ocs, "get_option_chain", slow)
    assert rec.record_once(FRIDAY_1031) == 2
    assert {row[4] for row in _stored_at(_minute(10, 31))} == {"feed"}
    assert {row[3] for row in _stored_at(_minute(10, 31))} == {23111.0}


def test_a_feed_minute_is_not_filled_again_from_history(fake_broker, fed_book, monkeypatch):
    import services.option_chain_service as ocs

    monkeypatch.setattr(ocs, "get_option_chain", lambda *a, **k: (False, {"status": "error"}, 429))
    fed_book._minute["NIFTY"] = (
        datetime(2026, 10, 16, 9, 16),
        fed_book._minute["NIFTY"][1],
        23111.0,
    )
    assert rec.record_once(datetime(2026, 10, 16, 9, 16, 5, tzinfo=IST)) == 2
    assert _minute(9, 16) not in rec.missing_minutes(
        db.recorded_minutes("NIFTY", "19OCT26", date(2026, 10, 16)),
        date(2026, 10, 16),
        datetime(2026, 10, 16, 9, 30),
        (time(9, 15), time(15, 40)),
    )


def test_without_an_index_price_at_the_minute_nothing_is_stored_from_the_feed(
    fake_broker, fed_book, monkeypatch
):
    import services.option_chain_service as ocs

    fed_book._minute["NIFTY"] = (datetime(2026, 10, 16, 10, 31), fed_book._minute["NIFTY"][1], None)
    monkeypatch.setattr(ocs, "get_option_chain", lambda *a, **k: (False, {"status": "error"}, 429))
    assert rec.record_once(FRIDAY_1031) == 0
    assert _stored_at(_minute(10, 31)) == []


def test_a_chain_in_time_still_wins_over_the_feed_for_contracts_the_feed_did_not_hold(
    fake_broker, fed_book
):
    assert rec.record_once(FRIDAY_1031) == 6
    sources = {row[0]: row[4] for row in _stored_at(_minute(10, 31))}
    assert sources["NIFTY19OCT2623100CE"] == "feed"
    assert sources["NIFTY19OCT2623050CE"] == "live"


def test_a_minute_holding_the_window_counts_as_held_on_a_whole_chain_day():
    # OI_FLOW_STRIKES_AROUND_ATM=1 here: a fill supplies 3 strikes, 6 contracts.
    def rows(minute, strikes, source):
        return [
            {
                "trade_date": date(2026, 10, 16),
                "sample_time": minute,
                "underlying": "NIFTY",
                "exchange": "NFO",
                "expiry": "19OCT26",
                "strike": float(k),
                "side": side,
                "symbol": f"NIFTY19OCT26{k}{side}",
                "oi": 1000,
                "ltp": 10.0,
                "volume": 1,
                "spot": 23100.0,
                "lot_size": 65,
                "source": source,
            }
            for k in strikes
            for side in ("CE", "PE")
        ]

    whole_chain = range(23000, 23500, 50)  # 10 strikes, 20 contracts a minute
    for mm in (16, 17, 18, 19, 20):
        db.insert_samples(rows(_minute(9, mm), whole_chain, "live"))
    db.insert_samples(rows(_minute(9, 21), (23050, 23100, 23150), "backfill"))
    db.insert_samples(rows(_minute(9, 22), (23100,), "backfill"))  # a fill that stopped
    held = db.recorded_minutes("NIFTY", "19OCT26", date(2026, 10, 16))
    assert _minute(9, 21) in held
    assert _minute(9, 22) not in held


def test_a_contract_not_traded_yet_today_is_stored_with_no_volume(fake_broker):
    # 15-Oct's last readings: 23050 CE did not trade before 10:31 on 16-Oct,
    # so the chain still reports 15-Oct's state for it (see untraded_today).
    rec._previous_last.clear()
    db.insert_samples(
        [
            {
                **row,
                "trade_date": date(2026, 10, 15),
                "sample_time": datetime(2026, 10, 15, 15, 29),
                "volume": 10 if row["symbol"] == "NIFTY19OCT2623050CE" else 7,
            }
            for row in rec.chain_samples(
                chain(), "NIFTY", "NSE_INDEX", "19OCT26", datetime(2026, 10, 15, 15, 29), "live"
            )
        ]
    )
    rec.record_once(FRIDAY_1031)
    rows = {r["symbol"]: r for r in db.load_day("NIFTY", "19OCT26", date(2026, 10, 16))}
    assert rows["NIFTY19OCT2623050CE"]["volume"] == 0
    # The others' volume (10) is not 15-Oct's total (7): traded today, kept.
    assert rows["NIFTY19OCT2623100CE"]["volume"] == 10
    rec._previous_last.clear()


# --- the list of recorded days: a finished day is counted once ----------------

THURSDAY, FRIDAY = date(2026, 10, 15), date(2026, 10, 16)


def _minutes_of(day, minutes):
    return [
        {
            "trade_date": day,
            "sample_time": datetime.combine(day, time(9, 15 + m)),
            "underlying": "NIFTY",
            "exchange": "NFO",
            "expiry": "19OCT26",
            "strike": 23000.0,
            "side": "CE",
            "symbol": "NIFTY19OCT2623000CE",
            "oi": 1000,
            "ltp": 50.0,
            "volume": 1,
            "spot": 23000.0,
            "lot_size": 65,
            "source": "live",
        }
        for m in minutes
    ]


def _held():
    return [(s["trade_date"], s["minutes"]) for s in db.available_sessions()]


@pytest.fixture
def on_friday(monkeypatch):
    """Friday's session is running, Thursday's is finished. Lists every count made."""

    class Friday(datetime):
        @classmethod
        def now(cls, tz=None):
            return FRIDAY_1031.astimezone(tz)

    monkeypatch.setattr(db, "datetime", Friday)
    db.insert_samples(_minutes_of(THURSDAY, range(3)))
    db.insert_samples(_minutes_of(FRIDAY, range(1)))
    counted = []
    real = db._sessions

    def sessions(conn, first, last):
        counted.append((first, last))
        return real(conn, first, last)

    monkeypatch.setattr(db, "_sessions", sessions)
    assert _held() == [(FRIDAY, 1), (THURSDAY, 3)]
    counted.clear()
    return counted


def test_a_new_minute_today_counts_only_today_again(on_friday):
    db.insert_samples(_minutes_of(FRIDAY, [1]))
    assert _held() == [(FRIDAY, 2), (THURSDAY, 3)]
    assert on_friday == [(FRIDAY, FRIDAY)]


def test_a_finished_day_filled_later_is_counted_again(on_friday):
    db.insert_samples(_minutes_of(THURSDAY, [3]))
    assert _held() == [(FRIDAY, 1), (THURSDAY, 4)]


def test_what_a_caller_does_with_the_list_stays_with_the_caller(on_friday):
    for s in db.available_sessions():
        s["minutes"] = 0
    assert _held() == [(FRIDAY, 1), (THURSDAY, 3)]


def test_a_fill_landing_between_the_count_and_its_keeping_is_seen_next_time(on_friday, monkeypatch):
    db.insert_samples(_minutes_of(THURSDAY, [3]))  # Thursday has to be counted again
    counting = db._sessions
    late = [_minutes_of(THURSDAY, [4])]

    def count_then_fill(conn, first, last):
        rows = counting(conn, first, last)
        if last == THURSDAY and late:
            db.insert_samples(late.pop())
        return rows

    monkeypatch.setattr(db, "_sessions", count_then_fill)
    db.available_sessions()
    assert not late
    assert _held() == [(FRIDAY, 1), (THURSDAY, 5)]


def test_the_levels_past_days_are_prepared_after_midnight_and_after_a_start(monkeypatch):
    """Nobody opened SENSEX's levels for weeks, so its first chart had 20 days to wait for."""
    import services.oi_levels_service as levels

    jobs = {}

    class Scheduler:
        def __init__(self, **_kw): ...
        def start(self): ...
        def add_job(self, fn, trigger, id, **_kw):
            jobs[id] = (fn, str(trigger))

    for name, value in {
        "_scheduler": None,
        "claim_writer": lambda: True,
        "init_oi_flow_database": lambda: None,
        "BackgroundScheduler": Scheduler,
    }.items():
        monkeypatch.setattr(rec, name, value)
    monkeypatch.setenv("OI_FLOW_UNDERLYINGS", "NIFTY:NSE_INDEX,CRUDEOIL:MCX")
    rec.init_oi_flow_recorder()
    nightly, start = jobs[rec.LEVELS_JOB_ID], jobs[rec.LEVELS_START_JOB_ID]
    assert nightly[1] == "cron[hour='0', minute='20']"  # MCX's last minutes are filled at 23:58
    assert start[1].startswith("date[")
    asked = []
    monkeypatch.setattr(levels, "prepare_past_days", asked.append)
    nightly[0]()
    start[0]()
    assert asked == [["NIFTY", "CRUDEOIL"]] * 2
