"""
Rank the grid search (grid_<year>.parquet) at a chosen size and slippage.

Settings are ranked on 2021-2023 (in sample) and the same settings are then
shown on 2024-2026 (out of sample), which the ranking never saw.

    uv run python workspace/execution/straddle_vwap/rank_grid.py [--lots 20] [--slippage 0.5]
"""

import argparse
import itertools
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backtest_straddle_vwap as B  # noqa: E402
from grid_straddle_vwap import GRID  # noqa: E402


def reprice(t, lots, slip):
    """Net rupees per trade at `lots` and `slip` points per leg (grid ran at 1 lot, 0.25)."""
    extra = slip - 0.25
    q = t["qty"] * lots
    e = t["entry_straddle"] - 2 * extra
    x = t["exit_straddle"] + 2 * extra
    gross = (e - x) * q
    cache = {}

    def ch(a, c, n):
        key = (round(a, 1), round(c, 1), int(n))
        if key not in cache:
            cache[key] = 2 * B.charges("SELL", a / 2, n) + 2 * B.charges("BUY", c / 2, n)
        return cache[key]

    charges = [ch(a, c, n) for a, c, n in zip(e, x, q, strict=True)]
    return gross - pd.Series(charges, index=t.index)


def stats(t):
    daily = t.groupby("date")["net"].sum()
    cum = daily.cumsum()
    years = t.groupby("year")["net"].sum()
    return pd.Series({
        "trades": len(t), "trades_per_day": round(len(t) / max(t["date"].nunique(), 1), 2),
        "net_lakh": round(t["net"].sum() / 1e5, 2), "max_dd_lakh": round((cum - cum.cummax()).min() / 1e5, 2),
        "worst_day_lakh": round(daily.min() / 1e5, 2), "losing_years": int((years < 0).sum()),
        "win_rate_%": round((t["net"] > 0).mean() * 100, 1),
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lots", type=int, default=20)
    ap.add_argument("--slippage", type=float, default=0.5)
    ap.add_argument("--top", type=int, default=12)
    a = ap.parse_args()
    t = pd.concat([pd.read_parquet(p) for p in sorted(HERE.glob("grid_20*.parquet"))], ignore_index=True)
    t["date"] = pd.to_datetime(t["date"])
    t["year"] = t["date"].dt.year
    t["net"] = reprice(t, a.lots, a.slippage)
    configs = [dict(zip(GRID, v, strict=True)) for v in itertools.product(*GRID.values())]
    rows = []
    for i, c in enumerate(configs):
        g = t[t["config"] == i]
        ins, outs = g[g["year"] <= 2023], g[g["year"] >= 2024]
        r = {"config": i, **{k: (v if v is not None else "-") for k, v in c.items()}}
        r.update({f"in_{k}": v for k, v in stats(ins).items()})
        r.update({f"out_{k}": v for k, v in stats(outs).items()})
        r["all_net_lakh"] = round(g["net"].sum() / 1e5, 2)
        rows.append(r)
    res = pd.DataFrame(rows).sort_values("in_net_lakh", ascending=False)
    pd.set_option("display.width", 250)
    cols = ["exit_minutes", "max_trades", "no_entry_after", "entry_start", "in_trades_per_day", "in_net_lakh",
            "in_max_dd_lakh", "in_losing_years", "out_net_lakh", "out_max_dd_lakh", "out_losing_years", "all_net_lakh"]
    print(f"{a.lots} lots, slippage {a.slippage} per leg. Ranked on 2021-2023; 2024-2026 not used to rank.\n")
    print(res[cols].head(a.top).to_string(index=False))
    out = HERE / f"grid_ranked_{a.lots}lots_slip{a.slippage}.csv"
    res.to_csv(out, index=False)
    print("\nAll", len(res), "settings:", out)
    best = res.iloc[0]
    g = t[t["config"] == best["config"]]
    print("\nBest in-sample setting, by year (lakh):")
    print((g.groupby("year")["net"].sum() / 1e5).round(2).to_string())


if __name__ == "__main__":
    main()
