"""Finished vega lines of past days, one Parquet file per underlying and year (fork).

``db/vega_history/NIFTY/2026.parquet`` holds one row per minute: the change in
call vega and put vega since that day's open, for the Auto and the Fixed strike
window. ``days.json`` beside it says for every day that was looked at what the
lines were made from, or why there are none. The option prices behind the lines
are not kept here: many of these days OpenAlgo has no contract of any more.

A file is written under another name and then renamed, so a reader never meets
half of one. The evening run and the build scripts write, never a request, and
they take turns on an underlying through a lock file.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from typing import Any, TextIO

import pandas as pd

try:
    import fcntl
except ImportError:  # Windows, where only the evening run writes
    fcntl = None  # type: ignore[assignment]  # absent on Windows

COLUMNS = ["time", "ce_auto", "pe_auto", "ce_fixed", "pe_fixed"]
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_NAME = re.compile(r"^[A-Z0-9][A-Z0-9&-]{0,29}$")
_IST_SECONDS = 19_800
_LOCK_WAIT_S = 30.0


def data_dir() -> str:
    """Root of the store, read at call time so tests and scripts can point it elsewhere."""
    raw = os.getenv("VEGA_HISTORY_DIR", "").strip().strip("'\"") or "db/vega_history"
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


def _replace(path: str, write: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = f"{path}.tmp"
    write(part)
    os.replace(part, path)


@contextmanager
def _alone(folder: str) -> Iterator[None]:
    """Hold an underlying's folder for one write, against other processes too."""
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, ".lock"), "w", encoding="utf-8") as turn:
        _take(turn)
        yield  # closing the file gives the turn back


def _take(turn: TextIO) -> None:
    """Wait for the other writer, a moment at a time: a wait in C would stop every request."""
    if fcntl is None:
        return
    deadline = time.monotonic() + _LOCK_WAIT_S
    while True:
        try:
            return fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() > deadline:
                raise
        time.sleep(0.05)


def day_notes(underlying: str) -> dict[str, dict[str, Any]]:
    """{"2026-12-24": what its lines were made from, or {"missing": reason}}."""
    path = os.path.join(_folder(underlying), "days.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as file:
        notes = json.load(file)
    return dict(notes)


def save(
    underlying: str, lines: Mapping[date, pd.DataFrame], notes: Mapping[date, dict[str, Any]]
) -> None:
    """Add or replace days. `notes` names every day looked at, with lines or without.

    The lines go first: a stop between the two leaves a day that is worked out
    again, never one that is named and has no lines.
    """
    folder = _folder(underlying)
    with _alone(folder):
        _save(underlying, folder, lines, notes)


def _save(
    underlying: str,
    folder: str,
    lines: Mapping[date, pd.DataFrame],
    notes: Mapping[date, dict[str, Any]],
) -> None:
    by_year: dict[int, list[pd.DataFrame]] = {}
    for day, rows in lines.items():
        by_year.setdefault(day.year, []).append(rows[COLUMNS])
    for year, frames in by_year.items():
        path = os.path.join(folder, f"{year}.parquet")
        fresh = pd.concat(frames, ignore_index=True)
        if os.path.exists(path):
            kept = pd.read_parquet(path)
            replaced = set(_day_number(fresh["time"]))
            kept = kept[~_day_number(kept["time"]).isin(replaced)]
            fresh = pd.concat([kept, fresh], ignore_index=True)
        fresh = fresh.sort_values("time").astype(dict.fromkeys(COLUMNS[1:], "float32"))
        _replace(
            path, lambda part, rows=fresh: rows.to_parquet(part, index=False, compression="zstd")
        )
    merged = day_notes(underlying) | {day.isoformat(): note for day, note in notes.items()}
    text = json.dumps(dict(sorted(merged.items())), separators=(",", ":"))

    def write(part: str) -> None:
        with open(part, "w", encoding="utf-8") as file:
            file.write(text)

    _replace(os.path.join(folder, "days.json"), write)


def _day_number(times: pd.Series) -> pd.Series:
    return (times + _IST_SECONDS) // 86_400


def load(underlying: str, first: date, last: date) -> pd.DataFrame:
    """The minutes of the days from `first` to `last`, both included; empty without any."""
    epoch = date(1970, 1, 1)
    lo = (first - epoch).days * 86_400 - _IST_SECONDS
    hi = ((last - epoch).days + 1) * 86_400 - _IST_SECONDS
    frames = []
    for year in range(first.year, last.year + 1):
        path = os.path.join(_folder(underlying), f"{year}.parquet")
        if os.path.exists(path):
            frames.append(pd.read_parquet(path, filters=[("time", ">=", lo), ("time", "<", hi)]))
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    return pd.concat(frames, ignore_index=True)
