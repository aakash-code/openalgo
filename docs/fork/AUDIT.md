# Audit of the fork's own features

What we built, which data each part reads, what was checked and what was found.
Update a row in the same commit as the fix, so the next session starts here and
does not check the same thing twice. Started January 2027.

## Status words

- **Fixed**: changed, with a test that fails on the old code where one is named.
- **Read**: the code was read and its tests pass; nothing wrong was found.
- **Partly read**: some of it has not been read yet.
- **To do**: not looked at yet.

Nothing here has been checked against the live server or live Upstox data. The
last section lists those checks.

## Features

| Feature | Its data comes from | Status |
|---|---|---|
| Writer Flow page and its three indicators | `oi_flow.duckdb` | Partly read |
| Vega Analysis page, Vega window, Vega Difference | StockMojo, or stored and broker candles | Partly read; symbol names fixed |
| Premium Decay page | StockMojo, or stored and broker candles | Read; screens checked |
| Smart OI page and indicator | StockMojo, or `oi_flow.duckdb` | Read; phone layout fixed |
| Option Simulator | Stored option days | Fixed: reasons and retry |
| Delta Spreads panel, live and past days | Option chain, positions, Historify | Fixed |
| TradeFinder panel, Boost Strikes, M Score | TradeFinder lists, the share pool | Fixed |
| Market Read | `oi_flow.duckdb` | Partly read |
| Option Levels, Confluence Levels, OI Profile on chart | Exchange files, live book | Partly read |
| OI Change | Exchange files, `oi_expiries`, `oi_flow.duckdb` | Read; symbol names fixed |
| ATM Straddle VWAP | The chart's own candles | Fixed: past expiries |
| RSI Divergence | The chart's own candles | Read |
| Synthetic futures, indicator Timeframe, second candles | Stored and broker candles | Server side read; page code to do |
| OI Flow recorder, live book, tick capture | Broker quotes and feed | Partly read |
| Minute collector, stock OI, later expiries | Bulk one-minute candles | Fixed: old days dropped |
| Options store, evening save | Broker history | Fixed: size limit |
| Expired F&O downloads | Upstox and Dhan expired data | Fixed: names, weekly mark |
| Signals, signal summary | The platform's own orders | Read |
| NSE events | NSE | Fixed: half answers |
| Sandbox margins | Broker margin, underlying quote | Fixed: index price; rest partly read |
| Owner Lock, feed repair, StockMojo services, straddle strategy | Various | To do |

## Where each store lives

Every contract's data has one writer. Two stores can hold the same contract, but
not the same measurement, so neither can stand in for the other.

| Store | What it holds | Written by | Kept for |
|---|---|---|---|
| `db/oi_flow.duckdb` | Open interest, premium and volume of recorded markets' options by the minute | `oi_flow_recorder_service` | See `database/oi_flow_db.py` |
| `db/historify.duckdb` | One-minute and daily candles: downloads, index options every night, expired contracts | `options_store_service`, `expired_fno_service`, Historify | The options store's own limits |
| `db/ticks` | Every tick with five-level depth, one folder a day | `tick_capture_service` | For good: move old days off the disk yourself |
| Candle lake | One-minute candles of stock options and futures | `minute_collector`, `minute_gaps`, `evening_prices` | `MINUTE_CANDLES_KEEP_DAYS` |
| Stock OI lake | Open interest of stock options through the day | `stock_oi` | `MINUTE_CANDLES_KEEP_DAYS` |
| `db/oi_expiries` | Open interest of NIFTY's and SENSEX's five later expiries | `oi_expiries` | `MINUTE_CANDLES_KEEP_DAYS` |
| `db/tf_boost_snapshots.duckdb` | TradeFinder's ranked lists every 30 seconds | `tf_boost_snapshot_service` | For good |
| Memory only | Today's minutes of F&O shares | `share_minutes` | The day |

Known duplicate: the recorder's `oi_flow.duckdb` and the nightly options store both
hold the recorded indices' near strikes. The first has the live quote of each
minute and the second the exchange's finished candles, so both stay.

## Found and fixed

