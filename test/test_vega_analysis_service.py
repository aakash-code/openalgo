"""The pure maths of the Vega Analysis service: no broker, no database."""

import math
from datetime import datetime, timedelta

import pytest

pytest.importorskip("opengreeks")

from services.vega_analysis_service import compute_vega_series, window_strikes  # noqa: E402

EXPIRY = datetime(2026, 12, 1, 15, 30)
START = datetime(2026, 11, 27, 9, 15)
F = 25600.0
RATE = 0.065


def _price(strike, iv, flag, t):
    """Black-76 price, written out so the test does not lean on the code it checks."""
    years = (EXPIRY - t).total_seconds() / (365 * 86400)
    sd = iv * math.sqrt(years)
    d1 = (math.log(F / strike) + sd * sd / 2) / sd
    d2 = d1 - sd
    n = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731
    df = math.exp(-RATE * years)
    if flag == "c":
        return df * (F * n(d1) - strike * n(d2))
    return df * (strike * n(-d2) - F * n(-d1))


def _legs(strikes, ivs_call, ivs_put, times):
    legs = {}
    for k in strikes:
        legs[(k, "CE")] = [_price(k, iv, "c", t) for iv, t in zip(ivs_call, times, strict=True)]
        legs[(k, "PE")] = [_price(k, iv, "p", t) for iv, t in zip(ivs_put, times, strict=True)]
    return legs


def test_window_strikes_takes_listed_strikes_either_side():
    listed = [25500, 25550, 25600, 25650, 25700, 25800]
    assert window_strikes(listed, 25600, 2) == [25500, 25550, 25600, 25650, 25700]
    # The next listed strike, not ATM +- 50: 25750 is not listed.
    assert window_strikes(listed, 25700, 1) == [25650, 25700, 25800]
    assert window_strikes(listed, 25600, 0) == [25600]


def test_rising_call_iv_and_flat_put_iv():
    times = [START + timedelta(minutes=i) for i in range(4)]
    strikes = [25550, 25600, 25650]
    call_iv = [0.12, 0.13, 0.14, 0.15]
    put_iv = [0.14, 0.14, 0.14, 0.14]
    out = compute_vega_series(
        times, [F] * 4, _legs(strikes, call_iv, put_iv, times), strikes, EXPIRY, RATE
    )

    # The first candle has no change to measure.
    assert out["ce_impact"][0] == 0.0 and out["pe_impact"][0] == 0.0
    # Each step is 1 IV point on three strikes: roughly three vegas per step.
    level0 = out["ce_level"][0]
    assert out["ce_impact"][1] == pytest.approx(level0, rel=0.05)
    assert out["ce_impact"][3] == pytest.approx(3 * level0, rel=0.1)
    # Unchanged put IV adds nothing.
    assert abs(out["pe_impact"][3]) < 0.05
    # The per-strike contributions add up to the line.
    assert sum(r["ce_impact"] for r in out["strikes"]) == pytest.approx(
        out["ce_impact"][3], abs=0.05
    )


def test_missing_candle_carries_the_last_price():
    times = [START + timedelta(minutes=i) for i in range(3)]
    legs = _legs([25600], [0.13, 0.13, 0.13], [0.14, 0.14, 0.14], times)
    legs[(25600, "CE")][1] = None
    out = compute_vega_series(times, [F] * 3, legs, [25600], EXPIRY, RATE)
    assert out["ce_level"][1] is not None
    assert abs(out["ce_impact"][2]) < 0.05


def test_unsolvable_leg_is_left_out_not_zeroed():
    times = [START, START + timedelta(minutes=1)]
    # A call priced below intrinsic against this forward has no IV.
    legs = {(25000, "CE"): [100.0, 100.0], (25000, "PE"): [20.0, 20.0]}
    out = compute_vega_series(times, [F, F], legs, [25000], EXPIRY, RATE)
    assert out["ce_impact"] == [None, None]
    assert out["pe_level"][0] is not None


def test_otm_strikes_take_atm_and_the_strikes_beyond_it():
    from services.vega_analysis_service import otm_strikes

    listed = list(range(25400, 25801, 50))
    calls, puts = otm_strikes(listed, 25600, 2)
    assert calls == [25600, 25650, 25700]
    assert puts == [25500, 25550, 25600]


def test_total_vega_change_starts_at_zero_and_sums_each_side():
    from services.vega_analysis_service import compute_total_vega_lines

    times = [START + timedelta(minutes=i) for i in range(3)]
    calls, puts = [25600, 25650], [25550, 25600]
    legs = _legs(sorted(set(calls + puts)), [0.12, 0.12, 0.12], [0.14, 0.14, 0.14], times)
    # The forward falls: calls above it lose vega, puts below it gain.
    forward = [25650.0, 25600.0, 25550.0]
    out = compute_total_vega_lines(times, forward, legs, calls, puts, EXPIRY, 0.0)
    assert out["ce_change"][0] == 0.0 and out["pe_change"][0] == 0.0
    assert out["ce_change"][2] < 0 < out["pe_change"][2]
    # The level is the plain sum of the side's vegas.
    snap = {r["strike"]: r for r in out["strikes"]}
    assert out["ce_level"][2] == pytest.approx(sum(snap[k]["ce"]["vega"] for k in calls), abs=0.05)
    assert all(snap[k]["pe"] is None for k in calls if k not in puts)


