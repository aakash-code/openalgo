"""StockMojo's vega lines: the lookups, the answer's shape, the login and every refusal.

No request leaves the test: the shared HTTP client is replaced by a fake that
records what it was sent and answers what each test gives it.
"""

import json
import os
import math
from datetime import date, datetime
from typing import Any

import httpx
import pytest
import pytz

from services import stockmojo_service as sm

IST = pytz.timezone("Asia/Kolkata")
TODAY = date(2026, 12, 21)

SYMBOLS = {
    "g": [
        [1, "NIFTY 50", "NIFTY", True, 65, "2023-01-02", "2026-12-21"],
        [191, "RELIANCE INDUSTRIES", "RELIANCE", False, 500, "2026-12-16", "2026-12-21"],
        "junk",
    ],
    # Every expiry, expired ones too: NIFTY's 15 Dec weekly (8) is no longer listed now.
    "k": {
        "1": {"8": "2026-12-15", "9": "2026-12-22", "11": "2026-12-29"},
        "191": {"48": "2026-12-29", "49": "2027-01-25"},
    },
    # The expiries open on each day.
    "h": {
        "2026-12-15": {"1": [8, 9, 11], "191": [48, 49]},
        "2026-12-16": {"1": [9, 11], "191": [48, 49]},
        "2026-12-18": {"1": [9, 11], "191": [48, 49]},
    },
    # Trading days: 19 and 20 Dec are a weekend.
    "e": ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"],
}
INSTRUMENTS = {
    "k": {
        "1": {"11": "2026-12-29", "9": "2026-12-22"},
        "191": {"48": "2026-12-29", "49": "2027-01-25", "x": "not a date"},
    }
}


def _minutes(day, n):
    return [f"{day} 09:{15 + i:02d}:00" for i in range(n)]


def _answer(day="2026-12-21", n=12, **extra):
    body = {
        "atm": 1240,
        "src": "fut",
        "t": _minutes(day, n),
        "cv": [round(0.1 * i, 2) for i in range(n)],
        "pv": [round(-0.2 * i, 2) for i in range(n)],
        "f": [1246.0 + i for i in range(n)],
        "ac": 4.89,
        "ap": 4.35,
    }
    body.update(extra)
    return body


