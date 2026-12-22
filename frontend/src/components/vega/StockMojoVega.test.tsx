/**
 * What this pins: the StockMojo reading works the way StockMojo's own Vega
 * Analysis page does. It asks for StockMojo's expiry list and lines, shows the
 * reason in place of the chart when StockMojo cannot answer (never another
 * calculation), opens Historical on the latest trading day and steps over
 * holidays, toggles lines from the legend, shades the table, and names the
 * price line as StockMojo does.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import StockMojoVega from './StockMojoVega'

const harness = vi.hoisted(() => {
  const getData = vi.fn()
  const getStockMojoCalendar = vi.fn()
  const getExpiries = vi.fn()
  const series: {
    title: string
    setData: ReturnType<typeof vi.fn>
    applyOptions: ReturnType<typeof vi.fn>
  }[] = []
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
    fitContent: vi.fn(),
    on: () => () => {},
    destroy: vi.fn(),
  }))
  return { getData, getStockMojoCalendar, getExpiries, createChart, series }
})

vi.mock('openalgo-charts', () => ({
  createChart: harness.createChart,
  withAlpha: (color: string) => color,
  lightTheme: { name: 'light' },
  darkTheme: { name: 'dark' },
}))

vi.mock('@/api/iv-chart', () => ({
  ivChartApi: { getExpiries: harness.getExpiries },
}))

vi.mock('@/api/vega-analysis', () => ({
  vegaAnalysisApi: {
    getData: harness.getData,
    getStockMojoCalendar: harness.getStockMojoCalendar,
  },
}))

const LIVE_CAL = {
  underlying: 'PNB',
  expiries: ['2026-12-29', '2027-01-25'],
  days_to_expiry: [8, 35],
  prev_day: '2026-12-18',
  next_day: null,
  first_day: '2023-01-02',
  last_day: '2026-12-21',
  latest_day: '2026-12-21',
}

// 09:15, 09:16 and 09:17 IST on 21 Dec 2026.
const T0 = Date.UTC(2026, 11, 21, 3, 45) / 1000
const DATA = {
  underlying: 'PNB',
  date: '2026-12-21',
  expiry: '29DEC26',
  interval: '1m',
  atm: 120,
  strike_mode: 'auto',
  window: 15,
  strikes: [],
  future_symbol: null,
  priced_on: 'future',
  rate: 0,
  time: [T0, T0 + 60, T0 + 120],
  spot: [null, null, null],
  future: [120.1, 120.4, 120.2],
  synthetic_future: [120.1, 120.4, 120.2],
  ce_impact: [0, 0.3, 0.1],
  pe_impact: [0, -0.2, 0.4],
  ce_level: [null, null, null],
  pe_level: [null, null, null],
  avg_ce_vega: 1.03,
  avg_pe_vega: 0.69,
  strike_table: [],
  missing_legs: [],
  method: 'stockmojo',
  source: 'stockmojo',
  price_label: 'Synth Future',
  data_time: '2026-12-21 09:17:59',
}

function refusal(message: string) {
  return Object.assign(new Error('refused'), { response: { status: 503, data: { message } } })
}

beforeEach(() => {
  harness.series.length = 0
  harness.getData.mockReset()
  harness.getData.mockResolvedValue({ status: 'success', data: DATA })
  harness.getStockMojoCalendar.mockReset()
  harness.getStockMojoCalendar.mockImplementation(async ({ date }: { date?: string }) => ({
    status: 'success',
    data: date
      ? {
          ...LIVE_CAL,
          expiries: ['2026-12-15', '2026-12-22'],
          days_to_expiry: [0, 7],
          prev_day: '2026-12-11',
          next_day: '2026-12-16',
        }
      : LIVE_CAL,
  }))
  harness.getExpiries.mockReset()
})

afterEach(() => {
  localStorage.clear()
})

describe('StockMojoVega', () => {
  it("asks for StockMojo's lines on its nearest expiry, labelled with days left", async () => {
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    await waitFor(() => expect(harness.getData).toHaveBeenCalled())
    expect(harness.getStockMojoCalendar).toHaveBeenCalledWith({ underlying: 'PNB' })
    const ask = harness.getData.mock.calls[0][0]
    expect(ask).toMatchObject({
      underlying: 'PNB',
      exchange: 'NFO',
      expiry_date: '29DEC26',
      interval: '1m',
      strike_mode: 'auto',
      method: 'stockmojo',
    })
    expect(ask).not.toHaveProperty('date')
    expect(screen.getByRole('combobox', { name: 'Expiry' })).toHaveTextContent('29 Dec 2026 (8d)')
    expect(await screen.findByText('21 Dec, 9:17:59 AM')).toBeInTheDocument()
  })

  it('shows why StockMojo could not answer instead of any graph', async () => {
    harness.getData.mockRejectedValue(refusal('StockMojo did not answer in time.'))
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    expect(await screen.findByRole('alert')).toHaveTextContent('StockMojo did not answer in time.')
    const call = harness.series.find((s) => s.title === 'Call Vega')
    expect(call?.setData).toHaveBeenLastCalledWith([])
  })

  it('draws the lines when StockMojo answers, with no reason shown', async () => {
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    const call = harness.series.find((s) => s.title === 'Call Vega')
    await waitFor(() =>
      expect(call?.setData).toHaveBeenCalledWith([
        { time: T0, value: 0 },
        { time: T0 + 60, value: 0.3 },
        { time: T0 + 120, value: 0.1 },
      ])
    )
    const diff = harness.series.find((s) => s.title === 'Put-Call Difference')
    expect(diff?.setData).toHaveBeenLastCalledWith([
      { time: T0, value: 0 },
      { time: T0 + 60, value: -0.5 },
      { time: T0 + 120, value: 0.3 },
    ])
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('names the price line as StockMojo does', async () => {
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    expect(await screen.findByRole('button', { name: 'Synth Future' })).toBeInTheDocument()
    const future = harness.series.find((s) => s.title === 'Future')
    await waitFor(() =>
      expect(future?.applyOptions).toHaveBeenCalledWith({ title: 'Synth Future' })
    )
  })

  it('says which day is missing, and Historical opens on the day shown', async () => {
    harness.getData.mockResolvedValue({
      status: 'success',
      data: { ...DATA, date: '2026-12-18', missing_day: '2026-12-21' },
    })
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    expect(await screen.findByText(/^Showing 18 Dec 2026\. .*21 Dec 2026/)).toBeInTheDocument()
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Historical' }))
    await waitFor(() => expect(screen.getByLabelText('Session date')).toHaveValue('2026-12-18'))
  })

  it('opens Historical on the latest trading day and steps to the one before', async () => {
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    await waitFor(() => expect(harness.getData).toHaveBeenCalled())
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Historical' }))
    await waitFor(() =>
      expect(harness.getData).toHaveBeenLastCalledWith(
        expect.objectContaining({ date: '2026-12-21', expiry_date: '15DEC26' })
      )
    )
    expect(screen.getByLabelText('Session date')).toHaveValue('2026-12-21')
    // StockMojo prints the data time in Live only.
    expect(screen.queryByText('21 Dec, 9:17:59 AM')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Previous trading day' }))
    await waitFor(() => expect(screen.getByLabelText('Session date')).toHaveValue('2026-12-11'))
    await waitFor(() =>
      expect(harness.getStockMojoCalendar).toHaveBeenLastCalledWith({
        underlying: 'PNB',
        date: '2026-12-11',
      })
    )
  })

  it("never pairs a new underlying with the last one's expiry", async () => {
    harness.getStockMojoCalendar.mockImplementation(
      async ({ underlying }: { underlying: string }) => ({
        status: 'success',
        data:
          underlying === 'NIFTY'
            ? { ...LIVE_CAL, underlying, expiries: ['2026-12-22'], days_to_expiry: [1] }
            : LIVE_CAL,
      })
    )
    const view = render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    await waitFor(() => expect(harness.getData).toHaveBeenCalled())
    view.rerender(<StockMojoVega exchange="NFO" underlying="NIFTY" />)
    await waitFor(() =>
      expect(harness.getData).toHaveBeenLastCalledWith(
        expect.objectContaining({ underlying: 'NIFTY', expiry_date: '22DEC26' })
      )
    )
    const nifty = harness.getData.mock.calls.filter((c) => c[0].underlying === 'NIFTY')
    expect(nifty.map((c) => c[0].expiry_date)).toEqual(['22DEC26'])
  })

  it('hides and shows a line from its legend entry', async () => {
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    const entry = await screen.findByRole('button', { name: 'Put-Call Difference' })
    expect(entry).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(entry)
    expect(entry).toHaveAttribute('aria-pressed', 'false')
    const diff = harness.series.find((s) => s.title === 'Put-Call Difference')
    expect(diff?.applyOptions).toHaveBeenLastCalledWith({ visible: false })
  })

  it('lists the minutes newest first, shaded as StockMojo shades them', async () => {
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Chart + Table' }))
    const table = await screen.findByRole('table')
    // The table sits under the chart, in the chart's column, so the chart keeps its width.
    expect(screen.getByRole('region', { name: 'StockMojo vega chart' })).toContainElement(table)
    await waitFor(() => expect(within(table).getAllByRole('row')).toHaveLength(4))
    const rows = within(table).getAllByRole('row').slice(1)
    expect(rows.map((r) => within(r).getAllByRole('cell')[0].textContent)).toEqual([
      '09:17',
      '09:16',
      '09:15',
    ])
    const [, call, put] = within(rows[1]).getAllByRole('cell')
    // 09:16: the call's 0.30 is the column's high, the put's -0.20 its low.
    expect(call).toHaveTextContent('0.30')
    expect(call).toHaveStyle({ background: 'rgb(22, 163, 74)' })
    expect(put).toHaveStyle({ background: 'rgb(220, 38, 38)', color: '#ffffff' })
    // 09:17: the call fell to 0.10, which is neither high nor low; text by sign.
    expect(within(rows[0]).getAllByRole('cell')[1]).toHaveStyle({
      background: 'rgb(254, 226, 226)',
      color: 'rgb(21, 128, 61)',
    })
    fireEvent.click(within(table).getByRole('button', { name: /Time/ }))
    expect(within(within(table).getAllByRole('row')[1]).getAllByRole('cell')[0]).toHaveTextContent(
      '09:15'
    )
  })

  it('keeps the strike hint in step with Auto and Fixed', async () => {
    render(<StockMojoVega exchange="NFO" underlying="PNB" />)
    expect(screen.getByText('Strikes re-centre on the latest-minute ATM')).toBeInTheDocument()
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Fixed' }))
    expect(screen.getByText("Strikes locked to the day's first-minute ATM")).toBeInTheDocument()
    await waitFor(() =>
      expect(harness.getData).toHaveBeenLastCalledWith(
        expect.objectContaining({ strike_mode: 'fixed' })
      )
    )
  })

  it("uses the broker's expiries for a name StockMojo does not list", async () => {
    harness.getStockMojoCalendar.mockRejectedValue(
      refusal('StockMojo has no vega data for CRUDEOIL.')
    )
    harness.getExpiries.mockResolvedValue({ status: 'success', expiries: ['19-JAN-2027'] })
    render(<StockMojoVega exchange="MCX" underlying="CRUDEOIL" />)
    await waitFor(() =>
      expect(harness.getData).toHaveBeenCalledWith(
        expect.objectContaining({ underlying: 'CRUDEOIL', exchange: 'MCX', expiry_date: '19JAN27' })
      )
    )
  })

  it('says why when neither list can be read', async () => {
    harness.getStockMojoCalendar.mockRejectedValue(
      refusal('StockMojo has no vega data for TATAMOTORS.')
    )
    harness.getExpiries.mockResolvedValue({ status: 'error', expiries: [] })
    render(<StockMojoVega exchange="NFO" underlying="TATAMOTORS" />)
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'StockMojo has no vega data for TATAMOTORS.'
    )
    expect(harness.getData).not.toHaveBeenCalled()
  })
})
