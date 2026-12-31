"""Premium Decay read from StockMojo: the strikes chosen as StockMojo's page chooses them,
the requests sent, and the route's validation. No network: StockMojo is a fake."""

import json
from datetime import date

import httpx
import pytest
from flask import Flask

from blueprints import premiumdecay as route
from services import stockmojo_premium_decay as pd
from services import stockmojo_service as sm

TODAY = date(2026, 12, 21)

SYMBOLS = {
    "g": [
        [1, "NIFTY 50", "NIFTY", True],
        [181, "PUNJAB NATIONAL BANK", "PNB", False],
        [999, "X", "NOOPTIONS", False],
    ],
    "k": {"1": {"221": "2026-12-22"}, "181": {"48": "2026-12-29"}},
    "h": {"2026-12-18": {"1": [221], "181": [48]}},
    "e": ["2026-12-17", "2026-12-18", "2026-12-21"],
    "x": {"2026-11-08": ["2026-11-08 14:20:00", "2026-11-08 15:39:00"]},
}
# Option ids 501-510: strikes 25400-25600 for NIFTY expiry 221, calls odd and puts even.
INSTRUMENTS = {
    "k": {"1": {"221": "2026-12-22"}, "181": {"48": "2026-12-29"}},
    "q": {
        **{f"1:3:221:{501 + 2 * i}": 25400 + 50 * i for i in range(5)},
        **{f"1:4:221:{502 + 2 * i}": 25400 + 50 * i for i in range(5)},
        "1:2:221:77": 0,
        "bad-key": 1,
    },
}


def live_chain(future=25510.0, calls=(130, 95, 60, 40, 20), puts=(10, 25, 50, 80, 120)):
    """A live chain: a header row, the spot, the futures and calls and puts by option id."""
    rows = [[221, "2026-12-21 15:45:00", "2026-12-21 15:45:00", "2026-12-18 15:45:00"]]
    rows.append([1, 1, 0, 25500.0, 0, 0, 0, 0])
    rows.append([2, 1, 0, future, 0, 221, 0, 0])
    for i in range(5):
        rows.append([3, 1, 0, calls[i], 501 + 2 * i, 221, 0, 0])
        rows.append([4, 1, 0, puts[i], 502 + 2 * i, 221, 0, 0])
    return rows


def past_chain(future=25510.0, spot=25500.0):
    """A past chain: no header, strikes in place of option ids."""
    rows = [[1, 1, 0, spot, 0, 0, 0], [2, 1, 0, future, 0, 11, 0]]
    for i, strike in enumerate(range(25400, 25650, 50)):
        rows.append([3, 1, 0, (130, 95, 60, 40, 20)[i], strike, 221, 0])
        rows.append([4, 1, 0, (10, 25, 50, 80, 120)[i], strike, 221, 0])
    return rows


def decay_answer(day="2026-12-21"):
    return {
        "c": [221, [[3, 4], [1, 2]], f"{day} 15:45:00", f"{day} 15:45:00"],
        "t": [f"{day} 09:15:00", f"{day} 09:16:00", f"{day} 09:17:00"],
        "d": ["874.9", "820.55", "bad"],
        "p": ["554.9", "671.75", "620.25"],
        "s": [25646.5, 0, 25635.85],
        "do": {day: ["1539.35", "344.15"]},
        "minc": {day: ["874.9", "554.9"]},
    }


# Choosing the strikes ------------------------------------------------------------


TOKENS = sm.parse_catalogue(SYMBOLS, INSTRUMENTS)["tokens"][(1, 221)]


def test_live_strikes_centre_on_the_same_expiry_future_and_are_sent_by_id():
    pick = pd.pick_strikes(live_chain(future=25510), 1, 221, TOKENS, True, pd.StrikeChoice(1))
    assert pick.centre == 25510
    assert pick.atm == 25500
    assert (pick.low, pick.high) == (25450, 25550)
    assert pick.sent == (503, 504, 505, 506, 507, 508)
    assert pick.kinds == (3, 4, 3, 4, 3, 4)
    assert pick.strike_list == (25400, 25450, 25500, 25550, 25600)