| # | What was wrong | What it did | Test |
|---|---|---|---|
| 1 | The options store's size limit measured the file again after each delete, and the file does not shrink at once | Over the limit, every stored day was deleted instead of the oldest | `test_options_store.py` |
| 2 | TradeFinder asked history for about 190 futures and 190 shares, one by one, every five minutes | One round took about 25 minutes, and other background reads waited behind it | `test_tf_shared_candles.py` |
| 3 | After the close, every refresh of the panel asked for all of them again | Requests all evening with nothing new to read | `test_tf_shared_candles.py` |
| 4 | The first candle could be read before 09:20 and kept for the day | A wrong first-candle range all day | `test_tf_shared_candles.py` |
| 5 | Momentum signals were read from a candle still forming | A badge could appear, be counted and vanish | `test_tf_shared_candles.py` |
| 6 | On expiry day the expiring future was skipped | Liquidity and signals read next month's contract | `test_tf_future_liquidity.py` |
| 7 | Renamed shares were asked for by TradeFinder's old name | No pivot, first candle or direction for them | none |
| 8 | Delta Spreads paired a short with a long held under another product | An exit would have opened a new short and left the long | `test_delta_spread_pick.py` |
| 9 | A flip closed the spread before checking that the other side's size was allowed | The trader could be left with no position | `test_delta_spread_pick.py` |
| 10 | Past Delta Spreads took 15:30 as every expiry's close | Wrong delta near expiry from August to early December 2026 | `test_delta_spread_history.py` |
| 11 | Expired SENSEX50 was stored as SENSEX, BAJAJ-AUTO as BAJAJAUTO | Contracts under the wrong name | `test_expired_fno_symbols.py` |
| 12 | An expiry was called weekly when it fell on a Thursday | Wrong mark since NIFTY moved to Tuesday | `test_expired_fno_symbols.py` |
| 13 | Names with digits (360ONE, NIFTYNXT50, SENSEX50) were misread in several places | Missing open interest or candles for them | `test_nse_oi_bhavcopy.py`, `optionIndicatorSymbols.test.js` |
| 14 | ATM Straddle VWAP used NIFTY's Tuesday for every underlying's past days | No past straddle for SENSEX or BANKNIFTY | `optionIndicatorSymbols.test.js` |
| 15 | The Sandbox asked for an index's price as if it were a share | The margin of an index option sale used the strike, after two wasted requests | `test_sandbox_option_underlying.py` |
| 16 | One refused NSE list was kept as the whole day's answer | Results or ex-dates missing until midnight | `test_nse_events_fetch.py` |
| 17 | NIFTY's and SENSEX's later-expiry files were never pruned | They grew for good | `test_oi_change.py` |
| 18 | The Simulator showed "status code 404" in place of the server's reason, with no retry | The trader could not tell what to do | `simulator.test.ts` |
| 19 | On a phone, Smart OI's legends covered half of its lower charts | Unreadable | seen in a browser |

Contracts already stored under a wrong name (row 11) are not renamed by the fix.
Download those expiries again.

## Left open

- `db/ticks` and `db/tf_boost_snapshots.duckdb` keep every day and have no limit.
- The nightly fill marks a contract's day as the store's own even when the trader
  had already downloaded that day, so the store's limits can later delete it.
- The Simulator's 75-lot start date for NIFTY needs the NSE circular.
- RSI Divergence counts a candle that touches both the target and the stop as a
  target hit, as the Pine study it came from does. Which came first is unknown, so
  its results can read better than they were.
- The signal summary and the TradeFinder recorder end at 15:30, while stock
  options trade to 15:45.

## Checks run on this work

The fork's tests, the frontend's tests and the gthread suite pass, except ten
deployment tests that start the eventlet web server: they fail the same way without
these changes, on a machine where that server does not start. The five pages were
opened in a browser with made-up prices, in light and dark, at desktop and phone
width. Analyzer colours and the `/trading` panels were not.

## To check on the live server

1. 09:16: the log says "share minutes: following ... names on NSE".
2. 09:20 to 09:25: first-candle and direction badges fill within a minute or two.
3. During the day: "Broker calls by our option tools" shows fewer history calls.
4. After 15:45 with the TradeFinder panel open: no new history calls.
5. Before the next nightly trim: the size of `db/historify.duckdb` against
   `OPTIONS_STORE_MAX_MB`, and how many days the options store still holds.
