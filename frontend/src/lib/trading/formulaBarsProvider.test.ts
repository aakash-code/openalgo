import type { Bar, BarsRequest, DataFeed, IndicatorBarsProviderAccess } from 'openalgo-charts'
import { describe, expect, it, vi } from 'vitest'
import { withFormulaBars } from './formulaBarsProvider'

const SPREAD = 'NFO:NIFTY22DEC2625850PE-NFO:NIFTY22DEC2625600PE'
const bar = (time: number, close: number): Bar => ({
  time,
  open: close,
  high: close,
  low: close,
  close,
})

function setup(chartFormula = SPREAD) {
  const formulaRequests: BarsRequest[] = []
  const formulaFeed: DataFeed = {
    getBars: async (req) => {
      formulaRequests.push(req)
      return [bar(300, 105), bar(600, 104)]
    },
  }
  const inner: IndicatorBarsProviderAccess = {
    supportsWarmup: true,
    requestBars: vi.fn(async () => [bar(300, 1)]),
    requestSnapshot: vi.fn(async () => ({
      bars: [bar(300, 1)],
      availableAt: [600],
      confirmed: [true],
    })),
  }
  const provider = withFormulaBars(
    inner,
    formulaFeed,
    () => 700,
    (s) => s === chartFormula
  )
  return { provider, inner, formulaRequests }
}

describe('withFormulaBars', () => {
  it("reads the chart's formula at another interval through the formula feed", async () => {
    const { provider, inner, formulaRequests } = setup()
    const bars = await provider.requestBars({
      symbol: SPREAD,
      exchange: '',
      interval: '5m',
      from: 0,
      to: 900,
    })
    expect(bars.map((b) => b.close)).toEqual([105, 104])
    expect(formulaRequests).toEqual([
      { symbol: SPREAD, exchange: '', interval: '5m', from: 0, to: 900 },
    ])
    expect(inner.requestBars).not.toHaveBeenCalled()
  })

  it('leaves an instrument, a named exchange and another formula to the provider', async () => {
    const { provider, inner, formulaRequests } = setup()
    await provider.requestBars({
      symbol: 'NIFTY',
      exchange: 'NSE_INDEX',
      interval: '5m',
      from: 0,
      to: 9,
    })
    // A stock with a hyphen parses as a subtraction, but it is not this chart's formula.
    await provider.requestBars({ symbol: 'BAJAJ-AUTO', interval: '5m', from: 0, to: 9 })
    await provider.requestBars({ symbol: SPREAD, exchange: 'NFO', interval: '5m', from: 0, to: 9 })
    expect(inner.requestBars).toHaveBeenCalledTimes(3)
    expect(formulaRequests).toHaveLength(0)
  })

  it('answers a snapshot of the formula with closing times and confirmation', async () => {
    const { provider, inner, formulaRequests } = setup()
    const snap = await provider.requestSnapshot!({
      symbol: SPREAD,
      exchange: '',
      interval: '5m',
      from: 86_400 * 10,
      to: 86_400 * 11,
      warmupBars: 0,
    })
    // 300 + 5m closes at 600, known by now (700); 600 + 5m closes at 900, still forming.
    expect(snap).toEqual({
      bars: [bar(300, 105), bar(600, 104)],
      availableAt: [600, 900],
      confirmed: [true, false],
    })
    expect(inner.requestSnapshot).not.toHaveBeenCalled()
    expect(formulaRequests[0].from).toBe(86_400 * 10 - 4 * 86_400)
  })

  it('reaches back far enough for the warmup bars a snapshot asks for', async () => {
    const { provider, formulaRequests } = setup()
    await provider.requestSnapshot!({
      symbol: SPREAD,
      exchange: '',
      interval: '5m',
      from: 86_400 * 30,
      to: 86_400 * 31,
      warmupBars: 300,
    })
    // 300 five-minute bars are 4 sessions: 4 x 1.6 + 4 days of nights and weekends.
    expect(formulaRequests[0].from).toBe(86_400 * 30 - (4 * 1.6 + 4) * 86_400)
  })

  it('refuses to replay a formula as it was known at an earlier time', async () => {
    const { provider } = setup()
    await expect(
      provider.requestSnapshot!({
        symbol: SPREAD,
        exchange: '',
        interval: '5m',
        from: 0,
        to: 9,
        asOf: 5,
      })
    ).rejects.toThrow('as it was known then')
  })

  it("keeps the provider's own snapshot support and warmup flag", async () => {
    const { provider, inner } = setup()
    expect(provider.supportsWarmup).toBe(true)
    await provider.requestSnapshot!({
      symbol: 'NIFTY',
      exchange: 'NSE_INDEX',
      interval: '5m',
      from: 0,
      to: 9,
    })
    expect(inner.requestSnapshot).toHaveBeenCalledTimes(1)
  })

  it('offers no snapshots when the provider is a plain function', () => {
    const provider = withFormulaBars(
      async () => [],
      { getBars: async () => [] },
      () => 0,
      () => true
    )
    expect(provider.requestSnapshot).toBeUndefined()
  })
})
