# OI and Options Indicators: Complete Guide

This guide covers every open-interest and options indicator built into this
OpenAlgo install. For each one it explains:

- where the data comes from;
- how the data is cleaned and filtered;
- the exact formula;
- what the output was checked against;
- how to turn it on;
- how to read what it shows.

It is written so someone who has never seen the code can follow it.

Indicators covered:

| # | Indicator | Where it appears | What it answers |
|---|---|---|---|
| 1 | OI Profile | `/trading` chart (right edge), `/oiprofile` page | How much open interest sits at each strike now, and how much was built today |
| 2 | Writer Flow (heat map behind candles) | `/trading` chart, `/writerflow` page | What option writers did at each strike, minute by minute |
| 3 | Writer Flow Totals | Its own pane under the chart | Total call and put OI added since the open |
| 4 | Writer Trend | Its own pane | Which way writers lean today, with a vote of three readings |
| 5 | Option Levels | `/trading` chart | Support and resistance from where writers sit |
| 6 | Confluence Levels | `/trading` chart | Zones where option, volume and price levels agree |
| 7 | Vega Analysis (strike window), including the StockMojo method | `/trading` pane, `/vegaanalysis` page | Whether volatility is lifting calls or puts |
| 8 | CE/PE Vega Analysis | `/trading` pane | The ATM call vs put volatility impact, with cross signals |

Section 0 covers the shared data layer. Every indicator above stands on it.

### The worked examples in this guide

Every section ends with a **worked example using real numbers** from one day:
**NIFTY, expiry 01DEC26, on Monday 30-Nov-2026**, as the server recorded it
live, every minute from 09:15.

- **How they were made:** `scripts/oi_guide_examples.py` runs the same server
  code (Writer Flow, Option Levels, Vega) and the same chart file
  (`confluence_levels.js`) the indicators run, on a copy of the server's record.
  The pictures in `docs/images/oi-guide/` and every number quoted
  (`examples.json` beside them) come from that one run, so they can be
  reproduced.
- **Everything stops at 15:14.** Under SEBI's Closing Auction Session as it
  ran from 3-Aug-2026 to 4-Dec-2026, the cash market stopped continuous
  trading at 15:15 and set its close by auction at 15:30, while index options
  traded on to 15:40. So on the example day NIFTY has no price from 15:15 to
  15:29 (the record holds 25,971.55 every minute), and at 15:30 it shows the
  auction's close, 26,150.55. Options price off the forward meanwhile, which
  put-call parity put near 26,040. The examples stop at 15:14, the last
  minute the index itself traded, so every index-based number in them is a
  traded price. From 7-Dec-2026 (SEBI's circular of 15-Oct-2026) the cash
  market trades continuously to 15:30 with the auction from 15:30 to 15:40,
  index and stock options trade to 15:45 on a normal day, and an expiring
  index series stops at 15:30 on its expiry day.
- **The pictures are drawn from the indicator's numbers**, not screenshots of
  the chart, so the colours and layout differ from `/trading`. The numbers are
  what the chart shows.
- **NIFTY lot size is 65**, and OI is quantity, so 1 lakh = 1,00,000 units.

---

## 0. The shared data layer

### 0.1 Sources of data

| Source | What it gives | Used by |
|---|---|---|
| Broker option chain / multiquote (Upstox on our servers) | Live OI, LTP, volume for every strike | OI Profile, Writer Flow recorder |
| Broker live feed (WebSocket) | Tick-by-tick OI and price | OI Profile live overlay |
| Broker 1-minute history | Past candles with OI | Writer Flow gap fill, Vega Analysis, CE/PE Vega |
| NSE F&O bhavcopy (official end-of-day file) | Every contract's closing OI | OI Profile "Change in OI" anchor |
| Writer Flow record (`db/oi_flow.duckdb`) | Every strike's OI, premium, volume and the index price, every minute | Writer Flow, Totals, Trend, Option Levels, Confluence |
| Options store (Historify, `historify.duckdb`) | Past days' 1-minute candles with OI for spot, future and options | Vega Analysis, CE/PE Vega, past Writer Flow days |
| Tick capture (optional) | Every trade with bid/offer | Writer Flow "read from trades" mode |

### 0.2 The Writer Flow recorder

This is what most indicators read.

- **When it runs:** every minute the options market is open, by OpenAlgo's
  market calendar.
  - NSE/BSE F&O: 09:15 to the calendar's close, 15:40 as OpenAlgo ships it.
    F&O has traded to 15:45 on a normal day since 7-Dec-2026; to record the
    last five minutes, set NFO and BFO to end at 15:45 under Admin, Market
    Timings.
  - MCX: 09:00 to 23:55.
  - Holidays and special sessions come from the calendar too.
- **What it records:**
  - **Calls:** one option-chain answer per underlying per minute.
  - **Strike window:** every contract within ATM ±15 strikes
    (`OI_FLOW_STRIKES_AROUND_ATM`).
  - **Fields stored per contract:** open interest, premium (LTP), volume, lot
    size and the underlying price.
- **Underlyings recorded:** the ones listed in `OI_FLOW_UNDERLYINGS`. Ours are
  NIFTY, BANKNIFTY, SENSEX, CRUDEOIL and NATURALGAS.
- **Recording on demand:** any other F&O underlying starts recording once its
  chart stays open with Writer Flow on for 15 seconds.
  - At most 5 such underlyings record at once.
  - Each one stops 30 minutes after its last chart closes.
- **Expiry:** only the nearest expiry is recorded.
- **Gaps:** a minute whose option chain failed or came back late is stored
  from the live option book: the contracts the feed held at the minute's
  boundary (`source = feed`). A minute with nothing at all is filled from
  1-minute history.
  - The fill covers the contracts that were near the money at that time.
  - A missed minute is asked for at most twice.
  - A live reading is never overwritten by history.
- **Time alignment:** a 1-minute history candle labelled *t* holds the state at
  the end of minute *t*. The recorder reads that state at *t+1*, so filled
  minutes are stored at the candle's minute plus one. This was checked on
  16-Oct-2026: the live OI at *t* matched candle *t-1* in 25 of 35 minutes.

**Data filtering:** what is treated as "no reading". The rule is that a wrong
number is worse than a missing one.

- **A leg with zero OI and zero price is not stored.** The broker answers 0
  when a quote did not come back.
- **An OI of 0 after a contract has held OI counts as no reading.** Otherwise
  one dropped quote would draw the whole strike as covered, then written back
  a minute later.
- **A contract that has not traded today is at its close.** Until its first
  trade a broker repeats its last session: the last open interest it saw, which
  can miss the exchange's settled figure, and sometimes the whole of that day's
  volume. The time of its last trade tells (`last_trade_time`, which Upstox
  sends). OI Profile, OI Change, Smart OI and the recorder all follow this, so a
  contract nobody traded shows no change and no volume in any of them.
- **A premium of 0 means "not traded yet"**, not a price.
- **A contract unseen for longer than the quiet break starts over** from its
  next reading, instead of drawing hours of change as one step.
- **Non-finite numbers are never stored.**
- **OI units are worked out from the data:**
  - NFO/BFO quote quantity; MCX quotes lots.
  - The unit is never called "contracts". NIFTY quantity shown as contracts
    would read 65 times too high.
- **Only one process writes the record.** It holds an OS file lock.

### 0.2b The live option book (one live source for our tools)

`services/live_option_book.py` (fork, `OI_BOOK_ENABLED=true`). One
subscription to the broker's WebSocket feed, in Quote mode (the mode that
carries OI), holds every tick of:

- each recorded underlying's spot (MCX: front future) and front future;
- its nearest expiry's options within ATM ±`OI_BOOK_STRIKES` (default 20),
  plus Smart OI's window for the day.

At most `OI_BOOK_MAX_SYMBOLS` (default 900) instruments, under Upstox's 2,000,
so traders' charts keep room; the farthest strikes go first when it binds.

**Reads:** `quotes()` answers from the feed when a tick is under 5 seconds old
(any age after the close). Otherwise, or for anything outside the book, one
REST multiquote is shared by every tool asking in the same second. A value
is never shown stale as if it were live, and each answer carries its age and
whether it came from the feed or REST.

**What reads it (fork tools only):**

| Tool | Before | Now |
|---|---|---|
| OI Flow recorder | Chain call each minute, read a few seconds late | Same one call for the far strikes; legs the feed updated that minute are stored as they stood at the minute boundary (`source = feed`), index price from the same instant; a leg whose last trade was on an earlier day (the state Upstox re-sends when a subscription starts) keeps the chain's value |
| OI Profile | Multiquote of every leg per refresh | From the book; REST only for legs outside it |
| Vega Analysis | Multiquote of every leg per refresh, plus 1-minute history per leg | Live quotes from the book; today's minutes from the record only where every minute of a leg came from the feed |
| Smart OI | Recorded minutes only | Plus the live minute in progress every 2 s (`/writerflow/api/smartoi/live`), shown only when all 62 contracts have a live tick |
| Tick capture | Chain call per underlying per minute, to learn its symbols | Symbols from the book, no broker call |

**Not moved:**

- Upstream tools (Option Chain, GEX, IV Smile, Strike Profile, OI Tracker,
  Max Pain and the rest) keep their own calls.
- The market read keeps its one quote call a minute: it needs each
  instrument's previous close and India VIX, which the book does not hold.
- CE/PE Vega still asks history from the browser.

**Checked on 1-Dec-2026, market hours:**

- 418 instruments live, median tick 0.4–0.5 s old.
- At the same instant the book's per-strike OI equalled the broker's REST
  answer (OI Tracker) on 42 of 42 values, in three rounds.
