"""The kept vega lines of past days: the page's own numbers, and never a guess."""

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from flask import Flask

pytest.importorskip("opengreeks")

import utils.session
from blueprints import vegaanalysis
from database import candle_lake
from database import vega_history as store
from services import fno_calendar, listed_strikes, minute_collector, vega_basis
from services import vega_analysis_service as vas
from services import vega_history as vh
from services import vega_history_builder as builder

DAY = date(2026, 12, 14)
EXPIRY = date(2026, 12, 29)
STRIKES = [float(k) for k in range(900, 1105, 5)]
MINUTES = 375


def at(minute, day=DAY):
    return vh.IST.localize(datetime(day.year, day.month, day.day, 9, 15)) + timedelta(
        minutes=minute
    )


QUIET = [at(m) for m in range(100, 130)]


def series(values, first=0, day=DAY):
    index = pd.DatetimeIndex([at(first + i, day) for i in range(len(values))])
    return pd.Series(np.asarray(values, dtype=float), index=index)


def option(strike, side, forward, shift=0.0):
    """A price that falls with the distance from the money, moving with the future."""
    inside = np.maximum(forward - strike if side == "CE" else strike - forward, 0)
    return np.round(inside + 20 * np.exp(-np.abs(forward - strike) / 40) + shift + 0.05, 2)


def day_prices(**changes):
    forward = 1000 + 12 * np.sin(np.arange(MINUTES) / 60)
    price = series(forward)
    legs = {
        (k, side): series(option(k, side, forward, 0.3 * np.cos(np.arange(MINUTES) / 50)))
        for k in STRIKES
        for side in ("CE", "PE")
    }
    given = {
        "underlying": "ABC",
        "exchange": "NFO",
        "day": DAY,
        "expiry": EXPIRY,
        "index": False,
        "spot": price,
        "future": price,
        "strikes": STRIKES,
        "legs": legs,
        "before": {},
    }
    return vh.DayPrices(**(given | changes))


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("VEGA_HISTORY_DIR", str(tmp_path / "vh"))


@pytest.mark.parametrize("mode", vh.MODES)
def test_the_lines_are_the_vega_pages_own(monkeypatch, tmp_path, mode):
    prices = day_prices()
    late = prices.legs | {(1050.0, "CE"): prices.legs[(1050.0, "CE")].iloc[40:]}
    prices = day_prices(legs=late, before={(1050.0, "CE"): 9.5})
    frames = {"ABC29DEC26FUT": prices.spot, "ABC": prices.spot}
    frames |= {f"ABC29DEC26{k:g}{side}": s for (k, side), s in prices.legs.items()}

    def kept(symbol, *_, **__):
        return pd.DataFrame({"open": frames[symbol], "close": frames[symbol]})

    monkeypatch.setattr(vas, "RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setattr(vas, "_history_df", kept)
    monkeypatch.setattr(vas, "_read_together", lambda *_: None)
    monkeypatch.setattr(vas, "find_near_month_futures", lambda *_: {"symbol": "ABC29DEC26FUT"})
    monkeypatch.setattr(vas, "get_available_strikes", lambda *_: STRIKES)
    monkeypatch.setattr(vas.listed_strikes, "on_day", lambda strikes, *_: strikes)
    monkeypatch.setattr(vas.fno_calendar, "require_session", lambda *_: None)
    monkeypatch.setattr(vas.fno_calendar, "quote_exchange", lambda _: "NSE")
    monkeypatch.setattr(vega_basis, "same_expiry_future", lambda *_: "ABC29DEC26FUT")
    monkeypatch.setattr(
        vega_basis, "previous_closes", lambda symbols, *_: dict.fromkeys(symbols, 9.5)
    )
    monkeypatch.setenv("VEGA_SOURCE", "own")
    ok, body, _ = vas.get_vega_analysis(
        "ABC",
        "NFO",
        "29DEC26",
        "1m",
        "key",
        date=DAY.isoformat(),
        strike_mode=mode,
        method="stockmojo",
    )
    assert ok, body
    page = body["data"]
    lines, note = vh.day_lines(prices)
    assert lines["time"].tolist() == page["time"]
    assert lines[f"ce_{mode}"].tolist() == page["ce_change"]
    assert lines[f"pe_{mode}"].tolist() == page["pe_change"]
    assert np.ptp(page["ce_change"]) > 1  # a flat line would agree with anything
    assert (note[mode]["atm"], note[mode]["ce"]) == (page["atm"], page["avg_ce_vega"])


def test_fixed_strikes_never_use_a_later_price():
    prices = day_prices()
    lines, note = vh.day_lines(prices)
    seen = 200
    odd = np.random.default_rng(1).uniform(0.8, 1.25, MINUTES - seen)

    def later_changed(s):
        return pd.Series(np.concatenate([s.to_numpy()[:seen], s.to_numpy()[seen:] * odd]), s.index)

    spot = later_changed(prices.spot)
    legs = {leg: later_changed(s) for leg, s in prices.legs.items()}
    other, _ = vh.day_lines(day_prices(spot=spot, future=spot, legs=legs))
    fixed = ["ce_fixed", "pe_fixed"]
    pd.testing.assert_frame_equal(lines[fixed][:seen], other[fixed][:seen])
    assert not lines[fixed][seen:].equals(other[fixed][seen:])


def test_a_weekly_expiry_is_priced_on_its_synthetic_future():
    _, note = vh.day_lines(day_prices(future=None, index=True))
    assert note["on"] == "synthetic"


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"index": True, "spot": series([1000.0] * 300)}, "whole session"),
        ({"index": True, "spot": series([1000.0] * 370, first=5)}, "whole session"),
        (
            {"index": True, "spot": series([1000.0] * MINUTES).drop(QUIET)},
            "gap",
        ),
        ({"unknown": frozenset({(1005.0, "CE")})}, "option prices are missing"),
        ({"legs": {}}, "No option prices"),
        ({"index": True, "strikes": STRIKES[15:26]}, "far enough"),
    ],
)
def test_a_day_with_prices_missing_is_left_out(changes, said):
    with pytest.raises(vh.Incomplete, match=said):
        vh.day_lines(day_prices(**changes))


