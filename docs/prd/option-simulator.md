# Option Simulator (replay a past day and trade it)

Status: plan, not built. Fork feature. Written 5-Dec-2026 after studying a
published options simulator end to end (chain, MTM, auto run, exits).

## What the trader gets

A page under Tools, `/tools/simulator`:

1. Pick an underlying, a date and a time. The market as it was at that minute
   appears: spot, futures, synthetic futures, ATM, ATM IV, straddle premium,
   and the option chain (price, IV, delta per strike) for each expiry live
   that day.
2. Move the clock: -1d, start of day, -2h, -30m, -15m, -5m, -1m and the same
   forward, end of day, +1d, or type an hour and minute. Auto run plays it:
   step 1m/5m/15m/30m/2h, every 1-5 s, until end of day, expiry or a set time.
   Pause, resume, cancel.
3. Trade: B or S on any strike, or a ready-made strategy (straddle, strangle,
   iron condor, credit spreads, the delta spread of /trading). A leg fills at
   the clock minute's price plus slippage. Lots, a multiplier, exit some or
   all lots, exit all, clear.
4. See: positions (entry, current or exit price and time, delta, P&L), booked
   and open P&L, margin, max profit and loss, break-evens, chance of profit,
   charges; a payoff chart (expiry line and target-date line, with IV, date
   and spot what-ifs); an MTM chart (P&L by minute against spot).
5. Save a session (the day, the trades, the result) and open it later.

Nothing here ever reaches a broker or the sandbox book.

## Decisions made up front

- **Its own book.** Practice trades live in their own table, never in
  `sandbox.db` positions or the live order path. No `place_order` import in
  this feature, pinned by a test.
- **Data is read, never fetched.** Only files and tables already on disk.
  No broker history calls, so no Upstox allowance used.
- **Step locally.** When a day is opened the browser receives that day's
  minute prices for the strikes near the money (about +-20 strikes, nearest 2
  expiries) in one compressed reply, and every step after that is computed in
  the page. A step outside that window asks the server once. The studied
  site calls its server on every step; this avoids it.
- **Fills are honest.** Default fill = that minute's close plus slippage
  (setting, default 0.25 pt per leg); the last traded time is shown, and a
  strike that has not traded for 5+ minutes is marked stale and refused for a
  new entry. A typed-in price is allowed and marked "manual".
- **Charges** from `sandbox/charges.py` (no I/O, already the contract), shown
  per leg and in the total. Gross and net P&L both shown.
- **Greeks** use the same Black-76 code as the live chain
  (`services/option_greeks_service.py`), forward from ATM put-call parity, so
  the simulator and /trading agree.
- **Margin** from the existing margin rules where they can price without a
  broker; otherwise marked "estimate". Never a broker call.

## Data

| Source | Covers | Has | Missing |
|---|---|---|---|
| `market-data/nifty_bt/nifty_<year>.parquet` (Mac) | NIFTY options + index, May 2021 - Dec 2026, 1 min | OHLC | OI, volume, VIX, futures |
| Options store (servers, since late Nov 2026) | NIFTY, BANKNIFTY, SENSEX near expiries | OHLC, OI, volume | longer history |
| Historify | index, futures, VIX if downloaded | OHLC | options |

So version 1 is NIFTY, 2021 onward, on the Mac. OI and PCR, max pain and the
OI chart show "no OI for this date" where the source has none; futures come
from Historify when present, otherwise synthetic futures only.

A small adapter layer reads every source into one shape, so a new source
(more underlyings, bought data) is one adapter:

```
day_index(underlying) -> trading days, expiries per day
day_frame(underlying, date, expiries, strikes) -> minute rows:
    minute, symbol, expiry, strike, type, open, high, low, close, oi?, volume?
spot_frame(underlying, date) -> minute OHLC of the index (+ futures, VIX if any)
```

Reads use DuckDB on the parquet files with the date filter pushed down; one
day of near strikes is a few MB uncompressed, sent gzipped.

## Build steps

1. **Data adapters + catalogue** (`services/simulator/data.py`): the parquet
   adapter, the options-store adapter, a cached list of days and expiries.
   Tests on a tiny fixture parquet.
2. **Replay core, no I/O** (`services/simulator/engine.py`): price-as-of a
   minute (last close at or before it, with its time), chain build, ATM,
   synthetic futures, IV and delta, fills with slippage, the book (open,
   partial exit, booked P&L), payoff and break-evens, MTM series. Pure
   functions like `services/risk/`; tested with vectors.
3. **Sessions table** (`database/simulator_db.py` + `upgrade/` migration):
   session (underlying, date, clock, settings) and legs (entry and exit time,
   price, lots, manual flag). Own SQLite file via `create_db_engine()`.
4. **API** (`restx_api/simulator.py`, `POST /api/v1/simulator`, `action`
   field like the delta-spreads endpoint): catalogue, day (the compressed
   minute block), chain-at, session save/load/list/delete. Session-cookie
   login for the page, rate limited, trader-worded errors.
5. **Page** (`frontend/src/pages/tools/Simulator.tsx`, one route, registered
   in `App.tsx`, `blueprints/react_app.py` and `lib/tools.ts`): clock bar,
   chain, positions, payoff (reuse Strategy Builder's payoff chart), MTM
   chart (openalgo-charts), auto run as a hook driving the local clock.
   Theme tokens only; Live/analyzer looks checked.
6. **Hardening**: react-doctor, fd-audit (DuckDB connections closed per
   request, no per-call threads), a test that no order path is imported,
   memory cap on the per-day cache.
7. **Check end to end** on the Mac: replay 3-Dec-2026 and compare a few chain
   prices and the short straddle P&L against the figures noted from the
   studied site (25850 CE 160.6 at 09:21 -> 105.9 at 10:02).

Later, not version 1: more underlyings when data exists, the server copy
(upload a chosen range; the server disk is small), alerts, strategy finder,
rolling straddle, share.

## Size

Steps 1-2 about a day, 3-4 half a day, 5 one to two days, 6-7 half a day.
Built and tested locally; nothing committed or deployed without approval.

## Open questions for the trader

1. Version 1 NIFTY only from the Mac data: fine, or is another underlying
   needed first?
2. Default slippage 0.25 pt per leg and charges on: fine?
3. Mac only for now, or upload a range (which years) to algo2 as well?
