/**
 * What this pins: Smart OI's candles, change lines, ratios and volumes are
 * worked out as StockMojo's page works them out, live (the first point is the
 * session before's close) and for a past day (no such point), on 1 minute and
 * on longer candles; the price candles group and pad as its page does; replay
 * cuts both at the chosen minute; and numbers print in its Indian units.
 */

import { describe, expect, it } from 'vitest'
import type { SmartOiData } from '@/api/smart-oi'
import { indianNumber, priceCandles, ratio, replayAt, smartOiSeries } from './smartOi'

const at = (hhmm: string, day = '2026-12-21') => Date.parse(`${day}T${hhmm}:00+05:30`) / 1000

function session(partial: Partial<SmartOiData>): SmartOiData {
  return {
    source: 'stockmojo',
    underlying: 'NIFTY',
    live: true,
    date: '2026-12-21',
    expiry: '2026-12-22',
    time: [],
    co: [],
    po: [],
    cv: [],
    pv: [],
    atm: 25500,
    range: [25400, 25600],
    strike_list: [],
    data_time: null,
    limited: false,
    spot: { time: [], open: [], high: [], low: [], close: [] },
    ...partial,
  }
}

const LIVE = session({
  time: [
    '2026-12-18 15:45:00',
    '2026-12-21 09:15:00',
    '2026-12-21 09:16:00',
    '2026-12-21 09:17:00',
    '2026-12-21 09:18:00',
  ],
  co: [100, 110, 130, 120, 150],
  po: [200, 230, 220, 260, 270],
  cv: [0, 5, 7, 3, 2],
  pv: [0, 6, 2, 4, 1],
})

describe('smartOiSeries', () => {
  it('measures live candles from the previous close and leaves that point out', () => {
    const s = smartOiSeries(LIVE, 1)
    expect(s.time).toEqual([at('09:15'), at('09:16'), at('09:17'), at('09:18')])
    expect(s.candles.map((c) => c.close)).toEqual([20, -30, 50, -20])
    expect(s.candles[1]).toEqual({ time: at('09:16'), open: 0, close: -30, high: 0, low: -30 })
    expect(s.candles[0]).toEqual({ time: at('09:15'), open: 0, close: 20, high: 20, low: 0 })
    expect(s.poDayChange).toEqual([30, 20, 60, 70])
    expect(s.coDayChange).toEqual([10, 30, 20, 50])
    expect(s.diffDayChange).toEqual([20, -10, 40, 20])
    expect(s.diffTotal).toEqual([120, 90, 140, 120])
    expect(s.callVol).toEqual([5, 7, 3, 2])
    expect(s.putVol).toEqual([6, 2, 4, 1])
    expect(s.volPcrTotal).toEqual([6 / 5, 8 / 12, 12 / 15, 13 / 17])
    expect(s.pcr).toEqual([230 / 110, 220 / 130, 260 / 120, 270 / 150])
  })

  it('closes a longer candle on the minute before the next one starts', () => {
    const s = smartOiSeries(LIVE, 3)
    expect(s.time).toEqual([at('09:15'), at('09:18')])
    // 09:15 to 09:17: puts 200 to 260, calls 100 to 120; then 09:18: puts +10, calls +30.
    expect(s.candles.map((c) => c.close)).toEqual([40, -20])
    expect(s.callVol).toEqual([15, 2])
    expect(s.putVol).toEqual([12, 1])
    expect(s.volPcrTotal).toEqual([12 / 15, 13 / 17])
    expect(s.coDayChange).toEqual([20, 50])
  })

  it('starts a past day at its open, its first candle flat', () => {
    const past = session({
      live: false,
      time: ['2026-12-18 09:15:00', '2026-12-18 09:16:00', '2026-12-18 09:17:00'],
      co: [100, 110, 130],
      po: [200, 230, 220],
      cv: [5, 7, 3],
      pv: [6, 2, 4],
    })
    const s = smartOiSeries(past, 1)
    expect(s.candles.map((c) => c.close)).toEqual([0, 20, -30])
    expect(s.poDayChange).toEqual([0, 30, 20])
    expect(s.callVol).toEqual([5, 7, 3])
    expect(s.volPcrTotal).toEqual([6 / 5, 8 / 12, 12 / 15])
  })

  it('draws nothing for an empty session, and no ratio over zero call OI', () => {
    expect(smartOiSeries(session({}), 3).candles).toEqual([])
    const zero = session({
      time: ['2026-12-21 09:15:00', '2026-12-21 09:16:00', '2026-12-21 09:17:00'],
      co: [0, 0, 10],
      po: [5, 6, 7],
      cv: [0, 0, 0],
      pv: [1, 1, 1],
    })
    const s = smartOiSeries(zero, 1)
    expect(s.pcr).toEqual([null, null, 0.7])
    expect(s.volPcrTotal).toEqual([null, null, null])
  })
})

