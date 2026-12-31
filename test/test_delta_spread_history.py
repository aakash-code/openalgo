"""Delta Spreads on a past day: chain rebuilt from stored prices, picked by the live rules."""

from datetime import date, datetime

import pytest

from services import delta_spread_history_service as h
from services import delta_spread_service as live


@pytest.fixture(autouse=True)
def _default_delta_targets(monkeypatch, tmp_path):
    """Start from the shipped 0.55 / 0.20 targets, whatever this machine has saved."""
    from services import delta_spread_service as live_svc

    monkeypatch.setitem(live_svc._settings, "short_delta", live_svc.SHORT_DELTA)
    monkeypatch.setitem(live_svc._settings, "hedge_delta", live_svc.HEDGE_DELTA)
    monkeypatch.setattr(live_svc, "_store_path", lambda: tmp_path / "delta_spreads.json")


DAY = date(2026, 12, 4)
EXPIRY = date(2026, 12, 8)


@pytest.fixture(autouse=True)
def _expiries_have_passed(monkeypatch):
    """Pin "today" after every expiry the tests use, so they do not depend on the run date."""
    monkeypatch.setattr(h, "_today", lambda: date(2027, 6, 1))


def _price(forward, strike, side, years, vol=0.12):
    from opengreeks.black76 import black

    return float(black("c" if side == "CE" else "p", forward, strike, years, 0.0, vol))


def _quotes(forward=25600.0, at=datetime(2026, 12, 4, 9, 20)):
    years = h.years_between(at, EXPIRY)
    out = []
    for k in range(24600, 26650, 50):
        for side in ("CE", "PE"):
            sym = f"NIFTY08DEC26{k}{side}"
            out.append(
                h.Quote(sym, float(k), side, round(_price(forward, k, side, years), 2), 1000.0)
            )
    return out


def test_symbol_parts_are_read_and_futures_ignored():
    n = h.parse_name("NIFTY08DEC2625900CE")
    assert n == h.OptionName("NIFTY", EXPIRY, 25900.0, "CE")
    assert h.parse_name("NIFTY29DEC26FUT") is None
    other = h.parse_name("NIFTYNXT5008DEC2670000CE")
    assert other is None or other.underlying != "NIFTY"


def test_expiry_day_rolls_to_the_next_expiry_like_the_live_job():
    expiries = {date(2026, 12, 1), EXPIRY, date(2026, 12, 15)}
    assert h.pick_expiry(expiries, date(2026, 12, 1)) == EXPIRY
    assert h.pick_expiry(expiries, DAY) == EXPIRY
    assert h.pick_expiry(expiries, date(2026, 12, 20)) is None


def test_forward_from_parity_recovers_the_forward_used_to_price():
    f = h.parity_forward(_quotes(forward=25612.0))
    assert f == pytest.approx(25612.0, abs=1.0)


def test_delta_from_a_price_matches_black76_on_the_same_inputs():
    from opengreeks.black76 import delta

    years = h.years_between(datetime(2026, 12, 4, 9, 20), EXPIRY)
    px = _price(25600, 25800, "CE", years, vol=0.15)
    d, iv = h.black76_delta(px, 25600, 25800, years, "CE")
    assert iv == pytest.approx(15.0, abs=0.01)
    assert d == pytest.approx(float(delta("c", 25600, 25800, years, 0.0, 0.15)), abs=1e-4)
    assert h.black76_delta(0.0, 25600, 25800, years, "CE") == (None, None)


def test_pick_from_a_rebuilt_chain_is_the_live_pick_on_that_chain():
    at = datetime(2026, 12, 4, 9, 20)
    chain, forward = h.build_chain(_quotes(), at, EXPIRY, 65)
    assert forward == pytest.approx(25600, abs=1)
    for side in ("CE", "PE"):
        pair = live.build_pair(chain, side)
        assert pair["status"] == "ready"
        assert live.SHORT_BAND[0] <= pair["short"]["delta"] <= live.SHORT_BAND[1]
        assert live.HEDGE_BAND[0] <= pair["hedge"]["delta"] <= live.HEDGE_BAND[1]
        further = pair["hedge"]["strike"] > pair["short"]["strike"]
        assert further if side == "CE" else not further


