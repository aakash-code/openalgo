"""
Backtest of straddle_vwap.py on real NIFTY 1-minute option candles.

Uses the strategy file's own pieces (StraddleRule, VwapLeg, atm_strike), so the
backtest decides exactly as the live strategy does.

    uv run python workspace/execution/straddle_vwap/backtest_straddle_vwap.py
        [--years 2021 2022 ...] [--exit-minutes 10] [--slippage 0.25] [--lots 1]
        [--roll] [--out report.xlsx]

Data: /Users/Shared/Project/market-data/nifty_bt/nifty_<year>.parquet (NIFTY
index and NFO options, 1-minute OHLC, no volume).

Assumptions, stated so the result can be weighed:
- Decision on each closed 1-minute candle; fills at the NEXT minute's open of
  each leg (its last close when that minute has no trade), moved against the
  trade by --slippage points per leg.
- ATM from the NIFTY index close of the candle, rounded to 50.
- The VWAP weights every candle equally (the history has no volume). The live
  strategy weights by volume (VWAP_MODE), so live entries can differ.
- A leg's price in a minute it did not trade is its last traded close.
- Expiry: the nearest one on or after the day (--roll: skip it on expiry day).
  A day whose nearest stored expiry is more than 8 days away is skipped,
  because the store lacks that week's contracts.
- Lot size by date: 50 until 19-Nov-2024, 75 until 29-Dec-2025, 65 after.
- Charges: OpenAlgo's sandbox statutory schedule plus 20 rupees per order.
"""

import argparse
import importlib.util
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("straddle_vwap", HERE / "straddle_vwap.py")
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)

from sandbox.charges import classify_segment, compute_charges  # noqa: E402

DATA = Path("/Users/Shared/Project/market-data/nifty_bt")
SYM = re.compile(r"^NIFTY(\d{2}[A-Z]{3}\d{2})(\d+)(CE|PE)$")
N = 375  # minutes 09:15 .. 15:29
BROKERAGE = Decimal("20")
SEG = classify_segment("NFO", "NRML", "NIFTY01JAN26100CE")


def lot_size(day):
    if day < date(2024, 11, 20):
        return 50
    if day < date(2025, 12, 30):
        return 75
    return 65


def charges(action, price, qty, day):
    c = compute_charges(SEG, "NFO", action, Decimal(str(round(price * qty, 2))), BROKERAGE, Decimal("0"), on=day)
    return float(c.total)


def minute_index(ts):
    t = (np.asarray(ts, dtype="int64") + 19800) % 86400 // 60  # IST minute of the day
    return t - (9 * 60 + 15)


class Leg:
    """One option's minute arrays for the day."""

    def __init__(self, rows):
        self.o = np.full(N, np.nan)
        self.h, self.l, self.c = self.o.copy(), self.o.copy(), self.o.copy()
        idx = rows["m"].to_numpy()
        keep = (idx >= 0) & (idx < N)
        idx = idx[keep]
        for arr, col in ((self.o, "open"), (self.h, "high"), (self.l, "low"), (self.c, "close")):
            arr[idx] = rows[col].to_numpy()[keep]
        # Last traded close and equal-weight VWAP through each minute.
        self.last = pd.Series(self.c).ffill().to_numpy()
        tp = (self.h + self.l + self.c) / 3
        traded = ~np.isnan(tp)
        cum = np.cumsum(np.where(traded, tp, 0.0))
        cnt = np.cumsum(traded)
        with np.errstate(invalid="ignore", divide="ignore"):
            self.vwap = np.where(cnt > 0, cum / np.maximum(cnt, 1), np.nan)

    def fill(self, m):
        """Price for an order sent after minute m closed: next minute's open, else last close."""
        if m + 1 < N and not np.isnan(self.o[m + 1]):
            return float(self.o[m + 1])
        return float(self.last[m]) if not np.isnan(self.last[m]) else None


