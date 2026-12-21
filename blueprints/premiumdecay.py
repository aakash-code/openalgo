"""Premium Decay (fork): StockMojo's call and put premium totals around ATM, for /premiumdecay."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pytz
from flask import Blueprint, Response, jsonify, request

from services import stockmojo_premium_decay as decay
from services import stockmojo_service
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

premiumdecay_bp = Blueprint("premiumdecay_bp", __name__, url_prefix="/")

IST = pytz.timezone("Asia/Kolkata")
# Two legs a strike, 0 to 20 strikes either side of ATM.
_MAX_LEGS = 2 * (2 * decay.MAX_RANGE + 1)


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


def _whole(value: Any, allowed: range | tuple[int, ...], what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in allowed:
        raise BadRequest(f"Choose a valid {what}.")
    return value


def _strike(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BadRequest("Choose a valid strike.")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise BadRequest("Choose a valid strike.")
    return number


def _keep(value: Any) -> tuple[tuple[float, ...], tuple[int, ...]] | None:
    """The strikes a live page opened with, sent back on each refresh."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise BadRequest("Reload the page to choose the strikes again.")
    sent, kinds = value.get("strikes"), value.get("instruments")
    if (
        not isinstance(sent, list)
        or not isinstance(kinds, list)
        or not sent
        or len(sent) != len(kinds)
        or len(sent) > _MAX_LEGS
    ):
        raise BadRequest("Reload the page to choose the strikes again.")
    return (
        tuple(_strike(s) for s in sent),
        tuple(_whole(k, (decay.CALL, decay.PUT), "strike") for k in kinds),
    )


def parse_request(body: Any) -> decay.DecayRequest:
    """The validated Premium Decay request.

    Raises:
        BadRequest: a field is missing or not what the page sends.
    """
    if not isinstance(body, dict):
        raise BadRequest("Choose an underlying.")
    underlying = body.get("underlying")
    if not isinstance(underlying, str) or not underlying.strip() or len(underlying) > 40:
        raise BadRequest("Choose an underlying.")
    day = _day(body.get("date"), "date")
    centre = body.get("centre_strike")
    return decay.DecayRequest(
        underlying=underlying.strip().upper(),
        expiry=_day(body.get("expiry"), "expiry"),
        day=day,
        timeframe=_whole(body.get("timeframe", 1), decay.TIMEFRAMES, "timeframe"),
        width=_whole(body.get("range", 3), range(decay.MAX_RANGE + 1), "strike range"),
        centre_strike=None if centre is None else _strike(centre),
        keep=_keep(body.get("keep")) if day is None else None,
    )


@premiumdecay_bp.route("/premiumdecay/api/data", methods=["POST"])
@check_session_validity
def premium_decay_data() -> tuple[Response, int]:
    """StockMojo's call and put premium totals for one session, with the strikes behind them."""
    try:
        req = parse_request(request.get_json(silent=True))
    except BadRequest as bad:
        return _error(str(bad), 400)
    try:
        data = decay.fetch_premium_decay(req, _today())
    except stockmojo_service.StockMojoUnavailable as unavailable:
        return _error(str(unavailable), 503)
    except Exception:
        logger.exception("Error reading StockMojo's premium decay")
        return _error("Premium Decay could not be loaded. The details are in the error log.", 500)
    return jsonify({"status": "success", "data": data}), 200


@premiumdecay_bp.route("/premiumdecay/api/symbols", methods=["GET"])
@check_session_validity
def premium_decay_symbols() -> tuple[Response, int]:
    """The underlyings StockMojo lists with option expiries, in its own order."""
    try:
        names = decay.symbols()
    except stockmojo_service.StockMojoUnavailable as unavailable:
        return _error(str(unavailable), 503)
    except Exception:
        logger.exception("Error reading StockMojo's symbol list")
        return _error(
            "StockMojo's symbol list could not be read. The details are in the error log.", 500
        )
    return jsonify({"status": "success", "data": names}), 200


@premiumdecay_bp.route("/premiumdecay/api/calendar", methods=["GET"])
@check_session_validity
def premium_decay_calendar() -> tuple[Response, int]:
    """StockMojo's expiries for an underlying (Live, or open on a day) and its trading days."""
    underlying = (request.args.get("underlying") or "").strip()
    if not underlying:
        return _error("Choose an underlying.", 400)
    try:
        day = _day(request.args.get("date") or None, "date")
    except BadRequest as bad:
        return _error(str(bad), 400)
    try:
        data = stockmojo_service.calendar(underlying, day, _today())
    except stockmojo_service.StockMojoUnavailable as unavailable:
        return _error(str(unavailable), 503)
    except Exception:
        logger.exception("Error reading StockMojo's calendar")
        return _error(
            "StockMojo's expiry list could not be read. The details are in the error log.", 500
        )
    return jsonify({"status": "success", "data": data}), 200
