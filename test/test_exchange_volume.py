"""Volume read from ticks is made the exchange's own, minute by minute. No broker, no network."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from database import ticks_store
from services import exchange_volume as ev
from services import history_service, minute_collector, options_store_service

DAY = date(2026, 12, 31)
SYMBOL = "NIFTY05JAN2724400PE"
OPEN = datetime(2026, 12, 31, 9, 15)


def epoch(minute: float) -> int:
    return int(ev.IST.localize(OPEN + timedelta(minutes=minute)).timestamp())


def tick(at: float, volume: int, price: float = 50.0) -> dict:
    """A tick `at` minutes after the open carrying the day's volume so far."""
    data = {"ltp": price, "volume": volume, "oi": 900, "ltt": int(epoch(0) * 1000 + at * 60_000)}
    return ticks_store.row_from_tick(
        SYMBOL, "NFO", "NIFTY", {**data, "timestamp": data["ltt"] + 100}, DAY
    )


def candles(volumes: dict[int, int], price: float = 50.0) -> pd.DataFrame:
    """The exchange's candles as the collector serves them: a time index, traded minutes only."""
    index = pd.DatetimeIndex([ev.IST.localize(OPEN + timedelta(minutes=m)) for m in volumes])
    prices = dict.fromkeys(("open", "high", "low", "close"), price)
    return pd.DataFrame({**prices, "volume": list(volumes.values())}, index=index)


@pytest.fixture(autouse=True)
def stores(tmp_path, monkeypatch):
    """A tick store of its own, and nothing kept of the exchange's candles yet."""
    monkeypatch.setenv("TICKS_DATA_DIR", str(tmp_path / "ticks"))
    monkeypatch.setenv("CANDLE_LAKE_DIR", str(tmp_path / "candles"))
    monkeypatch.setattr(minute_collector, "_board", None)
    monkeypatch.setattr(minute_collector, "session_minutes", lambda _day: 390)
    monkeypatch.setattr(options_store_service, "day_frames", lambda *_: {})


@pytest.fixture
def kept(monkeypatch):
    """Sets what the collector kept of the day."""

    def keep(volumes, price=50.0):
        whole = {SYMBOL: candles(volumes, price) if volumes else None}
        monkeypatch.setattr(minute_collector, "finished_day_candles", lambda *_: whole)

    return keep


def bars(interval: str) -> dict[float, int]:
    """{minutes after the open: volume} of the tick bars a chart is given."""
    ok, body, _ = history_service.get_history_from_ticks(
        SYMBOL, "NFO", interval, str(DAY), str(DAY)
    )
    assert ok
    return {(r["timestamp"] - epoch(0)) / 60: r["volume"] for r in body["data"]}


# Ticks of four minutes: 30 traded at the turn of minute 1 arrive in it, and the contract is not
# followed from 1.5 to 4.2, where 500 trade.
TICKS = [(0.1, 100), (0.5, 160), (1.02, 220), (1.5, 300), (4.2, 800), (4.6, 840)]
EXCHANGE = {0: 190, 1: 110, 2: 300, 3: 150, 4: 90}


def test_a_finished_days_bars_carry_the_exchanges_volume(kept):
    ticks_store.write_batch([tick(*t) for t in TICKS])
    assert bars("1m") == {0: 60, 1: 140, 4: 40}  # what the ticks alone say
    kept(EXCHANGE)
    assert bars("1m") == EXCHANGE
    assert bars("2m") == {-1: 190, 1: 410, 3: 240}  # two-minute bars start on even minutes
    assert bars("1d") == {-225: 840}


def test_a_minute_without_ticks_is_drawn_from_the_exchanges_candle(kept):
    ticks_store.write_batch([tick(*t) for t in TICKS])
    kept(EXCHANGE, price=61.0)
    _, body, _ = history_service.get_history_from_ticks(SYMBOL, "NFO", "1m", str(DAY), str(DAY))
    rows = body["data"]
    assert [r["close"] for r in rows] == [50.0, 50.0, 61.0, 61.0, 50.0]
    assert [r["oi"] for r in rows] == [900] * 5
    assert [r["timestamp"] for r in rows] == [epoch(m) for m in range(5)]


