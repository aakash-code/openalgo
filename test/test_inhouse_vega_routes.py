"""With VEGA_SOURCE=own (the default) the vega and premium pages never ask StockMojo."""

import pytest
from flask import Flask

import utils.session
from blueprints import premiumdecay, vegaanalysis
from services import fno_calendar, premium_decay_service
from services import stockmojo_service as sm

CALENDARS = ("/vegaanalysis/api/stockmojo/calendar", "/premiumdecay/api/calendar")


@pytest.fixture
def client(monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("asked StockMojo")

    monkeypatch.delenv("VEGA_SOURCE", raising=False)
    monkeypatch.setattr(utils.session, "is_session_valid", lambda: True)
    for name in ("calendar", "catalogue", "post"):
        monkeypatch.setattr(sm, name, refuse)
    monkeypatch.setattr(premiumdecay, "get_api_key_for_tradingview", lambda user: f"key-{user}")
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(vegaanalysis.vegaanalysis_bp)
    app.register_blueprint(premiumdecay.premiumdecay_bp)
    found = app.test_client()
    with found.session_transaction() as session:
        session["user"] = "trader"
    return found


@pytest.mark.parametrize("url", CALENDARS)
def test_the_calendar_is_openalgos_own(client, monkeypatch, url):
    monkeypatch.setattr(fno_calendar, "calendar", lambda name, day, today: {"underlying": name})
    reply = client.get(f"{url}?underlying=PNB")
    assert (reply.status_code, reply.get_json()["data"]) == (200, {"underlying": "PNB"})


@pytest.mark.parametrize("url", CALENDARS)
def test_a_name_without_options_says_so(client, monkeypatch, url):
    def unlisted(*args):
        raise fno_calendar.NotListed("XYZ has no listed options.")

    monkeypatch.setattr(fno_calendar, "calendar", unlisted)
    reply = client.get(f"{url}?underlying=XYZ")
    assert (reply.status_code, reply.get_json()["message"]) == (404, "XYZ has no listed options.")


def test_the_symbol_list_is_openalgos_own_indices_first(client, monkeypatch):
    names = {"NFO": ["PNB", "NIFTY", "ABB"], "BFO": ["SENSEX", "SOMESTOCK"]}
    monkeypatch.setattr("database.symbol.get_distinct_underlyings", names.get)
    reply = client.get("/premiumdecay/api/symbols")
    assert reply.get_json()["data"] == ["NIFTY", "SENSEX", "ABB", "PNB"]


def test_premium_decay_is_worked_out_here(client, monkeypatch):
    seen = []

    def own(req, now, api_key):
        seen.append((req.underlying, api_key))
        return {"source": "own"}

    monkeypatch.setattr(premium_decay_service, "premium_decay", own)
    reply = client.post("/premiumdecay/api/data", json={"underlying": "PNB"})
    assert (reply.status_code, reply.get_json()["data"]) == (200, {"source": "own"})
    assert seen == [("PNB", "key-trader")]


def test_premium_decay_without_an_api_key_says_what_to_do(client, monkeypatch):
    monkeypatch.setattr(premiumdecay, "get_api_key_for_tradingview", lambda user: None)
    reply = client.post("/premiumdecay/api/data", json={"underlying": "PNB"})
    assert reply.status_code == 404
    assert "API Key page" in reply.get_json()["message"]
