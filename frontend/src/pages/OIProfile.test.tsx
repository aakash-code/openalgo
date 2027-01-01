import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { HostQuoteTick } from '@/lib/MarketDataManager'
import OIProfile from './OIProfile'

/**
 * What this pins: the figures on the page are the right session's. The page asks again as the
 * market opens; a contract that has not traded today keeps its close; a newer answer replaces an
 * older tick; a selected window covers the whole of its last candle; a failed expiry lookup is
 * said and can be tried again.
 */

interface PlotProps {
  data: { name?: string; x?: number[] }[]
  layout: { xaxis3?: unknown }
  onSelected: (event: unknown) => void
}

const mocks = vi.hoisted(() => ({
  plot: { current: null as unknown },
  tick: { current: null as unknown },
  toastError: vi.fn(),
  api: {
    getUnderlyings: vi.fn(),
    getExpiries: vi.fn(),
    getIntervals: vi.fn(),
    getProfileData: vi.fn(),
  },
}))

vi.mock('@/api/oi-profile', () => ({ oiProfileApi: mocks.api }))
vi.mock('@/lib/Plot2D', () => ({
  default: (props: unknown) => {
    mocks.plot.current = props
    return null
  },
}))
vi.mock('@/lib/MarketDataManager', () => ({
  subscribeQuotes: (_symbols: unknown, onTick: unknown) => {
    mocks.tick.current = onTick
    return () => {}
  },
}))
vi.mock('@/utils/toast', () => ({
  showToast: { error: mocks.toastError, warning: vi.fn(), success: vi.fn() },
}))
vi.mock('@/hooks/useSupportedExchanges', () => {
  const exchanges = [{ value: 'NFO', label: 'NFO' }]
  const value = {
    toolsFnoExchanges: exchanges,
    defaultToolsFnoExchange: 'NFO',
    defaultUnderlyings: { NFO: ['NIFTY'] },
    isCrypto: false,
  }
  return { useSupportedExchanges: () => value }
})

const MIDNIGHT = Date.UTC(2026, 11, 31, 18, 30) // 1-Jan-2027, 00:00 IST
const at = (hours: number, minutes: number) => MIDNIGHT + (hours * 60 + minutes) * 60_000
const CANDLE = { open: 1, high: 2, low: 1, close: 2, volume: 1 }

const answer = (more: object = {}, ceOi = 1000) => ({
  status: 'success',
  atm_strike: 100,
  spot_price: 100,
  interval: '5m',
  expiry_dates: ['05JAN27'],
  options_exchange: 'NFO',
  market_open: true,
  change_session: '2027-01-01',
  candles: [
    { ...CANDLE, timestamp: at(10, 20) / 1000 },
    { ...CANDLE, timestamp: at(10, 25) / 1000 },
  ],
  oi_chain: [
    {
      strike: 100,
      ce_oi: ceOi,
      pe_oi: 500,
      ce_oi_change: ceOi - 800,
      pe_oi_change: 50,
      ce_legs: [{ symbol: 'C1', oi: ceOi, base: 800 }],
      pe_legs: [{ symbol: 'P1', oi: 500, base: 450 }],
    },
  ],
  ...more,
})

const plot = () => mocks.plot.current as PlotProps
const callOi = () => plot().data.find((trace) => trace.name === 'CE OI')?.x?.[0]
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
const tick = (data: HostQuoteTick['data']) =>
  (mocks.tick.current as (tick: HostQuoteTick) => void)({
    symbol: 'C1',
    exchange: 'NFO',
    data: { oi_updated_at: Date.now(), ...data },
  })

async function open(now: number, first: object = answer()) {
  vi.setSystemTime(now)
  mocks.api.getProfileData.mockResolvedValue(first)
  render(<OIProfile />)
  await pass(50)
}

