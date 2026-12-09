"""
What NIFTY option positioning tells about range, pinning and volatility: research only.

For every trading day in the 5-year option data (Hugging Face 1-minute options with
open interest, May-2021 to Jul-2026), at each decision minute, OpenAlgo's own Option
Levels code (services/oi_levels/core.py: _levels for the put and call walls, _gamma_at
for the gamma flip, net gamma and the straddle's expected move) is run on the data cut
at that minute, so each reading is what the chart showed then. The index path after
the minute gives the outcomes. One row per day and minute goes to rows_<year>.csv;
analyse.py judges the readings, choosing on 2021-23 and checking once on 2024-26.

    uv run python workspace/execution/writer_range/study.py 2023 [2024 ...]
    uv run python workspace/execution/writer_range/study.py --day 2024-03-14
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "workspace" / "execution" / "alpha_half"))

import writer_flow_signal as F  # noqa: E402

from services.oi_levels import core as L  # noqa: E402
from services.option_greeks_service import calculate_chain_greeks  # noqa: E402
from services.strike_profile_service import find_gamma_flip  # noqa: E402
from utils.logging import get_logger  # noqa: E402

logger = get_logger(__name__)

HF = "/Users/Shared/Project/market-data/hf-india-options-1m"
OUT = Path("/Users/Shared/Project/market-data/writer_range")
STRIKES_EACH_SIDE = 20
NEAR_STEPS = 5  # near-money strikes for writing intensity and PCR
LOT = 65
DECISIONS = [time(9, 30)] + [time(h, m) for h in range(10, 15) for m in (0, 30)]  # 09:30 .. 14:30
OPENING = time(9, 20)  # where the day's expected move is read for calibration
LAST = time(15, 29)
# From Jan-2025 the data carries open interest every third minute and 0 between
# (2025-03-04 NIFTY 22100 CE: 09:18 35,122, 09:19 0, 09:20 0, 09:21 37,662), and its
# 09:15 figure is out of line with the rest (58,901). Such a day is "sparse": the
# 09:15 figure is dropped and each contract's last reported figure carried forward,
# as the live record holds it. A day still mostly empty after that is skipped.
SPARSE_SHARE = 0.30


def expiry_files() -> list[tuple[date, Path]]:
    files = sorted(Path(f"{HF}/options/NIFTY").glob("*.parquet"))
    return [(datetime.strptime(f.stem, "%Y-%m-%d").date(), f) for f in files]


def index_day(con: duckdb.DuckDBPyConnection, day: date) -> pd.DataFrame:
    df = con.sql(
        f"""select timestamp at time zone 'Asia/Kolkata' as t, high, low, close
            from '{HF}/index/NIFTY.parquet'
            where cast(timestamp at time zone 'Asia/Kolkata' as date) = '{day}'
            order by 1"""
    ).df()
    df = df[(df.t.dt.time >= time(9, 15)) & (df.t.dt.time <= LAST)]
    return df.set_index("t")


def day_samples(
    con: duckdb.DuckDBPyConnection, day: date, files: list[tuple[date, Path]]
) -> tuple[pd.DataFrame | None, date | None]:
    """The nearest expiry on or after `day` (the expiring series on expiry day), ATM +-20."""
    ahead = [(e, f) for e, f in files if e >= day]
    if not ahead or (ahead[0][0] - day).days > 8:
        return None, None
    exp, f = ahead[0]
    o = con.sql(
        f"""select distinct timestamp at time zone 'Asia/Kolkata' as t, strike, option_type as side,
                   close, open_interest as oi from '{f}' where trading_day = '{day}'"""
    ).df()
    return (o, exp) if not o.empty else (None, None)


def build_samples(o: pd.DataFrame, spot: pd.Series, exp: date) -> list[dict]:
    first = spot[spot.index.time >= OPENING]
    atm = round(float(first.iloc[0] if len(first) else spot.iloc[0]) / 50) * 50
    o = o[(o.strike - atm).abs() <= STRIKES_EACH_SIDE * 50]
    o = o[o.t.dt.time <= LAST].copy()
    o["spot"] = o.t.map(spot)
    o = o.dropna(subset=["spot"])
    if (o.oi.fillna(0) == 0).mean() > SPARSE_SHARE:
        o = o.sort_values(["strike", "side", "t"])
        o.loc[o.t.dt.time == time(9, 15), "oi"] = None
        o["oi"] = o.oi.where(o.oi > 0).groupby([o.strike, o.side]).ffill()
        o = o.dropna(subset=["oi"]).sort_values(["t", "strike", "side"])
    expiry = exp.strftime("%d%b%y").upper()
    return [
        {
            "sample_time": r.t.to_pydatetime(),
            "strike": float(r.strike),
            "side": r.side,
            "symbol": f"NIFTY{expiry}{int(r.strike)}{r.side}",
            "oi": int(r.oi),
            "ltp": float(r.close),
            "spot": float(r.spot),
            "lot_size": LOT,
            "expiry": expiry,
            "exchange": "NFO",
        }
        for r in o.itertuples()
        if r.oi is not None and r.oi == r.oi
    ]


def near_book(legs: dict, spot: float, step: float) -> tuple[float, float]:
    ce = sum(v[0] for (s, k), v in legs.items() if s == "CE" and abs(k - spot) <= NEAR_STEPS * step)
    pe = sum(v[0] for (s, k), v in legs.items() if s == "PE" and abs(k - spot) <= NEAR_STEPS * step)
    return ce, pe


def max_oi_and_pain(legs: dict) -> tuple[float | None, float | None]:
    strikes = sorted({k for (_, k) in legs})
    if not strikes:
        return None, None
    total = {k: legs.get(("CE", k), (0,))[0] + legs.get(("PE", k), (0,))[0] for k in strikes}
    top = max(total, key=lambda k: total[k])
    ce = {k: legs.get(("CE", k), (0,))[0] for k in strikes}
    pe = {k: legs.get(("PE", k), (0,))[0] for k in strikes}

    def pain(x: float) -> float:
        return sum(ce[k] * max(0.0, x - k) + pe[k] * max(0.0, k - x) for k in strikes)

    return top, min(strikes, key=pain)


def window(
    idx: pd.DataFrame, start: datetime, minutes: int | None
) -> tuple[float, float, float] | None:
    end = idx.index[-1] if minutes is None else start + timedelta(minutes=minutes)
    part = idx[(idx.index > start) & (idx.index <= end)]
    if part.empty:
        return None
    return float(part.high.max()), float(part.low.min()), float(part.close.iloc[-1])


def wall(history_at: dict | None, role: str) -> tuple[float | None, float | None, float | None]:
    z = (history_at or {}).get(role)
    if not z:
        return None, None, None
    return z.get("anchor"), z.get("low"), z.get("high")


def study_day(
    con: duckdb.DuckDBPyConnection, day: date, files: list[tuple[date, Path]]
) -> list[dict]:
    idx = index_day(con, day)
    if len(idx) < 300:
        return []
    o, exp = day_samples(con, day, files)
    if o is None or exp is None:
        return []
    sparse = bool((o.oi.fillna(0) == 0).mean() > SPARSE_SHARE)
    samples = build_samples(o, idx.close, exp)
    if not samples:
        return []
    expiry_at = datetime.combine(exp, time(15, 30))
    inputs = L.LevelInputs(
        underlying="NIFTY",
        samples=[],
        expiry_at=expiry_at,
        expiry_day=exp == day,
        greeks=calculate_chain_greeks,
        flip=find_gamma_flip,
    )
    rows = []
    close = float(idx.close.iloc[-1])
    # The Writer Trend votes at every minute, each from the data up to it (analyse() once).
    try:
        votes = F.verdict_by_step(samples)
    except (ValueError, KeyError, TypeError, ZeroDivisionError):
        # A day the analysis cannot read is studied without the votes.
        logger.exception("%s: no writer votes", day)
        votes = None
    by_time = (
        {}
        if votes is None
        else {pd.Timestamp(r.time).to_pydatetime(): r for r in votes.itertuples()}
    )
    for at in [OPENING] + DECISIONS:
        t = datetime.combine(day, at)
        cut = [s for s in samples if s["sample_time"] <= t]
        book = L._book(cut)
        if book is None or book.times[-1] != t:
            continue
        history, _ = L._levels(book, exp == day)
        g = L._gamma_at(book, t, inputs) or {}
        legs, spot = book.legs[t], book.spot[t]
        ce_now, pe_now = near_book(legs, spot, book.step)
        ce_open, pe_open = near_book(book.legs[book.times[0]], book.spot[book.times[0]], book.step)
        top, pain = max_oi_and_pain(legs)
        put_w, put_lo, put_hi = wall(history.get(t), L.SUPPORT)
        call_w, call_lo, call_hi = wall(history.get(t), L.RESISTANCE)
        move = g.get("expected_move") or {}
        row = {
            "day": day.isoformat(),
            "at": at.strftime("%H:%M"),
            "expiry": exp.isoformat(),
            "expiry_day": exp == day,
            "days_to_expiry": (exp - day).days,
            "oi_sparse": sparse,
            "spot": spot,
            "close": close,
            "step": book.step,
            "put_wall": put_w,
            "put_zone_low": put_lo,
            "call_wall": call_w,
            "call_zone_high": call_hi,
            "max_oi_strike": top,
            "max_pain": pain,
            "flip": g.get("flip"),
            "flip_far": g.get("flip_far"),
            "regime": g.get("regime"),
            "straddle": move.get("straddle"),
            "move_day": move.get("day"),
            "move_expiry": move.get("expiry"),
            "near_ce": ce_now,
            "near_pe": pe_now,
            "near_ce_open": ce_open,
            "near_pe_open": pe_open,
        }
        v = by_time.get(t)
        row.update(
            {
                "lean": getattr(v, "strength", None),
                "writers_vote": getattr(v, "writers", None),
                "pcr_vote": getattr(v, "pcr_vote", None),
                "wall_vote": getattr(v, "wall_vote", None),
                "score": getattr(v, "score", None),
            }
        )
        for name, minutes in (("30", 30), ("60", 60), ("close", None)):
            w = window(idx, t, minutes)
            row[f"hi_{name}"], row[f"lo_{name}"], row[f"end_{name}"] = (
                w if w else (None, None, None)
            )
        rows.append(row)
    return rows


def trading_days(con: duckdb.DuckDBPyConnection, year: int) -> list[date]:
    return [
        d
        for (d,) in con.sql(
            f"""select distinct cast(timestamp at time zone 'Asia/Kolkata' as date) d
                from '{HF}/index/NIFTY.parquet' where year(timestamp at time zone 'Asia/Kolkata') = {year}
                order by 1"""
        ).fetchall()
    ]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("years", nargs="*", type=int)
    p.add_argument("--day")
    a = p.parse_args()
    con = duckdb.connect()
    files = expiry_files()
    OUT.mkdir(parents=True, exist_ok=True)
    if a.day:
        rows = study_day(con, date.fromisoformat(a.day), files)
        logger.info("\n%s", pd.DataFrame(rows).to_string())
        return
    for year in a.years:
        out, days = [], trading_days(con, year)
        for i, d in enumerate(days):
            out.extend(study_day(con, d, files))
            if i % 25 == 0:
                logger.info("%s: %s/%s days, %s rows", year, i, len(days), len(out))
        pd.DataFrame(out).to_csv(OUT / f"rows_{year}.csv", index=False)
        logger.info("%s: wrote %s rows", year, len(out))


if __name__ == "__main__":
    main()
