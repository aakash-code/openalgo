"""Smart OI read from StockMojo, with OpenAlgo's own record behind it: the requests sent
as StockMojo's page sends them, the answers read, the fallback and the route's
validation. No network: StockMojo is a fake, and the record is a stub."""

import json
from datetime import date, datetime

import httpx
import pytest
import pytz
from flask import Flask

from blueprints import smartoi as route
from services import stockmojo_premium_decay as pd
from services import stockmojo_service as sm
from services import stockmojo_smart_oi as so

TODAY = date(2026, 12, 21)
IST = pytz.timezone("Asia/Kolkata")

SYMBOLS = {
    "g": [[1, "NIFTY 50", "NIFTY", True], [181, "PUNJAB NATIONAL BANK", "PNB", False]],
    "k": {"1": {"221": "2026-12-22", "11": "2026-12-29"}, "181": {"48": "2026-12-29"}},
    "h": {"2026-12-18": {"1": [221, 11], "181": [48]}},
    "e": ["2026-12-17", "2026-12-18", "2026-12-21"],
}
# Calls 501, 503 ... and puts 502, 504 ... for strikes 25400 to 25600; futures on 11 only.
INSTRUMENTS = {
    "k": {"1": {"221": "2026-12-22", "11": "2026-12-29"}, "181": {"48": "2026-12-29"}},
    "q": {
        **{f"1:3:221:{501 + 2 * i}": 25400 + 50 * i for i in range(5)},
        **{f"1:4:221:{502 + 2 * i}": 25400 + 50 * i for i in range(5)},
        "1:2:11:77": 0,
        "181:2:48:88": 0,
    },
}


def past_chain():
    rows = [[1, 1, 0, 25500.0, 0, 0, 0], [2, 1, 0, 25510.0, 0, 11, 0]]
    for i, strike in enumerate(range(25400, 25650, 50)):
        rows.append([3, 1, 0, (130, 95, 60, 40, 20)[i], strike, 221, 0])
        rows.append([4, 1, 0, (10, 25, 50, 80, 120)[i], strike, 221, 0])
    return rows


def oi_answer(live=True, span=(0, 0)):
    first = "2026-12-18 15:45:00" if live else "2026-12-18 09:15:00"
    return {
        "c": [
            [221, 11, 0],
            [first, "2026-12-21 15:45:00", "2026-12-21 15:45:00"],
            [25500, 1, 3],
            list(span),
        ],
        "t": [first, "2026-12-21 09:15:00", "2026-12-21 09:16:00"],
        "co": [100, 130, "bad"],
        "po": [200, 190, 210],
        "cv": [0, 5, 7],
        "pv": [0, 6],
    }


def spot_answer():
    return {"t": ["2026-12-21 09:15:00"], "o": [25500], "h": [25520], "l": [25490], "c": [25510]}


class FakeStockMojo:
    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.span = (0, 0)

    def get(self, url, **kwargs):
        body = SYMBOLS if url.endswith("/symbols") else INSTRUMENTS
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    def post(self, url, **kwargs):
        path = url.split("stockmojo.in")[1]
        self.sent.append((path, kwargs["json"]))
        if path.endswith("/simulator/oc"):
            body = past_chain()
        elif path.endswith("/chart/intraday"):
            body = spot_answer()
        else:
            body = oi_answer(path.startswith("/live"), self.span)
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
    for cache in (
        sm._catalogue_cache,
        pd._chain_cache,
        pd._past_cache,
        so._live_cache,
        so._past_cache,
    ):
        cache.clear()
    fake = FakeStockMojo()
    monkeypatch.setattr(sm, "get_httpx_client", lambda: fake)
    return fake


# The catalogue -------------------------------------------------------------------


def test_catalogue_reads_each_strike_s_call_and_put_and_the_futures():
    parsed = sm.parse_catalogue(SYMBOLS, INSTRUMENTS)
    assert parsed["legs"][(1, 221)][25450.0] == {3: 503, 4: 504}
    assert parsed["futures"] == {1: {11}, 181: {48}}


