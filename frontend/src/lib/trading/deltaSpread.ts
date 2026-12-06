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
