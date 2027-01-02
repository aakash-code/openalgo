"""One-minute candles of every F&O stock's contracts, one compact file per day.

``db/candles_1m/date=2026-12-22/day.parquet`` holds one row per contract and
minute: symbol, minute (IST), open, high, low, close, volume. A minute the
collector looked at in which the contract had not traded has empty prices, so
"no trade" and "not collected" are never confused. DuckDB reads the whole lake as one table::

    SELECT * FROM read_parquet('db/candles_1m/*/day.parquet', hive_partitioning=true)

The seven recorded indices and commodities are not here, their minutes being in
the OI Flow record and Historify already, but for the contracts the tick recorder
can reach (services/exchange_volume.py). One writer, the collector
(services/minute_collector.py).
"""

from __future__ import annotations

from database.minute_lake import MinuteLake

_lake = MinuteLake(
    "CANDLE_LAKE_DIR",
    "db/candles_1m",
    ["symbol", "minute", "open", "high", "low", "close", "volume"],
)
write_part = _lake.write_part
load_parts = _lake.load_parts
finish_day = _lake.finish_day
load_contract = _lake.load
load_contracts = _lake.load_many
minutes_of = _lake.minutes_of
days_kept = _lake.days_kept
unfinished_days = _lake.unfinished_days
prune = _lake.prune
summary = _lake.summary
