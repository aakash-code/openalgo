"""TradeFinder's checks read one pool of candles, and only when there is a new one: no broker."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from broker.upstox.api.minute_candles import Candle
from services import minute_collector as mc
from services import share_minutes, tf_session
from services import tf_directional_score_service as direction
from services import tf_first_candle_service as first
from services import tf_momentum_setup_service as momentum
from services import tf_today_candles as shared

DAY = date(2026, 12, 21)
OPENS = mc.IST.localize(datetime(2026, 12, 21, 9, 15))
WINDOW = {
    "start_ms": int(OPENS.timestamp() * 1000),
    "end_ms": int((OPENS + timedelta(minutes=390)).timestamp() * 1000),
}


class Clock(datetime):
    """datetime with a now() the test sets."""

    at = OPENS

    @classmethod
    def now(cls, tz=None):
        return cls.at.astimezone(tz) if tz else cls.at


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(tf_session, "get_effective_session_window", lambda day, ex: WINDOW)
    monkeypatch.setattr(tf_session, "is_trading_day", lambda day: day == DAY)
    for module in (tf_session, share_minutes, mc):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(mc, "enabled", lambda: False)
    monkeypatch.setattr(share_minutes, "_boards", {})
    for cache in (shared._answers, shared._past, first._cache, direction._cache, momentum._cache):
        cache.clear()
    for module in (first, direction, momentum):
        module._failed.clear()
        module._pending.clear()
    return lambda minute, second=0: setattr(
        Clock, "at", OPENS + timedelta(minutes=minute, seconds=second)
    )


@pytest.fixture
def started(monkeypatch):
    """The threads a check would start, not run."""
    names = []

    class Thread:
        def __init__(self, name, **_):
            self.name = name

        def start(self):
            names.append(self.name)

    for module in (first, direction, momentum):
        monkeypatch.setattr(module.threading, "Thread", Thread)
    return names


def rows_of(answer):
    assert answer is not None
    return answer


def candle(minute, close):
    start = int((OPENS + timedelta(minutes=minute)).timestamp())
    return Candle(start, close, close + 1, close - 1, close, 10)


def pool(names=("PNB",)):
    board = mc.Board(DAY, names, OPENS, OPENS + timedelta(minutes=375))
    share_minutes._boards["NSE"] = board
    return board


@pytest.mark.parametrize(
    ("minute", "second", "closed"),
    [
        (-30, 0, None),
        (4, 59, None),
        (5, 0, None),
        (5, 44, None),
        (5, 45, 5),
        (12, 0, 10),
        (390, 45, 390),
        (700, 0, 390),
    ],
)
def test_the_newest_finished_candle(clock, minute, second, closed):
    clock(minute, second)
    want = None if closed is None else OPENS.timestamp() + closed * 60
    assert tf_session.newest_close(tf_session.now_ist()) == want


def test_a_day_without_a_session_has_no_candle(clock):
    clock(24 * 60 + 60)
    assert tf_session.newest_close(tf_session.now_ist()) is None


def test_the_first_candle_is_not_read_before_it_closes(clock, started):
    clock(2)
    first.ensure_first_candle_cache(["PNB"], "t", "upstox")
    assert started == []
    clock(5, 50)
    first.ensure_first_candle_cache(["PNB"], "t", "upstox")
    assert started == ["tf-first-candle-fill"]


def test_nothing_is_asked_again_after_the_close(clock, started):
    """Each refresh of an open panel asked for every share on the list, all evening."""
    clock(600)
    day, closed = DAY.isoformat(), OPENS.timestamp() + 390 * 60
    direction._cache["PNB"] = (day, closed, 50.0, "up", 1)
    momentum._cache["PNB"] = (day, closed, None, None, None, 0)
    for _ in range(3):
        direction.ensure_directional_score_cache(["PNB"], "t", "upstox")
        momentum.ensure_momentum_setup_cache(["PNB"], "t", "upstox")
    assert started == []


def test_a_share_without_an_answer_is_left_alone_for_a_while(clock, started, monkeypatch):
    clock(20)
    monkeypatch.setattr(momentum, "future_for", lambda s: None)
    monkeypatch.setattr(momentum, "finished_candles", lambda *a: None)
    momentum._background_fill(["PNB"], "NSE", "t", "upstox")
    momentum.ensure_momentum_setup_cache(["PNB"], "t", "upstox")
    assert started == []


def test_whole_minutes_are_read_from_the_pool_without_the_broker(clock, monkeypatch):
    monkeypatch.setattr(shared, "get_history", lambda **k: pytest.fail("the broker was asked"))
    board = pool()
    for minute in range(7):
        board.record({"PNB": [candle(minute, 100.0 + minute)]}, minute)
    clock(7, 30)
    rows = rows_of(shared.today_candles("PNB", "NSE", "t", "upstox"))
    assert [(r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in rows] == [
        (100.0, 105.0, 99.0, 104.0, 50),
        (105.0, 107.0, 104.0, 106.0, 20),
    ]
    assert rows[0]["timestamp"] == int(OPENS.timestamp())


@pytest.mark.parametrize("collector", [False, True])
def test_a_closed_candle_is_not_read_without_its_last_minute(clock, monkeypatch, collector):
    """Kept as the first candle, 09:15 to 09:18 would stand for the whole day."""
    board = mc.Board(DAY, ["PNB"], OPENS, OPENS + timedelta(minutes=390))
    monkeypatch.setattr(mc, "enabled", lambda: collector)
    monkeypatch.setattr(mc, "_board", board)
    exchange = "NFO" if collector else "NSE"
    share_minutes._boards["NSE"] = board
    for minute in range(4):
        board.record({"PNB": [candle(minute, 100.0)]}, minute)
    clock(5, 50)
    assert share_minutes.today("PNB", exchange)[0] is False
    board.record({"PNB": [candle(4, 101.0)]}, 4)
    assert share_minutes.today("PNB", exchange)[0] is True


def test_a_missed_minute_is_asked_for_once_and_filled(clock, monkeypatch):
    asked = []

    def history(**k):
        asked.append(k["interval"])
        data = [
            {
                "timestamp": c.start,
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
            }
            for c in (candle(m, 100.0 + m) for m in range(8))
        ]
        return True, {"data": data}, 200

    monkeypatch.setattr(shared, "get_history", history)
    board = pool()
    for minute in (0, 1, 4, 5, 6):  # 2 and 3 were lost to a restart
        board.record({"PNB": [candle(minute, 100.0 + minute)]}, minute)
    clock(7, 30)
    assert len(rows_of(shared.today_candles("PNB", "NSE", "t", "upstox"))) == 2
    shared._answers.clear()
    assert len(rows_of(shared.today_candles("PNB", "NSE", "t", "upstox"))) == 2
    assert asked == ["1m"]


def test_a_cut_off_answer_never_marks_a_later_minute_untraded(clock):
    board = pool()
    clock(10)
    short = pd.DataFrame(
        {"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1]},
        index=pd.DatetimeIndex([OPENS + timedelta(minutes=2)]),
    )
    share_minutes.fill("PNB", "NSE", short, tf_session.now_ist())
    assert board.missing(2) == []
    assert board.missing(3) == ["PNB"]


def test_the_forming_candle_is_left_out_and_past_days_are_asked_for_once(clock, monkeypatch):
    asked = []

    def history(**k):
        asked.append((k["start_date"], k["end_date"]))
        stamp = OPENS.timestamp() - 86400
        return True, {"data": [{"timestamp": stamp, "close": 90.0}]}, 200

    monkeypatch.setattr(shared, "get_history", history)
    board = pool()
    for minute in range(7):
        board.record({"PNB": [candle(minute, 100.0 + minute)]}, minute)
    clock(7, 30)
    for _ in range(2):
        rows = rows_of(
            shared.finished_candles("PNB", "NSE", 5, "t", "upstox", tf_session.now_ist())
        )
        assert [r["close"] for r in rows] == [90.0, 104.0]
    assert asked == [("2026-12-16", "2026-12-20")]
