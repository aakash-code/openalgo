/**
 * What this pins: OpenAlgo's StockMojo reading labels and shades its numbers
 * the way StockMojo's own Vega Analysis page does, so the two read the same.
 * The expected values were read off StockMojo's page.
 */

import { describe, expect, it } from 'vitest'
import {
  apiExpiry,
  cellTones,
  dataTimeLabel,
  expiryLabel,
  isoFromBrokerExpiry,
  looseNumber,
  putCallDifference,
  tableNumber,
  tableNumberColor,
  tableTime,
  tooltipTime,
} from './stockmojoVega'

// 21 Dec 2026 11:10 IST.
const AT_1110 = Date.UTC(2026, 11, 21, 5, 40) / 1000

describe('cellTones', () => {
  it('marks the high strong green, the low strong red and the rest by their last move', () => {
    expect(cellTones([0, 0.2, 0.1, 0.1, 0.5, -0.3, -0.1])).toEqual([
      'none',
      'up',
      'down',
      'down',
      'max',
      'min',
      'up',
    ])
  })

  it('gives the high precedence when the first row is both high and low', () => {
    expect(cellTones([0, 0])).toEqual(['max', 'max'])
  })

  it('shades an opening zero as the high of a falling column and the low of a rising one', () => {
    expect(cellTones([0, -0.4, -0.2])).toEqual(['max', 'min', 'up'])
    expect(cellTones([0, 0.4, 0.2])).toEqual(['min', 'max', 'down'])
  })

  it('leaves a missing value unshaded and compares across it', () => {
    expect(cellTones([0.1, null, 0.3, 0.2, 0.25])).toEqual(['min', 'none', 'max', 'down', 'up'])
  })

  it('ignores a difference smaller than a paisa of vega', () => {
    expect(cellTones([1, 2, 1.5, 1.5000000001, 1.2])).toEqual([
      'min',
      'max',
      'down',
      'down',
      'down',
    ])
  })

  it('has nothing to shade in an empty column', () => {
    expect(cellTones([])).toEqual([])
    expect(cellTones([null])).toEqual(['none'])
  })
})

describe('labels', () => {
  it('writes the difference as put minus call, to the paisa', () => {
    expect(putCallDifference([-16.63, -0.22, null], [-1.68, 0.2, 1])).toEqual([14.95, 0.42, null])
  })

  it('writes times as StockMojo does', () => {
    expect(tooltipTime(AT_1110)).toBe('21 Dec, 11:10 AM')
    expect(tooltipTime(AT_1110 + 4 * 3600 + 34 * 60)).toBe('21 Dec, 3:44 PM')
    expect(tooltipTime(Date.UTC(2026, 11, 21, 6, 30) / 1000)).toBe('21 Dec, 12:00 PM')
    expect(tableTime(AT_1110 + 4 * 3600 + 34 * 60)).toBe('15:44')
    expect(tableTime(Date.UTC(2026, 11, 21, 3, 45) / 1000)).toBe('09:15')
  })

  it('writes the last data time with seconds, and nothing for an unreadable one', () => {
    expect(dataTimeLabel('2026-12-21 15:44:59')).toBe('21 Dec, 3:44:59 PM')
    expect(dataTimeLabel('2026-12-21 15:44:00')).toBe('21 Dec, 3:44:59 PM')
    expect(dataTimeLabel('2026-12-21 09:15:00')).toBe('21 Dec, 9:15:59 AM')
    expect(dataTimeLabel('soon')).toBeNull()
    expect(dataTimeLabel(null)).toBeNull()
  })

  it('writes an expiry with its days left', () => {
    expect(expiryLabel('2026-12-29', 8)).toBe('29 Dec 2026 (8d)')
    expect(expiryLabel('2026-12-15', 0)).toBe('15 Dec 2026 (0d)')
  })

  it('converts expiries between the calendar, the broker and the vega endpoint', () => {
    expect(apiExpiry('2026-12-29')).toBe('29DEC26')
    expect(apiExpiry('2027-01-05')).toBe('05JAN27')
    expect(isoFromBrokerExpiry('29-DEC-2026')).toBe('2026-12-29')
    expect(isoFromBrokerExpiry('5-jan-2027')).toBe('2027-01-05')
    expect(isoFromBrokerExpiry('29DEC26')).toBeNull()
  })

  it('writes tooltip numbers loose and table numbers to two places', () => {
    expect(looseNumber(0.2)).toBe('0.2')
    expect(looseNumber(25569.8)).toBe('25,569.8')
    expect(looseNumber(143.144)).toBe('143.14')
    expect(looseNumber(null)).toBe('--')
    expect(tableNumber(0.2)).toBe('0.20')
    expect(tableNumber(-16.63)).toBe('-16.63')
    expect(tableNumber(null)).toBe('--')
    expect(tableNumber(-0)).toBe('-0.00')
    expect(tableNumber(-0.003)).toBe('-0.00')
    expect(tableNumber(0)).toBe('0.00')
    expect(tableNumber(123456.789)).toBe('1,23,456.79')
  })

  it('colours a table number by its sign, white on the high and low', () => {
    expect(tableNumberColor(0.5, 'up')).toBe('rgb(21, 128, 61)')
    expect(tableNumberColor(-0.5, 'down')).toBe('rgb(185, 28, 28)')
    expect(tableNumberColor(-0, 'down')).toBe('rgb(55, 65, 81)')
    expect(tableNumberColor(0, 'none')).toBe('rgb(55, 65, 81)')
    expect(tableNumberColor(null, 'none')).toBe('rgb(107, 114, 128)')
    expect(tableNumberColor(-3, 'min')).toBe('#ffffff')
    expect(tableNumberColor(3, 'max')).toBe('#ffffff')
  })
})
