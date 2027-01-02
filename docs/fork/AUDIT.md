# Audit of the fork's own features

What we built, which data each part reads, what was checked and what was found.
Update a row in the same commit as the fix, so the next session starts here and
does not check the same thing twice. Started January 2027.

## Status words

- **Fixed**: changed, with a test that fails on the old code where one is named.
- **Read**: the code was read and its tests pass; nothing wrong was found.
- **Partly read**: some of it has not been read yet.
- **To do**: not looked at yet.

The section "Checked on the server's own data" says what was compared with real
recorded prices. Nothing has run on a live market yet: the last section lists
those checks.

## Features

| Feature | Its data comes from | Status |
|---|---|---|
| Writer Flow page and its indicators | `oi_flow.duckdb` | Fixed: old symbol's data, MCX units and hours |
| Vega Analysis page, Vega window, Vega Difference | StockMojo, or stored and broker candles | Fixed: refused contracts, symbol names |
| Premium Decay page | StockMojo, or stored and broker candles | Read; screens checked |
| Smart OI page and indicator | StockMojo, or `oi_flow.duckdb` | Read; phone layout fixed |
| Option Simulator | Stored option days | Fixed: reasons and retry, use on a phone |
| Delta Spreads panel, live and past days | Option chain, positions, Historify | Fixed |
| TradeFinder panel, Boost Strikes, M Score | TradeFinder lists, the share pool | Fixed |
| Market Read | `oi_flow.duckdb` | Read |
| Option Levels, Confluence Levels, OI Profile on chart | Exchange files, live book | Fixed: repeated loads |
| OI Change | Exchange files, `oi_expiries`, `oi_flow.duckdb` | Read; symbol names fixed |
| ATM Straddle VWAP | The chart's own candles | Fixed: past expiries |
| RSI Divergence | The chart's own candles | Read |
| Synthetic futures, indicator Timeframe, second candles | Stored and broker candles | Server side fixed: tick volume; page code not read |
| OI Flow recorder, live book, tick capture | Broker quotes and feed | Fixed: refused contracts |
| Minute collector, stock OI, later expiries | Bulk one-minute candles | Fixed: old days dropped |
| Options store, evening save | Broker history | Fixed: size limit, whose day it is |
| Expired F&O downloads | Upstox and Dhan expired data | Fixed: names, weekly mark |
| Signals, signal summary | The platform's own orders | Read |
| NSE events | NSE | Fixed: half answers |
| Sandbox margins | Broker margin, underlying quote | Fixed: index price, feed resubscribe |
| Owner Lock | Its own table | Fixed: too many tries |
| Feed repair | The broker feed | Fixed: repeated rebuilds |
| StockMojo services | StockMojo | Read |
| Straddle VWAP strategy | Orders and quotes over the API | Fixed: single legs left open |

## Where each store lives

Every contract's data has one writer. Two stores can hold the same contract, but
not the same measurement, so neither can stand in for the other.

| Store | What it holds | Written by | Kept for |
|---|---|---|---|
| `db/oi_flow.duckdb` | Open interest, premium and volume of recorded markets' options by the minute | `oi_flow_recorder_service` | See `database/oi_flow_db.py` |
| `db/historify.duckdb` | One-minute and daily candles: downloads, index options every night, expired contracts | `options_store_service`, `expired_fno_service`, Historify | The options store's own limits |
| `db/ticks` | Every tick with five-level depth, one folder a day | `tick_capture_service` | For good: move old days off the disk yourself |
| Candle lake | One-minute candles of stock options and futures, and of the index contracts the tick recorder can reach | `minute_collector`, `minute_gaps`, `evening_prices` | `MINUTE_CANDLES_KEEP_DAYS` |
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
| 20 | The straddle strategy forgot a leg whose partner was not sold, or whose buy-back failed | A single short leg left open with nothing watching it | `test_straddle_vwap_strategy.py` |
| 21 | When most of the feed was stale it was rebuilt every three minutes, for good | Every symbol dropped and taken again each time | `test_ws_stale_feed_recovery.py` |
| 22 | The option book and tick capture counted a contract the feed refused as taken | It had no live price all day, and the book asked the broker for it instead | `test_live_option_book.py`, `test_tick_capture_subscriptions.py` |
| 23 | One minute without an expiry, price or option chain dropped an underlying's whole window | A minute of every contract lost, and broker calls in its place | the same two files |
| 24 | Tick capture kept the API key it started with | Nothing captured after a new key, until a restart | `test_tick_capture_subscriptions.py` |
| 25 | A bar made from ticks left out the volume of its first tick | Second candles of a quiet contract showed no volume | `test_ticks_store.py` |
| 26 | Volume traded while a strike was outside the recorded window was read as one trade when it came back | One minute with up to hours of volume, in second candles and in Writer Flow's traded side | `test_ticks_store.py`, `test_tick_trade_flow.py` |
| 27 | Vega Analysis kept a past day although the broker had refused some contracts | That day drawn without them for good | `test_vega_basis.py` |
| 28 | One stock with odd data stopped the evening's vega run | Every stock after it stayed without the day | `test_vega_history.py` |
| 29 | The Sandbox took a user as subscribed once any new symbol was taken | Symbols refused before it had no live fills | `test_sandbox_feed_resubscribe.py` |
| 30 | The nightly fill claimed a day the trader had downloaded | The store's limits could delete the trader's own candles | `test_options_store.py` |
| 31 | Writer Flow indicators kept the old symbol's strikes after the chart moved | Another underlying's levels on the chart until the answer came | `writer_flow_live.test.mjs` |
| 32 | Confluence Levels asked for the same past days again while they were loading | Repeated requests to our own server | `confluence_levels.test.mjs` |
| 33 | The Writer Flow page used NSE's hours, lakh and 50-point strikes for every market | MCX not refreshed after 15:31, its moves almost colourless, "0.00L" under the pointer | `test_writer_flow_api.py`, `writerFlowUnits.test.ts` |
| 34 | One failed refresh replaced the Writer Flow page with an error | The day vanished from the screen | seen in the code |
| 35 | The Simulator's buy and sell buttons showed only under a mouse pointer, and its settings ran off a phone's screen | No trade could be placed from the chain on a phone | seen in a browser |
| 36 | Too many wrong Owner Lock tries were answered with a web page | The screen could not say to wait | `test_owner_lock.py`, `api.test.ts` |
| 37 | Tick capture let go of a contract when the price moved away from its strike | 3% to 4% of all volume was in no tick | `test_tick_capture_subscriptions.py` |
| 38 | Volume from ticks was not the exchange's: trades at the turn of a minute counted in the next one | Second candles and Writer Flow's traded side held 93% to 99% of it | `test_exchange_volume.py`, `test_writer_flow_cache.py` |

