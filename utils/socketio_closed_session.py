"""A Socket.IO POST for a session that just closed is a 400, not a 500 (fork).

python-engineio's POST branch checks ``sid in self.sockets`` and then calls
``_get_socket(sid)`` outside its ``try``. When the session closed in between
(a browser tab going away, a ping timeout, a reload) ``_get_socket`` raises
``KeyError('Session is disconnected')``, the request ends in a 500, and the
server logs "Error handling request POST /socket.io/...". Seen on the main
server at 15:35:15 on 1-Dec-2026 and reproduced locally under gunicorn's
gthread worker with a close packet followed by a POST. Present in
python-engineio 4.13.5 (pinned) and in 4.15.1, the latest on 1-Dec-2026.

The client reconnects either way. This answers what engineio already answers
an unknown session one line earlier (400 "Invalid session"), and nothing
else: any other error, or this one on another path, still raises.
"""

from __future__ import annotations

from utils.logging import get_logger

logger = get_logger(__name__)

_MESSAGE = "Session is disconnected"


class ClosedSessionGuard:
    """WSGI wrapper around the Socket.IO middleware."""

    def __init__(self, app, path_prefix: str = "/socket.io"):
        self.app = app
        self.path_prefix = path_prefix

    def __call__(self, environ, start_response):
        try:
            return self.app(environ, start_response)
        except KeyError as e:
            if not (
                str(environ.get("PATH_INFO", "")).startswith(self.path_prefix)
                and e.args
                and e.args[0] == _MESSAGE
            ):
                raise
            logger.debug("Socket.IO request for a session that had just closed; answered 400")
            body = b'"Invalid session"'
            start_response(
                "400 BAD REQUEST",
                [("Content-Type", "text/plain"), ("Content-Length", str(len(body)))],
            )
            return [body]