def run_day(day, rows, args, cache=None):
    """cache: a dict shared across settings runs of the same day (prices only)."""
    if cache is not None and "spot" in cache:
        spot, exp_day, exp, groups, legs = cache["spot"], cache["exp_day"], cache["exp"], cache["groups"], cache["legs"]
        return _trade_day(day, spot, exp_day, exp, groups, legs, args) if exp else []
    spot_rows = rows[rows["exchange"] == "NSE_INDEX"]
    if spot_rows.empty:
        return []
    spot = np.full(N, np.nan)
    mi = spot_rows["m"].to_numpy()
    k = (mi >= 0) & (mi < N)
    spot[mi[k]] = spot_rows["close"].to_numpy()[k]
    spot = pd.Series(spot).ffill().to_numpy()

    opt = rows[rows["exchange"] == "NFO"]
    parsed = opt["symbol"].str.extract(SYM)
    opt = opt.assign(exp=parsed[0], strike=pd.to_numeric(parsed[1]), side=parsed[2]).dropna(subset=["exp"])
    exps = sorted({datetime.strptime(e, "%d%b%y").date(): e for e in opt["exp"].unique()}.items())
    exps = [(d, e) for d, e in exps if d >= day]
    if args.roll and exps and exps[0][0] == day:
        exps = exps[1:]
    if not exps or (exps[0][0] - day).days > 8:
        if cache is not None:
            cache.update(spot=spot, exp_day=None, exp=None, groups=None, legs=None)
        return []
    exp_day, exp = exps[0]
    opt = opt[opt["exp"] == exp]
    groups = dict(iter(opt.groupby(["strike", "side"])))
    legs = {}
    if cache is not None:
        cache.update(spot=spot, exp_day=exp_day, exp=exp, groups=groups, legs=legs)
    return _trade_day(day, spot, exp_day, exp, groups, legs, args)


def _trade_day(day, spot, exp_day, exp, groups, legs, args):

    def leg(strike, side):
        key = (strike, side)
        if key not in legs:
            g = groups.get(key)
            legs[key] = Leg(g) if g is not None else None
        return legs[key]

    def to_min(text):
        h, m = map(int, text.split(":"))
        return h * 60 + m

    cutoff = getattr(args, "no_entry_after", None) or S.NO_ENTRY_AFTER
    rule = S.StraddleRule(to_min(getattr(args, "entry_start", None) or S.ENTRY_START), to_min(S.SQUARE_OFF),
                          args.exit_minutes, to_min(cutoff) if cutoff else None)
    max_trades = getattr(args, "max_trades", None) or S.MAX_TRADES_PER_DAY
    qty = args.lots * lot_size(day)
    slip = args.slippage
    trades = []
    held = None  # dict
    done = 0
    for m in range(N):
        close_minute = 9 * 60 + 16 + m
        if np.isnan(spot[m]):
            continue
        strike = held["strike"] if held else S.atm_strike(spot[m])
        ce, pe = leg(strike, "CE"), leg(strike, "PE")
        straddle = vwap = None
        if ce is not None and pe is not None:
            a, b = ce.last[m], pe.last[m]
            va, vb = ce.vwap[m], pe.vwap[m]
            if not (np.isnan(a) or np.isnan(b) or np.isnan(va) or np.isnan(vb)):
                straddle, vwap = a + b, va + vb
        action = rule.step(close_minute, straddle, vwap)
        if action in ("EXIT", "SQUARE_OFF") and held:
            pc, pp = ce.fill(m), pe.fill(m)
            pc = (pc if pc is not None else held["ce_in"]) + slip
            pp = (pp if pp is not None else held["pe_in"]) + slip
            exit_px = pc + pp
            gross = (held["entry"] - exit_px) * qty
            ch = held["charges"] + charges("BUY", pc, qty, day) + charges("BUY", pp, qty, day)
            trades.append({
                "date": day, "expiry": exp_day, "dte": (exp_day - day).days, "strike": strike,
                "entry_time": held["time"], "exit_time": f"{(close_minute + 1) // 60:02d}:{(close_minute + 1) % 60:02d}",
                "entry_straddle": round(held["entry"], 2), "entry_vwap": round(held["vwap"], 2),
                "exit_straddle": round(exit_px, 2), "points": round(held["entry"] - exit_px, 2),
                "qty": qty, "gross": round(gross, 2), "charges": round(ch, 2), "net": round(gross - ch, 2),
                "reason": "square-off" if action == "SQUARE_OFF" else f"above VWAP {args.exit_minutes}m",
                "minutes_held": close_minute + 1 - held["minute"],
            })
            held = None
        elif action == "ENTER":
            if done >= max_trades:
                rule.state = 0
                continue
            pc, pp = ce.fill(m), pe.fill(m)
            if pc is None or pp is None:
                rule.state = 0
                continue
            pc, pp = max(pc - slip, 0.05), max(pp - slip, 0.05)
            done += 1
            held = {"strike": strike, "ce_in": pc, "pe_in": pp, "entry": pc + pp, "vwap": vwap,
                    "time": f"{(close_minute + 1) // 60:02d}:{(close_minute + 1) % 60:02d}",
                    "minute": close_minute + 1,
                    "charges": charges("SELL", pc, qty, day) + charges("SELL", pp, qty, day)}
    return trades


