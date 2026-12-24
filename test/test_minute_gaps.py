"""The evening fill of missed minutes, and reading a kept day in one go: no broker, no network."""

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from database import candle_lake
from services import broker_allowance, minute_gaps, strict_history
from services import minute_collector as mc

DAY = date(2026, 12, 21)
OPENS = mc.IST.localize(datetime(2026, 12, 21, 9, 15))
WHOLE, GAP, QUIET = "PNB29DEC26140CE", "PNB29DEC26140PE", "PNB29DEC26150CE"
MINUTES = 5


def keep(symbol, closes):
    """Write one contract's minutes: a price, None for no trade, "gap" for never collected."""
    rows = [
        (symbol, pd.Timestamp("2026-12-21 09:15") + timedelta(minutes=i), c, c, c, c, 1)
        for i, c in enumerate(np.nan if c is None else c for c in closes)
        if c != "gap"
    ]
    return pd.DataFrame(rows, columns=candle_lake._lake.columns).astype({"close": float})


def history(closes):
    """The broker's answer: a candle for each minute that is not None."""
    first = int(OPENS.timestamp())
    return [
        {"timestamp": first + 60 * i, "open": c, "high": c, "low": c, "close": c, "volume": 7}
        for i, c in enumerate(closes)
        if c is not None
    ]