def test_broker_delta_from_ticks_is_kept_not_recomputed():
    q = h.Quote("NIFTY08DEC2625600CE", 25600.0, "CE", 150.0, 10.0, delta=0.42, iv=13.0)
    chain, _ = h.build_chain([q], datetime(2026, 12, 4, 9, 20), EXPIRY, 65)
    assert chain[0]["ce"]["delta"] == 0.42


def test_bars_after_the_pick_time_do_not_change_the_pick():
    at = h._epoch(DAY, datetime(2026, 12, 4, 9, 20).time())
    bars = [
        ("NIFTY08DEC2625600CE", at - 120, 100.0, 5),
        ("NIFTY08DEC2625600CE", at - 60, 101.0, 5),  # ends exactly at the pick time
        ("NIFTY08DEC2625600CE", at, 999.0, 5),  # still forming at the pick time
    ]
    q = h._bar_quotes(bars, at)
    assert q[0].ltp == 101.0 and q[0].volume == 10
    q2 = h._bar_quotes([*bars, ("NIFTY08DEC2625600CE", at + 60, 5.0, 900)], at)
    assert q2[0].ltp == 101.0 and q2[0].volume == 10


def _pair(side, short_ltp, hedge_ltp):
    return {
        "status": "ready",
        "side": side,
        "short": {"symbol": "S", "ltp": short_ltp, "strike": 25600},
        "hedge": {"symbol": "H", "ltp": hedge_ltp, "strike": 26000},
        "credit": round(short_ltp - hedge_ltp, 2),
    }


def test_replay_profits_when_the_spread_value_falls_and_loses_when_it_rises():
    pair = _pair("CE", 150.0, 50.0)
    falling = {"S": [(1, 150.0), (2, 120.0), (3, 90.0)], "H": [(1, 50.0), (2, 40.0), (3, 30.0)]}
    r = h.replay(pair, falling, 65)
    assert r["gross_pnl"] == pytest.approx((100 - 60) * 65)
    assert r["net_pnl"] < r["gross_pnl"]
    assert r["best"]["t"] == 3 and r["worst"]["t"] == 1
    rising = {"S": [(1, 150.0), (2, 200.0)], "H": [(1, 50.0), (2, 60.0)]}
    assert h.replay(pair, rising, 65)["gross_pnl"] == pytest.approx((100 - 140) * 65)


def test_replay_carries_the_last_hedge_price_over_a_missing_minute():
    pair = _pair("PE", 150.0, 50.0)
    series = {"S": [(1, 150.0), (2, 140.0)], "H": [(1, 50.0)]}
    r = h.replay(pair, series, 65)
    assert [p["value"] for p in r["points"]] == [100.0, 90.0]


def test_a_waiting_pair_has_no_replay():
    assert h.replay({"status": "waiting"}, {}, 65) is None


@pytest.mark.parametrize(
    ("day", "at", "msg"),
    [
        ("2026-13-01", "09:20", "Choose a date"),
        ("2026-12-04'; DROP TABLE x;--", "09:20", "Choose a date"),
        (["2026-12-04"], "09:20", "Choose a date"),
        ("2026-12-04", 920, "HH:MM"),
        ("2026-12-04", "09:20:59x", "HH:MM"),
        ("2026-12-04", "9h20", "HH:MM"),
        ("2026-12-04", "09:00", "between"),
        ("2999-01-01", "09:20", "past day"),
    ],
)
def test_bad_date_or_time_is_refused_with_a_sentence(day, at, msg):
    with pytest.raises(h.HistoryError) as e:
        h._parse_when(day, at)
    assert msg in e.value.message


def test_expiry_day_uses_bars_when_ticks_hold_only_the_expiring_contracts():
    expiring = [
        h.Quote(f"NIFTY04DEC26{k}CE", float(k), "CE", 10.0, 1.0) for k in range(25000, 26500, 50)
    ]
    nxt = _quotes()
    quotes, source, expiry = h.choose_source(expiring, nxt, DAY)
    assert (source, expiry) == ("bars", EXPIRY)
    assert all(h.parse_name(q.symbol).expiry == EXPIRY for q in quotes)


