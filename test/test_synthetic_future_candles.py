"""An index's synthetic future: each day from its own options, and never from an old price."""

import threading
from datetime import date, datetime

import pytest
from flask import Flask

import utils.session
from blueprints import synthetic_future_chart as route
from database import historify_db
from services import synthetic_future_candles as sfc

TODAY = date(2026, 12, 17)  # a Thursday
TUESDAY, WEDNESDAY = date(2026, 12, 15), date(2026, 12, 16)
OPEN = 9 * 60 + 15


def at(day, minute):
    """The epoch second of a session's minute, counted from 09:15."""
    opened = datetime(day.year, day.month, day.day, 9, 15, tzinfo=sfc.IST)
    return int(opened.timestamp()) + minute * 60


def rows(day, prices, volume=10):
    """One-minute candles with the given (open, close), one a minute."""
    return [
        {
            "timestamp": at(day, n),
            "open": o,
            "high": max(o, c),
            "low": min(o, c),
            "close": c,
            "volume": volume,
        }
        for n, (o, c) in enumerate(prices)
    ]


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(historify_db, "HISTORIFY_DB_PATH", str(tmp_path / "candles.duckdb"))
    historify_db.init_database()
    for cache in (sfc._finished, sfc._not_held, sfc._first_prices):
        cache.clear()
    monkeypatch.setattr(sfc, "today_ist", lambda: TODAY)
    monkeypatch.setattr(sfc, "is_trading_day", lambda day: day.weekday() < 5)


@pytest.fixture
def broker(monkeypatch):
    """A broker with the candles and quotes a test gives it; what it was asked is kept."""

    class Broker:
        candles: dict = {}
        price = 25310.0
        expiry = "22DEC26"
        asked: list = []

        def history(self, symbol, exchange, interval, start, end, api_key):
            self.asked.append((symbol, start))
            found = self.candles.get((symbol, date.fromisoformat(start)), [])
            if found is None:
                return False, {"status": "error", "message": "refused"}, 500
            return True, {"status": "success", "data": found}, 200

        def quotes(self, symbol, exchange, api_key):
            self.asked.append((symbol, "quote"))
            if self.price is None:
                return False, {"status": "error", "message": "refused"}, 500
            return True, {"status": "success", "data": {"ltp": self.price}}, 200

    one = Broker()
    one.candles, one.asked = {}, []
    monkeypatch.setattr(sfc, "get_history", one.history)
    monkeypatch.setattr(sfc, "get_quotes", one.quotes)
    monkeypatch.setattr(sfc, "automatic_expiry", lambda *_: one.expiry)
    return one


def keep(symbol, exchange, candles):
    """Put one-minute candles where the evening save puts them."""
    with historify_db.get_connection() as conn:
        conn.executemany(
            "INSERT INTO market_data (symbol, exchange, interval, timestamp, open, high, low, "
            "close, volume, oi) VALUES (?, ?, '1m', ?, ?, ?, ?, ?, ?, 0)",
            [
                (symbol, exchange, c["timestamp"], c["open"], c["high"], c["low"], c["close"])
                + (c["volume"],)
                for c in candles
            ],
        )
        if not conn.execute(
            "SELECT 1 FROM data_catalog WHERE symbol = ? AND interval = '1m'", [symbol]
        ).fetchone():
            conn.execute(
                "INSERT INTO data_catalog (id, symbol, exchange, interval) VALUES "
                "((SELECT coalesce(max(id), 0) + 1 FROM data_catalog), ?, ?, '1m')",
                [symbol, exchange],
            )


def keep_pair(day, expiry, strike, call, put, volume=10):
    keep(f"NIFTY{expiry}{strike}CE", "NFO", rows(day, call, volume))
    keep(f"NIFTY{expiry}{strike}PE", "NFO", rows(day, put, volume))


def drawn(first, last, interval="1m", name="NIFTY"):
    return sfc.candles(name, interval, first, last, "key")["data"]