- The OI Profile made no broker call.

**Why Vega reads only feed minutes from the record:** the chain call's own
reading comes a few seconds after the minute. Against the broker's candle
closes over 56 contracts it was 1.2% off at the median and 12% at the 99th
percentile. The feed's last traded price at the boundary is the candle close.

**Counter:** `/writerflow/api/broker-calls` gives the REST calls our tools
made, by caller, and the book's state. It is also logged every 15 minutes.

### 0.3 The options store (past days)

- **What it stores:** past sessions of 1-minute candles with OI, in Historify.
  This covers the spot (or the MCX front future), the front future, and
  options ranked by closeness to ATM.
- **When it fills:**
  - The nightly fill runs at 15:50 for F&O and 23:58 for MCX.
  - A catch-up run starts 3 minutes after the app starts.
- **On a miss:** if a past day is asked for and not stored, the broker is asked
  once and the answer is stored.
  - Two callers asking for the same contract at once make one broker request.
  - A contract-day that returned nothing is not asked again for 6 hours.
- **No duplicates:** the table key is (symbol, exchange, interval, timestamp),
  and writes replace an existing row instead of adding one.
- **Limits (`.env`):**
  - `OPTIONS_STORE_KEEP_DAYS` = 60.
  - `OPTIONS_STORE_MAX_MB` = 5000. Over this, the oldest days go first.
  - `OPTIONS_STORE_MAX_CONTRACTS` = 400 per night. Spot and futures come first,
    then the strikes nearest the money.
  - `OPTIONS_STORE_UNDERLYINGS` defaults to the recorder's list.
- **Cleanup:** it runs at 06:30 and deletes only rows the store itself added,
  never the user's own Historify downloads.

---

## 1. OI Profile

### What it is
OI Profile draws horizontal bars at each strike, pinned to the right edge of
the chart. Each strike has a call bar and a put bar, with:

- a max pain marker;
- support and resistance wall markers;
- an outline showing yesterday's OI.

### Data
- **Current OI:** one multiquote over every option leg in the window, for every
  broker.
  - The server shares this answer for `OI_PROFILE_CACHE_TTL` (60 s), so a
    second chart costs nothing.
  - The chart refreshes every 180 s (setting: Refresh), with a random 0–10 s
    offset so many charts do not hit the broker at once.
  - While the market is closed it asks every 15 minutes, and again as it opens.
    A failed refresh is tried again after 30 s. Nothing is asked while the tab is
    hidden.
  - With several expiries, only strikes that every one of them was read for are
    drawn. If one cannot be read, the refresh fails and the last bars stay up.
- **Live overlay:** if the broker's WebSocket carries OI (Upstox does), each
  tick's OI replaces the polled value.
  - Bars redraw every 2 seconds.
  - A tick of 0 OI is treated as unknown, not as an emptied contract.
  - A tick gives way to a newer refresh, and stands until then.
- **Previous session's close (the anchor for Change in OI):**
  1. **The NSE F&O bhavcopy comes first.** This is NSE's official end-of-day
     file: about 1.1 MB, 35,657 contracts, parsed in about 1 s.
     BSE's own file does the same for SENSEX and BANKEX.
  2. **Fallback:** one broker daily-history call per leg. This is used for
     MCX and anything the files do not cover.

### Formulas
- **OI:** the contract's open interest, shown in lakhs (L) or crores (Cr).
- **Change in OI** = current OI − previous session's closing OI.
  - The anchor is the **previous close, not today's opening bar**. This was
    measured on 16-Sep-2026 with NIFTY22SEP2623200PE:
    - It closed 15-Sep at 4,552,925, and its 16-Sep opening bar read 6,614,400.
    - Anchoring on the open showed an 85% build; NSE and Sensibull showed 170%.
    - The overnight step is real OI and belongs to the day's change.
  - A contract missing from the bhavcopy, when its underlying is covered, has
    an anchor of 0: it was all built today.
  - A failed broker read is never treated as 0. It is shown as unknown.
- **Max pain:** the strike *S* at which option holders would be paid the least
  if the expiry settled there:

  `pain(S) = Σ_k CE_OI(k) × max(0, S − k) + Σ_k PE_OI(k) × max(0, k − S)`

  Max pain is the *S* with the smallest pain(S).
  - On NSE this is taken over the whole chain: shown strikes at live OI, the
    rest at the previous close.
  - Elsewhere it is taken over the fetched strikes only.
- **Walls:**
  - **Support** is the strike at or below ATM holding the most put OI.
  - **Resistance** is the strike at or above ATM holding the most call OI.

### Settings
| Setting | Meaning |
|---|---|
| Underlying / Exchange | Blank follows the chart |
| Expiries To Combine / Expiry Used | Sum 1–6 expiries, or pin specific ones. A pinned series that has stopped trading is skipped and the information table names it |
| Mode | Open Interest, Change in OI (Daily), or both side by side |
| Strikes Around ATM | 5 / 10 / 25 / 50. Fewer strikes means a faster load |
| Previous Session Outline | Yesterday's OI drawn as an outline over today's bar |
| Max Pain Marker, Support And Resistance Walls | On or off. Their names stand above or below the strike's bars |
| Information Table, Table Position | The summary table, on or off, in one of nine places (top, middle or bottom by left, center or right) |
| Colours | Calls red / puts green (default), or the reverse |

### Verified against
- **The bhavcopy anchor:**
  - All 216 NFO underlyings and all 35,010 option rows map onto OpenAlgo
    symbols.
  - Across 134 live legs, the bhavcopy and the broker history agreed with
    **zero disagreements**.
- **Strike OI:** it matched Sensibull's option chain exactly.

### How to read it
- **Long put bars below the price** are where put writers defend: support.
- **Long call bars above the price** are where call writers cap the move:
  resistance.
- **Change in OI** shows today's intent. A large positive change in OI is
  writers building there today. A strike with big OI but a negative change is
  a wall being dismantled.
- **The outline** shows yesterday. A bar far beyond its outline has been built
  heavily today.
- **Max pain** is where option buyers lose the most. Near expiry, price is
  often pulled toward it, but this is a tendency, not a rule.

### Worked example: NIFTY, 30-Nov-2026 at 15:14

**Changes are marked.** A bar whose open interest changed slides and blinks, then
keeps the changed part in blue for 30 seconds: solid is added, hollow is closed.
The six largest within five strikes of the money carry their amount, C for a call
and P for a put, and the information table keeps the biggest one with its time. Two charts
of one underlying, such as the NIFTY future and the index, name the same six at any
zoom; an amount whose strike is off a chart is not drawn there. Settings: "Highlight Changes" and "Keep Highlight For (seconds)".

![OI Profile, NIFTY 01DEC26, 30-Nov-2026 15:14](images/oi-guide/1-oi-profile.png)

NIFTY was at **25,966.10**, so ATM was the **25,950** strike. Four strikes
from the profile (OI in lakh quantity):

| Strike | Call OI now | Call OI 27-Nov close | Change in OI | Put OI now | Put OI 27-Nov close | Change in OI |
|---|---|---|---|---|---|---|
| 25,800 | 73.13 | 135.19 | **−62.06** | **204.10** | 46.95 | **+157.14** |
| 25,900 | 85.15 | 115.14 | −29.99 | 155.78 | 28.59 | +127.19 |
| 26,000 | **200.19** | 181.39 | +18.80 | 96.71 | 25.85 | +70.86 |
| 26,200 | 103.79 | 97.74 | +6.05 | 5.63 | 2.68 | +2.95 |

**Change in OI**, worked for the 25,800 put:
`20,409,805 − 4,695,340 = +15,714,465`, which is +157.14 lakh. So more than
three quarters of today's 25,800 put OI was written today.

**Walls:**
- **Support** = the strike at or below ATM (25,950) with the most put OI:
  **25,800** with 204.10 lakh.
- **Resistance** = the strike at or above ATM with the most call OI:
  **26,000** with 200.19 lakh.

**Max pain**, worked for three candidate settlement prices *S* (pain in
quantity × points, so in rupees):

| S | pain(S) | In crore |
|---|---|---|
| 25,800 | 10,577,654,750 | 1,057.8 |
| **25,900** | **8,139,345,500** | **813.9** (smallest) |
| 26,000 | 9,879,158,250 | 987.9 |

So **max pain is 25,900**. Here is how the 25,800 figure is built: every call
below 25,800 pays (25,800 − strike) × its OI, and every put above 25,800 pays
(strike − 25,800) × its OI. The 25,900 put alone adds 15,578,095 × 100 =
1,557,809,500.

**How to read this day:**
- Puts were written heavily below the price (+157 lakh at 25,800 and +127
  lakh at 25,900), and the 25,800 calls were cut by almost half. That is a
  floor being built under a rising market.
- The 26,000 call wall, 34 points above the price, is the ceiling for
  tomorrow's expiry, and max pain at 25,900 sits between the two walls.

**About the example:**
- The "27-Nov close" column is the last 27-Nov reading in the record. On the
  chart the anchor is NSE's bhavcopy (section 1, Data).
- Max pain here covers the recorded window (strikes 25,000 to 26,900). On NSE
  the chart takes the whole chain.

---

## 2. Writer Flow (heat map behind the candles)

### What it is
For every strike, minute by minute, Writer Flow reads what the writers did:

- adding (writing);
- exiting (covering);
- doing nothing (steady).

The chart has four layers:

1. **Heat map strips behind the candles.** Each strike has two thin strips
   along its price line: calls just above it, puts just below. Each block is
   one step, which is 1 minute (3 minutes on SENSEX and MCX).
2. **Streak bars at the right edge.** These show what each strike side has
   been doing without a break, and how much OI it has moved.
