"""Each Upstox API has its own budget, and one refusal puts them back together."""

import threading
from collections import deque
from datetime import date

import pytest

from broker.upstox.api import data, fork_budgets, rate_limiter
from services import broker_allowance

CANDLES = "/market-quote/ohlc?instrument_key=NSE_FO|1&interval=I1"
HISTORY = "/historical-candle/intraday/NSE_FO|1/minutes/1"
QUOTES = "/market-quote/quotes?instrument_key=NSE_FO|1"


@pytest.fixture
def budgets(monkeypatch):
    """Budgets of 5 requests in 30 minutes, and a clock that sleeping moves."""
    now = [1_000_000.0]
    monkeypatch.setattr(rate_limiter.time, "time", lambda: now[0])
    monkeypatch.setattr(fork_budgets.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(rate_limiter, "max_queue_wait", lambda kind: None)
    monkeypatch.setattr(fork_budgets, "_refused_on", None)
    for limiter in (rate_limiter.STANDARD_LIMITER, *fork_budgets._own.values()):
        monkeypatch.setattr(limiter, "max_per_30min", 5)
        monkeypatch.setattr(limiter, "_reserved", deque())
    monkeypatch.setenv("UPSTOX_SPLIT_LIMITS", "true")
    return now


def _send(endpoint, times):
    for _ in range(times):
        fork_budgets.take_turn(endpoint)


def test_one_api_does_not_use_another_ones_requests(budgets):
    _send(CANDLES, 5)
    assert [fork_budgets.room(a) for a in ("candles", "history", "standard")] == [0, 5, 5]
    started = budgets[0]
    _send(HISTORY, 5)
    _send(QUOTES, 5)
    assert budgets[0] == started


@pytest.mark.parametrize("endpoint", [CANDLES, HISTORY, QUOTES])
def test_no_api_passes_its_own_limit(budgets, endpoint):
    started = budgets[0]
    _send(endpoint, 6)
    assert budgets[0] - started == 1800


def test_off_everything_shares_one_budget(budgets, monkeypatch):
    monkeypatch.setenv("UPSTOX_SPLIT_LIMITS", "false")
    _send(CANDLES, 2)
    _send(HISTORY, 2)
    _send(QUOTES, 1)
    assert [fork_budgets.room(a) for a in ("candles", "history", "standard")] == [0, 0, 0]


def test_a_refusal_counts_everything_sent_together_until_tomorrow(budgets, monkeypatch):
    today = [date(2026, 12, 24)]
    monkeypatch.setattr(fork_budgets, "_today", lambda: today[0])
    _send(CANDLES, 3)
    _send(QUOTES, 1)
    fork_budgets.refused(CANDLES)
    fork_budgets.refused(CANDLES)
    assert [fork_budgets.room(a) for a in ("candles", "history", "standard")] == [1, 1, 1]
    started = budgets[0]
    _send(HISTORY, 2)
    assert budgets[0] - started == 1800
    today[0] = date(2026, 12, 25)
    assert fork_budgets.room("history") == 5


def test_a_request_never_books_in_a_budget_a_refusal_closed(budgets, monkeypatch):
    """The refusal arrives after the budget was chosen and before the request is booked."""
    own = fork_budgets._own["candles"]
    refusals = []
    book = own.reserve

    def refusal_lands_here():
        thread = threading.Thread(target=fork_budgets.refused, args=(CANDLES,))
        thread.start()
        thread.join(0.2)
        refusals.append(thread)
        return book()

    monkeypatch.setattr(own, "reserve", refusal_lands_here)
    fork_budgets.take_turn(CANDLES)
    refusals[0].join(5)
    assert len(own._reserved) == 0
    assert fork_budgets.room("standard") == 4


class _Reply:
    headers: dict[str, str] = {}

    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body


def test_every_price_request_is_counted_and_a_refusal_from_upstox_ends_the_split(
    budgets, monkeypatch
):
    replies = [_Reply(200, {"status": "success"}), _Reply(429, {}), _Reply(200, {"status": "ok"})]

    class Client:
        def get(self, url, headers):
            return replies.pop(0)

    monkeypatch.setattr(data, "get_httpx_client", Client)
    data.get_api_response(HISTORY, "token")
    assert fork_budgets.room("history") == 4
    assert fork_budgets.room("standard") == 5
    data.get_api_response(HISTORY, "token")
    assert replies == []
    assert fork_budgets.room("history") == fork_budgets.room("standard") == 2


def test_the_recorders_ask_about_the_api_they_use(budgets, monkeypatch):
    monkeypatch.setattr(
        "services.minute_collector.broker_module",
        lambda name: ("token", fork_budgets) if name == "fork_budgets" else None,
    )
    _send(CANDLES, 5)
    assert broker_allowance.room("candles") == 0
    assert broker_allowance.room("history") == 5
    assert not broker_allowance.spare(0, "candles")
    assert broker_allowance.spare(0, "history")
