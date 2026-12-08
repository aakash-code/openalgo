"""History fills inside a contract's live readings are left out of a day's record.

The 8-Dec-2026 NIFTY 26000 CE numbers are the real ones: live 2.74 Cr at 13:13,
a history fill of 2.10 Cr at 13:14, live 2.57 Cr at 13:15.
"""

from datetime import datetime

from database.oi_flow_db import FILL_BRIDGE_MINUTES, drop_bridged_fills
from services.oi_flow_analysis import FlowSettings, analyse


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
        "expiry": "08DEC26",
        "exchange": "NFO",
        "source": source,
    }


def _minutes(rows):
    return [(r["sample_time"].strftime("%H:%M"), r["source"]) for r in rows]


def test_a_fill_between_two_live_minutes_is_dropped():
    rows = [
        _row("13:13", 27404390, "feed"),
        _row("13:14", 21026655, "backfill"),
        _row("13:15", 25650820, "feed"),
    ]
    assert _minutes(drop_bridged_fills(rows)) == [("13:13", "feed"), ("13:15", "feed")]


def test_a_run_of_fills_inside_the_bridge_is_dropped_whole():
    rows = [
        _row("13:10", 1000, "live"),
        _row("13:11", 900, "backfill"),
        _row("13:12", 1100, "backfill"),
        _row("13:13", 1000, "live"),
    ]
    assert _minutes(drop_bridged_fills(rows)) == [("13:10", "live"), ("13:13", "live")]


def test_fills_across_a_gap_longer_than_the_bridge_are_kept():
    later = 10 + FILL_BRIDGE_MINUTES + 1
    rows = [_row("13:10", 1000, "live")]
    rows += [_row(f"13:{m}", 1000 + m, "backfill") for m in range(11, later)]
    rows.append(_row(f"13:{later}", 2000, "live"))
    assert len(drop_bridged_fills(rows)) == len(rows)


def test_a_filled_morning_and_a_filled_close_are_kept():
    rows = [
        _row("09:16", 1000, "backfill"),
        _row("09:17", 1100, "backfill"),
        _row("09:18", 1200, "live"),
        _row("15:39", 1300, "live"),
        _row("15:40", 1250, "backfill"),
    ]
    assert len(drop_bridged_fills(rows)) == len(rows)


def test_each_contract_is_judged_on_its_own_readings():
    put = "NIFTY08DEC2626000PE"
    rows = [
        _row("13:13", 1000, "live"),
        _row("13:13", 5000, "live", symbol=put),
        _row("13:14", 900, "backfill"),
        _row("13:14", 5100, "backfill", symbol=put),
        _row("13:15", 1000, "live"),
    ]
    kept = [
        (r["symbol"][-2:], r["sample_time"].strftime("%H:%M")) for r in drop_bridged_fills(rows)
    ]
    # The call's fill sits between live readings; the put has no live reading after its fill.
    assert kept == [("CE", "13:13"), ("PE", "13:13"), ("PE", "13:14"), ("CE", "13:15")]


def test_writer_flow_no_longer_reads_a_false_unwind_and_rebuild():
    rows = [
        _row("13:12", 27300000, "feed"),
        _row("13:13", 27404390, "feed"),
        _row("13:14", 21026655, "backfill"),
        _row("13:15", 25650820, "feed"),
    ]
    changes = [
        c["oi_change"]
        for c in analyse(drop_bridged_fills(rows), FlowSettings(step_seconds=60))["cells"]
    ]
    assert changes == [104390, 25650820 - 27404390]
    # Read with the fill, the same minutes drew a 64 lakh unwind and a 46 lakh rebuild.
    raw = [c["oi_change"] for c in analyse(rows, FlowSettings(step_seconds=60))["cells"]]
    assert raw == [104390, 21026655 - 27404390, 25650820 - 21026655]
