import { describe, expect, it } from 'vitest'
import { ruleExpiry } from '../../../../strategies/indicators/atm_straddle_vwap.js'
import { rootOf } from '../../../../strategies/indicators/oi_change.js'

const day = (iso) => Date.parse(`${iso}T00:00:00Z`) / 864e5
const iso = (d) => new Date(d * 864e5).toISOString().slice(0, 10)

describe('the expiry of a past day, whose contracts are no longer listed', () => {
  it.each([
    ['NFO', 'NIFTY', '2026-12-09', '2026-12-15'],
    ['NFO', 'NIFTY', '2026-12-15', '2026-12-15'],
    ['BFO', 'SENSEX', '2026-12-09', '2026-12-10'],
    ['NFO', 'BANKNIFTY', '2026-12-09', '2026-12-29'],
    ['NFO', 'BANKNIFTY', '2026-12-30', '2027-01-26'],
    ['BFO', 'BANKEX', '2026-12-09', '2026-12-31'],
  ])('%s %s on %s is %s', (exchange, root, on, expiry) => {
    expect(iso(ruleExpiry(day(on), exchange, root))).toBe(expiry)
  })
})

describe('the underlying of a chart', () => {
  it.each([
    ['NIFTY29DEC26FUT', 'NIFTY'],
    ['NIFTYNXT5026JAN27FUT', 'NIFTYNXT50'],
    ['SENSEX5031DEC2685000CE', 'SENSEX50'],
    ['360ONE29DEC26FUT', '360ONE'],
    ['BAJAJ-AUTO29DEC26FUT', 'BAJAJ-AUTO'],
    ['RELIANCE', 'RELIANCE'],
  ])('%s is %s', (symbol, root) => {
    expect(rootOf(symbol)).toBe(root)
  })
})
