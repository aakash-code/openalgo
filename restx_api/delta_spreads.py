"""Morning Delta Spreads: the day's two delta-picked spreads, a re-pick, settings, and placing one.

One endpoint, an "action" field:
  get       today's picks; picks once if there are none yet
  repick    read the chain again now (single flight, short cool-down)
  settings  read or set the automatic 09:20 re-pick and the sell and buy deltas
            ("short_delta", default 0.55; "hedge_delta", default 0.20)
  place     place one spread (hedge first); held to the order rate limit
  positions the open credit spreads of the underlying, from the position book
  exit      close every open spread of one side, short first
  flip      exit one side, then open the other side for the same lots
  history_days  past days with stored option prices, newest first
  history   the spreads the live rules would have picked on a past day and time
            ("date" YYYY-MM-DD, "time" HH:MM, default 09:20), each replayed to 15:25
  history_download  fetch that day's expiry from the broker into Historify (Upstox or Dhan)
  history_download_status  progress of that download ("job_id")
"""

import os

from flask import jsonify, make_response, request
from flask_restx import Namespace, Resource

from database.auth_db import verify_api_key
from limiter import limiter
from services import delta_spread_history_service as past
from services import delta_spread_service as svc
from utils.logging import get_logger

API_RATE_LIMIT = os.getenv("API_RATE_LIMIT", "10 per second")
ORDER_RATE_LIMIT = os.getenv("ORDER_RATE_LIMIT", "10 per second")
ACTIONS = (
    "get",
    "repick",
    "settings",
    "place",
    "positions",
    "exit",
    "flip",
    "history_days",
    "history",
    "history_download",
    "history_download_status",
)
ORDER_ACTIONS = ("place", "exit", "flip")

api = Namespace("deltaspreads", description="Delta-picked call and put credit spreads for the day")
logger = get_logger(__name__)


def _reply(body, code):
    return make_response(jsonify(body), code)


def _error(message, code):
    return _reply({"status": "error", "message": message}, code)


def _is_place():
    body = request.get_json(silent=True)
    return isinstance(body, dict) and body.get("action") in ORDER_ACTIONS


@api.route("/", strict_slashes=False)
class DeltaSpreads(Resource):
    @limiter.limit(API_RATE_LIMIT, exempt_when=_is_place)
    @limiter.limit(ORDER_RATE_LIMIT, exempt_when=lambda: not _is_place())
    def post(self):
        """Today's delta spreads; see the module docstring for the actions."""
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _error("Send the request as JSON.", 400)
        api_key = data.get("apikey")
        if not api_key or not verify_api_key(api_key):
            return _error("Invalid openalgo apikey", 403)
        action = data.get("action") or "get"
        if action not in ACTIONS:
            return _error(f"Unknown action. Use one of {', '.join(ACTIONS)}.", 400)
        try:
            if action == "settings":
                if "repick_at_920" in data:
                    if not isinstance(data["repick_at_920"], bool):
                        return _error("Send repick_at_920 as true or false.", 400)
                    svc.set_repick_at_920(data["repick_at_920"])
                if "short_delta" in data or "hedge_delta" in data:
                    cur = svc.delta_targets()
                    svc.set_delta_targets(
                        data.get("short_delta", cur["short"]), data.get("hedge_delta", cur["hedge"])
                    )
                t = svc.delta_targets()
                return _reply(
                    {
                        "status": "success",
                        "repick_at_920": svc.repick_at_920(),
                        "short_delta": t["short"],
                        "hedge_delta": t["hedge"],
                    },
                    200,
                )
            underlying = svc.normalise_underlying(data.get("underlying"))
            if action == "history_days":
                return _reply({"status": "success", "days": past.available_days(underlying)}, 200)
            if action == "history":
                return _reply(
                    past.historical_pick(underlying, data.get("date"), data.get("time")), 200
                )
            if action == "history_download":
                return _reply(past.start_download(api_key, underlying, data.get("date")), 200)
            if action == "history_download_status":
                return _reply(past.download_status(data.get("job_id")), 200)
            if action == "positions":
                return _reply(
                    {"status": "success", "spreads": svc.open_spreads(api_key, underlying)}, 200
                )
            if action == "exit":
                return _reply(svc.exit_side(api_key, underlying, data.get("side")), 200)
            if action == "flip":
                return _reply(svc.flip_side(api_key, underlying, data.get("side")), 200)
            if action == "place":
                return _reply(
                    svc.place_pair(api_key, underlying, data.get("side"), data.get("lots", 1)), 200
                )
            cur = svc.pick(
                api_key,
                underlying,
                reason="manual" if action == "repick" else "first open",
                force=action == "repick",
            )
            t = svc.delta_targets()
            return _reply(
                {
                    **cur,
                    "repick_at_920": svc.repick_at_920(),
                    "short_delta": t["short"],
                    "hedge_delta": t["hedge"],
                },
                200,
            )
        except past.HistoryError as e:
            body = {"status": "error", "message": e.message, "missing": e.missing}
            return _reply(body, e.code)
        except svc.DeltaSpreadError as e:
            return _error(e.message, e.code)
        except Exception:
            logger.exception("deltaspreads endpoint failed")
            return _error("The spreads could not be read. Try again in a moment.", 500)
