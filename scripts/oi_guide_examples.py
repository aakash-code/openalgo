"""Worked examples for docs/oi-indicators-complete-guide.md, from the real record.

Reads NIFTY 01DEC26 for 30-Nov-2026 (and 26/27-Nov for the previous session)
from db/oi_flow.duckdb, runs the same server code and chart code the
indicators run, and writes:

- docs/images/oi-guide/*.png  (one picture per indicator)
- docs/images/oi-guide/examples.json  (every number the guide quotes)

The record's index price is stuck from 15:15 to 15:29 on every NIFTY day
recorded (26, 27 and 30-Nov-2026), and reads 26,150.55 from 15:30 on 30-Nov
while put-call parity puts the index near 26,040. So everything here is cut
at CUTOFF (15:14), the last minute whose index price can be trusted: the
services run on a copy of the record with the later minutes removed.

Run: OI_GUIDE_RECORD=/path/to/server/oi_flow.duckdb uv run python scripts/oi_guide_examples.py
Needs node on PATH for the Confluence step (it runs the indicator's own file).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

import duckdb
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pytz  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "images" / "oi-guide"
# The record to read: the local one by default, or a copy of the server's
# (recorded live all day) named in OI_GUIDE_RECORD.
DB = Path(os.environ.get("OI_GUIDE_RECORD") or ROOT / "db" / "oi_flow.duckdb")
UND, EXPIRY = "NIFTY", "01DEC26"
DAY, PREV = date(2026, 11, 30), date(2026, 11, 27)
EXPIRY_DT = datetime(2026, 12, 1, 15, 30)
IST = pytz.timezone("Asia/Kolkata")
CUTOFF = "15:14"
TRIMMED = Path(tempfile.mkdtemp()) / "oi_flow.duckdb"

RED, GREEN, BLUE, AMBER, GREY = "#e5484d", "#30a46c", "#0ea5e9", "#f59e0b", "#9ca3af"
plt.rcParams.update({"font.size": 9, "axes.grid": True, "grid.alpha": 0.25, "figure.dpi": 130})


def save(fig, name):
    fig.tight_layout()
    fig.savefig(OUT / name)
    plt.close(fig)


def lakh(x):
    return x / 1e5


# ----------------------------------------------------------------- the record
def trim_record():
    """A copy of the record without the minutes after CUTOFF, for the services to read."""
    shutil.copy(DB, TRIMMED)
    with duckdb.connect(str(TRIMMED)) as c:
        c.execute("delete from oi_flow_samples where strftime(sample_time, '%H:%M') > ?", [CUTOFF])
    os.environ["OI_FLOW_DATABASE_PATH"] = str(TRIMMED)


def samples(day, db=None):
    with duckdb.connect(str(db or TRIMMED), read_only=True) as c:
        return c.execute(
            "select sample_time, strike, side, oi, ltp, spot from oi_flow_samples "
            "where underlying=? and expiry=? and trade_date=? order by sample_time",
            [UND, EXPIRY, day],
        ).fetchall()


def last_by_leg(rows, until="23:59"):
    out = {}
    for t, k, side, oi, ltp, _spot in rows:
        if t.strftime("%H:%M") <= until and oi:
            out[(k, side)] = (oi, ltp, t)
    return out


# ------------------------------------------------------------------ OI Profile
def oi_profile(today, prev):
    now = last_by_leg(today)
    before = last_by_leg(prev)
    strikes = sorted({k for k, _ in now})
    spot = [r[5] for r in today if r[5]][-1]
    rows = []
    for k in strikes:
        ce, pe = now.get((k, "CE"), (0,))[0], now.get((k, "PE"), (0,))[0]
        pce, ppe = before.get((k, "CE"), (0,))[0], before.get((k, "PE"), (0,))[0]
        rows.append({"strike": k, "ce": ce, "pe": pe, "ce_prev": pce, "pe_prev": ppe})

    def pain(s):
        return sum(
            r["ce"] * max(0, s - r["strike"]) + r["pe"] * max(0, r["strike"] - s) for r in rows
        )

    pains = {k: pain(k) for k in strikes}
    mp = min(pains, key=pains.get)
    atm = min(strikes, key=lambda k: abs(k - spot))
    support = max((r for r in rows if r["strike"] <= atm), key=lambda r: r["pe"])["strike"]
    resist = max((r for r in rows if r["strike"] >= atm), key=lambda r: r["ce"])["strike"]
    worked = {k: pains[k] for k in (mp - 100, mp, mp + 100) if k in pains}

    fig, ax = plt.subplots(figsize=(7, 7))
    ys = [r["strike"] for r in rows]
    ax.barh(
        [y + 12 for y in ys],
        [lakh(r["ce"]) for r in rows],
        height=22,
        color=RED,
        label="Call OI (now)",
    )
    ax.barh(
        [y - 12 for y in ys],
        [lakh(r["pe"]) for r in rows],
        height=22,
        color=GREEN,
        label="Put OI (now)",
    )
    ax.barh(
        [y + 12 for y in ys],
        [lakh(r["ce_prev"]) for r in rows],
        height=22,
        fill=False,
        edgecolor="#7f1d1d",
        lw=0.8,
        label="27-Nov close (outline)",
    )
    ax.barh(
        [y - 12 for y in ys],
        [lakh(r["pe_prev"]) for r in rows],
        height=22,
        fill=False,
        edgecolor="#14532d",
        lw=0.8,
    )
    ax.axhline(spot, color="black", lw=1, ls="--")
    ax.text(ax.get_xlim()[1] * 0.98, spot + 8, f"NIFTY {spot:,.2f}", ha="right", fontsize=8)
    ax.axhline(mp, color="#7c3aed", lw=1.2)
    ax.text(
        ax.get_xlim()[1] * 0.98,
        mp + 8,
        f"Max pain {mp:,.0f}",
        ha="right",
        color="#7c3aed",
        fontsize=8,
    )
    for lvl, lab, col in ((support, "Support wall", GREEN), (resist, "Resistance wall", RED)):
        ax.text(0.2, lvl - 40, f"{lab} {lvl:,.0f}", color=col, fontsize=8, weight="bold")
    ax.set_xlabel("Open interest (lakh quantity)")
    ax.set_ylabel("Strike")
    ax.set_title(f"OI Profile, NIFTY 01DEC26, 30-Nov-2026 {CUTOFF}")
    ax.legend(loc="lower right", fontsize=7)
    save(fig, "1-oi-profile.png")

    pick = [r for r in rows if r["strike"] in (support, resist, mp, 26000.0, 26200.0)]
    return {
        "spot": spot,
        "atm": atm,
        "max_pain": mp,
        "pain_worked": worked,
        "support": support,
        "resistance": resist,
        "rows": pick,
        "all_rows": rows,
    }


# ----------------------------------------------------------------- Writer Flow
def flow_example(today, flow):
    from services.oi_flow_analysis import implied_forward, option_delta

    k, side, t0, t1 = 25800.0, "CE", "13:03", "13:25"
    by_t = {}
    for t, s, sd, oi, ltp, spot in today:
        by_t.setdefault(t, {})[(s, sd)] = (oi, ltp, spot)
    times = sorted(t for t in by_t if t0 <= t.strftime("%H:%M") <= t1)
    rows = []
    prev = None
    for t in times:
        m = by_t[t]
        if (k, side) not in m:
            continue
        oi, ltp, spot = m[(k, side)]
        years = (EXPIRY_DT - t).total_seconds() / (365 * 86400)
        atm = min({s for s, _ in m}, key=lambda s: abs(s - spot))
        c, p = m.get((atm, "CE"), (0, 0))[1], m.get((atm, "PE"), (0, 0))[1]
        fwd = implied_forward(spot, atm, c, p, years) if c and p else spot
        delta, iv = option_delta(ltp, fwd, k, years, side)
        row = {
            "time": t.strftime("%H:%M"),
            "oi": oi,
            "ltp": ltp,
            "spot": spot,
            "forward": round(fwd, 2),
            "delta": delta,
            "iv": iv,
        }
        if prev:
            d_oi = oi - prev["oi"]
            d_p = ltp - prev["ltp"]
            d_s = spot - prev["spot"]
            net = d_p - (prev["delta"] or 0) * d_s
            floor = max(0.005 * prev["oi"], 5 * 65)
            row.update(
                d_oi=d_oi,
                d_prem=round(d_p, 2),
                d_spot=round(d_s, 2),
                net=round(net, 2),
                floor=round(floor),
            )
            if abs(d_oi) < floor:
                row["reading"] = "steady"
            elif d_oi < 0:
                row["reading"] = "covering" if net > 0 else ("unwinding" if net < 0 else "reducing")
            else:
                row["reading"] = "writing" if net < 0 else ("buying" if net > 0 else "adding")
        rows.append(row)
        prev = row
    ev = [
        e
        for e in flow["events"]
        if e["strike"] == k and e["side"] == side and t0 <= e["time"] <= t1
    ]
    ladder = next(r for r in flow["ladder"] if r["strike"] == k)

    fig, (a1, a2) = plt.subplots(2, 1, figsize=(7, 5), sharex=True)
    xs = [r["time"] for r in rows]
    a1.plot(xs, [lakh(r["oi"]) for r in rows], color=RED, marker="o", ms=3)
    a1.set_ylabel(f"{k:.0f} CE OI (lakh)")
    a1.set_title(f"Writer Flow example: {k:.0f} CE, {t0} to {t1}, 30-Nov-2026")
    a2.plot(xs, [r["ltp"] for r in rows], color=BLUE, marker="o", ms=3, label=f"{k:.0f} CE premium")
    a2.set_ylabel("Premium")
    b = a2.twinx()
    b.plot(xs, [r["spot"] for r in rows], color="black", lw=1, ls="--", label="NIFTY")
    b.set_ylabel("NIFTY")
    b.grid(False)
    for e in ev:
        if e["time"] in xs:
            a1.scatter(
                [e["time"]],
                [lakh(next(r["oi"] for r in rows if r["time"] == e["time"]))],
                s=20 + 3 * e["minutes"],
                marker="D",
                color=BLUE,
                zorder=5,
            )
    a2.set_xticks(xs[::3])
    a2.legend(loc="upper left", fontsize=7)
    save(fig, "2b-writer-flow-strike.png")
    return {"strike": k, "side": side, "rows": rows, "events": ev, "ladder_ce": ladder["ce"]}


def heatmap(flow):
    strikes = flow["strikes"]
    times = flow["times"]
    cls = flow["heat_cls"]
    spot = [r["spot"] for r in flow["totals"]]
    fig, ax = plt.subplots(figsize=(10, 6))
    colours = {("ce", "C"): GREEN, ("ce", "W"): RED, ("pe", "W"): GREEN, ("pe", "C"): RED}
    for side, off in (("ce", 8), ("pe", -8)):
        for si, k in enumerate(strikes):
            row = cls[side][si]
            for ti, c in enumerate(row):
                col = colours.get((side, c))
                if col:
                    ax.add_patch(
                        plt.Rectangle((ti, k + off - 7), 1, 14, color=col, alpha=0.55, lw=0)
                    )
    ax.plot(range(len(spot)), spot, color="black", lw=1.1)
    lo = min(s for s in spot if s) - 120
    hi = max(s for s in spot if s) + 120
    ax.set_ylim(lo, hi)
    ax.set_xlim(0, len(times))
    ticks = list(range(0, len(times), 45))
    ax.set_xticks(ticks, [times[i] for i in ticks])
    ax.set_yticks([k for k in strikes if lo <= k <= hi])
    ax.set_title(
        "Writer Flow heat map, NIFTY 30-Nov-2026 (calls above each strike line, puts below)"
    )
    from matplotlib.patches import Patch

    ax.legend(
        handles=[
            Patch(color=GREEN, alpha=0.6, label="Helps the index up (call cover / put write)"),
            Patch(color=RED, alpha=0.6, label="Pushes it down (call write / put cover)"),
        ],
        loc="upper left",
        fontsize=7,
    )
    save(fig, "2a-writer-flow-heatmap.png")


# ---------------------------------------------------------------------- Totals
def totals(flow):
    rows = flow["totals"]
    ce = pe = 0
    cum = []
    for r in rows:
        ce += r["ce_change"]
        pe += r["pe_change"]
        cum.append(
            {
                "time": r["time"],
                "spot": r["spot"],
                "ce": ce,
                "pe": pe,
                "bar": r["pe_change"] - r["ce_change"],
            }
        )
    fig, (a1, a2) = plt.subplots(
        2, 1, figsize=(10, 5), sharex=True, gridspec_kw={"height_ratios": [1, 1.3]}
    )
    x = range(len(cum))
    a1.plot(x, [c["spot"] for c in cum], color="black", lw=1)
    a1.set_ylabel("NIFTY")
    a1.set_title("Writer Flow Totals, NIFTY 30-Nov-2026")
    a2.plot(x, [lakh(c["ce"]) for c in cum], color=RED, label="Call OI added since open")
    a2.plot(x, [lakh(c["pe"]) for c in cum], color=GREEN, label="Put OI added since open")
    a2.bar(
        x,
        [lakh(c["bar"]) for c in cum],
        color=[GREEN if c["bar"] >= 0 else RED for c in cum],
        alpha=0.5,
        width=1,
    )
    a2.axhline(0, color="black", lw=0.6)
    a2.set_ylabel("lakh quantity")
    ticks = list(range(0, len(cum), 45))
    a2.set_xticks(ticks, [cum[i]["time"] for i in ticks])
    a2.legend(fontsize=7, loc="lower left")
    save(fig, "3-writer-flow-totals.png")
    keep = ("09:17", "09:30", "10:00", "11:00", "12:00", "13:00", "14:00", "15:00", CUTOFF)
    return [c for c in cum if c["time"] in keep]


# ----------------------------------------------------------------------- Trend
def trend(flow):
    t = flow["trend"]
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(10, 5), sharex=True)
    x = range(len(t["times"]))
    a1.plot(x, [lakh(v) for v in t["cumulative"]], color=BLUE)
    a1.fill_between(x, [lakh(v) for v in t["cumulative"]], 0, color=BLUE, alpha=0.12)
    a1.bar(
        x,
        [lakh(v) for v in t["pressure"]],
        color=[GREEN if v >= 0 else RED for v in t["pressure"]],
        alpha=0.5,
        width=1,
    )
    a1.axhline(0, color="black", lw=0.6)
    a1.set_ylabel("pressure (lakh, weighted)")
    a1.set_title(
        f"Writer Trend, NIFTY 30-Nov-2026: strength {t['strength']:+.3f}, votes {t['votes']}, score {t['score']:+d}"
    )
    a2.plot(x, t["pcr"], color="#7c3aed", label="PCR (ATM +-15, tapered)")
    a2.set_ylabel("PCR")
    b = a2.twinx()
    b.plot(x, t["support"], color=GREEN, lw=1, label="support wall")
    b.plot(x, t["resistance"], color=RED, lw=1, label="resistance wall")
    b.grid(False)
    b.set_ylabel("wall strike")
    ticks = list(range(0, len(t["times"]), 45))
    a2.set_xticks(ticks, [t["times"][i] for i in ticks])
    a2.legend(fontsize=7, loc="upper left")
    b.legend(fontsize=7, loc="lower right")
    save(fig, "4-writer-trend.png")
    from services.oi_flow_analysis import near_weight

    close = flow["spot"]
    weights = {k: round(near_weight(k, close, 50, 6), 3) for k in range(25600, 26300, 50)}
    keep = {k: v for k, v in t.items() if not isinstance(v, list)}
    keep["weights_at_close"] = weights
    keep["cumulative_last"] = t["cumulative"][-1]
    return keep


# ----------------------------------------------------------------- Option Levels
def option_levels(levels, flow):
    spot = [r["spot"] for r in flow["totals"]]
    fig, ax = plt.subplots(figsize=(10, 5))
    x = range(len(spot))
    ax.plot(x, spot, color="black", lw=1)
    for z in levels["zones"]:
        col = GREEN if z["role"] == "support" else RED
        ax.axhspan(z["low"] - 3, z["high"] + 3, color=col, alpha=0.15)
        ax.axhline(
            z["anchor"],
            color=col,
            lw=2.5 if z["size"] > 0.3 else 1.5,
            ls="-" if z["status"] == "holding" else "--",
        )
        ax.text(
            2,
            z["anchor"] + 6,
            f"{z['role']} {z['anchor']:,.0f} ({z['status']})",
            color=col,
            fontsize=8,
        )
    g = levels["gamma"]
    ax.axhline(g["flip"], color=GREY, ls=":", lw=1.2)
    ax.text(2, g["flip"] + 6, f"gamma flip {g['flip']:,.1f}", color="#555", fontsize=8)
    ticks = list(range(0, len(spot), 45))
    ax.set_xticks(ticks, [flow["totals"][i]["time"] for i in ticks])
    ax.set_title(f"Option Levels, NIFTY 30-Nov-2026 (as at {levels['minute']})")
    save(fig, "5-option-levels.png")
    return {k: levels[k] for k in ("minute", "spot", "zones", "changes", "gamma", "stats")} | {
        "walls": [
            w
            for w in levels["walls"]
            if w["strike"] in (25700, 25800, 25850, 25900, 26000, 26200, 26300, 26500)
        ]
    }


# ------------------------------------------------------------------ Confluence
def confluence(levels, flow):
    with duckdb.connect(str(TRIMMED), read_only=True) as c:
        rows = c.execute(
            "select sample_time, avg(spot) from oi_flow_samples where underlying=? and "
            "trade_date between '2026-11-16' and '2026-11-30' and spot is not null "
            "group by 1 order by 1",
            [UND],
        ).fetchall()
    bars = [
        {"time": int(IST.localize(t).timestamp()), "open": p, "high": p, "low": p, "close": p}
        for t, p in rows
    ]
    js = ROOT / "strategies" / "indicators" / "confluence_levels.js"
    with tempfile.TemporaryDirectory() as d:
        Path(d, "bars.json").write_text(json.dumps(bars))
        Path(d, "levels.json").write_text(json.dumps(levels, default=str))
        Path(d, "run.mjs").write_text(
            f"""import fs from 'fs'
