"""
Vega Analysis Blueprint
Serves the intraday Call Vega / Put Vega series for a window of strikes around
ATM, for the /vegaanalysis page and the chart indicator.
"""

from flask import Blueprint, jsonify, request, session
from flask_cors import cross_origin

from database.auth_db import get_api_key_for_tradingview, get_auth_token
from services.vega_analysis_service import get_vega_analysis
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

vegaanalysis_bp = Blueprint("vegaanalysis_bp", __name__, url_prefix="/")


@vegaanalysis_bp.route("/vegaanalysis/api/data", methods=["POST"])
@cross_origin()
@check_session_validity
def vega_data():
    """Call and put vega lines for one session."""
    try:
        if not session.get("broker"):
            return jsonify({"status": "error", "message": "Log in to your broker first."}), 400

        login_username = session["user"]
        if get_auth_token(login_username) is None:
            return jsonify({"status": "error", "message": "Log in to your broker first."}), 401

        api_key = get_api_key_for_tradingview(login_username)
        if not api_key:
            return jsonify(
                {"status": "error", "message": "Generate an API key under /apikey first."}
            ), 401

        data = request.get_json(silent=True) or {}
        underlying = str(data.get("underlying", "")).strip()
        exchange = str(data.get("exchange", "")).strip()
        expiry_date = str(data.get("expiry_date", "")).strip()
        if not underlying or not exchange or not expiry_date:
            return jsonify(
                {"status": "error", "message": "Choose an underlying, exchange and expiry."}
            ), 400

        success, response, status_code = get_vega_analysis(
            underlying=underlying,
            exchange=exchange,
            expiry_date=expiry_date,
            interval=str(data.get("interval", "1m")).strip(),
            api_key=api_key,
            date=(str(data.get("date")).strip() or None) if data.get("date") else None,
            window=data.get("window", 2),
            strike_mode=str(data.get("strike_mode", "auto")),
            price_on=str(data.get("price_on", "spot")),
            method=str(data.get("method", "impact")),
        )
        return jsonify(response), status_code
    except Exception:
        logger.exception("Error in vega analysis API")
        return jsonify(
            {
                "status": "error",
                "message": "Vega analysis could not be built. The details are in the error log.",
            }
        ), 500
