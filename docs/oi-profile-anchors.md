# OI Profile: where Change in OI is anchored

The OI Profile (`/oiprofile`, and the `oi_profile_live` chart overlay) draws two
things per strike: the open interest each option carries now, and how much of it
was built today. The second needs an **anchor** — the open interest the contract
closed the previous session on:

```
Change in OI = current OI - previous session's closing OI
```

Current OI is cheap: one multiquote over the chain, well under a second. The
anchor is the expensive half, and how it is sourced decides whether switching
symbols is instant or unusable. This document records the two sources, why the
order between them matters, and what each one is verified against.

Code: `services/nse_oi_bhavcopy.py`, `services/oi_profile_service.py`.

## The anchor is the previous session's close, not today's open

Settled by measurement, not preference. On 16-Sep-2026, NIFTY22SEP2623200PE
closed 15-Sep at 4,552,925 — exactly NSE's 70,045 contracts at a lot size of 65
— while its 16-Sep opening bar read 6,614,400. Anchoring on the opening bar
showed a 85% build where NSE and Sensibull both showed 170%. The overnight step
is real open interest and the day's change owns it.

Pinned by `test_anchor_is_the_previous_session_close`. Do not re-derive it from
the opening bar; that has been tried.

## Source 1: NSE's F&O bhavcopy (preferred)

NSE publishes every derivatives contract's closing open interest after each
session, as one zipped CSV — the bhavcopy. One file answers the whole market.

| | |
|---|---|
| Size | ~1.1 MB zipped |
| Rows | 35,657 contracts (35,010 options, the rest futures) |
| Underlyings | 216 |
| Download + parse | 0.58–1.02 s |
| Frequency | once per day |

`TckrSymb` + `XpryDt` + `StrkPric` + `OptnTp` maps onto the OpenAlgo symbol
(`NIFTY22SEP2623200PE`), strikes written the way the symbol master writes them —
whole numbers bare, fractions kept (`VEDL29SEP26292.5CE`).

**What it was verified against.** For the 16-Sep-2026 file:

- All **216** NFO option underlyings in `symtoken` are present, and the file
  carries no underlying `symtoken` does not know.
- All **35,010** option rows map onto a symbol already in `symtoken`. No
  spelling mismatches.
- Anchor-for-anchor against the broker's per-leg history, 134 live legs
  (NIFTY 82, TVSMOTOR 52): **zero disagreements**. Every leg both sources
  answer returns the identical figure.
- The asymmetry runs one way only: 7 TVSMOTOR legs carry a figure the broker's
  daily history returned nothing for. No leg went the other way.

**Absence is evidence, with one guard.** The file lists contracts that held no
open interest explicitly, as `OpnIntrst = 0` (about 16,800 of the 35,010). A
contract missing from it altogether, *whose underlying the file does cover*, is
therefore anchored at zero — all of today's open interest is a fresh build. An
underlying the file does not cover at all (an F&O name listed today) falls
through to the broker instead, because zeroing its whole chain would report
every strike as built today.

This is the opposite of how a *failed broker read* is treated, deliberately.
See "unknown is not zero" below.

**Coverage.** NFO, and BFO from BSE's own file of the same kind. MCX and crypto
have none and use source 2.

## Source 2: one broker history call per leg (fallback)

Ask the broker for each option's daily candles and read the last one dated before
the session on screen. Not the row before the latest: just after the open a day
may have no candle of its own yet, and that row is then a session too old.
Correct, and ~80 HTTP round trips per chain. Behind the process-wide
350 ms gate in `services/history_service.py` that every history caller shares,
that is 25–30 s for one underlying.

It remains the source for MCX and crypto, and the fallback for any leg the
bhavcopy cannot speak for.

## Nothing fetches an anchor inside a request

The per-leg pass used to run inline. An underlying nobody had opened that day
had no anchor for any of its legs, so a symbol switch became a 30–90 s request
(117 s observed, multi-expiry). Two consequences, both seen in production:

