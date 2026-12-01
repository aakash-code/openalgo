"""How many broker REST calls our own option tools make, per caller (fork).

A counter, not a limiter: each fork caller that reaches the broker for option
data notes it here (`note("oi_profile", "multiquote", 62)`), and the totals are
read at /writerflow/api/broker-calls and logged every 15 minutes by the live
option book. It exists to show what the central access point saves, in calls
rather than in words.

In-memory and reset by a restart; the key space is the fork's handful of
callers times a few kinds, so it is bounded.
"""

from __future__ import annotations

import time

from utils import real_threading

_lock = real_threading.Lock()
_since = time.time()
# (caller, kind) -> [requests, instruments]
_counts: dict[tuple[str, str], list[int]] = {}


def note(caller: str, kind: str, instruments: int = 1) -> None:
    """Count one broker request by `caller` of `kind` covering `instruments`."""
    with _lock:
        row = _counts.setdefault((caller, kind), [0, 0])
        row[0] += 1
        row[1] += max(0, int(instruments))


def snapshot() -> dict:
    """The counts since start (or the last reset), and over how many seconds."""
    with _lock:
        rows = {
            f"{c}:{k}": {"requests": v[0], "instruments": v[1]} for (c, k), v in _counts.items()
        }
        since = _since
    return {
        "since": int(since),
        "seconds": int(time.time() - since),
        "requests": sum(r["requests"] for r in rows.values()),
        "by_caller": dict(sorted(rows.items())),
    }


def reset() -> None:
    global _since
    with _lock:
        _counts.clear()
        _since = time.time()
