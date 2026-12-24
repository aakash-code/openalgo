"""A Parquet lake of what was collected minute by minute, one compact file per day (fork).

``<root>/date=2026-12-22/day.parquet``. While the session runs, the same rows
are in ``part-*.parquet`` files, joined into ``day.parquet`` after the close. A
file is written under another name and then renamed, so a reader never meets
half of one. One writer per lake.
"""

from __future__ import annotations

import glob
import os
import shutil
from collections.abc import Sequence
from datetime import date
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

DAY_FILE = "day.parquet"
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ROW_GROUP = 20_000


class MinuteLake:
    """Rows of `columns`, one per symbol and minute, sorted so one `sort_by` value reads fast."""

    def __init__(self, env: str, default: str, columns: Sequence[str], sort_by: str = "symbol"):
        self._env = env
        self._default = default
        self.columns = list(columns)
        self._sort_by = sort_by

    def data_dir(self) -> str:
        """Root of the lake, read at call time so tests can point it elsewhere."""
        raw = os.getenv(self._env, "").strip().strip("'\"") or self._default
        return raw if os.path.isabs(raw) else os.path.join(_ROOT, raw)

    def _folder(self, day: date) -> str:
        return os.path.join(self.data_dir(), f"date={day.isoformat()}")

    def _write(self, rows: pd.DataFrame, path: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        rows[self.columns].to_parquet(
            tmp, index=False, compression="zstd", row_group_size=_ROW_GROUP
        )
        os.replace(tmp, path)

    def write_part(self, day: date, rows: pd.DataFrame) -> None:
        """Keep the minutes collected since the last part of a running session."""
        if not rows.empty:
            self._write(
                rows, os.path.join(self._folder(day), f"part-{rows['minute'].max():%H%M}.parquet")
            )

    def load_parts(self, day: date) -> pd.DataFrame:
        """Everything kept for a day so far; empty when nothing is."""
        paths = [os.path.join(self._folder(day), DAY_FILE)]
        paths += sorted(glob.glob(os.path.join(self._folder(day), "part-*.parquet")))
        frames = [pd.read_parquet(p) for p in paths if os.path.exists(p)]
        if not frames:
            return pd.DataFrame(columns=self.columns)
        whole = pd.concat(frames, ignore_index=True)
        return whole.drop_duplicates(["symbol", "minute"], keep="last")

    def finish_day(self, day: date) -> int:
        """Join a day's parts into its one file, and only then drop them. Returns its rows."""
        parts = glob.glob(os.path.join(self._folder(day), "part-*.parquet"))
        if not parts:
            return 0
        order = list(dict.fromkeys([self._sort_by, "symbol", "minute"]))
        rows = self.load_parts(day).sort_values(order)
        self._write(rows, os.path.join(self._folder(day), DAY_FILE))
        for path in parts:
            os.remove(path)
        return len(rows)

    def load(self, day: date, key: str) -> pd.DataFrame | None:
        """A finished day's rows of one `sort_by` value by minute, or None when it has none."""
        path = os.path.join(self._folder(day), DAY_FILE)
        if not os.path.exists(path):
            return None
        rows = pd.read_parquet(path, filters=[(self._sort_by, "==", key)])
        return None if rows.empty else rows.sort_values("minute")

    def load_many(self, day: date, keys: Sequence[str]) -> pd.DataFrame:
        """A finished day's rows of several `sort_by` values, in one read; empty without any."""
        path = os.path.join(self._folder(day), DAY_FILE)
        if not keys or not os.path.exists(path):
            return pd.DataFrame(columns=self.columns)
        return pd.read_parquet(path, filters=[(self._sort_by, "in", list(keys))])

    def minutes_of(self, day: date) -> dict[str, int]:
        """{symbol: minutes kept} of a finished day; empty when the day is not kept."""
        path = os.path.join(self._folder(day), DAY_FILE)
        if not os.path.exists(path):
            return {}
        counts = pq.read_table(path, columns=["symbol"]).column("symbol").value_counts()
        return {str(one["values"]): int(one["counts"]) for one in counts.to_pylist()}

    def days_kept(self) -> list[date]:
        """The finished days kept, oldest first."""
        found = glob.glob(os.path.join(self.data_dir(), "date=*", DAY_FILE))
        return sorted(date.fromisoformat(os.path.basename(os.path.dirname(p))[5:]) for p in found)

    def unfinished_days(self, today: date) -> list[date]:
        """Earlier days whose parts were never joined (OpenAlgo was stopped at the close)."""
        found = glob.glob(os.path.join(self.data_dir(), "date=*", "part-*.parquet"))
        days = {date.fromisoformat(os.path.basename(os.path.dirname(p))[5:]) for p in found}
        return sorted(d for d in days if d < today)

    def prune(self, keep_days: int) -> int:
        """Drop the oldest finished days beyond `keep_days`. Returns how many."""
        old = self.days_kept()[:-keep_days] if keep_days > 0 else []
        for day in old:
            shutil.rmtree(self._folder(day))
        return len(old)

    def summary(self) -> dict[str, Any]:
        """Days kept and their size, for the status command."""
        files = glob.glob(os.path.join(self.data_dir(), "date=*", "*.parquet"))
        days = self.days_kept()
        return {
            "days": len(days),
            "first": days[0].isoformat() if days else None,
            "last": days[-1].isoformat() if days else None,
            "megabytes": round(sum(os.path.getsize(p) for p in files) / 1e6, 1),
        }
