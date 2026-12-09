"""
Judge what the Option Levels readings tell, from study.py's rows: research only.

Two steps, so nothing is chosen by looking at the hold-out:
    uv run python workspace/execution/writer_range/analyse.py train   # 2021-23: fixes rules.json
    uv run python workspace/execution/writer_range/analyse.py test    # 2024-26: applies them once

Every table puts the reading beside a baseline that carries no information:
- walls: the mirrored band (the same distances below and above, swapped), which a
  random walk stays inside exactly as often;
- expiry pin: the mirrored strike (as far from the 13:00 price, on the other side);
- range and gamma: the straddle's own expected move, which every reading must beat;
- direction: a coin, 50%.
Confidence intervals are 95%, bootstrapped over days.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from utils.logging import get_logger  # noqa: E402

logger = get_logger(__name__)

DATA = Path("/Users/Shared/Project/market-data/writer_range")
RULES = DATA / "rules.json"
SPLITS = {"train": (2021, 2022, 2023), "test": (2024, 2025, 2026), "test2024": (2024,)}
RNG = np.random.default_rng(7)
BOOT = 2000
PIN_SHARE = 0.003  # "pinned": the close within 0.3% of the strike
EXTREME = 0.10  # the top and bottom 10% of the writers' lean
FEATURES = ["writing", "pcr_balance", "long_gamma", "flip_gap", "wall_gap", "days_to_expiry"]


def load(split: str) -> pd.DataFrame:
    frames = [pd.read_csv(f) for y in SPLITS[split] if (f := DATA / f"rows_{y}.csv").exists()]
    df = pd.concat(frames, ignore_index=True)
    df["writing"] = (df.near_ce + df.near_pe) / (df.near_ce_open + df.near_pe_open) - 1
    df["pcr_balance"] = -np.abs(np.log(df.near_pe / df.near_ce))
    df["long_gamma"] = df.regime.map({"long": 1.0, "short": -1.0})
    df["flip_gap"] = np.abs(df.spot - df.flip) / df.spot
    df["wall_gap"] = np.minimum(df.spot - df.put_wall, df.call_wall - df.spot) / df.spot
    df["r60"] = (df.hi_60 - df.lo_60) / df.spot
    df["rclose"] = (df.hi_close - df.lo_close) / df.spot
    df["implied"] = df.move_day / df.spot
    return df


def boot_mean(values: np.ndarray, days: np.ndarray) -> tuple[float, float, float]:
    """Mean and a 95% interval, resampling whole days."""
    uniq = np.unique(days)
    groups = {d: values[days == d] for d in uniq}
    means = []
    for _ in range(BOOT):
        pick = RNG.choice(uniq, size=len(uniq))
        means.append(np.concatenate([groups[d] for d in pick]).mean())
    return float(values.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def pct(x: tuple[float, float, float]) -> str:
    return f"{100 * x[0]:5.1f}% [{100 * x[1]:5.1f}, {100 * x[2]:5.1f}]"


def walls(df: pd.DataFrame) -> list[str]:
    out = [
        "1. Walls: price stays between the put and call wall until the close",
        "   at     n   walls            mirrored band    walls - mirrored",
    ]
    for at in ("10:00", "12:00", "14:00"):
        d = df[(df["at"] == at) & (df.put_wall < df.spot) & (df.spot < df.call_wall)].dropna(
            subset=["hi_close", "lo_close"]
        )
        below, above = d.spot - d.put_wall, d.call_wall - d.spot
        inside = ((d.lo_close >= d.put_wall) & (d.hi_close <= d.call_wall)).to_numpy(float)
        mirror = ((d.lo_close >= d.spot - above) & (d.hi_close <= d.spot + below)).to_numpy(float)
        days = d.day.to_numpy()
        out.append(
            f"   {at} {len(d):5d}  {pct(boot_mean(inside, days))}  {pct(boot_mean(mirror, days))}"
            f"  {pct(boot_mean(inside - mirror, days))}"
        )
    return out


def pinning(df: pd.DataFrame) -> list[str]:
    d = df[(df["at"] == "13:00") & df.expiry_day].dropna(subset=["max_oi_strike", "max_pain"])
    out = [
        f"2. Expiry pin: the close within {100 * PIN_SHARE:.1f}% of the strike, from 13:00 ({len(d)} expiry days)",
        "   strike         pinned           mirrored strike  pinned - mirrored",
    ]
    days = d.day.to_numpy()
    for name in ("max_oi_strike", "max_pain"):
        k = d[name]
        mirror = 2 * d.spot - k
        hit = (np.abs(d.close - k) / d.spot <= PIN_SHARE).to_numpy(float)
        hit_m = (np.abs(d.close - mirror) / d.spot <= PIN_SHARE).to_numpy(float)
        out.append(
            f"   {name:13s}  {pct(boot_mean(hit, days))}  {pct(boot_mean(hit_m, days))}"
            f"  {pct(boot_mean(hit - hit_m, days))}"
        )
    return out


def range_model(df: pd.DataFrame, rules: dict | None) -> tuple[list[str], dict]:
    """log(range) on log(implied), per decision time; then what the readings add to it."""
    out = [
        "3. Range: what each reading adds to the straddle's expected move (Spearman of the",
        "   leftover with the reading; negative = a higher reading, a smaller range than priced)",
        "   at     n    straddle  " + "  ".join(f"{f:>14s}" for f in FEATURES),
    ]
    fitted = {}
    for at in ("10:00", "12:00", "14:00"):
        d = df[df["at"] == at].dropna(subset=["r60", "implied"])
        d = d[(d.r60 > 0) & (d.implied > 0)]
        x, y = np.log(d.implied), np.log(d.r60)
        if rules is None:
            slope, icept = np.polyfit(x, y, 1)
        else:
            slope, icept = rules["range"][at]
        fitted[at] = [float(slope), float(icept)]
        left = y - (icept + slope * x)
        rho_s = stats.spearmanr(d.implied, d.r60).statistic
        cells = []
        for f in FEATURES:
            ok = d[f].notna()
            r = stats.spearmanr(d.loc[ok, f], left[ok])
            cells.append(f"{r.statistic:+.3f} p{r.pvalue:.2f}")
        out.append(
            f"   {at} {len(d):5d}  {rho_s:+.3f}     " + "  ".join(f"{c:>14s}" for c in cells)
        )
    return out, fitted


def gamma(df: pd.DataFrame) -> list[str]:
    out = [
        "4. Gamma: next-60-minute range over the straddle's, long against short net gamma",
        "   at     long n  median   short n  median   long/short",
    ]
    for at in ("10:00", "12:00", "14:00"):
        d = df[df["at"] == at].dropna(subset=["r60", "implied", "regime"])
        ratio = d.r60 / (d.implied * np.sqrt(60 / 375))
        lo, sh = ratio[d.regime == "long"], ratio[d.regime == "short"]
        if len(lo) and len(sh):
            out.append(
                f"   {at} {len(lo):8d}  {lo.median():6.2f} {len(sh):8d}  {sh.median():6.2f}"
                f"   {lo.median() / sh.median():6.2f}  (Mann-Whitney p {stats.mannwhitneyu(lo, sh).pvalue:.3f})"
            )
    return out


def calibration(df: pd.DataFrame) -> list[str]:
    d = df[df["at"] == "09:20"].dropna(subset=["move_day", "close"])
    beyond = (np.abs(d.close - d.spot) > d.move_day).to_numpy(float)
    out = [
        "5. Expected move: the close beyond the 09:20 one-day move (should be about 32%)",
        f"   all days {len(d):5d}  {pct(boot_mean(beyond, d.day.to_numpy()))}",
    ]
    for label, m in (("expiry day", d.expiry_day), ("other days", ~d.expiry_day)):
        dd = d[m]
        b = (np.abs(dd.close - dd.spot) > dd.move_day).to_numpy(float)
        out.append(f"   {label:10s} {len(dd):5d}  {pct(boot_mean(b, dd.day.to_numpy()))}")
    ratio = np.abs(d.close - d.spot) / d.move_day
    out.append(f"   factor that would make it 32%: {np.quantile(ratio, 0.68):.2f} x the shown move")
    return out


def direction(df: pd.DataFrame, rules: dict | None) -> tuple[list[str], dict]:
    d = df[
        df["at"].isin(
            [
                "10:00",
                "10:30",
                "11:00",
                "11:30",
                "12:00",
                "12:30",
                "13:00",
                "13:30",
                "14:00",
                "14:30",
            ]
        )
    ]
    d = d.dropna(subset=["lean", "end_30"])
    if rules is None:
        lo_cut, hi_cut = np.quantile(d.lean, EXTREME), np.quantile(d.lean, 1 - EXTREME)
    else:
        lo_cut, hi_cut = rules["lean"]
    up = np.sign(d.end_30 - d.spot)
    out = [
        f"6. Direction, extremes only: next 30 minutes the way the reading leans (lean cut {lo_cut:+.2f} / {hi_cut:+.2f})",
        "   reading                 n   right",
    ]
    for label, m, sign in (
        ("lean top 10%", d.lean >= hi_cut, 1),
        ("lean bottom 10%", d.lean <= lo_cut, -1),
        ("all three votes up", d.score >= 3, 1),
        ("all three votes down", d.score <= -3, -1),
    ):
        dd, uu = d[m], up[m]
        hit = (uu == sign).to_numpy(float)[uu.to_numpy() != 0]
        days = dd.day.to_numpy()[uu.to_numpy() != 0]
        out.append(
            f"   {label:20s} {len(hit):6d}  {pct(boot_mean(hit, days)) if len(hit) else '-'}"
        )
    return out, {"lean": [float(lo_cut), float(hi_cut)]}


def main() -> None:
    split = sys.argv[1] if len(sys.argv) > 1 else "train"
    rules = None if split == "train" else json.loads(RULES.read_text())
    df = load(split)
    lines = [
        f"== {split}: {', '.join(map(str, SPLITS[split]))}, {df.day.nunique()} days, {len(df)} rows =="
    ]
    lines += walls(df) + [""] + pinning(df) + [""]
    rng_lines, fitted = range_model(df, rules)
    lines += rng_lines + [""] + gamma(df) + [""] + calibration(df) + [""]
    dir_lines, cuts = direction(df, rules)
    lines += dir_lines
    if rules is None:
        RULES.write_text(json.dumps({"range": fitted, **cuts}, indent=1))
        lines.append(f"\nrules fixed in {RULES}")
    text = "\n".join(lines)
    (DATA / f"report_{split}.txt").write_text(text)
    logger.info("\n%s", text)


if __name__ == "__main__":
    main()
