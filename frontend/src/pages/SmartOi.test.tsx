/**
 * What this pins: Smart OI asks for the nearest expiry with every strike
 * counted, on 3-minute candles; Fixed starts five strikes either side of ATM,
 * as StockMojo's page does; when the answer comes from OpenAlgo's own record
 * the page says so and why; and when nothing can answer, the reason is shown
 * in place of the charts.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SmartOi from './SmartOi'

const harness = vi.hoisted(() => {
  const getData = vi.fn()
  const getSymbols = vi.fn()
  const getCalendar = vi.fn()
  const series: {
    type: string
    setData: ReturnType<typeof vi.fn>
    applyOptions: ReturnType<typeof vi.fn>
  }[] = []
  const fitContent = vi.fn()
  const createChart = vi.fn(() => ({
    addSeries: (type: string) => {
      const s = {
        type,
        setData: vi.fn(),
        applyOptions: vi.fn(),
        priceScale: () => ({ setOptions: vi.fn() }),
      }
      series.push(s)
      return s
    },
    setTheme: vi.fn(),
    fitContent,
    on: () => () => {},
    destroy: vi.fn(),
  }))
  return { getData, getSymbols, getCalendar, createChart, series, fitContent }
})

vi.mock('openalgo-charts', () => ({
  createChart: harness.createChart,
  withAlpha: (color: string) => color,
  lightTheme: { name: 'light' },
  darkTheme: { name: 'dark' },
}))

vi.mock('@/api/premium-decay', () => ({
  premiumDecayApi: { getSymbols: harness.getSymbols, getCalendar: harness.getCalendar },
}))

vi.mock('@/api/smart-oi', () => ({ smartOiApi: { getData: harness.getData } }))

const CAL = {
  underlying: 'NIFTY',
  expiries: ['2026-12-22', '2026-12-29'],
  days_to_expiry: [1, 8],
  prev_day: '2026-12-18',
  next_day: null,
  first_day: '2023-01-02',
  last_day: '2026-12-21',
  latest_day: '2026-12-21',
}

const DATA = {
  source: 'stockmojo',
  underlying: 'NIFTY',
  live: true,
  date: '2026-12-21',
  expiry: '2026-12-22',
  time: ['2026-12-18 15:45:00', '2026-12-21 09:15:00', '2026-12-21 09:16:00'],
  co: [100, 110, 130],
  po: [200, 230, 220],
  cv: [0, 5, 7],
  pv: [0, 6, 2],
  atm: 25600,
  range: [22850, 28700],
  strike_list: [25500, 25550, 25600, 25650, 25700],
  data_time: '2026-12-21 15:45:00',
  limited: false,
  spot: {
    time: ['2026-12-21 09:15:00', '2026-12-21 09:16:00'],
    open: [25600, 25610],
    high: [25620, 25615],
    low: [25590, 25600],
    close: [25610, 25605],
  },
}

function smartCandles() {
  // The second candlestick series is Smart OI's; the first is the price.
  const s = harness.series.filter((x) => x.type === 'candlestick')[1]
  return s?.setData.mock.calls.at(-1)?.[0] as { close: number }[] | undefined
}

beforeEach(() => {
  harness.series.length = 0
  harness.getSymbols.mockResolvedValue({ status: 'success', data: ['NIFTY', 'PNB'] })
  harness.getCalendar.mockResolvedValue({ status: 'success', data: CAL })
  harness.getData.mockResolvedValue({ status: 'success', data: DATA })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('SmartOi', () => {
  it('asks for the nearest expiry with every strike and draws its candles', async () => {
    render(<SmartOi />)
    await waitFor(() => expect(harness.getData).toHaveBeenCalled())
    expect(harness.getData.mock.calls[0][0]).toEqual({
      underlying: 'NIFTY',
      expiry: '2026-12-22',
      range: 0,
    })
    expect(await screen.findByText('(22850 - 28700)')).toBeInTheDocument()
    expect(screen.getByTitle('Last updated: 21 Dec, 3:45:59 PM')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: '3m' })).toHaveAttribute('aria-selected', 'true')
    // One 3-minute candle from the close: puts 200 to 220, calls 100 to 130.
    await waitFor(() => expect(smartCandles()?.map((c) => c.close)).toEqual([-10]))
    expect(screen.queryByText(/not StockMojo/)).not.toBeInTheDocument()
  })

  it('Fixed starts at ATM with five strikes either side', async () => {
    render(<SmartOi />)
    await screen.findByText('(22850 - 28700)')
    const fixed = screen.getByRole('tab', { name: 'Fixed' })
    fireEvent.mouseDown(fixed)
    fireEvent.click(fixed)
    await waitFor(() =>
      expect(harness.getData.mock.calls.at(-1)?.[0]).toEqual({
        underlying: 'NIFTY',
        expiry: '2026-12-22',
        range: 5,
        centre_strike: 25600,
      })
    )
  })

  it('a new mode goes back to Auto ATM, as StockMojo does', async () => {
    render(<SmartOi />)
    await screen.findByText('(22850 - 28700)')
    const fixed = screen.getByRole('tab', { name: 'Fixed' })
    fireEvent.mouseDown(fixed)
    fireEvent.click(fixed)
    await waitFor(() => expect(harness.getData.mock.calls.at(-1)?.[0].centre_strike).toBe(25600))
    const past = screen.getByRole('tab', { name: 'Historical' })
    fireEvent.mouseDown(past)
    fireEvent.click(past)
    await waitFor(() => expect(harness.getData.mock.calls.at(-1)?.[0].date).toBe('2026-12-21'))
    expect(harness.getData.mock.calls.at(-1)?.[0]).toEqual({
      underlying: 'NIFTY',
      expiry: '2026-12-22',
      date: '2026-12-21',
      range: 5,
    })
    expect(screen.getByRole('tab', { name: 'Auto ATM' })).toHaveAttribute('aria-selected', 'true')
  })

  it('replay draws the session up to the chosen minute and fits it', async () => {
    render(<SmartOi />)
    await waitFor(() => expect(smartCandles()?.map((c) => c.close)).toEqual([-10]))
    fireEvent.click(screen.getByRole('switch', { name: 'Replay' }))
    const fits = harness.fitContent.mock.calls.length
    fireEvent.change(screen.getByRole('slider', { name: 'Replay minute' }), {
      target: { value: '1' },
    })
    // Up to 09:15: puts 200 to 230, calls 100 to 110.
    await waitFor(() => expect(smartCandles()?.map((c) => c.close)).toEqual([20]))
    expect(harness.fitContent.mock.calls.length).toBeGreaterThan(fits)
  })

  it("says when the answer is OpenAlgo's own record, and why", async () => {
    harness.getData.mockResolvedValue({
      status: 'success',
      data: {
        ...DATA,
        source: 'openalgo',
        anchor: 'open',
        fallback_reason: 'StockMojo refused the saved login.',
      },
    })
    render(<SmartOi />)
    const note = await screen.findByText(/not StockMojo/)
    expect(note.parentElement).toHaveTextContent('StockMojo refused the saved login.')
    expect(note.parentElement).toHaveTextContent("measured from today's open")
  })

  it("shows OpenAlgo's own record without a notice when there is nothing to know", async () => {
    harness.getData.mockResolvedValue({
      status: 'success',
      data: { ...DATA, source: 'openalgo', anchor: 'official close', sparse: true, missed: 0 },
    })
    render(<SmartOi />)
    await waitFor(() => expect(smartCandles()?.length).toBeGreaterThan(0))
    expect(screen.queryByText(/not StockMojo/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Stocks are read/)).not.toBeInTheDocument()
  })

  it('says why some 1 minute candles of a stock are empty, and how many readings were missed', async () => {
    harness.getData.mockResolvedValue({
      status: 'success',
      data: { ...DATA, source: 'openalgo', anchor: 'official close', sparse: true, missed: 2 },
    })
    render(<SmartOi />)
    expect(await screen.findByText(/2 readings of the day were missed/)).toBeInTheDocument()
    expect(screen.queryByText(/Stocks are read/)).not.toBeInTheDocument()
    const minute = screen.getByRole('tab', { name: '1m' })
    fireEvent.mouseDown(minute)
    fireEvent.click(minute)
    expect(await screen.findByText(/Stocks are read at the close/)).toBeInTheDocument()
    for (const [name, told] of [
      ['5m', true],
      ['15m', false],
    ] as const) {
      const tab = screen.getByRole('tab', { name })
      fireEvent.mouseDown(tab)
      fireEvent.click(tab)
      await waitFor(() => expect(screen.queryAllByText(/Stocks are read/).length > 0).toBe(told))
    }
  })

  it('asks the record for its own expiry when StockMojo sends no expiry list', async () => {
    harness.getCalendar.mockRejectedValue({
      response: { status: 503, data: { message: 'StockMojo is not connected.' } },
    })
    render(<SmartOi />)
    await waitFor(() => expect(harness.getData).toHaveBeenCalled())
    expect(harness.getData.mock.calls[0][0]).toEqual({ underlying: 'NIFTY', range: 0 })
  })

  it('shows the reason in place of the charts when nothing can answer', async () => {
    harness.getData.mockRejectedValue({
      response: {
        status: 503,
        data: { message: 'StockMojo refused the saved login. Nothing recorded for NIFTY yet.' },
      },
    })
    render(<SmartOi />)
    const alerts = await screen.findAllByRole('alert')
    expect(alerts).toHaveLength(3)
    expect(alerts[0]).toHaveTextContent('Nothing recorded for NIFTY yet.')
  })
})
