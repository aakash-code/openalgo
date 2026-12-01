"""A Socket.IO POST for a just-closed session is a 400, and nothing else is hidden."""

import pytest

from utils.socketio_closed_session import ClosedSessionGuard


def _raising(exc):
    def app(environ, start_response):
        raise exc

    return app


def _call(app, path):
    seen = {}

    def start_response(status, headers):
        seen["status"] = status

    body = app({"PATH_INFO": path}, start_response)
    return seen.get("status"), b"".join(body)


def test_a_closed_session_post_is_answered_400():
    guard = ClosedSessionGuard(_raising(KeyError("Session is disconnected")))
    status, body = _call(guard, "/socket.io/")
    assert status.startswith("400") and b"Invalid session" in body


def test_any_other_key_error_still_raises():
    guard = ClosedSessionGuard(_raising(KeyError("broker")))
    with pytest.raises(KeyError):
        _call(guard, "/socket.io/")


def test_the_same_error_on_another_path_still_raises():
    guard = ClosedSessionGuard(_raising(KeyError("Session is disconnected")))
    with pytest.raises(KeyError):
        _call(guard, "/api/v1/placeorder")


def test_a_normal_request_passes_through():
    def ok(environ, start_response):
        start_response("200 OK", [])
        return [b"ok"]

    assert _call(ClosedSessionGuard(ok), "/socket.io/") == ("200 OK", b"ok")
