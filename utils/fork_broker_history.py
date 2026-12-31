"""What past F&O data each broker offers, for Historify's download page (fork).

Kept here rather than in each ``broker/*/plugin.json``, which are OpenAlgo's
files. A broker not named offers none.
"""

from __future__ import annotations

from typing import Any

from utils import plugin_loader

_KINDS = ("futures_historical", "options_historical", "expired_contracts")
_NONE = ("none", "none", "none")
_OFFERS = {
    ("full", "full", "full"): ("upstox",),
    ("full", "full", "none"): ("fyers", "zerodha"),
    ("full", "limited", "none"): ("angel", "dhan", "dhan_sandbox", "kotak"),
    ("limited", "limited", "none"): ("deltaexchange",),
    ("limited", "none", "none"): (
        "aliceblue", "compositedge", "definedge", "firstock", "fivepaisa", "fivepaisaxts",
        "flattrade", "ibulls", "iifl", "jainamxts", "motilal", "mstock", "pocketful", "rmoney",
        "samco", "shoonya", "tradejini", "zebu",
    ),
}  # fmt: skip


def broker_history() -> list[dict[str, Any]]:
    """Every loaded broker, by name, with what past data it offers."""
    offered = {name: offer for offer, names in _OFFERS.items() for name in names}
    return [
        {"broker": name, "capabilities": dict(zip(_KINDS, offered.get(name, _NONE), strict=True))}
        for name in sorted(plugin_loader._broker_capabilities)
    ]
