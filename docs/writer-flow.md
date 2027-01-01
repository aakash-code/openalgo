# Writer Flow: what option writers did at each strike, through the day

The OI Profile shows open interest at one moment. Writer Flow shows what
changed and for how long, strike by strike: where call writers have been
covering for the last 20 minutes, where put writers keep adding underneath,
which strike has not moved for 10 minutes. It is a separate feature with its
own recorder and database; it does not change the OI Profile.

How to read it on the chart is in [writer-flow-guide.md](writer-flow-guide.md).

It is drawn in two places, both reading the same record:

- **On the `/trading` chart**, where a strike is a price and the record is in
  time, so the flow lines up with the candles.
- **At Tools > Writer Flow** (`/writerflow`), a full page for studying the day.

## On the chart

Chart the index (NIFTY, BANKNIFTY, SENSEX on `NSE_INDEX` / `BSE_INDEX`) and
click **Writer Flow** in the toolbar, beside OI Profile. It turns on both
halves below, and off again; the gear beside it opens the settings. Both are
also in Indicators, to add one without the other:

- **Writer Flow**, on the candles.
  - Behind them, each strike carries a thin strip per step: calls just above
    the strike line, puts just below. Green is flow that helps the index (call
    writers covering, put writers adding), red is flow that weighs on it (call
    writers adding, put writers covering). The stronger the colour, the more
    open interest moved; moves under 8% of the day's typical size are left out
    so the strips show where something happened.
  - At the right edge, each strike's current streak: a bar as long as the open
    interest it has moved, with its minutes ("C 8m" for calls, "P 12m" for
    puts) once it has run five minutes. A small grey tick is a steady side.
    Hover a strike for the reading in words.
  - Diamonds where a writing or covering streak reached 10, 15 and 20 minutes,
    larger for longer.
  - Settings: the underlying (blank follows the chart), the step, calls, puts
    or both, and each layer on or off.
- **Writer Flow Totals**, in its own pane: the call and put open interest
  change since the record began (lakhs), and for every bar the put change
  minus the call change: green when puts were added faster than calls.

Strikes sit at their own price, so on a futures chart, which trades at a
premium to the index, the strips sit that premium below the candles they
belong to. The index chart is the one these read best on.

The chart asks `/writerflow/api/flow` once a minute while the tab is in front;
both indicators, and every chart of the same underlying, share one request.
The module is `strategies/indicators/writer_flow_live.js`, loaded at runtime
like every custom indicator; it ships with OpenAlgo beside the OI Profile.

## The page

Tools > Writer Flow: the strike ladder (calls left, puts right, bars for the
current streak), the strike-by-time picture for calls and puts with the price
path and the streak markers, and the call and put change per step with the
price line. It refreshes every minute during the session and shows the strikes
the recorder is watching now.

## Turning the recorder on

Off by default. In `.env`:

```
OI_FLOW_RECORDER_ENABLED=true
OI_FLOW_UNDERLYINGS=NIFTY:NSE_INDEX,BANKNIFTY:NSE_INDEX,SENSEX:BSE_INDEX
OI_FLOW_STRIKES_AROUND_ATM=15
```

Restart OpenAlgo. Every minute that the underlying's options market is open (the
market calendar's hours: F&O to 15:40 as shipped (15:45 since 7-Dec-2026, set
under Admin, Market Timings), MCX to 23:55, holidays and special
sessions included) it takes
one option-chain answer per underlying and stores, for every contract within
the strike window around ATM, the open interest, premium, volume, lot size and
the underlying's price. Volume is the day's running total. A contract that has
not traded yet today is stored with no volume and NSE's settled open interest:
until its first trade the option chain still reports the session before (its
last price and whole volume). The recorder knows such a contract by its own
last reading of that session (the closing minute's, which it reads live just
after the close) or, on a series' first day, when it recorded
another expiry the day before, by the exchange's file of that session. The
exchange's file is loaded when OpenAlgo starts; a minute recorded before it is
ready fetches it once, so the first minute after a restart is corrected too.
The cost is one broker call per underlying per minute,
about 4% of Upstox's half-hour request allowance for three underlyings.