def test_without_its_own_future_the_centre_is_the_synthetic_future():
    rows = [r for r in live_chain() if r[0] != 2]
    pick = pd.pick_strikes(rows, 1, 221, TOKENS, True, pd.StrikeChoice(1))
    # The closest call-put pairs are at 25500 (60-50), 25550 (40-80) and 25450 (95-25):
    # strike + call - put gives 25510, 25510 and 25520, whose median is 25510.
    assert pick.centre == 25510
    assert pick.atm == 25500


def test_a_synthetic_future_far_from_the_nearest_future_is_not_trusted():
    rows = [r for r in live_chain() if r[0] != 2]
    rows.append([2, 1, 0, 30000.0, 0, 222, 0, 0])  # the next expiry's future, far away
    pick = pd.pick_strikes(rows, 1, 221, TOKENS, True, pd.StrikeChoice(1))
    assert pick.centre == 30000.0
    assert pick.atm == 25600


def test_a_centre_halfway_takes_the_lower_strike():
    assert pd.atm_index([25400, 25450, 25500], 25475) == 1
    assert pd.atm_index([25400, 25450, 25500], 25476) == 2
    assert pd.atm_index([25400, 25450, 25500], 1) == 0
    assert pd.atm_index([25400, 25450, 25500], 99999) == 2
    assert pd.atm_index([25400, 25450, 25500], 0) == 1


def test_all_sends_no_strikes_and_fixed_strike_moves_the_window():
    all_strikes = pd.pick_strikes(live_chain(), 1, 221, TOKENS, True, pd.StrikeChoice(0))
    assert all_strikes.sent == () and all_strikes.kinds == ()
    assert (all_strikes.low, all_strikes.high) == (25400, 25600)
    fixed = pd.pick_strikes(live_chain(), 1, 221, TOKENS, True, pd.StrikeChoice(1, 25600))
    assert fixed.atm == 25600
    assert fixed.sent == (507, 508, 509, 510)
    unknown = pd.pick_strikes(live_chain(), 1, 221, TOKENS, True, pd.StrikeChoice(1, 12345))
    assert unknown.atm == 25500


def test_past_strikes_are_sent_by_price_and_the_spot_counts_only_for_an_index():
    rows = [r for r in past_chain() if r[0] != 2]
    rows = [r if r[0] != 3 and r[0] != 4 else [*r[:3], 0, *r[4:]] for r in rows]  # no prices
    index = pd.pick_strikes(rows, 1, 221, None, True, pd.StrikeChoice(1))
    stock = pd.pick_strikes(rows, 1, 221, None, False, pd.StrikeChoice(1))
    assert index.centre == 25500.0 and index.atm == 25500
    assert stock.centre == 0.0 and stock.atm == 25500  # the middle strike
    # The past future belongs to another expiry, so the synthetic future (25510) decides.
    priced = pd.pick_strikes(past_chain(future=25560), 1, 221, None, True, pd.StrikeChoice(1))
    assert priced.centre == 25510
    assert priced.sent == (25450, 25450, 25500, 25500, 25550, 25550)


def test_session_end_follows_the_closing_time_and_special_sessions():
    sessions = {"2026-11-08": ("2026-11-08 14:20:00", "2026-11-08 15:39:00")}
    assert pd.session_end("2026-12-21", sessions) == "2026-12-21 15:44:00"
    assert pd.session_end("2026-12-07", sessions) == "2026-12-07 15:44:00"
    assert pd.session_end("2026-12-04", sessions) == "2026-12-04 15:39:00"
    assert pd.session_end("2026-08-03", sessions) == "2026-08-03 15:39:00"
    assert pd.session_end("2026-07-31", sessions) == "2026-07-31 15:29:00"
    assert pd.session_end("2026-11-08", sessions) == "2026-11-08 15:39:00"


def test_catalogue_reads_option_tokens_and_special_sessions():
    parsed = sm.parse_catalogue(SYMBOLS, INSTRUMENTS)
    assert parsed["tokens"][(1, 221)][501] == 25400
    assert parsed["tokens"][(1, 221)][510] == 25600
    assert 77 not in parsed["tokens"][(1, 221)]  # a future, not an option
    assert parsed["sessions"] == {"2026-11-08": ("2026-11-08 14:20:00", "2026-11-08 15:39:00")}
    assert parsed["indices"] == {1}


