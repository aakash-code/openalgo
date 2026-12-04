"""Morning Delta Spreads: the day's two delta-picked spreads, a re-pick, and placing one."""

import os

from flask import jsonify, make_response, request
from flask_restx import Namespace, Resource

from database.auth_db import get_auth_token_broker
from limiter import limiter
from services import delta_spread_service as svc
from utils.logging import get_logger

API_RATE_LIMIT = os.getenv("API_RATE_LIMIT", "10 per second")
api = Namespace("deltaspreads", description="Delta-picked call and put credit spreads for the day")
logger = get_logger(__name__)


def _reply(body, code):
    return make_response(jsonify(body), code)


@api.route("/", strict_slashes=False)
class DeltaSpreads(Resource):
    @limiter.limit(API_RATE_LIMIT)
    def post(self):
        """action: "get" (default; picks once if today has no pick), "repick", "place", "settings"."""
        try:
            data = request.json or {}
            api_key = data.get("apikey")
            if not api_key or get_auth_token_broker(api_key, include_feed_token=False)[0] is None:
                return _reply({"status": "error", "message": "Invalid openalgo apikey"}, 403)
            underlying = str(data.get("underlying") or "NIFTY").upper()
            action = data.get("action") or "get"
            if action == "settings":
                if "repick_at_920" in data:
                    svc.set_repick_at_920(bool(data["repick_at_920"]))
                return _reply({"status": "success", "repick_at_920": svc.repick_at_920()}, 200)
            if action == "place":
                side = str(data.get("side") or "").upper()
                if side not in ("CE", "PE"):
                    return _reply({"status": "error", "message": "Side must be CE or PE."}, 400)
                ok, body, code = svc.place_pair(
                    api_key, underlying, side, int(data.get("lots") or 1)
                )
                return _reply(body, code)
            cur = None if action == "repick" else svc.todays(underlying)
            if cur is None:
                ok, cur, code = svc.pick(
                    api_key, underlying, reason="manual" if action == "repick" else "first open"
                )
                if not ok:
                    return _reply(cur, code)
            return _reply({**cur, "repick_at_920": svc.repick_at_920()}, 200)
        except Exception:
            logger.exception("deltaspreads endpoint failed")
            return _reply(
                {
                    "status": "error",
                    "message": "The spreads could not be read. Try again in a moment.",
                },
                500,
            )
