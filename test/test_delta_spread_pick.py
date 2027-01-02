import pytest

"""The morning delta-spread picker on a fixed chain: right strikes, and opening-minute safeguards."""

from services.delta_spread_service import build_pair


@pytest.fixture(autouse=True)
def _default_delta_targets(monkeypatch, tmp_path):
    """Start from the shipped 0.55 / 0.20 targets, whatever this machine has saved."""
    from services import delta_spread_service as live_svc

    monkeypatch.setitem(live_svc._settings, "short_delta", live_svc.SHORT_DELTA)
    monkeypatch.setitem(live_svc._settings, "hedge_delta", live_svc.HEDGE_DELTA)
    monkeypatch.setattr(live_svc, "_store_path", lambda: tmp_path / "delta_spreads.json")


def leg(sym, delta, ltp, vol=100, bid=None, ask=None):
    return {
        "symbol": sym,
        "delta": delta,
        "ltp": ltp,
        "volume": vol,
        "bid": ltp - 0.5 if bid is None else bid,
        "ask": ltp + 0.5 if ask is None else ask,
        "lotsize": 65,
    }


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


# ── safeguards added in the hardening pass ──────────────────────────────────

import pytest  # noqa: E402

from services import delta_spread_service as svc  # noqa: E402


def test_hedge_is_never_inside_the_short():
    # The only 0.20-ish call sits below the short: no valid hedge, so it waits.
    chain = [
        {"strike": 26000, "ce": leg("C26000", 0.55, 130), "pe": None},
        {"strike": 25000, "ce": leg("C25000", 0.20, 20), "pe": None},
    ]
    assert build_pair(chain, "CE")["status"] == "waiting"


def test_no_credit_waits():
    chain = [
        {"strike": 26000, "ce": leg("C26000", 0.55, 30), "pe": None},
        {"strike": 26300, "ce": leg("C26300", 0.20, 35), "pe": None},
    ]
    assert build_pair(chain, "CE")["status"] == "waiting"


def test_unknown_underlying_refused():
    with pytest.raises(svc.DeltaSpreadError):
        svc.normalise_underlying("RELIANCE; DROP")
    assert svc.normalise_underlying(" nifty ") == "NIFTY"


@pytest.mark.parametrize("lots", ["x", 0, -1, svc.MAX_LOTS + 1, None])
def test_bad_lots_refused_before_any_order(lots, monkeypatch):
    calls = []
    monkeypatch.setattr(svc, "_order", lambda *a, **k: calls.append(a) or (True, {"orderid": "1"}))
    with pytest.raises(svc.DeltaSpreadError):
        svc.place_pair("k", "NIFTY", "CE", lots)
    assert calls == []