def test_each_past_day_is_drawn_from_its_own_expiry_and_strike(broker):
    keep("NIFTY", "NSE_INDEX", rows(TUESDAY, [(25988, 25990)]))
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25712, 25700)]))
    keep_pair(TUESDAY, "15DEC26", 26000, [(50, 55)], [(60, 62)])
    keep_pair(WEDNESDAY, "22DEC26", 25700, [(110, 108)], [(90, 95)])
    # The contract of today traded on both days too, at old prices.
    keep_pair(TUESDAY, "22DEC26", 25300, [(900, 900)], [(30, 30)])
    keep_pair(WEDNESDAY, "22DEC26", 25300, [(900, 900)], [(30, 30)])

    candles = drawn(TUESDAY, WEDNESDAY)

    assert [(c["timestamp"], c["open"], c["close"]) for c in candles] == [
        (at(TUESDAY, 0), 25990, 25993),
        (at(WEDNESDAY, 0), 25720, 25713),
    ]
    assert broker.asked == []


def test_a_minute_in_which_one_option_did_not_trade_is_left_out(broker):
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25700, 25700)] * 3))
    call = rows(WEDNESDAY, [(110, 110), (110, 110), (114, 114)])
    call[1]["volume"] = 0
    keep("NIFTY22DEC2625700CE", "NFO", call)
    keep("NIFTY22DEC2625700PE", "NFO", rows(WEDNESDAY, [(90, 90), (70, 70), (91, 91)]))
    assert [(c["timestamp"], c["close"]) for c in drawn(WEDNESDAY, WEDNESDAY)] == [
        (at(WEDNESDAY, 0), 25720),
        (at(WEDNESDAY, 2), 25723),
    ]


def test_longer_candles_take_their_wicks_and_volume_from_the_minutes(broker):
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25700, 25700)]))
    call = [(100, 100), (130, 130), (80, 80), (100, 100), (100, 105), (100, 101)]
    keep_pair(WEDNESDAY, "22DEC26", 25700, call, [(100, 100)] * 6)
    assert drawn(WEDNESDAY, WEDNESDAY, "5m") == [
        {
            "timestamp": at(WEDNESDAY, 0),
            "open": 25700,
            "high": 25730,
            "low": 25680,
            "close": 25705,
            "volume": 100,
        },
        {
            "timestamp": at(WEDNESDAY, 5),
            "open": 25700,
            "high": 25701,
            "low": 25700,
            "close": 25701,
            "volume": 20,
        },
    ]
    day = drawn(WEDNESDAY, WEDNESDAY, "D")
    # History stamps a daily candle with UTC midnight of its date.
    assert [(c["timestamp"], c["high"], c["close"]) for c in day] == [(1797379200, 25730, 25701)]


def test_hourly_candles_start_at_the_market_open(broker):
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25700, 25700)]))
    keep_pair(WEDNESDAY, "22DEC26", 25700, [(100, 100)] * 61, [(100, 100)] * 61)
    assert [c["timestamp"] for c in drawn(WEDNESDAY, WEDNESDAY, "1h")] == [
        at(WEDNESDAY, 0),
        at(WEDNESDAY, 60),
    ]


def test_candles_of_a_special_session_start_when_it_opened(broker, monkeypatch):
    """The Muhurat session of 8-Nov-2026 opened at 14:20. A candle from 14:15 is before the
    session, and the chart refuses every timeframe built from candles it cannot place."""
    muhurat = date(2026, 11, 8)
    start = 14 * 60 + 20 - OPEN
    special = {"start_ms": at(muhurat, start) * 1000, "end_ms": 0, "description": "Muhurat"}
    monkeypatch.setattr(sfc, "special_sessions", lambda _year: frozenset({muhurat}))
    monkeypatch.setattr(sfc, "get_special_session", lambda *_: special)
    monkeypatch.setattr(sfc, "is_trading_day", lambda _day: True)

    def later(prices):
        return [r | {"timestamp": r["timestamp"] + start * 60} for r in rows(muhurat, prices)]

    keep("NIFTY", "NSE_INDEX", later([(25700, 25700)]))
    keep("NIFTY10NOV2625700CE", "NFO", later([(100, 100)] * 20))
    keep("NIFTY10NOV2625700PE", "NFO", later([(100, 100)] * 20))
    assert [c["timestamp"] for c in drawn(muhurat, muhurat, "15m")] == [
        at(muhurat, start),
        at(muhurat, start + 15),
    ]


