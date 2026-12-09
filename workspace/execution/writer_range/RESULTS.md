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
| OI added near the money since the open, vs the next hour's range beyond the straddle | +0.21 / +0.18 / +0.12, all p<0.01 | +0.05 / +0.10 / +0.01 | +0.20 / +0.19 / +0.15 | Fails as pre-registered; holds on every year with per-minute OI. To check on the live record |
| Days to expiry, vs range beyond the straddle's day move | -0.10 / -0.17 / -0.21 | -0.05 / -0.17 / -0.24 | -0.12 / -0.20 / -0.28 | Passes: the shown day move is mis-scaled |
| Expected move: close beyond the 09:20 one-day move (should be 32%) | expiry day 52.6% | expiry day 50.0% | 44.2% | Passes: too small on expiry day |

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
the data asks for 1.51 against 1.56 by the formula. On the other days the calendar-time scaling
and the overnight gap (part of the straddle pays for it, the 09:20-to-close move does not) move
the factor below or above 1.

Run: `study.py <years>` (writes rows_<year>.csv to market-data/writer_range), then
`analyse.py train`, `analyse.py test`, `analyse.py test2024`.