def _ready(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/openalgo.db")
    monkeypatch.setattr(svc, "_loaded_from_disk", True)
    monkeypatch.setattr(svc, "_picks", {})
    monkeypatch.setattr(svc, "_last_pick_at", {})
    monkeypatch.setattr(svc, "_last_place_at", {})
    monkeypatch.setattr(svc, "_freeze_limit", lambda *a: 1800)
    reads = []

    def fake_pick_now(api_key, underlying, now, reason):
        reads.append(reason)
        return {
            "underlying": underlying,
            "exchange": "NFO",
            "expiry": "08DEC26",
            "day": now.date().isoformat(),
            "picked_at": now.strftime("%H:%M:%S"),
            "pairs": [build_pair(CHAIN, "CE"), build_pair(CHAIN, "PE")],
        }

    monkeypatch.setattr(svc, "_pick_now", fake_pick_now)
    return reads


def test_get_reads_the_chain_once_and_repick_respects_cooldown(monkeypatch, tmp_path):
    reads = _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    svc.pick("k", "NIFTY")  # cached
    svc.pick("k", "NIFTY", force=True)  # inside the cool-down: cached
    assert len(reads) == 1
    monkeypatch.setattr(svc, "_last_pick_at", {"NIFTY": 0.0})
    svc.pick("k", "NIFTY", force=True)
    assert len(reads) == 2


def test_picks_survive_a_restart(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    first = svc.pick("k", "NIFTY")
    monkeypatch.setattr(svc, "_picks", {})
    monkeypatch.setattr(svc, "_loaded_from_disk", False)
    assert svc.todays("NIFTY")["picked_at"] == first["picked_at"]


def test_place_order_sequence_and_short_failure_closes_hedge(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    sent = []

    def fake_order(api_key, symbol, ex, action, qty):
        sent.append((action, symbol, qty))
        return (action != "SELL" or symbol != "C26000"), {"orderid": str(len(sent)), "message": "x"}

    monkeypatch.setattr(svc, "_order", fake_order)
    monkeypatch.setattr(svc, "_filled", lambda *a: True)
    with pytest.raises(svc.DeltaSpreadError, match="closed again"):
        svc.place_pair("k", "NIFTY", "CE", 2)
    assert sent == [("BUY", "C26300", 130), ("SELL", "C26000", 130), ("SELL", "C26300", 130)]


def test_short_not_sent_when_hedge_unconfirmed(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    sent = []
    monkeypatch.setattr(
        svc, "_order", lambda a, s, e, act, q: sent.append(act) or (True, {"orderid": "1"})
    )
    monkeypatch.setattr(svc, "_filled", lambda *a: None)
    with pytest.raises(svc.DeltaSpreadError, match="not filled"):
        svc.place_pair("k", "NIFTY", "PE", 1)
    assert sent == ["BUY"]


def _place_with_fills(monkeypatch, tmp_path, fills):
    """Every order accepted; the n-th order then fills as ``fills[n]`` says. Returns the orders sent."""
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    sent = []
    monkeypatch.setattr(
        svc,
        "_order",
        lambda a, sym, e, act, q: (
            sent.append((act, sym, q)) or (True, {"orderid": str(len(sent) - 1)})
        ),
    )
    monkeypatch.setattr(svc, "_filled", lambda a, order_id: fills[int(order_id)])
    return sent


def test_a_short_the_broker_rejects_after_accepting_is_not_a_placed_spread(monkeypatch, tmp_path):
    sent = _place_with_fills(monkeypatch, tmp_path, [True, False, True])
    with pytest.raises(svc.DeltaSpreadError, match="rejected.*closed again"):
        svc.place_pair("k", "NIFTY", "CE", 2)
    assert sent == [("BUY", "C26300", 130), ("SELL", "C26000", 130), ("SELL", "C26300", 130)]


def test_a_hedge_that_did_not_close_again_is_said_to_be_held(monkeypatch, tmp_path):
    _place_with_fills(monkeypatch, tmp_path, [True, False, None])
    with pytest.raises(svc.DeltaSpreadError, match="hedge is not closed"):
        svc.place_pair("k", "NIFTY", "CE", 2)


def test_the_hedge_is_kept_while_the_short_may_still_fill(monkeypatch, tmp_path):
    sent = _place_with_fills(monkeypatch, tmp_path, [True, None])
    with pytest.raises(svc.DeltaSpreadError, match="hedge is still held"):
        svc.place_pair("k", "NIFTY", "CE", 2)
    assert sent == [("BUY", "C26300", 130), ("SELL", "C26000", 130)]


@pytest.mark.parametrize(
    ("status", "filled"), [("complete", True), ("rejected", False), ("cancelled", None)]
)
def test_only_a_rejected_order_is_sure_to_have_traded_nothing(monkeypatch, status, filled):
    monkeypatch.setattr(
        "services.orderstatus_service.get_order_status",
        lambda data, api_key: (True, {"data": {"order_status": status}}, 200),
    )
    assert svc._filled("k", "1") is filled


@pytest.mark.parametrize(
    ("answer", "accepted"),
    [
        ((True, {"orderid": "1"}, 200), True),
        ((False, {"message": "Not enough margin"}, 400), False),
        ((False, {"message": "The connection to the broker dropped"}, 502), None),
    ],
)
def test_an_order_without_a_clear_answer_is_not_a_refused_order(monkeypatch, answer, accepted):
    # First, or the order service imports itself half loaded (see test_strategy_module_order_dispatch).
    import restx_api  # noqa: F401

    monkeypatch.setattr("services.place_order_service.place_order", lambda *a, **k: answer)
    assert svc._order("k", "C26000", "NFO", "SELL", 65) == (accepted, answer[1])


def test_the_hedge_is_kept_when_the_answer_to_the_short_is_lost(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    sent = []

    def fake_order(api_key, symbol, ex, action, qty):
        sent.append((action, symbol, qty))
        return (True, {"orderid": "1"}) if action == "BUY" else (None, {"message": "dropped"})

    monkeypatch.setattr(svc, "_order", fake_order)
    monkeypatch.setattr(svc, "_filled", lambda k, order_id: True if order_id else None)
    with pytest.raises(svc.DeltaSpreadError, match="hedge is still held"):
        svc.place_pair("k", "NIFTY", "CE", 2)
    assert sent == [("BUY", "C26300", 130), ("SELL", "C26000", 130)]


def test_double_place_refused(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    monkeypatch.setattr(svc, "_order", lambda *a: (True, {"orderid": "1"}))
    monkeypatch.setattr(svc, "_filled", lambda *a: True)
    svc.place_pair("k", "NIFTY", "PE", 1)
    with pytest.raises(svc.DeltaSpreadError, match="just placed"):
        svc.place_pair("k", "NIFTY", "PE", 1)


def test_freeze_limit_refused(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    monkeypatch.setattr(svc, "_freeze_limit", lambda *a: 100)
    with pytest.raises(svc.DeltaSpreadError, match="freeze"):
        svc.place_pair("k", "NIFTY", "CE", 2)


def test_expiry_formats():
    from datetime import date

    assert svc._parse_expiry("08-DEC-26") == date(2026, 12, 8)
    assert svc._parse_expiry("08-DEC-2026") == date(2026, 12, 8)
    assert svc._parse_expiry("junk") is None


# ── exit and flip ───────────────────────────────────────────────────────────

BOOK = [
    {
        "symbol": "NIFTY08DEC2625450PE",
        "exchange": "NFO",
        "quantity": 130,
        "average_price": 40.9,
        "ltp": 40.85,
        "product": "NRML",
    },
    {
        "symbol": "NIFTY08DEC2625800PE",
        "exchange": "NFO",
        "quantity": -130,
        "average_price": 161.05,
        "ltp": 160.2,
        "product": "NRML",
    },
    {
        "symbol": "NIFTY08DEC2626050CE",
        "exchange": "NFO",
        "quantity": 65,
        "average_price": 35.25,
        "ltp": 34.6,
        "product": "NRML",
    },
    {
        "symbol": "NIFTY08DEC2625700CE",
        "exchange": "NFO",
        "quantity": -65,
        "average_price": 166.3,
        "ltp": 167.0,
        "product": "NRML",
    },
    {
        "symbol": "BANKNIFTY30DEC2650000CE",
        "exchange": "NFO",
        "quantity": -30,
        "average_price": 1,
        "ltp": 1,
    },
    {"symbol": "RELIANCE", "exchange": "NSE", "quantity": 10, "average_price": 1, "ltp": 1},
]


def test_pairs_found_from_the_position_book():
    sp = {s["side"]: s for s in svc.pair_positions(BOOK, "NIFTY")}
    assert set(sp) == {"CE", "PE"}
    assert (sp["PE"]["short"]["strike"], sp["PE"]["hedge"]["strike"], sp["PE"]["qty"]) == (
        25800,
        25450,
        130,
    )
    assert sp["PE"]["entry_credit"] == round(161.05 - 40.9, 2)
    assert sp["CE"]["pnl"] == round(((166.3 - 35.25) - (167.0 - 34.6)) * 65, 2)


def test_a_naked_short_is_not_a_spread():
    assert svc.pair_positions(BOOK, "BANKNIFTY") == []


def _book(monkeypatch, rows=BOOK):
    monkeypatch.setattr(svc, "_positions", lambda k: [dict(r) for r in rows])
    monkeypatch.setattr(svc, "_freeze_limit", lambda *a: 1800)


def test_exit_buys_back_short_before_selling_hedge(monkeypatch):
    _book(monkeypatch)
    sent = []
    monkeypatch.setattr(
        svc,
        "_order",
        lambda k, sym, ex, act, q, prod=None: (
            sent.append((act, sym, q)) or (True, {"orderid": "1"})
        ),
    )
    monkeypatch.setattr(svc, "_filled", lambda *a: True)
    assert svc.exit_side("k", "NIFTY", "PE")["closed_qty"] == 130
    assert sent == [("BUY", "NIFTY08DEC2625800PE", 130), ("SELL", "NIFTY08DEC2625450PE", 130)]


def test_exit_keeps_hedge_when_buy_back_unconfirmed(monkeypatch):
    _book(monkeypatch)
    sent = []
    monkeypatch.setattr(
        svc,
        "_order",
        lambda k, sym, ex, act, q, prod=None: sent.append(act) or (True, {"orderid": "1"}),
    )
    monkeypatch.setattr(svc, "_filled", lambda *a: None)
    with pytest.raises(svc.DeltaSpreadError, match="hedge was kept"):
        svc.exit_side("k", "NIFTY", "CE")
    assert sent == ["BUY"]


def test_a_hedge_sale_that_does_not_fill_is_not_a_closed_spread(monkeypatch, tmp_path):
    """Nor does a flip open the other side on top of it."""
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    _book(monkeypatch)
    sent = []
    monkeypatch.setattr(
        svc,
        "_order",
        lambda k, sym, ex, act, q, prod=None: sent.append(act) or (True, {"orderid": act}),
    )
    monkeypatch.setattr(svc, "_filled", lambda k, order_id: order_id == "BUY" or None)
    with pytest.raises(svc.DeltaSpreadError, match="hedge sale has not filled"):
        svc.flip_side("k", "NIFTY", "PE")
    assert sent == ["BUY", "SELL"]


def test_exit_splits_above_freeze(monkeypatch):
    _book(monkeypatch)
    monkeypatch.setattr(svc, "_freeze_limit", lambda *a: 100)
    sent = []
    monkeypatch.setattr(
        svc,
        "_order",
        lambda k, sym, ex, act, q, prod=None: sent.append((act, q)) or (True, {"orderid": "1"}),
    )
    monkeypatch.setattr(svc, "_filled", lambda *a: True)
    svc.exit_side("k", "NIFTY", "PE")
    assert sent == [("BUY", 100), ("SELL", 100), ("BUY", 30), ("SELL", 30)]


def test_flip_exits_then_enters_other_side(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    svc.pick("k", "NIFTY")
    _book(monkeypatch)
    sent = []
    monkeypatch.setattr(
        svc,
        "_order",
        lambda k, sym, ex, act, q, prod=None: (
            sent.append((act, sym, q)) or (True, {"orderid": "1"})
        ),
    )
    monkeypatch.setattr(svc, "_filled", lambda *a: True)
    out = svc.flip_side("k", "NIFTY", "PE")
    assert out["opened_side"] == "CE" and out["opened_qty"] == 130
    assert sent == [
        ("BUY", "NIFTY08DEC2625800PE", 130),
        ("SELL", "NIFTY08DEC2625450PE", 130),  # exit, short first
        ("BUY", "C26300", 130),
        ("SELL", "C26000", 130),  # entry, hedge first
    ]


def test_flip_closes_nothing_when_other_side_not_ready(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "_picks", {})
    _book(monkeypatch)
    sent = []
    monkeypatch.setattr(svc, "_order", lambda *a, **k: sent.append(a) or (True, {"orderid": "1"}))
    with pytest.raises(svc.DeltaSpreadError, match="nothing was closed"):
        svc.flip_side("k", "NIFTY", "PE")
    assert sent == []


def _settings_on_disk(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/openalgo.db")
    monkeypatch.setattr(svc, "_loaded_from_disk", True)
    monkeypatch.setattr(svc, "_picks", {})
    monkeypatch.setattr(
        svc, "_settings", {"repick_at_920": True, "short_delta": 0.55, "hedge_delta": 0.20}
    )


def test_trader_delta_targets_move_both_strikes(monkeypatch, tmp_path):
    _settings_on_disk(monkeypatch, tmp_path)
    assert build_pair(CHAIN, "CE")["short"]["strike"] == 26000
    svc.set_delta_targets(0.60, 0.45)
    moved = build_pair(CHAIN, "CE")
    assert moved["status"] == "ready"
    assert (moved["short"]["strike"], moved["hedge"]["strike"]) == (25900, 26100)


def test_delta_targets_survive_a_restart(monkeypatch, tmp_path):
    _settings_on_disk(monkeypatch, tmp_path)
    svc.set_delta_targets(0.60, 0.25)
    monkeypatch.setattr(svc, "_loaded_from_disk", False)
    monkeypatch.setattr(
        svc, "_settings", {"repick_at_920": True, "short_delta": 0.55, "hedge_delta": 0.2}
    )
    t = svc.delta_targets()
    assert (t["short"], t["hedge"]) == (0.60, 0.25)
    assert t["short_band"] == (0.55, 0.65)


@pytest.mark.parametrize(
    ("short", "hedge"),
    [(0.9, 0.2), (0.2, 0.1), (0.55, 0.5), (0.55, 0.50), (0.5, 0.45), ("x", 0.2), (0.55, None)],
)
def test_bad_delta_targets_refused_and_old_kept(short, hedge, monkeypatch, tmp_path):
    _settings_on_disk(monkeypatch, tmp_path)
    with pytest.raises(svc.DeltaSpreadError):
        svc.set_delta_targets(short, hedge)
    t = svc.delta_targets()
    assert (t["short"], t["hedge"]) == (0.55, 0.20)


def test_a_long_held_under_another_product_is_not_the_hedge():
    """The exit would sell it with the short's product: a new short, and the long still held."""
    other = [{**r, "product": "MIS"} if int(r["quantity"]) > 0 else r for r in BOOK]
    assert svc.pair_positions(BOOK, "NIFTY")
    assert svc.pair_positions(other, "NIFTY") == []


@pytest.mark.parametrize(
    ("qty", "lot", "freeze", "refused"),
    [
        (65, 65, 1800, False),
        (100, 65, 1800, True),
        (1885, 65, 1800, True),
        (51 * 65, 65, None, True),
    ],
)
def test_a_flip_that_could_not_open_closes_nothing(qty, lot, freeze, refused):
    if not refused:
        svc._refuse_unopenable(qty, lot, freeze)
        return
    with pytest.raises(svc.DeltaSpreadError, match="Nothing was closed"):
        svc._refuse_unopenable(qty, lot, freeze)
