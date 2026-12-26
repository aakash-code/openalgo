/**
 * An indicator on a timeframe below the chart's: a 1m RSI on a 5m chart.
 *
 * A chart candle has room for one value, so it shows the value of the last
 * smaller candle that ENDED inside it. A smaller candle that runs past the
 * chart candle's end (09:18 to 09:21 of 3m under the 09:15 candle of 5m)
 * belongs to the next one: showing it earlier would show a price the chart
 * candle never saw.
 *
 * Pure functions over bars. `indicatorTimeframe.ts` fetches and draws.
 */
import type { Bar } from 'openalgo-charts'

/** Bars one study may load: 29 days of 1m, which is one broker history call. */
const MAX_BARS = 7500
/** One Indian equity session, the shortest one a chart shows. */
const SESSION_SECONDS = 22_500
const DAY = 86_400
/** How often a live study replaces its own folded candles with the broker's. */
const SETTLE_SECONDS = 300
/** Time given to the broker to finish the candle that just closed. */
const SETTLE_DELAY = 5

export interface LowerState {
  bars: Bar[]
  /** The chart candle as last seen, to tell what moved since. */
  seen: { time: number; high: number; low: number; volume: number } | null
  /** The settle slot already asked for. */
  slot: number
  /** Up to when the bars are the broker's own. */
  settledTo: number
}

export function lowerState(fetched: readonly Bar[], now: number): LowerState {
  return { bars: fetched.slice(), seen: null, slot: settleSlot(now), settledTo: now }
}

/** How far back a lower timeframe is loaded, in seconds. */
export function lowerSpan(tfSec: number): number {
  const sessions = Math.max(1, Math.floor(MAX_BARS / Math.max(1, SESSION_SECONDS / tfSec)))
  return Math.floor(sessions * 1.45) * DAY
}

const settleSlot = (now: number) => Math.floor((now - SETTLE_DELAY) / SETTLE_SECONDS)

/** Whether it is time to read the broker's finished candles; true once a slot. */
export function takeSettleSlot(state: LowerState, now: number): boolean {
  const slot = settleSlot(now)
  if (slot <= state.slot) return false
  state.slot = slot
  return true
}

/**
 * Move the forming smaller candle with the chart's own last candle, which every
 * tick updates. `now` outside that candle means the market is not moving it.
 */
export function foldLive(
  state: LowerState,
  chartBar: Bar,
  chartEnd: number,
  now: number,
  tfSec: number
): void {
  const last = state.bars[state.bars.length - 1]
  if (!last || now < chartBar.time || now >= chartEnd || now < last.time) return
  const total = chartBar.volume ?? 0
  let seen = state.seen
  if (!seen) {
    // First look, part way through a candle: what it did before is in the
    // fetched bars already.
    seen = { time: chartBar.time, high: chartBar.high, low: chartBar.low, volume: total }
  } else if (seen.time !== chartBar.time) {
    seen = { time: chartBar.time, high: chartBar.open, low: chartBar.open, volume: 0 }
  }
  const { close } = chartBar
  const high = chartBar.high > seen.high ? chartBar.high : close
  const low = chartBar.low < seen.low ? chartBar.low : close
  const traded = Math.max(0, total - seen.volume)
  const time = last.time + Math.floor((now - last.time) / tfSec) * tfSec
  if (time > last.time) {
    const open = time === chartBar.time ? chartBar.open : close
    state.bars.push({
      time,
      open,
      high: Math.max(open, high),
      low: Math.min(open, low),
      close,
      volume: traded,
    })
  } else {
    state.bars[state.bars.length - 1] = {
      ...last,
      high: Math.max(last.high, high),
      low: Math.min(last.low, low),
      close,
      volume: (last.volume ?? 0) + traded,
    }
  }
  state.seen = { time: chartBar.time, high: chartBar.high, low: chartBar.low, volume: total }
}

/** Put the broker's candles in place of the folded ones, except the one still forming. */
export function settle(
  state: LowerState,
  fetched: readonly Bar[],
  now: number,
  tfSec: number
): void {
  if (fetched.length === 0) return
  const first = fetched[0].time
  const last = fetched[fetched.length - 1].time
  const forming = state.bars.find((b) => b.time === last && b.time + tfSec > now)
  state.bars = [
    ...state.bars.filter((b) => b.time < first),
    ...(forming ? [...fetched.slice(0, -1), forming] : fetched),
    ...state.bars.filter((b) => b.time > last),
  ]
  state.settledTo = now
}

/** Smaller candles that ended by `cutoff`. */
export function endedBy(
  bars: readonly Bar[],
  endOf: (time: number) => number,
  cutoff: number
): Bar[] {
  let n = bars.length
  while (n > 0 && endOf(bars[n - 1].time) > cutoff) n--
  return bars.slice(0, n)
}

/**
 * For each chart candle, the last smaller candle that ended inside or before
 * it (-1 for none); and for each smaller candle, the chart candle it shows on.
 */
export function mapLower(
  lower: readonly Bar[],
  lowerEnd: (time: number) => number,
  chart: readonly Bar[],
  chartEnd: (time: number) => number
): { map: Int32Array; home: Int32Array } {
  const map = new Int32Array(chart.length).fill(-1)
  const home = new Int32Array(lower.length).fill(Math.max(0, chart.length - 1))
  let j = -1
  for (let i = 0; i < chart.length; i++) {
    const end = chartEnd(chart[i].time)
    while (j + 1 < lower.length && lowerEnd(lower[j + 1].time) <= end) home[++j] = i
    map[i] = j
  }
  return { map, home }
}
