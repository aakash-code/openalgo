"""Smart OI (fork): StockMojo's call and put open interest totals, or OpenAlgo's record of them, for /smartoi.

The underlying list and the expiries come from the Premium Decay routes, which
read the same StockMojo lists.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pytz
from flask import Blueprint, Response, jsonify, request, session

from database.auth_db import get_api_key_for_tradingview
from services import stockmojo_smart_oi as smart
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

smartoi_bp = Blueprint("smartoi_bp", __name__, url_prefix="/")

IST = pytz.timezone("Asia/Kolkata")


class BadRequest(ValueError):
    """A request field the page should never send; the message is written for the trader."""


def _today() -> date:
    return datetime.now(IST).date()


def _error(message: str, status: int) -> tuple[Response, int]:
    return jsonify({"status": "error", "message": message}), status


def _day(value: Any, what: str) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BadRequest(f"Choose a valid {what}.")
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as bad:
        raise BadRequest(f"Choose a valid {what}.") from bad


def _width(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= smart.MAX_RANGE:
        raise BadRequest("Choose a valid strike range.")
    return value


def _strike(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BadRequest("Choose a valid strike.")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise BadRequest("Choose a valid strike.")
    return number


def parse_request(body: Any) -> smart.SmartOiRequest:
    """The validated Smart OI request.

    Raises:
        BadRequest: a field is missing or not what the page sends.
    """
    if not isinstance(body, dict):
        raise BadRequest("Choose an underlying.")
    underlying = body.get("underlying")
    if not isinstance(underlying, str) or not underlying.strip() or len(underlying) > 40:
        raise BadRequest("Choose an underlying.")
    return smart.SmartOiRequest(
        underlying=underlying.strip().upper(),
        expiry=_day(body.get("expiry"), "expiry"),
        day=_day(body.get("date"), "date"),
        width=_width(body.get("range", 0)),
        centre_strike=_strike(body.get("centre_strike")),
    )


@smartoi_bp.route("/smartoi/api/data", methods=["POST"])
@check_session_validity
def smart_oi_data() -> tuple[Response, int]:
    """The Smart OI totals of one session, and where they came from."""
    try:
        req = parse_request(request.get_json(silent=True))
    except BadRequest as bad:
        return _error(str(bad), 400)
    user = session.get("user")
    api_key = get_api_key_for_tradingview(user) if user else None
    try:
        data = smart.smart_oi(req, _today(), api_key)
    except smart.SmartOiUnavailable as unavailable:
        return _error(str(unavailable), 503)
    except Exception:
        logger.exception("Error reading Smart OI")
        return _error("Smart OI could not be loaded. The details are in the error log.", 500)
    return jsonify({"status": "success", "data": data}), 200
