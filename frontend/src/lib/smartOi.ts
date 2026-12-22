/**
 * Smart OI's candles and lines, worked out from the call and put open interest
 * totals exactly as StockMojo's own Smart OI page works them out, so the two
 * pages draw the same numbers.
 *
 * A Smart OI candle is the rise in put OI less the rise in call OI over the
 * candle: open at zero, close at that difference. The change lines measure the
 * same totals from the session's first point, which, live, is the session
 * before's close.
 */

import type { SmartOiData, SmartOiSpot } from '@/api/smart-oi'
import { epochOf } from '@/lib/premiumDecay'

/** The candle lengths StockMojo's page offers, in minutes; it opens on 3. */
export const SMART_OI_TIMEFRAMES = [1, 3, 5, 15] as const
export const DEFAULT_TIMEFRAME = 3

/** StockMojo's colours; the Smart OI candles at 70 percent, as its page draws them. */
export const SMART_OI_COLORS = {
  up: '#089981',
  down: '#F23645',
  smartUp: '#34d399b3',
  smartDown: '#f87171b3',
  call: '#4caf50',
  put: '#f5695f',
} as const

export interface Candle {
  time: number
  open: number
  high: number
  low: number
  close: number
}

export interface SmartOiSeries {
  /** Epoch seconds of each candle's first minute. */
  time: number[]
  candles: Candle[]
  po: number[]
  co: number[]
  /** Put OI less call OI. */
  diffTotal: number[]
  poDayChange: number[]
  coDayChange: number[]
  diffDayChange: number[]
  /** Put OI over call OI; null where call OI is zero. */
  pcr: (number | null)[]
  /** The day's put volume over its call volume so far; null before any call volume. */
  volPcrTotal: (number | null)[]
  callVol: number[]
  putVol: number[]
}

interface Point {
  /** The minute whose totals the candle closes on. */
  value: number
  /** The minute the candle is labelled with. */
  label: number
}

const day = (stamp: string | undefined): string | null => (stamp ? stamp.slice(0, 10) : null)

/**
 * The minutes each candle reads. On 1 minute, every minute. Longer, a candle
 * starts on each minute a whole number of candle lengths after the first, and
 * closes on the minute before the next one starts.
 */
function candlePoints(times: string[], n: number, timeframe: number, baseline: boolean): Point[] {
  const points: Point[] = []
  if (timeframe <= 1 || n <= 2) {
    for (let i = 0; i < n; i++) points.push({ value: i, label: i })
    return points
  }
  const first = baseline ? 1 : 0
  if (baseline) points.push({ value: 0, label: 0 })
  // Counted from the open, where every session starts, so a record that began
  // late still draws its candles on the usual minutes.
  const origin = times[first] ? epochOf(`${times[first].slice(0, 10)} 09:15:00`) * 1000 : 0
  const starts: number[] = []
  if (origin) {
    for (let i = first; i < n; i++) {
      const at = times[i] ? epochOf(times[i]) * 1000 : 0
      if (i === first || Math.floor((at - origin) / 60000) % timeframe === 0) starts.push(i)
    }
  }
  for (let j = 0; j < starts.length; j++) {
    const next = j + 1 < starts.length ? starts[j + 1] : n
    points.push({ value: Math.max(starts[j], next - 1), label: starts[j] })
  }
  return points
}

function running(values: number[], from: number, n: number): number[] {
  const out = new Array<number>(n).fill(0)
  let sum = 0
  for (let i = from; i < n; i++) {
    sum += Number(values[i] ?? 0)
    out[i] = sum
  }
  return out
}