def test_bars_come_first_and_take_bid_ask_from_fresh_ticks():
    at = h._epoch(DAY, datetime(2026, 12, 4, 10, 0).time())
    bars = _quotes()
    ticks = [
        h.Quote(q.symbol, q.strike, q.side, q.ltp + 9, 1, q.ltp - 0.5, q.ltp + 0.5, ts=at - 10)
        for q in _quotes()
    ]
    quotes, source, _ = h.choose_source(ticks, bars, DAY, "NIFTY", at)
    assert source == "bars"
    assert quotes[0].ltp == bars[0].ltp and quotes[0].bid == bars[0].ltp - 0.5
    assert h.choose_source([], [], DAY) == ([], "", None)


def test_ticks_alone_are_used_only_while_the_recorder_was_running():
    at = h._epoch(DAY, datetime(2026, 12, 4, 14, 30).time())
    live_ticks = [h.Quote(q.symbol, q.strike, q.side, q.ltp, 1, ts=at - 5) for q in _quotes()]
    assert h.choose_source(live_ticks, [], DAY, "NIFTY", at)[1] == "ticks"
    # Recorder stopped at 13:43: every tick is 47 minutes old at 14:30.
    stopped = [h.Quote(q.symbol, q.strike, q.side, q.ltp, 1, ts=at - 47 * 60) for q in _quotes()]
    assert h.choose_source(stopped, [], DAY, "NIFTY", at) == ([], "", None)
    # Stopped four minutes ago: recent enough to pass the stale cut, but not running.
    paused = [h.Quote(q.symbol, q.strike, q.side, q.ltp, 1, ts=at - 240) for q in _quotes()]
    assert h.choose_source(paused, [], DAY, "NIFTY", at) == ([], "", None)


def test_a_tick_older_than_five_minutes_is_left_out_of_a_tick_pick():
    at = h._epoch(DAY, datetime(2026, 12, 4, 10, 0).time())
    ticks = [h.Quote(q.symbol, q.strike, q.side, q.ltp, 1, ts=at - 5) for q in _quotes()]
    ticks.append(h.Quote("NIFTY08DEC2627000CE", 27000.0, "CE", 1.0, 1, ts=at - 600))
    quotes, _, _ = h.choose_source(ticks, [], DAY, "NIFTY", at)
    assert "NIFTY08DEC2627000CE" not in {q.symbol for q in quotes}


def test_replay_reports_a_stretch_with_no_prices():
    pair = _pair("CE", 150.0, 50.0)
    series = {"S": [(60, 150.0), (120, 149.0), (3000, 140.0)], "H": [(60, 50.0)]}
    r = h.replay(pair, series, 65)
    assert r["gap"] == {"from": 120, "to": 3000}
    assert h.replay(pair, {"S": [(60, 150.0), (120, 149.0)], "H": [(60, 50.0)]}, 65)["gap"] is None


def test_sensex_spread_is_charged_at_bse_rates():
    base = _pair("CE", 150.0, 50.0)
    nfo = {
        **base,
        "short": {**base["short"], "symbol": "NIFTY08DEC2625600CE"},
        "hedge": {**base["hedge"], "symbol": "NIFTY08DEC2626000CE"},
    }
    bfo = {
        **nfo,
        "short": {**nfo["short"], "symbol": "SENSEX04DEC2684000CE"},
        "hedge": {**nfo["hedge"], "symbol": "SENSEX04DEC2684500CE"},
    }
    fills = {
        "opened": date(2026, 9, 22),
        "closed": date(2026, 9, 22),
        "short_close": 120.0,
        "hedge_close": 30.0,
        "lotsize": 20,
    }
    a = h._round_trip_charges(nfo, **fills)
    b = h._round_trip_charges(bfo, **fills)
    assert b < a  # BSE's transaction charge is lower than NSE's on the same premium


def test_lot_comes_from_the_expired_contract_record(monkeypatch):
    import contextlib

    import duckdb

    conn = duckdb.connect()
    conn.execute(
        "CREATE TABLE expired_fno_contracts (openalgo_symbol VARCHAR, expiry_date DATE, lot_size INTEGER)"
    )
    conn.execute(
        "INSERT INTO expired_fno_contracts VALUES ('NIFTYNXT5025NOV2570000CE', '2025-11-25', 25),"
        " ('NIFTY25NOV2526000CE', '2025-11-25', 75)"
    )

    @contextlib.contextmanager
    def store():
        yield conn

    monkeypatch.setattr(h, "_historify", store)
    assert h._lot_size("NIFTY", date(2025, 11, 25)) == 75


