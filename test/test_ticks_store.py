"""Tick store (Parquet lake + DuckDB resample) round-trip and correctness tests."""

from datetime import UTC, date, datetime, timezone

import pytest

import database.ticks_store as ts


@pytest.fixture
def lake(tmp_path, monkeypatch):
    monkeypatch.setenv("TICKS_DATA_DIR", str(tmp_path / "ticks"))
    # Reset the module-level writer handle / sequence between tests.
    ts._writer_handle = None
    ts._seq = 0
    assert ts.claim_writer()
    yield ts
    ts.release_writer()


def _tick(ltt_ms, ltp, volume, oi, with_depth=True):
    data = {
        "ltp": ltp,
        "average_price": ltp,
        "volume": volume,
        "oi": oi,
        "total_buy_quantity": 10,
        "total_sell_quantity": 20,
        "open": 100.0,
        "high": 120.0,
        "low": 90.0,
        "close": 99.0,
        "ltt": ltt_ms,
        "timestamp": ltt_ms + 15,
    }
    if with_depth:
        data["depth"] = {
            "buy": [{"price": ltp - 0.1, "quantity": 5}, {"price": ltp - 0.2, "quantity": 9}],
            "sell": [{"price": ltp + 0.1, "quantity": 7}],
        }
    return data


def _write_minute(lake, symbol, base_ms, n, v0=1000, oi0=50000):
    rows = [
        lake.row_from_tick(
            symbol,
            "NFO",
            "NIFTY",
            _tick(base_ms + i * 1000, 100.0 + (i % 5), v0 + i * 5, oi0 + i),
            date(2026, 11, 18),
        )
        for i in range(n)
    ]
    return lake.write_batch(rows)


def test_write_and_query_roundtrip(lake):
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    assert _write_minute(lake, "NIFTY18NOV2524000CE", base, 30) == 30

    df = lake.query_ticks("NIFTY18NOV2524000CE", "2026-11-18", "2026-11-18")
    assert len(df) == 30
    row = df.iloc[0]
    # Depth flattened; order counts null (Upstox sends none).
    assert row["bid_px_1"] == pytest.approx(99.9)
    assert int(row["bid_qty_1"]) == 5
    assert int(row["bid_qty_2"]) == 9
    import pandas as pd

    assert pd.isna(row["bid_ord_1"])  # Upstox sends no order counts
    assert int(row["oi"]) == 50000
    # Hive partition columns recovered from the path.
    assert str(row["underlying"]) == "NIFTY"


def test_query_filters_by_symbol_and_date(lake):
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    _write_minute(lake, "AAA18NOV2524000CE", base, 10)
    _write_minute(lake, "BBB18NOV2524000CE", base, 7)
    assert len(lake.query_ticks("AAA18NOV2524000CE", "2026-11-18", "2026-11-18")) == 10
    assert (
        len(
            lake.query_ticks(["AAA18NOV2524000CE", "BBB18NOV2524000CE"], "2026-11-18", "2026-11-18")
        )
        == 17
    )
    # A date with no data is empty, not an error.
    assert lake.query_ticks("AAA18NOV2524000CE", "2026-11-19", "2026-11-19").empty