3. **Diamonds**, where a writing or covering streak reached 10, 15 or 20
   minutes. Bigger diamonds are longer streaks.
4. **A status line and a colour key.**

### Data
The Writer Flow record (section 0.2). The chart asks `/writerflow/api/flow`.

- **Updates:** after each recorded minute the server pushes a
  `writer_flow_update` event. The chart fetches straight away, within about
  1 second. A 60 s poll stays as a backup.
- **Server cost:** each answer is built once per recorded minute and shared by
  every chart, sent gzipped (160 KB becomes 30 KB).

### Formulas: how one strike side is read
OI alone cannot tell a writer from a buyer, so OI and premium are read
together:

| OI change | Premium change | Reading |
|---|---|---|
| up | down | **Writing**: writers adding |
| down | up | **Covering**: writers exiting |
| up | up | Buying: buyers adding |
| down | down | Unwinding: buyers exiting |
| up or down | unchanged | Adding / reducing, side unclear (grey) |
| below the noise floor | any | **Steady** |

**The premium is read net of the index move (default, "Read Premium = net").**

- **Formula:** `net premium change = premium change − delta × index change`.
- **Delta** comes from Black-76. Its forward is taken from put-call parity at
  the money each step: `F = K_atm + CE_atm − PE_atm`.
- **Why:**
  - On a rally every call premium rises, so falling call OI looked like
    covering even when buyers were the ones leaving.
  - On 3-Nov-2026 the raw reading disagreed with the net one on 30% of NIFTY
    moves and 38% of BANKNIFTY moves.
- **Fallback:** where delta cannot be known (no spot, IV not solvable, the
  last minutes before expiry), the raw premium is used.

**In the cash auction (from 15:15 between 3-Aug and 4-Dec-2026, from 15:30
since 7-Dec-2026, to the end of NSE and BSE F&O):** the index has
no traded price, so the index move is read from the forward instead
(`index_paused` in `services/oi_flow_analysis.py`). Before this, the reading
saw no index move for fifteen minutes and then the auction's whole jump at
15:30 (179 points on 30-Nov-2026). On that day the change altered 354 of
the 1,604 readings between 15:15 and 15:40, and none before 15:15. Writer
Trend's "index out" option reads the move the same way.

**Noise floor:** the larger of 0.5% of the strike side's OI and 5 lots. Smaller
moves are "steady".

**Streak:**

- **Direction and reading:** a streak follows the direction of OI. Its reading
  (writing or covering) comes from the premium across the whole streak, not
  minute by minute.
- **Ending:** a streak ends when OI moves against it by more than the noise
  floor, or after 5 minutes with no meaningful move.
- **Steady for:** the time since the last meaningful move.

**Step:** the step follows how often the exchange actually updates OI, measured
on 16-Oct-2026:

- NIFTY's ATM options changed OI in 80–85% of minutes, so its step is 1 minute.
- SENSEX changed in about 37% of minutes and CRUDEOIL in about 24%, so their
  step is 3 minutes.

**Heat map colour:**

- **Green:** the flow helps the index up (call writers covering, or put
  writers adding).
- **Red:** the flow pushes the index down (call writers adding, or put writers
  covering).
- **Brightness** scales with the OI moved. Moves under 8% of the day's typical
  size are left blank.

**Streak bar colours ("by action"):**

| Colour | Meaning |
|---|---|
| Red | Call writers adding: a ceiling being built |
| Sky blue | Call writers covering: the ceiling being removed |
| Green | Put writers adding: a floor being built |
| Amber | Put writers covering: the floor being removed |
| Violet / Pink | Option buyers adding / exiting |
| Grey | OI moving but the premium flat, so the side is unclear |
| Small grey tick | Steady |

Bar labels such as `Call cover 8m` and `Put write 12m` appear once a streak
reaches 5 minutes.

### Optional: read from the trades
This mode uses tick capture and is turned on with `WRITER_FLOW_READ_TRADES=true`.

- **What counts as a buy or a sell:** a trade at or above the offer is a buyer
  in a hurry. A trade at or below the bid is a seller. Trades inside the
  spread are not guessed.
- **How much traded:** each finished minute adds up to the exchange's own volume.
  What no tick shows counts as volume without a side.
- **Readings:**
  - OI up with sellers leaning means writing.
  - OI down with buyers leaning means covering.
- **When the trades decide:** only when at least 50% of the volume is at the
  bid or the offer, and the lean `(buy − sell)/(buy + sell)` is at least 0.10.
  Otherwise the premium reading stands.

### Verified against
- **The heat map's amounts were checked against NSE's own day change** (the
  closing bhavcopy less the previous one):
  - 23 days each of NIFTY and BANKNIFTY, 16-Oct to 23-Nov-2026.
  - Between the first and last recorded minutes the difference was **0.00%**
    on every day.
  - The total difference per strike was 0.56% (BANKNIFTY) and 1.47% (NIFTY).
    It comes entirely from before the first reading (fixed from 12-Nov) and
    from NSE's settlement after 15:40, which the live feed never carries.
- **Strike OI matched Sensibull's option chain.**
- **Forecasting value:** the rank correlation with the index move was
  measured over 26 sessions:

  | Reading | Same minute | Next 5 min | Next 15 min |
  |---|---|---|---|
  | Raw premium | 0.60–0.81 | about 0 | about 0 |
  | Net of index (default) | about 0 | +0.03 | about 0 |
  | Trades | 0.57–0.75 | about 0 | about 0 |

  So the raw and trade readings mostly repeat the candle. The net reading adds
  a little information the candles do not show, which is why it is the
  default. **None of them is a reliable forecast on its own.**

### How to read it
- **First 15–30 minutes:** the strike with the biggest red call bars above the
  price, and the one with the biggest green put bars below it, are the day's
  likely ceiling and floor.
- **Breakout:** sky blue (call writers covering) at the strike just above,
  while green (put writers adding) builds below. Covering that runs 10, 15
  and 20 minutes, shown by growing diamonds, is writers giving up, not noise.
- **Breakdown:** the mirror image. Amber below the price and red above it.
- **Range day:** red call bars and green put bars hold for a long time, and
  both Totals lines rise slowly.
- **Steady for a long time:** nobody is defending or leaving. A strike that
  goes steady after long writing has finished building; it is not being
  covered.
- **On a futures chart** the strikes sit one futures premium below the
  candles. The index chart reads best.

### Worked example: the 25,800 call, 13:03 to 13:25

Between 13:00 and 13:25 NIFTY rose from about 25,916 to 25,950, and the
25,800 call writers covered.

**The whole day as a heat map** (only the strikes near the price are shown):

![Writer Flow heat map, NIFTY 30-Nov-2026](images/oi-guide/2a-writer-flow-heatmap.png)

**The one strike side** (diamonds are the 10, 15 and 20 minute covering marks
the server raised):

![Writer Flow example: 25800 CE](images/oi-guide/2b-writer-flow-strike.png)

**One minute worked by hand, 13:15 to 13:16:**

| Item | Value |
|---|---|
| Call OI | 10,799,165 → 10,663,380, so **ΔOI = −135,785** |
| Premium | 196.10 → 212.95, so **Δpremium = +16.85** |
| NIFTY | 25,931.35 → 25,949.70, so **Δindex = +18.35** |
| Delta at 13:15 (Black-76, forward from parity) | 0.724 |
| Part of the premium move the index explains | 0.724 × 18.35 = 13.29 |
| **Net premium change** | 16.85 − 13.29 = **+3.56** |
| Noise floor | max(0.5% × 10,799,165, 5 lots × 65) = max(53,996, 325) = **53,996** |
| Reading | OI fell by more than the floor, and the net premium rose: **covering** |

**The minute where the net reading changes the answer, 13:17 to 13:18:**

| Item | Value |
|---|---|
| ΔOI | 9,705,540 → 9,443,850 = **−261,690** |
| Δpremium | 218.00 → 218.75 = **+0.75** |
| Δindex | +3.60, delta 0.754, so the index explains +2.71 |
| Net premium change | 0.75 − 2.71 = **−1.96** |
| Raw reading | OI down, premium up: covering |
| **Net reading** | OI down, net premium down: **unwinding** (call buyers exiting) |

The premium rose only because the index rose. The call was cheaper than the
index move called for, which is buyers selling, not writers buying back.

**What the server reported** (from its streak, which reads the premium across
the whole streak, not minute by minute):

| Time | Mark | OI moved in the streak |
|---|---|---|
| 13:16 | Covering, 10 minutes (small diamond) | −11.75 lakh |
| 13:17 | Covering, 15 minutes | −21.33 lakh |
| 13:24 | Covering, 20 minutes (big diamond) | −27.67 lakh |

From 13:03 to 13:24 the 25,800 call OI fell from 116.23 to 90.71 lakh.

**How to read it:** writers who had sold the 25,800 call (now 150 points in the
money) gave up through the rise, and the heat map shows the same green on the
calls at 25,850 to 25,950. The writers were not defending 25,800 to 25,950.
NIFTY then held above 25,900 for the rest of the afternoon.

---

## 3. Writer Flow Totals

### Formula
The pane adds up every strike the recorder watches, calls and puts separately:

- **Red line:** call OI added since the open = Σ over call strikes of
  (OI now − OI at the first reading). Shown in lakh quantity, or lots on MCX.
- **Green line:** put OI added since the open, worked out the same way.
- **Bars:** for each candle, put OI change − call OI change. Green bars mean
  puts were added faster than calls (supportive). Red bars mean the opposite.

Both lines start at 0 at 09:15, or when recording began.

### How to read it
- **Rising red:** call writers are adding overall, so resistance is building
  above.