def test_answer_numbers_are_read_and_an_empty_answer_is_refused():
    parsed = pd.parse_decay(decay_answer())
    assert parsed["call"] == [874.9, 820.55, None]
    assert parsed["future"] == [25646.5, 0.0, 25635.85]
    assert parsed["day_open"] == {"2026-12-21": [1539.35, 344.15]}
    assert parsed["first_close"] == {"2026-12-21": [874.9, 554.9]}
    assert parsed["data_time"] == "2026-12-21 15:45:00"
    with pytest.raises(sm.StockMojoUnavailable, match="no premium data"):
        pd.parse_decay({"t": []})


# Requests to StockMojo ---------------------------------------------------------------


class FakeStockMojo:
    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.chain = live_chain()
        self.past = past_chain()

    def get(self, url, **kwargs):
        body = SYMBOLS if url.endswith("/symbols") else INSTRUMENTS
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    def post(self, url, **kwargs):
        path = url.split("stockmojo.in")[1]
        self.sent.append((path, kwargs["json"]))
        if path.endswith("/simulator/oc"):
            body = self.chain if path.startswith("/live") else self.past
        else:
            body = decay_answer(kwargs["json"]["dt"] or "2026-12-21")
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))


@pytest.fixture
def stockmojo(tmp_path, monkeypatch):
    auth = tmp_path / "stockmojo_auth.json"
    auth.write_text(json.dumps({"access_token": "acc", "session_token": "sess"}))
    monkeypatch.setenv("STOCKMOJO_AUTH_FILE", str(auth))
    monkeypatch.setattr(sm, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(
        sm, "_state", {"next_request_at": 0.0, "refused_until": 0.0, "refused_login_at": 0.0}
    )
    for cache in (sm._catalogue_cache, pd._chain_cache, pd._live_cache, pd._past_cache):
        cache.clear()
    fake = FakeStockMojo()
    monkeypatch.setattr(sm, "get_httpx_client", lambda: fake)
    return fake


def test_live_request_sends_the_chosen_option_ids(stockmojo):
    data = pd.fetch_premium_decay(pd.DecayRequest("nifty", None, None, width=1), TODAY)
    paths = [p for p, _ in stockmojo.sent]
    assert paths == ["/live/simulator/oc", "/live/multi-strike/premium-decay"]
    assert stockmojo.sent[0][1] == {"symbol": 1, "expiry": 221, "ts": None}
    assert stockmojo.sent[1][1] == {
        "symbol": 1,
        "dt": None,
        "expiry": 221,
        "strikes": [503, 504, 505, 506, 507, 508],
        "instruments": [3, 4, 3, 4, 3, 4],
    }
    assert data["atm"] == 25500 and data["range"] == [25450, 25550]
    assert data["spot"] == 25500.0 and data["expiry"] == "2026-12-22"
    assert data["live"] is True and data["data_time"] == "2026-12-21 15:45:00"


def test_a_stock_shows_no_spot_as_on_stockmojos_page(stockmojo):
    # StockMojo's chain carries a stale spot for a stock; its page leaves it out.
    stockmojo.chain = [*live_chain(), [1, 181, 0, 110.88, 0, 0, 0, 0]]
    data = pd.fetch_premium_decay(pd.DecayRequest("PNB", None, None), TODAY)
    assert data["spot"] is None


def test_a_live_refresh_keeps_the_strikes_it_opened_with(stockmojo):
    keep = ((503.0, 504.0), (3, 4))
    stockmojo.chain = live_chain(future=25600)  # ATM has moved since the page opened
    data = pd.fetch_premium_decay(pd.DecayRequest("NIFTY", None, None, width=1, keep=keep), TODAY)
    assert stockmojo.sent[-1][1]["strikes"] == [503, 504]
    assert stockmojo.sent[-1][1]["instruments"] == [3, 4]
    # The range named is that of the strikes drawn (25450), not today's window (25550-25600).
    assert data["range"] == [25450, 25450]
    assert data["atm"] == 25450
    moved = pd.fetch_premium_decay(pd.DecayRequest("NIFTY", None, None, width=1), TODAY)
    assert moved["range"] == [25550, 25600] and moved["atm"] == 25600


def test_a_past_day_asks_at_the_session_end_by_strike_price_with_the_timeframe(stockmojo):
    req = pd.DecayRequest("NIFTY", None, date(2026, 12, 18), timeframe=5, width=1)
    data = pd.fetch_premium_decay(req, TODAY)
    assert stockmojo.sent[0] == (
        "/simulator/oc",
        {"symbol": 1, "expiry": 221, "ts": "2026-12-18 15:44:00"},
    )
    assert stockmojo.sent[1] == (
        "/multi-strike/premium-decay",
        {
            "symbol": 1,
            "dt": "2026-12-18",
            "expiry": 221,
            "strikes": [25450, 25450, 25500, 25500, 25550, 25550],
            "instruments": [3, 4, 3, 4, 3, 4],
            "timeframe": 5,
        },
    )
    assert data["live"] is False and data["date"] == "2026-12-18"


def test_a_name_without_options_and_an_unlisted_expiry_send_nothing(stockmojo):
    with pytest.raises(sm.StockMojoUnavailable, match="does not list CRUDE"):
        pd.fetch_premium_decay(pd.DecayRequest("CRUDE", None, None), TODAY)
    with pytest.raises(sm.StockMojoUnavailable, match="expiry"):
        pd.fetch_premium_decay(pd.DecayRequest("NIFTY", date(2027, 1, 1), None), TODAY)
    assert stockmojo.sent == []
    assert pd.symbols() == ["NIFTY", "PNB"]


# The route's validation ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ([], "underlying"),
        ({"underlying": ""}, "underlying"),
        ({"underlying": "NIFTY", "timeframe": True}, "timeframe"),
        ({"underlying": "NIFTY", "timeframe": 3}, "timeframe"),
        ({"underlying": "NIFTY", "timeframe": "5"}, "timeframe"),
        ({"underlying": "NIFTY", "range": 21}, "strike range"),
        ({"underlying": "NIFTY", "range": -1}, "strike range"),
        ({"underlying": "NIFTY", "range": 2.0}, "strike range"),
        ({"underlying": "NIFTY", "date": "18-12-2026"}, "date"),
        ({"underlying": "NIFTY", "expiry": 20261222}, "expiry"),
        ({"underlying": "NIFTY", "centre_strike": -5}, "strike"),
        ({"underlying": "NIFTY", "centre_strike": "25500"}, "strike"),
        ({"underlying": "NIFTY", "keep": {"strikes": [1, 2], "instruments": [3]}}, "Reload"),
        ({"underlying": "NIFTY", "keep": {"strikes": [1], "instruments": [5]}}, "strike"),
        ({"underlying": "NIFTY", "keep": {"strikes": [], "instruments": []}}, "Reload"),
    ],
)
def test_route_refuses_a_field_the_page_never_sends(body, message):
    with pytest.raises(route.BadRequest, match=message):
        route.parse_request(body)


