import { describe, expect, it } from 'vitest'
import type { DayBlock, DayExpiry } from '@/api/simulator'
import {
  exitLeg,
  fillPrice,
  isStale,
  minuteLabel,
  minuteOf,
  mtmSeries,
  quoteAt,
  rollingStraddle,
  type SimLeg,
  strikeByDelta,
  totals,
} from './replay'

const N = 10
const row = (vals: Record<number, number>) =>
  Array.from({ length: N }, (_, i) => (i in vals ? vals[i] : null))

const exp: DayExpiry = {
  code: '19JUN25',
  date: '2025-06-19',
  expiry_ts: 0,
  lot_size: 75,
  strikes: [100, 110],
  forward: row({ 0: 105 }),
  ce: {
    close: [row({ 0: 10, 3: 12 }), row({ 0: 4 })],
    iv: [row({ 0: 14 }), row({ 0: 15 })],
    delta: [Array(N).fill(0.6), Array(N).fill(0.25)],
  },
  pe: {
    close: [row({ 0: 5 }), row({ 0: 9 })],
    iv: [row({}), row({})],
    delta: [Array(N).fill(-0.4), Array(N).fill(-0.75)],
  },
}
const block: DayBlock = {
  underlying: 'NIFTY',
  exchange: 'NFO',
  date: '2025-06-12',
  start: 0,
  step: 50,
  spot: Array(N).fill(105),
  expiries: [exp],
  has_oi: false,
}

const leg = (over: Partial<SimLeg> = {}): SimLeg => ({
  id: 'a',
  expiry: '19JUN25',
  expiryTs: 0,
  strike: 100,
  kind: 'CE',
  action: 'SELL',
  lots: 2,
  lotSize: 75,
  entryPrice: 10,
  entryMinute: 0,
  entryCharges: 40,
  ...over,
})

describe('replay clock', () => {
  it('labels the clock at the end of each bar', () => {
    expect(minuteLabel(0)).toBe('09:16')
    expect(minuteLabel(374)).toBe('15:30')
    expect(minuteOf(10, 2)).toBe(46)
    expect(minuteOf(8, 0)).toBe(0)
  })

  it('reads the last traded price at or before the minute', () => {
    expect(quoteAt(exp, 'CE', 0, 2)?.price).toBe(10)
    expect(quoteAt(exp, 'CE', 0, 2)?.minute).toBe(0)
    expect(quoteAt(exp, 'CE', 0, 5)?.price).toBe(12)
  })

  it('marks a strike stale after five minutes without a trade', () => {
    expect(isStale(quoteAt(exp, 'CE', 1, 5), 5)).toBe(false)
    expect(isStale(quoteAt(exp, 'CE', 1, 6), 6)).toBe(true)
    expect(isStale(null, 0)).toBe(true)
  })

  it('picks a strike by delta among fresh quotes', () => {
    expect(strikeByDelta(exp, 'CE', 0.2, 0)).toBe(110)
    expect(strikeByDelta(exp, 'CE', 0.2, 9)).toBe(null)
  })
})

describe('practice book', () => {
  it('moves fills against the trader by the slippage', () => {
    expect(fillPrice(100, 'BUY', 0.25)).toBe(100.25)
    expect(fillPrice(100, 'SELL', 0.25)).toBe(99.75)
    expect(fillPrice(0.1, 'SELL', 0.25)).toBe(0.05)
  })

  it('splits a part exit and shares the entry charges', () => {
    const out = exitLeg([leg()], 'a', 1, 6, 4, 20, 'b')
    expect(out).toHaveLength(2)
    expect(out[0]).toMatchObject({
      id: 'a',
      lots: 1,
      exitPrice: 6,
      exitMinute: 4,
      entryCharges: 20,
    })
    expect(out[1]).toMatchObject({ id: 'b', lots: 1, entryCharges: 20 })
    expect(out[1].exitPrice).toBeUndefined()
  })

  it('books exits and marks open legs, charges kept apart', () => {
    const legs = exitLeg([leg()], 'a', 1, 6, 4, 20, 'b')
    const t = totals(legs, () => 12)
    expect(t.booked).toBe(300) // sold 10, bought back 6, 75 qty
    expect(t.open).toBe(-150) // sold 10, now 12
    expect(t.charges).toBe(60)
    expect(t.net).toBe(90)
  })

  it('builds MTM from entry, freezing a leg after its exit', () => {
    const legs = exitLeg([leg()], 'a', 2, 11, 2, 0, 'b')
    const s = mtmSeries(block, legs, 5)
    expect(s.map((p) => p.pnl)).toEqual([0, 0, -150, -150, -150, -150])
    const open = mtmSeries(block, [leg({ lots: 1 })], 4)
    expect(open.at(-1)?.pnl).toBe(-150)
  })
})

describe('rolling straddle', () => {
  it('sums call and put at the ATM strike and skips stale minutes', () => {
    const s = rollingStraddle(block, exp, 9)
    // forward 105 is equidistant; the first strike wins: 100 CE 10 + PE 5
    expect(s[0]).toMatchObject({ minute: 0, strike: 100, value: 15 })
    expect(s.find((p) => p.minute === 3)?.value).toBe(17)
    // PE 100 last traded at 0, stale after minute 5
    expect(s.map((p) => p.minute)).toEqual([0, 1, 2, 3, 4, 5])
  })
})