Minutes it did not catch are filled from one-minute history (one call per
contract, paced by the shared history gate): the morning, when it is started
during the session, and any minute missed after that. Every five minutes, and
once at 15:35, it lists the minutes since 09:15 that hold nothing, leaving the
last two to the live beat, and asks history for them, for the contracts
recorded within five minutes either side of the gap: a gap during a fast move
is filled for the strikes that were near the money then, not now. A minute is
asked for twice at most, so a holiday or a broker outage does not cost calls
all day. With nothing missing it makes no broker call at all. A minute the
live recorder already holds is never overwritten by history, and a candle with
no open interest reading is skipped rather than stored as zero. A filled minute
holds the day's volume, as a live minute does. It follows the contract's last
stored reading before the gap: history's own running total and open interest
can disagree with the live record, so a filled minute takes that reading's
volume plus what history says traded since, its open interest plus history's
change since, and the price of the last trade. With nothing traded since, it
repeats the stored reading. A gap with no stored reading before it (the
morning, or a whole past day) is filled from history alone.

A minute goes missing when OpenAlgo is starved of CPU or restarted. On
16-Oct-2026 a machine at a load average of 103 held the beat back from 12:32
to 12:35, and a restart cost 12:15; the next fill restored all five minutes
for NIFTY, BANKNIFTY and SENSEX within four minutes.

A minute whose option chain fails, or comes back after its minute has ended,
is stored from the live option book instead (`OI_BOOK_ENABLED`): the
contracts the feed updated during the minute, as they stood at its boundary,
with the underlying's price from the same instant (`source = feed`). A
contract whose last trade was on an earlier day is not taken: Upstox re-sends
each contract's last state when a subscription starts, and that open interest
need not be NSE's (7-Dec-2026 09:15, NIFTY08DEC2625600PE: 8,067,735 against
NSE's 7,125,170). The book
holds the strikes around the price, which are the ones the readers use; the
far strikes of a whole-chain record are missing from that minute. Before
this, such a minute was dropped and left to the gap fill. On 7-Dec-2026, with
seven underlyings recorded whole one after another, NIFTY had no live reading
for 48 of 385 minutes, and MIDCPNIFTY, fifth in line, for 325. Each of those
fills asked history once per contract, from the same Upstox allowance the
chains wait on. A minute counts as held once it has 80% of the contracts of a
typical minute, or of the window a fill supplies (ATM +-15) when that is
smaller, so a whole-chain record no longer asks history again for minutes
that were filled or stored from the feed.

The record lives in `db/oi_flow.duckdb` (`OI_FLOW_DATABASE_PATH` to move it).
A strike that drifts outside the window as ATM moves keeps what was recorded
for it and is sampled again when it is back inside. Until then its present is
unknown, which is not the same as steady: the page leaves it out, and the
chart keeps its history behind the candles but draws no current streak for it.

DuckDB lets one process hold the file, and that is OpenAlgo while it runs. To
look at the record from a script, copy the file (with its `.wal`) and open the
copy. Each minute is written in one transaction, so nothing reads half a
minute.

## How a strike is read

Open interest alone cannot tell a writer from a buyer, so a strike side (call
or put) is read from its OI and its premium together:

| OI | Premium | Reading |
| --- | --- | --- |
| up | down | **Writing**: writers adding |
| down | up | **Covering**: writers exiting |
| up | up | Buying: buyers adding |
| down | down | Unwinding: buyers exiting |
| up or down | unchanged | Adding or reducing: side unclear |
| below the noise floor | any | **Steady** |

The noise floor is the larger of 0.5% of what the strike side held and 5 lots.
Open interest has no measurement noise, every change is contracts traded, so
the floor only mutes moves too small to matter: at 2% it read 63% of the
minutes near NIFTY's ATM on 16-Oct-2026 as steady although OI changed in
80-85% of them; at 0.5%, 30%.

**A streak** follows the direction of OI, and its reading comes from the
premium across the whole streak, not minute by minute. A strike whose OI fell
for 40 minutes while its premium rose overall reads "covering for 40 minutes",
however much the premium wobbled in between. A streak ends when OI moves
against it by more than the noise floor, or after 5 minutes without a
meaningful move. Covering arrives in chunks: on 16-Oct-2026 the NIFTY 23000 CE
covered for half an hour with quiet minutes in between, and a stricter rule
split it into pieces too short to notice.

**Steady for** is the time since the strike side's last meaningful move.

**The step** follows how often the exchange updates OI for that underlying,
measured from the day's own data: on 16-Oct-2026 NIFTY's ATM options changed
OI in 80-85% of minutes (a one-minute step), SENSEX's in about 37% and
CRUDEOIL's in about 24% (three minutes). Reading SENSEX by the minute would
call two minutes in three "steady" when it is only waiting for the next update.

**Events** are raised when a writing or covering streak reaches 10, 15 and 20
minutes.

Every threshold above is a setting (`FlowSettings` in
`services/oi_flow_analysis.py`).

### Reading the side from the trades (opt-in)

