"""Where a slow piece of work spent its time, for one log line (fork)."""

import time


class StepTimes:
    """Marks the end of each step; `slow` names them all once the whole took long enough."""

    def __init__(self) -> None:
        self._started = self._last = time.monotonic()
        self._steps: list[tuple[str, float]] = []

    def done(self, step: str) -> None:
        now = time.monotonic()
        self._steps.append((step, now - self._last))
        self._last = now

    def slow(self, over: float) -> str | None:
        """'4.2 s (prices 3.9, sums 0.1)', or None when it took less than `over` seconds."""
        total = self._last - self._started
        if total < over:
            return None
        parts = ", ".join(f"{step} {seconds:.1f}" for step, seconds in self._steps)
        return f"{total:.1f} s ({parts})"
