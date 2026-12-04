"""Option Simulator endpoints for the /simulator page.

Reads local history only: no broker login is needed and no broker is called.
"""

import gzip
import json

from flask import Blueprint, jsonify, make_response, request

from limiter import limiter
from services import simulator_service as svc
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

simulator_bp = Blueprint("simulator_bp", __name__, url_prefix="/")

ACTIONS = ("calendar", "day", "charges", "margin", "sessions", "save", "load", "delete")


def _error(message, code):
    return jsonify({"status": "error", "message": message}), code


def _json(body):
    raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
    if "gzip" in (request.headers.get("Accept-Encoding") or "") and len(raw) > 2048:
        resp = make_response(gzip.compress(raw, compresslevel=5))
        resp.headers["Content-Encoding"] = "gzip"
    else:
        resp = make_response(raw)
    resp.headers["Content-Type"] = "application/json"
    resp.headers["Vary"] = "Accept-Encoding"
    return resp


@simulator_bp.route("/simulator/api", methods=["POST"])
@limiter.limit("20 per second")
@check_session_validity
def simulator_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("Send the request as JSON.", 400)
    action = data.get("action")
    if action not in ACTIONS:
        return _error("Unknown simulator request.", 400)
    try:
        if action == "calendar":
            return _json({"status": "success", "data": svc.calendar()})
        if action == "day":
            return _json({"status": "success", "data": svc.load_day(data.get("date"))})
        if action == "charges":
            fills = data.get("fills")
            if not isinstance(fills, list) or not fills or len(fills) > 50:
                return _error("Send the fills to price.", 400)
            out = [
                svc.charges_for(f.get("action"), f.get("price"), f.get("quantity"))
                for f in fills
                if isinstance(f, dict)
            ]
            return _json({"status": "success", "data": out})
        if action == "margin":
            return _json(
                {"status": "success", "data": svc.margin_for(data.get("spot"), data.get("legs"))}
            )
        if action == "sessions":
            return _json({"status": "success", "data": svc.list_sessions()})
        if action == "save":
            return _json({"status": "success", "data": svc.save_session(data)})
        if action == "load":
            return _json({"status": "success", "data": svc.load_session(str(data.get("id")))})
        svc.delete_session(str(data.get("id")))
        return _json({"status": "success"})
    except svc.SimulatorError as e:
        return _error(e.message, e.code)
    except Exception:
        logger.exception("simulator request failed")
        return _error("The simulator could not answer. Try again in a moment.", 500)