def test_nearest_expiry_is_the_first_listed_on_or_after_the_day():
    from datetime import date

    from services.vega_analysis_service import nearest_expiry

    listed = ["08-DEC-26", "01-DEC-26", "29-DEC-26", "bad"]
    assert nearest_expiry(listed, date(2026, 11, 27)) == "01DEC26"
    # The expiry day itself still counts.
    assert nearest_expiry(listed, date(2026, 12, 1)) == "01DEC26"
    assert nearest_expiry(listed, date(2026, 12, 2)) == "08DEC26"
    assert nearest_expiry(listed, date(2027, 1, 5)) is None


# ---------------------------------------------------------------------------
# Today's history cache: a stale frame is answered at once and refreshed once
# ---------------------------------------------------------------------------


def _today_key():
    import services.vega_analysis_service as vas

    today = datetime.now(vas.IST).strftime("%Y-%m-%d")
    return ("NIFTY", "NSE_INDEX", "1m", today, today)


def test_a_stale_frame_answers_at_once_and_is_refreshed_once(monkeypatch):
    import threading

    import pandas as pd

    import services.vega_analysis_service as vas

    key = _today_key()
    old = pd.DataFrame({"close": [1.0]})
    new = pd.DataFrame({"close": [2.0]})
    release = threading.Event()
    calls = []

    def fetch(*args):
        calls.append(args)
        release.wait(5)
        return new

    monkeypatch.setattr(vas, "_fetch_history", fetch)
    vas._LIVE_HISTORY.clear()
    vas._LIVE_HISTORY[key] = (vas.time.monotonic() - vas.LIVE_HISTORY_TTL - 1, old)
    # Its quotes have joined it to now, so it has no gap.
    monkeypatch.setattr(vas, "_unbroken", lambda *a: True)
    try:
        # Three readers while the refresh is still running: all get the old
        # frame without waiting, and only one broker request is made.
        for _ in range(3):
            assert vas._history_df(*key, "k")["close"].iloc[0] == 1.0
        release.set()
        for _ in range(50):
            hit = vas._LIVE_HISTORY.get(key)
            if hit and hit[1]["close"].iloc[0] == 2.0:
                break
            vas.time.sleep(0.05)
        assert vas._LIVE_HISTORY.get(key)[1]["close"].iloc[0] == 2.0
        assert len(calls) == 1
        assert key not in vas._REFRESHING
    finally:
        release.set()
        vas._LIVE_HISTORY.clear()


def test_a_fresh_frame_makes_no_request(monkeypatch):
    import pandas as pd

    import services.vega_analysis_service as vas

    key = _today_key()
    monkeypatch.setattr(vas, "_fetch_history", lambda *a: pytest.fail("fetched a fresh frame"))
    vas._LIVE_HISTORY.clear()
    vas._LIVE_HISTORY[key] = (vas.time.monotonic(), pd.DataFrame({"close": [3.0]}))
    try:
        assert vas._history_df(*key, "k")["close"].iloc[0] == 3.0
    finally:
        vas._LIVE_HISTORY.clear()


def test_the_warm_up_skips_a_holiday_and_loads_a_trading_day(monkeypatch):
    import services.vega_analysis_service as vas
    import services.vega_warmup_service as vw
    import utils.trading_calendar as tc

    seen = []
    monkeypatch.setattr(vas, "get_vega_analysis", lambda **kw: (seen.append(kw), (True, {}, 200))[1])
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "k")

    monkeypatch.setattr(tc, "is_trading_day", lambda d: False)
    assert vw.warm_up() is False and seen == []

    monkeypatch.setattr(tc, "is_trading_day", lambda d: True)
    assert vw.warm_up() is True
    assert seen[0]["underlying"] == "NIFTY" and seen[0]["method"] == "stockmojo"


def test_a_finished_past_day_is_computed_once_and_kept(tmp_path, monkeypatch):
    import services.vega_analysis_service as vas

    monkeypatch.setattr(vas.fno_calendar, "last_days", lambda now: [])  # a session is on
    monkeypatch.setattr(vas, "RESULTS_DIR", str(tmp_path / "vega_results"))
    built = []

    def build(**kw):
        built.append(kw)
        return True, {"status": "success", "time": ["09:15"]}, 200

    monkeypatch.setattr(vas, "_build_vega_analysis", build)
    args = {
        "underlying": "NIFTY",
        "exchange": "NFO",
        "expiry_date": "",
        "interval": "1m",
        "api_key": "k",
        "method": "stockmojo",
    }
    for _ in range(2):
        ok, body, _ = vas.get_vega_analysis(date="2026-11-27", **args)
        assert ok and body["time"] == ["09:15"]
    assert len(built) == 1  # the second answer was the kept one
    # Today (no date) is never kept: it changes every minute.
    vas.get_vega_analysis(**args)
    vas.get_vega_analysis(**args)
    assert len(built) == 3