# Reading answers -------------------------------------------------------------------


def test_an_answer_is_read_to_the_length_of_its_times():
    got = so.parse_oi(oi_answer())
    assert got["co"] == [100.0, 130.0, 0.0]
    assert got["pv"] == [0.0, 6.0, 0.0]
    with pytest.raises(sm.StockMojoUnavailable):
        so.parse_oi({"t": []})


def test_a_live_answer_names_atm_its_range_and_whether_the_plan_cut_it_short():
    strikes = [25400.0, 25600.0]
    every = so.live_meta(oi_answer(span=(0, 0)), strikes)
    assert every == {
        "atm": 25500.0,
        "range": [25400.0, 25600.0],
        "data_time": "2026-12-21 15:45:00",
        "limited": False,
    }
    window = oi_answer(span=(25450, 25550))
    window["c"][1][2] = "2026-12-21 15:50:00"
    got = so.live_meta(window, strikes)
    assert got["range"] == [25450.0, 25550.0] and got["limited"] is True


def test_a_fixed_strike_sends_its_calls_and_puts_and_a_range_of_none_sends_one_strike():
    legs = sm.parse_catalogue(SYMBOLS, INSTRUMENTS)["legs"][(1, 221)]
    assert so.fixed_legs(legs, 25500.0, 1) == (
        [503, 504, 505, 506, 507, 508],
        [25450.0, 25500.0, 25550.0],
    )
    assert so.fixed_legs(legs, 25500.0, 0) == ([505, 506], [25500.0])
    assert so.fixed_legs(legs, 25400.0, 1) == ([501, 502, 503, 504], [25400.0, 25450.0])
    assert so.fixed_legs(legs, 12345.0, 1) == ([], [])


def test_the_monthly_expiry_is_the_first_on_or_after_with_a_future():
    assert so.monthly_expiry([221, 11, 12], {11, 12}, 221) == 11
    assert so.monthly_expiry([221, 11], {11}, 11) == 11
    assert so.monthly_expiry([221, 11], set(), 221) == 221
    assert so.monthly_expiry([11], {11}, 221) == 221


# The requests sent -------------------------------------------------------------------


def test_live_atm_range_sends_the_range_and_lets_stockmojo_pick_atm(stockmojo):
    data = so.from_stockmojo(so.SmartOiRequest("nifty", None, None, width=3), TODAY)
    assert stockmojo.sent == [
        ("/live/multi-strike/ce-pe-oi-diff", {"symbol": 1, "expiry": 221, "range": 3}),
        ("/live/chart/intraday", {"symbol": 1}),
    ]
    assert data["source"] == "stockmojo" and data["live"] is True
    assert data["atm"] == 25500.0 and data["range"] == [25400.0, 25600.0]
    assert data["expiry"] == "2026-12-22" and data["date"] == "2026-12-21"
    assert data["spot"]["close"] == [25510.0]


def test_live_fixed_strike_sends_option_ids_and_no_range(stockmojo):
    data = so.from_stockmojo(
        so.SmartOiRequest("NIFTY", None, None, width=1, centre_strike=25550), TODAY
    )
    assert stockmojo.sent[0] == (
        "/live/multi-strike/ce-pe-oi-diff",
        {"symbol": 1, "expiry": 221, "strikes": [505, 506, 507, 508, 509, 510]},
    )
    assert data["range"] == [25500.0, 25600.0]


