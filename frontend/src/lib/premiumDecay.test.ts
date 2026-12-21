import { describe, expect, it } from 'vitest'
import type { PremiumDecayData } from '@/api/premium-decay'
import {
  changeSince,
  decayLines,
  decayNumber,
  epochOf,
  filledFuture,
  firstDayCut,
  runningAverage,
} from './premiumDecay'

function answer(extra: Partial<PremiumDecayData> = {}): PremiumDecayData {
  return {
    underlying: 'NIFTY',
    live: true,
    date: '2026-12-21',
    expiry: '2026-12-22',
    timeframe: 1,
    time: ['2026-12-21 09:15:00', '2026-12-21 09:16:00', '2026-12-21 09:17:00'],
    call: [874.9, 820.55, 859.95],
    put: [554.9, 671.75, 620.25],
    future: [25646.5, 0, 25635.85],
    day_open: { '2026-12-21': [1539.35, 344.15] },
    first_close: { '2026-12-21': [874.9, 554.9] },
    data_time: '2026-12-21 09:17:00',
    atm: 25600,
    range: [25450, 25750],
    strike_list: [25450, 25500],
    strikes: [58564, 58565],
    instruments: [3, 4],
    spot: 25562.55,
    ...extra,
  }
}

describe('premium decay lines', () => {
  it('measures the change from the first minute close or from the day open', () => {
    const close = decayLines(answer(), 'minc')
    expect(close.callChange.map((v) => +v.toFixed(2))).toEqual([0, -54.35, -14.95])
    expect(close.putChange.map((v) => +v.toFixed(2))).toEqual([0, 116.85, 65.35])
    const open = decayLines(answer(), 'do')
    expect(open.callChange.map((v) => +v.toFixed(2))).toEqual([-664.45, -718.8, -679.4])
    expect(open.putChange.map((v) => +v.toFixed(2))).toEqual([210.75, 327.6, 276.1])
  })

  it('measures from the first value when StockMojo sent no baseline for the day', () => {
    const lines = decayLines(answer({ first_close: {} }), 'minc')
    expect(lines.callChange.map((v) => +v.toFixed(2))).toEqual([0, -54.35, -14.95])
  })

  it('reads a missing premium as 0 and fills a missing future from the minute before', () => {
    const lines = decayLines(answer({ call: [874.9, null, 859.95] }), 'minc')
    expect(lines.call).toEqual([874.9, 0, 859.95])
    expect(lines.future).toEqual([25646.5, 25646.5, 25635.85])
    expect(filledFuture([null, 0, 25600, null])).toEqual([25600, 25600, 25600, 25600])
    expect(filledFuture([null, null])).toEqual([null, null])
  })

  it('past 1m leaves out the oldest day and measures each day from its own baseline', () => {
    const lines = decayLines(
      answer({
        timeframe: 5,
        time: [
          '2026-12-17 15:40:00',
          '2026-12-18 09:15:00',
          '2026-12-18 09:20:00',
          '2026-12-21 09:15:00',
        ],
        call: [10, 100, 90, 200],
        put: [20, 50, 60, 300],
        future: [1, 2, 3, 4],
        first_close: { '2026-12-18': [110, 40] },
      }),
      'minc'
    )
    expect(lines.stamps).toEqual([
      '2026-12-18 09:15:00',
      '2026-12-18 09:20:00',
      '2026-12-21 09:15:00',
    ])
    expect(lines.callChange).toEqual([-10, -20, 0])
    expect(lines.putChange).toEqual([10, 20, 0])
  })

  it('on 1m measures every minute from the first day baseline', () => {
    expect(
      changeSince(['2026-12-18 15:44:00', '2026-12-21 09:15:00'], [100, 130], 1, {
        '2026-12-18': 90,
        '2026-12-21': 130,
      })
    ).toEqual([10, 40])
  })

  it('cuts only past 1m, at the first entry of a new day', () => {
    expect(firstDayCut(['2026-12-18 09:15:00', '2026-12-21 09:15:00'], 1)).toBe(0)
    expect(firstDayCut(['2026-12-18 09:15:00', '2026-12-21 09:15:00'], 15)).toBe(1)
    expect(firstDayCut(['2026-12-21 09:15:00', '2026-12-21 09:20:00'], 5)).toBe(0)
    expect(firstDayCut([], 60)).toBe(0)
  })

  it('sorts minutes StockMojo sent out of order', () => {
    const lines = decayLines(
      answer({
        time: ['2026-12-21 09:16:00', '2026-12-21 09:15:00'],
        call: [2, 1],
        put: [4, 3],
        future: [6, 5],
        first_close: {},
      }),
      'minc'
    )
    expect(lines.call).toEqual([1, 2])
    expect(lines.future).toEqual([5, 6])
  })

  it('averages every value up to each point, and reads minutes as IST', () => {
    expect(runningAverage([0, -10, 10, 20])).toEqual([0, -5, 0, 5])
    expect(epochOf('2026-12-21 09:15:00')).toBe(Date.UTC(2026, 11, 21, 3, 45) / 1000)
  })

  it('prints numbers as StockMojo does', () => {
    expect(decayNumber(25576.15)).toBe('25,576.15')
    expect(decayNumber(-341)).toBe('-341')
    expect(decayNumber(144.254)).toBe('144.25')
    expect(decayNumber(null)).toBe('--')
  })
})
