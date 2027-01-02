"""The candles of an index's synthetic future, for /charts (fork)."""

from datetime import date

from flask import Blueprint, jsonify, request, session
from flask.typing import ResponseReturnValue

from database.auth_db import get_api_key_for_tradingview
from services.synthetic_future_candles import NotAvailable, candles
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

synthetic_future_chart_bp = Blueprint("synthetic_future_chart_bp", __name__)


def _refused(message: str, status: int) -> ResponseReturnValue:
    return jsonify({"status": "error", "message": message}), status


@synthetic_future_chart_bp.route("/charts/api/synthetic", methods=["GET"])
@check_session_validity
def synthetic_candles() -> ResponseReturnValue:
    """Candles between two days, and the call and put the live price is made of."""
    api_key = get_api_key_for_tradingview(session["user"])
    if not api_key:
        return _refused("Generate an API key under /apikey first.", 401)
    try:
        first = date.fromisoformat(request.args.get("from", ""))
        last = date.fromisoformat(request.args.get("to", ""))
    except ValueError:
        return _refused("Choose valid dates.", 400)
    try:
        answer = candles(
            request.args.get("underlying", ""),
            request.args.get("interval", ""),
            first,
            last,
            api_key,
        )
    except ValueError as refusal:
        return _refused(str(refusal), 400)
    except NotAvailable as reason:
        return _refused(str(reason), 503)
    except Exception:
        logger.exception("The synthetic future could not be worked out")
        return _refused(
            "The synthetic future could not be worked out. The details are in the error log.", 500
        )
    return jsonify({"status": "success", **answer}), 200