def test_a_missing_price_outside_the_window_does_not_matter():
    lines, _ = vh.day_lines(day_prices(unknown=frozenset({(900.0, "CE"), (1100.0, "PE")})))
    assert len(lines) == MINUTES


def test_a_quiet_stock_future_is_no_gap_and_a_minute_without_any_trade_is():
    prices = day_prices()
    quiet = prices.spot.drop(QUIET)
    lines, _ = vh.day_lines(day_prices(spot=quiet, future=quiet))
    assert len(lines) == MINUTES
    legs = {leg: s.drop(QUIET) for leg, s in prices.legs.items()}
    with pytest.raises(vh.Incomplete, match="gap"):
        vh.day_lines(day_prices(spot=quiet, future=quiet, legs=legs))


def test_the_hour_of_muhurat_trading_is_a_session():
    evening = slice(at(270), at(329))
    prices = day_prices()
    spot = prices.spot[evening]
    legs = {leg: s[evening] for leg, s in prices.legs.items()}
    lines, _ = vh.day_lines(day_prices(spot=spot, future=spot, legs=legs))
    assert len(lines) == 60


def test_the_expiry_day_ends_at_the_expiry():
    lines, _ = vh.day_lines(day_prices(expiry=DAY))
    assert len(lines) == MINUTES and lines["ce_auto"].notna().any()


def keep(day, value):
    times = [int(at(m, day).timestamp()) for m in range(10)]
    lines = pd.DataFrame({c: [value + m for m in range(10)] for c in store.COLUMNS})
    lines["time"] = times
    side = {"atm": 1000.0, "low": 925.0, "high": 1075.0, "ce": 1.5, "pe": 2.5}
    return lines, {"expiry": "29DEC26", "auto": side, "fixed": side}


def test_days_are_added_replaced_and_read_back():
    first, second = date(2025, 12, 31), date(2026, 1, 1)
    for value in (0.0, 5.0):
        one, note = keep(first, value)
        store.save("M&M", {first: one}, {first: note})
    two, note = keep(second, 7.0)
    store.save("M&M", {second: two}, {second: note, date(2026, 1, 2): {"missing": "why"}})
    got = vh.history("m&m", date(2025, 12, 1), date(2026, 1, 31), "auto", 5)
    assert [d["date"] for d in got["days"]] == ["2025-12-31", "2026-01-01"]
    assert got["days"][0]["ce"] == [9.0, 14.0]  # each candle's last minute, of the second save
    assert got["days"][1]["time"] == [int(at(m, second).timestamp()) for m in (0, 5)]
    assert got["missing"] == {"2026-01-02": "why"}
    assert len(vh.history("M&M", second, second)["days"]) == 1


