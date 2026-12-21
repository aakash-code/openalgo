/**
 * What this pins: the page opens on the StockMojo reading and asks the server
 * for it, even when an earlier visit left another reading in storage. A page
 * reopening on Vega level drew a graph a trader compared with StockMojo's own
 * page and read as wrong data.
 */

import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import VegaAnalysis from './VegaAnalysis'

const harness = vi.hoisted(() => {
  const getData = vi.fn()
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
      destroy: vi.fn(),
      remove: vi.fn(),
    }
  })
  return { getData, createChart }
})

vi.mock('openalgo-charts', () => ({
  createChart: harness.createChart,
  withAlpha: (color: string) => color,
  lightTheme: { name: 'light' },
  darkTheme: { name: 'dark' },
}))

vi.mock('@/api/iv-chart', () => ({
  ivChartApi: {
    getUnderlyings: async () => ({ status: 'success', underlyings: ['PNB'] }),
    getExpiries: async () => ({ status: 'success', expiries: ['29-DEC-26'] }),
  },
}))

vi.mock('@/api/vega-analysis', () => ({
  vegaAnalysisApi: { getData: harness.getData },
}))

// One object for every render, as the real hook's memoised values are.
const exchanges = vi.hoisted(() => ({
  toolsFnoExchanges: [{ value: 'NFO', label: 'NFO' }],
  defaultToolsFnoExchange: 'NFO',
  defaultUnderlyings: { NFO: ['PNB'] },
}))

vi.mock('@/hooks/useSupportedExchanges', () => ({
  useSupportedExchanges: () => exchanges,
}))

beforeEach(() => {
  harness.getData.mockReset()
  harness.getData.mockResolvedValue({ status: 'error', message: 'not under test' })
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
})