beforeEach(() => {
  vi.useFakeTimers()
  mocks.plot.current = null
  mocks.api.getUnderlyings.mockResolvedValue({ status: 'success', underlyings: ['NIFTY'] })
  mocks.api.getExpiries.mockResolvedValue({ status: 'success', expiries: ['05-JAN-27'] })
  mocks.api.getIntervals.mockResolvedValue({ status: 'success', data: { intervals: ['5m'] } })
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('OI Profile page', () => {
  it('asks again as the market opens, not a closed beat later', async () => {
    const closed = { market_open: false, opens_at: at(9, 15), change_session: '2026-12-31' }
    await open(at(9, 13), answer(closed))
    expect(JSON.stringify(plot().layout.xaxis3)).toContain('Change (31 Dec)')

    mocks.api.getProfileData.mockClear()
    await pass(119_000)
    expect(mocks.api.getProfileData).not.toHaveBeenCalled()
    mocks.api.getProfileData.mockResolvedValue(answer())
    await pass(2_000)
    expect(mocks.api.getProfileData).toHaveBeenCalledOnce()
    expect(JSON.stringify(plot().layout.xaxis3)).toContain('Change (Today)')
  })

  it('keeps the close of a contract that has not traded today', async () => {
    await open(at(11, 0))
    tick({ oi: 1195, last_trade_time: MIDNIGHT - 1 })
    await pass(2_500)
    expect(callOi()).toBe(1000)

    tick({ oi: 1195, last_trade_time: at(11, 0) })
    await pass(2_500)
    expect(callOi()).toBe(1195)
  })

  it('shows a newer answer over an older tick', async () => {
    await open(at(11, 0))
    await pass(60_000)
    tick({ oi: 1300, last_trade_time: at(11, 1) })
    await pass(2_500)
    expect(callOi()).toBe(1300)

    // The refresh at 11:03 knows more than the feed's last word at 11:01.
    mocks.api.getProfileData.mockResolvedValue(answer({}, 1250))
    await pass(118_000)
    expect(callOi()).toBe(1250)
  })

  it('selects whole candles, and one candle is enough', async () => {
    await open(at(11, 0))
    mocks.api.getProfileData.mockClear()
    await act(async () => plot().onSelected({ points: [{ curveNumber: 0, pointIndex: 1 }] }))
    await pass(50)
    expect(mocks.api.getProfileData).toHaveBeenCalledOnce()
    expect(mocks.api.getProfileData.mock.calls[0][0]).toMatchObject({
      window_start: at(10, 25) / 1000,
      window_end: at(10, 30) / 1000 - 1,
    })
    // The window has ended, so asking again cannot change it.
    await pass(600_000)
    expect(mocks.api.getProfileData).toHaveBeenCalledOnce()
  })

  it('asks again while a selected window is still running', async () => {
    await open(at(10, 28))
    await act(async () => plot().onSelected({ points: [{ curveNumber: 0, pointIndex: 1 }] }))
    await pass(50)
    mocks.api.getProfileData.mockClear()
    // Answered again at 10:31, after the 10:25 candle ended, and not after that.
    for (let beats = 0; beats < 3; beats += 1) await pass(180_000)
    expect(mocks.api.getProfileData).toHaveBeenCalledOnce()
  })

  it('says when the expiries could not be loaded, and Refresh tries again', async () => {
    mocks.api.getExpiries.mockRejectedValueOnce(new Error('Network Error'))
    await open(at(11, 0))
    expect(mocks.toastError).toHaveBeenCalledWith(
      'Could not load the expiries of NIFTY. Press Refresh to try again.'
    )
    expect(mocks.api.getProfileData).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    await pass(50)
    expect(mocks.api.getProfileData).toHaveBeenCalled()
  })

  it('names the expiries by the answer, which leaves out one no longer listed', async () => {
    mocks.api.getExpiries.mockResolvedValue({
      status: 'success',
      expiries: ['29-DEC-26', '05-JAN-27'],
    })
    await open(at(11, 0))
    expect(screen.getByText('NIFTY 05JAN27 - Futures with OI Profile')).toBeInTheDocument()
  })
})
