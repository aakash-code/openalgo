import type { Bar } from 'openalgo-charts'
import type { DeltaPair } from '@/api/delta-spreads'

/** The spread as a chart formula: short minus hedge, which the chart draws like any symbol. */
export function spreadFormula(pair: DeltaPair, exchange: string): string | null {
  if (!pair.short || !pair.hedge) return null
  return `${exchange}:${pair.short.symbol}-${exchange}:${pair.hedge.symbol}`
}

/** Whether a DDMMMYY expiry is before today, so its contracts can no longer be charted. */
export function expired(expiry: string, today = new Date()): boolean {
  const m = /^(\d{2})([A-Z]{3})(\d{2})$/.exec(expiry)
  if (!m) return false
  const months = 'JANFEBMARAPRMAYJUNJULAUGSEPOCTNOVDEC'
  const month = months.indexOf(m[2]) / 3
  if (month < 0 || !Number.isInteger(month)) return false
  const end = new Date(2000 + Number(m[3]), month, Number(m[1]), 23, 59, 59)
  return end < today
}

/**
 * A Delta Spreads chart: one option minus another, each leg naming its exchange.
 *
 * Recognised from the formula itself rather than from which panel loaded it, so
 * a spread restored with a saved layout is drawn the same way as a new one.
 */
export function isOptionSpread(symbol: string): boolean {
  return /^[A-Z_]+:[A-Z0-9.]+(CE|PE)-[A-Z_]+:[A-Z0-9.]+(CE|PE)$/.test(symbol)
}

/**
 * Give each spread candle the high and low its minutes actually reached.
 *
 * Two legs' candles cannot say where their difference went inside a bar: the
 * short and the hedge do not make their extremes at the same moment, so the
 * chart's fold of the candles keeps the exact open and close and has no wicks.
 * The spread at every minute's open and close is exact, though, so the highest
 * and lowest of those inside a bar are real extremes, to the minute. A bar with
 * no minutes in `minutes` keeps the body it had.
 */
export function addMinuteWicks(
  bars: readonly Bar[],
  minutes: readonly Bar[],
  intervalSec: number
): Bar[] {
  const out: Bar[] = []
  let m = 0
  for (const bar of bars) {
    const end = bar.time + intervalSec
    while (m < minutes.length && minutes[m].time < bar.time) m++
    let high = bar.high
    let low = bar.low
    while (m < minutes.length && minutes[m].time < end) {
      const v = minutes[m]
      high = Math.max(high, v.open, v.close)
      low = Math.min(low, v.open, v.close)
      m++
    }
    out.push(high === bar.high && low === bar.low ? bar : { ...bar, high, low })
  }
  return out
}