@pytest.mark.parametrize("minutes", [5, 1440])
def test_the_last_reading_stands_after_the_options_expired(minutes):
    lines, note = keep(DAY, 1.0)
    lines.loc[4:, store.COLUMNS[1:]] = np.nan
    lines.loc[0, store.COLUMNS[1:]] = np.nan
    store.save("ABC", {DAY: lines}, {DAY: note})
    day = vh.history("ABC", DAY, DAY, "auto", minutes)["days"][0]
    assert day["ce"][-1] == 4.0
    assert vh.history("ABC", DAY, DAY)["days"][0]["ce"][:2] == [None, 2.0]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(utils.session, "is_session_valid", lambda: True)
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(vegaanalysis.vegaanalysis_bp)
    return app.test_client()


def ask(client, **changes):
    asked = {"underlying": "ABC", "from": "2026-12-14", "to": "2026-12-14"} | changes
    return client.get("/vegaanalysis/api/history", query_string=asked)


def test_the_route_answers_kept_days(client):
    lines, note = keep(DAY, 1.0)
    store.save("ABC", {DAY: lines}, {DAY: note})
    reply = ask(client)
    assert reply.status_code == 200
    assert reply.get_json()["data"]["days"][0]["ce"] == [float(m + 1) for m in range(10)]


def test_an_underlying_with_nothing_kept_answers_no_days(client):
    assert ask(client, underlying="XYZ").get_json()["data"] == {
        "underlying": "XYZ",
        "days": [],
        "missing": {},
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"from": "2025-12-13"},
        {"from": "2026-12-15"},
        {"from": "soon"},
        {"strike_mode": "best"},
        {"minutes": "0"},
        {"minutes": "x"},
        {"underlying": "../../etc"},
        {"underlying": ""},
    ],
)
def test_the_route_refuses_what_it_cannot_answer(client, changes):
    reply = ask(client, **changes)
    assert reply.status_code == 400
    assert reply.get_json()["message"].startswith("Choose")


def test_the_longest_range_is_a_year(client):
    assert ask(client, **{"from": "2025-12-14"}).status_code == 200


def test_the_route_needs_a_login(client, monkeypatch):
    monkeypatch.setattr(utils.session, "is_session_valid", lambda: False)
    reply = client.get("/vegaanalysis/api/history", headers={"Accept": "application/json"})
    assert reply.status_code == 401


# --------------------------------------------------------- the evening run


def candles(s):
    return None if s is None else pd.DataFrame({"close": s})


@pytest.fixture
def collected(monkeypatch):
    """A finished day of ABC in the candle store; the test changes it."""
    prices = day_prices()
    now = {f"ABC29DEC26{k:g}{side}": candles(s) for (k, side), s in prices.legs.items()}
    now["ABC29DEC26FUT"] = candles(prices.spot)
    followed = list(now)
    monkeypatch.setattr(candle_lake, "minutes_of", lambda day: dict.fromkeys(followed, MINUTES))
    monkeypatch.setattr(
        minute_collector,
        "finished_day_candles",
        lambda symbols, day: {s: now[s] for s in symbols if s in now} if day == DAY else {},
    )
    monkeypatch.setattr(listed_strikes, "of_expiry", lambda *_: STRIKES)
    monkeypatch.setattr(fno_calendar, "quote_exchange", lambda _: "NSE")
    monkeypatch.setattr(builder, "_BREATHE_S", 0)
    return now


def test_a_whole_day_is_added_once(collected):
    assert builder.add_stocks(DAY, DAY, "key") == (1, 0)
    assert store.day_notes("ABC")[DAY.isoformat()]["expiry"] == "29DEC26"
    assert builder.add_stocks(DAY, DAY, "key") == (0, 0)


def test_one_stock_with_broken_data_does_not_keep_the_rest_out(collected, monkeypatch):
    others = {symbol.replace("ABC", "AAA", 1): held for symbol, held in collected.items()}
    collected.update(others)
    real = listed_strikes.of_expiry

    def of_expiry(name, *rest):
        if name == "AAA":
            raise ValueError("a strike that is not a number")
        return real(name, *rest)

    monkeypatch.setattr(listed_strikes, "of_expiry", of_expiry)
    monkeypatch.setattr(candle_lake, "minutes_of", lambda _: dict.fromkeys(collected, MINUTES))
    assert builder.add_stocks(DAY, DAY, "key") == (1, 1)
    assert "missing" not in store.day_notes("ABC")[DAY.isoformat()]


