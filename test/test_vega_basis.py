"""The rules that make OpenAlgo's vega lines the same as StockMojo's: no broker, no database."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

pytest.importorskip("opengreeks")

from services import options_store_service as store
from services import vega_analysis_service as vas
from services import vega_basis as basis

DAY = date(2026, 12, 14)
BEFORE = date(2026, 12, 11)
OPEN = vas.IST.localize(datetime(2026, 12, 14, 9, 15))
STRIKES = [float(k) for k in range(60, 145, 5)]


def frame(prices, start=OPEN):
    index = pd.DatetimeIndex([start + timedelta(minutes=i) for i in range(len(prices))])
    return pd.DataFrame({"open": prices, "close": prices}, index=index).astype(float)


@pytest.fixture(autouse=True)
def _fresh_closes():
    basis._PREVIOUS_CLOSE.clear()
    yield
    basis._PREVIOUS_CLOSE.clear()


def listed(*expiries):
    return lambda base, exchange, today: [
        {"symbol": f"{base}{e:%d%b%y}FUT".upper(), "expiry_date": e} for e in expiries
    ]


def test_a_monthly_expiry_is_priced_on_its_own_future(monkeypatch):
    monkeypatch.setattr(basis, "upcoming_futures", listed(date(2026, 12, 29), date(2027, 1, 25)))
    assert basis.same_expiry_future("PNB", "NFO", "25JAN27", DAY) == "PNB25JAN27FUT"
    assert basis.same_expiry_future("NIFTY", "NFO", "22DEC26", DAY) is None


def test_an_expired_future_is_named_only_when_the_history_holds_it(monkeypatch):
    asked = []

    def holds(symbol, exchange, day):
        asked.append((symbol, exchange, day))
        return symbol == "PNB24NOV26FUT"

    monkeypatch.setattr(store, "holds_day", holds)
    assert basis.same_expiry_future("PNB", "NFO", "24NOV26", DAY) == "PNB24NOV26FUT"
    assert basis.same_expiry_future("NIFTY", "NFO", "08DEC26", DAY) is None
    assert asked[0] == ("PNB24NOV26FUT", "NFO", date(2026, 11, 23))


@pytest.mark.parametrize(
    ("index", "mode", "expected"),
    [
        (True, "auto", 102.0),
        (True, "fixed", 100.0),
        (False, "auto", 109.0),
        (False, "fixed", 107.0),
    ],
)
def test_atm_follows_the_index_spot_and_the_stock_future(index, mode, expected):
    spot, future = pd.Series([100.0, 101.0, 102.0]), pd.Series([107.0, 108.0, 109.0])
    assert basis.atm_price(spot, future, index, mode) == expected


def test_a_stock_with_no_future_falls_back_to_its_share_price():
    assert basis.atm_price(pd.Series([100.0, 102.0]), None, False, "auto") == 102.0


def test_only_a_contract_untraded_at_the_open_starts_from_the_previous_close():
    traded, late = frame([5.0, 6.0]), frame([7.0], OPEN + timedelta(minutes=1))

    def prices(df):
        filled = basis.with_opening(df, OPEN, 9.0)
        assert filled is not None
        return list(filled["close"])

    assert basis.untraded_at_open({"A": traded, "B": late, "C": None}, OPEN) == ["B", "C"]
    assert prices(traded) == [5.0, 6.0]
    assert prices(late) == [9.0, 7.0]
    assert prices(None) == [9.0]
    assert basis.with_opening(None, OPEN, None) is None


def test_todays_previous_closes_read_the_history_then_one_quote_and_are_kept(monkeypatch):
    quoted = []

    def quotes(symbols, api_key):
        quoted.append([s["symbol"] for s in symbols])
        closes = {"B": 4.5, "C": 0}
        results = [
            {"symbol": s["symbol"], "data": {"prev_close": closes[s["symbol"]]}} for s in symbols
        ]
        return True, {"results": results}, 200

    rows = [{"timestamp": 2, "close": 3.0}, {"timestamp": 1, "close": 2.0}]
    monkeypatch.setattr(store, "holds_day", lambda s, e, d: s == "A" and d == BEFORE)
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: (True, {"data": rows}, 200))
    monkeypatch.setattr("services.quotes_service.get_multiquotes", quotes)
    ask = lambda names: basis.previous_closes(names, "NFO", DAY, DAY, "k")  # noqa: E731
    assert ask(["A", "B", "C"]) == {"A": 3.0, "B": 4.5}
    assert quoted == [["B", "C"]]
    assert ask(["A", "B"]) == {"A": 3.0, "B": 4.5}
    assert quoted == [["B", "C"]]


def test_a_past_session_never_takes_todays_quote_for_its_previous_close(monkeypatch):
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: (True, {"data": []}, 200))
    monkeypatch.setattr(
        "services.quotes_service.get_multiquotes", lambda *a, **k: pytest.fail("asked for a quote")
    )
    assert basis.previous_closes(["A"], "NFO", DAY, date(2026, 12, 22), "k") == {}


# --------------------------------------------- the rules together, in the service


def price(strike, side, future):
    """A price with time value left, so every strike's IV can be solved."""
    inside = max(future - strike, 0) if side == "CE" else max(strike - future, 0)
    # Puts carry 0.4 more, so strike + call - put is not the future itself.
    return inside + 3.0 * 0.97 ** abs(strike - future) + (0.4 if side == "PE" else 0)


