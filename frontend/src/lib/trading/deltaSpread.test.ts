import { describe, expect, it } from 'vitest'
import type { DeltaPair } from '@/api/delta-spreads'
import { expired, spreadFormula } from './deltaSpread'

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