def test_the_strike_that_traded_most_near_the_money_is_drawn(broker):
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25702, 25702)]))
    keep_pair(WEDNESDAY, "22DEC26", 25700, [(100, 100)], [(100, 100)])
    keep_pair(WEDNESDAY, "22DEC26", 25750, [(75, 75)] * 3, [(124, 124)] * 3)
    assert [c["close"] for c in drawn(WEDNESDAY, WEDNESDAY)] == [25701] * 3


@pytest.mark.parametrize(
    ("expiry", "strike"),
    [
        pytest.param("29DEC26", 25700, id="only a later expiry is held"),
        pytest.param("22DEC26", 25200, id="only a strike far from the money is held"),
    ],
)
def test_a_day_without_its_own_contracts_is_left_out(broker, monkeypatch, expiry, strike):
    monkeypatch.setattr(sfc, "ASKED_DAYS", 0)
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25700, 25700)]))
    keep_pair(WEDNESDAY, expiry, strike, [(100, 100)], [(100, 100)])
    assert drawn(WEDNESDAY, WEDNESDAY) == []


def test_a_day_that_is_not_held_is_looked_for_again_later(broker, monkeypatch):
    monkeypatch.setattr(sfc, "ASKED_DAYS", 0)
    assert drawn(WEDNESDAY, WEDNESDAY) == []
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25700, 25700)]))
    keep_pair(WEDNESDAY, "22DEC26", 25700, [(100, 100)], [(100, 100)])
    sfc._not_held.clear()  # its ten minutes are over
    assert [c["close"] for c in drawn(WEDNESDAY, WEDNESDAY)] == [25700]


def test_a_recent_day_that_is_not_kept_is_asked_of_the_broker(broker):
    broker.candles = {
        ("NIFTY", WEDNESDAY): rows(WEDNESDAY, [(25712, 25700)]),
        ("NIFTY22DEC2625700CE", WEDNESDAY): rows(WEDNESDAY, [(110, 108)]),
        ("NIFTY22DEC2625700PE", WEDNESDAY): rows(WEDNESDAY, [(90, 95)]),
        # Tuesday is refused, which must not take Wednesday with it.
        ("NIFTY", TUESDAY): None,
    }
    assert [c["close"] for c in drawn(TUESDAY, WEDNESDAY)] == [25713]


def test_today_comes_from_the_broker_with_the_contracts_of_the_live_price(broker):
    broker.candles = {
        ("NIFTY", TODAY): rows(TODAY, [(25312, 25350)]),
        ("NIFTY22DEC2625300CE", TODAY): rows(TODAY, [(120, 125), (125, 131)]),
        ("NIFTY22DEC2625300PE", TODAY): rows(TODAY, [(100, 99)]),
    }
    answer = sfc.candles("NIFTY", "1m", TODAY, TODAY, "key")
    assert [(c["open"], c["close"]) for c in answer["data"]] == [(25320, 25326)]
    assert answer["contracts"] == {
        "exchange": "NFO",
        "expiry": "22DEC26",
        "strike": 25300,
        "call": "NIFTY22DEC2625300CE",
        "put": "NIFTY22DEC2625300PE",
    }


def test_before_the_open_the_strike_follows_the_last_price(broker):
    broker.price = 25480.0
    answer = sfc.candles("NIFTY", "1m", TODAY, TODAY, "key")
    assert answer["data"] == []
    assert answer["contracts"]["strike"] == 25500


def test_a_price_the_broker_did_not_send_is_said_and_never_guessed(broker):
    broker.candles = {("NIFTY", TODAY): rows(TODAY, [(25312, 25350)])}
    broker.candles[("NIFTY22DEC2625300CE", TODAY)] = None
    with pytest.raises(sfc.NotAvailable, match="did not send the prices of NIFTY22DEC2625300CE"):
        drawn(TODAY, TODAY)


@pytest.mark.parametrize("sent", [None, 0, float("nan")])
def test_a_missing_index_price_is_said_and_never_guessed(broker, sent):
    broker.price = sent
    with pytest.raises(sfc.NotAvailable, match="did not send the price of NIFTY"):
        drawn(TODAY, TODAY)