class AWeekLater(datetime):
    """22-Dec-2026 at noon: 14-Dec is over and its contracts are still listed."""

    @classmethod
    def now(cls, tz=None):
        naive = datetime(2026, 12, 22, 12, 0)
        return naive if tz is None else vas.IST.localize(naive)


@pytest.fixture
def session(monkeypatch):
    """Seven minutes of a stock whose future is a strike above its share price."""
    monkeypatch.setattr(vas, "datetime", AWeekLater)
    futures = [105.0, 105.5, 106.0, 104.5, 105.5, 106.0, 105.0]
    data = {"XYZ": frame([100.0] * 5), "XYZ29DEC26FUT": frame(futures)}
    for k in STRIKES:
        for side in ("CE", "PE"):
            data[f"XYZ29DEC26{k:g}{side}"] = frame([price(k, side, f) for f in futures])

    monkeypatch.setattr(vas, "_history_df", lambda s, *a: data.get(s))
    monkeypatch.setattr(vas, "get_available_strikes", lambda *a: STRIKES)
    monkeypatch.setattr(vas, "find_near_month_futures", lambda *a: None)
    monkeypatch.setattr(basis, "upcoming_futures", listed(date(2026, 12, 29)))
    monkeypatch.setattr(store, "holds_day", lambda *a: False)
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: (True, {"data": []}, 200))
    return data


def build(interval="1m", mode="auto", expiry="29DEC26"):
    ok, body, status = vas._build_vega_analysis(
        "XYZ",
        "NSE",
        expiry,
        interval,
        "k",
        date="2026-12-14",
        strike_mode=mode,
        method="stockmojo",
    )
    assert (ok, status) == (True, 200), body
    return body["data"]


def test_a_stock_is_priced_on_its_future_to_the_end_of_the_option_session(session):
    data = build()
    assert data["atm"] == 105.0
    assert (data["priced_on"], data["price_label"]) == ("future", "Future")
    assert data["synthetic_future"] == [105.0, 105.5, 106.0, 104.5, 105.5, 106.0, 105.0]
    # The share stopped after five minutes; the options went on for two more.
    assert len(data["time"]) == len(data["ce_change"]) == 7


def test_a_strike_listed_after_that_day_is_left_out(session, monkeypatch):
    asked = []

    def listing(exchange, day):
        asked.append((exchange, day))
        return {("XYZ", date(2026, 12, 29)): frozenset(STRIKES[:-1])}

    monkeypatch.setattr("services.listed_strikes._listing", listing)
    data = build()
    assert STRIKES[-1] not in data["call_strikes"]
    assert STRIKES[-2] in data["call_strikes"]
    assert len(asked) == 1