def test_route_reads_a_full_request_and_drops_keep_for_a_past_day():
    live = route.parse_request(
        {
            "underlying": " nifty ",
            "timeframe": 15,
            "range": 0,
            "centre_strike": 25500,
            "keep": {"strikes": [503, 504], "instruments": [3, 4]},
        }
    )
    assert live == pd.DecayRequest("NIFTY", None, None, 15, 0, 25500.0, ((503.0, 504.0), (3, 4)))
    past = route.parse_request(
        {"underlying": "PNB", "date": "2026-12-18", "keep": {"strikes": [1], "instruments": [3]}}
    )
    assert past.day == date(2026, 12, 18) and past.keep is None
    assert (past.timeframe, past.width) == (1, 3)


def test_route_answers_unavailable_with_the_reason(monkeypatch):
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(route.premiumdecay_bp)
    monkeypatch.setattr("utils.session.is_session_valid", lambda: True, raising=False)

    def refuse(req, today):
        raise sm.StockMojoUnavailable("StockMojo refused the saved login.")

    monkeypatch.setenv("VEGA_SOURCE", "stockmojo_first")
    monkeypatch.setattr(pd, "fetch_premium_decay", refuse)
    view = route.premium_decay_data.__wrapped__  # past the session check
    with app.test_request_context(
        "/premiumdecay/api/data", method="POST", json={"underlying": "NIFTY"}
    ):
        reply, status = view()
    assert status == 503
    assert reply.get_json() == {"status": "error", "message": "StockMojo refused the saved login."}