- **Rising green:** put writers are adding overall, so support is building
  below.
- **Green well above red:** put writers have been far busier than call
  writers today, which is a bullish backdrop.
- **Use it to check a single strike's signal.** If one strike is covering but
  the totals keep showing more call writing, that strike is being rolled to
  another one; the writers have not changed their minds.

### Worked example: NIFTY, 30-Nov-2026

![Writer Flow Totals, NIFTY 30-Nov-2026](images/oi-guide/3-writer-flow-totals.png)

Each line is the sum of every recorded strike's OI change since the first
reading (09:15), in lakh quantity:

| Time | NIFTY | Call OI added (red) | Put OI added (green) | Put − call |
|---|---|---|---|---|
| 09:30 | 25,820.25 | +177.42 | +407.57 | +230.15 |
| 10:00 | 25,806.00 | +282.02 | +628.16 | +346.14 |
| 12:00 | 25,846.25 | +388.08 | +900.15 | +512.07 |
| 13:00 | 25,916.50 | +124.74 | +1,021.58 | +896.84 |
| 14:00 | 25,952.65 | +18.23 | +1,200.78 | +1,182.55 |
| 15:14 | 25,966.10 | **−126.17** | **+971.39** | +1,097.56 |

**One bar worked:** at 15:14 put OI rose 1,848,990 more than call OI did in
that minute, so the bar is green (+18.49 lakh).

**How to read this day:**
- **Morning:** both lines rose, puts about twice as fast. Writers sold both
  sides, with more weight below the price.
- **From 12:30:** the red line fell from +388 to −126 lakh while the price
  climbed 120 points. Call writers were covering into the rise (the 25,800
  call in section 2 is one of them).
- **The green line stayed far above the red all day.** That is a supportive
  backdrop, and it matches the day closing near its high.
- **After 14:30** the green line eased (put writers booking profit) but stayed
  near +970 lakh.

### Smart OI (its own pane)

A second totals pane, built to the same definitions as StockMojo's Smart OI
page and checked against it.

- **Window:** the strike nearest the latest price and N either side
  (default 15), fixed for the whole day, so a strike never enters or leaves
  the totals as the price moves.
- **Call OI change / Put OI change:** OI now less the previous session's
  **official** close (NSE's bhavcopy), summed over the window. The record's
  last live reading at 15:40 is not final: NSE settles OI after it (3.5% off
  on 1-Dec-2026).
- **PE-CE:** put change less call change. **Smart OI bar:** each bar's change
  in PE-CE. **Volume PCR:** the day's put volume over call volume.
- **Minutes are labelled by the candle they close:** the recorder reads a
  minute's final state just after it ends.
- **Nothing partial is shown.** A bar is blank when any contract of the
  window was not recorded by then, and its tooltip says so; the volume PCR,
  a sum since the open, stays blank for the rest of the day after one.
- **The record holds the whole chain** (`OI_FLOW_RECORD_FULL_CHAIN=true`), so
  any window is complete all day; Writer Flow, Option Levels and the market
  read still see ATM ±`OI_FLOW_STRIKES_AROUND_ATM` (checked identical on all
  213 recorded sessions).
- **Checked against StockMojo on 1-Dec-2026** (NIFTY, range 15): previous
  close identical; every bar drawn within 0.76 lakh on 1m, 3m, 5m and 15m,
  Smart OI bars included. The 0.76 lakh is one strike's OI update landing
  between the two readings of the same minute.
- **Not from the broker's 1-minute candles:** their OI is another series (7
  lakh from Smart OI at the median, 177 at worst, at every alignment).

---

## 4. Writer Trend

### What it is
A pane with one line, one bar per candle and a direction table. It shows which
way option writers lean from the first minute of the day.

### Formulas
- **Pressure per step:** the OI moved near the money, signed by what it means
  for the index.
  - Call writers covering and put writers adding count as **+**.
  - Call writers adding and put writers covering count as **−**.
- **Window:** ATM ±6 strikes (`trend_strikes`), tapered. Each strike is
  weighted `w = max(0, 1 − |strike − ATM| / reach)`, where
  `reach = (strikes + 1) × strike gap`. Strikes near the money count most.
- **Line:** the cumulative pressure since the open.
- **Bars:** each candle's own pressure.
- **Strength** = total signed pressure ÷ total OI moved, which runs from −1 to
  +1.
  - Strength ≥ +0.15 means writers lean **up**.
  - Strength ≤ −0.15 means writers lean **down**.
  - Anything in between is **sideways**.
- **Turning:** the last 15 minutes lean against the day's direction, with a
  recent strength of 0.3 or more the other way.
- **Early:** under 15 minutes recorded, the reading is marked as early.
- **Always computed at a 1-minute step:** the verdict is the same on every
  chart timeframe. This fixed a live bug where step 60 and step 180 gave
  different verdicts.

### The three-vote verdict
None of the three votes restates the price.

1. **Writers' lean:** +1, 0 or −1, from the strength above.
2. **PCR change since the open:**
   - PCR = put OI ÷ call OI over ATM ±15 strikes (tapered). The window is
     wider so a few large strikes cannot dominate it. On 4-Nov-2026 at ±6,
     the PCR jumped more than 8% in a minute 46 times on SENSEX.
   - The open's PCR is re-read around **today's** price over the same strikes,
     so the vote measures positioning changing, not the price moving.
   - PCR up ≥ 0.05 votes +1; down ≥ 0.05 votes −1.
3. **Walls moved:**
   - The put wall or the call wall moving up votes +1; moving down votes −1.
     The table's row reads `Walls (rec.)`: the put wall, then the call wall.
   - A wall counts as moved only if OI moved it: the new strike holds more OI
     than the old one now, and did not at the open. The price crossing a wall
     does not count.
   - Only strikes read in the last 10 minutes can place a wall.

**Overall:** score = the sum of the three votes. A score of +2 or more means
**up**, −2 or less means **down**, and anything else is **no clear direction**.
The price move since the open is shown beside the verdict for comparison.

### How to read it
- **Line rising, shading above zero:** writers are backing the index.
- **Line falling:** writers are leaning on it.
- **When two of three votes agree** with the price move, the move has
  positioning behind it.
- **When the price rises but the verdict says down or sideways,** the rise is
  not backed by writers. Be cautious about chasing it.
- **"Turning"** is an early warning that the day's lean is reversing.

### Worked example: NIFTY, 30-Nov-2026 at 15:14

![Writer Trend, NIFTY 30-Nov-2026](images/oi-guide/4-writer-trend.png)

**Weights** for the pressure window at 15:14. NIFTY was at 25,966.10, the
strike gap is 50 and `trend_strikes` is 6, so reach = (6 + 1) × 50 = 350
points:

| Strike | Distance | Weight `1 − distance/350` |
|---|---|---|
| 25,950 | 16.1 | 0.954 |
| 26,000 | 33.9 | 0.903 |
| 25,900 | 66.1 | 0.811 |
| 25,800 | 166.1 | 0.525 |
| 26,200 | 233.9 | 0.332 |
| 25,650 | 316.1 | 0.097 |
| 25,600 | 366.1 | 0 (beyond the reach) |

**The three votes:**

| Vote | Open | 15:14 | Rule | Vote |
|---|---|---|---|---|
| 1. Writers' lean | | strength **+0.033** | needs ±0.15 | **0** (sideways) |
| 2. PCR change | 0.275 | 0.973 | +0.698, more than +0.05 | **+1** |
| 3. Walls moved | put wall 25,000, call wall 26,000 | put wall 25,800, call wall 26,000 | put wall moved up by OI | **+1** |

**Score = 0 + 1 + 1 = +2, so the verdict is UP.** NIFTY was +0.81% since the
open, so the price and the positioning agree.

**Why the writers' lean was only +0.033:** the cumulative line ended at
+112.37 lakh (weighted), but writers moved a lot of OI both ways during the
day, so the signed total was small next to the total moved. The last 15
minutes leaned **+0.298**, which is not "turning", because turning needs a
lean against an established direction and the day had none.

**How to read it:** two of three votes, both independent of the price, back
the rise. Put writers kept adding (PCR from 0.28 to 0.97) and the put wall
climbed 800 points by OI. The writers' own lean was mixed, so this was a
steady grind up, not a one-sided squeeze.

---

## 5. Option Levels

### What it is
A few clean lines on the chart:

- **Green** for a put wall, where put writers hold the most open interest.
- **Red** for a call wall, where call writers hold the most.

The hover names each line as a put wall or a call wall, not as support or
resistance, because the record does not show price stopping at them (see the
limitation under How to read it).
- **A faint dashed line** at the gamma flip.

Option Levels is not the "Meridian – Options Levels" indicator in the picker.
That is a price-action study that reads no option data.

### Data
The Writer Flow record, through `/writerflow/api/levels`, updated every minute.

### Formulas
- **Zone:**
  - A zone is a run of neighbouring strikes (at most 3) each holding at least
    a significant share of the biggest OI on its side: puts at or below the
    price, calls at or above it.
  - The zone's anchor is its biggest strike.
- **Anchor stability:** a new strike takes over as the anchor only after it
  leads the old one by 10% (`LEAD_SHARE`) for the hold time.
  - On NIFTY calls on 16-Oct-2026, the raw biggest strike changed 36 times;
    this rule left 13 changes.
- **Strength (line thickness):** each strike's OI over the last month of the
  record, across weekly and monthly expiries.
  - Recent days count more, with a 7-day half-life.
  - The **primary** level on each side is the boldest, with a filled label.
- **Side:** always today's positioning, so a level never shows green above the
  price.
