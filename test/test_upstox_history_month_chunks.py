"""Upstox 1m history chunks stay within one calendar month.

Upstox v3 refuses a 1-minute request whose end is more than one calendar month
after its start (UDAPI1148 "Invalid date range"): 31 Jan to 28 Feb is allowed,
31 Jan to 1 Mar is not. Fixed 30-day chunks crossed that line every February,
the refused chunk was skipped, and Historify stored the year without February.
"""

import logging
import os
import sys
from itertools import pairwise

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("API_KEY_PEPPER", "a" * 64)

import broker.upstox.api.data as data  # noqa: E402


def _ranges(
    monkeypatch, interval: str, start: str, end: str
) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    seen: list[tuple[pd.Timestamp, pd.Timestamp]] = []

    def fake_fetch(self, key, unit, value, chunk_start, chunk_end, *rest):
        seen.append((pd.Timestamp(chunk_start), pd.Timestamp(chunk_end)))
        return pd.DataFrame()

    monkeypatch.setattr(
        data.BrokerData, "_get_instrument_key", lambda self, s, e: "NSE_INDEX|Nifty 50"
    )
    monkeypatch.setattr(data.BrokerData, "_fetch_chunk_data", fake_fetch)
    data.BrokerData("token").get_history("NIFTY", "NSE_INDEX", interval, start, end)
    return seen


@pytest.mark.parametrize(
    ("interval", "start", "end", "months"),
    [
        ("1m", "2022-01-28", "2022-03-02", 1),
        ("1m", "2026-01-01", "2026-06-30", 1),
        ("15m", "2024-01-31", "2024-03-31", 1),
        ("30m", "2021-11-30", "2022-06-30", 3),
        ("1h", "2021-11-30", "2022-06-30", 3),
    ],
)
def test_chunks_cover_range_within_calendar_months(monkeypatch, interval, start, end, months):
    seen = _ranges(monkeypatch, interval, start, end)
    assert seen[0][0] == pd.Timestamp(start)
    assert seen[-1][1] == pd.Timestamp(end)
    for (_a_start, a_end), (b_start, _b_end) in pairwise(seen):
        assert b_start == a_end + pd.Timedelta(days=1), "chunks must not leave or overlap days"
    for chunk_start, chunk_end in seen:
        assert chunk_end <= chunk_start + pd.DateOffset(months=months), (chunk_start, chunk_end)


def test_31_january_chunk_ends_by_28_february(monkeypatch):
    seen = _ranges(monkeypatch, "1m", "2022-01-31", "2022-03-01")
    assert seen[0] == (pd.Timestamp("2022-01-31"), pd.Timestamp("2022-02-28"))


def test_daily_candles_keep_their_long_chunk(monkeypatch):
    seen = _ranges(monkeypatch, "D", "2020-01-01", "2022-12-31")
    assert seen == [(pd.Timestamp("2020-01-01"), pd.Timestamp("2022-12-31"))]


def test_a_history_request_that_works_writes_nothing_to_the_log(monkeypatch, caplog):
    """Ten progress notes a request were 38,000 lines in one session on 1 January 2027,
    so the log a fault is looked up in reached back one day."""
    candle = ["2026-06-01T09:15:00+05:30", 100.0, 101.0, 99.0, 100.5, 1200, 0]
    monkeypatch.setattr(data.BrokerData, "_get_instrument_key", lambda self, s, e: "NSE_EQ|TEST")
    monkeypatch.setattr(data, "_chunk_cache_get", lambda *a: None)
    monkeypatch.setattr(
        data,
        "get_api_response",
        lambda *a, **k: {"status": "success", "data": {"candles": [candle]}},
    )
    with caplog.at_level(logging.INFO, logger=data.logger.name):
        bars = data.BrokerData("token").get_history("SBIN", "NSE", "5m", "2026-06-01", "2026-06-01")
        data.logger.warning("the log is being watched")
    assert len(bars) == 1
    assert caplog.messages == ["the log is being watched"]
