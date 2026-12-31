import { describe, expect, it } from 'vitest'
import type { VegaAnalysisData } from '@/api/vega-analysis'
import { vegaNote } from './vegaNote'

function answer(over: Partial<VegaAnalysisData>): VegaAnalysisData {
  return {
    underlying: 'RELIANCE',
    date: '2026-12-21',
    expiry: '29DEC26',
    interval: '1m',
    atm: 1240,
    strike_mode: 'auto',
    window: 15,
    strikes: [],
    future_symbol: null,
    priced_on: 'future',
    rate: 0,
    time: [],
    spot: [],
    future: [],
    synthetic_future: [],
    ce_impact: [],
    pe_impact: [],
    ce_level: [],
    pe_level: [],
    avg_ce_vega: null,
    avg_pe_vega: null,
    strike_table: [],
    missing_legs: [],
    ...over,
  }
}

describe('vegaNote', () => {
  it('names StockMojo and its last minute when the lines are StockMojo data', () => {
    const note = vegaNote(
      answer({ source: 'stockmojo', method: 'stockmojo', data_time: '2026-12-21 15:44:00' }),
      ''
    )
    expect(note).toBe(
      "Data from StockMojo, last minute 15:44: total vega change of calls and puts across the strikes around ATM, re-centred on the latest ATM (1240), with StockMojo's Future as the price line."
    )
  })

  it("names StockMojo's synthetic future when that is its price line", () => {
    const note = vegaNote(answer({ source: 'stockmojo', price_label: 'Synth Future' }), '')
    expect(note).toContain("with StockMojo's Synth Future as the price line.")
  })

  it('says the strikes are fixed on the opening ATM when Fixed was chosen', () => {
    const note = vegaNote(answer({ source: 'stockmojo', strike_mode: 'fixed', atm: 1250 }), '')
    expect(note).toContain('fixed on the opening ATM (1250)')
    expect(note).not.toContain('re-centred')
  })

  it("describes OpenAlgo's own StockMojo method when that computed the lines", () => {
    const note = vegaNote(
      answer({
        source: 'own',
        method: 'stockmojo',
        call_strikes: [1240, 1300],
        put_strikes: [1180, 1240],
      }),
      ''
    )
    expect(note).toContain('StockMojo method: total vega of calls')
    expect(note).toContain('Calls 1240-1300, puts 1180-1240.')
    expect(note).toContain("Each leg's IV comes from its candle close")
  })

  it('keeps the strike window sentence for the other readings and adds no note', () => {
    const note = vegaNote(
      answer({ method: 'impact', priced_on: 'synthetic', missing_legs: ['RELIANCE29DEC261300CE'] }),
      '1220, 1240, 1260'
    )
    expect(note).toBe(
      "Strikes 1220, 1240, 1260. Priced on the synthetic future, which gives calls and puts the same IV. Each leg's IV comes from its candle close, so a one-candle spike usually means the option and the underlying last traded at different moments. No prices for RELIANCE29DEC261300CE."
    )
  })
})
