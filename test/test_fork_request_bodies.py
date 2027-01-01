"""The fork's own pages refuse a request that is not what they ask for, and say so.

A body that is JSON but not an object used to answer a server error, and the
text "false" used to switch a setting on.
"""

from datetime import datetime

import pytest
import pytz
from flask import Flask

import blueprints.vegaanalysis as vega_page
import restx_api.delta_spreads as delta_spreads
import services.delta_spread_service as delta_spread_service
from blueprints.tradefinder_proxy import tradefinder_proxy_bp
from blueprints.writer_flow import writer_flow_bp


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(vega_page, "get_auth_token", lambda user: "token")
    monkeypatch.setattr(vega_page, "get_api_key_for_tradingview", lambda user: "key")
    monkeypatch.setattr(delta_spreads, "verify_api_key", lambda key: "trader")
    monkeypatch.setattr(delta_spreads.limiter, "enabled", False, raising=False)
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="fork-request-bodies")
    for blueprint in (writer_flow_bp, tradefinder_proxy_bp, vega_page.vegaanalysis_bp):
        app.register_blueprint(blueprint)

    @app.post("/deltaspreads")
    def spreads():
        delta_spreads._is_place()
        return delta_spreads.DeltaSpreads().post()

    c = app.test_client()
    with c.session_transaction() as s:
        s.update(logged_in=True, user="trader", broker="upstox")
        s["login_time"] = datetime.now(pytz.timezone("Asia/Kolkata")).isoformat()
    return c


@pytest.mark.parametrize("body", [["a list"], "text", 7, True])
@pytest.mark.parametrize(
    "path",
    [
        "/writerflow/api/read/settings",
        "/trading/tradefinder/settings",
        "/vegaanalysis/api/data",
        "/deltaspreads",
    ],
)
def test_a_body_that_is_not_an_object_is_refused_with_a_reason(client, path, body):
    answer = client.post(path, json=body)
    assert answer.status_code == 400
    assert answer.get_json()["message"]


@pytest.mark.parametrize("value", ["false", "true", 0, 1, None])
def test_the_morning_repick_takes_only_true_or_false(client, monkeypatch, value):
    saved: list[bool] = []
    monkeypatch.setattr(delta_spread_service, "set_repick_at_920", saved.append)
    body = {"apikey": "key", "action": "settings", "repick_at_920": value}
    assert client.post("/deltaspreads", json=body).status_code == 400
    assert saved == []