- `openalgo-charts` gives its own history request a **15 s** timeout, so the
  chart's request for the newly selected symbol expired behind the anchor pass:
  *"History error: History request timed out"*, and the symbol never drew.
- Switching twice in a minute put two chains' worth of broker calls in flight
  together. Thread count reached 50 and the Upstox feed dropped on ping/pong.

So the request never fetches. `_fetch_prev_session_oi` answers with the anchors
already cached, reports `oi_change_pending` when some are missing, and hands the
rest to a single module-level worker:

- **One worker** (`max_workers=1`), so the broker never sees two chains warming
  at once.
- **Newest selection wins.** A later request supersedes the running job by
  generation check rather than queueing behind it; anchors it had already cached
  are kept, so nothing is refetched.
- **A request never downloads the bhavcopy.** It reads the file only if it is
  already in hand (`cached_previous_session_oi`), which is why every symbol
  switch after the first is instant *and* complete. Two background paths may
  download it on a cache miss: this worker, and the startup warm-up below.
- A pending payload is **not** written to the shared profile cache, or the
  client polling for the rest would be handed the same gaps for the whole TTL.

Clients shorten their beat while pending — 10 s on the page, 15 s on the chart
overlay — instead of waiting out the normal three minutes.

### Warmed at startup

`app.py` calls `warm_up("NFO")` and `warm_up("BFO")` from the existing
`_restore_caches_background` daemon thread. That thread already waits for the
database and holds an app context, which the market calendar needs to resolve
which session to anchor on. It loads the file for the session on screen, and
before 09:15 on a trading day also the file for today's session, so a restart
after midnight still has today's anchor in memory at the open (Smart OI and the
levels read only what is in memory). Cost is a sub-second download or two
during boot, off the critical path, and it means `oi_change_pending` is never
seen in normal operation. It passes `record_failure=False`: a warm-up that
fails leaves no retry cooldown behind, so the first chart after NSE recovers
still tries the file.

### Which session the file is for

The anchor belongs to the session *before* the one on screen:

| When | On screen | Anchor file |
|---|---|---|
| Trading day from 09:15, including after the close | today | previous trading day |
| Trading day before 09:15 | last session that traded | the session before that |
| Weekend or holiday | last session that traded | the session before that |

Before the open the open interest a chart shows is still the last session's
close, so that session is on screen and its own build is shown. Anchored on
its own file it would read as no change: on 9-Dec-2026 at 03:56 the NIFTY
15DEC26 profile read calls +1.40 lakh, puts +4.62 lakh (change PCR 3.30), the
gap between Upstox's last reading and NSE's settled figure, where 8 Dec's build
was calls +2.95 Cr, puts +2.75 Cr. The broker path already behaved this way (it
drops the candle copied onto the new date).

`displayed_session()` uses `is_market_holiday()` and the time of day to tell
the rows apart and returns the **On screen** session, remembered for the day.
MCX, which has no file, goes by its own trading hours in the calendar: the last
day whose session has begun, 09:00 on a normal day and the evening on some
holidays. By the plain date, a close read before 09:00 was kept under the new day
although it belonged to the session before, and the day's change then covered two
sessions. The parsed files are cached by
(exchange, session), and `cached_previous_session_oi(exchange, session)` lets
a page ask for the session it shows (Smart OI and the levels do). The profile
answer carries `change_session`, so the chart and the page name the session
("8 Dec calls ...") rather than calling it today, and an answer made before the
open is not given after it. `_newest_before()` walks back day by day
from the **On screen** session to find the **Anchor file** — an unpublished date 404s, so weekends and
holidays are skipped without a calendar lookup. If NSE cannot be reached or
refuses the request, the walk stops at the first failure rather than reading an
outage as a run of missing dates. The file found must also be the one expected: if it is older than the
session before the one on screen (NSE has not published that one yet), it is
refused rather than cached, and anchors fall back to per-leg history until the
right file appears. Verified
to agree with the per-leg path on a trading day; the holiday branch follows the
same shape.

## Unknown is not zero

A zero anchor subtracted from a live number reports the leg's entire open
interest as today's build, so one unreadable leg paints a strike as a huge fresh
write. Rules:

