import { describe, expect, it } from 'vitest'
import type { DeltaPair } from '@/api/delta-spreads'
import { spreadFormula } from './deltaSpread'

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
