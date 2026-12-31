"""Open interest built or closed through past days, for the chart's OI Change bars (fork).

``db/oi_history/NIFTY/2026.parquet`` holds one row per minute, expiry and strike
window: how much call and put open interest has changed since the close of the
session before. ``db/oi_history/NIFTY/days/2026-12-24.parquet`` holds the same for
every contract, at the minutes it changed, which is what a trader's own choice of
strikes is added up from.

A file is written under another name and then renamed, so a reader never meets
half of one. The evening run and the build script write, never a request, and one
of them at a time.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from datetime import date

import pandas as pd

TOTALS = ["time", "expiry", "window", "call", "put"]
CONTRACTS = ["time", "expiry", "strike", "side", "change"]
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_NAME = re.compile(r"^[A-Z0-9][A-Z0-9&-]{0,29}$")
_IST_SECONDS = 19_800


def data_dir() -> str:
    """Root of the store, read at call time so tests and scripts can point it elsewhere."""
    raw = os.getenv("OI_HISTORY_DIR", "").strip().strip("'\"") or "db/oi_history"
    return raw if os.path.isabs(raw) else os.path.join(_ROOT, raw)


def _folder(underlying: str) -> str:
    """The folder of an underlying.

    Raises:
        ValueError: the name could not be an underlying's, so it is never used as a path.
    """
    name = underlying.strip().upper()
    if not _NAME.match(name):
        raise ValueError("not an underlying")
    return os.path.join(data_dir(), name)


def _write(rows: pd.DataFrame, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = f"{path}.tmp"
    rows.to_parquet(part, index=False, compression="zstd")
    os.replace(part, path)


def day_number(times: pd.Series) -> pd.Series:
    """The IST day of each UTC second, counted from 1-Jan-1970."""
    return (times + _IST_SECONDS) // 86_400


def _bounds(first: date, last: date) -> tuple[int, int]:
    epoch = date(1970, 1, 1)
    return (
        (first - epoch).days * 86_400 - _IST_SECONDS,
        ((last - epoch).days + 1) * 86_400 - _IST_SECONDS,
    )


def save_contracts(underlying: str, day: date, rows: pd.DataFrame) -> None:
    """Keep one day's contracts, replacing what the day held."""
    path = os.path.join(_folder(underlying), "days", f"{day.isoformat()}.parquet")
    _write(rows[CONTRACTS].sort_values(["expiry", "strike", "side", "time"]), path)


def save_totals(underlying: str, rows: pd.DataFrame) -> None:
    """Add or replace the days in `rows`. Saved after the contracts: a day here is a whole day."""
    for year, fresh in rows.groupby(pd.to_datetime(rows["time"] + _IST_SECONDS, unit="s").dt.year):
        path = os.path.join(_folder(underlying), f"{year}.parquet")
        merged = fresh[TOTALS]
        if os.path.exists(path):
            kept = pd.read_parquet(path)
            kept = kept[~day_number(kept["time"]).isin(set(day_number(fresh["time"])))]
            merged = pd.concat([kept, merged], ignore_index=True)
        _write(merged.sort_values(["window", "expiry", "time"]), path)


def load_totals(underlying: str, first: date, last: date, window: int) -> pd.DataFrame:
    """One strike window's minutes of the days from `first` to `last`; empty without any."""
    lo, hi = _bounds(first, last)
    frames = []
    for year in range(first.year, last.year + 1):
        path = os.path.join(_folder(underlying), f"{year}.parquet")
        if os.path.exists(path):
            wanted = [("window", "==", window), ("time", ">=", lo), ("time", "<", hi)]
            frames.append(pd.read_parquet(path, filters=wanted))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=TOTALS)


def load_contracts(underlying: str, day: date, strikes: Sequence[float]) -> pd.DataFrame:
    """The contracts of `strikes` on one day, at the minutes they changed; empty without any."""
    path = os.path.join(_folder(underlying), "days", f"{day.isoformat()}.parquet")
    if not strikes or not os.path.exists(path):
        return pd.DataFrame(columns=CONTRACTS)
    return pd.read_parquet(path, filters=[("strike", "in", [float(k) for k in strikes])])


def days_kept(underlying: str) -> set[date]:
    """The days whose totals are held."""
    folder = _folder(underlying)
    if not os.path.isdir(folder):
        return set()
    held: set[date] = set()
    for name in os.listdir(folder):
        if re.fullmatch(r"\d{4}\.parquet", name):
            times = pd.read_parquet(os.path.join(folder, name), columns=["time"])["time"]
            held |= {date.fromordinal(719_163 + int(n)) for n in day_number(times).unique()}
    return held
