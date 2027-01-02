# Where market data is already held

The broker's request limit is shared by every feature on the account. Read this
before building one: most of what a feature needs has been fetched already.

1. Look in the first table and read it from there.
2. If it is held but not for your symbols, widen the collector that holds it.
   One wider request costs less than a second collector.
3. Only ask the broker for something nobody holds. Give the file a row in the
   second table, and check `services/broker_allowance.py` before asking.

| You need | Read it from |
|---|---|
| Live price, open interest and volume of an option of a recorded market | `live_option_book.get_book().quotes(...)` |
| Live option chain of a recorded market, nearest expiry | `live_option_book.get_book().option_chain(...)` |
| Every minute of a recorded market's options | `database.oi_flow_db.load_day(...)` |
| Index, two futures and India VIX by the minute | `database.oi_flow_db.load_market_quotes(...)` |
| One-minute candles of a stock's options and future | `minute_collector.session_candles(...)` |
| Bars made from ticks, with the exchange's volume | `exchange_volume.tick_bars(...)` |
| Who bought and who sold, by the minute, adding up to the exchange's volume | `exchange_volume.settle_trades(...)` on `tick_trade_flow.minute_trades(...)` |
| Open interest of a stock's options through the day | `stock_oi.session(...)` |
| A finished day of any contract the evening save kept | `options_store_service.day_rows(...)` |
| Synthetic future of an index, any day | `synthetic_future_candles.candles(...)` |
| Vega lines and premium decay | `vega_analysis_service`, `premium_decay_service` |
| Today's one-minute candles of an F&O share or its future | `share_minutes.today(...)` |
| Today's 5-minute candles of a share or future, whoever holds them | `tf_today_candles.today_candles(...)` |
| The last days' finished 5-minute candles of one | `tf_today_candles.finished_candles(...)` |

A store answers "not held" apart from "held and empty". Treat the first as
unknown, never as zero.

## Our files that ask the broker

`scripts/fork_check.py` fails when one of our files asks and has no row here.

| File | What it asks for that nobody holds |
|---|---|
| `services/delta_spread_history_service.py` | Candles of the spread legs being charted |
| `services/delta_spread_service.py` | The chain a morning spread is chosen from |
| `services/evening_prices.py` | After the close, contracts no collector finished |
| `services/live_option_book.py` | Contracts the feed has not told yet |
| `services/market_read_service.py` | Its quotes when the recorder had none; one history fill |
| `services/minute_collector.py` | COLLECTOR: candles of stock options and futures, and of the index contracts tick capture can reach |
| `services/minute_gaps.py` | In the evening, the minutes the candle collector missed |
| `services/oi_expiries.py` | COLLECTOR: open interest of NIFTY's and SENSEX's five expiries after the nearest |
| `services/oi_flow_bulk.py` | COLLECTOR: recorded markets' options the feed did not tell |
| `services/oi_flow_recorder_service.py` | Minutes missed while OpenAlgo was down |
| `services/options_store_service.py` | COLLECTOR: a finished day of index options |
| `services/share_minutes.py` | COLLECTOR: today's minutes of every F&O share, and of their futures while the minute candle collector is off |
| `services/stock_oi.py` | COLLECTOR: stock options' open interest |
| `services/synthetic_future_candles.py` | Today's minutes of an index and of its at-the-money call and put; a day of the last week the evening save missed |
| `services/tf_boost_backfill_service.py` | Past days for the boost list |
| `services/tf_cpr_service.py` | Daily candles, once a day a share |
| `services/tf_future_liquidity_service.py` | Quotes of the listed shares' futures |
| `services/tf_today_candles.py` | Once a day, a share's 5-minute candles of the days before; a day the share pool does not hold whole |
| `services/tick_capture_service.py` | The strikes to record, at the start |
| `services/vega_analysis_service.py` | Candles no collector holds, for the name opened, and in the evening for NIFTY's and SENSEX's finished day |
| `services/vega_basis.py` | Previous closes and days no collector holds |
| `services/vega_volume.py` | Today's minutes of an index's nearest future |

Where each store lives and who writes it: [AUDIT.md](AUDIT.md).
