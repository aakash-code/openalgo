"""Cut the Sandbox's derivative book to what a broker prices in one request.

The Sandbox blocks the difference between two baskets: the book before an order
and the book after it. A broker that prices a limited number of legs at once
refuses a longer book, so the same legs are left out of both.
"""

from __future__ import annotations

from typing import Any

from database.token_db_enhanced import extract_underlying_from_symbol

MarginLeg = dict[str, Any]


def comparable_baskets(
    before: list[MarginLeg], after: list[MarginLeg], limit: int | None
) -> tuple[list[MarginLeg], list[MarginLeg]]:
    """Leave the same legs out of both baskets until each is within ``limit``.

    Legs of another underlying go first, because they add the same margin to
    both. The smallest go next, because a missing leg can change the difference
    by no more than its own margin. A leg the order changes always stays, so a
    basket order longer than the limit is still refused by the broker.

    Args:
        before: The legs held, in the margin API's shape.
        after: The legs held once the order has filled.
        limit: How many legs the broker prices at once, or None for no limit.
    """
    if limit is None or max(len(before), len(after)) <= limit:
        return before, after

    unchanged = [leg for leg in before if leg in after]
    changed = [leg for leg in (*before, *after) if leg not in unchanged]
    underlyings = {_underlying(leg) for leg in changed}
    related = [leg for leg in unchanged if _underlying(leg) in underlyings]
    room = limit - len({(leg["exchange"], leg["symbol"], leg["product"]) for leg in changed})
    largest = sorted(related, key=lambda leg: leg["quantity"], reverse=True)[: max(room, 0)]

    sent = [*changed, *largest]
    return [leg for leg in before if leg in sent], [leg for leg in after if leg in sent]


def _underlying(leg: MarginLeg) -> tuple[str, str | None]:
    return leg["exchange"], extract_underlying_from_symbol(leg["symbol"], leg["exchange"])
