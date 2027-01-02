"""What the feed took of a subscribe request (fork). No I/O."""

from __future__ import annotations

from collections.abc import Iterable


def accepted_keys(answer: object, keys: Iterable[str]) -> set[str]:
    """Those of `keys` ("EXCHANGE:SYMBOL") that a subscribe answer says were taken.

    The feed refuses while it has no broker login, and can refuse one contract of
    many. What is not in the result is to be sent again.
    """
    asked = set(keys)
    if not isinstance(answer, dict) or answer.get("status") == "error":
        return set()
    each = answer.get("subscriptions")
    if not each:
        return asked if answer.get("status") == "success" else set()
    return asked & {
        f"{one.get('exchange')}:{one.get('symbol')}"
        for one in each
        if one.get("status") == "success"
    }