describe('priceCandles', () => {
  const spot = {
    time: ['2026-12-21 09:15:00', '2026-12-21 09:16:00', '2026-12-21 09:17:00', '2026-12-21 09:18:00'],
    open: [100, 102, 101, 104],
    high: [103, 105, 102, 106],
    low: [99, 101, 98, 103],
    close: [102, 101, 100, 105],
  }

  it('groups every timeframe minutes from the first', () => {
    expect(priceCandles(spot, 3, [])).toEqual([
      { time: at('09:15'), open: 100, high: 105, low: 98, close: 100 },
      { time: at('09:18'), open: 104, high: 106, low: 103, close: 105 },
    ])
  })

  it('draws no price at all when none was sent, never a line at zero', () => {
    const none = { time: [], open: [], high: [], low: [], close: [] }
    expect(priceCandles(none, 3, [at('09:15'), at('09:18')])).toEqual([])
  })

  it('pads with flat candles at the last close where Smart OI runs further', () => {
    const one = { time: [spot.time[0]], open: [100], high: [103], low: [99], close: [102] }
    expect(priceCandles(one, 1, [at('09:15'), at('09:16')])).toEqual([
      { time: at('09:15'), open: 100, high: 103, low: 99, close: 102 },
      { time: at('09:16'), open: 102, high: 102, low: 102, close: 102 },
    ])
  })
})

describe('replayAt', () => {
  it('keeps the totals and the price minutes up to the chosen one', () => {
    const d = {
      ...LIVE,
      spot: {
        time: ['2026-12-21 09:15:00', '2026-12-21 09:16:00', '2026-12-21 09:17:00'],
        open: [1, 2, 3],
        high: [1, 2, 3],
        low: [1, 2, 3],
        close: [1, 2, 3],
      },
    }
    const cut = replayAt(d, 2)
    expect(cut.time).toEqual(['2026-12-18 15:45:00', '2026-12-21 09:15:00', '2026-12-21 09:16:00'])
    expect(cut.co).toEqual([100, 110, 130])
    expect(cut.pv).toEqual([0, 6, 2])
    expect(cut.spot.time).toEqual(['2026-12-21 09:15:00', '2026-12-21 09:16:00'])
    expect(replayAt(d, 4)).toBe(d)
    expect(replayAt(d, -1)).toBe(d)
  })
})

describe('numbers', () => {
  it("prints StockMojo's Indian units", () => {
    expect(indianNumber(64_100_000)).toBe('6.41Cr')
    expect(indianNumber(-93_300_000)).toBe('-9.33Cr')
    expect(indianNumber(1_778_000)).toBe('17.78L')
    expect(indianNumber(10_000_000)).toBe('1Cr')
    expect(indianNumber(4512)).toBe('4,512')
    expect(indianNumber(null)).toBe('--')
    expect(ratio(0.5594)).toBe('0.559')
    expect(ratio(0.6201)).toBe('0.62')
    expect(ratio(0.7)).toBe('0.7')
    expect(ratio(null)).toBe('--')
  })
})
