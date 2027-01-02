"""The NSE events fetch closes its session and does not hammer NSE after an empty answer."""

from unittest.mock import MagicMock, patch

import services.nse_events_service as svc


def _reset():
    svc._cache.clear()
    svc._cache.update({"date": None, "events": {}, "lists": {}})


def test_the_session_is_closed_even_when_nse_refuses():
    _reset()
    session = MagicMock()
    session.get.side_effect = RuntimeError("401")
    with patch.object(svc, "_new_session", return_value=session):
        assert svc.fetch_events() == {}
    session.close.assert_called_once()


def test_an_empty_answer_is_not_retried_on_every_call():
    _reset()
    calls = []

    def fake_session():
        calls.append(1)
        s = MagicMock()
        s.get.side_effect = RuntimeError("401")
        return s

    with patch.object(svc, "_new_session", side_effect=fake_session):
        for _ in range(20):
            svc.fetch_events()
    assert len(calls) == 1, "one attempt, then the pause; not one session per scanner request"


def test_force_still_fetches_after_an_empty_answer():
    _reset()
    calls = []

    def fake_session():
        calls.append(1)
        s = MagicMock()
        s.get.side_effect = RuntimeError("401")
        return s

    with patch.object(svc, "_new_session", side_effect=fake_session):
        svc.fetch_events()
        svc.fetch_events(force=True)
    assert len(calls) == 2


def test_a_list_nse_refused_in_the_morning_is_asked_for_again(monkeypatch):
    """What came is used meanwhile; kept as the day's answer, results dates were lost all day."""
    refuse = {"board_meeting"}

    def collect(_session, kind, _path):
        if kind in refuse:
            raise OSError("401")
        return [{"symbol": "PNB", "kind": kind, "date": "2026-12-21", "purpose": ""}]

    clock = [1000.0]
    monkeypatch.setattr(svc, "_collect", collect)
    monkeypatch.setattr(svc, "_new_session", lambda: MagicMock())
    monkeypatch.setattr(svc.time, "monotonic", lambda: clock[0])
    svc._cache.clear()
    svc._cache.update({"date": None, "events": {}, "lists": {}})
    assert [e["kind"] for e in svc.fetch_events()["PNB"]] == ["corporate_action"]
    refuse.clear()
    assert len(svc.fetch_events()["PNB"]) == 1  # within the ten minutes
    clock[0] += svc.RETRY_AFTER_EMPTY_S + 1
    assert {e["kind"] for e in svc.fetch_events()["PNB"]} == {"board_meeting", "corporate_action"}