def test_a_past_day_sends_strike_prices_once_each_and_the_monthly_expiry(stockmojo):
    data = so.from_stockmojo(so.SmartOiRequest("NIFTY", None, date(2026, 12, 18), width=1), TODAY)
    paths = [p for p, _ in stockmojo.sent]
    assert paths == ["/simulator/oc", "/multi-strike/ce-pe-oi-diff", "/chart/intraday"]
    assert stockmojo.sent[1][1] == {
        "date": "2026-12-18",
        "expiry": 221,
        "monthly_expiry": 11,
        "symbol": 1,
        "range": 0,
        "strikes": [25450, 25500, 25550],
    }
    assert stockmojo.sent[2][1] == {"symbol": 1, "dt": "2026-12-18"}
    assert data["atm"] == 25500 and data["range"] == [25450, 25550] and data["live"] is False


def test_a_past_day_with_every_strike_sends_none_and_names_the_whole_chain(stockmojo):
    data = so.from_stockmojo(so.SmartOiRequest("NIFTY", None, date(2026, 12, 18)), TODAY)
    assert stockmojo.sent[1][1]["strikes"] == []
    assert data["range"] == [25400.0, 25600.0]


# The fallback ------------------------------------------------------------------------


def epoch(hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    return int(IST.localize(datetime(2026, 12, 21, h, m)).timestamp())


def record_payload(anchor="official close"):
    return {
        "status": "success",
        "expiry": "22DEC26",
        "date": "2026-12-21",
        "from": "2026-12-18",
        "anchor": anchor,
        "strikes": [25450.0, 25500.0, 25550.0],
        "all_strikes": [25400.0, 25450.0, 25500.0, 25550.0, 25600.0],
        "atm": 25500.0,
        "epochs": [epoch("09:14"), epoch("09:15"), epoch("09:16")],
        "call_oi": [90, 120, 130],
        "put_oi": [210, 230, 250],
        "call_chg": [-10, 20, 30],
        "put_chg": [10, 30, 50],
        "call_vol": [0, 4, 5],
        "put_vol": [0, 6, 7],
    }


@pytest.fixture
def record(monkeypatch):
    import services.smart_oi_service as soi

    seen = {}

    def payload(view):
        seen["view"] = view
        return seen.get("answer", record_payload())

    monkeypatch.setattr(soi, "smart_oi_payload", payload)
    return seen


def test_the_record_s_answer_starts_from_the_previous_close_and_skips_the_pre_open(record):
    got = so.from_record(so.SmartOiRequest("nifty", None, None, width=2), None)
    assert got["time"] == ["2026-12-18 15:30:00", "2026-12-21 09:15:00", "2026-12-21 09:16:00"]
    # The close is the last minute's total less its change: 130 - 30 and 250 - 50.
    assert got["co"] == [100, 120, 130] and got["po"] == [200, 230, 250]
    assert got["cv"] == [0, 4, 5] and got["pv"] == [0, 6, 7]
    assert got["source"] == "openalgo" and got["expiry"] == "2026-12-22"
    assert got["range"] == [25450.0, 25550.0]
    # Live asks the record for its latest session, not for today's date.
    assert record["view"].strikes == 2 and record["view"].day is None
    assert got["atm"] == 25500.0
    # Every strike can be chosen as the centre, not only the ones counted now.
    assert got["strike_list"] == [25400.0, 25450.0, 25500.0, 25550.0, 25600.0]


def test_measured_from_the_open_the_record_s_answer_has_no_close_point(record):
    record["answer"] = record_payload(anchor="open")
    got = so.from_record(so.SmartOiRequest("NIFTY", None, None), None)
    assert got["time"] == ["2026-12-21 09:15:00", "2026-12-21 09:16:00"]


def test_the_record_refuses_an_expiry_it_does_not_hold(record):
    with pytest.raises(so.SmartOiUnavailable, match="22 Dec 2026"):
        so.from_record(so.SmartOiRequest("NIFTY", date(2026, 12, 29), None), None)


def test_by_default_stockmojo_is_never_asked(monkeypatch, record):
    monkeypatch.delenv("VEGA_SOURCE", raising=False)
    monkeypatch.setattr(so, "from_stockmojo", lambda *a: pytest.fail("asked StockMojo"))
    got = so.smart_oi(so.SmartOiRequest("NIFTY", None, None), TODAY, None)
    assert got["source"] == "openalgo"
    assert "fallback_reason" not in got


def test_stockmojo_refusing_falls_back_to_the_record_and_says_why(monkeypatch, record):
    monkeypatch.setenv("VEGA_SOURCE", "stockmojo_first")

    def refuse(req, today):
        raise sm.StockMojoUnavailable("StockMojo refused the saved login.")

    monkeypatch.setattr(so, "from_stockmojo", refuse)
    got = so.smart_oi(so.SmartOiRequest("NIFTY", None, None), TODAY, None)
    assert got["source"] == "openalgo"
    assert got["fallback_reason"] == "StockMojo refused the saved login."


def test_when_neither_answers_both_reasons_are_given(monkeypatch, record):
    monkeypatch.setenv("VEGA_SOURCE", "stockmojo_first")

    def refuse(req, today):
        raise sm.StockMojoUnavailable("StockMojo refused the saved login.")

    monkeypatch.setattr(so, "from_stockmojo", refuse)
    record["answer"] = {"status": "empty", "message": "Nothing recorded for PNB yet."}
    with pytest.raises(so.SmartOiUnavailable) as caught:
        so.smart_oi(so.SmartOiRequest("PNB", None, None), TODAY, None)
    assert str(caught.value) == "StockMojo refused the saved login. Nothing recorded for PNB yet."


def test_stockmojo_answering_is_never_replaced_by_the_record(monkeypatch, record):
    monkeypatch.setenv("VEGA_SOURCE", "stockmojo_first")
    monkeypatch.setattr(so, "from_stockmojo", lambda req, today: {"source": "stockmojo"})
    assert so.smart_oi(so.SmartOiRequest("NIFTY", None, None), TODAY, None) == {
        "source": "stockmojo"
    }
    assert "view" not in record


# The route ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ([], "underlying"),
        ({"underlying": ""}, "underlying"),
        ({"underlying": "NIFTY", "range": 21}, "strike range"),
        ({"underlying": "NIFTY", "range": -1}, "strike range"),
        ({"underlying": "NIFTY", "range": True}, "strike range"),
        ({"underlying": "NIFTY", "range": 2.0}, "strike range"),
        ({"underlying": "NIFTY", "date": "18-12-2026"}, "date"),
        ({"underlying": "NIFTY", "expiry": 20261222}, "expiry"),
        ({"underlying": "NIFTY", "centre_strike": 0}, "strike"),
        ({"underlying": "NIFTY", "centre_strike": "25500"}, "strike"),
        ({"underlying": "NIFTY", "centre_strike": float("inf")}, "strike"),
    ],
)
def test_route_refuses_a_field_the_page_never_sends(body, message):
    with pytest.raises(route.BadRequest, match=message):
        route.parse_request(body)


def test_route_reads_a_full_request():
    got = route.parse_request(
        {
            "underlying": " pnb ",
            "date": "2026-12-18",
            "expiry": "2026-12-29",
            "range": 20,
            "centre_strike": 141,
        }
    )
    assert got == so.SmartOiRequest("PNB", date(2026, 12, 29), date(2026, 12, 18), 20, 141.0)
    assert route.parse_request({"underlying": "NIFTY"}).width == 0


def test_route_answers_unavailable_with_both_reasons(monkeypatch):
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "test"
    app.register_blueprint(route.smartoi_bp)

    def refuse(req, today, api_key):
        raise so.SmartOiUnavailable(
            "StockMojo refused the saved login. Nothing recorded for PNB yet."
        )

    monkeypatch.setattr(so, "smart_oi", refuse)
    view = route.smart_oi_data.__wrapped__  # past the session check
    with app.test_request_context("/smartoi/api/data", method="POST", json={"underlying": "PNB"}):
        reply, status = view()
    assert status == 503
    assert reply.get_json()["message"] == (
        "StockMojo refused the saved login. Nothing recorded for PNB yet."
    )