def test_expired_contract_is_served_from_the_store(monkeypatch):
    from services import history_service as hs

    bars = {"status": "success", "data": [{"timestamp": 1, "close": 5.0}]}
    monkeypatch.setattr(hs, "get_token", lambda s, e: None)
    monkeypatch.setattr(hs, "get_history_from_db", lambda *a: (True, bars, 200))
    assert hs._expired_from_store(
        "NIFTY01DEC2625600CE", "NFO", "1m", "2026-12-01", "2026-12-06"
    ) == (True, bars, 200)


def test_live_symbol_or_one_the_store_lacks_goes_on_to_the_broker(monkeypatch):
    from services import history_service as hs

    monkeypatch.setattr(hs, "get_token", lambda s, e: "123")
    assert (
        hs._expired_from_store("NIFTY08DEC2625600CE", "NFO", "1m", "2026-12-01", "2026-12-06")
        is None
    )
    monkeypatch.setattr(hs, "get_token", lambda s, e: None)
    monkeypatch.setattr(hs, "get_history_from_db", lambda *a: (False, {"status": "error"}, 404))
    assert (
        hs._expired_from_store("NIFTY01DEC2625600CE", "NFO", "1m", "2026-12-01", "2026-12-06")
        is None
    )


def test_a_symbol_that_is_not_an_expired_contract_never_reads_the_store(monkeypatch):
    from services import history_service as hs

    def boom(*a):
        raise AssertionError("must not read the store")

    monkeypatch.setattr(hs, "get_token", lambda s, e: None)
    monkeypatch.setattr(hs, "get_history_from_db", boom)
    for sym in ("SBIN", "NIFTY", "NIFTY28DEC2825600CE", "NIFTY28DEC28FUT"):
        assert hs._expired_from_store(sym, "NFO", "1m", "2026-12-01", "2026-12-06") is None
    assert hs._past_expiry("NIFTY01DEC2625600CE") and hs._past_expiry("CRUDEOILM20MAY24FUT")
    assert hs._past_expiry("VEDL25APR24292.5CE")


def test_far_month_contracts_alone_do_not_make_a_day_pickable():
    far = [(date(2025, 10, 13), f"NIFTY30MAR26{k}CE") for k in range(24000, 26000, 50)]
    near = [(DAY, f"NIFTY08DEC26{k}{s}") for k in range(25000, 25500, 50) for s in ("CE", "PE")]
    assert h.pickable_days(far + near, "NIFTY") == {DAY}


def test_a_day_with_calls_only_is_not_offered():
    calls = [(DAY, f"NIFTY08DEC26{k}CE") for k in range(24000, 26600, 50)]
    assert h.pickable_days(calls, "NIFTY") == set()
    assert h.pick_expiry({date(2026, 3, 30)}, date(2025, 10, 13)) is None


def test_weekly_index_never_falls_back_to_the_monthly():
    monthly = date(2026, 12, 29)
    assert h.pick_expiry({monthly}, DAY, "NIFTY") is None
    assert h.pick_expiry({monthly}, DAY, "BANKNIFTY") == monthly


def test_refusal_names_the_time_stored_prices_start():
    start = h._epoch(DAY, datetime(2026, 12, 4, 14, 20).time())
    bars = [(f"NIFTY08DEC26{k}CE", start, 10.0, 1) for k in range(25000, 26500, 50)]
    msg = h._why_no_pick("NIFTY", DAY, datetime(2026, 12, 4, 9, 20).time(), bars)
    assert "start at 14:21" in msg and "later time" in msg
    assert "another day" in h._why_no_pick("NIFTY", DAY, datetime(2026, 12, 4, 9, 20).time(), [])


def test_download_keeps_only_strikes_near_the_day(monkeypatch):
    from services import expired_fno_service as fno

    pending = [
        {"openalgo_symbol": f"NIFTY08DEC26{k}CE", "strike_price": float(k)}
        for k in (20000, 25500, 31000)
    ] + [{"openalgo_symbol": "NIFTY29DEC26FUT", "strike_price": None}]
    sent = {}
    monkeypatch.setattr(fno, "get_auth_token_broker", lambda k: ("tok", "upstox"))
    monkeypatch.setattr(fno, "resolve_underlying_key", lambda u: ("KEY", "NFO"))
    monkeypatch.setattr(fno, "get_pending_expired_fno_contracts", lambda *a, **k: list(pending))
    monkeypatch.setattr(fno, "create_expired_fno_job", lambda rec: None)

    class Pool:
        def submit(self, fn, job_id, tok, contracts, *a):
            sent["symbols"] = [c["openalgo_symbol"] for c in contracts]

    monkeypatch.setattr(fno, "_get_executor", lambda: Pool())
    ok, _, _ = fno.start_expired_fno_download(
        "NIFTY", ["2026-12-08"], ["CE"], "k", strike_range=(24000.0, 27000.0)
    )
    assert ok and sent["symbols"] == ["NIFTY08DEC2625500CE", "NIFTY29DEC26FUT"]


