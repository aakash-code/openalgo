"""The morning delta-spread picker on a fixed chain: right strikes, and opening-minute safeguards."""

from services.delta_spread_service import build_pair


def leg(sym, delta, ltp, vol=100, bid=None, ask=None):
    return {"symbol": sym, "delta": delta, "ltp": ltp, "volume": vol,
            "bid": ltp - 0.5 if bid is None else bid, "ask": ltp + 0.5 if ask is None else ask, "lotsize": 65}


CHAIN = [
    {"strike": 25900, "ce": leg("C25900", 0.62, 180), "pe": leg("P25900", -0.38, 90)},
    {"strike": 26000, "ce": leg("C26000", 0.54, 130), "pe": leg("P26000", -0.46, 120)},
    {"strike": 26100, "ce": leg("C26100", 0.45, 95), "pe": leg("P26100", -0.56, 160)},
    {"strike": 26300, "ce": leg("C26300", 0.21, 35), "pe": leg("P26300", -0.79, 300)},
    {"strike": 25700, "ce": leg("C25700", 0.80, 330), "pe": leg("P25700", -0.19, 30)},
]


def test_bear_call_picks_055_and_020():
    p = build_pair(CHAIN, "CE")
    assert p["status"] == "ready"
    assert (p["short"]["strike"], p["hedge"]["strike"]) == (26000, 26300)
    assert p["credit"] == 95 and p["max_loss"] == (300 - 95) * 65 and p["breakeven"] == 26095


def test_bull_put_picks_055_and_020():
    p = build_pair(CHAIN, "PE")
    assert (p["short"]["strike"], p["hedge"]["strike"]) == (26100, 25700)
    assert p["breakeven"] == 26100 - 130


def test_untraded_or_wide_strike_is_skipped():
    chain = [dict(r) for r in CHAIN]
    chain[1] = {**chain[1], "ce": leg("C26000", 0.54, 130, vol=0)}  # not traded yet
    chain[0] = {**chain[0], "ce": leg("C25900", 0.62, 180, bid=150, ask=190)}  # 22% gap
    p = build_pair(chain, "CE")
    assert p["short"]["strike"] == 26100  # next nearest usable delta


def test_waiting_when_nothing_has_traded():
    chain = [{"strike": r["strike"], "ce": {**r["ce"], "volume": 0}, "pe": r["pe"]} for r in CHAIN]
    assert build_pair(chain, "CE")["status"] == "waiting"
