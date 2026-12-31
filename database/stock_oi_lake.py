"""Every F&O stock option's open interest through the day, one compact file per day (fork).

``db/stock_oi/date=2026-12-22/day.parquet``: one row per contract and reading.
`minute` is the minute the reading closes (IST), `price` the last price, and
`volume` the day's volume so far. `side` is CE, PE or FUT; the future's price is
what the strikes are centred on. The recorded indices and commodities are not
here: the OI Flow record holds theirs. Written by services/stock_oi.py.
"""

from database.minute_lake import MinuteLake

lake = MinuteLake(
    "STOCK_OI_DIR",
    "db/stock_oi",
    ["underlying", "expiry", "strike", "side", "symbol", "minute", "price", "volume", "oi"],
    sort_by="underlying",
)