def test_download_is_refused_without_a_broker_that_keeps_expired_contracts(monkeypatch):
    from services import expired_fno_service as fno

    monkeypatch.setattr(
        fno, "get_expired_fno_capability", lambda k: (True, {"supported": False}, 200)
    )
    with pytest.raises(h.HistoryError) as e:
        h.start_download("k", "NIFTY", "2026-12-04")
    assert "Upstox or Dhan" in e.value.message


def test_download_asks_for_the_weekly_the_live_job_would_trade(monkeypatch):
    from services import expired_fno_service as fno

    calls = {}
    monkeypatch.setattr(
        fno, "get_expired_fno_capability", lambda k: (True, {"supported": True}, 200)
    )
    monkeypatch.setattr(
        fno,
        "get_cached_expiries",
        lambda u, k: (
            True,
            {"expiries": [{"expiry_date": "2026-12-08"}, {"expiry_date": "2026-12-29"}]},
            200,
        ),
    )
    monkeypatch.setattr(h, "_index_range", lambda k, u, d: (25400.0, 25700.0))
    monkeypatch.setattr(
        fno, "get_cached_contracts", lambda u, e, k: (True, {"contracts": [1]}, 200)
    )

    def start(u, exp, types, k, **kw):
        calls.update(exp=exp, types=types, **kw)
        return True, {"job_id": "J1", "total_contracts": 60}, 200

    monkeypatch.setattr(fno, "start_expired_fno_download", start)
    h._downloads.clear()
    out = h.start_download("k", "NIFTY", "2026-12-04")
    assert out["expiry"] == "2026-12-08" and calls["exp"] == ["2026-12-08"]
    low, high = calls["strike_range"]
    assert low < 25400 and high > 25700 and high - low < 2500


def test_a_missing_day_is_marked_so_the_panel_offers_the_download():
    msg_err = h.HistoryError("x", 404, missing=True)
    assert msg_err.missing and not h.HistoryError("y").missing


def test_a_market_holiday_is_refused_before_anything_is_read():
    with pytest.raises(h.HistoryError) as e:
        h._parse_when("2026-12-05", "09:20")  # a Saturday
    assert "market was closed" in e.value.message


def _calendar(monkeypatch, holidays):
    from utils import trading_calendar

    monkeypatch.setattr(
        trading_calendar, "is_trading_day", lambda d: d.weekday() < 5 and d not in holidays
    )


def test_expiry_moved_by_a_holiday_still_rolls_to_the_next_weekly(monkeypatch):
    # 24 Nov 2026 was a holiday, so that week's expiry was Monday 23 Nov.
    _calendar(monkeypatch, {date(2026, 11, 24)})
    expiries = {date(2026, 11, 23), date(2026, 12, 1), date(2026, 12, 29)}
    assert h.weekly_expiry("NIFTY", date(2026, 11, 20)) == date(2026, 11, 23)
    assert h.pick_expiry(expiries, date(2026, 11, 23), "NIFTY") == date(2026, 12, 1)


def test_a_missing_weekly_is_refused_not_replaced_by_a_later_one(monkeypatch):
    # Only the 20 Jan contracts were stored; on 12 Jan the live job traded 13 Jan.
    _calendar(monkeypatch, set())
    assert h.pick_expiry({date(2026, 1, 20)}, date(2026, 1, 12), "NIFTY") is None
    assert h.pick_expiry(
        {date(2026, 1, 13), date(2026, 1, 20)}, date(2026, 1, 13), "NIFTY"
    ) == date(2026, 1, 20)
    assert h.weekly_expiry("SENSEX", date(2026, 1, 12)) == date(2026, 1, 15)


def _chain_without(drop):
    at = datetime(2026, 12, 4, 10, 0)
    quotes = [q for q in _quotes() if not drop(q)]
    return h.build_chain(quotes, at, EXPIRY, 65)[0]


