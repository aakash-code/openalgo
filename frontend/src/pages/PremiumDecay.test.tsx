/**
 * What this pins: Premium Decay asks StockMojo for the chosen underlying,
 * expiry, timeframe and strike range; a live refresh keeps the strikes the
 * page opened with, as StockMojo's page does; the change lines follow the
 * baseline chosen; and when StockMojo cannot answer, the reason is shown in
 * place of both charts.
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PremiumDecay from './PremiumDecay'

const harness = vi.hoisted(() => {
  const getData = vi.fn()
  const getSymbols = vi.fn()
  const getCalendar = vi.fn()
  const series: {
    title: string
    setData: ReturnType<typeof vi.fn>
    applyOptions: ReturnType<typeof vi.fn>
  }[] = []
  const fitContent = vi.fn()
  const createChart = vi.fn(() => ({
    addSeries: (_type: string, opts: { style?: { title?: string } }) => {
      const s = {
        title: opts.style?.title ?? '',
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
  premiumDecayApi: {
    getData: harness.getData,
    getSymbols: harness.getSymbols,
    getCalendar: harness.getCalendar,
  },
}))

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
  underlying: 'NIFTY',
  live: true,
  date: '2026-12-21',
  expiry: '2026-12-22',
  timeframe: 1,
  time: ['2026-12-21 09:15:00', '2026-12-21 09:16:00'],
  call: [874.9, 533.9],
  put: [554.9, 699.15],
  future: [25646.5, 25576.15],
  day_open: { '2026-12-21': [1539.35, 344.15] },
  first_close: { '2026-12-21': [874.9, 554.9] },
  data_time: '2026-12-21 15:45:00',
  atm: 25600,
  range: [25450, 25750],
  strike_list: [25450, 25500, 25550, 25600, 25650, 25700, 25750],
  strikes: [58564, 58565],
  instruments: [3, 4],
  spot: 25562.55,
}

function lastData(title: string) {
  const s = harness.series.filter((x) => x.title === title).at(-1)
  return s?.setData.mock.calls.at(-1)?.[0] as { value: number }[] | undefined
}

beforeEach(() => {
  harness.series.length = 0
  harness.getSymbols.mockResolvedValue({ status: 'success', data: ['NIFTY', 'BANKNIFTY', 'PNB'] })
  harness.getCalendar.mockResolvedValue({ status: 'success', data: CAL })
  harness.getData.mockResolvedValue({ status: 'success', data: DATA })
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('PremiumDecay', () => {
  it('asks for the nearest expiry at ATM plus or minus 3 and shows what StockMojo sent', async () => {
    render(<PremiumDecay />)
    await waitFor(() => expect(harness.getData).toHaveBeenCalled())
    expect(harness.getData.mock.calls[0][0]).toEqual({
      underlying: 'NIFTY',
      expiry: '2026-12-22',
      timeframe: 1,
      range: 3,
    })
    expect(await screen.findByText('25,450 - 25,750')).toBeInTheDocument()
    expect(screen.getByText('25,562.55')).toBeInTheDocument()
    expect(screen.getByTitle('Last updated: 21 Dec, 3:45:59 PM')).toBeInTheDocument()
    // CE change since the first minute's close: 533.9 - 874.9.
    await waitFor(() => expect(lastData('CE Change')?.at(-1)?.value).toBeCloseTo(-341))
    expect(lastData('PE Change')?.at(-1)?.value).toBeCloseTo(144.25)
    expect(lastData('CE')?.at(-1)?.value).toBeCloseTo(533.9)
  })

  it('says how many contracts had no price at the open', async () => {
    harness.getData.mockResolvedValue({
      status: 'success',
      data: { ...DATA, unpriced: ['NIFTYNXT5029DEC2672000CE'] },
    })
    render(<PremiumDecay />)
    expect(await screen.findByText(/^1 of 2 contracts had no price at the open/)).toHaveAttribute(
      'title',
      'NIFTYNXT5029DEC2672000CE'
    )
  })

  it('says which day is missing, and Historical opens on the day shown', async () => {
    harness.getData.mockResolvedValue({
      status: 'success',
      data: { ...DATA, date: '2026-12-18', missing_day: '2026-12-21' },
    })
    render(<PremiumDecay />)
    expect(await screen.findByText(/^Showing 18 Dec 2026\. .*21 Dec 2026/)).toBeInTheDocument()
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Historical' }))
    await waitFor(() =>
      expect(harness.getCalendar).toHaveBeenLastCalledWith({
        underlying: 'NIFTY',
        date: '2026-12-18',
      })
    )
  })

  it('switching to Day Open measures from the open without asking StockMojo again', async () => {
    render(<PremiumDecay />)
    await waitFor(() => expect(lastData('CE Change')?.at(-1)?.value).toBeCloseTo(-341))
    const asked = harness.getData.mock.calls.length
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Day Open' }))
    fireEvent.click(screen.getByRole('tab', { name: 'Day Open' }))
    // 533.9 - 1539.35 and 699.15 - 344.15.
    await waitFor(() => expect(lastData('CE Change')?.at(-1)?.value).toBeCloseTo(-1005.45))
    expect(lastData('PE Change')?.at(-1)?.value).toBeCloseTo(355)
    expect(harness.getData.mock.calls.length).toBe(asked)
    // Both charts were fitted once, for the session; the switch keeps the zoom.
    expect(harness.fitContent).toHaveBeenCalledTimes(2)
  })

  it('a live refresh keeps the strikes the page opened with', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    render(<PremiumDecay />)
    await waitFor(() => expect(harness.getData).toHaveBeenCalledTimes(1))
    await screen.findByText('25,450 - 25,750')
    harness.getData.mockResolvedValue({
      status: 'success',
      data: {
        ...DATA,
        time: [...DATA.time, '2026-12-21 09:17:00'],
        call: [...DATA.call, 520],
        put: [...DATA.put, 700],
        future: [...DATA.future, 25570],
      },
    })
    await act(async () => {
      vi.advanceTimersByTime(30_000)
    })
    await waitFor(() => expect(harness.getData).toHaveBeenCalledTimes(2))
    expect(harness.getData.mock.calls[1][0].keep).toEqual({
      strikes: [58564, 58565],
      instruments: [3, 4],
    })
    expect(harness.getData.mock.calls[0][0].keep).toBeUndefined()
    // A refresh with a new minute keeps the zoom of both charts.
    expect(harness.fitContent).toHaveBeenCalledTimes(2)
  })

  it('shows the reason in place of both charts when StockMojo cannot answer', async () => {
    harness.getData.mockRejectedValue({
      response: { status: 503, data: { message: 'StockMojo refused the saved login.' } },
    })
    render(<PremiumDecay />)
    const alerts = await screen.findAllByRole('alert')
    expect(alerts).toHaveLength(2)
    expect(alerts[0]).toHaveTextContent('StockMojo refused the saved login.')
  })
})