- **State:**
  - **Solid** while the wall holds.
  - **Dashed** while writers leave it (judged over the last 10 minutes).
  - A **bright tick** marks writers adding.
  - A zone is **broken** once price stays beyond it for the hold time.
- **Gamma flip:**
  - Net gamma exposure is `Σ_k (CE_gamma × CE_OI − PE_gamma × PE_OI) × F² × 0.01`.
  - It is evaluated at 201 hypothetical prices within ±5% of the price, every
    5 minutes.
  - The flip is where this net exposure changes sign.
- **Gamma walls:** the 3 strikes near the money with the biggest net gamma.
- **Expected move:** the ATM straddle (CE + PE). About 0.8 × the straddle is
  one standard deviation to expiry, and it is scaled down for one session.
- **Hold rate:**
  - Every touch of a zone (price within 0.04%) is followed for 20 minutes:
    did price bounce 0.12% before breaking 0.08% through?
  - Round strikes are measured the same way as a baseline.
  - At least 20 touches are needed before a rate is shown.

### How to read it
- **Thick solid lines** are strong walls that writers are still defending.
- **A thick line turning dashed** is a heavy level coming apart. Watch for a
  breakout through it.
- **Gamma flip:** price tends to stick and chop near it. It is not a wall.
- **Honest limitation:** over 36 recorded sessions to 9-Dec-2026 the walls
  at the open sat about 2% from the open price. NIFTY went past one on 3 days
  and BANKNIFTY on 12, mostly because they are far away. When price did reach
  one it held there no more often than at any other price: BANKNIFTY 13 of 28
  touches against 49% for any level, NIFTY only 3 touches. Use the levels for the
  structure of the day, not as buy or sell signals. They are strongest when
  they line up with a price level from another study (see Confluence).

### Worked example: NIFTY, 30-Nov-2026 at 15:14

![Option Levels, NIFTY 30-Nov-2026](images/oi-guide/5-option-levels.png)

What `/writerflow/api/levels` answered at 15:14, with NIFTY at 25,966.10:

| Level | Strikes | OI | Share of biggest | From its peak today | Last 10 min | State |
|---|---|---|---|---|---|---|
| **Support** zone | 25,800 (anchor), 25,850, 25,900 | 490.34 lakh | 0.455 | −18.7% | −11.26 lakh | **weakening** (dashed) |
| **Resistance** | 26,000 | 200.19 lakh | 0.212 | −17.8% | −17.33 lakh | **weakening** (dashed) |
| Next support | 25,500 | 119.27 lakh | | | | |
| Next resistance | 26,100 | 116.76 lakh | | | | |

**How the support anchor moved during the day:**

| Time | Change |
|---|---|
| 09:23 | Moved 25,500 → 25,800 (25,800 put OI led by 10% for the hold time) |
| 10:08 | Turned back to 25,500 (NIFTY dipped to about 25,765) |
| 10:12 | Moved to 25,800 again, where it stayed |

**Gamma** (every 5 minutes, latest 15:14):
- **Forward** = 25,994.85, from put-call parity at the money.
- **Gamma flip** = **25,937.0**. NIFTY was 29 points above it, so dealers were
  long gamma ("long" regime), which tends to damp moves.
- **Gamma walls:** 26,000 (+1.11 × 10^11), 25,800 (−1.02 × 10^11) and 26,100
  (+1.01 × 10^11).
- **Expected move:** the ATM 26,000 straddle cost 199.4, so one standard
  deviation to expiry ≈ 0.8 × 199.4 = **159.5 points**. Expiry was the next
  day, so the day's move and the expiry move are the same.

**Hold rates** (measured over 20 days of the record):
- Zones while holding: 22 of 31 touches held, **71%**.
- Round-strike baseline: 95 of 186, **51%**.
- Zones while weakening: 7 of 8, which is too few to show (it needs 20).

**How to read it:**
- Both walls were thinning (dashed): writers were leaving 26,000 calls and
  booking puts at 25,800 to 25,900.
- With the price above the flip and the 26,000 call wall weakening, a push
  through 26,000 was more likely than a rejection. The next ceiling was
  26,100.

---

## 6. Confluence Levels

### What it is
Zones where several independent levels agree. The zones are scored and drawn
with labels naming their sources.

### Sources and weights
| Code | Source | Weight |
|---|---|---|
| PW / CW | Put wall / call wall (Option Levels) | 3 |
| PW2 / CW2 | Next put / call wall | 1.5 |
| GW | Gamma wall | 2 |
| FLIP | Gamma flip | 2 |
| EMH / EML | Expected move high / low (ATM straddle) | 1.5 |
| POC | Previous session's point of control | 2 |
| VAH / VAL | Previous value area high / low (70% of volume) | 1.5 |
| VWAP | Today's VWAP | 1.5 |
| V±1 / V±2 | VWAP ±1 / ±2 standard deviations | 1 / 1.5 |
| PDH / PDL / PDC | Previous day high / low / close | 2 / 2 / 1 |
| PWH / PWL | Previous week high / low | 2 |

### Formulas
- **Volume profile:** 60 price rows.
  - **POC** is the row with the most volume.
  - **The value area** grows out from the POC until it holds 70% of the volume.
  - An index has no volume, so time at price is used instead.
- **Merging:** sources within the merge band (default 0.12% of the price) merge
  into one zone.
  - **Score** = the sum of the merged sources' weights.
  - Zones below the minimum score (default 3) are hidden.
  - At most 3 zones are shown on each side.
- **Hold rate:** each zone carries a hold rate measured on the bars of the
  chart.
  - A touch is followed for 20 bars.
  - A move 0.15% away counts as **held**; a close 0.10% through counts as
    **broken**.
  - A day's zone counts as broken once price stays through it for 15 minutes.
- **Any level:** the same test run on 16 prices spread evenly within 2% of
  the day's open, on the same bars before the day. The label reads
  `held 13/16 (any level 78%)`.
  - Most levels pass this test, whatever they are. On NIFTY's minutes from
    2021 to 2026 the previous day's high, low and close held 88.6% of their
    touches, and levels drawn at random near the open held 89.4%.

### How to read it
- **High score:** many unrelated methods point at the same price. For example,
  a put wall plus PDL plus VAL. A score counts agreement; it does not measure
  strength.
- **The label codes** name the sources, so you can see why a zone exists.
- **The hold rate** shows how this zone has behaved on this chart. Read it
  against the any-level rate beside it: a zone holding 13 of 16 where any level
  held 78% has done no better than any other price. It is a measurement, not a
  promise.

### Worked example: NIFTY, 30-Nov-2026 at 15:14

![Confluence Levels, NIFTY 30-Nov-2026](images/oi-guide/6-confluence.png)

This example runs the indicator's own file, `confluence_levels.js`, on NIFTY's
minutes from 16-Nov to 30-Nov-2026 and on the Option Levels answer above.

**Step 1: the merge band** = 0.12% × 25,966.10 = **31.16 points**.

**Step 2: walls must be within reach** = 2 × the day's expected move =
2 × 159.5 = 319 points, so only walls between 25,647 and 26,285 count.

**Step 3: every source and its price.** NIFTY has no volume, so POC, VAH and
VAL come from time at price, and there is no VWAP.