class FakeClient:
    def __init__(self):
        self.sent: list[dict[str, Any]] = []
        self.answers: list[tuple[int, Any]] = []
        self.auth_path: Any = None

    def _reply(self, method, url, **kwargs):
        self.sent.append({"method": method, "url": url, **kwargs})
        body: Any
        if url.endswith("/symbols"):
            status, body = 200, SYMBOLS
        elif url.endswith("/instruments"):
            status, body = 200, INSTRUMENTS
        else:
            status, body = self.answers.pop(0)
        if isinstance(body, Exception):
            raise body
        if isinstance(body, bytes):
            return httpx.Response(status, content=body, request=httpx.Request(method, url))
        return httpx.Response(status, json=body, request=httpx.Request(method, url))

    def get(self, url, **kwargs):
        return self._reply("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._reply("POST", url, **kwargs)

    def vega_requests(self):
        return [s for s in self.sent if "vega" in s["url"]]


@pytest.fixture
def client(tmp_path, monkeypatch):
    auth = tmp_path / "stockmojo_auth.json"
    auth.write_text(json.dumps({"access_token": "acc-token", "session_token": "sess-token"}))
    monkeypatch.setenv("STOCKMOJO_AUTH_FILE", str(auth))
    monkeypatch.setattr(sm, "MIN_GAP_S", 0.0)
    for cache in (sm._catalogue_cache, sm._live_cache, sm._past_cache, sm._past_refused):
        cache.clear()
    monkeypatch.setattr(
        sm, "_state", {"next_request_at": 0.0, "refused_until": 0.0, "refused_login_at": 0.0}
    )
    monkeypatch.setattr(sm, "_send_telegram", lambda text: None)
    monkeypatch.setattr(sm, "_warned_at", {})
    fake = FakeClient()
    monkeypatch.setattr(sm, "get_httpx_client", lambda: fake)
    fake.auth_path = auth
    return fake


# The pure parts ----------------------------------------------------------------


def test_catalogue_maps_names_and_expiries_and_skips_bad_rows():
    parsed = sm.parse_catalogue(SYMBOLS, INSTRUMENTS)
    assert parsed["names"] == {"NIFTY": 1, "RELIANCE": 191}
    assert parsed["expiries"][191] == {date(2026, 12, 29): 48, date(2027, 1, 25): 49}
    assert parsed["expiries"][1] == {date(2026, 12, 29): 11, date(2026, 12, 22): 9}


def test_expiry_wanted_is_used_only_when_listed():
    listed = {date(2026, 12, 22): 9, date(2026, 12, 29): 11}
    assert sm.pick_expiry(listed, date(2026, 12, 29), TODAY) == (date(2026, 12, 29), 11)
    assert sm.pick_expiry(listed, date(2027, 1, 5), TODAY) is None


def test_expiry_not_given_is_the_nearest_on_or_after_the_day():
    listed = {date(2026, 12, 15): 8, date(2026, 12, 22): 9, date(2026, 12, 29): 11}
    assert sm.pick_expiry(listed, None, TODAY) == (date(2026, 12, 22), 9)
    assert sm.pick_expiry(listed, None, date(2026, 12, 22)) == (date(2026, 12, 22), 9)
    assert sm.pick_expiry(listed, None, date(2026, 12, 30)) is None


def test_one_minute_answer_keeps_every_minute():
    day = sm.parse_vega_day(_answer(n=3, lts="2026-12-21 09:17:00"), date(2026, 12, 29))
    data = sm.to_vega_data(day, "reliance", "1m")
    assert data["time"] == [
        int(IST.localize(datetime(2026, 12, 21, 9, 15)).timestamp()),
        int(IST.localize(datetime(2026, 12, 21, 9, 16)).timestamp()),
        int(IST.localize(datetime(2026, 12, 21, 9, 17)).timestamp()),
    ]
    assert data["ce_impact"] == [0.0, 0.1, 0.2]
    assert data["pe_impact"] == [0.0, -0.2, -0.4]
    assert data["ce_change"] == [0.0, 0.1, 0.2]
    assert data["synthetic_future"] == [1246.0, 1247.0, 1248.0]
    assert data["avg_ce_vega"] == 4.89 and data["avg_pe_vega"] == 4.35
    assert data["underlying"] == "RELIANCE" and data["expiry"] == "29DEC26"
    assert data["date"] == "2026-12-21" and data["source"] == "stockmojo"
    assert data["data_time"] == "2026-12-21 09:17:00"
    assert data["ce_level"] == [None, None, None]


def test_five_minute_candle_takes_its_last_minute_and_its_start_time():
    day = sm.parse_vega_day(_answer(n=12), date(2026, 12, 29))
    data = sm.to_vega_data(day, "RELIANCE", "5m")
    assert data["time"] == [
        int(IST.localize(datetime(2026, 12, 21, 9, 15)).timestamp()),
        int(IST.localize(datetime(2026, 12, 21, 9, 20)).timestamp()),
        int(IST.localize(datetime(2026, 12, 21, 9, 25)).timestamp()),
    ]
    # Minutes 09:19, 09:24 and the last one so far, 09:26.
    assert data["ce_impact"] == [0.4, 0.9, 1.1]
    assert data["pe_impact"] == [-0.8, -1.8, -2.2]
    assert data["future"] == [1250.0, 1255.0, 1257.0]


def test_minutes_not_reached_yet_are_left_out():
    raw = _answer(n=4)
    raw["cv"][2:] = [None, None]
    raw["pv"][2:] = [None, None]
    data = sm.to_vega_data(sm.parse_vega_day(raw, date(2026, 12, 29)), "RELIANCE", "1m")
    assert data["ce_impact"] == [0.0, 0.1]
    assert len(data["time"]) == 2
    assert data["data_time"] == "2026-12-21 09:16:00"


def test_session_with_no_minutes_is_refused():
    with pytest.raises(sm.StockMojoUnavailable):
        sm.parse_vega_day({"t": []}, date(2026, 12, 29))
    raw = _answer(n=2, cv=[None, None], pv=[None, None])
    with pytest.raises(sm.StockMojoUnavailable):
        sm.to_vega_data(sm.parse_vega_day(raw, date(2026, 12, 29)), "RELIANCE", "1m")


def test_source_is_own_unless_asked_for(monkeypatch):
    monkeypatch.delenv("VEGA_SOURCE", raising=False)
    assert sm.vega_source() == "own"
    monkeypatch.setenv("VEGA_SOURCE", "StockMojo_First")
    assert sm.vega_source() == "stockmojo_first"
    monkeypatch.setenv("VEGA_SOURCE", "always")
    assert sm.vega_source() == "own"


# Requests ----------------------------------------------------------------------


def test_a_bare_minus_zero_from_stockmojo_keeps_its_sign(client):
    # StockMojo writes a value that rounded to zero from below as -0, and its page
    # prints "-0.00"; read as a plain integer it would print "0.00".
    raw = json.dumps(_answer(n=3)).replace('"pv": [-0.0, -0.2, -0.4]', '"pv": [-0, -0.2, 0]')
    assert '"pv": [-0, -0.2, 0]' in raw
    client.answers = [(200, raw.encode())]
    day = sm.fetch_vega_day("RELIANCE", date(2026, 12, 29), None, TODAY)
    assert math.copysign(1.0, day.put_change[0]) == -1.0
    assert math.copysign(1.0, day.put_change[2]) == 1.0
    assert day.put_change[1] == -0.2
    assert day.atm == 1240


def test_live_request_carries_the_login_and_is_shared_for_30_seconds(client):
    client.answers = [(200, _answer())]
    first = sm.fetch_vega_day("reliance", date(2026, 12, 29), None, TODAY)
    again = sm.fetch_vega_day("RELIANCE", date(2026, 12, 29), None, TODAY)
    sent = client.vega_requests()
    assert len(sent) == 1
    assert sent[0]["url"] == "https://data.stockmojo.in/live/vega/analysis"
    assert sent[0]["json"] == {"symbol": 191, "expiry": 48, "mode": "auto"}
    assert sent[0]["headers"]["j"] == "acc-token" and sent[0]["headers"]["t"] == "sess-token"
    assert first is again and first.expiry == date(2026, 12, 29)


def test_past_day_asks_for_that_day(client):
    client.answers = [(200, _answer(day="2026-12-18"))]
    day = sm.fetch_vega_day("RELIANCE", None, date(2026, 12, 18), TODAY)
    sent = client.vega_requests()
    assert sent[0]["url"] == "https://data.stockmojo.in/vega/analysis"
    assert sent[0]["json"] == {"symbol": 191, "expiry": 48, "mode": "auto", "dt": "2026-12-18"}
    assert day.times[0] == "2026-12-18 09:15:00"


def test_not_connected_sends_nothing(client):
    client.auth_path.unlink()
    with pytest.raises(sm.StockMojoUnavailable, match="not connected"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert client.vega_requests() == []


def test_incomplete_or_expired_login_sends_nothing(client):
    client.auth_path.write_text(json.dumps({"access_token": "acc-token"}))
    with pytest.raises(sm.StockMojoUnavailable, match="incomplete"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    client.auth_path.write_text(
        json.dumps({"access_token": "a", "session_token": "s", "token_expires": 1000})
    )
    with pytest.raises(sm.StockMojoUnavailable, match="expired"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert client.vega_requests() == []


def test_refused_live_login_pauses_further_requests(client):
    client.answers = [(403, {"ok": False})]
    with pytest.raises(sm.StockMojoUnavailable, match="plan may have ended"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    with pytest.raises(sm.StockMojoUnavailable, match="plan may have ended"):
        sm.fetch_vega_day("NIFTY", None, None, TODAY)
    assert len(client.vega_requests()) == 1


def test_refused_past_day_is_remembered_for_that_day_only(client):
    client.answers = [(403, {"ok": False}), (200, _answer())]
    with pytest.raises(sm.StockMojoUnavailable, match="no data for that day"):
        sm.fetch_vega_day("RELIANCE", None, date(2026, 12, 1), TODAY)
    with pytest.raises(sm.StockMojoUnavailable, match="no data for that day"):
        sm.fetch_vega_day("RELIANCE", None, date(2026, 12, 1), TODAY)
    # A refused past day does not stop live requests.
    sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert len(client.vega_requests()) == 2


def test_refused_login_pauses_until_a_new_login_is_saved(client):
    client.answers = [(403, {"ok": False})]
    with pytest.raises(sm.StockMojoUnavailable, match="refused"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    # Paused: nothing is sent while the same login is saved.
    with pytest.raises(sm.StockMojoUnavailable, match="refused"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert len(client.vega_requests()) == 1
    # A new login is saved (the server's automatic sign-in): the pause ends.
    saved = os.stat(client.auth_path).st_mtime
    os.utime(client.auth_path, (saved + 5, saved + 5))
    client.answers = [(200, _answer())]
    day = sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert len(client.vega_requests()) == 2 and day.atm == 1240


def test_unknown_name_and_unlisted_expiry_send_nothing(client):
    with pytest.raises(sm.StockMojoUnavailable, match="CRUDEOIL"):
        sm.fetch_vega_day("CRUDEOIL", None, None, TODAY)
    with pytest.raises(sm.StockMojoUnavailable, match="expiry"):
        sm.fetch_vega_day("RELIANCE", date(2027, 2, 23), None, TODAY)
    assert client.vega_requests() == []


def test_timeout_and_server_error_are_unavailable(client):
    client.answers = [(200, httpx.ReadTimeout("slow")), (500, {"err": "x"})]
    with pytest.raises(sm.StockMojoUnavailable, match="in time"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    with pytest.raises(sm.StockMojoUnavailable, match="just now"):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    # Neither is a refused login, so neither pauses StockMojo.
    assert sm._state["refused_until"] == 0.0


def test_fixed_strikes_are_asked_for_and_kept_apart_from_auto(client):
    client.answers = [(200, _answer(atm=1250)), (200, _answer(atm=1240))]
    fixed = sm.fetch_vega_day("RELIANCE", None, None, TODAY, "fixed")
    auto = sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    sent = client.vega_requests()
    assert [s["json"]["mode"] for s in sent] == ["fixed", "auto"]
    assert fixed.atm == 1250.0 and auto.atm == 1240.0
    assert sm.to_vega_data(fixed, "RELIANCE", "1m")["strike_mode"] == "fixed"
    assert sm.to_vega_data(auto, "RELIANCE", "1m")["strike_mode"] == "auto"


# Telegram warnings ----------------------------------------------------------------


@pytest.fixture
def telegram(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(sm, "_send_telegram", sent.append)
    monkeypatch.setattr(sm, "_warned_at", {})
    return sent


def test_refused_login_warns_once_on_telegram(client, telegram):
    client.answers = [(403, {"ok": False})]
    with pytest.raises(sm.StockMojoUnavailable):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    sm._state["refused_until"] = 0.0
    client.answers = [(403, {"ok": False})]
    with pytest.raises(sm.StockMojoUnavailable):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert len(telegram) == 1
    assert telegram[0].startswith("StockMojo refused the saved login")


def test_refused_past_day_sends_no_warning(client, telegram):
    client.answers = [(403, {"ok": False})]
    with pytest.raises(sm.StockMojoUnavailable):
        sm.fetch_vega_day("RELIANCE", None, date(2026, 12, 1), TODAY)
    assert telegram == []


def test_expired_login_warns(client, telegram):
    client.auth_path.write_text(
        json.dumps({"access_token": "a", "session_token": "s", "token_expires": 1000})
    )
    with pytest.raises(sm.StockMojoUnavailable):
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert len(telegram) == 1 and "expired" in telegram[0]


def test_plan_ending_within_a_day_is_announced_once(client, telegram, monkeypatch):
    # 28 Dec 2026 08:41 UTC, seen from 27 Dec 12:00 UTC: under a day left.
    monkeypatch.setattr(sm.time, "time", lambda: 1798372800.0)
    client.auth_path.write_text(
        json.dumps(
            {"access_token": "a", "session_token": "s", "plan_ends": "2026-12-28T08:41:06.533Z"}
        )
    )
    client.answers = [(200, _answer()), (200, _answer(n=3))]
    sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    sm._live_cache.clear()
    sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert telegram == [
        "Your StockMojo plan ends on 28 Dec 14:11 IST. After that Vega Analysis cannot show "
        "the StockMojo reading until the plan is renewed."
    ]


def test_plan_far_off_or_over_is_not_announced(client, telegram, monkeypatch):
    monkeypatch.setattr(sm.time, "time", lambda: 1798372800.0)
    for ends in ("2027-01-28T08:41:06Z", "2026-12-20T08:41:06Z", "not a date"):
        client.auth_path.write_text(
            json.dumps({"access_token": "a", "session_token": "s", "plan_ends": ends})
        )
        client.answers = [(200, _answer())]
        sm._live_cache.clear()
        sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    assert telegram == []


# Historical mode, expiries and the calendar, as StockMojo's own page has them ----------


def test_catalogue_keeps_every_expiry_the_days_and_each_name_s_range():
    parsed = sm.parse_catalogue(SYMBOLS, INSTRUMENTS)
    assert parsed["history"][1][8] == date(2026, 12, 15)
    assert parsed["open_on"]["2026-12-15"][1] == (8, 9, 11)
    assert parsed["days"][0] == "2026-12-15" and parsed["days"][-1] == "2026-12-22"
    assert parsed["ranges"][191] == ("2026-12-16", "2026-12-21")


def test_a_past_day_offers_the_expiries_open_that_day_expired_ones_included():
    parsed = sm.parse_catalogue(SYMBOLS, INSTRUMENTS)
    assert sm.expiries_on(parsed, 1, date(2026, 12, 15)) == {
        date(2026, 12, 15): 8,
        date(2026, 12, 22): 9,
        date(2026, 12, 29): 11,
    }
    assert sm.expiries_on(parsed, 1, None) == {date(2026, 12, 29): 11, date(2026, 12, 22): 9}
    # A day with no list yet takes what is listed now from that day on.
    assert sm.expiries_on(parsed, 1, date(2026, 12, 23)) == {date(2026, 12, 29): 11}


def test_past_day_without_an_expiry_reads_the_expired_weekly_open_that_day(client):
    client.answers = [(200, _answer(day="2026-12-15"))]
    day = sm.fetch_vega_day("NIFTY", None, date(2026, 12, 15), TODAY)
    sent = client.vega_requests()
    assert sent[0]["json"] == {"symbol": 1, "expiry": 8, "mode": "auto", "dt": "2026-12-15"}
    assert day.expiry == date(2026, 12, 15)


def test_today_in_historical_mode_reads_the_historical_lines_not_the_live_ones(client):
    client.answers = [(200, _answer()), (200, _answer(n=5))]
    live = sm.fetch_vega_day("RELIANCE", None, None, TODAY)
    historical = sm.fetch_vega_day("RELIANCE", None, TODAY, TODAY)
    sent = client.vega_requests()
    assert [r["url"] for r in sent] == [
        "https://data.stockmojo.in/live/vega/analysis",
        "https://data.stockmojo.in/vega/analysis",
    ]
    assert sent[1]["json"]["dt"] == "2026-12-21"
    assert len(live.times) == 12 and len(historical.times) == 5
    # Today's historical lines still grow, so they live in the 30-second cache.
    assert any(k[2] == TODAY for k in sm._live_cache.keys())
    assert not any(k[2] == TODAY for k in sm._past_cache.keys())


def test_price_line_is_named_as_stockmojo_names_it():
    assert sm.parse_vega_day(_answer(src="fut"), date(2026, 12, 29)).price_label == "Future"
    assert sm.parse_vega_day(_answer(src="synth"), date(2026, 12, 29)).price_label == (
        "Synth Future"
    )
    data = sm.to_vega_data(sm.parse_vega_day(_answer(src="synth"), date(2026, 12, 29)), "N", "1m")
    assert data["price_label"] == "Synth Future"


def _session(start, n, nulls=(), skip=()):
    hh, mm = (int(x) for x in start.split(":"))
    times = []
    for i in range(n):
        if i in skip:
            continue
        m = hh * 60 + mm + i
        times.append(f"2026-11-08 {m // 60:02d}:{m % 60:02d}:00")
    cv: list[float | None] = [round(0.1 * i, 2) for i in range(n) if i not in skip]
    pv: list[float | None] = [round(-0.1 * i, 2) for i in range(n) if i not in skip]
    kept = [i for i in range(n) if i not in skip]
    for i in nulls:
        cv[kept.index(i)] = pv[kept.index(i)] = None
    return sm.parse_vega_day(
        {"atm": 1, "src": "fut", "t": times, "cv": cv, "pv": pv, "f": [1.0] * len(times)},
        date(2026, 11, 25),
    )


def _clock(stamps):
    return [datetime.fromtimestamp(t, IST).strftime("%H:%M") for t in stamps]


def test_a_special_session_counts_its_candles_from_its_own_first_minute():
    # A session opening at 14:20: 3-minute candles start 14:20, 14:23, not 14:18, 14:21.
    data = sm.to_vega_data(_session("14:20", 12), "NIFTY", "3m")
    assert _clock(data["time"]) == ["14:20", "14:23", "14:26", "14:29"]
    assert data["ce_impact"] == [0.2, 0.5, 0.8, 1.1]


def test_a_candle_whose_first_minutes_are_empty_keeps_its_own_start_time():
    data = sm.to_vega_data(_session("09:15", 10, nulls=(5, 6)), "NIFTY", "5m")
    assert _clock(data["time"]) == ["09:15", "09:20"]
    assert data["ce_impact"] == [0.4, 0.9]


def test_a_missing_starting_minute_folds_its_candle_into_the_one_before():
    # StockMojo sent no 09:20: its page runs the 09:15 candle on to 09:24.
    data = sm.to_vega_data(_session("09:15", 15, skip=(5,)), "NIFTY", "5m")
    assert _clock(data["time"]) == ["09:15", "09:25"]
    assert data["ce_impact"] == [0.9, 1.4]


def test_a_day_of_two_minutes_is_not_grouped():
    data = sm.to_vega_data(_session("09:15", 2), "NIFTY", "15m")
    assert _clock(data["time"]) == ["09:15", "09:16"]


def test_calendar_lists_expiries_with_days_left_and_steps_over_the_weekend(client):
    cal = sm.calendar("NIFTY", date(2026, 12, 15), TODAY)
    assert cal["expiries"] == ["2026-12-15", "2026-12-22", "2026-12-29"]
    assert cal["days_to_expiry"] == [0, 7, 14]
    assert (cal["prev_day"], cal["next_day"]) == (None, "2026-12-16")
    monday = sm.calendar("NIFTY", date(2026, 12, 21), TODAY)
    assert monday["prev_day"] == "2026-12-18"
    # No next day after today, even where the list already has one.
    assert monday["next_day"] is None
    assert monday["latest_day"] == "2026-12-21"
    sunday = sm.calendar("NIFTY", date(2026, 12, 20), date(2026, 12, 20))
    assert sunday["latest_day"] == "2026-12-18"
    live = sm.calendar("NIFTY", None, TODAY)
    assert live["expiries"] == ["2026-12-22", "2026-12-29"]
    assert live["days_to_expiry"] == [1, 8]


def test_calendar_keeps_to_the_days_stockmojo_has_for_that_name(client):
    cal = sm.calendar("RELIANCE", date(2026, 12, 18), TODAY)
    assert cal["first_day"] == "2026-12-16" and cal["last_day"] == "2026-12-21"
    assert sm.calendar("RELIANCE", date(2026, 12, 16), TODAY)["prev_day"] is None


def test_calendar_for_a_name_stockmojo_does_not_carry_says_so(client):
    with pytest.raises(sm.StockMojoUnavailable, match="does not list TATAMOTORS"):
        sm.calendar("TATAMOTORS", None, TODAY)