def test_second_bars_share_out_their_minutes_volume(kept):
    ticks_store.write_batch([tick(*t) for t in [(0.1, 100), (0.3, 130), (0.6, 160), (1.1, 160)]])
    assert bars("15s") == {0: 0, 0.25: 30, 0.5: 30, 1: 0}
    kept({0: 191, 1: 40})
    got = bars("15s")
    assert got == {0: 0, 0.25: 96, 0.5: 95, 1: 40}  # no volume seen in minute 1: its last bar
    assert sum(got.values()) == 231


def test_a_minute_the_exchange_had_no_trade_in_reads_zero(kept):
    """A trade of minute 0 whose tick came in minute 1."""
    ticks_store.write_batch([tick(0.1, 100), tick(0.9, 150), tick(1.01, 175)])
    kept({0: 175})
    assert bars("1m") == {0: 175, 1: 0}


def test_a_contract_the_exchange_says_never_traded_reads_zero(kept):
    ticks_store.write_batch([tick(0.1, 100), tick(0.9, 150)])
    kept({})
    assert bars("1m") == {0: 0}


def test_bars_stay_as_the_ticks_have_them_without_the_exchanges_candles():
    ticks_store.write_batch([tick(*t) for t in TICKS])
    assert bars("1m") == {0: 60, 1: 140, 4: 40}


def test_an_index_has_no_volume_to_correct(monkeypatch):
    monkeypatch.setattr(ev, "known_minutes", lambda *_: pytest.fail("asked for an index"))
    row = tick(0.1, 0) | {"symbol": "NIFTY", "exchange": "NSE_INDEX"}
    ticks_store.write_batch([row])
    assert len(ev.tick_bars("NIFTY", "NSE_INDEX", "1m", epoch(0), epoch(5))) == 1


def test_the_options_store_answers_for_what_the_collector_did_not_follow(monkeypatch):
    frame = candles({0: 7, 2: 9}).reset_index(drop=True)
    frame.insert(0, "timestamp", [epoch(0), epoch(2)])
    monkeypatch.setattr(
        minute_collector, "finished_day_candles", lambda s, _d: {"A": candles({0: 5})}
    )
    asked = []

    def store(symbols, exchange, day):
        asked.append((symbols, exchange, day))
        return {"B": frame, "C": None}

    monkeypatch.setattr(options_store_service, "day_frames", store)
    got = ev.known_minutes(["A", "B", "C", "D"], "NFO", DAY)
    assert asked == [(["B", "C", "D"], "NFO", DAY)]
    assert {s: list(k.candles["volume"]) for s, k in got.items()} == {
        "A": [5],
        "B": [7, 9],
        "C": [],
    }
    # A stored day can have been downloaded before its session ended: it is known to its last candle.
    assert got["B"].until == epoch(3) and got["A"].until > epoch(375) < got["C"].until


def test_only_nfo_is_asked_of_the_collector(monkeypatch):
    monkeypatch.setattr(
        minute_collector,
        "finished_day_candles",
        lambda *_: pytest.fail("the collector follows NFO"),
    )
    assert ev.known_minutes(["SENSEX07JAN2785000CE"], "BFO", DAY) == {}


def test_today_is_exact_up_to_the_minute_that_may_still_be_on_its_way(monkeypatch):
    now = ev.IST.localize(OPEN + timedelta(minutes=3, seconds=30))
    followed = {SYMBOL: ([epoch(1)], candles({0: 190}))}
    monkeypatch.setattr(minute_collector, "collected_today", lambda s, _now: followed.get(s))
    known = ev.known_minutes([SYMBOL], "NFO", DAY, now)[SYMBOL]
    assert (known.start, known.until) == (epoch(-555), epoch(2))
    assert known.missed == frozenset([epoch(1)])
    assert ev.known_minutes(["NIFTY05JAN2730000CE"], "NFO", DAY, now) == {}


def known(
    volumes: dict[int, int], until: int = 375, missed: tuple[int, ...] = (), live: bool = False
) -> dict[str, ev.Known]:
    frame = candles(volumes).reset_index(drop=True)
    frame.insert(0, "timestamp", [epoch(m) for m in volumes])
    gaps = frozenset(epoch(m) for m in missed)
    return {SYMBOL: ev.Known(frame, epoch(0), epoch(until), gaps, live)}


