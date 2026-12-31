/**
 * What this pins: the page opens on the StockMojo reading and asks the server
 * for it, even when an earlier visit left another reading in storage. A page
 * reopening on Vega level drew a graph a trader compared with StockMojo's own
 * page and read as wrong data. And stepping to the next underlying never asks
 * for it on the previous underlying's expiry, which once drew PNB on an
 * expiry it does not have.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import VegaAnalysis from './VegaAnalysis'

const harness = vi.hoisted(() => {
  const getData = vi.fn()
  const getStockMojoCalendar = vi.fn()
  const createChart = vi.fn(() => {
    const series = () => ({
      setData: vi.fn(),
      applyOptions: vi.fn(),
      priceScale: () => ({ applyOptions: vi.fn(), setOptions: vi.fn() }),
    })
    return {
      addSeries: series,
      applyOptions: vi.fn(),
      setTheme: vi.fn(),
      fitContent: vi.fn(),
      timeScale: () => ({ fitContent: vi.fn(), applyOptions: vi.fn() }),
      priceScale: () => ({ applyOptions: vi.fn(), setOptions: vi.fn() }),
      subscribeCrosshairMove: () => () => {},
      on: () => () => {},
      destroy: vi.fn(),
      remove: vi.fn(),
    }
  })
  return { getData, getStockMojoCalendar, createChart }
})

vi.mock('openalgo-charts', () => ({
  createChart: harness.createChart,
  withAlpha: (color: string) => color,
  lightTheme: { name: 'light' },
  darkTheme: { name: 'dark' },
}))

vi.mock('@/api/iv-chart', () => ({
  ivChartApi: {
    getUnderlyings: async () => ({ status: 'success', underlyings: ['PNB', 'SBIN'] }),
    getExpiries: async (_exchange: string, underlying: string) => ({
      status: 'success',
      expiries: underlying === 'SBIN' ? ['26-JAN-27'] : ['29-DEC-26'],
    }),
  },
}))

vi.mock('@/api/vega-analysis', () => ({
  vegaAnalysisApi: {
    getData: harness.getData,
    getStockMojoCalendar: harness.getStockMojoCalendar,
  },
}))

// One object for every render, as the real hook's memoised values are.
const exchanges = vi.hoisted(() => ({
  toolsFnoExchanges: [{ value: 'NFO', label: 'NFO' }],
  defaultToolsFnoExchange: 'NFO',
  defaultUnderlyings: { NFO: ['PNB', 'SBIN'] },
}))

vi.mock('@/hooks/useSupportedExchanges', () => ({
  useSupportedExchanges: () => exchanges,
}))

beforeEach(() => {
  harness.getData.mockReset()
  harness.getData.mockResolvedValue({ status: 'error', message: 'not under test' })
  harness.getStockMojoCalendar.mockReset()
  harness.getStockMojoCalendar.mockResolvedValue({
    status: 'success',
    data: {
      underlying: 'PNB',
      expiries: ['2026-12-29'],
      days_to_expiry: [8],
      prev_day: null,
      next_day: null,
      first_day: null,
      last_day: null,
      latest_day: '2026-12-21',
    },
  })
})

afterEach(() => {
  localStorage.clear()
})

describe('VegaAnalysis reading', () => {
  it('opens on StockMojo even when Vega level was the reading last used', async () => {
    localStorage.setItem('oa-vega-analysis-reading', 'level')
    render(<VegaAnalysis />)
    expect(screen.getByRole('tab', { name: 'StockMojo' })).toHaveAttribute('data-state', 'active')
    expect(screen.getByRole('tab', { name: 'Vega level' })).toHaveAttribute(
      'data-state',
      'inactive'
    )
    await waitFor(() => expect(harness.getData).toHaveBeenCalled())
    expect(harness.getData.mock.calls[0][0]).toMatchObject({
      underlying: 'PNB',
      method: 'stockmojo',
    })
  })

  it("steps to the next underlying without its predecessor's expiry", async () => {
    render(<VegaAnalysis />)
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Vega impact' }))
    await waitFor(() =>
      expect(harness.getData).toHaveBeenCalledWith(
        expect.objectContaining({ underlying: 'PNB', expiry_date: '29DEC26', method: 'impact' })
      )
    )
    fireEvent.click(screen.getByRole('button', { name: 'Next underlying' }))
    await waitFor(() =>
      expect(harness.getData).toHaveBeenCalledWith(
        expect.objectContaining({ underlying: 'SBIN', expiry_date: '26JAN27' })
      )
    )
    const sbin = harness.getData.mock.calls.filter((c) => c[0].underlying === 'SBIN')
    expect(sbin.map((c) => c[0].expiry_date)).toEqual(['26JAN27'])
  })
})
