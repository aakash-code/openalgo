"""The NSE events fetch closes its session and does not hammer NSE after an empty answer."""

from unittest.mock import MagicMock, patch

import services.nse_events_service as svc


def _reset():
    svc._cache.clear()
    svc._cache.update({"date": None, "events": {}})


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