- A **failed or empty broker read** caches `_NO_ANCHOR` (-1.0) and is read back
  as unknown. It draws no change. It is cached rather than retried so a chain of
  unreadable legs cannot re-storm the broker on every beat — the trade-off is
  that a transient failure keeps that leg blank for the session.
- On the **broker path** the worker also caches `_NO_ANCHOR` for any value
  `<= 0`, including a daily series whose previous-session close genuinely is
  zero (a contract that opened today). Such a leg draws no change; its open
  interest still draws. Only the NSE file can tell a real zero from a missing one.
- A **chain the broker did not answer** is an error, not a profile of zeros, and
  one expiry of several that fails fails the request: left out, its open interest
  would read as closed on every strike. The client keeps the picture it has, says
  the refresh failed and asks again. An expiry that is no longer listed is
  different: it is left out, and the answer's `expiry_dates` names the others.
- With several expiries, only the **strikes every expiry was read for** are sent.
  A far expiry lists its strikes further apart, so the same number either side of
  ATM reaches further out, and those strikes held its open interest alone.
- An **explicit zero from NSE**, or absence from a file that covers the
  underlying, is a real anchor of 0. The whole of today's open interest is a
  genuine build. This is a behaviour change from the per-leg-only era, where
  the two cases were indistinguishable and both drew nothing.

## Measured

Live, market open, same legs through both paths:

| | before | after |
|---|---|---|
| NIFTY 22SEP26, 82 legs — anchor pass | 28.82 s | 0.0003 s |
| TVSMOTOR 29SEP26, 52 legs — anchor pass | 24.35 s | 0.0003 s |
| Full request, cold symbol | 34–40 s | 0.16–0.28 s |
| Chart overlay, `include_change: false` | 0.5 s | 0.5 s |
| Whole NSE F&O market | ~17,700 calls, ~1 h 38 m | one file, under 1 s |

## Not covered by the file

- **MCX and crypto** — no such file exists.
- **The drag-selected window.** Dragging a range on the OI Profile candles sends
  `window_start`/`window_end` and measures the build across that intraday window
  (`_fetch_windowed_oi_changes`). A daily settlement file cannot answer it —
  it needs intraday bars, still one broker call per leg, still inline. It is
  explicitly user-initiated and one-off, so it was left alone. It runs to the
  end of the last candle selected. A contract with no trade in the window has no
  change, and one that first traded inside it is measured from that trade, not
  from zero. Historify's
  `market_data` table already holds one-minute bars with an `oi` column for
  5,970 NFO symbols, which is the obvious local source if this path starts to
  hurt.

## Tests

| File | Covers |
|---|---|
| `test/test_nse_oi_bhavcopy.py` | Symbol mapping including fractional strikes, the 4,552,925 arithmetic, both absence rules, NSE-only gating, the failure cool-off. Builds a file in memory — no network. |
| `test/test_oi_profile_multi_expiry.py` | The anchor definition, unknown-is-not-zero, multi-expiry sums, and that a cold underlying answers at once, that a newer selection abandons the chain being warmed, and that a failed warm pass cannot wedge the pending state. |
| `test/test_oi_profile_windowed.py` | That the windowed and previous-close paths are selected on the right condition, and what a window counts for a contract that hardly traded in it. |
| `test/test_oi_anchor_before_open.py` | Which session is on screen at each hour, for NFO and MCX, and which close the change is measured from. |

The NSE path is switched off by default in `test_oi_profile_multi_expiry.py`, so
those tests keep exercising the per-leg fallback.

## Tuning

| Variable | Default | Effect |
|---|---|---|
| `OI_PROFILE_CACHE_TTL` | 60 s | How long one profile answer is shared |
| `OI_PROFILE_CACHE_MAXSIZE` | 64 | Bound on shared answers |
| `OI_PROFILE_PREV_OI_TTL` | 43200 s (12 h) | Anchor lifetime; must outlast a session |
| `OI_PROFILE_PREV_OI_MAXSIZE` | 4096 | Bound on cached anchors |
