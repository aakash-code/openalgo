"""
Writer Flow API: what option writers did at each strike through the day.

    GET /writerflow/api/sessions   underlyings and expiries recorded, newest day first
    GET /writerflow/api/flow       the day read strike by strike, for the page and the chart
    GET /writerflow/api/read       the market read: who leads, futures, levels, volatility
    GET/POST /writerflow/api/read/settings   its switches (read, Telegram, sound)
    GET /writerflow/api/oichange   call and put open interest added on each candle, past days too

Reads only db/oi_flow.duckdb, which the OI Flow recorder fills; it makes no
broker call of its own, so opening the page costs the broker nothing. The chart
also sends its own exchange, and an underlying it shows that is not being
recorded is handed to the recorder to start (request_recording), which does its
broker work on the recorder's thread, never in this request. Answers
are built once per recorded write and shared (services/writer_flow_service.py),
and sent gzipped to a browser that accepts it.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, jsonify, request

from database.oi_flow_db import EXPIRY_RE, UNDERLYING_RE, available_sessions
from services.oi_flow_recorder_service import (
    IST,
    on_demand_state,
    recorded_underlyings,
    request_recording,
    within_session,
)
from services.tick_trade_flow import read_trades_default
from services.writer_flow_service import STEPS, FlowView, flow_answer, recorder_enabled
from utils.logging import get_logger
from utils.session import check_session_validity
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

writer_flow_bp = Blueprint("writer_flow_bp", __name__, url_prefix="/")

_TRUE = ("1", "true", "yes")


def _trades_wanted(value: str | None) -> bool:
    """`trades=on|off` from the request, else WRITER_FLOW_READ_TRADES."""
    text = (value or "").strip().lower()
    if text in ("on", *_TRUE):
        return True
    if text in ("off", "0", "false", "no"):
        return False
    return read_trades_default()


_CHART_EXCHANGES = ("NFO", "BFO", "MCX", "NSE", "BSE", "NSE_INDEX", "BSE_INDEX")


def _recording_message(underlying: str, state: str | None) -> str | None:
    """What to tell a trader whose chart shows an underlying with nothing recorded."""
    return {
        "started": f"Started recording {underlying}. Today's earlier minutes are being "
        "filled from history; the chart fills in by itself within a few minutes.",
        "recording": f"Recording {underlying}. It shows once its market is open and the "
        "first minutes are in; earlier minutes are filled from history.",
        "full": f"Writer Flow is already recording the most charted underlyings it is "
        f"allowed to. Close another chart's Writer Flow, or raise OI_FLOW_ON_DEMAND_MAX "
        f"in .env and restart, to record {underlying}.",
        "no_options": f"{underlying} has no options listed, so there are no writers to show.",
        "unknown": f"{underlying} was not found in the master contract, so it cannot be "
        "recorded. Check the symbol, or download the master contract again.",
    }.get(state or "")


def _hhmm(t: datetime) -> str:
    return t.strftime("%H:%M")


@writer_flow_bp.route("/writerflow/api/sessions", methods=["GET"])
@check_session_validity
def sessions():
    try:
        rows = available_sessions()
        now = datetime.now(IST)
        trading = {name for name, venue in recorded_underlyings() if within_session(now, venue)}
        return jsonify(
            {
                "status": "success",
                "recorder_enabled": recorder_enabled(),
                "sessions": [
                    {
                        **r,
                        "trade_date": r["trade_date"].isoformat(),
                        "last_sample": _hhmm(r["last_sample"]),
                        # Whether its market is open now: MCX trades long after NSE.
                        "live": r["trade_date"] == now.date() and r["underlying"] in trading,
                    }
                    for r in rows
                ],
            }
        )
    except Exception:
        logger.exception("Writer Flow: listing recorded sessions failed")
        return jsonify(
            {
                "status": "error",
                "message": "Could not read the Writer Flow record. Try again in a moment.",
            }
        ), 500


@writer_flow_bp.route("/writerflow/api/flow", methods=["GET"])
@check_session_validity
def flow():
    underlying = (request.args.get("underlying") or "").strip().upper()
    expiry = (request.args.get("expiry") or "").strip().upper()
    day_text = (request.args.get("date") or "").strip()
    step_text = (request.args.get("step") or "auto").strip().lower()
    if not UNDERLYING_RE.match(underlying):
        return jsonify({"status": "error", "message": "Choose an underlying, such as NIFTY."}), 400
    if expiry and not EXPIRY_RE.match(expiry):
        return jsonify({"status": "error", "message": "The expiry should look like 19OCT26."}), 400
    if step_text not in STEPS:
        return jsonify(
            {"status": "error", "message": "The step can be Auto, 1, 3 or 5 minutes."}
        ), 400
    try:
        day = date.fromisoformat(day_text) if day_text else None
        noise_pct = float(request.args.get("noise_pct", 0.5))
        noise_lots = int(request.args.get("noise_lots", 5))
        quiet = float(request.args.get("quiet_minutes", 5.0))
    except ValueError:
        return jsonify({"status": "error", "message": "One of the settings is not a number."}), 400
    if not (0 <= noise_pct <= 50 and 0 <= noise_lots <= 10000 and 1 <= quiet <= 60):
        return jsonify({"status": "error", "message": "One of the settings is out of range."}), 400

    read = (request.args.get("read") or "net").strip().lower()
    view = FlowView(
        underlying=underlying,
        expiry=expiry,
        day=day,
        step=step_text,
        noise_pct=noise_pct,
        noise_lots=noise_lots,
        quiet_minutes=quiet,
        all_strikes=(request.args.get("all_strikes") or "").strip().lower() in _TRUE,
        lite=(request.args.get("lite") or "").strip().lower() in _TRUE,
        net=read != "raw",
        # "trades": sides from the trades, the index's own move taken out of the lean.
        trades=True if read == "trades" else _trades_wanted(request.args.get("trades")),
        index_out=read == "trades",
    )
    try:
        built = flow_answer(view)
    except Exception:
        logger.exception(f"Writer Flow: reading {underlying} failed")
        return jsonify(
            {
                "status": "error",
                "message": "Could not read the Writer Flow record. Try again in a moment.",
            }
        ), 500

    # Only the chart sends its exchange, and only for today: the page and a
    # past day read what is recorded and start nothing.
    chart_exchange = (request.args.get("exchange") or "").strip().upper()
    # A past day nobody recorded: Load Past Sessions on a chart asks for it to
    # be rebuilt from broker history (rebuild=1), in the background.
    from services.oi_flow_recorder_service import past_day_rebuilding

    # A day being rebuilt fills in contract by contract: answer "rebuilding"
    # until it is all in, or a chart would keep the half-built day for good.
    if day and past_day_rebuilding(underlying, day):
        return jsonify(
            {
                "status": "empty",
                "message": f"Rebuilding {day:%d %b} from broker history, a few minutes.",
                "rebuilding": True,
            }
        )
    if (
        built.empty
        and day
        and day < datetime.now(ZoneInfo("Asia/Kolkata")).date()
        and not expiry
        and (request.args.get("rebuild") or "") in _TRUE
    ):
        from services.oi_flow_recorder_service import rebuild_past_day

        past = rebuild_past_day(underlying, chart_exchange, day)
        words = {
            "rebuilding": f"Rebuilding {day:%d %b} from broker history, a few minutes.",
            "empty": f"{day:%d %b} could not be rebuilt: the broker has no history for those contracts.",
            "closed": f"No session on {day:%d %b}.",
            "too_old": f"{day:%d %b} is too far back to rebuild.",
            "unknown": f"{underlying} has no options to rebuild.",
        }
        if past in words:
            return jsonify(
                {"status": "empty", "message": words[past], "rebuilding": past == "rebuilding"}
            )
    state = None
    if chart_exchange in _CHART_EXCHANGES and not day and not expiry:
        state = request_recording(underlying, chart_exchange)
    elif built.empty:
        state = on_demand_state(underlying)
    message = _recording_message(underlying, state) if built.empty else None
    if message:
        return jsonify(
            {
                "status": "empty",
                "message": message,
                "recording": state in ("started", "recording"),
                "recorder_enabled": recorder_enabled(),
            }
        )

    zipped = "gzip" in (request.headers.get("Accept-Encoding") or "").lower()
    response = Response(
        built.gzipped if zipped else built.body, status=built.status, mimetype="application/json"
    )
    if zipped:
        response.headers["Content-Encoding"] = "gzip"
    response.headers["Vary"] = "Accept-Encoding"
    return response


@writer_flow_bp.route("/writerflow/api/levels", methods=["GET"])
@check_session_validity
def levels():
    """Support and resistance zones from the record, for the chart's Option levels overlay."""
    from services.oi_levels_service import LevelsView, levels_answer

    underlying = (request.args.get("underlying") or "").strip().upper()
    expiry = (request.args.get("expiry") or "").strip().upper()
    day_text = (request.args.get("date") or "").strip()
    if not UNDERLYING_RE.match(underlying):
        return jsonify({"status": "error", "message": "Choose an underlying, such as NIFTY."}), 400
    if expiry and not EXPIRY_RE.match(expiry):
        return jsonify({"status": "error", "message": "The expiry should look like 19OCT26."}), 400
    try:
        day = date.fromisoformat(day_text) if day_text else None
    except ValueError:
        return jsonify({"status": "error", "message": "The date should look like 2026-10-21."}), 400
    try:
        built = levels_answer(LevelsView(underlying=underlying, day=day, expiry=expiry or None))
    except Exception:
        logger.exception(f"Option levels: reading {underlying} failed")
        return jsonify(
            {
                "status": "error",
                "message": "Could not read the option levels. Try again in a moment.",
            }
        ), 500
    zipped = "gzip" in (request.headers.get("Accept-Encoding") or "").lower()
    response = Response(
        built.gzipped if zipped else built.body, status=built.status, mimetype="application/json"
    )
    if zipped:
        response.headers["Content-Encoding"] = "gzip"
    response.headers["Vary"] = "Accept-Encoding"
    return response


