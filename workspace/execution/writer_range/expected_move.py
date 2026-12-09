"""Which expected-move formula lands the close beyond it on about 32% of days.

Reads the rows study.py wrote (NIFTY, May-2021 to Jul-2026). Compares the move
Option Levels shows now (0.8 x the at-the-money straddle, scaled to one session
in calendar time) with one standard deviation taken as 1.253 straddles and
spread over the trading sessions left to expiry, today's remaining minutes
against each later session with the night before it. The night's weight is
chosen on 2021-23 and the result is judged on 2024-26.

Run: uv run python workspace/execution/writer_range/expected_move.py
"""

import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from utils.logging import get_logger  # noqa: E402

logger = get_logger(__name__)

HF = "/Users/Shared/Project/market-data/hf-india-options-1m"
DATA = Path("/Users/Shared/Project/market-data/writer_range")
SESSION_MINUTES = 375  # NSE index, 09:15 to 15:30
CLOSE_MINUTE = 15 * 60 + 30
ONE_SD = 1 / np.sqrt(2 / np.pi)  # an at-the-money straddle is about 0.798 of one
TARGET = 0.32
TIMES = ["09:20", "10:00", "12:00", "14:00"]


def load() -> pd.DataFrame:
    """Rows with the sessions left to expiry and the minutes left today."""
    calendar = duckdb.sql(
        "select distinct cast(timestamp at time zone 'Asia/Kolkata' as date) d "
        f"from '{HF}/index/NIFTY.parquet' order by 1"
    ).df()
    index = {d: i for i, d in enumerate(pd.to_datetime(calendar.d).dt.date)}
    files = sorted(DATA.glob("rows_20*.csv"))
    df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    df = df.dropna(subset=["straddle", "move_day", "close", "spot"])
    df = df[df.straddle > 0].copy()
    df["d"] = pd.to_datetime(df.day).dt.date
    df["e"] = pd.to_datetime(df.expiry).dt.date
    df = df[df.d.isin(index) & df.e.isin(index)].copy()
    df["n"] = [index[e] - index[d] for d, e in zip(df.d, df.e, strict=True)]
    hm = df["at"].str.split(":", expand=True).astype(int)
    df["m"] = CLOSE_MINUTE - (hm[0] * 60 + hm[1])
    df["moved"] = (df.close - df.spot).abs()
    df["year"] = df.day.str[:4].astype(int)
    df["bucket"] = pd.cut(df.n, [-1, 0, 1, 2, 4, 30], labels=["0", "1", "2", "3-4", "5+"])
    return df[df["at"].isin(TIMES)].reset_index(drop=True)


def corrected(df: pd.DataFrame, night: float) -> pd.Series:
    """One standard deviation from now to today's close."""
    later = df.n * SESSION_MINUTES * (1 + night)
    return ONE_SD * df.straddle * np.sqrt(df.m / (df.m + later))


def beyond_table(df: pd.DataFrame, move: pd.Series) -> str:
    """Share of closes beyond the move, by sessions to expiry and time."""
    beyond = df.assign(beyond=df.moved > move)
    table = beyond.pivot_table(
        index="bucket", columns="at", values="beyond", aggfunc="mean", observed=True
    )
    days = beyond[beyond["at"] == TIMES[0]].groupby("bucket", observed=True).size()
    table = (100 * table[TIMES]).round(0)
    table["days"] = days
    return table.to_string()


def choose_night(train: pd.DataFrame) -> float:
    """The night weight that puts 2021-23's non-expiry 09:20 closes on 32%."""
    opening = train[(train.n > 0) & (train["at"] == TIMES[0])]
    grid = np.arange(0, 3.001, 0.05)
    rates = [(opening.moved > corrected(opening, g)).mean() for g in grid]
    return round(float(grid[int(np.argmin([abs(r - TARGET) for r in rates]))]), 2)


def main() -> None:
    df = load()
    train, test = df[df.year <= 2023], df[df.year >= 2024]
    night = choose_night(train)
    parts = [
        "Close beyond the move, % of days (target 32), by sessions to expiry",
        f"\nNow, 2024-26:\n{beyond_table(test, test.move_day)}",
        f"\nNight weight chosen on 2021-23: {night}",
        f"\nCorrected, 2021-23:\n{beyond_table(train, corrected(train, night))}",
        f"\nCorrected, 2024-26:\n{beyond_table(test, corrected(test, night))}",
        f"\nCorrected with no night weight, 2024-26:\n{beyond_table(test, corrected(test, 0.0))}",
    ]
    text = "\n".join(parts)
    (Path(__file__).parent / "report_expected_move.txt").write_text(text + "\n")
    logger.info("\n%s", text)


if __name__ == "__main__":
    main()