@pytest.fixture(autouse=True)
def kept(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDLE_LAKE_DIR", str(tmp_path / "lake"))
    monkeypatch.delenv("MINUTE_CANDLES_FILL_GAPS", raising=False)
    monkeypatch.setattr(mc, "_board", None)
    monkeypatch.setattr(mc, "session_minutes", lambda day: MINUTES)
    monkeypatch.setattr(mc, "broker_module", lambda name: ("token", object()))
    monkeypatch.setattr(broker_allowance, "spare", lambda keep, api="standard": True)
    minute_gaps._unfillable.clear()
    rows = [
        keep(WHOLE, [1.0, 2.0, None, 4.0, 5.0]),
        keep(GAP, [1.5, "gap", "gap", 4.5, 5.5]),
        keep(QUIET, [None, None, "gap", None, None]),
    ]
    candle_lake.write_part(DAY, pd.concat(rows))
    candle_lake.finish_day(DAY)


@pytest.fixture
def broker(monkeypatch):
    """What history answers, by contract; the contracts asked for are in `asked`."""

    class Broker:
        answers = {GAP: history([9.9, 2.5, None, 4.5, 5.5]), QUIET: []}
        asked = []

    fake = Broker()
    fake.asked = []

    def one_day(symbol, exchange, day):
        fake.asked.append(symbol)
        found = fake.answers[symbol]
        if found == "refused":
            return False, {"message": "limit"}, 503
        return None if found is None else (True, {"data": found}, 200)

    monkeypatch.setattr(strict_history, "one_day", one_day)
    return fake


def closes(symbol):
    whole, candles = mc.session_candles(symbol, "NFO", DAY)
    return whole, None if candles is None else list(candles["close"])


def test_a_gap_is_filled_and_recorded_minutes_are_not_changed(broker):
    assert closes(GAP) == (False, None)
    minute_gaps.fill_gaps()
    assert sorted(broker.asked) == [GAP, QUIET]
    # 09:15 was recorded at 1.5 and history says 9.9; 09:17 had no trade.
    assert closes(GAP) == (True, [1.5, 2.5, 4.5, 5.5])
    assert closes(QUIET) == (True, None)
    assert closes(WHOLE) == (True, [1.0, 2.0, 4.0, 5.0])
    assert minute_gaps.with_gaps(DAY) == []


def test_a_second_run_asks_for_nothing_more(broker):
    minute_gaps.fill_gaps()
    broker.asked.clear()
    minute_gaps.fill_gaps()
    assert broker.asked == []


def test_a_cut_off_answer_does_not_turn_a_gap_into_no_trade(broker):
    broker.answers[GAP] = history([1.5, None, None, None, None])
    minute_gaps.fill_gaps()
    assert closes(GAP) == (False, None)


def test_an_empty_answer_for_a_contract_that_traded_is_not_believed(broker):
    broker.answers[GAP] = []
    minute_gaps.fill_gaps()
    assert closes(GAP) == (False, None)
    assert closes(QUIET) == (True, None)


def test_a_refusal_leaves_the_gap_for_the_next_run(broker):
    broker.answers[GAP] = "refused"
    minute_gaps.fill_gaps()
    assert closes(GAP) == (False, None)
    assert minute_gaps.with_gaps(DAY) == [GAP]


def test_refusals_in_a_row_stop_the_run(broker, monkeypatch):
    monkeypatch.setattr(minute_gaps, "REFUSALS", 1)
    broker.answers[GAP] = "refused"
    minute_gaps.fill_gaps()
    assert broker.asked == [GAP]


def test_an_expired_contract_is_asked_for_once(broker):
    broker.answers[GAP] = None
    minute_gaps.fill_gaps()
    minute_gaps.fill_gaps()
    assert broker.asked.count(GAP) == 1


def test_nothing_is_asked_while_the_allowance_is_low(broker, monkeypatch):
    asked_about = []

    def spare(keep, api="standard"):
        asked_about.append((keep, api))
        return False

    monkeypatch.setattr(broker_allowance, "spare", spare)
    minute_gaps.fill_gaps()
    assert broker.asked == []
    assert asked_about == [(900, "history")]


def test_what_was_filled_before_the_allowance_ran_low_is_kept(broker, monkeypatch):
    left = [True, False]
    monkeypatch.setattr(broker_allowance, "spare", lambda keep, api="standard": left.pop(0))
    minute_gaps.fill_gaps()
    assert broker.asked == [GAP]
    assert closes(GAP) == (True, [1.5, 2.5, 4.5, 5.5])


@pytest.mark.parametrize("reason", ["switched off", "logged out"])
def test_nothing_is_asked_when_switched_off_or_logged_out(broker, monkeypatch, reason):
    if reason == "switched off":
        monkeypatch.setenv("MINUTE_CANDLES_FILL_GAPS", "false")
    else:
        monkeypatch.setattr(mc, "broker_module", lambda name: None)
    minute_gaps.fill_gaps()
    assert broker.asked == []
    assert minute_gaps.with_gaps(DAY) == [GAP, QUIET]


def test_a_kept_day_read_together_equals_one_by_one():
    asked = [WHOLE, GAP, QUIET, "PNB29DEC26999CE"]
    together = mc.past_day_candles(asked, DAY)
    assert list(together) == [WHOLE]
    candles = together[WHOLE]
    assert candles is not None
    pd.testing.assert_frame_equal(candles, mc.session_candles(WHOLE, "NFO", DAY)[1])
    assert candles.index[0] == OPENS


def test_vega_reads_a_kept_day_once_and_leaves_the_gaps_to_the_store(monkeypatch):
    from services import options_store_service, vega_analysis_service

    reads, stored = [], []
    real = candle_lake.load_contracts

    def load_contracts(day, names):
        reads.append(day)
        return real(day, names)

    def day_frames(names, exchange, day):
        stored.append(names)
        return {}

    monkeypatch.setattr(candle_lake, "load_contracts", load_contracts)
    monkeypatch.setattr(options_store_service, "day_frames", day_frames)
    out: dict[str, pd.DataFrame] = {}
    vega_analysis_service._read_together(
        [("a", WHOLE, "NFO"), ("b", GAP, "NFO")], DAY.isoformat(), out
    )
    assert reads == [DAY]
    assert stored == [[GAP]]
    assert list(out) == ["a"]
    assert list(out["a"]["close"]) == [1.0, 2.0, 4.0, 5.0]