@pytest.fixture
def expired(session, monkeypatch):
    """The same day once its contracts have left the symbol table, which names the next month's."""
    asked = []

    def listing(exchange, day):
        asked.append((exchange, day))
        return {
            ("XYZ", date(2026, 12, 29)): frozenset(STRIKES),
            ("XYZ", date(2027, 1, 25)): frozenset(STRIKES),
            ("ABC", date(2026, 12, 15)): frozenset(STRIKES),
        }

    monkeypatch.setattr("services.listed_strikes._listing", listing)
    monkeypatch.setattr(
        vas, "get_expiry_dates", lambda *a: (True, {"data": ["25-JAN-27", "23-FEB-27"]}, 200)
    )
    return asked


@pytest.mark.parametrize("expiry", ["AUTO", ""])
def test_a_past_day_is_drawn_from_the_expiry_that_was_open_then(expired, expiry):
    """1-Jan-2027: 29-Dec, an expiry day, was drawn from the 5-Jan contracts."""
    data = build(expiry=expiry)
    assert data["expiry"] == "29DEC26"
    assert data["ce_change"] == build()["ce_change"]
    assert set(expired) == {("NFO", DAY)}


def test_a_day_whose_expiry_is_not_known_is_refused_and_not_drawn_from_another(
    expired, monkeypatch
):
    monkeypatch.setattr("services.listed_strikes._listing", lambda exchange, day: None)
    ok, body, status = vas._build_vega_analysis(
        "XYZ", "NSE", "AUTO", "1m", "k", date="2026-12-14", method="stockmojo"
    )
    assert (ok, status) == (False, 503)
    assert "contract list of 14 Dec 2026 is not available now" in body["message"]


def test_today_and_a_commodity_take_the_nearest_expiry_still_listed(expired):
    today = date(2026, 12, 22)
    assert vas.automatic_expiry("XYZ", "NFO", today, today) == "25JAN27"
    assert vas.automatic_expiry("CRUDEOIL", "MCX", DAY, today) == "25JAN27"
    assert expired == []


def test_a_name_without_options_that_day_has_no_expiry(expired):
    assert vas.automatic_expiry("NEW", "NFO", DAY, date(2026, 12, 22)) is None


