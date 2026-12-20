import { describe, expect, it } from 'vitest'
import type { DeltaPair } from '@/api/delta-spreads'
import { addMinuteWicks, expired, isOptionSpread, spreadFormula } from './deltaSpread'

const leg = (symbol: string) => ({
  strike: 0,
  symbol,
  delta: 0,
  ltp: 0,
  bid: 0,
  ask: 0,
  iv: null,
  lotsize: 65,
  in_band: true,
})

describe('spreadFormula', () => {
  it('is short minus hedge with each leg on its exchange', () => {
    const pair = {
      side: 'CE',
      name: 'Bear call',
      status: 'ready',
      short: leg('S'),
      hedge: leg('H'),
    } as DeltaPair
    expect(spreadFormula(pair, 'NFO')).toBe('NFO:S-NFO:H')
  })
  it('is null while a side waits for prices', () => {
    expect(spreadFormula({ side: 'PE', name: 'Bull put', status: 'waiting' }, 'NFO')).toBeNull()
  })
})

describe('a past spread can be charted only until its expiry', () => {
  const today = new Date(2026, 11, 6, 10, 0)
  it('treats an expiry before today as expired', () => {
    expect(expired('21JUL26', today)).toBe(true)
    expect(expired('01DEC26', today)).toBe(true)
  })
  it('keeps the expiry day and later chartable', () => {
    expect(expired('06DEC26', today)).toBe(false)
    expect(expired('08DEC26', today)).toBe(false)
  })
  it('does not disable on an expiry it cannot read', () => {
    expect(expired('', today)).toBe(false)
    expect(expired('31XYZ26', today)).toBe(false)
  })
})

describe('isOptionSpread', () => {
  it('is an option minus an option, each leg on its exchange', () => {
    expect(isOptionSpread('NFO:NIFTY22DEC2625750CE-NFO:NIFTY22DEC2625950CE')).toBe(true)
    expect(isOptionSpread('BFO:SENSEX24DEC2680000PE-BFO:SENSEX24DEC2679000PE')).toBe(true)
  })
  it('is not a straddle, a ratio, a hyphenated name or a plain option', () => {
    expect(isOptionSpread('NFO:NIFTY22DEC2625750CE+NFO:NIFTY22DEC2625750PE')).toBe(false)
    expect(isOptionSpread('NSE:RELIANCE-NSE:TCS')).toBe(false)
    expect(isOptionSpread('BAJAJ-AUTO')).toBe(false)
    expect(isOptionSpread('NFO:NIFTY22DEC2625750CE')).toBe(false)
  })
})

describe('addMinuteWicks', () => {
  const b = (time: number, open: number, close: number) => ({
    time,
    open,
    high: Math.max(open, close),
    low: Math.min(open, close),
    close,
  })

  it("takes each bar's high and low from the minutes inside it", () => {
    // Two 5-minute bars, bodies 70-73 and 73-72; the spread swung wider inside both.
    const bars = [b(300, 70, 73), b(600, 73, 72)]
    const minutes = [
      b(300, 70, 75.5),
      b(360, 75.5, 69),
      b(420, 69, 73),
      b(600, 73, 71),
      b(660, 71, 74.25),
      b(720, 74.25, 72),
    ]
    expect(addMinuteWicks(bars, minutes, 300)).toEqual([
      { time: 300, open: 70, high: 75.5, low: 69, close: 73 },
      { time: 600, open: 73, high: 74.25, low: 71, close: 72 },
    ])
  })

  it('never counts a minute from the next bar, or one before the first', () => {
    const bars = [b(300, 70, 73), b(600, 73, 72)]
    const minutes = [b(240, 50, 50), b(540, 73, 73), b(600, 90, 72)]
    const [first, second] = addMinuteWicks(bars, minutes, 300)
    expect([first.high, first.low]).toEqual([73, 70])
    expect([second.high, second.low]).toEqual([90, 72])
  })

  it('stops a bar at its own interval when the next bar is a day later', () => {
    const bars = [b(300, 70, 73), b(90000, 60, 61)]
    const minutes = [b(300, 70, 71), b(900, 99, 99)]
    expect(addMinuteWicks(bars, minutes, 300)[0].high).toBe(73)
  })

  it('keeps the body of a bar with no minutes', () => {
    const bars = [b(300, 70, 73)]
    expect(addMinuteWicks(bars, [], 300)).toEqual([
      { time: 300, open: 70, high: 73, low: 70, close: 73 },
    ])
  })
})
