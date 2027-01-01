"""
Vega Analysis Blueprint
Serves the intraday Call Vega / Put Vega series for a window of strikes around
ATM, for the /vegaanalysis page and the chart indicator.
"""

from datetime import date, datetime

import pytz
from flask import Blueprint, jsonify, request, session
from flask_cors import cross_origin

from database.auth_db import get_api_key_for_tradingview, get_auth_token
from services import fno_calendar, stockmojo_service
from services.vega_analysis_service import get_vega_analysis
from services.vega_history import MODES, MOST_DAYS, history
from services.vega_volume import minute_volume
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

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"status": "error", "message": "Send the request as JSON."}), 400
        underlying = str(data.get("underlying", "")).strip()
        exchange = str(data.get("exchange", "")).strip()
        expiry_date = str(data.get("expiry_date", "")).strip()
        if not underlying or not exchange:
            return jsonify(
                {"status": "error", "message": "Choose an underlying and exchange."}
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


@vegaanalysis_bp.route("/vegaanalysis/api/volume", methods=["GET"])
@check_session_validity
def vega_volume():
    """An index's traded volume by the minute, from its nearest future, for one day."""
    try:
        api_key = get_api_key_for_tradingview(session["user"])
        if not api_key:
            return jsonify(
                {"status": "error", "message": "Generate an API key under /apikey first."}
            ), 401
        _, response, status_code = minute_volume(
            request.args.get("underlying", "").strip(),
            request.args.get("exchange", "").strip(),
            request.args.get("date", "").strip(),
            api_key,
        )
        return jsonify(response), status_code
    except Exception:
        logger.exception("Vega volume: the future's volume could not be read")
        return jsonify(
            {"status": "error", "message": "The future's volume could not be read."}
        ), 500


@vegaanalysis_bp.route("/vegaanalysis/api/history", methods=["GET"])
@check_session_validity
def vega_history():
    """The kept vega lines of finished days, many days in one answer. Asks no broker."""
    mode = request.args.get("strike_mode", "auto")
    try:
        first = date.fromisoformat(request.args.get("from", ""))
        last = date.fromisoformat(request.args.get("to", ""))
        minutes = int(request.args.get("minutes", "1"))
    except ValueError:
        return jsonify({"status": "error", "message": "Choose valid dates and a timeframe."}), 400
    if mode not in MODES or not 1 <= minutes <= 1440:
        return jsonify(
            {"status": "error", "message": "Choose Auto or Fixed strikes and a timeframe."}
        ), 400
    if not 0 <= (last - first).days < MOST_DAYS:
        return jsonify({"status": "error", "message": "Choose at most one year at a time."}), 400
    try:
        data = history(request.args.get("underlying", ""), first, last, mode, minutes)
    except ValueError:
        return jsonify({"status": "error", "message": "Choose an underlying."}), 400
    except Exception:
        logger.exception("Vega history could not be read")
        return jsonify(
            {
                "status": "error",
                "message": "The past Vega days could not be read. The details are in the error log.",
            }
        ), 500
    return jsonify({"status": "success", "data": data}), 200


@vegaanalysis_bp.route("/vegaanalysis/api/stockmojo/calendar", methods=["GET"])
@check_session_validity
def stockmojo_calendar():
    """The expiries of an underlying (Live, or open on a day) and its trading days."""
    underlying = (request.args.get("underlying") or "").strip()
    raw_day = (request.args.get("date") or "").strip()
    if not underlying:
        return jsonify({"status": "error", "message": "Choose an underlying."}), 400
    day: date | None = None
    if raw_day:
        try:
            day = datetime.strptime(raw_day, "%Y-%m-%d").date()
        except ValueError:
            return jsonify({"status": "error", "message": "Choose a valid date."}), 400
    try:
        today = datetime.now(pytz.timezone("Asia/Kolkata")).date()
        own = stockmojo_service.vega_source() == "own"
        data = (fno_calendar if own else stockmojo_service).calendar(underlying, day, today)
    except fno_calendar.NotListed as unlisted:
        return jsonify({"status": "error", "message": str(unlisted)}), 404
    except stockmojo_service.StockMojoUnavailable as unavailable:
        return jsonify({"status": "error", "message": str(unavailable)}), 503
    except Exception:
        logger.exception("Error reading the expiry calendar")
        return jsonify(
            {
                "status": "error",
                "message": "The expiry list could not be read. The details are in the error log.",
            }
        ), 500
    return jsonify({"status": "success", "data": data}), 200
