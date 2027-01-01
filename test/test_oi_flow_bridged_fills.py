"""What a day read from the OI Flow record leaves out.

History fills inside a contract's live readings: the 8-Dec-2026 NIFTY 26000 CE
numbers are the real ones, live 2.74 Cr at 13:13, a history fill of 2.10 Cr at
13:14, live 2.57 Cr at 13:15. And the strikes away from the money, on a record
that holds the whole chain. Every rule is checked through the record, where the
query applies it.
"""

import random
from collections import defaultdict
from datetime import date, datetime, timedelta

import pytest

import database.oi_flow_db as db
from database.oi_flow_db import FILL_BRIDGE_MINUTES
from services.oi_flow_analysis import FlowSettings, analyse

DAY = date(2026, 12, 8)
EXPIRY = "08DEC26"


@pytest.fixture
def read_back(tmp_path, monkeypatch):
    """Store a day in a record of this test's own, and read it as Writer Flow does."""
    monkeypatch.setenv("OI_FLOW_DATABASE_PATH", str(tmp_path / "oi_flow.duckdb"))
    db.init_oi_flow_database()

    def read(rows, strikes=15, **options):
        monkeypatch.setenv("OI_FLOW_STRIKES_AROUND_ATM", str(strikes))
        db.insert_samples([{**r, "trade_date": DAY, "underlying": "NIFTY"} for r in rows])
        return db.load_day("NIFTY", EXPIRY, DAY, **options)

    return read


def _row(minute: str, oi: int, source: str, symbol: str = "NIFTY08DEC2626000CE", ltp: float = 50.0):
    h, m = (int(x) for x in minute.split(":"))
    return {
        "sample_time": datetime(2026, 12, 8, h, m),
        "strike": 26000.0,
        "side": "CE" if symbol.endswith("CE") else "PE",
        "symbol": symbol,
        "oi": oi,
        "ltp": ltp,
        "spot": 26000.0,
        "lot_size": 65,
        "expiry": EXPIRY,
        "exchange": "NFO",
        "source": source,
    }


def _minutes(rows):
    return [(r["sample_time"].strftime("%H:%M"), r["source"]) for r in rows]


def test_a_fill_between_two_live_minutes_is_dropped(read_back):
    rows = [
        _row("13:13", 27404390, "feed"),
        _row("13:14", 21026655, "backfill"),
        _row("13:15", 25650820, "feed"),
    ]
    assert _minutes(read_back(rows)) == [("13:13", "feed"), ("13:15", "feed")]


def test_a_run_of_fills_inside_the_bridge_is_dropped_whole(read_back):
    rows = [
        _row("13:10", 1000, "live"),
        _row("13:11", 900, "backfill"),
        _row("13:12", 1100, "backfill"),
        _row("13:13", 1000, "live"),
    ]
    assert _minutes(read_back(rows)) == [("13:10", "live"), ("13:13", "live")]


def test_fills_across_a_gap_longer_than_the_bridge_are_kept(read_back):
    later = 10 + FILL_BRIDGE_MINUTES + 1
    rows = [_row("13:10", 1000, "live")]
    rows += [_row(f"13:{m}", 1000 + m, "backfill") for m in range(11, later)]
    rows.append(_row(f"13:{later}", 2000, "live"))
    assert len(read_back(rows)) == len(rows)


def test_a_filled_morning_and_a_filled_close_are_kept(read_back):
    rows = [
        _row("09:16", 1000, "backfill"),
        _row("09:17", 1100, "backfill"),
        _row("09:18", 1200, "live"),
        _row("15:39", 1300, "live"),
        _row("15:40", 1250, "backfill"),
    ]
    assert len(read_back(rows)) == len(rows)


def test_each_contract_is_judged_on_its_own_readings(read_back):
    put = "NIFTY08DEC2626000PE"
    rows = [
        _row("13:13", 1000, "live"),
        _row("13:13", 5000, "live", symbol=put),
        _row("13:14", 900, "backfill"),
        _row("13:14", 5100, "backfill", symbol=put),
        _row("13:15", 1000, "live"),
    ]
    kept = [(r["symbol"][-2:], r["sample_time"].strftime("%H:%M")) for r in read_back(rows)]
    # The call's fill sits between live readings; the put has no live reading after its fill.
    assert kept == [("CE", "13:13"), ("PE", "13:13"), ("PE", "13:14"), ("CE", "13:15")]


def test_writer_flow_no_longer_reads_a_false_unwind_and_rebuild(read_back):
    rows = [
        _row("13:12", 27300000, "feed"),
        _row("13:13", 27404390, "feed"),
        _row("13:14", 21026655, "backfill"),
        _row("13:15", 25650820, "feed"),
    ]
    changes = [
        c["oi_change"] for c in analyse(read_back(rows), FlowSettings(step_seconds=60))["cells"]
    ]
    assert changes == [104390, 25650820 - 27404390]
    # Read with the fill, the same minutes drew a 64 lakh unwind and a 46 lakh rebuild.
    raw = [c["oi_change"] for c in analyse(rows, FlowSettings(step_seconds=60))["cells"]]
    assert raw == [104390, 21026655 - 27404390, 25650820 - 21026655]


# --- the record may hold the whole chain; readers still see ATM +-15 ---------