When tick capture is on ([tick-capture.md](tick-capture.md)), Writer Flow can
read who acted from the trades instead of guessing from the premium. A trade
at or above the offer standing before it was a buyer in a hurry; one at or
below the bid, a seller. Trades inside the spread are kept apart and never
guessed. Between two OI readings:

| OI | Trades lean | Reading |
| --- | --- | --- |
| up | sellers | **Writing** |
| down | buyers | **Covering** |
| up | buyers | Buying |
| down | sellers | Unwinding |

The trades decide only when at least half the volume traded at the bid or the
offer and the lean, (bought - sold) / (bought + sold), is at least 0.10.
Otherwise the premium reading above stands. A streak's reading comes from the
trades summed across it, in the same way.

Turn it on for every view with `WRITER_FLOW_READ_TRADES=true` in `.env`, or
per request with `trades=on|off` on `/writerflow/api/flow`. The answer carries
`trades`: steps that had trades, steps they decided, and how often they agreed
with the premium. A heatmap cell the trades decided keeps the premium's
reading as `premium_cls`, with the lean as `trade_lean`.

What it found, NIFTY 18-20 Nov 2026 (`scripts/writer_flow_trade_check.py`):

- Exchange OI is published once a minute (median gap 60.1 s), so ticks do
  not make OI itself finer. They add who traded between two readings.
- About 89% of option volume traded at the bid or the offer.
- Where the trades decided, they agreed with the net-of-index premium reading
  on only 50-52% of steps: the premium was a weak guide to who acted.
- Against the index's move over the next 15 and 30 minutes, no reading was
  reliably better over three days. That needs 20-30 sessions, which the
  check script collects in `log/writer_flow_reading_check.csv` (until 23-Nov,
  `log/writer_flow_trade_check.csv`), one run per day at 16:00. While OpenAlgo
  runs it keeps the record open, so the script reads a copy (see
  `OI_FLOW_DATABASE_PATH` in [eod-data-check.md](eod-data-check.md)).

Measured again on 23-Nov-2026 across every recorded day (26 sessions of
NIFTY, BANKNIFTY and SENSEX from 16-Oct; trades on 18-23 Nov), as the rank
correlation of each minute's signed flow within five strikes of the money
with the index's move:

| Reading | Same minute | Next 5 min | Next 15 min |
| --- | --- | --- | --- |
| Raw premium | 0.60 to 0.81 | about 0 | about 0 |
| Net of the index (default) | about 0 | +0.03 (NIFTY, positive on 18 of 25 days) | about 0 |
| Trades | 0.57 to 0.75 | about 0 | about 0 |