def test_no_listed_options_says_to_log_in(broker):
    broker.expiry = None
    with pytest.raises(sfc.NotAvailable, match="Log in to your broker"):
        drawn(TODAY, TODAY)


@pytest.mark.parametrize(
    ("name", "interval", "first"),
    [
        ("RELIANCE", "5m", TUESDAY),
        ("NIFTY' OR 1=1", "5m", TUESDAY),
        ("NIFTY", "0m", TUESDAY),
        ("NIFTY", "5s", TUESDAY),
        ("NIFTY", "24h", TUESDAY),
        ("NIFTY", "W", TUESDAY),
        ("NIFTY", "5m", date(2026, 12, 18)),
        ("NIFTY", "D", date(2001, 1, 1)),
    ],
)
def test_what_cannot_be_served_is_refused(broker, name, interval, first):
    with pytest.raises(ValueError, match="Choose"):
        drawn(first, TODAY, interval, name)
    assert broker.asked == []


def test_two_charts_opened_together_read_a_day_once(broker, monkeypatch):
    """The second waits for the first; without that, both read the whole store."""
    reads, together, kept = [], threading.Event(), sfc._kept

    def slow(index, days):
        reads.append(days)
        if len(reads) > 1:
            together.set()
        together.wait(0.5)  # the time in which a second read would show itself
        return kept(index, days)

    monkeypatch.setattr(sfc, "_kept", slow)
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25700, 25700)]))
    keep_pair(WEDNESDAY, "22DEC26", 25700, [(100, 100)], [(100, 100)])
    answers = []
    charts = [
        threading.Thread(target=lambda: answers.append(drawn(WEDNESDAY, WEDNESDAY)))
        for _ in range(2)
    ]
    for one in charts:
        one.start()
    for one in charts:
        one.join(30)
    assert [[c["close"] for c in answer] for answer in answers] == [[25700], [25700]]
    assert reads == [[WEDNESDAY]]


# ------------------------------------------------------------------ the route


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(utils.session, "is_session_valid", lambda: True)
    monkeypatch.setattr(route, "get_api_key_for_tradingview", lambda _user: "key")
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test", TESTING=True)
    app.register_blueprint(route.synthetic_future_chart_bp)
    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = "trader"
    return client


ADDRESS = "/charts/api/synthetic?underlying=NIFTY&interval=5m&from=2026-12-15&to=2026-12-16"


def test_the_route_answers_with_candles(client, broker):
    keep("NIFTY", "NSE_INDEX", rows(WEDNESDAY, [(25700, 25700)]))
    keep_pair(WEDNESDAY, "22DEC26", 25700, [(100, 100)], [(100, 100)])
    answer = client.get(ADDRESS)
    assert answer.status_code == 200
    assert answer.json["status"] == "success"
    assert [c["close"] for c in answer.json["data"]] == [25700]
    assert answer.json["contracts"] is None


@pytest.mark.parametrize(
    ("raises", "status", "says"),
    [
        (ValueError("Choose one of NIFTY."), 400, "Choose one of NIFTY."),
        (sfc.NotAvailable("Your broker did not answer."), 503, "Your broker did not answer."),
        (RuntimeError("secret detail"), 500, "The details are in the error log."),
    ],
)
def test_the_route_says_why_it_has_no_candles(client, monkeypatch, raises, status, says):
    def refuse(*_):
        raise raises

    monkeypatch.setattr(route, "candles", refuse)
    answer = client.get(ADDRESS)
    assert answer.status_code == status
    assert answer.json["status"] == "error"
    assert says in answer.json["message"]
    assert "secret" not in answer.json["message"]


def test_the_route_refuses_bad_dates_and_a_missing_key(client, monkeypatch):
    assert client.get("/charts/api/synthetic?underlying=NIFTY&interval=5m").status_code == 400
    monkeypatch.setattr(route, "get_api_key_for_tradingview", lambda _user: None)
    answer = client.get(ADDRESS)
    assert answer.status_code == 401
    assert "API key" in answer.json["message"]


def test_the_route_needs_a_signed_in_trader(client, monkeypatch):
    monkeypatch.setattr(utils.session, "is_session_valid", lambda: False)
    answer = client.get(ADDRESS, headers={"Accept": "application/json"})
    assert answer.status_code == 401
