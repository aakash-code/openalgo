import { describe, expect, it } from 'vitest'
import { heatMax, oiScale, strikeTick } from './writerFlowUnits'

describe('the unit Writer Flow shows open interest in', () => {
  it('shows NSE and BSE quantity in lakh, never as contracts', () => {
    // NIFTY 23900 CE held 5,130,775 on 19-Oct-2026: 78,935 lots of 65. The
    // exchange counts a lot as one contract, so "51 lakh contracts" read 65
    // times too high.
    const s = oiScale('quantity')
    expect(s.divisor).toBe(1e5)
    expect(s.word).toBe('lakh qty')
  })

  it('shows MCX lots as lots, not divided into lakh', () => {
    // CRUDEOIL 9000 PE held 6,094 lots: as lakh it drew 0.06.
    expect(oiScale('lots')).toEqual({ divisor: 1, word: 'lots' })
  })

  it('reads an older OpenAlgo that does not say as quantity', () => {
    expect(oiScale(undefined)).toEqual(oiScale('quantity'))
  })
})

describe('the heatmap colour scale', () => {
  it('reads MCX moves in lots, which scaled as lakh drew no colour', () => {
    expect(heatMax([null, 12, -40, 30], 'lots')).toBe(40)
  })

  it('keeps a quiet NSE day pale', () => {
    expect(heatMax([100, -200, null], 'quantity')).toBe(5e4)
    expect(heatMax([], 'quantity')).toBe(5e4)
  })
})

describe('the strike axis', () => {
  it('follows the gap between the strikes, not NIFTY for every underlying', () => {
    expect(strikeTick([240, 242.5, 245])).toBe(2.5)
    expect(strikeTick([80000, 80100, 80200])).toBe(100)
    expect(strikeTick(Array.from({ length: 21 }, (_, i) => 24000 + i * 50))).toBe(100)
    expect(strikeTick([24000])).toBeUndefined()
  })
})
