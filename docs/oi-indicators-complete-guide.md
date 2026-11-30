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
  - NSE/BSE F&O: 09:15 to 15:40 (this includes the closing auction).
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
- **Gaps:** a minute the recorder missed is filled from 1-minute history.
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
- **A premium of 0 means "not traded yet"**, not a price.
- **A contract unseen for longer than the quiet break starts over** from its
  next reading, instead of drawing hours of change as one step.
- **Non-finite numbers are never stored.**
- **OI units are worked out from the data:**
  - NFO/BFO quote quantity; MCX quotes lots.
  - The unit is never called "contracts". NIFTY quantity shown as contracts
    would read 65 times too high.
- **Only one process writes the record.** It holds an OS file lock.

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
  - There are no refreshes while the market is closed or the tab is hidden.
- **Live overlay:** if the broker's WebSocket carries OI (Upstox does), each
  tick's OI replaces the polled value.
  - Bars redraw every 2 seconds.
  - A tick of 0 OI is treated as unknown, not as an emptied contract.
  - A tick ages out after one refresh beat, and the polled value comes back.
- **Previous session's close (the anchor for Change in OI):**
  1. **The NSE F&O bhavcopy comes first.** This is NSE's official end-of-day
     file: about 1.1 MB, 35,657 contracts, parsed in about 1 s.
  2. **Fallback:** one broker daily-history call per leg. This is used for
     BFO, MCX and anything the bhavcopy does not cover.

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
| Expiries To Combine / Expiry Used | Sum 1–6 expiries, or pin specific ones |
| Mode | Open Interest, Change in OI (Daily), or both side by side |
| Strikes Around ATM | 5 / 10 / 25 / 50. Fewer strikes means a faster load |
| Previous Session Outline | Yesterday's OI drawn as an outline over today's bar |
| Max Pain Marker, Support And Resistance Walls | On or off |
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
   - A support or resistance strike moving up votes +1; moving down votes −1.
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

---

## 5. Option Levels

### What it is
A few clean lines on the chart:

- **Green** for support, where put writers hold.
- **Red** for resistance, where call writers hold.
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
- **Honest limitation:** when this was measured, the biggest-OI strike was
  rarely reached and did not reliably hold when it was. Use the levels for the
  structure of the day, not as buy or sell signals. They are strongest when
  they line up with a price level from another study (see Confluence).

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

### How to read it
- **High score:** many unrelated methods point at the same price. For example,
  a put wall plus PDL plus VAL is a strong support.
- **The label codes** name the sources, so you can see why a zone exists.
- **The hold rate** shows how this zone has actually behaved on this chart. It
  is a measurement, not a promise.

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

---

## 8. CE/PE Vega Analysis

### What it is
A port of a TradingView script. It covers one ATM strike, locked at the
session open, and draws two running totals with cross signals and a chop band.

### Data
- **Legs:** the ATM CE and PE 1-minute candles for each session in the
  lookback (default 5).
- **Price:** the front-month future (as the TradingView script uses NIFTY1!),
  or the chart's own price.
- **History:** past days come from the options store.
- **Live updates:** these arrive on the Writer Flow minute event.
- **ATM:** locked from the future's **opening price** at each session start, so
  1m and 5m charts pick the same strike. On a chart of another symbol, the
  study waits for the future instead of guessing a wrong strike. This fixed a
  bug where a BHEL chart asked for a "400" NIFTY strike.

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

---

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

## 10. Code map (for developers)

| Piece | File |
|---|---|
| Recorder | `services/oi_flow_recorder_service.py`, `database/oi_flow_db.py` |
| Flow analysis (readings, streaks, trend) | `services/oi_flow_analysis.py`, `services/writer_flow_service.py`, `blueprints/writer_flow.py` |
| Option Levels core | `services/oi_levels/core.py`, `services/oi_levels_service.py` |
| OI Profile | `services/oi_profile_service.py`, `services/nse_oi_bhavcopy.py`, `blueprints/oiprofile.py` |
| Vega Analysis | `services/vega_analysis_service.py`, `services/vega_warmup_service.py`, `blueprints/vegaanalysis.py` |
| Options store | `services/options_store_service.py`, `database/historify_db.py` |
| Chart indicators | `strategies/indicators/oi_profile_live.js`, `writer_flow_live.js` (Writer Flow, Totals, Trend, Option Levels), `confluence_levels.js`, `vega_window.js`, `ce_pe_vega.js` |

Related detailed docs: `writer-flow.md`, `writer-flow-guide.md`,
`option-levels.md`, `oi-profile-anchors.md`, `oi-profile-live-oi.md`.