def test_a_day_kept_from_another_weeks_contracts_is_not_served_again(
    expired, tmp_path, monkeypatch
):
    monkeypatch.setattr(vas, "RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(vas.stockmojo_service, "vega_source", lambda: "own")
    asked = {
        "underlying": "XYZ",
        "exchange": "NSE",
        "expiry_date": "AUTO",
        "interval": "1m",
        "date": "2026-12-14",
        "strike_mode": "auto",
        "window": 2,
        "price_on": "spot",
        "method": "stockmojo",
    }
    kept = {"status": "success", "data": {"expiry": "25JAN27"}}
    vas._keep_result(vas._result_path({**asked, "rules": vas.STOCKMOJO_RULES}), kept)
    ask = lambda: vas.get_vega_analysis(**asked, api_key="k")[1]["data"]["expiry"]  # noqa: E731
    assert ask() == "29DEC26"
    monkeypatch.setattr(vas, "_build_vega_analysis", lambda **k: pytest.fail("worked out twice"))
    assert ask() == "29DEC26"


@pytest.fixture
def night(monkeypatch):
    """01:20 on 16-Dec: live means 15-Dec, else 14-Dec. {day: (ok, body, status)}"""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            naive = datetime(2026, 12, 16, 1, 20)
            return naive if tz is None else vas.IST.localize(naive)

    refused = (False, {"status": "error", "message": "none for the 15th"}, 503)
    answers = {"2026-12-15": refused, "2026-12-14": (False, {"message": "old"}, 503)}
    asked = []

    def build(api_key, **args):
        asked.append(args["date"])
        return answers[args["date"]]

    vas.fno_calendar._missing.clear()
    monkeypatch.setattr(vas, "datetime", Clock)
    monkeypatch.setattr(vas, "_load_result", lambda path: None)
    monkeypatch.setattr(vas, "_keep_result", lambda *a: None)
    monkeypatch.setattr(vas.stockmojo_service, "vega_source", lambda: "own")
    monkeypatch.setattr(vas, "_build_vega_analysis", build)
    return answers, asked


def live():
    return vas.get_vega_analysis("PNB", "NFO", "29DEC26", "1m", "k", method="stockmojo")


def drawn(day):
    return True, {"status": "success", "data": {"date": day}}, 200


def test_at_night_a_live_chart_shows_the_last_session(night):
    answers, asked = night
    answers["2026-12-15"] = drawn("2026-12-15")
    assert live()[1]["data"] == {"date": "2026-12-15", "source": "own"}
    assert asked == ["2026-12-15"]


def test_a_missing_last_session_shows_the_one_before_and_names_it(night):
    answers, asked = night
    answers["2026-12-14"] = drawn("2026-12-14")
    data = live()[1]["data"]
    assert (data["date"], data["missing_day"]) == ("2026-12-14", "2026-12-15")
    assert asked == ["2026-12-15", "2026-12-14"]
    # A page left open does not ask for the missing day again every minute.
    assert live()[1]["data"]["missing_day"] == "2026-12-15"
    assert asked[2:] == ["2026-12-14"]


def test_with_neither_session_the_first_reason_is_given(night):
    assert live()[1]["message"] == "none for the 15th"


def test_a_day_without_the_contract_is_no_reason_to_go_further_back(night):
    answers, asked = night
    answers["2026-12-15"] = (False, {"message": "not listed"}, 404)
    assert live()[2] == 404
    assert asked == ["2026-12-15"]


def test_a_day_without_a_session_is_refused_with_the_reason(session):
    def ask(day):
        return vas._build_vega_analysis(
            "XYZ", "NSE", "29DEC26", "1m", "k", date=day, method="stockmojo"
        )

    assert "closed on 13 Dec 2026" in ask("2026-12-13")[1]["message"]
    assert ask("2026-12-13")[2] == 404
    assert "has no prices yet" in ask("2099-12-14")[1]["message"]


def test_a_strike_that_opens_untraded_does_not_step_the_line_up(session, monkeypatch):
    whole = build()
    symbol = "XYZ29DEC26110CE"
    opened = float(session[symbol]["close"].iloc[0])
    session[symbol] = session[symbol].iloc[2:]
    stepped = build()
    monkeypatch.setattr(
        basis, "_last_closes", lambda symbols, *a: {s: opened for s in symbols if s == symbol}
    )
    filled = build()
    assert filled["ce_level"][0] == whole["ce_level"][0]
    assert filled["ce_change"][-1] == whole["ce_change"][-1]
    # One strike of a 100-rupee stock two weeks from expiry is worth about 0.08.
    assert 0.05 < stepped["ce_change"][-1] - whole["ce_change"][-1] < 0.1


def test_a_longer_candle_is_the_one_minute_line_at_its_last_minute(session):
    one, five = build("1m"), build("5m")
    assert five["interval"] == "5m"
    assert five["time"] == [one["time"][0], one["time"][5]]
    assert five["ce_change"] == [one["ce_change"][4], one["ce_change"][6]]
    assert five["synthetic_future"] == [105.5, 105.0]
    assert five["avg_ce_vega"] == one["avg_ce_vega"]


def test_a_past_day_kept_under_the_old_rules_is_worked_out_again(tmp_path, monkeypatch):
    monkeypatch.setattr(vas, "RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(vas.stockmojo_service, "vega_source", lambda: "own")
    built = []

    def fresh(**kw):
        built.append(kw["date"])
        return True, {"status": "success", "data": {}}, 200

    monkeypatch.setattr(vas, "_build_vega_analysis", fresh)
    ask = lambda: vas.get_vega_analysis(  # noqa: E731
        "XYZ", "NSE", "29DEC26", "1m", "k", date="2026-12-14", method="stockmojo"
    )
    monkeypatch.setattr(vas, "STOCKMOJO_RULES", 1)
    ask()
    ask()
    assert len(built) == 1
    monkeypatch.setattr(vas, "STOCKMOJO_RULES", 2)
    ask()
    assert len(built) == 2


@pytest.fixture
def broker(monkeypatch):
    """History answers by symbol: rows, or None for a refusal."""
    answers = {"TRADED": [{"timestamp": 1797219900, "close": 5.0}], "QUIET": [], "REFUSED": None}

    def history(symbol, **kwargs):
        rows = answers[symbol]
        return (True, {"data": rows}, 200) if rows is not None else (False, {}, 429)

    monkeypatch.setattr(vas, "get_history", history)
    monkeypatch.setattr("services.options_store_service.stored_history", lambda *a, **k: None)
    monkeypatch.setattr(vas, "_record_frames", lambda *a: {})
    vas._PAST_HISTORY.clear()
    return lambda names, strict: vas._history_many(
        [(n, n, "NFO") for n in names], "1m", "2026-12-14", "2026-12-14", "k", strict
    )


def test_a_refusal_that_is_allowed_is_named(broker, monkeypatch):
    monkeypatch.setattr(vas.vega_basis, "never_listed", lambda *_: False)
    broker(["TRADED"], False)  # sets nothing aside
    refused: set[str] = set()
    got = vas._history_many(
        [(n, n, "NFO") for n in ("TRADED", "QUIET", "REFUSED")],
        "1m",
        "2026-12-14",
        "2026-12-14",
        "k",
        unanswered=refused,
    )
    assert got["REFUSED"] is None and got["QUIET"] is None
    assert refused == {"REFUSED"}


def test_an_expired_contract_gone_from_the_list_is_not_waited_for(monkeypatch):
    listed = {"ABC15DEC26100CE"}
    monkeypatch.setattr("database.token_db.get_token", lambda s, _: s in listed or None)
    asked = {"ABC15DEC26100CE", "ABC15DEC26110CE"}
    assert vas._may_answer_later(asked, "NFO", "15DEC26") == ["ABC15DEC26100CE"]
    assert vas._may_answer_later(asked, "NFO", "29DEC39") == sorted(asked)


def test_a_past_day_with_a_refused_contract_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(vas, "RESULTS_DIR", str(tmp_path))
    refused = [["NIFTY15DEC2624000CE"], []]

    def build(**_):
        return True, {"status": "success", "data": {"refused_legs": refused.pop(0)}}, 200

    monkeypatch.setattr(vas, "_build_vega_analysis", build)
    for _ in range(3):  # the third is the kept one
        answer = vas.get_vega_analysis("NIFTY", "NFO", "15DEC26", "1m", "k", date="2026-12-14")
        assert answer[0]
    assert answer[1]["data"]["refused_legs"] == [] and not refused


def test_a_quiet_contract_is_not_a_refusal(broker):
    got = broker(["TRADED", "QUIET"], True)
    assert got["QUIET"] is None
    assert list(got["TRADED"]["close"]) == [5.0]


def test_a_refused_price_is_never_read_as_no_trade(broker):
    with pytest.raises(basis.PricesRefused) as refused:
        broker(["TRADED", "QUIET", "REFUSED"], True)
    assert refused.value.symbols == ("REFUSED",)
    assert broker(["REFUSED"], False) == {"REFUSED": None}


@pytest.fixture
def symbol_table(monkeypatch):
    listed = {"PNB29DEC26108CE", "PNB29DEC26139CE", "PNB29DEC26139PE"}
    monkeypatch.setattr(
        "database.token_db.get_token", lambda symbol, exchange: "1" if symbol in listed else None
    )


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("PNB29DEC26108PE", True),  # listed as a call alone
        ("PNB29DEC26139PE", False),
        ("PNB24NOV26139PE", False),  # expired: neither side is known now
        ("PNB29DEC26FUT", False),
    ],
)
def test_only_a_missing_side_of_a_listed_strike_never_existed(symbol_table, symbol, expected):
    assert basis.never_listed(symbol, "NFO") is expected