def test_a_spread_resting_on_strikes_the_store_lacks_is_not_shown_as_a_pick():
    # Only out-of-the-money calls stored: the 0.55 call (in the money) is missing.
    chain = _chain_without(lambda q: q.side == "CE" and q.strike < 25700)
    ce = h._checked_pair(chain, "CE", "NIFTY")
    assert ce["status"] == "missing" and "0.55" in ce["message"]
    assert h._checked_pair(chain, "PE", "NIFTY")["status"] == "ready"


def test_a_full_chain_gives_the_live_pick_unchanged():
    chain = _chain_without(lambda q: False)
    for side in ("CE", "PE"):
        assert h._checked_pair(chain, side, "NIFTY") == live.build_pair(chain, side)


def test_an_out_of_band_leg_next_to_a_stored_strike_is_kept():
    # Deltas can jump past the band between two stored strikes; live picks the nearest too.
    chain = [
        {"strike": 25600.0, "ce": {"ltp": 200.0, "delta": 0.63}},
        {"strike": 25650.0, "ce": {"ltp": 170.0, "delta": 0.47}},
    ]
    assert not h.missing_neighbour(chain, "CE", {"strike": 25650.0, "delta": 0.47}, live.SHORT_BAND)
    assert h.missing_neighbour(chain[1:], "CE", {"strike": 25650.0, "delta": 0.47}, live.SHORT_BAND)


def test_lot_follows_the_expiry_when_the_exchange_is_changing_it():
    listed = [(date(2026, 12, 10), 20), (date(2026, 12, 31), 20), (date(2027, 1, 7), 25)]
    assert h.lot_by_expiry(listed, date(2026, 12, 4)) == 20
    assert h.lot_by_expiry(listed, date(2027, 1, 7)) == 25
    assert h.lot_by_expiry([], date(2026, 12, 4)) is None


def test_two_downloads_at_once_start_one_job(monkeypatch):
    import threading
    import time as clock

    from services import expired_fno_service as fno

    started = []
    monkeypatch.setattr(
        fno, "get_expired_fno_capability", lambda k: (True, {"supported": True}, 200)
    )
    monkeypatch.setattr(
        fno, "get_cached_expiries", lambda u, k: (True, {"expiries": ["2026-12-08"]}, 200)
    )
    monkeypatch.setattr(h, "_index_range", lambda k, u, d: (25400.0, 25700.0))
    monkeypatch.setattr(
        fno, "get_cached_contracts", lambda u, e, k: (True, {"contracts": [1]}, 200)
    )
    monkeypatch.setattr(
        fno, "get_job_status", lambda j: (True, {"job": {"status": "running"}}, 200)
    )

    def start(*a, **k):
        clock.sleep(0.2)  # the broker calls take time; the second request arrives meanwhile
        started.append(1)
        return True, {"job_id": f"J{len(started)}", "total_contracts": 60}, 200

    monkeypatch.setattr(fno, "start_expired_fno_download", start)
    h._downloads.clear()
    out = []
    gate = threading.Barrier(2)

    def go():
        gate.wait()
        out.append(h.start_download("k", "NIFTY", "2026-12-04"))

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(started) == 1
    assert {o["job_id"] for o in out} == {"J1"}


def test_daily_bars_of_an_expired_contract_are_built_from_its_minutes():
    from services import history_service as hs

    day1 = 1768189500  # 2026-01-12 09:15 IST
    rows = [
        {"timestamp": day1, "open": 10, "high": 12, "low": 9, "close": 11, "volume": 5, "oi": 1},
        {
            "timestamp": day1 + 60,
            "open": 11,
            "high": 15,
            "low": 8,
            "close": 14,
            "volume": 7,
            "oi": 2,
        },
        {
            "timestamp": day1 + 86400,
            "open": 20,
            "high": 21,
            "low": 19,
            "close": 20,
            "volume": 1,
            "oi": 3,
        },
    ]
    out = hs._daily_from_minutes(rows)
    assert len(out) == 2
    assert out[0] == {
        "timestamp": 1768176000,
        "open": 10,
        "high": 15,
        "low": 8,
        "close": 14,
        "volume": 12,
        "oi": 2,
    }
    assert out[1]["timestamp"] == 1768176000 + 86400