def year_rows(year):
    path = DATA / f"nifty_{year}.parquet"
    con = duckdb.connect()
    con.execute(f"create view t as select symbol, exchange, timestamp, open, high, low, close from '{path}'")
    days = [r[0] for r in con.execute(
        "select distinct cast(to_timestamp(timestamp) at time zone 'Asia/Kolkata' as date) d from t "
        "where exchange = 'NSE_INDEX' order by d").fetchall()]
    for d in days:
        start = int(pd.Timestamp(d, tz="Asia/Kolkata").timestamp())
        df = con.execute(
            "select * from t where timestamp >= ? and timestamp < ? and (exchange = 'NSE_INDEX' or symbol like 'NIFTY%')",
            [start, start + 86400]).df()
        df["m"] = minute_index(df["timestamp"])
        yield d, df
    con.close()


def summarize(tr):
    if tr.empty:
        return {}
    daily = tr.groupby("date")["net"].sum()
    eq = daily.cumsum()
    dd = (eq - eq.cummax()).min()
    return {
        "trades": len(tr), "days": tr["date"].nunique(), "win_rate_%": round((tr["net"] > 0).mean() * 100, 1),
        "points": round(tr["points"].sum(), 1), "gross": round(tr["gross"].sum()), "charges": round(tr["charges"].sum()),
        "net": round(tr["net"].sum()), "avg_trade": round(tr["net"].mean()),
        "winning_days_%": round((daily > 0).mean() * 100, 1), "best_day": round(daily.max()),
        "worst_day": round(daily.min()), "max_drawdown": round(dd),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", nargs="*", type=int, default=[2021, 2022, 2023, 2024, 2025, 2026])
    ap.add_argument("--exit-minutes", type=int, default=S.EXIT_MINUTES)
    ap.add_argument("--slippage", type=float, default=0.25)
    ap.add_argument("--lots", type=int, default=1)
    ap.add_argument("--roll", action="store_true", help="on expiry day trade the next expiry")
    ap.add_argument("--out", default=str(HERE / "backtest_report.xlsx"))
    args = ap.parse_args()

    allt = []
    for y in args.years:
        n0 = len(allt)
        for d, rows in year_rows(y):
            allt += run_day(d, rows, args)
        part = pd.DataFrame(allt[n0:])
        print(y, summarize(part) if len(part) else "no trades", flush=True)
    tr = pd.DataFrame(allt)
    if tr.empty:
        print("No trades.")
        return
    tr["date"] = pd.to_datetime(tr["date"])
    tr["year"] = tr["date"].dt.year
    tr["month"] = tr["date"].dt.to_period("M").astype(str)
    yearly = pd.DataFrame({y: summarize(g) for y, g in tr.groupby("year")}).T
    total = pd.DataFrame({"ALL": summarize(tr)}).T
    monthly = tr.groupby("month").agg(trades=("net", "size"), points=("points", "sum"), net=("net", "sum")).round(0)
    daily = tr.groupby("date").agg(trades=("net", "size"), points=("points", "sum"), net=("net", "sum")).round(2)
    by_reason = tr.groupby("reason").agg(trades=("net", "size"), points=("points", "sum"), net=("net", "sum")).round(0)
    tr["entry_hour"] = tr["entry_time"].str[:2]
    by_hour = tr.groupby("entry_hour").agg(trades=("net", "size"), win_rate=("net", lambda s: round((s > 0).mean() * 100, 1)), net=("net", "sum")).round(0)
    by_dte = tr.groupby("dte").agg(trades=("net", "size"), win_rate=("net", lambda s: round((s > 0).mean() * 100, 1)), net=("net", "sum")).round(0)
    with pd.ExcelWriter(args.out) as xl:
        pd.concat([total, yearly]).to_excel(xl, sheet_name="Summary")
        pd.DataFrame({"setting": ["exit minutes", "slippage per leg", "lots", "roll on expiry day", "VWAP weighting", "fills"],
                      "value": [args.exit_minutes, args.slippage, args.lots, args.roll, "equal (no volume in data)", "next minute open"]}
                     ).to_excel(xl, sheet_name="Settings", index=False)
        monthly.to_excel(xl, sheet_name="Monthly")
        daily.to_excel(xl, sheet_name="Daily")
        by_reason.to_excel(xl, sheet_name="By exit reason")
        by_hour.to_excel(xl, sheet_name="By entry hour")
        by_dte.to_excel(xl, sheet_name="By days to expiry")
        tr.drop(columns=["year", "month"]).to_excel(xl, sheet_name="Trades", index=False)
    print("\nALL", summarize(tr))
    print("Report:", args.out)


if __name__ == "__main__":
    main()