| Code | Price | Weight | Where it came from |
|---|---|---|---|
| PWL | 25,352.30 | 2 | Lowest price of the week 23–27 Nov |
| PDL | 25,573.30 | 2 | Lowest price on 27-Nov |
| PDC | 25,580.95 | 1 | 27-Nov's last reading |
| VAL | 25,616.51 | 1.5 | 27-Nov value area low |
| POC | 25,684.02 | 2 | 27-Nov point of control |
| VAH | 25,762.33 | 1.5 | 27-Nov value area high |
| PW | 25,800 | 3 | Biggest put wall within reach |
| GW | 25,800 | 2 | Gamma wall |
| EML | 25,806.60 | 1.5 | 25,966.10 − 159.5 |
| PDH | 25,897.35 | 2 | Highest price on 27-Nov |
| PW2 | 25,900 | 1.5 | Next put wall (≥ half of PW's OI) |
| FLIP | 25,937.00 | 2 | Gamma flip |
| PWH | 25,971.75 | 2 | Highest price of the week 23–27 Nov |
| CW | 26,000 | 3 | Biggest call wall within reach |
| GW | 26,000 | 2 | Gamma wall |
| CW2 | 26,100 | 1.5 | Next call wall |
| GW | 26,100 | 2 | Gamma wall |
| EMH | 26,125.60 | 1.5 | 25,966.10 + 159.5 |

**Step 4: merge and score.** Moving up the list, a source joins the current
zone if it is within 31.16 points of that zone's **lowest** source. The zone's
price is the weight-averaged price of its sources.

Worked for the support zone at 25,800:
- PW 25,800 (3), GW 25,800 (2) and EML 25,806.60 (1.5) are all within 31.16
  points of 25,800.
- **Score** = 3 + 2 + 1.5 = **6.5**.
- **Price** = (25,800 × 3 + 25,800 × 2 + 25,806.60 × 1.5) ÷ 6.5 = **25,801.52**.

**Step 5: what is shown** (score at least 3, up to 3 per side, plus one at the
price):

| Zone | Score | Sources | Role | Held before (touches) |
|---|---|---|---|---|
| 26,107.68 | 5 | CW2 + GW + EMH | Resistance | none yet |
| 25,991.93 | **7** | PWH + CW + GW | **At price** (25.8 points away, inside the band) | 3 of 3 |
| 25,898.49 | 3.5 | PDH + PW2 | Support | 3 of 6 |
| 25,801.52 | 6.5 | PW + GW + EML | Support | **13 of 16** |
| 25,575.85 | 3 | PDL + PDC | Support | 6 of 6 |

**Left out:** FLIP alone (2), POC (2), VAH (1.5), VAL (1.5) and PWL (2) score
under 3.

**How to read it:**
- The **strongest level was right at the price**: last week's high, the
  biggest call wall and a gamma wall all within 29 points of each other, near 25,992. That
  is the ceiling the day pressed against.
- **The best-measured support was 25,800** (put wall + gamma wall + expected
  move low), which held 13 of 16 earlier touches.
- **Above 26,000** the next resistance was about 26,108.

**About the example:**
- The day's highs and lows here come from one index reading per minute up to
  15:14. The chart uses candles, so its PDH, PDL and PDC are a few points away
  (the chart's PDC is the real 15:29 close).

---

## 7. Vega Analysis (strike window), and the StockMojo method

### What it is
Two lines, Call Vega and Put Vega, for a window of strikes around ATM. The page
is `/vegaanalysis` (Tools). The chart study is "Vega Analysis (strike window)";
every number on it comes from the server endpoint `/vegaanalysis/api/data`.

### Data
- **History:** 1-minute history for every option leg in the window, plus the
  front future and the spot.
  - Past days come from the options store.
  - Today comes from the broker, cached for the session and refreshed in the
    background every 5 minutes.
  - The current minute comes from one multiquote.
- **Speed:** a cold load is up to 34 price histories, about 12 s. A warm load
  is about 1.5 s.
  - Finished past days are saved as results (`db/vega_results`), so they
    never recompute.
  - A warm-up at 09:16:30 preloads the day.
- **Missing prices:** a leg's missing candle carries its last traded price.
- **The StockMojo reading without StockMojo (the default):** OpenAlgo works the
  same lines out from the broker's own candles (`services/vega_basis.py`). The
  rules were read off StockMojo's lines of 11, 14 and 15 December 2026.
  - The vegas are solved on the future of the option's own expiry. A weekly
    has none, and takes strike + call - put of the latest ATM strike.
  - A stock's ATM is the strike nearest that future, an index's the one
    nearest its spot. Auto takes the latest price, Fixed the close of 09:15.
  - A strike not traded at 09:15 starts from the previous session's close.
  - When the broker refuses any price the lines need, the page says which and
    draws nothing: a refusal is never shown as a strike that did not trade.
  - A longer candle is the 1m line at its last minute, and the day runs to the
    end of the option session (15:44).
  - How close it is, on those days: the day's average vega within 0.06% for
    every index and stock with complete candles; SENSEX's line within 0.01% of
    the day's range at every minute, NIFTY's within 1%. What stays different:
    StockMojo's own 09:15 reading is sometimes seconds old, most often in a
    thinly traded stock (MARUTI, ABB), and that moves its whole line up or down
    by a fixed amount.
- **Every F&O stock's minutes, collected (`MINUTE_CANDLES_ENABLED=true`):**
  12 seconds into each minute, OpenAlgo asks the broker for the minute just
  finished of about 9,150 contracts: every F&O stock's future and the calls and
  puts of its nearest expiry, 18 strikes out of the money and 5 in. That is
  about 20 requests a minute (500 contracts each), about 600 of Upstox's 2,000
  in 30 minutes, so run it on one server per broker account. Any stock then
  opens from memory instead of 33 history requests.
  - The candles are the broker's own. A contract with any minute missing is
    asked of the broker as before, never drawn with a hole.
  - Between 16:20 and midnight the missed minutes of the last five days kept are
    filled from the broker's history (`MINUTE_CANDLES_FILL_GAPS`, on by default).
    It stops while the request allowance is low, so many gaps can take more than
    one evening.
  - After the close the day becomes one file,
    `db/candles_1m/date=<day>/day.parquet`, about 30 MB. The recorded indices
    and commodities are not in it: the OI Flow record and Historify have them.
    The exception is the contracts tick capture can reach, when it is on too:
    their candles make the volume read from ticks the exchange's own.
  - Settings: `MINUTE_CANDLES_OTM` (18), `MINUTE_CANDLES_ITM` (5),
    `MINUTE_CANDLES_KEEP_DAYS` (1000), `CANDLE_LAKE_DIR`. Needs a broker with
    `broker/<name>/api/minute_candles.py`; today that is Upstox.
- **Past days, kept (`db/vega_history/`):** each finished day's call and put
  lines, one value a minute, for Auto and Fixed strikes. Vega Analysis (strike
  window) and Vega Difference draw them on the chart and load more as you scroll
  back.
  - A longer candle shows the last minute inside it: a daily candle shows the
    day's closing value. Each day starts again from 0.
  - Auto uses the ATM at the end of the day, which nobody knew that morning.
    Fixed uses the first minute's ATM and nothing later.
  - Added between 20:35 and midnight from the minutes collected above. NIFTY and
    SENSEX, and a stock whose price left the strikes collected, are read from the
    Vega Analysis page's own calculation. Off with `VEGA_HISTORY_ENABLED=false`.
  - A day with a price missing is left out with its reason and tried again on
    the next evenings.
- **The expiry of a past day** is the nearest one the exchange listed on that day,
  read from its end-of-day file (`services/listed_strikes.py`). The symbol list
  drops a contract once it has expired, so after an expiry day it names the next
  week's for it. Without the file the day is not drawn, and the page says why.
  MCX has no such file: its past days take the nearest expiry still listed.
- **The opening minute:** every change of the day is measured from 09:15. Where
  today's minutes come from the OI Flow record, 09:15 is taken from the broker's own
  candle for the options, the index and the future alike: the recorded price is the
  feed's a moment after the minute turned, and on 1 January 2027 that put the whole
  line about 0.7 off. That is one history request per contract and day.
- **The details table of the chart study** is at the top right. Its Table Position
  setting has nine places; on the right it is over the latest candles.
- **StockMojo data (optional):** with `VEGA_SOURCE=stockmojo_first` and a
  StockMojo login saved on the server (`db/stockmojo_auth.json`), the
  StockMojo reading is read from StockMojo itself for every F&O stock and NSE
  or BSE index it lists: one request per underlying and day, no broker
  history at all, under a second.
  - The reading shows StockMojo's data only, laid out as StockMojo's own
    Vega Analysis page: a settings column (Live or Historical, a date with
    previous and next trading day, the expiry with its days left, 1m to 15m,
    Chart or Chart + Table, Auto or Fixed strikes), StockMojo's last data
    time in Live (the end of the last minute, as StockMojo prints it), the
    four lines in StockMojo's colours (Future or Synth Future, as StockMojo
    names it, Call Vega, Put Vega and Put-Call Difference), each toggled
    from the legend, a tooltip, and under the chart, so the chart keeps the
    full width, the minute table shaded as StockMojo shades it (the column's
    high and low strong, every other value by its last move, the number
    green, red or grey by its sign, "-0.00" kept), sortable by time.
  - Candles are built from StockMojo's minutes the way its page builds them:
    counted from the session's first minute, each taking its last minute.
  - Historical mode reads StockMojo's historical lines, today included, as
    StockMojo's page does (they can differ a little from the Live lines), and
    offers the expiries open on that day, expired ones included.
  - Live lines are refreshed every 30 s, the refresh rate of StockMojo's own
    page. Finished past days are saved apart from OpenAlgo's own result.
  - When StockMojo cannot answer (no login, a plan that ended, a day outside
    the plan, a symbol or expiry it does not list, no answer in time), the
    chart shows why and nothing else is drawn in its place. A refused login
    pauses StockMojo requests for 10 minutes, or until a new login is saved
    to the login file, whichever comes first. StockMojo allows one login at
    a time, so a server can keep its own alive with a job that signs in
    again with Google when the saved login is refused.
  - The chart study on /trading uses StockMojo's colours, shows the Put-Call
    Difference by default, refreshes every 30 s, and its table shows why when
    StockMojo cannot answer. Its Data row names StockMojo and its last minute.
  - Telegram (when the bot is on and notifications are enabled): one warning
    when StockMojo refuses the saved login or it has expired, and one when the
    plan ends within a day; each kind at most every 6 hours.
  - Commodities (MCX) always use OpenAlgo's own calculation.

### Formulas
For every leg, at every candle:

- **Implied volatility:** the Black-76 IV is solved from the leg's own price
  (`F` = forward, `K` = strike, `T` = calendar time to the 15:30 expiry,
  `r` = rate).
- **Vega:** the premium points per 1 point (1%) of IV.

**Reading 1: StockMojo method (the default).** This was reverse-fitted from
StockMojo's own output:

- **Calls:** ATM and the 15 listed strikes above it.
- **Puts:** ATM and the 15 listed strikes below it.
- **Price:** IV and vega are priced on the **synthetic future** of the latest
  minute's ATM pair, `F = K_atm + CE_atm − PE_atm`, with **rate 0**.
- **ATM:**
  - *Auto* uses the latest candle's spot ATM.
  - *Fixed* uses the first candle's spot ATM.
  - The synthetic price uses the latest pair in both modes.
- **Line** = Σ vega (calls) − the same sum at the first candle. The put line
  is the same, so both lines start at 0 at the open.
- **Day average:** the average of each side's sum over the day is also given.

**Reading 2: Vega impact,** over ATM ±N strikes (N = 0–4):

- **Each candle adds, per leg:** `previous vega × (IV now − IV previous) × 100`.
- **The line** is the cumulative total since the open, per side. This is the
  premium move caused by IV alone.

**Reading 3: Vega level:**

- **The line** is the total vega of the window at each candle, shaded from its
  opening value.

**Price on:** spot carried to expiry, the front future, or the synthetic
future. With the monthly future, IV for ITM calls breaks, so spot or synthetic
is better.

### Verified against
- **StockMojo's own output:** four series captured on 27-Nov-2026 (01DEC and
  08DEC expiries, each in Auto and Fixed mode).
  - Calls were within 1 point on 375/375 minutes for 01DEC Auto.
  - At 15:29: calls −43.16 vs StockMojo −43.22; puts 22.77 vs 22.65.
  - Minute-by-minute RMS error: 0.16–0.7.
  - Day averages agree within 0.1.