@writer_flow_bp.route("/writerflow/api/read", methods=["GET"])
@check_session_validity
def market_read():
    from services import market_read_service as mr
    from services.writer_flow_service import _on_builder

    day_text = (request.args.get("date") or "").strip()
    try:
        day = date.fromisoformat(day_text) if day_text else datetime.now(mr.IST).date()
    except ValueError:
        return jsonify({"status": "error", "message": "The date should look like 2026-10-21."}), 400
    try:
        read = mr.latest(day)
        if read is None:
            # Built on the Writer Flow builder thread: a whole day takes tens of
            # milliseconds of CPU, which must not hold a request worker.
            read = _on_builder(mr.compute, day)
    except Exception:
        logger.exception("Market read: reading the day failed")
        return jsonify(
            {"status": "error", "message": "Could not read the market. Try again in a moment."}
        ), 500
    if read is None:
        return jsonify(
            {
                "status": "empty",
                "message": f"Nothing recorded for {mr.main_underlying()} on this day yet. "
                "The read starts with the first minutes the Writer Flow recorder stores.",
                "recorder_enabled": recorder_enabled(),
                "settings": mr.settings(),
            }
        )
    return jsonify({"status": "success", **mr.read_json(read), "settings": mr.settings()})


@writer_flow_bp.route("/writerflow/api/read/settings", methods=["GET", "POST"])
@check_session_validity
def market_read_settings():
    from services import market_read_service as mr

    if request.method == "GET":
        return jsonify({"status": "success", "settings": mr.settings()})
    body = request.get_json(silent=True)
    changes = {k: v for k, v in body.items() if k in mr.SETTINGS} if isinstance(body, dict) else {}
    if not changes or any(not isinstance(v, bool) for v in changes.values()):
        return jsonify(
            {"status": "error", "message": "Turn the read, Telegram or sound on or off."}
        ), 400
    try:
        return jsonify({"status": "success", "settings": mr.update_settings(changes)})
    except Exception:
        logger.exception("Market read: saving the switches failed")
        return jsonify(
            {"status": "error", "message": "Could not save the setting. Try again in a moment."}
        ), 500


