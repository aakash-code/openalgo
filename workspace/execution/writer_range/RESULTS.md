# What NIFTY option positioning tells: results (run 9/10-Dec-2026)

Data: Hugging Face 1-minute NIFTY weekly options with open interest, May-2021 to Jul-2026,
1,232 days. Readings are OpenAlgo's own Option Levels and Writer Flow code
(`services/oi_levels/core.py`, `services/oi_flow_analysis.analyse`) run on the data cut at each
decision minute. Rules fixed on 2021-23 (`rules.json`, 22:54 9-Dec) before 2024-26 was computed.
From Jan-2025 the data carries open interest every third minute only; it is carried forward
(`study.py`, SPARSE_SHARE), and 2024 is reported alone as the clean check.

| Reading | 2021-23 | 2024-26 (hold-out) | 2024 alone | Verdict |
|---|---|---|---|---|
| Price stays between put and call wall (vs mirrored band) | +0.7 / +2.6 / -1.5 pts | +0.2 / -0.7 / -1.5 | -1.4 / +1.3 / 0.0 | No information |
| Expiry close within 0.3% of max-OI strike (vs mirrored strike) | -3.7 pts | -0.8 | +5.8 (n 52, interval spans 0) | No pinning |
| Same, max pain | -3.0 | -9.7 | -7.7 | No pinning |
| Long vs short net gamma, next-hour range | 0.98 / 0.86 / 1.12 | 0.96 / 1.04 / 0.85 | 0.82 / 1.06 / 0.92 | No consistent effect |
| Writers' lean top/bottom 10%, next 30 min | 50.8% / 46.0% | 51.8% / 49.0% | 57.0% / 48.8% | Coin |
| All three Writer Trend votes agree, next 30 min | up 58.0%, down 54.0% | up 53.3%, down 51.5% | up 57.6% (n 59) | Fails (needed 55% with interval above 50%) |
| OI added near the money since the open, vs the next hour's range beyond the straddle | +0.21 / +0.18 / +0.12, all p<0.01 | +0.05 / +0.10 / +0.01 | +0.20 / +0.19 / +0.15 | Fails as pre-registered. By year: 2021 none, 2022-24 yes, 2025 weaker, 2026 none |
| Distance to the nearer wall, vs the same leftover range | +0.07 / +0.17 / +0.19 | +0.10 / +0.14 / +0.06 (14:00 p 0.16) | +0.04 / +0.12 / +0.07 | Fails (needed p<0.01 at 12:00 and 14:00) |
| Days to expiry, vs range beyond the straddle's day move | -0.10 / -0.17 / -0.21 | -0.05 / -0.17 / -0.24 | -0.12 / -0.20 / -0.28 | Passes, and on 12:00 and 14:00 in every year: the shown day move is mis-scaled by days to expiry |
| Expected move: close beyond the 09:20 one-day move (should be 32%) | expiry day 52.6% | expiry day 50.0% | 44.2% | Passes: too small on expiry day |

Figures in the range rows are Spearman at 10:00 / 12:00 / 14:00 of the next hour's range left over after
the straddle's move, against the reading. Writing intensity cannot be told apart from a change in
the market (larger lots and one weekly expiry from Nov-2024) or from the every-third-minute OI of
2025-26, so it is not a reading to put on screen.

Expected-move calibration (all years, close at 15:29 against the 09:20 move):

| Days to expiry | Days | Close beyond the shown move | Factor that makes it 32% |
|---|---|---|---|
| 0 (expiry) | 259 | 51.4% | 1.51 (by year 1.24-1.67) |
| 1 | 242 | 21.9% | 0.80 |
| 2 | 213 | 23.0% | 0.85 |
| 3-4 | 238 | 31.1% | 0.94 |
| 5+ | 280 | 37.1% | 1.20 |

Cause on expiry day: `STRADDLE_SIGMA = 0.8` treats 0.8 of the straddle as one standard deviation.
An at-the-money straddle is about 0.8 of one (E|X| = 0.798 sigma), so one is about 1.25 straddles:
the shown move is about 36% too small, and on expiry day, where no scaling between days applies,
the data asks for 1.51 against 1.57 by the formula (1.253 / 0.8). On the other days the calendar-time scaling
and the overnight gap (part of the straddle pays for it, the 09:20-to-close move does not) move
the factor below or above 1.

## A corrected expected move (expected_move.py, expected_move_live.py)

One standard deviation taken as 1.253 straddles, spread over the trading sessions left to expiry
(the market calendar, not calendar days): today's remaining minutes against each later session
with the night before it, the night weighing 1.15 sessions (chosen on 2021-23 so non-expiry 09:20
closes land on 32%). It is a move from now to today's close.

Close beyond the move, % of days, NIFTY 2024-26 (target 32):

| Sessions to expiry | Now 09:20 / 10:00 / 12:00 / 14:00 | Corrected | Days |
|---|---|---|---|
| 0 (expiry) | 50 / 48 / 43 / 42 | 27 / 26 / 27 / 21 | 124 |
| 1 | 20 / 19 / 16 / 6 | 23 / 23 / 33 / 27 | 124 |
| 2 | 32 / 23 / 16 / 3 | 31 / 30 / 25 / 25 | 124 |
| 3-4 | 36 / 31 / 14 / 3 | 38 / 33 / 20 / 23 | 206 |

Live record, 16-Oct to 9-Dec-2026, 34-37 days each (about +-8 points per figure):

| Underlying | Now | Corrected |
|---|---|---|
| NIFTY (weekly) | 25-38% | 31-38% |
| SENSEX (weekly) | 11-38% | 28-35% |
| BANKNIFTY (monthly) | 14-41% | 36-42% |
| CRUDEOIL (MCX, 09:20 / 12:00 / 17:00 / 21:00) | 50 / 44 / 24 / 8 | 47 / 44 / 43 / 43 |
| NATURALGAS (MCX) | 26 / 25 / 19 / 3 | 24 / 19 / 46 / 42 |

The correction holds for the NSE and BSE indices. On MCX it removes the evening collapse but
weighs every minute alike, while the evening (US hours) moves more than its share: MCX would need
its own intraday weighting, measured from its record, before its figure is trusted.

Run: `study.py <years>` (writes rows_<year>.csv to market-data/writer_range), then
`analyse.py train`, `analyse.py test`, `analyse.py test2024`, `expected_move.py`;
`expected_move_live.py` on the server.
