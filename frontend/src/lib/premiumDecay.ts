/**
 * Premium Decay's lines, worked out from StockMojo's premium totals exactly as
 * StockMojo's own Premium Decay page works them out, so the two pages draw the
 * same numbers.
 */

import type { PremiumDecayData } from '@/api/premium-decay'

/** Where each day's change is measured from: its first minute's close, or its open. */
export type Baseline = 'minc' | 'do'

export interface DecayLines {
  /** Epoch seconds of each minute (or candle) start. */
  time: number[]
  /** "YYYY-MM-DD HH:MM:SS" IST, as StockMojo sent it. */
  stamps: string[]
  future: (number | null)[]
  call: number[]
  put: number[]
  callChange: number[]
  putChange: number[]
}

/** A StockMojo minute, "YYYY-MM-DD HH:MM:SS" IST, as epoch seconds. */
export function epochOf(stamp: string): number {
  return Date.parse(`${stamp.replace(' ', 'T')}+05:30`) / 1000
}

/** StockMojo reads anything that is not a finite number as 0. */
function finiteOr0(v: number | null | undefined): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

/**
 * The first entry of the second day. Past the 1m timeframe StockMojo sends a
 * few earlier days, and its page leaves the oldest one out.
 */
export function firstDayCut(stamps: string[], timeframe: number): number {
  if (timeframe === 1 || stamps.length === 0) return 0
  const first = stamps[0].split(' ')[0]
  const at = stamps.findIndex((s) => !s.startsWith(first))
  return at === -1 ? 0 : at
}

/**
 * The change since the baseline. On 1m every minute is measured from the first
 * day's baseline; on longer candles each day from its own. A day with no
 * baseline is measured from its first value.
 */
export function changeSince(
  stamps: string[],
  values: number[],
  timeframe: number,
  baseline: Record<string, number> | null
): number[] {
  if (timeframe === 1) {
    const day = stamps[0] ? stamps[0].split(' ')[0] : ''
    const base = baseline && Number.isFinite(baseline[day]) ? (baseline[day] as number) : values[0]
    return values.map((v) => v - base)
  }
  let day = ''
  let base = 0
  return values.map((v, i) => {
    const d = stamps[i].split(' ')[0]
    if (d !== day) {
      day = d
      base = baseline && Number.isFinite(baseline[d]) ? (baseline[d] as number) : v
    }
    return v - base
  })
}

/** The future with gaps (0 or missing) filled forward, and leading gaps from the first price. */
export function filledFuture(values: (number | null)[]): (number | null)[] {
  const out = values.map((v) => (typeof v === 'number' && v > 0 ? v : null))
  for (let i = 1; i < out.length; i++) if (out[i] == null) out[i] = out[i - 1]
  const first = out.find((v) => v != null)
  if (first != null) for (let i = 0; i < out.length && out[i] == null; i++) out[i] = first
  return out
}

/** The average of every value up to each point. */
export function runningAverage(values: number[]): number[] {
  let sum = 0
  return values.map((v, i) => {
    sum += v
    return sum / (i + 1)
  })
}

function split(byDay: Record<string, (number | null)[]> | undefined) {
  const call: Record<string, number> = {}
  const put: Record<string, number> = {}
  for (const [day, pair] of Object.entries(byDay ?? {})) {
    const c = Number(pair?.[0])
    const p = Number(pair?.[1])
    if (pair?.[0] != null && Number.isFinite(c)) call[day] = c
    if (pair?.[1] != null && Number.isFinite(p)) put[day] = p
  }
  return { call, put }
}

/** The lines StockMojo's Premium Decay page draws from one answer. */
export function decayLines(d: PremiumDecayData, baseline: Baseline): DecayLines {
  const order = d.time.map((_, i) => i).sort((a, b) => (d.time[a] < d.time[b] ? -1 : 1))
  let stamps = order.map((i) => d.time[i])
  let call = order.map((i) => finiteOr0(d.call[i]))
  let put = order.map((i) => finiteOr0(d.put[i]))
  let future: (number | null)[] = order.map((i) => finiteOr0(d.future[i]))
  const cut = firstDayCut(stamps, d.timeframe)
  if (cut > 0) {
    stamps = stamps.slice(cut)
    call = call.slice(cut)
    put = put.slice(cut)
    future = future.slice(cut)
  }
  const base = split(baseline === 'do' ? d.day_open : d.first_close)
  return {
    time: stamps.map(epochOf),
    stamps,
    future: filledFuture(future),
    call,
    put,
    callChange: changeSince(stamps, call, d.timeframe, base.call),
    putChange: changeSince(stamps, put, d.timeframe, base.put),
  }
}

/** The page's number style: up to two decimals, Indian grouping, no trailing zeros. */
export function decayNumber(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '--'
  return v.toLocaleString('en-IN', { maximumFractionDigits: 2 })
}