# Answers per (view, record generation): built once per recorded minute,
# however many charts ask. Bounded: a handful of underlyings and ranges.
_smart_oi_answers = LockedTTLCache(maxsize=32, ttl=300)


@writer_flow_bp.route("/writerflow/api/smartoi", methods=["GET"])
@check_session_validity
def smart_oi():
    """Call and put open interest totals over a strike window, for the chart's Smart OI study."""
    from database.oi_flow_db import generation
    from services.smart_oi_service import MAX_STRIKES, SmartOiView, smart_oi_json

    underlying = (request.args.get("underlying") or "").strip().upper()
    day_text = (request.args.get("date") or "").strip()
    if not UNDERLYING_RE.match(underlying):
        return jsonify({"status": "error", "message": "Choose an underlying, such as NIFTY."}), 400
    try:
        strikes = max(1, min(MAX_STRIKES, int(request.args.get("strikes") or 15)))
    except ValueError:
        return jsonify(
            {"status": "error", "message": "Strikes should be a number, such as 15."}
        ), 400
    try:
        day = date.fromisoformat(day_text) if day_text else None
    except ValueError:
        return jsonify({"status": "error", "message": "The date should look like 2026-10-21."}), 400
    view = SmartOiView(underlying=underlying, strikes=strikes, day=day)
    key = (view, generation(underlying))
    body = _smart_oi_answers.get(key)
    if body is None:
        try:
            body = smart_oi_json(view)
        except Exception:
            logger.exception(f"Smart OI: reading {underlying} failed")
            return jsonify(
                {"status": "error", "message": "Could not read Smart OI. Try again in a moment."}
            ), 500
        _smart_oi_answers[key] = body
    return Response(body, status=200, mimetype="application/json")