def test_a_contract_with_a_gap_waits_and_is_added_later(collected):
    held = collected.pop("ABC29DEC261000CE")
    assert builder.add_stocks(DAY, DAY, "key") == (0, 1)
    assert "missing" in store.day_notes("ABC")[DAY.isoformat()]
    collected["ABC29DEC261000CE"] = held
    assert builder.add_stocks(DAY, DAY, "key") == (1, 0)


def test_a_contract_untraded_at_the_open_starts_from_the_close_before(collected, monkeypatch):
    symbol = "ABC29DEC261050CE"
    collected[symbol] = collected[symbol].iloc[40:]
    asked = []

    def closes(symbols, exchange, session, today, key):
        asked.append(list(symbols))
        return {symbol: 9.5}

    monkeypatch.setattr(vega_basis, "previous_closes", closes)
    assert builder.add_stocks(DAY, DAY, "key") == (1, 0)
    assert asked == [[symbol]]
    kept = store.load("ABC", DAY, DAY)
    late = day_prices().legs | {(1050.0, "CE"): day_prices().legs[(1050.0, "CE")].iloc[40:]}
    expected, _ = vh.day_lines(day_prices(legs=late, before={(1050.0, "CE"): 9.5}))
    assert kept["ce_auto"].tolist() == pytest.approx(expected["ce_auto"].tolist(), abs=1e-3)


def test_an_unknown_close_before_waits(collected, monkeypatch):
    collected["ABC29DEC261050CE"] = None

    def refused(symbols, *_):
        raise vega_basis.PricesRefused(symbols)

    monkeypatch.setattr(vega_basis, "previous_closes", refused)
    assert builder.add_stocks(DAY, DAY, "key") == (0, 1)


def test_days_later_the_close_before_comes_from_the_candles_alone(collected, monkeypatch):
    symbol = "ABC29DEC261050CE"
    collected[symbol] = None
    monkeypatch.setattr(vega_basis, "previous_closes", lambda *_: pytest.fail("asked the broker"))
    later = DAY + timedelta(days=3)
    # The session before was not collected, so its closes are unknown.
    assert builder.add_stocks(DAY, later, "key") == (0, 1)
    past = candles(series([8.0, 9.5], day=DAY - timedelta(days=3)))
    now = dict(collected)
    monkeypatch.setattr(
        minute_collector,
        "finished_day_candles",
        lambda symbols, day: {s: now[s] if day == DAY else past for s in symbols if s in now},
    )
    assert builder.add_stocks(DAY, later, "key") == (1, 0)


PAGE = {
    "expiry": "29DEC26",
    "priced_on": "future",
    "call_strikes": STRIKES[20:36],
    "put_strikes": STRIKES[5:21],
    "window": 15,
    "missing_legs": [],
    "atm": 1000.0,
    "avg_ce_vega": 1.0,
    "avg_pe_vega": 1.0,
    "time": [int(at(0).timestamp())],
    "ce_change": [0.0],
    "pe_change": [0.0],
}


@pytest.mark.parametrize(("spare", "done"), [(True, (1, 0)), (False, (0, 1))])
def test_a_strike_never_followed_is_read_from_the_page(collected, monkeypatch, spare, done):
    del collected["ABC29DEC261000CE"]  # listed by the exchange, never collected
    monkeypatch.setattr(candle_lake, "minutes_of", lambda _: dict.fromkeys(collected, MINUTES))
    monkeypatch.setattr(builder.broker_allowance, "spare", lambda *_: spare)
    monkeypatch.setattr(fno_calendar, "pick_expiry", lambda *_: EXPIRY)
    monkeypatch.setattr(fno_calendar, "options_exchange", lambda _: "NFO")
    asked = []

    def page(**request):
        asked.append((request["underlying"], request["expiry_date"], request["strike_mode"]))
        return True, {"data": PAGE}, 200

    monkeypatch.setattr(vas, "get_vega_analysis", page)
    assert builder.add_stocks(DAY, DAY, "key") == done
    expected = [("ABC", "29DEC26", "auto"), ("ABC", "29DEC26", "fixed")]
    assert asked == (expected if spare else [])
    assert ("missing" in store.day_notes("ABC")[DAY.isoformat()]) is not spare