- **Known gap:** StockMojo's series runs to 15:40 using post-close LTP, while
  broker candles stop at 15:29.
- **Unit tests** guard the maths (`test/test_vega_analysis_service.py`).

### Settings (chart study)
| Setting | Meaning |
|---|---|
| Option Root / Exchange / Expiry | Blank follows the chart, with the nearest listed expiry |
| Reading | StockMojo, Vega impact, or Vega level |
| Strikes around ATM (±) | 0–4, for impact and level only |
| Load Past Sessions | Off: today only. On: earlier sessions too |
| Follow Chart History | Scroll back and older sessions load one by one, up to 30 |
| Show synthetic future / Put − Call / details | Display options |

### How to read it
- **Call Vega rising, Put Vega falling:** volatility is being bid into calls,
  so traders are paying up for upside. This is usually a bullish tone.
- **Put Vega rising, Call Vega falling:** volatility is bid into puts, so
  traders want protection. This is a bearish or fearful tone.
- **Both rising:** overall IV is expanding (event risk, a sharp move
  expected).
- **Both falling:** IV is being crushed (calm, writers in control, often
  before expiry).
- **The gap (Put − Call)** is the skew. A widening gap shows growing one-sided
  demand.
- **Hover a line** to see its value at that minute. The details table lists
  the strikes, IVs and vegas.

### Worked example: NIFTY 01DEC26, 30-Nov-2026

![Vega Analysis (StockMojo method), NIFTY 30-Nov-2026](images/oi-guide/7-vega-analysis.png)

**The window:**
- **ATM at the open:** 25,750.
- **Calls:** 25,750 to 26,500 (ATM + 15 strikes).
- **Puts:** 25,200 to 25,750. That is ATM + 11 strikes, because this record
  did not hold the 25,000 to 25,150 puts all day. The live tool reads every
  leg from history, so it has the full 15.

**One leg worked, the 25,750 call at 13:00:**

| Item | Value |
|---|---|
| Premium | 221.75 |
| Synthetic future | ATM strike + ATM call − ATM put = **25,935.05** |
| Time to expiry | to 01-Dec 15:30 |
| IV (Black-76, r = 0) | **18.357%** |
| Vega (per 1 point of IV) | **4.409** |

Total call vega = the sum of this vega over the 16 call strikes, and the same
for the puts.

**The two lines** (level = total vega, change = total minus the open's total):

| Time | Call vega | Call change | Put vega | Put change |
|---|---|---|---|---|
| Open | 54.49 | 0 | 53.00 | 0 |
| 10:00 | 57.07 | +2.59 | 39.82 | −13.18 |
| 12:00 | 56.56 | +2.08 | 32.39 | −20.61 |
| 13:00 | 59.35 | +4.87 | 25.52 | −27.48 |
| 14:00 | 60.99 | +6.51 | 21.96 | −31.04 |
| 15:14 | 59.05 | **+4.57** | 20.05 | **−32.95** |

**How to read this day:**
- **Put vega fell all day**, from 53.00 to 20.05. As NIFTY rose, every put went
  further out of the money and put IV fell, so volatility stopped supporting
  put premiums.
- **Call vega held and rose a little** (+4.57). Calls kept their volatility
  value as the price came toward them.
- Calls above puts, with the gap widening, is the bullish tone. It matched the
  day's rise, the put writing in Totals and the UP verdict in Writer Trend.

---

## 8. CE/PE Vega Analysis

### What it is
A port of a TradingView script. It covers one ATM strike, locked at the
session open, and draws two running totals with cross signals and a chop band.

### Data
- **Legs:** the ATM CE and PE 1-minute candles for each session in the
  lookback (default 5).
- **Expiry and future:** the nearest expiry the exchange lists, and the future that
  expires with the month's last options, so a holiday week is right. Earlier days,
  whose contracts are no longer listed, go by the weekday.
- **Price:** the future that expires with the options. A weekly expiry has no
  future, so it is priced on the index. Off, it is the chart's own price.
  - The TradingView script always uses the front-month future (NIFTY1!). For its
    numbers, type that future under Underlying Future.
  - With weekly options that future can stand so far above the index that no
    volatility explains the call's price. On 1 January 2027 (117 points) the call
    line fell to -279 and stood still; priced on the index it was at -9.
  - The index has no price after 15:30, so the totals stand still from then on.
- **A past day that could not be read** is asked for again after a minute.
- **History:** past days come from the options store.
- **Live updates:** these arrive on the Writer Flow minute event.
- **ATM:** locked from that price's **opening** at each session start, so 1m and
  5m charts, and the index and the future, pick the same strike. On a chart of
  another symbol, the study waits for it instead of guessing a wrong strike.
  This fixed a bug where a BHEL chart asked for a "400" NIFTY strike.

### Formulas
- **IV:** solved by Black-76 using bisection.
- **Vega:** Black-76 vega.
- **Per bar, per side:** `step = previous vega × (IV now − IV previous)`.
- **CE Vega and PE Vega lines:** the running sums of the steps. They reset each
  session.
- **Rate:** a decimal per year (0.065 = 6.5%). The TradingView script defaults
  to 50, which is 5000% a year; enter 50 to reproduce its numbers exactly.
- **Signals:**
  - CE crossing above PE is marked "ce-above-pe". The reverse is
    "pe-above-ce".
  - Optional filters: a minimum gap (default 10 pts) and confirmation bars.
- **Chop zone:** while both totals stay inside ±Level (default 20), crosses
  are ignored and the pane is shaded. Chop start and end are marked.

### How to read it
- **CE above PE:** volatility is lifting call premiums more than puts, which
  reads as bullish.
- **PE above CE:** bearish.
- **A cross outside the chop band** is the signal. A cross inside it is noise.
- **Turn on Show Details Table** to check the exact symbols, prices, IVs and
  vegas on the last bar.

### Compared with Vega Analysis (section 7)
CE/PE Vega uses **one ATM strike** and gives **cross signals**. Vega Analysis
uses **a window of strikes** (up to ATM ±15) and the StockMojo-matched method,
which makes it the better reading of the whole chain.

### Worked example: NIFTY 25,750, 30-Nov-2026

![CE/PE Vega Analysis, NIFTY 25,750, 30-Nov-2026](images/oi-guide/8-ce-pe-vega.png)

**The strike:** the first candle (09:15) locked ATM at **25,750**.

**The first step worked, the call from 09:15 to 09:16:**

| Item | Value |
|---|---|
| IV at 09:15 | 22.691% (premium 115.40, forward 25,704.70) |
| IV at 09:16 | 20.972% (premium 145.85, forward 25,786.70) |
| Change in IV | −1.719 points |
| Prior vega (09:15) | 5.979 |
| **Impact** = prior vega × change in IV | 5.979 × (−1.719) = **−10.28** |

The premium rose 30.45 because the index rose, yet volatility alone took
10.28 off it: the opening IV came down.

**The running totals:**

| Time | CE impact | PE impact | Which is above |
|---|---|---|---|
| 09:17 | −10.12 | −9.61 | PE |
| 10:00 | −19.46 | −19.22 | PE |
| 12:00 | −25.06 | −25.45 | CE |
| 13:00 | −24.89 | −23.98 | PE |
| 14:00 | −22.06 | −19.98 | PE |
| 15:14 | −22.19 | −20.86 | PE |

**How to read this day:**
- Both totals fell together through the morning. IV came off on both sides
  (the usual post-open crush), so there was no volatility edge.
- The two lines crossed several times, always within about 2 points of each
  other. With the chop zone on (±20 by default) these crosses would be
  ignored. This is a day when the single-strike reading says "no signal".
- The window reading (section 7) was clearer the same day. That is the point
  of comparing the two: one ATM strike can stay balanced while the chain as a
  whole leans.

**About the example:** it uses the parity forward with r = 0, as section 7
does. The chart's defaults price this weekly expiry on the index with a 6.5%
rate, so its numbers on this day would differ a little. The formula is the same.

---

## Premium Decay

`/premiumdecay` works like StockMojo's Premium Decay page. By default OpenAlgo
works the totals out itself from the broker's one-minute candles
(`services/premium_decay_service.py`), with the strikes chosen by the rule
below; every F&O stock and index can be chosen. With
`VEGA_SOURCE=stockmojo_first` it reads StockMojo's totals with the StockMojo
login instead. On OpenAlgo's own data:

- a strike keeps its last price through minutes it does not trade in, and one
  not traded yet counts from the previous session's close;
- 5m, 15m and 1h show the chosen session only;
- the totals have not been compared with StockMojo's, which refused the login
  before a day of them was kept.

The rest of this section is what the page draws, from either source.

- **What it draws.** StockMojo adds up the call premiums and the put premiums
  of the chosen strikes, minute by minute. The first chart (Premium Decay)
  draws how far each total has moved since the day began (CE Change, PE
  Change, shaded from zero), the second (Call vs Put Premium) the totals
  themselves; both draw the future on the left scale. A falling line is
  premium decaying.
- **Baseline.** 1m Close measures from the first minute's close, Day Open
  from the day's open; both come from StockMojo. Running Avg adds the
  average of every value so far.
- **Strikes, chosen as StockMojo's page chooses them.** ATM ± range (All, or
  1 to 20 strikes either side) or a fixed centre strike ± range. ATM is the
  strike nearest the centre price: the future of the chosen expiry, else a
  synthetic future (the median of strike + call - put over the three strikes
  whose call and put prices are closest, trusted within 5% of the nearest
  future), else the nearest future, else the spot. Live reads the live option
  chain and keeps the strikes it opened with on every 30 s refresh;
  Historical reads the chain at the session's last minute (15:44 from 7 Dec
  2026, 15:39 from 3 Aug 2026, 15:29 before) and asks for the strikes by
  price. The Range shown is the lowest and highest strike taken.
