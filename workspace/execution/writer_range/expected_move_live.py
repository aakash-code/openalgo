"""The two expected-move formulas on the live record, on the server.

Run on algo after refreshing the record copy (oa-record-age.py), as www-data
from /var/python/openalgo with PYTHONPATH set to it, so the app's own expiry
close and trading calendar decide the time left. Reads only the copy.
"""

import math
from datetime import date, datetime, timedelta

import duckdb

from services.oi_flow_analysis import expiry_close, mcx_close
from utils.logging import get_logger
from utils.trading_calendar import is_trading_day

logger = get_logger(__name__)

RECORD = "/var/lib/oa-record-age/openalgo/oi_flow.duckdb"
UNDERLYINGS = ("NIFTY", "SENSEX", "BANKNIFTY", "CRUDEOIL", "NATURALGAS")
ONE_SD = 1 / math.sqrt(2 / math.pi)
NIGHT = 1.15  # chosen on NIFTY 2021-23 (expected_move.py)
NSE_TIMES = ["09:20", "10:00", "12:00", "14:00"]
TIMES = {"NFO": NSE_TIMES, "BFO": NSE_TIMES, "MCX": ["09:20", "12:00", "17:00", "21:00"]}
SESSION_OPEN_MINUTE = 9 * 60


def read_record() -> tuple[dict, dict]:
    """(option book at each judged minute, the day's last price)."""
    con = duckdb.connect(":memory:")
    con.execute("SET threads TO 1")
    con.execute(f"ATTACH '{RECORD}' AS r (READ_ONLY)")
    rows = con.execute(
        "select underlying, exchange, trade_date, expiry, strftime(sample_time, '%H:%M'),"
        " strike, side, ltp, spot from r.oi_flow_samples where underlying in "
        f"{UNDERLYINGS} order by underlying, trade_date, sample_time"
    ).fetchall()
    book: dict = {}
    last: dict = {}
    for u, x, d, e, hm, k, side, ltp, spot in rows:
        if spot:
            last[(u, d)] = spot
        if hm in TIMES[x]:
            entry = book.setdefault((u, x, d, hm), {}).setdefault(e, {"spot": spot, "legs": {}})
            entry["legs"][(side, k)] = ltp
    return book, last


def straddle(entry: dict) -> float | None:
    legs, spot = entry["legs"], entry["spot"]
    strikes = [k for (s, k) in legs if s == "CE" and legs.get(("PE", k)) and legs[(s, k)]]
    if not strikes or not spot:
        return None
    atm = min(strikes, key=lambda k: abs(k - spot))
    return legs[("CE", atm)] + legs[("PE", atm)]


def sessions_after(day: date, expiry: date) -> int:
    n = 0
    while day < expiry:
        day += timedelta(days=1)
        n += is_trading_day(day)
    return n


def moves(u: str, x: str, d: date, hm: str, expiry: str, s: float) -> tuple[float, float]:
    """(the move shown now, the corrected move) from this minute to the close."""
    t = datetime.combine(d, datetime.strptime(hm, "%H:%M").time())
    expiry_at = expiry_close(expiry, x, u)
    if expiry_at is None:
        raise ValueError(expiry)
    years = max((expiry_at - t).total_seconds() / (365 * 86400), 0.0001)
    now = 0.8 * s / math.sqrt(max(1.0, years * 252))
    hour, minute = mcx_close(d) if x == "MCX" else (15, 30)
    session = hour * 60 + minute - (SESSION_OPEN_MINUTE if x == "MCX" else 9 * 60 + 15)
    left = hour * 60 + minute - (t.hour * 60 + t.minute)
    later = sessions_after(d, expiry_at.date()) * session * (1 + NIGHT)
    return now, ONE_SD * s * math.sqrt(left / (left + later))


def main() -> None:
    book, last = read_record()
    tally: dict = {}
    for (u, x, d, hm), by_expiry in book.items():
        ahead = [e for e in by_expiry if datetime.strptime(e, "%d%b%y").date() >= d]
        if not ahead or (u, d) not in last:
            continue
        expiry = min(ahead, key=lambda e: datetime.strptime(e, "%d%b%y"))
        s = straddle(by_expiry[expiry])
        if not s:
            continue
        now, new = moves(u, x, d, hm, expiry, s)
        moved = abs(last[(u, d)] - by_expiry[expiry]["spot"])
        row = tally.setdefault((u, hm), [0, 0, 0])
        row[0] += 1
        row[1] += moved > now
        row[2] += moved > new
    lines = ["underlying time   days  beyond now  beyond corrected  (target 32%)"]
    for (u, hm), (n, a, b) in sorted(tally.items()):
        lines.append(f"{u:10s} {hm}  {n:4d}  {100 * a / n:8.0f}%  {100 * b / n:12.0f}%")
    logger.info("\n%s", "\n".join(lines))


if __name__ == "__main__":
    main()