Contracts already stored under a wrong name (row 11) are not renamed by the fix.
Download those expiries again.

## Left open

- `db/ticks` and `db/tf_boost_snapshots.duckdb` keep every day and have no limit.
- Days the nightly fill claimed before row 30 was fixed stay marked as the store's.
- The straddle strategy's day P&L and trade count start again when it restarts.
- A server that runs an uploaded copy of the straddle strategy needs the file
  uploaded again: an update of OpenAlgo does not replace it.
- The Simulator's 75-lot start date for NIFTY needs the NSE circular.
- RSI Divergence counts a candle that touches both the target and the stop as a
  target hit, as the Pine study it came from does. Which came first is unknown, so
  its results can read better than they were.
- The signal summary and the TradeFinder recorder end at 15:30, while stock
  options trade to 15:45.
- The collector's first candle of a stock contract's day lacks its first trades, as
  the broker's live candles do: 5% to 10% of the 09:15 volume, and the open price can
  be a later trade's. Contracts tick capture records are corrected, stocks are not.
- About one option contract-day in 600 opens with the day before's running total.
  Its minutes are right, but its second candles show each minute's volume in one bar.

## Checks run on this work

The fork's tests, the frontend's tests and the gthread suite pass, except ten
deployment tests that start the eventlet web server: they fail the same way without
these changes, on a machine where that server does not start. The new tests were run
on the old code and fail there. The five pages were opened in a browser with made-up
prices, in light and dark, at desktop and phone width, and Vega Analysis, Writer Flow
and the Simulator in Analyzer colours too. The `/trading` panels were not opened, and
the eval suites were not run.

## Checked on the server's own data

On 2-Jan-2027, with the market shut, on copies of the server's databases and its
recorded ticks. Nothing on the server was changed.

- One-minute volume made from ticks, against the exchange's candles for about 120 to
  150 option contracts a day: the old code read 52% to 99% of it. The first version of
  fix 25 found every trade but put volume missed in a recording break (row 26) in one
  bar. Waiting time between arrivals tells the two apart; time between trades does not.
- Volume after fix 38, with the collector's candles made from history and the first
  one of the day cut short as the broker's are: 46,011 of 46,020 minutes of 118
  contracts on 1-Jan-2027 equal the exchange's, none has more, and 99.9999% of the
  volume is there. The ticks alone held 97% of NIFTY's and 93% of BANKNIFTY's. Writer
  Flow lets the trades decide 7,157 steps instead of 7,181.
- Prices from ticks agree with the exchange's closes.
- The recorder's open interest on 1-Jan-2027, 478,622 readings of seven underlyings: a
  median 0.00% to 0.28% from the exchange's candles, no reading stored twice.
- Writer Flow answered for all seven, Market Read for three days, both the same as the
  old code. No broken candle in the options store.
- The feed was rebuilt every 30 minutes after the last market shut, 13 times that
  evening. Harmless, but noise in the log.

## To check on the live server

1. 09:16: the log says "share minutes: following ... names on NSE".
2. 09:20 to 09:25: first-candle and direction badges fill within a minute or two.
3. During the day: "Broker calls by our option tools" shows fewer history calls.
4. After 15:45 with the TradeFinder panel open: no new history calls.
5. "the rest are sent again next minute" in the log stops within a few minutes of
   the broker login.
6. Before the next nightly trim: the size of `db/historify.duckdb` against
   `OPTIONS_STORE_MAX_MB`, and how many days the options store still holds.
