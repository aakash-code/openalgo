"""GET /vegaanalysis/api/stockmojo/calendar: StockMojo's expiries and trading days for the page."""

from datetime import date

import pytest
from flask import Flask

import utils.session
from blueprints import vegaanalysis as route
from services import stockmojo_service as sm


@pytest.fixture
def seen():
    return {}


@pytest.fixture
def client(monkeypatch, seen):
    monkeypatch.setattr(utils.session, "is_session_valid", lambda: True)

    def calendar(underlying, day, today):
        seen["args"] = (underlying, day)
        answer = seen.get("answer")
        if isinstance(answer, Exception):
            raise answer
        return {"underlying": underlying.upper(), "expiries": ["2026-12-29"]}

    monkeypatch.setenv("VEGA_SOURCE", "stockmojo_first")
    monkeypatch.setattr(sm, "calendar", calendar)
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(route.vegaanalysis_bp)
    return app.test_client()


def test_live_calendar_is_returned(client, seen):
    reply = client.get("/vegaanalysis/api/stockmojo/calendar?underlying=PNB")
    assert reply.status_code == 200
    assert reply.get_json() == {
        "status": "success",
        "data": {"underlying": "PNB", "expiries": ["2026-12-29"]},
    }
    assert seen["args"] == ("PNB", None)


def test_a_day_is_passed_as_a_date(client, seen):
    client.get("/vegaanalysis/api/stockmojo/calendar?underlying=NIFTY&date=2026-12-15")
    assert seen["args"] == ("NIFTY", date(2026, 12, 15))


def test_missing_underlying_is_refused(client, seen):
    reply = client.get("/vegaanalysis/api/stockmojo/calendar")
    assert reply.status_code == 400
    assert reply.get_json()["message"] == "Choose an underlying."
    assert "args" not in seen


def test_bad_date_is_refused(client, seen):
    reply = client.get("/vegaanalysis/api/stockmojo/calendar?underlying=PNB&date=15-12-2026")
    assert reply.status_code == 400
    assert reply.get_json()["message"] == "Choose a valid date."


def test_stockmojo_unavailable_says_why(client, seen):
    seen["answer"] = sm.StockMojoUnavailable("StockMojo has no vega data for X.")
    reply = client.get("/vegaanalysis/api/stockmojo/calendar?underlying=X")
    assert reply.status_code == 503
    assert reply.get_json() == {"status": "error", "message": "StockMojo has no vega data for X."}