- **Timeframes.** 1m, 5m, 15m and 1h. Past 1m StockMojo sends a few days and
  the chart shows all but the oldest, each day measured from its own
  baseline, as StockMojo's page shows them.
- **When StockMojo cannot answer** (no login, a plan that ended, a day outside
  the plan, a name or expiry it does not list), both charts show why.
- **Not copied:** StockMojo's Drawing mode (its drawing tools) and Custom
  Strikes.

## OI Change (its own pane)

`strategies/indicators/oi_change.js`. Two bars a candle: the change of call and of
put open interest since the candle before. Above zero is added, below is closed.

- **First candle of a day:** measured from the close before, using the exchange's
  own file when it is in hand and the last recorded reading otherwise. A contract
  has no change before its first trade of the day; days kept before this rule stay
  as they are.
- **Expiries Included:** by nearness, not by date, so a saved chart rolls on by
  itself. The pane names the dates of the day under the pointer.
- **Strikes Above/Below ATM:** a window fixed for the whole day around that day's
  last price. Custom strikes replace it: `25300, 25400-25600` (a range takes
  every 50).
- **Where it comes from:** today from the OI Flow recorder (nearest expiry) and
  `services/oi_expiries.py` (the next five, NIFTY and SENSEX). Past days from
  `db/oi_history`, written each evening by `services/oi_change_days.py`.
- **Not shown:** the settlement figure of the evening, which belongs to no candle.
  On days worked out from stored prices it is part of the next day's first candle.

## Smart OI

`/smartoi` works like StockMojo's Smart OI page, from the open interest
OpenAlgo records itself. `VEGA_SOURCE=stockmojo_first` reads StockMojo with the
StockMojo login instead, and falls back to the record with StockMojo's reason
in a banner.

- **Indices:** the OI Flow record (`OI_FLOW_UNDERLYINGS`), every minute.
- **Stocks:** `services/stock_oi.py`, on with `MINUTE_CANDLES_ENABLED=true`.
  Every strike of each stock's nearest expiry (about 15,000 contracts, 30
  requests a reading) is read at the close of each 3m and 5m candle, so 3m, 5m
  and 15m are exact. A stock somebody has open is read every minute from then
  on; before that some 1m candles are empty, and the page says so. About 420
  of Upstox's 2,000 requests in 30 minutes, on top of the candles' 600.
- **Nothing partial.** A minute in which any strike of the stock was not
  answered is left out, and the page says how many readings failed. A strike that
  nobody holds counts as 0, and one that is listed on one side only is not waited
  for.
- **Kept** in `db/stock_oi/date=<day>/day.parquet` (`STOCK_OI_DIR`), as many
  days as `MINUTE_CANDLES_KEEP_DAYS`. A past day can be shown from the day
  recording began, for the nearest expiry of that day only.
- **A stock's ATM** is the strike nearest the future of that expiry.
- **Not compared with StockMojo for stocks:** its login was refused before a
  stock's Smart OI was saved. The arithmetic is the indices', checked below.

- **What it draws.** StockMojo adds up the call OI and the put OI of the
  chosen strikes, minute by minute, with the call and put volume traded
  each minute. The main chart has the underlying's candles above, the Smart
  OI candles below them (each candle's rise in put OI less its rise in call
  OI: green is puts building faster than calls) and each candle's call and
  put volume along the bottom. Beside it: Put OI, Call OI and PE-CE as the
  day's change (Chg) or the totals (Total), and the OI PCR with the day's
  volume PCR so far. Live, every change is measured from the session
  before's close; a past day is measured from its open, as StockMojo's page
  measures it.
- **Candles.** 1m, 3m (the default), 5m and 15m, counted from the first
  minute; a candle closes on the minute before the next one starts. Replay
  steps through the session minute by minute.
- **Strikes, chosen as StockMojo's page chooses them.** Auto ATM: All (every
  strike) or 1 to 20 either side, live StockMojo picks ATM itself. Fixed: a
  strike ± range, sent live as that strike's call and put ids; choosing
  Fixed with All starts at 5, and choosing All goes back to Auto ATM. A past
  day takes ATM from the chain at the session's last minute (the Premium
  Decay rule) and asks for the strikes by price.
- **Checked on 21-Dec-2026 NIFTY:** the page's port of StockMojo's arithmetic
  gives StockMojo's own readings to the digit on 1m, 3m, 5m and 15m (Call OI
  +6.41 Cr, Put OI -2.92 Cr, PE-CE -9.33 Cr, OI PCR 0.559, Vol PCR 0.986,
  last 3m candle +17.78 L).
- **The record is close, not identical.** Against StockMojo's 391 minutes
  that day the record's totals match exactly on 122 of 780 sides, within
  0.01% on most and 0.455% at worst (09:16); about 3 Smart OI candles in 4
  on 1m are within 5% and nearly all take the same colour. Each side reads
  the open interest at its own second of the minute. The record holds only
  the expiry it records, and only from the day it started recording; asking
  it for another expiry is refused with the expiry it does hold.
  Live out of hours, it shows its latest recorded session.
- **Layout.** The page fills the screen between the app's bars: one row of
  settings, the main chart on the left, the OI chart (with its Chg/Total
  switch in the legend) and the PCR chart on the right, as StockMojo lays
  them out.
- **When neither can answer,** the charts show both reasons.

## 9. Using them together

1. **Open:** watch Writer Flow for 15–30 minutes. Note the call ceiling and
   the put floor in OI Profile and Option Levels.
2. **Direction:** check Writer Trend's verdict and Vega Analysis's call and
   put tone. If they agree, the move has both positioning and volatility
   behind it.
3. **Levels to trade:** use Confluence zones with a high score. An option wall
   plus a price level beats either one alone.
4. **Breakout check:** look for growing covering diamonds at the wall, the
   Totals moving the same way, and the wall line in Option Levels turning
   dashed.
5. **Never use one reading alone.** None of these is a forecast on its own;
   they describe positioning and volatility so you can judge the move.

### The worked example day, all together (NIFTY, 30-Nov-2026)

| Indicator | What it said by 15:14 |
|---|---|
| OI Profile | Puts written at 25,800 and 25,900 (+157 and +127 lakh); max pain 25,900; walls 25,800 / 26,000 |
| Writer Flow | Call writers covering at 25,800 to 25,950 through the 13:00 rise (25,800 call: 20-minute covering, −27.67 lakh) |
| Totals | Put OI +971 lakh, call OI −126 lakh since the open |
| Writer Trend | Score +2: UP (PCR +1, walls +1, writers 0) |
| Option Levels | Support 25,800 to 25,900 and resistance 26,000, both weakening; price above the gamma flip (25,937) |
| Confluence | Score 7 zone at the price (about 25,992); best-measured support 25,801.5 (13 of 16 held, where any level near the price held 79 of 101, 78%) |
| Vega Analysis | Call vega +4.57, put vega −32.95: the call side kept its volatility support |
| CE/PE Vega | Balanced, inside the chop band: no signal from the single strike |

Five of the eight leaned the same way (up, with support building underneath),
and the weakening 26,000 wall was the obvious test.

## 10. Code map (for developers)

| Piece | File |
|---|---|
| Recorder | `services/oi_flow_recorder_service.py`, `database/oi_flow_db.py` |
| Flow analysis (readings, streaks, trend) | `services/oi_flow_analysis.py`, `services/writer_flow_service.py`, `blueprints/writer_flow.py` |
| Option Levels core | `services/oi_levels/core.py`, `services/oi_levels_service.py` |
| OI Profile | `services/oi_profile_service.py`, `services/nse_oi_bhavcopy.py`, `blueprints/oiprofile.py` |
| Vega Analysis | `services/vega_analysis_service.py`, `services/vega_warmup_service.py`, `blueprints/vegaanalysis.py` |
| Minute candles of every F&O stock | `services/minute_collector.py`, `database/candle_lake.py`, `broker/upstox/api/minute_candles.py` |
| Premium Decay | `services/premium_decay_service.py`, `services/fno_calendar.py`, `services/stockmojo_premium_decay.py`, `blueprints/premiumdecay.py`, `frontend/src/pages/PremiumDecay.tsx`, `frontend/src/lib/premiumDecay.ts` |
| Smart OI (StockMojo, record fallback) | `services/stockmojo_smart_oi.py`, `services/smart_oi_service.py`, `blueprints/smartoi.py`, `frontend/src/pages/SmartOi.tsx`, `frontend/src/lib/smartOi.ts` |
| Options store | `services/options_store_service.py`, `database/historify_db.py` |
| Worked examples (this guide's pictures and numbers) | `scripts/oi_guide_examples.py`, output in `docs/images/oi-guide/` |
| Chart indicators | `strategies/indicators/oi_profile_live.js`, `writer_flow_live.js` (Writer Flow, Totals, Trend, Option Levels), `confluence_levels.js`, `vega_window.js`, `ce_pe_vega.js` |

Related detailed docs: `writer-flow.md`, `writer-flow-guide.md`,
`option-levels.md`, `oi-profile-anchors.md`, `oi-profile-live-oi.md`.