def test_resample_to_1m_bars(lake):
    # Two whole UTC minutes, 60 ticks each; volume is cumulative.
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    _write_minute(lake, "NIFTY18NOV2524000CE", base, 120, v0=1000, oi0=50000)

    bars = lake.get_ohlcv("NIFTY18NOV2524000CE", "NFO", "1m", base // 1000 - 5, base // 1000 + 200)
    assert len(bars) == 2
    first = bars.iloc[0]
    # ltp cycles 100..104; high is 104, low 100.
    assert first["high"] == pytest.approx(104.0)
    assert first["low"] == pytest.approx(100.0)
    # Cumulative volume delta across the 60 ticks of the minute = 59*5 = 295.
    assert int(first["volume"]) == 295
    # The next minute's first tick added 5 too, against the minute before it.
    assert int(bars.iloc[1]["volume"]) == 300
    # OI is the last value in the bucket.
    assert int(first["oi"]) == 50059


def test_compaction_preserves_rows_and_reduces_files(lake):
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    for k in range(4):  # four separate part-files
        _write_minute(lake, "NIFTY18NOV2524000CE", base + k * 60000, 10)
    assert lake.data_stats()["files"] == 4
    assert lake.compact_day("2026-11-18") == 1
    assert lake.data_stats()["files"] == 1
    assert len(lake.query_ticks("NIFTY18NOV2524000CE", "2026-11-18", "2026-11-18")) == 40


def test_row_from_tick_handles_missing_fields(lake):
    row = lake.row_from_tick("X", "NFO", "NIFTY", {"ltp": 5.0}, date(2026, 11, 18))
    assert row["ltp"] == 5.0
    assert row["oi"] is None
    assert row["bid_px_1"] is None
    # ltt in seconds is normalised up to ms.
    row2 = lake.row_from_tick(
        "X", "NFO", "NIFTY", {"ltp": 5.0, "ltt": 1_700_000_000}, date(2026, 11, 18)
    )
    assert row2["ts_exch"] == 1_700_000_000_000


def test_empty_lake_reads_are_safe(lake):
    assert lake.query_ticks("NONE", "2026-11-18", "2026-11-18").empty
    assert lake.get_ohlcv("NONE", "NFO", "1m").empty
    assert lake.available_days() == []


def test_interval_parser_handles_seconds():
    # The bug this guards: an unparsed interval silently fell back to 60s, so
    # every second request returned one-minute bars.
    assert ts._interval_seconds("1s") == 1
    assert ts._interval_seconds("5s") == 5
    assert ts._interval_seconds("45s") == 45
    assert ts._interval_seconds("1m") == 60
    assert ts._interval_seconds("5m") == 300
    assert ts._interval_seconds("1h") == 3600
    assert ts._interval_seconds("garbage") == 60


def test_resample_to_second_bars(lake):
    # 60 ticks, one per second, spanning one UTC minute.
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    rows = [
        lake.row_from_tick(
            "X",
            "NFO",
            "NIFTY",
            {
                "ltp": 100.0 + (i % 5),
                "volume": 1000 + i * 2,
                "oi": 5000 + i,
                "ltt": base + i * 1000,
                "timestamp": base + i * 1000,
            },
            date(2026, 11, 18),
        )
        for i in range(60)
    ]
    lake.write_batch(rows)
    s = base // 1000
    assert len(lake.get_ohlcv("X", "NFO", "5s", s - 5, s + 120)) == 12  # 60 / 5
    assert len(lake.get_ohlcv("X", "NFO", "15s", s - 5, s + 120)) == 4  # 60 / 15
    assert len(lake.get_ohlcv("X", "NFO", "1m", s - 5, s + 120)) == 1


# --- a read never meets a file still being written (1-Dec-2026) -------------


def test_a_half_written_compaction_file_is_not_read(lake, monkeypatch):
    """The 1-Dec-2026 error: a history read during compaction met the temp file."""
    import os

    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    for k in range(2):
        _write_minute(lake, "NIFTY18NOV2524000CE", base + k * 60000, 10)
    seen = []
    real_replace = os.replace

    def replace(src, dst):
        # Mid-compaction, before the rename: a reader must still get the rows.
        if str(dst).endswith("compacted.parquet"):
            with open(src, "r+b") as f:  # as if the copy were still writing it
                f.truncate(10)
            seen.append(len(lake.query_ticks("NIFTY18NOV2524000CE", "2026-11-18", "2026-11-18")))
            raise OSError("stop before the rename")
        return real_replace(src, dst)

    monkeypatch.setattr(ts.os, "replace", replace)
    assert lake.compact_day("2026-11-18") == 0
    # The read ran and did not raise on the half-written file.
    assert len(seen) == 1


def test_part_files_appear_whole_and_strays_are_cleared(lake):
    import glob
    import os

    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    _write_minute(lake, "NIFTY18NOV2524000CE", base, 5)
    under = _part_dir(lake)
    assert glob.glob(os.path.join(under, "*.tmp")) == []
    with open(os.path.join(under, "part-cutoff.parquet.tmp"), "wb") as f:
        f.write(b"PAR")  # a write a restart cut off
    assert len(lake.query_ticks("NIFTY18NOV2524000CE", "2026-11-18", "2026-11-18")) == 5
    lake.compact_day("2026-11-18")
    assert glob.glob(os.path.join(under, "*.tmp")) == []


def _part_dir(lake):
    import glob
    import os

    return glob.glob(os.path.join(os.environ["TICKS_DATA_DIR"], "date=2026-11-18", "underlying=*"))[
        0
    ]


# --- packing a day loses nothing and leaves the app its memory (1-Jan-2027) ---

_BASE_MS = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
_CALL = "NIFTY18NOV2524000CE"


def _stored(lake):
    """The exchange time of every tick kept for the day, oldest first."""
    return sorted(int(t) for t in lake.query_ticks(_CALL, "2026-11-18", "2026-11-18")["ts_exch"])


def _four_parts(lake):
    for k in range(4):
        _write_minute(lake, _CALL, _BASE_MS + k * 60000, 10)
    return _stored(lake)


def test_the_packed_file_is_in_place_before_any_part_goes(lake, monkeypatch):
    """No broker sends a day's ticks again, so a crash may not fall between the two."""
    import os

    _four_parts(lake)
    packed = os.path.join(_part_dir(lake), "compacted.parquet")
    in_place = []
    real_remove = os.remove

    def remove(path):
        in_place.append(os.path.exists(packed))
        real_remove(path)

    monkeypatch.setattr(ts.os, "remove", remove)
    assert lake.compact_day("2026-11-18") == 1
    assert in_place == [True] * 4


def test_a_packing_cut_short_keeps_every_tick_and_the_next_one_keeps_each_once(lake, monkeypatch):
    before = _four_parts(lake)

    def killed(_path):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(ts.os, "remove", killed)
        with pytest.raises(KeyboardInterrupt):
            lake.compact_day("2026-11-18")
    assert set(_stored(lake)) == set(before)

    assert lake.compact_day("2026-11-18") == 1
    assert lake.data_stats()["files"] == 1
    assert _stored(lake) == before


def test_a_tick_recorded_while_the_day_is_packed_is_kept_once(lake, monkeypatch):
    """The recorder is still writing when the packing starts."""
    from contextlib import contextmanager

    before = _four_parts(lake)
    late_ms = _BASE_MS + 9 * 60000
    real_duck = ts._duck

    @contextmanager
    def duck_after_a_late_tick():
        monkeypatch.setattr(ts, "_duck", real_duck)
        _write_minute(lake, _CALL, late_ms, 1)  # after the parts were listed
        with real_duck() as conn:
            yield conn

    monkeypatch.setattr(ts, "_duck", duck_after_a_late_tick)
    lake.compact_day("2026-11-18")
    assert _stored(lake) == [*before, late_ms]
    lake.compact_day("2026-11-18")
    assert _stored(lake) == [*before, late_ms]


def test_packing_has_a_memory_limit_of_its_own(lake, monkeypatch):
    """Without one DuckDB takes what it likes: 5.4 GB for one NIFTY day, on a 12 GB server."""
    from contextlib import contextmanager

    _four_parts(lake)
    limits = []
    real_duck = ts._duck

    @contextmanager
    def watched():
        with real_duck() as conn:
            yield conn
            limits.append(conn.execute("SELECT current_setting('memory_limit')").fetchone()[0])

    monkeypatch.setattr(ts, "_duck", watched)
    lake.compact_day("2026-11-18")
    assert limits == ["953.6 MiB"]  # DuckDB's own wording of 1GB


def test_a_day_the_app_was_down_for_is_packed_by_the_next_run(lake):
    """Packing runs once a day at 16:05; a restart then left that day in thousands of files."""
    from services.tick_capture_service import TickCapture

    _four_parts(lake)
    TickCapture.__new__(TickCapture)._run_compaction()
    assert lake.data_stats()["files"] == 1


def test_one_second_bars_carry_the_volume_of_a_single_tick(lake):
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    _write_minute(lake, "NIFTY18NOV2524000CE", base, 4)
    bars = lake.get_ohlcv("NIFTY18NOV2524000CE", "NFO", "1s")
    assert [int(v) for v in bars["volume"]] == [0, 5, 5, 5]


def test_yesterdays_volume_repeated_before_the_open_hides_nothing(lake):
    """Until a contract trades, the feed sends the last session's volume again."""
    opening = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    ticks = [(opening - 86_400_000, 900_000), (opening, 50), (opening + 1000, 80)]
    rows = [
        lake.row_from_tick("X", "NFO", "NIFTY", _tick(at, 100.0, vol, 1), date(2026, 11, 18))
        for at, vol in ticks
    ]
    lake.write_batch(rows)
    bars = lake.get_ohlcv("X", "NFO", "1m", opening // 1000, opening // 1000 + 60)
    assert [int(v) for v in bars["volume"]] == [30]
    whole = lake.get_ohlcv("X", "NFO", "1m")
    assert [int(v) for v in whole["volume"]] == [0, 30]


def test_volume_missed_in_a_recording_break_is_not_put_in_one_bar(lake):
    """A strike leaves the recorded window and comes back with an hour's volume."""
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    hour = base + 3_600_000
    ticks = [(base, 100), (base + 45_000, 150), (hour, 90_000), (hour + 1000, 90_030)]
    lake.write_batch(
        [
            lake.row_from_tick("X", "NFO", "NIFTY", _tick(at, 100.0, vol, 1), date(2026, 11, 18))
            for at, vol in ticks
        ]
    )
    bars = lake.get_ohlcv("X", "NFO", "1m")
    assert [int(v) for v in bars["volume"]] == [50, 30]


def test_a_trade_after_minutes_without_one_still_counts(lake):
    """Only the order book moved for three minutes, so the contract was being recorded."""
    base = int(datetime(2026, 11, 18, 4, 0, tzinfo=UTC).timestamp() * 1000)
    book = [{**_tick(base, 100.0, 500, 1), "timestamp": base + 10_000 * i} for i in range(19)]
    trade = _tick(base + 185_000, 100.0, 575, 1)
    lake.write_batch(
        [lake.row_from_tick("X", "NFO", "NIFTY", t, date(2026, 11, 18)) for t in [*book, trade]]
    )
    bars = lake.get_ohlcv("X", "NFO", "1m")
    assert [int(v) for v in bars["volume"]] == [0, 75]