def test_a_contract_with_a_gap_is_left_to_the_gap_fill(collected, monkeypatch):
    del collected["ABC29DEC261000CE"]
    monkeypatch.setattr(builder, "add_from_page", lambda *_: pytest.fail("asked the page"))
    monkeypatch.setattr(builder.broker_allowance, "spare", lambda *_: True)
    assert builder.add_stocks(DAY, DAY, "key") == (0, 1)


def test_a_day_without_the_exchanges_strike_list_waits(collected, monkeypatch):
    monkeypatch.setattr(listed_strikes, "of_expiry", lambda *_: None)
    assert builder.add_stocks(DAY, DAY, "key") == (0, 1)


def test_an_index_page_with_a_shortened_strike_list_is_not_kept():
    short = PAGE | {"put_strikes": STRIKES[10:21]}
    with pytest.raises(vh.Incomplete):
        builder.from_page({"auto": short, "fixed": short}, index=True)
    lines, note = builder.from_page({"auto": short, "fixed": short}, index=False)
    assert (len(lines), note["fixed"]["low"]) == (1, STRIKES[10])


def test_a_second_writer_waits_its_turn(monkeypatch):
    if store.fcntl is None:
        pytest.skip("one writer only on Windows")
    monkeypatch.setattr(store, "_LOCK_WAIT_S", 0.1)
    lines, note = keep(DAY, 1.0)
    with store._alone(store._folder("ABC")), pytest.raises(BlockingIOError):
        store.save("ABC", {DAY: lines}, {DAY: note})
    store.save("ABC", {DAY: lines}, {DAY: note})


def test_todays_finished_candles_are_read_the_same_evening(monkeypatch):
    today = datetime.now(vh.IST).date()
    minutes = pd.date_range(f"{today} 09:15", periods=3, freq="min")
    rows = pd.DataFrame({"symbol": ["X"] * 3 + ["GAP"], "minute": [*minutes, minutes[0]]})
    for column in ("open", "high", "low", "close"):
        rows[column] = 5.0
    rows["volume"] = 1
    monkeypatch.setattr(candle_lake, "load_contracts", lambda *_: rows)
    monkeypatch.setattr(minute_collector, "session_minutes", lambda _: 3)
    found = minute_collector.finished_day_candles(["X", "GAP"], today)
    assert list(found) == ["X"]
    whole = found["X"]
    assert whole is not None
    assert whole["close"].tolist() == [5.0, 5.0, 5.0]
    assert minute_collector.past_day_candles(["X"], today) == {}


@pytest.fixture
def evening(monkeypatch):
    """The evening run with its two readers recorded, on Monday 14-Dec-2026."""
    done = []
    monkeypatch.delenv("VEGA_HISTORY_ENABLED", raising=False)
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: "key")
    monkeypatch.setattr(fno_calendar, "live_session", lambda _: DAY)
    monkeypatch.setattr(builder, "prev_trading_day", lambda day: day - timedelta(days=1))

    def stocks(day, *_):
        done.append(("stocks", day))
        return 0, 0

    def page(name, day, _):
        done.append((name, day))
        return True

    monkeypatch.setattr(builder, "add_stocks", stocks)
    monkeypatch.setattr(builder, "add_from_page", page)
    return done


def test_the_evening_run_adds_only_what_is_not_kept(evening):
    lines, note = keep(DAY, 1.0)
    store.save("NIFTY", {DAY: lines}, {DAY: note})
    builder.add_finished_days()
    assert [day for what, day in evening if what == "stocks"] == [
        DAY - timedelta(days=n) for n in range(builder.DAYS_BACK)
    ]
    assert ("NIFTY", DAY) not in evening
    assert ("SENSEX", DAY) in evening
    assert ("NIFTY", DAY - timedelta(days=1)) in evening


def test_the_evening_run_can_be_switched_off(evening, monkeypatch):
    monkeypatch.setenv("VEGA_HISTORY_ENABLED", "false")
    builder.add_finished_days()
    assert evening == []


def test_the_evening_run_needs_an_api_key(evening, monkeypatch):
    monkeypatch.setattr("database.auth_db.get_first_available_api_key", lambda: None)
    builder.add_finished_days()
    assert evening == []
