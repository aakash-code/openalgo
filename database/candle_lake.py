"""One-minute candles of every F&O stock's contracts, one compact file per day.

``db/candles_1m/date=2026-12-22/day.parquet`` holds one row per contract and
minute: symbol, minute (IST), open, high, low, close, volume. A minute the
collector looked at in which the contract had not traded has empty prices, so
"no trade" and "not collected" are never confused. While the session runs, the
same rows are in ``part-*.parquet`` files, joined into ``day.parquet`` after the
close. DuckDB reads the whole lake as one table::

    SELECT * FROM read_parquet('db/candles_1m/*/day.parquet', hive_partitioning=true)

The seven recorded indices and commodities are not here: their minutes are in
the OI Flow record and Historify already. One writer, the collector
(services/minute_collector.py). A file is written under another name and then
renamed, so a reader never meets half of one.
"""

from __future__ import annotations

import glob
import os
import shutil
from datetime import date
from typing import Any

import pandas as pd

from utils.logging import get_logger

logger = get_logger(__name__)

COLUMNS = ["symbol", "minute", "open", "high", "low", "close", "volume"]
DAY_FILE = "day.parquet"
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ROW_GROUP = 20_000


def data_dir() -> str:
    """Root of the lake, read at call time so tests can point it elsewhere."""
    raw = os.getenv("CANDLE_LAKE_DIR", "").strip().strip("'\"") or "db/candles_1m"
    return raw if os.path.isabs(raw) else os.path.join(_ROOT, raw)


def _folder(day: date) -> str:
    return os.path.join(data_dir(), f"date={day.isoformat()}")


def _write(rows: pd.DataFrame, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    rows[COLUMNS].to_parquet(tmp, index=False, compression="zstd", row_group_size=_ROW_GROUP)
    os.replace(tmp, path)


def write_part(day: date, rows: pd.DataFrame) -> None:
    """Keep the minutes collected since the last part of a running session."""
    if not rows.empty:
        _write(rows, os.path.join(_folder(day), f"part-{rows['minute'].max():%H%M}.parquet"))


def load_parts(day: date) -> pd.DataFrame:
    """Everything kept for a day so far; empty when nothing is."""
    paths = [os.path.join(_folder(day), DAY_FILE)]
    paths += sorted(glob.glob(os.path.join(_folder(day), "part-*.parquet")))
    frames = [pd.read_parquet(p) for p in paths if os.path.exists(p)]
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    return pd.concat(frames, ignore_index=True).drop_duplicates(["symbol", "minute"], keep="last")


def finish_day(day: date) -> int:
    """Join a day's parts into its one file, and only then drop them. Returns its rows."""
    parts = glob.glob(os.path.join(_folder(day), "part-*.parquet"))
    if not parts:
        return 0
    rows = load_parts(day).sort_values(["symbol", "minute"])
    _write(rows, os.path.join(_folder(day), DAY_FILE))
    for path in parts:
        os.remove(path)
    return len(rows)


def load_contract(day: date, symbol: str) -> pd.DataFrame | None:
    """One contract's kept minutes of a finished day, or None when it was not collected."""
    path = os.path.join(_folder(day), DAY_FILE)
    if not os.path.exists(path):
        return None
    rows = pd.read_parquet(path, filters=[("symbol", "==", symbol)])
    return None if rows.empty else rows.sort_values("minute")


def days_kept() -> list[date]:
    """The finished days kept, oldest first."""
    found = glob.glob(os.path.join(data_dir(), "date=*", DAY_FILE))
    return sorted(date.fromisoformat(os.path.basename(os.path.dirname(p))[5:]) for p in found)


def unfinished_days(today: date) -> list[date]:
    """Earlier days whose parts were never joined (OpenAlgo was stopped at the close)."""
    found = glob.glob(os.path.join(data_dir(), "date=*", "part-*.parquet"))
    days = {date.fromisoformat(os.path.basename(os.path.dirname(p))[5:]) for p in found}
    return sorted(d for d in days if d < today)


def prune(keep_days: int) -> int:
    """Drop the oldest finished days beyond `keep_days`. Returns how many."""
    old = days_kept()[:-keep_days] if keep_days > 0 else []
    for day in old:
        shutil.rmtree(_folder(day))
    return len(old)


def summary() -> dict[str, Any]:
    """Days kept and their size, for the status command."""
    files = glob.glob(os.path.join(data_dir(), "date=*", "*.parquet"))
    days = days_kept()
    return {
        "days": len(days),
        "first": days[0].isoformat() if days else None,
        "last": days[-1].isoformat() if days else None,
        "megabytes": round(sum(os.path.getsize(p) for p in files) / 1e6, 1),
    }
