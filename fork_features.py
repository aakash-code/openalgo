"""Everything this fork adds to OpenAlgo's start-up, in one place.

``app.py`` belongs to OpenAlgo and changes with every update, so it only calls
the functions here, on lines marked ``# fork``. A new page, database or
background job of the fork is added here and nowhere in ``app.py``. What else
the fork edits, and why, is listed in docs/fork/README.md.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from typing import TYPE_CHECKING

from utils.logging import get_logger

if TYPE_CHECKING:
    from flask import Flask
    from flask_wtf import CSRFProtect

logger = get_logger(__name__)

# (module, blueprint), in the order they are registered.
PAGES = (
    ("blueprints.owner_lock", "owner_lock_bp"),
    ("blueprints.vegaanalysis", "vegaanalysis_bp"),
    ("blueprints.premiumdecay", "premiumdecay_bp"),
    ("blueprints.smartoi", "smartoi_bp"),
    ("blueprints.simulator", "simulator_bp"),
    ("blueprints.writer_flow", "writer_flow_bp"),
    ("blueprints.synthetic_future_chart", "synthetic_future_chart_bp"),
    ("blueprints.tradefinder_proxy", "tradefinder_proxy_bp"),
    ("blueprints.fork_pages", "fork_pages_bp"),
)
# (what the log calls it, module, function), in the order they start. Each does
# nothing unless its own setting is on.
JOBS = (
    ("TradeFinder's background work", "fork_features", "start_tradefinder"),
    ("OI Flow recorder", "fork_features", "start_recorder"),
    ("live option book", "services.live_option_book", "init_live_option_book"),
    ("tick capture", "services.tick_capture_service", "init_tick_capture"),
    ("signal summary", "services.signal_summary_service", "init_signal_summary_scheduler"),
    ("options store", "services.options_store_service", "init_options_store_scheduler"),
    ("Vega Analysis warm-up", "services.vega_warmup_service", "init_vega_warmup_scheduler"),
    ("minute candle collector", "services.minute_collector", "init_minute_collector"),
    ("delta spreads", "services.delta_spread_service", "init_delta_spread_scheduler"),
    ("TradeFinder sign-in", "services.tf_jwt_keepalive_service", "init_tf_jwt_keepalive_scheduler"),
)


def wrap_proxy(app: Flask) -> None:
    """Read the visitor's address from a trusted reverse proxy (TRUST_PROXY_HEADERS=TRUE).

    nginx over a unix socket leaves the address empty, so the login limit
    counted every visitor as one and strangers could lock the trader out. The
    forwarded host name is not trusted: not every proxy overwrites it.
    """
    from werkzeug.middleware.proxy_fix import ProxyFix

    from utils.ip_helper import _trust_proxy_headers

    if _trust_proxy_headers():
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)  # type: ignore[method-assign] # Flask documents wrapping it this way


def wrap_socketio(app: Flask) -> None:
    """Answer a POST for a Socket.IO session that just closed with 400, not 500."""
    from utils.socketio_closed_session import ClosedSessionGuard

    app.wsgi_app = ClosedSessionGuard(app.wsgi_app)  # type: ignore[method-assign] # as above


def register(app: Flask, csrf: CSRFProtect) -> None:
    """Add the fork's pages and its signals API."""
    from restx_api.signals import signals_bp

    app.register_blueprint(signals_bp)
    # Subscribers sign in with their own keys, never with the owner's session.
    csrf.exempt(signals_bp)
    for module, name in PAGES:
        app.register_blueprint(getattr(importlib.import_module(module), name))


def databases() -> list[tuple[str, Callable[[], object]]]:
    """The fork's tables, for app.py's list of databases to prepare."""
    from database.oi_flow_db import init_oi_flow_database as oi_flow
    from database.owner_lock_db import init_db as owner_lock
    from database.signal_db import init_db as signals

    return [("Owner Lock DB", owner_lock), ("Signal DB", signals), ("OI Flow DB", oi_flow)]


def start_tradefinder() -> None:
    """On or off from the TradeFinder panel; TF_BOOST_SNAPSHOT_ENABLED until first used."""
    from services.tf_settings import background_enabled, start_background

    if background_enabled():
        start_background()


def start_recorder() -> None:
    """Opt-in: it spends one broker call per configured underlying per minute."""
    if os.getenv("OI_FLOW_RECORDER_ENABLED", "false").lower() == "true":
        from services.oi_flow_recorder_service import init_oi_flow_recorder

        init_oi_flow_recorder()


def start_jobs() -> None:
    """Start the background jobs. One that fails is logged and the rest still start."""
    for label, module, name in JOBS:
        try:
            getattr(importlib.import_module(module), name)()
        except Exception:
            logger.exception(f"Could not start the {label}")


def caches_ready() -> None:
    """After start-up's caches are in place, on their own thread.

    NSE's end-of-day file anchors "Change in OI" for every contract in one
    download; loading it here keeps the day's first chart from asking the
    broker once per option instead.
    """
    try:
        from services.nse_oi_bhavcopy import warm_up

        for exchange in ("NFO", "BFO"):
            warm_up(exchange)
    except Exception:
        logger.exception("The exchange's open interest file could not be loaded early")

    from utils.gc_freeze import freeze_long_lived

    freeze_long_lived("startup")