/** Smart OI's candles, change lines, ratios and volumes for one session. */
export function smartOiSeries(d: SmartOiData, timeframe: number): SmartOiSeries {
  const out: SmartOiSeries = {
    time: [],
    candles: [],
    po: [],
    co: [],
    diffTotal: [],
    poDayChange: [],
    coDayChange: [],
    diffDayChange: [],
    pcr: [],
    volPcrTotal: [],
    callVol: [],
    putVol: [],
  }
  const { time: times, co, po } = d
  const n = Math.min(times.length, co.length, po.length)
  if (n === 0) return out
  // The first point is the session before's close when it falls on another day.
  const a = day(times[0])
  const b = day(times[1])
  const baseline = a != null && b != null && a !== b
  const callBase = co[0] || 0
  const putBase = po[0] || 0
  const from = baseline ? 1 : 0
  const callCum = running(d.cv, from, n)
  const putCum = running(d.pv, from, n)

  let lastPut: number | null = null
  let lastCall: number | null = null
  let prev = from - 1
  candlePoints(times, n, Math.max(1, timeframe), baseline).forEach(({ value, label }, k) => {
    const put = po[value]
    const call = co[value]
    const putRise = lastPut === null ? 0 : put - lastPut
    const callRise = lastCall === null ? 0 : call - lastCall
    lastPut = put
    lastCall = call
    if (baseline && k === 0) return
    const smart = putRise - callRise
    const t = epochOf(times[label])
    out.time.push(t)
    out.candles.push({
      time: t,
      open: 0,
      close: smart,
      high: smart > 0 ? smart : 0,
      low: smart < 0 ? smart : 0,
    })
    out.po.push(put)
    out.co.push(call)
    out.diffTotal.push(put - call)
    out.poDayChange.push(put - putBase)
    out.coDayChange.push(call - callBase)
    out.diffDayChange.push(put - putBase - (call - callBase))
    out.pcr.push(call ? put / call : null)
    out.volPcrTotal.push(callCum[value] > 0 ? putCum[value] / callCum[value] : null)
    out.callVol.push(callCum[value] - (prev >= 0 ? callCum[prev] : 0))
    out.putVol.push(putCum[value] - (prev >= 0 ? putCum[prev] : 0))
    prev = value
  })
  return out
}

/**
 * The underlying's candles, every `timeframe` minutes counted from its first
 * minute, then flat candles at the last close for any Smart OI candle beyond
 * them, as StockMojo's page pads them. Without any price there is nothing to pad.
 */
export function priceCandles(spot: SmartOiSpot, timeframe: number, smartTimes: number[]): Candle[] {
  const out: Candle[] = []
  const step = Math.max(1, timeframe)
  const n = spot.time.length
  for (let i = 0; i < n; i += step) {
    const end = Math.min(i + step - 1, n - 1)
    let high = Number.NEGATIVE_INFINITY
    let low = Number.POSITIVE_INFINITY
    for (let j = i; j <= end; j++) {
      if (spot.high[j] > high) high = spot.high[j]
      if (spot.low[j] < low) low = spot.low[j]
    }
    const open = spot.open[i] || 0
    out.push({
      time: epochOf(spot.time[i]),
      open,
      high: high === Number.NEGATIVE_INFINITY ? open : high,
      low: low === Number.POSITIVE_INFINITY ? open : low,
      close: spot.close[end] || 0,
    })
  }
  // No candles at all draws no price, rather than a flat line at zero.
  if (out.length === 0) return out
  const close = out[out.length - 1].close
  for (let k = out.length; k < smartTimes.length; k++) {
    const t = smartTimes[k]
    out.push({ time: t, open: close, high: close, low: close, close })
  }
  return out
}

/**
 * The session as it stood at minute `index`, for the replay slider: the totals
 * up to it and the price candles that had started by then.
 */
export function replayAt(d: SmartOiData, index: number): SmartOiData {
  if (index < 0 || index >= d.time.length - 1) return d
  const keep = index + 1
  const cut = d.time[index]
  let m = d.spot.time.length
  while (m > 0 && d.spot.time[m - 1] > cut) m--
  return {
    ...d,
    time: d.time.slice(0, keep),
    co: d.co.slice(0, keep),
    po: d.po.slice(0, keep),
    cv: d.cv.slice(0, keep),
    pv: d.pv.slice(0, keep),
    spot: {
      time: d.spot.time.slice(0, m),
      open: d.spot.open.slice(0, m),
      high: d.spot.high.slice(0, m),
      low: d.spot.low.slice(0, m),
      close: d.spot.close.slice(0, m),
    },
  }
}

/** "6.41Cr", "17.78L", "-9.33Cr", "4,512": StockMojo's Indian units. */
export function indianNumber(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '--'
  const size = Math.abs(v)
  if (size >= 1e7) {
    const cr = v / 1e7
    return `${Number.isInteger(cr) ? cr : cr.toFixed(2)}Cr`
  }
  if (size >= 1e5) {
    const lakh = v / 1e5
    return `${Number.isInteger(lakh) ? lakh : lakh.toFixed(2)}L`
  }
  return v.toLocaleString('en-IN', { minimumFractionDigits: 0 })
}

/** A put-call ratio to three places, without trailing zeros, as StockMojo prints it ("0.62"). */
export function ratio(v: number | null | undefined): string {
  return v == null || !Number.isFinite(v) ? '--' : String(Number(v.toFixed(3)))
}
