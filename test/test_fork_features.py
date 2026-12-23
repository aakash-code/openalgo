"""The fork's own pages, databases and jobs all reach OpenAlgo through fork_features."""

import importlib
import re
from pathlib import Path

import pytest
from flask import Flask
from flask_wtf import CSRFProtect

import fork_features
from utils import fork_broker_history, plugin_loader

ROOT = Path(__file__).resolve().parent.parent
PAGES = {"vegaanalysis", "premiumdecay", "smartoi", "simulator", "writerflow", "screener"}


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test", TESTING=True)
    fork_features.register(app, CSRFProtect(app))
    return app


def test_every_page_answers_at_its_address(app):
    rules = {
        r.rule.lstrip("/") for r in app.url_map.iter_rules() if r.endpoint == "fork_pages.page"
    }
    assert rules == PAGES


def test_every_job_names_a_function_that_exists():
    assert len(fork_features.JOBS) == 10
    for _label, module, name in fork_features.JOBS:
        assert callable(getattr(importlib.import_module(module), name)), f"{module}.{name}"


def test_a_job_that_fails_does_not_stop_the_next(monkeypatch):
    started = []

    def fails():
        started.append("first")
        raise RuntimeError("broken")

    monkeypatch.setattr(fork_features, "start_tradefinder", fails)
    monkeypatch.setattr(fork_features, "start_recorder", lambda: started.append("second"))
    monkeypatch.setattr(fork_features, "JOBS", fork_features.JOBS[:2])
    fork_features.start_jobs()
    assert started == ["first", "second"]


def test_the_recorder_starts_only_when_switched_on(monkeypatch):
    started = []
    monkeypatch.setattr(
        "services.oi_flow_recorder_service.init_oi_flow_recorder", lambda: started.append(1)
    )
    monkeypatch.delenv("OI_FLOW_RECORDER_ENABLED", raising=False)
    fork_features.start_recorder()
    assert started == []
    monkeypatch.setenv("OI_FLOW_RECORDER_ENABLED", "true")
    fork_features.start_recorder()
    assert started == [1]


@pytest.mark.parametrize(
    "hook",
    ["wrap_proxy(app)", "wrap_socketio(app)", "register(app, csrf)", "databases()"]
    + ["start_jobs()", "caches_ready()"],
)
def test_app_calls_every_hook_once(hook):
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert len(re.findall(re.escape(f"fork_features.{hook}"), source)) == 1


def test_a_broker_not_named_offers_no_past_data(monkeypatch):
    monkeypatch.setattr(plugin_loader, "_broker_capabilities", {"upstox": {}, "groww": {}})
    offered = fork_broker_history.broker_history()
    assert [b["broker"] for b in offered] == ["groww", "upstox"]
    assert set(offered[0]["capabilities"].values()) == {"none"}
    assert set(offered[1]["capabilities"].values()) == {"full"}


def test_the_brokers_named_exist():
    named = [name for names in fork_broker_history._OFFERS.values() for name in names]
    assert len(named) == len(set(named)) == 26
    assert all((ROOT / "broker" / name / "plugin.json").exists() for name in named)