CHAIN = [24000.0 + 50 * i for i in range(80)]  # 24000..27950


def _chain_minute(minute, spot, strikes=CHAIN, source="live"):
    return [
        {
            **_row(minute, 100, source, symbol=f"NIFTY{EXPIRY}{int(k)}{side}"),
            "strike": k,
            "spot": spot,
        }
        for k in strikes
        for side in ("CE", "PE")
    ]


def _strikes(rows):
    return sorted({r["strike"] for r in rows})


@pytest.mark.parametrize("source", ["live", "feed"])
def test_a_whole_chain_minute_reads_as_the_window_the_recorder_used_to_fetch(read_back, source):
    kept = _strikes(read_back(_chain_minute("10:01", 25966.0, source=source)))
    # ATM 25950 (nearest to 25966), fifteen listed strikes either side.
    assert kept == [25200.0 + 50 * i for i in range(31)]


def test_each_minute_takes_its_own_atm(read_back):
    rows = [*_chain_minute("10:01", 25966.0), *_chain_minute("10:02", 25520.0)]
    by_minute = defaultdict(set)
    for r in read_back(rows, strikes=2):
        by_minute[r["sample_time"].minute].add(r["strike"])
    assert by_minute[1] == {25850.0, 25900.0, 25950.0, 26000.0, 26050.0}
    assert by_minute[2] == {25400.0, 25450.0, 25500.0, 25550.0, 25600.0}


def test_a_price_midway_between_two_strikes_takes_the_lower_as_the_chain_does(read_back):
    assert _strikes(read_back(_chain_minute("10:01", 25975.0), strikes=1)) == [
        25900.0,
        25950.0,
        26000.0,
    ]


def test_a_gap_fill_is_kept_whole_as_readers_always_saw_it(read_back):
    rows = _chain_minute("10:01", 25966.0, source="backfill")
    assert len(read_back(rows, strikes=2)) == len(rows)


def test_a_minute_without_a_price_takes_the_last_one_and_the_first_is_kept_whole(read_back):
    rows = [*_chain_minute("10:01", None), *_chain_minute("10:02", 25966.0)]
    rows += _chain_minute("10:03", None)
    by_minute = defaultdict(set)
    for r in read_back(rows, strikes=1):
        by_minute[r["sample_time"].minute].add(r["strike"])
    assert by_minute[1] == set(CHAIN)
    assert by_minute[2] == by_minute[3] == {25900.0, 25950.0, 26000.0}


def test_smart_oi_reads_every_strike_the_record_holds(read_back):
    assert _strikes(read_back(_chain_minute("10:01", 25966.0), full_chain=True)) == CHAIN


# --- the query against the rules worked out row by row -----------------------


def _without_bridged_fills(rows):
    by_symbol = defaultdict(list)
    for r in rows:
        by_symbol[r["symbol"]].append(r)
    dropped = set()
    for readings in by_symbol.values():
        live = [r["sample_time"] for r in readings if r["source"] != "backfill"]
        for r in readings:
            before = [t for t in live if t < r["sample_time"]]
            after = [t for t in live if t > r["sample_time"]]
            if r["source"] == "backfill" and before and after:
                if min(after) - max(before) <= timedelta(minutes=FILL_BRIDGE_MINUTES):
                    dropped.add((r["symbol"], r["sample_time"]))
    return [r for r in rows if (r["symbol"], r["sample_time"]) not in dropped]


def _near_the_money(rows, strikes):
    listed = _strikes(rows)
    minutes = defaultdict(list)
    for r in rows:
        minutes[r["sample_time"]].append(r)
    out, price = [], None
    for t in sorted(minutes):
        price = next((r["spot"] for r in minutes[t] if r["spot"]), price)
        if price is None or len(_strikes(minutes[t])) <= 2 * strikes + 1:
            out += minutes[t]
            continue
        atm = min(range(len(listed)), key=lambda k: abs(listed[k] - price))
        keep = listed[max(0, atm - strikes) : atm + strikes + 1]
        out += [r for r in minutes[t] if r["source"] == "backfill" or r["strike"] in keep]
    return out


@pytest.mark.parametrize("seed", range(6))
def test_a_day_of_gaps_fills_and_lost_prices_reads_as_the_rules_say(read_back, seed):
    """Six made-up days with everything a real one has had: partial minutes, a whole
    minute from history, single contracts filled, and minutes without a price."""
    rng = random.Random(seed)
    spot, rows = 25000.0, []
    for m in range(45):
        spot += rng.uniform(-90, 90)
        price = rng.choice([spot, spot, spot, None, 0.0])
        missed = rng.random() < 0.2
        held = [k for k in CHAIN if rng.random() < rng.choice([1.0, 0.9, 0.3])]
        for r in _chain_minute(f"10:{m:02d}", price, held):
            filled = missed or rng.random() < 0.05
            rows.append({**r, "source": "backfill" if filled else rng.choice(["live", "feed"])})
    strikes = rng.choice([2, 5, 15])
    wanted = _near_the_money(_without_bridged_fills(rows), strikes)
    assert 0 < len(wanted) < len(rows)
    got = read_back(rows, strikes=strikes)
    names = ("sample_time", "strike", "side", "symbol", "oi", "spot", "source")
    assert [[r[n] for n in names] for r in got] == [[r[n] for n in names] for r in wanted]
