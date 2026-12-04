import type { DeltaPair } from '@/api/delta-spreads'

/** The spread as a chart formula: short minus hedge, which the chart draws like any symbol. */
export function spreadFormula(pair: DeltaPair, exchange: string): string | null {
  if (!pair.short || !pair.hedge) return null
  return `${exchange}:${pair.short.symbol}-${exchange}:${pair.hedge.symbol}`
}