@writer_flow_bp.route("/writerflow/api/smartoi/live", methods=["GET"])
@check_session_validity
def smart_oi_live():
    """The minute in progress for the chart's Smart OI study, from the live option book.

    No broker call when the feed holds the window: the chart asks every few
    seconds so its last bar moves with the market.
    """
    from database.oi_flow_db import generation
    from services.smart_oi_service import MAX_STRIKES, SmartOiView, live_point, smart_oi_json

    underlying = (request.args.get("underlying") or "").strip().upper()
    if not UNDERLYING_RE.match(underlying):
        return jsonify({"status": "error", "message": "Choose an underlying, such as NIFTY."}), 400
    try:
        strikes = max(1, min(MAX_STRIKES, int(request.args.get("strikes") or 15)))
    except ValueError:
        return jsonify(
            {"status": "error", "message": "Strikes should be a number, such as 15."}
        ), 400
    view = SmartOiView(underlying=underlying, strikes=strikes)
    # The day's answer sets what the live minute is measured against; built
    # once per recorded minute and shared, as the main route does.
    key = (view, generation(underlying))
    if _smart_oi_answers.get(key) is None:
        try:
            _smart_oi_answers[key] = smart_oi_json(view)
        except Exception:
            logger.exception(f"Smart OI: reading {underlying} failed")
            return jsonify(
                {"status": "error", "message": "Could not read Smart OI. Try again in a moment."}
            ), 500
    try:
        return jsonify(live_point(view))
    except Exception:
        logger.exception(f"Smart OI: the live minute for {underlying} failed")
        return jsonify(
            {"status": "error", "message": "The live minute is not available right now."}
        ), 500


@writer_flow_bp.route("/writerflow/api/broker-calls", methods=["GET"])
@check_session_validity
def broker_calls():
    """How many broker calls our own option tools made, by caller, and the live book's state."""
    from services.live_option_book import get_book
    from utils import broker_call_stats

    return jsonify(
        {"status": "success", "calls": broker_call_stats.snapshot(), "book": get_book().health()}
    )


def _whole_numbers(text: str, low: int, high: int) -> tuple[int, ...]:
    """The numbers of a comma list, each within bounds.

    Raises:
        ValueError: one is not a whole number, or outside them.
    """
    found = tuple(dict.fromkeys(int(part) for part in text.split(",") if part.strip()))
    if any(not low <= n <= high for n in found):
        raise ValueError("out of bounds")
    return found


@writer_flow_bp.route("/writerflow/api/oichange", methods=["GET"])
@check_session_validity
def oi_change():
    """Call and put open interest added or closed since each day's start, many days in one answer."""
    from services import oi_change as calc
    from services.oi_change_days import answer

    args = request.args
    try:
        ask = calc.Ask(
            underlying=args.get("underlying", "").strip().upper(),
            first=date.fromisoformat(args.get("from", "")),
            last=date.fromisoformat(args.get("to", "")),
            ranks=_whole_numbers(args.get("expiries", "1"), 1, calc.MOST_EXPIRIES),
            window=int(args.get("strikes", "0")),
            calls=_whole_numbers(args.get("calls", ""), 1, 1_000_000),
            puts=_whole_numbers(args.get("puts", ""), 1, 1_000_000),
            minutes=int(args.get("minutes", "1")),
        )
    except ValueError:
        return jsonify(
            {"status": "error", "message": "Choose valid dates, expiries, strikes and a timeframe."}
        ), 400
    if not UNDERLYING_RE.match(ask.underlying):
        return jsonify({"status": "error", "message": "Choose an underlying, such as NIFTY."}), 400
    if ask.window not in calc.WINDOWS or not 1 <= ask.minutes <= 1440 or not ask.ranks:
        return jsonify(
            {
                "status": "error",
                "message": "Choose at least one expiry, and All, 15, 10 or 5 strikes.",
            }
        ), 400
    most = calc.MOST_DAYS_CUSTOM if ask.custom else calc.MOST_DAYS
    if not 0 <= (ask.last - ask.first).days < most:
        return jsonify(
            {"status": "error", "message": f"Choose at most {most} days at a time."}
        ), 400
    try:
        data = answer(ask, datetime.now(ZoneInfo("Asia/Kolkata")).date())
    except Exception:
        logger.exception(f"OI Change: reading {ask.underlying} failed")
        return jsonify(
            {"status": "error", "message": "Could not read OI Change. Try again in a moment."}
        ), 500
    return jsonify({"status": "success", "data": data}), 200