def settle(
    minutes: dict[int, tuple[int, int, int]],
    exchange: dict[str, ev.Known],
    totals: dict[int, int] | None = None,
) -> dict:
    trades = {SYMBOL: {OPEN + timedelta(minutes=m): v for m, v in minutes.items()}}
    so_far = {SYMBOL: {epoch(m): total for m, total in totals.items()}} if totals else {}
    got = ev.settle_trades(trades, exchange, so_far)[SYMBOL]
    return {int((m - OPEN).total_seconds() // 60): v for m, v in got.items()}


def test_volume_no_tick_explains_goes_to_neither_side():
    got = settle({0: (60, 30, 10)}, known({0: 500, 2: 40}))
    assert got == {0: (60, 30, 410), 2: (0, 0, 40)}


def test_a_minute_with_more_ticks_than_trades_is_scaled_down():
    got = settle({0: (60, 30, 10), 1: (25, 0, 0)}, known({0: 50}))
    assert got == {0: (30, 15, 5)}  # minute 1's trade was minute 0's, and the exchange has none


def test_the_running_minute_and_an_unknown_contract_stay_as_the_ticks_have_them():
    assert settle({0: (6, 3, 1), 5: (4, 0, 0)}, known({0: 20}, until=5)) == {
        0: (6, 3, 11),
        5: (4, 0, 0),
    }
    assert settle({0: (6, 3, 1)}, {}) == {0: (6, 3, 1)}


# The broker's live candles leave out what a contract traded before its feed first sent it: here
# 60 of minute 0's 250. The ticks carry the exchange's own total of the day so far.
LIVE = {0: 190, 1: 110, 2: 300, 3: 150, 4: 90}
TRUE = LIVE | {0: 250}


def test_the_first_candle_gets_back_the_trades_the_live_one_lacks(kept):
    """Minute 0 ends with a trade no tick of it shows; by the end of minute 1 the total is whole."""
    rows = [(0.1, 100), (0.9, 245), (1.01, 260), (1.9, 360), (2.5, 500), (4.9, 900)]
    ticks_store.write_batch([tick(*r) for r in rows])
    kept(LIVE)
    assert bars("1m") == TRUE
    assert bars("5m") == {0: 900}
    assert sum(v for m, v in bars("15s").items() if m < 1) == 250


def test_a_contract_followed_later_gets_its_first_candle_right_too(kept):
    ticks_store.write_batch([tick(3.2, 700), tick(3.9, 810), tick(4.5, 850)])
    kept(LIVE)
    assert bars("1m") == TRUE


def test_candles_that_are_whole_are_not_added_to(kept):
    """A total that trails the candles is only a tick that came before the minute's last trade."""
    ticks_store.write_batch([tick(0.1, 100), tick(0.9, 180), tick(1.5, 290)])
    kept(LIVE)
    assert bars("1m") == LIVE


def test_history_candles_are_left_as_the_exchange_reported_them(monkeypatch):
    frame = candles(LIVE).reset_index(drop=True)
    frame.insert(0, "timestamp", [epoch(m) for m in LIVE])
    monkeypatch.setattr(options_store_service, "day_frames", lambda *_: {SYMBOL: frame})
    ticks_store.write_batch([tick(0.1, 100), tick(4.9, 900)])
    assert bars("1m") == LIVE


def test_the_trades_of_the_first_minute_are_whole_as_well():
    exchange = known({3: 100, 4: 50}, live=True)
    got = settle({3: (60, 30, 0), 4: (20, 20, 0)}, exchange, {3: 120, 4: 190})
    assert got == {3: (60, 30, 50), 4: (20, 20, 10)}
    history = settle({3: (60, 30, 0)}, known({3: 100, 4: 50}), {3: 120})
    assert history == {3: (60, 30, 10), 4: (0, 0, 50)}  # whole already: nothing is added


def first_candle(totals: dict[int, int], symbol: str = SYMBOL, minutes: int = 390) -> int:
    """The first candle's volume, of a contract that traded 100 a minute and lacks 40 in it."""
    live = known(dict.fromkeys(range(minutes), 100) | {0: 60}, until=minutes, live=True)[SYMBOL]
    got = ev.with_first_trades(live, {epoch(m): v for m, v in totals.items()}, symbol)
    return int(got.candles["volume"].iloc[0])


def test_a_futures_spread_trades_are_not_taken_for_its_first_ones():
    """They are in the exchange's total of the day and in no candle: 70 of them in minute 1."""
    totals = {0: 100, 1: 270, 2: 440, 3: 610}
    assert first_candle(totals, "NIFTY25JAN27FUT") == 100
    assert first_candle({5: 950, 6: 1120}, "NIFTY25JAN27FUT") == 60  # followed from minute 5 on


def test_the_day_befores_total_sent_again_at_the_open_is_left_out():
    """BANKNIFTY29DEC2662200PE on 21-Dec-2026: 407,670 at 09:15, and 358,560 traded all day."""
    assert first_candle({0: 407_670, 1: 200, 2: 300}) == 100
    assert first_candle({2: 300, 1: 200, 0: 407_670}) == 100  # in any order


def test_trades_the_broker_dropped_later_are_not_taken_for_the_first_ones():
    """Ten of them in minute 200: the ticks' first hour has said what the first candle lacks."""
    whole = {m: 100 * (m + 1) + (10 if m >= 200 else 0) for m in range(390)}
    assert first_candle(whole) == 100
    assert first_candle({m: v for m, v in whole.items() if 90 <= m}) == 100  # followed later


def test_a_minute_the_collector_missed_costs_only_that_minute():
    """And what traded in it is not taken for the first candle's."""
    exchange = known({0: 100, 2: 50}, missed=(1,), live=True)
    trades = {0: (60, 30, 0), 1: (7, 3, 0), 2: (20, 20, 0)}
    got = settle(trades, exchange, {0: 130, 1: 900, 2: 950})
    assert got == {0: (60, 30, 40), 1: (7, 3, 0), 2: (20, 20, 10)}


def test_a_bar_of_a_missed_minute_keeps_the_volume_its_ticks_show(monkeypatch):
    ticks_store.write_batch([tick(*t) for t in TICKS])
    collected = {m: volume for m, volume in EXCHANGE.items() if m != 1}
    monkeypatch.setattr(ev, "known_minutes", lambda *_: known(collected, missed=(1,)))
    assert bars("1m") == EXCHANGE | {1: 140}


def test_trades_after_the_collectors_last_minute_keep_their_volume(kept, monkeypatch):
    """The exchange closes later than the calendar says: twice in 2026 its hours changed."""
    rows = [(0.1, 100), (4.9, 900), (5.5, 950), (6.1, 950), (6.5, 1000)]
    ticks_store.write_batch([tick(*r) for r in rows])
    kept(TRUE)
    monkeypatch.setattr(minute_collector, "session_minutes", lambda _day: 5)
    assert bars("1m") == TRUE | {5: 50, 6: 50}


def test_only_the_time_asked_for_is_drawn(kept):
    ticks_store.write_batch([tick(*t) for t in TICKS])
    kept(EXCHANGE)
    got = ev.tick_bars(SYMBOL, "NFO", "1m", epoch(1), epoch(2) + 59)
    assert dict(zip(got["timestamp"], got["volume"], strict=True)) == {epoch(1): 110, epoch(2): 300}


@pytest.mark.parametrize("interval", ["2m", "5m", "15m", "1h", "1d"])
def test_longer_bars_are_the_tick_stores_own_without_the_exchanges_candles(interval):
    """They are added up from one-minute bars here, and by DuckDB there."""
    prices = [50.0, 51.5, 49.0, 50.5, 52.0, 48.5, 50.0]
    rows = [tick(i * 0.7, 100 + i * 35, prices[i % 7]) for i in range(40)]
    ticks_store.write_batch(rows)
    want = ticks_store.get_ohlcv(SYMBOL, "NFO", interval)
    got = ev.tick_bars(SYMBOL, "NFO", interval, None, None)
    assert got.to_dict("records") == want[list(got.columns)].to_dict("records")
    assert len(got) == len(want) > 0
