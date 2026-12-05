"""
Settings search for the ATM Straddle VWAP backtest: every combination is run
on the same days in one pass over the data. Pick on 2021-2023 (in sample),
then check the pick on 2024-2026 (out of sample).

    uv run python workspace/execution/straddle_vwap/grid_straddle_vwap.py --years 2021 2022 [--out grid_2021_2022.csv]
"""

import argparse
import itertools
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backtest_straddle_vwap as B  # noqa: E402

GRID = {
    "exit_minutes": [10, 15, 20, 30],
    "max_trades": [1, 2, 3, 10],
    "no_entry_after": [None, "14:00"],
    "entry_start": ["09:20", "09:45"],
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", nargs="+", type=int, required=True)
    ap.add_argument("--slippage", type=float, default=0.25)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    configs = [dict(zip(GRID, v, strict=True)) for v in itertools.product(*GRID.values())]
    rows = []
    for y in a.years:
        for d, day_rows in B.year_rows(y):
            cache = {}
            for i, c in enumerate(configs):
                args = SimpleNamespace(slippage=a.slippage, lots=1, roll=False, **c)
                for t in B.run_day(d, day_rows, args, cache):
                    t["config"] = i
                    rows.append(t)
        print("done", y, flush=True)
    tr = pd.DataFrame(rows)
    tr.to_parquet(a.out)
    print("saved", a.out, len(tr))


if __name__ == "__main__":
    main()
