"""Premium Decay and its calendar from OpenAlgo's own data: no broker, no database."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

pytest.importorskip("opengreeks")

from services import fno_calendar as cal
from services import premium_decay_service as pds
from services import vega_analysis_service as vega
from services import vega_basis
from services.stockmojo_premium_decay import CALL, PUT, DecayRequest

DAY = date(2026, 12, 14)
NOW = vega.IST.localize(datetime(2026, 12, 22, 18, 0))
OPEN = vega.IST.localize(datetime(2026, 12, 14, 9, 15))
EXPIRY = date(2026, 12, 29)


def frame(closes, first_open=None, start=0):
    index = pd.DatetimeIndex([OPEN + timedelta(minutes=start + i) for i in range(len(closes))])
    out = pd.DataFrame({"open": closes, "close": closes}, index=index).astype(float)
    if first_open is not None:
        out.iloc[0, 0] = first_open
    return out


def leg(strike, side):
    return f"PNB29DEC26{strike}{side}"


@pytest.fixture
def data(monkeypatch):
    prices = {"PNB": frame([99.0, 99.0, 99.0]), "PNB29DEC26FUT": frame([104.0, 104.0, 104.9])}
    for strike, call, put in ((100, 8.0, 3.0), (105, 5.0, 5.0), (110, 3.0, 8.0)):
        prices[leg(strike, "CE")] = frame([call, call - 1, call - 2], first_open=call + 1)
        prices[leg(strike, "PE")] = frame([put, put, put + 1])
    monkeypatch.setattr(
        vega, "_history_many", lambda wanted, *a: {key: prices.get(s) for key, s, _ in wanted}
    )
    monkeypatch.setattr(cal, "expiries", lambda *a: [EXPIRY])
    monkeypatch.setattr(cal, "strikes", lambda *a: [100.0, 105.0, 110.0])
    monkeypatch.setattr(vega_basis, "same_expiry_future", lambda *a: "PNB29DEC26FUT")
    monkeypatch.setattr(vega_basis, "previous_closes", lambda *a: {})
    monkeypatch.setattr(pds, "find_near_month_futures", lambda *a: None)
    return prices


def ask(**over):
    request = {"underlying": "pnb", "expiry": None, "day": DAY, "width": 1} | over
    return pds.premium_decay(DecayRequest(**request), NOW, "k")


def test_the_premiums_of_the_strikes_around_the_future_are_added_up(data):
    got = ask()
    # 104.9 is nearest 105, one strike either side; the share price (99) would pick 100.
    assert (got["atm"], got["range"]) == (105.0, [100.0, 110.0])
    assert got["call"] == [16.0, 13.0, 10.0]
    assert got["put"] == [16.0, 16.0, 19.0]
    assert got["first_close"] == {"2026-12-14": [16.0, 16.0]}
    assert got["day_open"] == {"2026-12-14": [19.0, 16.0]}
    assert got["future"] == [104.0, 104.0, 104.9]
    assert got["time"][0] == "2026-12-14 09:15:00"
    assert (got["live"], got["source"], got["spot"]) == (False, "own", None)


def test_a_strike_listed_after_that_day_is_left_out(data, monkeypatch):
    listing = {("PNB", EXPIRY): frozenset({100.0, 105.0})}
    monkeypatch.setattr("services.listed_strikes._listing", lambda exchange, day: listing)
    assert ask()["range"] == [100.0, 105.0]


def test_a_strike_that_opens_untraded_counts_from_the_previous_close(data, monkeypatch):
    data[leg(110, "CE")] = frame([2.0, 1.0], start=1)
    stepped = ask()
    assert stepped["call"][0] == 13.0
    asked = []

    def closes(symbols, *rest):
        asked.append(list(symbols))
        return {leg(110, "CE"): 3.5}

    monkeypatch.setattr(vega_basis, "previous_closes", closes)
    assert ask()["call"] == [16.5, 13.0, 10.0]
    assert asked == [[leg(110, "CE")]]


def test_a_weekly_centres_on_the_strikes_whose_call_and_put_are_closest(data, monkeypatch):
    monkeypatch.setattr(vega_basis, "same_expiry_future", lambda *a: None)
    del data["PNB29DEC26FUT"]
    for strike, call, put in ((100, 11.0, 1.0), (105, 6.0, 1.5), (110, 3.0, 3.5)):
        data[leg(strike, "CE")] = frame([call])
        data[leg(strike, "PE")] = frame([put])
    got = ask(width=0)
    # 110 + 3 - 3.5 = 109.5, 105 + 6 - 1.5 = 109.5, 100 + 11 - 1 = 110: the median is 109.5.
    assert got["atm"] == 110.0
    assert got["future"] == [109.5]
    assert got["call"] == [20.0]


def test_a_live_refresh_keeps_the_strikes_the_page_opened_with(data, monkeypatch):
    monkeypatch.setattr(cal, "live_session", lambda now: DAY)
    got = ask(day=None, keep=((100.0, 100.0), (CALL, PUT)))
    assert got["live"]
    assert got["strikes"] == [100.0, 100.0]
    assert got["call"] == [8.0, 7.0, 6.0]
    assert got["atm"] == 100.0


def test_the_minute_in_progress_is_added_to_every_strike(data, monkeypatch):
    asked = []

    def live(frames, interval, day, exchange, api_key):
        asked.append((interval, day, exchange))
        after = OPEN + timedelta(minutes=3)
        extra = pd.DataFrame({"close": [1.0]}, index=pd.DatetimeIndex([after]))
        return {
            key: pd.concat([held, extra]) if key[0].endswith("E") else held
            for key, held in frames.items()
        }

    monkeypatch.setattr(vega, "with_live_minute", live)
    got = ask()
    assert asked == [("1m", DAY, "NFO")]
    assert got["call"] == [16.0, 13.0, 10.0, 3.0]
    assert got["future"][-1] == 104.9


def test_a_longer_timeframe_is_the_last_minute_of_each_candle(data):
    for name, held in list(data.items()):
        # The future stays put, so the strikes do too.
        step = 0 if name.endswith("FUT") else 1
        data[name] = frame([float(held["close"].iloc[0]) + step * i for i in range(7)])
    got = ask(timeframe=5)
    assert got["time"] == ["2026-12-14 09:15:00", "2026-12-14 09:20:00"]
    assert got["call"] == [28.0, 34.0]


def test_a_session_with_no_option_price_says_so(data):
    for name in list(data):
        if name.endswith("E"):
            del data[name]
    with pytest.raises(cal.NotListed, match="No option prices for PNB"):
        ask()


# --------------------------------------------------------------- the calendar


def catalog_row(symbol, first, last):
    def noon(day):
        return int(vega.IST.localize(datetime(*day) + timedelta(hours=12)).timestamp())

    return {"symbol": symbol, "first_timestamp": noon(first), "last_timestamp": noon(last)}


@pytest.fixture
def listed(monkeypatch):
    answer = {"data": ["22-DEC-26", "29-DEC-26"]}
    monkeypatch.setattr(
        "services.expiry_service.get_expiry_dates", lambda *a, **k: (True, answer, 200)
    )
    rows = [
        catalog_row("NIFTY15DEC2625900CE", (2026, 12, 1), (2026, 12, 15)),
        catalog_row("NIFTY15DEC2626000PE", (2026, 12, 1), (2026, 12, 15)),
        catalog_row("NIFTY01DEC2625900CE", (2026, 11, 20), (2026, 12, 1)),
        catalog_row("BANKNIFTY15DEC2660000CE", (2026, 12, 1), (2026, 12, 15)),
    ]
    monkeypatch.setattr("database.historify_db.get_data_catalog", lambda: rows)
    monkeypatch.setattr(
        "services.option_symbol_service.get_available_strikes",
        lambda name, code, side, exchange: [25900.0] if code == "22DEC26" else [],
    )


def test_a_past_day_offers_the_expiry_that_was_open_then(listed):
    today = date(2026, 12, 22)
    assert cal.expiries("NIFTY", DAY, today)[0] == date(2026, 12, 15)
    assert cal.expiries("NIFTY", today, today) == [today, EXPIRY]
    assert cal.strikes("NIFTY", date(2026, 12, 15), DAY) == [25900.0, 26000.0]
    assert cal.strikes("NIFTY", today, today) == [25900.0]


def test_an_expiry_not_open_that_day_is_refused(listed):
    today = date(2026, 12, 22)
    assert cal.pick_expiry("NIFTY", None, today, today) == today
    with pytest.raises(cal.NotListed, match="15 Dec 2026"):
        cal.pick_expiry("NIFTY", date(2026, 12, 15), today, today)


def test_live_shows_the_last_session_until_today_has_a_price():
    def session(*when):
        return cal.live_session(vega.IST.localize(datetime(*when)))

    assert session(2026, 12, 22, 9, 15) == date(2026, 12, 21)
    assert session(2026, 12, 22, 9, 16) == date(2026, 12, 22)
    assert session(2026, 12, 20, 12, 0) == date(2026, 12, 18)


def test_the_calendar_steps_over_the_weekend(listed):
    got = cal.calendar("NIFTY", date(2026, 12, 18), date(2026, 12, 22))
    assert (got["prev_day"], got["next_day"]) == ("2026-12-17", "2026-12-21")
    assert got["expiries"] == ["2026-12-22", "2026-12-29"]
    assert got["days_to_expiry"] == [4, 11]
    assert cal.calendar("NIFTY", None, date(2026, 12, 22))["next_day"] is None


@pytest.mark.parametrize(
    ("clock", "latest", "following"),
    [((1, 37), "2026-12-22", None), ((9, 16), "2026-12-23", "2026-12-23")],
)
def test_historical_opens_on_a_day_that_has_begun(listed, monkeypatch, clock, latest, following):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 23, *clock, tzinfo=tz)

    monkeypatch.setattr(cal, "datetime", Clock)
    today = date(2026, 12, 23)
    assert cal.calendar("NIFTY", None, today)["latest_day"] == latest
    assert cal.calendar("NIFTY", date(2026, 12, 22), today)["next_day"] == following


def test_a_refused_strike_stops_the_chart_and_is_named(data, monkeypatch):
    refused = leg(110, "CE")

    def many(wanted, interval, start, end, api_key, strict=False):
        assert strict
        if any(s == refused for _, s, _ in wanted):
            raise vega_basis.PricesRefused([refused])
        return {key: data.get(s) for key, s, _ in wanted}

    monkeypatch.setattr(vega, "_history_many", many)
    with pytest.raises(vega_basis.PricesRefused, match=refused):
        ask()


def test_a_day_without_a_session_says_so(data):
    with pytest.raises(cal.NotListed, match="closed on 13 Dec 2026"):
        ask(day=date(2026, 12, 13))
    with pytest.raises(cal.NotListed, match="has no prices yet"):
        ask(day=NOW.date() + timedelta(days=400))


def test_contracts_with_no_price_at_the_open_are_named(data, monkeypatch):
    data[leg(110, "CE")] = frame([2.0, 1.0], start=1)
    data[leg(110, "PE")] = None
    monkeypatch.setattr(vega_basis, "previous_closes", lambda *a: {leg(110, "PE"): 8.0})
    assert ask()["unpriced"] == [leg(110, "CE")]


def test_an_index_nse_added_is_quoted_as_an_index(monkeypatch):
    listed = {("NIFTYFPI", "NSE_INDEX"), ("PNB", "NSE")}
    monkeypatch.setattr(
        "database.token_db.get_token", lambda s, e: "t" if (s, e) in listed else None
    )
    assert cal.quote_exchange("niftyfpi") == "NSE_INDEX"
    assert cal.quote_exchange("PNB") == "NSE"
    assert cal.quote_exchange("SENSEX") == "BSE_INDEX"


@pytest.fixture
def missing(data, monkeypatch):
    """01:20 on 16-Dec, with no prices for the 15th."""
    pds.fno_calendar._missing.clear()
    without = {date(2026, 12, 15)}
    read = pds._Session.read

    def answer(self, names):
        if self.day in without:
            raise vega_basis.PricesRefused(["PNB"])
        read(self, names)

    monkeypatch.setattr(pds._Session, "read", answer)
    monkeypatch.setattr(pds.vega, "with_live_minute", lambda frames, *a: frames)
    return without


NIGHT = vega.IST.localize(datetime(2026, 12, 16, 1, 20))


def test_a_live_page_at_night_shows_the_session_before_a_missing_one(missing):
    held = ((100.0,), (CALL,))
    got = pds.premium_decay(DecayRequest("PNB", None, None, width=1, keep=held), NIGHT, "k")
    assert (got["date"], got["missing_day"], got["live"]) == ("2026-12-14", "2026-12-15", True)
    assert got["call"] == [16.0, 13.0, 10.0]  # the strikes of that day, not the page's
    assert pds.fno_calendar.known_missing("PNB", date(2026, 12, 15))


def test_a_day_chosen_by_hand_is_never_swapped(missing):
    with pytest.raises(vega_basis.PricesRefused):
        pds.premium_decay(DecayRequest("PNB", None, date(2026, 12, 15)), NIGHT, "k")
    missing.add(DAY)
    with pytest.raises(vega_basis.PricesRefused):
        pds.premium_decay(DecayRequest("PNB", None, None), NIGHT, "k")
    assert not pds.fno_calendar.known_missing("PNB", date(2026, 12, 15))
