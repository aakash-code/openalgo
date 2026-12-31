import type { VegaAnalysisData } from '@/api/vega-analysis'

/**
 * The sentence under the Vega Analysis chart: where the lines come from and
 * how they were worked out.
 */
export function vegaNote(data: VegaAnalysisData, strikeList: string): string {
  const parts: string[] = []
  if (data.source === 'stockmojo') {
    const minute = data.data_time ? `, last minute ${data.data_time.slice(11, 16)}` : ''
    parts.push(
      `Data from StockMojo${minute}: total vega change of calls and puts across the strikes around ATM, ${data.strike_mode === 'fixed' ? `fixed on the opening ATM (${data.atm})` : `re-centred on the latest ATM (${data.atm})`}, with StockMojo's ${data.price_label ?? 'Future'} as the price line.`
    )
  } else {
    if (data.method === 'stockmojo') {
      const calls = data.call_strikes ?? []
      const puts = data.put_strikes ?? []
      parts.push(
        `StockMojo method: total vega of calls at ATM and the 15 strikes above, puts at ATM and the 15 below, minus the open, priced on the synthetic future at 0%. Calls ${calls[0]}-${calls[calls.length - 1]}, puts ${puts[0]}-${puts[puts.length - 1]}.`
      )
    } else {
      const pricedOn =
        data.priced_on === 'future'
          ? data.future_symbol
          : data.priced_on === 'synthetic'
            ? 'the synthetic future, which gives calls and puts the same IV'
            : `spot carried to expiry at ${(data.rate * 100).toFixed(1)}%`
      parts.push(`Strikes ${strikeList}. Priced on ${pricedOn}.`)
    }
    parts.push(
      "Each leg's IV comes from its candle close, so a one-candle spike usually means the option and the underlying last traded at different moments."
    )
  }
  if (data.missing_legs.length > 0) parts.push(`No prices for ${data.missing_legs.join(', ')}.`)
  return parts.join(' ')
}

function dayLabel(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  })
}

/** What a live page says while it shows an older session than the last one. */
export function missingDayNote(missing: string, shown: string): string {
  return `Showing ${dayLabel(shown)}. Your broker's prices for ${dayLabel(missing)} are not available yet.`
}
