"""Tick capture keeps its window subscribed (fork). No feed, broker or file is used."""

from __future__ import annotations

from typing import Any

import pytest

import services.tick_capture_service as tcs

WINDOW = {"NFO:NIFTY05JAN2724000CE", "NFO:NIFTY05JAN2724000PE", "NSE_INDEX:NIFTY"}


class Feed:
    def __init__(self) -> None:
        self.answers: list[dict[str, Any]] = []
        self.subscribed: list[set[str]] = []
        self.unsubscribed: list[set[str]] = []

    def subscribe(self, symbols: list[dict[str, str]], mode: str) -> dict[str, Any]:
        self.subscribed.append({f"{s['exchange']}:{s['symbol']}" for s in symbols})
        return self.answers.pop(0) if self.answers else {"status": "success"}

    def unsubscribe(self, symbols: list[dict[str, str]], mode: str) -> None:
        self.unsubscribed.append({f"{s['exchange']}:{s['symbol']}" for s in symbols})


class Capture(tcs.TickCapture):
    """The recorder with handles for the tests: its feed, and whether chains answer."""

    def __init__(self) -> None:
        super().__init__()
        self.feed = Feed()
        self.readable = True


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> Capture:
    monkeypatch.setattr(tcs, "configured_underlyings", lambda: [("NIFTY", "NSE_INDEX")])
    monkeypatch.setattr(tcs, "within_session", lambda *_: True)
    c = Capture()
    monkeypatch.setattr(c, "_resolve_api_key", lambda: "key")
    monkeypatch.setattr(c, "_ensure_ws", lambda: c.feed)
    monkeypatch.setattr(c, "_ws", c.feed)

    def collect(underlying: str, _q: str, _k: str, active: set[str], under: dict[str, str]) -> bool:
        if not c.readable:
            return False
        active.update(WINDOW)
        under.update(dict.fromkeys(WINDOW, underlying))
        return True

    monkeypatch.setattr(c, "_collect_symbols", collect)
    return c


def test_a_window_the_feed_refused_is_sent_again_until_taken(capture):
    capture.feed.answers = [{"status": "error", "message": "no broker login"}]
    capture._refresh_symbols()
    capture._refresh_symbols()
    capture._refresh_symbols()
    assert capture.feed.subscribed == [WINDOW, WINDOW]


def test_only_the_refused_contract_is_sent_again(capture):
    refused = "NFO:NIFTY05JAN2724000PE"
    rows = [
        {
            "symbol": key.partition(":")[2],
            "exchange": key.partition(":")[0],
            "status": "error" if key == refused else "success",
        }
        for key in WINDOW
    ]
    capture.feed.answers = [{"status": "partial", "subscriptions": rows}]
    capture._refresh_symbols()
    capture._refresh_symbols()
    assert capture.feed.subscribed == [WINDOW, {refused}]


def test_a_minute_without_an_option_chain_keeps_the_window(capture):
    capture._refresh_symbols()
    capture.readable = False
    capture._refresh_symbols()
    assert capture.feed.unsubscribed == []
    assert capture._active == WINDOW


def test_a_contract_stays_recorded_when_the_price_moves_away_from_it(capture, monkeypatch):
    """Dropped and taken again an hour later, it had no record of what traded in between."""
    capture._refresh_symbols()
    moved = {"NFO:NIFTY05JAN2725000CE", "NSE_INDEX:NIFTY"}

    def collect(underlying, _q, _k, active, under):
        active.update(moved)
        under.update(dict.fromkeys(moved, underlying))
        return True

    monkeypatch.setattr(capture, "_collect_symbols", collect)
    capture._refresh_symbols()
    assert capture.feed.unsubscribed == []
    assert capture._active == WINDOW | moved
    assert capture._underlying_of == dict.fromkeys(WINDOW | moved, "NIFTY")
    assert capture.feed.subscribed == [WINDOW, moved - WINDOW]


def test_the_window_is_dropped_after_the_session(capture, monkeypatch):
    capture._refresh_symbols()
    monkeypatch.setattr(tcs, "within_session", lambda *_: False)
    capture._refresh_symbols()
    assert capture.feed.unsubscribed == [WINDOW]
    assert capture._active == frozenset()


def test_a_new_connection_gets_the_whole_window(capture):
    capture._refresh_symbols()
    capture._on_auth({"status": "success"})
    assert capture.feed.subscribed == [WINDOW, WINDOW]


def test_a_replaced_api_key_is_used_at_once(monkeypatch):
    keys = iter(["old", "new"])
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: next(keys))
    c = tcs.TickCapture()
    assert [c._resolve_api_key(), c._resolve_api_key()] == ["old", "new"]
