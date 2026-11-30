"""Vega Analysis morning warm-up.

The first Vega Analysis of the day asks the broker for up to 34 price
histories, and every history request in OpenAlgo waits its turn in one paced
queue, so that first open takes 12-20 s. Once loaded, today's histories stay
cached for the session and are refreshed in the background
(services/vega_analysis_service.py), so only the first load waits.

This job makes that first load on the server, at 09:16:30 IST on trading
days, for the main underlying (VEGA_WARMUP_UNDERLYING, default NIFTY) with the
StockMojo strike set, which also covers the smaller Vega impact window. It
spends the same requests a trader's first open would have, once a day.
VEGA_WARMUP_ENABLED=false turns it off.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from utils.logging import get_logger

logger = get_logger(__name__)

IST = pytz.timezone("Asia/Kolkata")
_JOB_ID = "vega_analysis_warmup"
_scheduler: BackgroundScheduler | None = None
_scheduler_lock = threading.Lock()


def _enabled() -> bool:
    raw = os.getenv("VEGA_WARMUP_ENABLED", "true").strip().strip("'\"").lower()
    return raw not in ("0", "false", "no", "off")


def _underlying() -> tuple[str, str]:
    base = os.getenv("VEGA_WARMUP_UNDERLYING", "NIFTY").strip().strip("'\"").upper() or "NIFTY"
    exchange = "BFO" if base in ("SENSEX", "BANKEX", "SENSEX50") else "NFO"
    return base, exchange


def warm_up(now: datetime | None = None) -> bool:
    """Load today's Vega Analysis once so the histories are cached. True if it loaded."""
    now = now or datetime.now(IST)
    try:
        from utils.trading_calendar import is_trading_day

        if not is_trading_day(now.date()):
            return False
    except Exception:
        logger.exception("Vega warm-up: could not read the trading calendar")
        return False

    from database.auth_db import get_first_available_api_key

    api_key = get_first_available_api_key()
    if not api_key:
        logger.info("Vega warm-up skipped: no API key yet")
        return False

    from services.vega_analysis_service import get_vega_analysis

    base, exchange = _underlying()
    started = datetime.now(IST)
    ok, response, _ = get_vega_analysis(
        underlying=base,
        exchange=exchange,
        expiry_date="",
        interval="1m",
        api_key=api_key,
        method="stockmojo",
    )
    seconds = (datetime.now(IST) - started).total_seconds()
    if ok:
        logger.info(f"Vega warm-up: {base} loaded in {seconds:.1f} s")
    else:
        logger.warning(f"Vega warm-up: {base} not loaded ({response.get('message')})")
    return bool(ok)


def _run() -> None:
    try:
        warm_up()
    except Exception:
        logger.exception("Vega warm-up failed")


def init_vega_warmup_scheduler() -> None:
    """Start the daily job once per process. Idempotent."""
    global _scheduler
    if not _enabled():
        logger.debug("Vega warm-up off (VEGA_WARMUP_ENABLED)")
        return
    with _scheduler_lock:
        if _scheduler is not None:
            return
        scheduler = BackgroundScheduler(timezone=IST)
        scheduler.add_job(
            _run,
            CronTrigger(day_of_week="mon-fri", hour=9, minute=16, second=30, timezone=IST),
            id=_JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
        scheduler.start()
        _scheduler = scheduler


def stop_vega_warmup_scheduler() -> None:
    global _scheduler
    with _scheduler_lock:
        scheduler, _scheduler = _scheduler, None
    if scheduler is not None:
        scheduler.shutdown(wait=False)
