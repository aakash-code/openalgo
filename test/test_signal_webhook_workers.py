"""Webhook pushes run on a few shared workers, never a thread per delivery."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import services.signal_webhook_service as svc


def _subs(n):
    return [SimpleNamespace(id=i, webhook_url=f"https://example.invalid/{i}") for i in range(n)]


def test_a_burst_runs_on_the_shared_workers_and_every_delivery_happens():
    delivered = []
    gate = threading.Event()

    def slow_deliver(url, secret, body, event_id):
        gate.wait(5)
        delivered.append(url)
        return True

    before = {t.name for t in threading.enumerate()}
    with patch("database.signal_db.get_webhook_subscribers", return_value=_subs(40)), patch(
        "database.signal_db.decrypt_hmac_secret", return_value="s"
    ), patch.object(svc, "_deliver", slow_deliver):
        assert svc.dispatch_signal({"eventId": "e1"}) == 40
        time.sleep(0.2)
        mine = [t for t in threading.enumerate() if t.name.startswith("signal-webhook") and t.name not in before]
        assert len([t for t in threading.enumerate() if t.name.startswith("signal-webhook")]) <= svc.WORKERS
        assert len(mine) <= svc.WORKERS, "40 deliveries must not start 40 threads"
        gate.set()
        svc._queue.join()
    assert len(delivered) == 40


def test_a_full_queue_skips_instead_of_blocking():
    with patch.object(svc, "_queue", svc.queue.Queue(maxsize=2)), patch.object(svc, "_ensure_workers", lambda: None), patch(
        "database.signal_db.get_webhook_subscribers", return_value=_subs(5)
    ), patch("database.signal_db.decrypt_hmac_secret", return_value="s"):
        assert svc.dispatch_signal({"eventId": "e2"}) == 2