**How accurate the heatmap's amounts are.** Summed over the day, each
strike's cells were held to NSE's own day change (that day's closing file
less the previous one's), for every strike read from the open to the close,
on 23 days each of NIFTY and BANKNIFTY (16-Oct to 23-Nov-2026). The typical
strike differed by 0.56% of its OI on BANKNIFTY and 1.47% on NIFTY. Split
by where it arises:

- Between our first and last readings: 0.00% on every day. The cells carry
  exactly the change recorded; drawing loses nothing.
- Before the first reading: 1-4% on some days in late October, when the
  first reading came after the opening minute; 0.00% on every day from 12 Nov.
- After the last reading: 0.2-1% most days, up to 4.5% on 20 Nov. NSE
  settles its official figure after 15:40; the live feed never carries that
  last step (docs/eod-data-check.md).

So the sizes are right. What the colour says is a reading of who acted, and
its forecasting value is the table below.

The raw and trade readings mostly repeat the candle: a call bought at the
offer while the index rises is the rise itself. The net reading is the only one
that adds anything the candles do not show, and only a little. So it stays the
default and the trade reading stays off; turn it on to see who was pressing,
not as a better forecast. Moving OI that no reading can place (adding or
reducing at an unchanged premium) is under 5% on most days and is left blank.

Being the one in a hurry is not the same as opening the position: when OI
rises, both sides of each trade opened one. The trade reading names the side
that was pressing, which is the motivated side, not the only one.

## What it showed on its first morning

NIFTY, 16-Oct-2026, 09:15 to 10:44, ATM plus or minus 3 strikes:

- 09:25 to 09:35: call writers adding as NIFTY opened, 23000 CE +89.6L in 10
  minutes and 22950 CE +64.5L in 20.
- From about 10:00: call writers covering through the rally, 23000 CE -53.3L
  and 22950 CE -50.2L in 15 minutes.
- At 10:44: put writers holding underneath, 23100 PE writing for 45 minutes
  (+88.8L) and 23150 PE for 46 minutes (+51.9L).

## What is trusted, and what is not

A wrong number on screen is worse than a missing one, so anything that is not
a reading is treated as no reading (`reading_oi`, `reading_ltp` in
`services/oi_flow_analysis.py`):

- The option chain answers 0 for a contract whose quote did not come back.
  The recorder does not store a leg with neither open interest nor a price,
  and the analysis reads a 0 after a contract has held OI as no reading.
  Otherwise one dropped quote drew the strike's whole OI as covered, then
  written back a minute later.
- A premium of 0 is a contract not traded yet, not a price: the side is shown
  as unclear rather than read from a leap from nothing.
- A contract unseen for longer than the quiet break starts over from its next
  reading instead of drawing hours of change as one step.
- A one-minute history candle holds the state at the end of its minute, which
  the live recorder reads a minute later (live OI at t matched the candle
  labelled t-1 in 25 of 35 minutes on 16-Oct-2026). Filled minutes are stored
  at the candle's minute plus one.
- Numbers that are not finite are never stored.
- One process writes the record. The recorder claims `<record>.writer` with an
  OS file lock for its life; a second process (an old one still shutting
  down, or a second copy) does not start recording and logs why.

## Hours and units come from OpenAlgo, not from this code

- **Hours**: each underlying records while its options market is open, as
  `database/market_calendar_db.get_effective_session_window` gives it (the
  same calendar `/api/v1/market/timings` serves): F&O to 15:40 as OpenAlgo
  ships it, which matched the closing auction from 03-Aug-2026; F&O has
  traded to 15:45 on a normal day since 07-Dec-2026, so set NFO and BFO to
  15:45 under Admin, Market Timings to record the last minutes. Also MCX
  09:00 to 23:55, trading holidays, the MCX
  evening session on an NSE holiday, and special sessions. The recorder asks
  once per exchange per day; if the calendar cannot be read it uses the
  calendar module's own defaults.
- **Options exchange**: `services/option_symbol_service.get_option_exchange`
  (NSE_INDEX to NFO, BSE_INDEX to BFO, MCX to MCX, and the rest).
- **MCX's underlying price**: MCX lists no spot, so history-filled minutes take
  the near-month future through `resolve_underlying_quote`, as the live chain
  does.
- **Open interest units**: NFO and BFO quote quantity, MCX quotes lots, and
  no OpenAlgo API states which (see
  `docs/audit/broker-exchange-separation-audit.md`). The analysis reads it
  from the data: a contract whose readings are all whole lots is in quantity,
  otherwise in lots (`oi_lot`). Before this, a "five lots" noise floor became
  500 on CRUDEOIL and every MCX minute read steady. The API reports the unit
  (`oi_unit`: `quantity` or `lots`) and the chart and the page show lakh qty or
  lots to match. Never "contracts": the exchange counts one lot as one
  contract, so NIFTY quantity called contracts read 65 times too high.
- **Premium ticks**: no tick size is assumed; prices sit on their tick grid, so
  only floating-point noise is ignored.

## Answers are built once per write

Every refresh used to rebuild the whole day (0.5 to 0.9 s at 13:00 on
16-Oct-2026, growing through the session, repeated for every open chart).
`services/writer_flow_service.py` keeps each answer, as the bytes sent, until
its underlying's write count moves; two viewers asking at once wait on one
build; after each write the recorder rebuilds only the views a chart asked for
in the last 150 seconds, which is a chart still open (it asks every minute).
Answers are sent gzipped (160 KB became 30 KB), and the chart asks with
`lite=1`, leaving out the per-cell readings it does not draw.

### A new minute reaches the chart within about a second

After each write the recorder rebuilds the views being watched and then
announces `writer_flow_update` with the underlying over Socket.IO
(`services/oi_flow_recorder_service._announce`). The chart indicator hears it
through `onServerEvent` and fetches at once, served from memory because the
rebuild came first. Before, it found the minute at its own 60-second poll,
counted from when the chart was opened: anywhere from 5 to 60 seconds after
the reading. The poll stays as the safety net and is pushed back a full beat
after each announcement, so an announced minute is not fetched twice. A
failed announcement is logged and never stops the minute beat.

The exchange itself updates open interest about once a minute (every three
for SENSEX), so this is as current as the data gets.

### Flicking through symbols does not stall the platform

A build is still 0.5 to 0.8 s of Python: measured on 16-Oct-2026's full days,
NIFTY 0.62 s (24,216 rows), BANKNIFTY 0.64 s, SENSEX 0.55 s, CRUDEOIL 0.80 s
(36,163 rows), NATURALGAS 0.69 s. A cached answer is 0.1 ms. Three things keep
the cost from reaching the rest of the platform:

- **Only open charts are rebuilt.** Rebuilding every view asked for in the last
  ten minutes meant eight symbols looked at in passing cost five to six seconds
  of CPU every minute, all day. Now a symbol looked at and left costs nothing
  until it is asked for again (then one build, under a second).
- **Builds run on one real thread, one at a time** (`writer-flow-builder`).
  Under the production eventlet worker a build run in the request or the
  recorder's job held the only hub, so orders, charts and ticks waited it out;
  `test_eventlet_cross_thread_locks.py` measures the hub staying live through
  a 0.6 s build. One at a time means a burst of switches queues builds rather
  than running them side by side on the same CPU.
- **A build steps aside every few milliseconds.** Python lets one thread run
  at a time, and a request that waits on the network or a database hands the
  interpreter back each time, then queues for it behind the build: measured,
  request-shaped work went from 0.5 ms to 15 ms while a build ran, and live
  on MCX the platform's own requests took up to 573 ms at each minute's
  rebuild. `analyse()` takes a `pause` hook, called every 400 rows and every
  strike side, and the builder passes a 1 ms sleep: the same work stays at
  0.3 ms during a build, and a build takes about 0.16 s longer, in the
  background.
- **Recording starts only after the chart stays on a symbol for 15 seconds.**
  Until then the chart only reads what is recorded. Flicking through ten
  stocks used to start ten recordings and some 600 history calls.

Two history savings came with it, both measured against the broker queue that
chart loads share (about three calls a second):

- **Background history calls give way to charts.** Historify downloads and the
  Writer Flow fill take a turn only when the queue is empty
  (`services/history_service._enforce_rate_limit`), so a chart's request is
  never queued behind them. Before, four waiting background calls put a
  chart's request 2.3 s behind them; now it waits only for the turn already
  booked. A background caller gives way for at most 10 s
  (`_BACKGROUND_YIELD_MAX`), because one of them, the single-symbol Historify
  download, runs inside a request.
- **The opening minute is never asked of history.** History cannot hold it,
  and asking cost one call per contract, twice a day and after every restart:
  about 630 calls a day for five underlyings, every one answered with nothing.

## For whoever changes the queries

The day filter in `database/oi_flow_db.py` is written into the SQL as
literals, after each value is checked against its shape, rather than bound as
parameters. Measured on one morning's 30K rows: `load_day` took 1.2 s with
`?` (even with only two of the three values bound) and 40 ms with literals;
listing the sessions, 1.6 to 6.8 s against 12 ms. An index on (underlying,
expiry, trade_date) changed nothing (1.94 s against 1.97 s), so there is none.

What a reader never sees is left out by the query, not in Python
(`_near_money`, `_day_rows`). With the whole chain recorded that is most of the
day, 1,12,000 of BANKNIFTY's 1,36,000 rows on 1-Jan-2027, and turning each into
a dict only to drop it cost more than reading it. A finished day in the list of
sessions is counted once and kept until a fill or a rebuild writes to a past day.

## Charted underlyings record themselves

An underlying that is not in `OI_FLOW_UNDERLYINGS` starts recording once a
chart of it has stayed open with Writer Flow on for 15 seconds: a stock future
(TECHM27OCT26FUT on NFO), the stock itself, or an index or MCX future. The
chart sends its exchange with its request, and
`services/oi_flow_recorder_service.request_recording` works out where the
underlying is quoted (NFO with an index of that name in the master contract
is the index, otherwise the NSE stock; BFO likewise against BSE), adds it, and
schedules its first minute and a fill of the day so far on the recorder's own
thread. The request itself makes no broker call.

- **It stays while a chart asks.** The chart asks every minute; thirty minutes
  after the last ask the underlying is let go. What was recorded stays.
- **At most `OI_FLOW_ON_DEMAND_MAX` at a time** (default 5, up to 20, 0 turns
  it off). One more is refused in words on the chart rather than dropping one
  somebody is watching. The check and the add happen under one lock, so
  charts asking at once cannot pass the cap.
- **No options, no recording.** An underlying with no option expiry listed is
  dropped after its first check and the chart says why; it is not asked about
  again for six hours.
- **The page and past days start nothing.** Only the chart sends its exchange,
  only after 15 seconds on the symbol, and only a request for today starts a
  recording.

What it costs while trading: each charted underlying is one more option-chain
call a minute, the same as a listed one. The first fill is one history call
per contract (about 60 for a stock at the default window), and history calls
share one queue of about three a second with the chart's own history loads.
Booked back to back, a fill would have put a trader's next symbol switch some
20 seconds behind it, so every fill rests 0.7 s after each call: it runs at
about one call a second and a chart load waits at most one slot.

## Not yet

- Only the nearest expiry is recorded.