def test_a_side_never_listed_is_no_contract_and_not_a_refusal(symbol_table, monkeypatch):
    refuse = (False, {"message": "Symbol not found"}, 400)
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: refuse)
    day = ("1m", "2026-12-21", "2026-12-21", "k")
    assert vas._fetch_history("PNB29DEC26108PE", "NFO", *day) is None
    with pytest.raises(basis.PricesRefused):
        vas._fetch_history("PNB29DEC26139PE", "NFO", *day)
    # The same with the store off, where the shared call answers.
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: None)
    monkeypatch.setattr("services.strict_history.one_day", lambda *a: None)
    monkeypatch.setattr(vas, "get_history", lambda **k: refuse)
    assert vas._fetch_history("PNB29DEC26108PE", "NFO", *day) is None
    with pytest.raises(basis.PricesRefused):
        vas._fetch_history("PNB29DEC26139PE", "NFO", *day)


def test_no_previous_close_is_asked_for_a_side_never_listed(symbol_table, monkeypatch):
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: (False, {}, 400))
    got = basis.previous_closes(["PNB29DEC26108PE"], "NFO", DAY, date(2026, 12, 22), "k")
    assert got == {}


def test_a_previous_close_the_broker_refused_stops_the_chart(monkeypatch):
    monkeypatch.setattr(basis, "_last_closes", lambda *a: {})
    monkeypatch.setattr("services.quotes_service.get_multiquotes", lambda *a, **k: (False, {}, 429))
    day = date(2026, 12, 22)
    with pytest.raises(basis.PricesRefused, match="A, B, C and others"):
        basis.previous_closes(["A", "B", "C", "D"], "NFO", day, day, "k")