def test_fill_gaps_refetches_downloaded_contracts_in_full(monkeypatch):
    from services import expired_fno_service as fno

    seen = {}
    monkeypatch.setattr(fno, "get_auth_token_broker", lambda k: ("tok", "upstox"))
    monkeypatch.setattr(fno, "resolve_underlying_key", lambda u: ("KEY", "NFO"))

    def pending(key, exp, types, include_downloaded=False):
        seen["include"] = include_downloaded
        return [{"openalgo_symbol": "NIFTY01DEC2625750CE", "strike_price": 25750.0}]

    monkeypatch.setattr(fno, "get_pending_expired_fno_contracts", pending)
    monkeypatch.setattr(fno, "create_expired_fno_job", lambda rec: None)

    class Pool:
        def submit(self, fn, job_id, tok, contracts, look_back, incremental, broker):
            seen["incremental"] = incremental

    monkeypatch.setattr(fno, "_get_executor", lambda: Pool())
    fno.start_expired_fno_download(
        "NIFTY", ["2026-12-01"], ["CE"], "k", incremental=True, fill_gaps=True
    )
    assert seen == {"include": True, "incremental": False}
    fno.start_expired_fno_download("NIFTY", ["2026-12-01"], ["CE"], "k", incremental=True)
    assert seen == {"include": True, "incremental": True}


def test_a_day_whose_expiry_has_not_passed_downloads_live_contracts(monkeypatch):
    from database import symbol as sym
    from services import expired_fno_service as fno
    from services import historify_service as historify

    monkeypatch.setattr(h, "_today", lambda: date(2026, 12, 7))
    monkeypatch.setattr(h, "_index_range", lambda k, u, d: (25500.0, 25700.0))
    monkeypatch.setattr(
        fno, "get_expired_fno_capability", lambda k: pytest.fail("expired service asked")
    )

    class Q:
        def filter(self, *a):
            return self

        def all(self):
            return [("NIFTY08DEC2625600CE",), ("NIFTY08DEC2625600PE",), ("NIFTY08DEC26FUT",)]

    monkeypatch.setattr(sym.db_session, "query", lambda *a: Q())
    sent = {}

    def job(kind, symbols, interval, start, end, key, *a, **k):
        sent.update(symbols=[s["symbol"] for s in symbols], interval=interval, days=(start, end))
        return True, {"job_id": "abc"}, 200

    monkeypatch.setattr(historify, "create_and_start_job", job)
    out = h.start_download("k", "NIFTY", "2026-12-02")
    assert out["expiry"] == "2026-12-08" and out["job_id"] == "h:abc"
    assert sent == {
        "symbols": ["NIFTY08DEC2625600CE", "NIFTY08DEC2625600PE"],
        "interval": "1m",
        "days": ("2026-12-02", "2026-12-02"),
    }
    monkeypatch.setattr(
        historify,
        "get_job_status",
        lambda j: (
            True,
            {
                "job": {
                    "status": "completed",
                    "total_symbols": 2,
                    "completed_symbols": 2,
                    "failed_symbols": 0,
                }
            },
            200,
        ),
    )
    st = h.download_status("h:abc")
    assert (st["state"], st["done"], st["total"]) == ("completed", 2, 2)

    # A running job for one day is never reused for another day of the expiry.
    monkeypatch.setattr(
        historify, "get_job_status", lambda j: (True, {"job": {"status": "running"}}, 200)
    )
    sent.clear()
    again = h.start_download("k", "NIFTY", "2026-12-03")
    assert "reused" not in again and sent["days"] == ("2026-12-03", "2026-12-03")
    assert h.start_download("k", "NIFTY", "2026-12-03")["reused"] is True


def test_a_live_job_still_downloading_reads_running_whatever_its_label(monkeypatch):
    from services import historify_service as historify

    monkeypatch.setattr(
        historify,
        "get_job_status",
        lambda j: (
            True,
            {
                "job": {
                    "status": "failed",
                    "total_symbols": 72,
                    "completed_symbols": 30,
                    "failed_symbols": 0,
                }
            },
            200,
        ),
    )
    monkeypatch.setitem(historify._running_jobs, "abc", True)
    assert h.download_status("h:abc")["state"] == "running"
    monkeypatch.delitem(historify._running_jobs, "abc")
    assert h.download_status("h:abc")["state"] == "failed"