import * as C from {json.dumps(js.as_uri())}
const bars = JSON.parse(fs.readFileSync('{d}/bars.json'))
const body = JSON.parse(fs.readFileSync('{d}/levels.json'))
const spot = bars[bars.length - 1].close
const band = spot * 0.12 / 100
const levels = C.sourceLevels(bars, body, {{ vwap: true }}).sort((a, b) => a.price - b.price)
const all = C.buildZones(levels, spot, band)
const r = C.dayZones(bars, {{}}, body)
console.log(JSON.stringify({{ spot, band, levels, all, shown: r.days[r.days.length - 1].zones }}))
"""
        )
        out = json.loads(
            subprocess.run(
                ["node", str(Path(d, "run.mjs"))], capture_output=True, text=True, check=True
            ).stdout
        )
    spot = [r["spot"] for r in flow["totals"]]
    fig, ax = plt.subplots(figsize=(10, 5.5))
    x = range(len(spot))
    ax.plot(x, spot, color="black", lw=1)
    for z in out["shown"]:
        col = GREEN if z["role"] == "support" else RED
        ax.axhspan(z["low"] - 4, z["high"] + 4, color=col, alpha=0.18)
        ax.axhline(z["price"], color=col, lw=1 + z["score"] / 2)
        ax.text(
            len(spot) - 2,
            z["price"] + 6,
            f"{z['price']:,.1f}  score {z['score']}  {'+'.join(z['codes'])}",
            ha="right",
            color=col,
            fontsize=8,
            weight="bold",
        )
    ax.set_ylim(min(z["low"] for z in out["shown"]) - 60, max(z["high"] for z in out["shown"]) + 60)
    ticks = list(range(0, len(spot), 45))
    ax.set_xticks(ticks, [flow["totals"][i]["time"] for i in ticks])
    ax.set_title(f"Confluence Levels, NIFTY 30-Nov-2026 (zones as at {CUTOFF})")
    save(fig, "6-confluence.png")
    return out


# ------------------------------------------------------------------------ Vega
def vega(today):
    from services.vega_analysis_service import compute_total_vega_lines, compute_vega_series

    by_t = {}
    for t, k, side, _oi, ltp, spot in today:
        by_t.setdefault(t, {})[(k, side)] = (ltp or None, spot)
    times = sorted(by_t)
    strikes = sorted({k for m in by_t.values() for k, _ in m})
    first_spot = next(v[1] for v in by_t[times[0]].values() if v[1])
    atm0 = min(strikes, key=lambda k: abs(k - first_spot))
    forward, legs = [], {}
    for t in times:
        m = by_t[t]
        spot = next((v[1] for v in m.values() if v[1]), None)
        atm = min(strikes, key=lambda k: abs(k - spot)) if spot else atm0
        c, p = m.get((atm, "CE"), (None,))[0], m.get((atm, "PE"), (None,))[0]
        forward.append(atm + c - p if c and p else spot)
    for k in strikes:
        for side in ("CE", "PE"):
            legs[(k, side)] = [by_t[t].get((k, side), (None,))[0] for t in times]

    # The record keeps ATM +-15 around a moving price, so strikes far from the
    # open join it during the day and would step the totals. Keep the strikes
    # priced on at least 95% of minutes on both sides (the service reads
    # every leg from history and has no such gap).
    def whole_day(k, side):
        return sum(p is not None for p in legs[(k, side)]) >= 0.95 * len(times)

    calls = [k for k in strikes if k >= atm0 and whole_day(k, "CE")][:16]
    puts = [k for k in strikes if k <= atm0 and whole_day(k, "PE")][-16:]
    sm = compute_total_vega_lines(times, forward, legs, calls, puts, EXPIRY_DT)
    cp = compute_vega_series(times, forward, legs, [atm0], EXPIRY_DT, 0.0)
    hh = [t.strftime("%H:%M") for t in times]

    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(hh, sm["ce_change"], color=RED, label="Call vega (change since open)")
    ax.plot(hh, sm["pe_change"], color=GREEN, label="Put vega (change since open)")
    ax.axhline(0, color="black", lw=0.6)
    ax.set_xticks(hh[::45])
    ax.legend(fontsize=7)
    ax.set_title(f"Vega Analysis (StockMojo method), NIFTY 01DEC26, 30-Nov-2026, ATM {atm0:,.0f}")
    save(fig, "7-vega-analysis.png")

    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(hh, cp["ce_impact"], color=RED, label=f"CE {atm0:,.0f} vega impact")
    ax.plot(hh, cp["pe_impact"], color=GREEN, label=f"PE {atm0:,.0f} vega impact")
    ax.axhline(0, color="black", lw=0.6)
    ax.set_xticks(hh[::45])
    ax.legend(fontsize=7)
    ax.set_title(
        f"CE/PE Vega Analysis, NIFTY {atm0:,.0f} (ATM locked at the first candle, 09:15), 30-Nov-2026"
    )
    save(fig, "8-ce-pe-vega.png")

    pick = ("09:17", "10:00", "11:00", "12:00", "13:00", "14:00", "15:00", CUTOFF)
    idx = [i for i, h in enumerate(hh) if h in pick]
    first = 1
    ex_k = atm0

    # One leg worked by hand: the ATM call between two minutes.
    from services.vega_analysis_service import _leg_iv_vega, calculate_time_to_expiry_at

    def leg(i, side):
        yrs, _ = calculate_time_to_expiry_at(times[i], EXPIRY_DT)
        p = legs[(ex_k, side)][i]
        iv, v = _leg_iv_vega(p, forward[i], ex_k, yrs, 0.0, "c" if side == "CE" else "p")
        return {
            "time": hh[i],
            "price": p,
            "forward": round(forward[i], 2),
            "iv_pct": round(iv * 100, 3) if iv else None,
            "vega": round(v, 3) if v else None,
        }

    j = next(i for i, h in enumerate(hh) if h == "13:00")
    return {
        "atm_open": atm0,
        "calls": calls,
        "puts": puts,
        "stockmojo": [
            {
                "time": hh[i],
                "ce_level": sm["ce_level"][i],
                "pe_level": sm["pe_level"][i],
                "ce_change": sm["ce_change"][i],
                "pe_change": sm["pe_change"][i],
            }
            for i in idx
        ],
        "cepe": [{"time": hh[i], "ce": cp["ce_impact"][i], "pe": cp["pe_impact"][i]} for i in idx],
        "leg_worked": [leg(first - 1, "CE"), leg(first, "CE"), leg(j, "CE"), leg(j + 1, "CE")],
    }


def main():
    from services.oi_levels_service import LevelsView, levels_payload
    from services.writer_flow_service import FlowView, flow_payload

    OUT.mkdir(parents=True, exist_ok=True)
    trim_record()
    # Yesterday's OI anchor is OI, which the stuck index price does not touch: read it whole.
    today, prev = samples(DAY), samples(PREV, db=DB)
    flow = flow_payload(FlowView(underlying=UND, day=DAY))
    levels = levels_payload(LevelsView(underlying=UND, day=DAY))
    heatmap(flow)
    ex = {
        "oi_profile": oi_profile(today, prev),
        "writer_flow": flow_example(today, flow),
        "totals": totals(flow),
        "trend": trend(flow),
        "levels": option_levels(levels, flow),
        "confluence": confluence(levels, flow),
        "vega": vega(today),
    }
    (OUT / "examples.json").write_text(json.dumps(ex, indent=1, default=str))
    print("wrote", OUT)


if __name__ == "__main__":
    main()