def test_a_past_previous_close_the_broker_refused_stops_the_chart(monkeypatch):
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: (False, {}, 429))
    with pytest.raises(basis.PricesRefused, match="prices of A,"):
        basis.previous_closes(["A"], "NFO", DAY, date(2026, 12, 22), "k")


def test_a_past_previous_close_comes_from_the_broker_when_the_store_is_off(monkeypatch):
    rows = [{"timestamp": 1, "close": 4.0}, {"timestamp": 2, "close": 4.5}]
    asked = []

    def history(**request):
        asked.append((request["start_date"], request["end_date"]))
        return True, {"data": rows}, 200

    monkeypatch.setattr(store, "stored_history", lambda *a, **k: None)
    monkeypatch.setattr("services.history_service.get_history", history)
    assert basis.previous_closes(["A"], "NFO", DAY, date(2026, 12, 22), "k") == {"A": 4.5}
    assert asked == [("2026-12-11", "2026-12-11")]


def test_a_refused_previous_close_is_no_missing_trade_when_the_store_is_off(monkeypatch):
    monkeypatch.setattr(store, "stored_history", lambda *a, **k: None)
    monkeypatch.setattr("services.strict_history.one_day", lambda *a: (False, {}, 503))
    # The shared call answers a refused request with success and no candles.
    monkeypatch.setattr(
        "services.history_service.get_history", lambda **k: (True, {"data": []}, 200)
    )
    with pytest.raises(basis.PricesRefused, match="prices of A,"):
        basis.previous_closes(["A"], "NFO", DAY, date(2026, 12, 22), "k")


def test_a_refused_strike_answers_with_the_reason_and_nothing_is_drawn(session, monkeypatch):
    def refuse(symbol, *rest):
        if symbol == "XYZ29DEC26110CE" and rest[-1] is True:
            raise basis.PricesRefused([symbol])
        return session.get(symbol)

    monkeypatch.setattr(vas, "_history_df", refuse)
    ok, body, status = vas._build_vega_analysis(
        "XYZ", "NSE", "29DEC26", "1m", "k", date="2026-12-14", method="stockmojo"
    )
    assert (ok, status) == (False, 503)
    assert "XYZ29DEC26110CE" in body["message"]
    assert "data" not in body
