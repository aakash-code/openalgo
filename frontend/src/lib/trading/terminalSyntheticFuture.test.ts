import { type Bar, OpenAlgoWsFeed } from 'openalgo-charts'
import type { WorkspacePane } from 'openalgo-charts/workspace'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SymbolView } from './terminal'
import { TradingTerminal } from './terminal'

/** The real chart against a pretend server: only the network and the canvas are replaced. */

const NOW = Date.parse('2026-12-17T11:00:00+05:30') / 1000
const SYNTHETIC = { symbol: 'NIFTY SYNTHETIC', exchange: 'NFO' }
const FORMULA = 'NFO:NIFTY22DEC2625300CE-NFO:NIFTY22DEC2625300PE+25300'

const contracts = (expiry: string, strike: number) => ({
  exchange: 'NFO',
  expiry,
  strike,
  call: `NIFTY${expiry}${strike}CE`,
  put: `NIFTY${expiry}${strike}PE`,
})

const server = {
  asked: [] as URL[],
  legs: [] as string[],
  quoted: [] as string[],
  contracts: contracts('22DEC26', 25300),
  failure: null as string | null,
}

/** Five-minute candles up to the one forming now. */
function candles(close: number) {
  const last = Math.floor(NOW / 300) * 300
  return Array.from({ length: 20 }, (_, i) => ({
    timestamp: last - (19 - i) * 300,
    open: close,
    high: close + 2,
    low: close - 2,
    close,
    volume: 10,
  }))
}

async function answer(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const url = new URL(String(input), 'http://test.invalid')
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
  if (url.pathname === '/charts/api/synthetic') {
    server.asked.push(url)
    if (server.failure) return json({ status: 'error', message: server.failure }, 503)
    return json({ status: 'success', data: candles(25320), contracts: server.contracts })
  }
  const body = init?.body ? JSON.parse(String(init.body)) : {}
  if (url.pathname === '/api/v1/intervals')
    return json({ status: 'success', data: { minutes: ['1m', '5m'], days: ['D'] } })
  if (url.pathname === '/api/v1/search')
    return json({
      status: 'success',
      data: body.query === 'BHEL' ? [{ symbol: 'BHEL', exchange: 'NSE' }] : [],
    })
  if (url.pathname === '/api/v1/symbol')
    return json({ status: 'success', data: { symbol: body.symbol, exchange: body.exchange } })
  if (url.pathname === '/api/v1/quotes') {
    server.quoted.push(body.symbol)
    return json({ status: 'success', data: { ltp: body.symbol.endsWith('CE') ? 160 : 100 } })
  }
  if (url.pathname === '/api/v1/history') {
    server.legs.push(body.symbol)
    return json({ status: 'success', data: candles(body.symbol.endsWith('CE') ? 130 : 110) })
  }
  return json({ status: 'error', message: 'Not available in this test' }, 404)
}

type Inner = {
  chart: object | null
  rawBars: Bar[]
  data: { refresh(): Promise<unknown> }
  ws: OpenAlgoWsFeed
  startLtpFallback(): void
  loadReplaySubBars(): Promise<Bar[] | null>
}
const terminals: TradingTerminal[] = []

async function open(initialWorkspacePane?: WorkspacePane) {
  const shown: SymbolView[] = []
  const states: unknown[] = []
  const terminal = new TradingTerminal({
    apiKey: 'test',
    wsUrl: 'ws://test.invalid',
    container: document.createElement('div'),
    legendEl: document.createElement('div'),
    storageKey: 'pane',
    initialWorkspacePane,
    getTheme: () => ({ mode: 'dark', appMode: 'live' }),
    callbacks: {
      onReady() {},
      onToast() {},
      onWsState() {},
      onLtp() {},
      onSymbolLoaded: (view) => shown.push(view),
      onChartState: (state) => states.push(state),
    },
  })
  terminals.push(terminal)
  await terminal.init()
  const inner = terminal as unknown as Inner
  let tick: ((e: { symbol: string; exchange: string; ltp: number; timeSec: number }) => void) | null
  tick = null
  vi.spyOn(inner.ws, 'onLtp').mockImplementation((listener) => {
    tick = listener as never
    return () => {}
  })
  const subscribed = vi.spyOn(inner.ws, 'subscribe').mockImplementation(() => {})
  const unsubscribed = vi.spyOn(inner.ws, 'unsubscribe').mockImplementation(() => {})
  return {
    terminal,
    inner,
    shown,
    states,
    subscribed,
    unsubscribed,
    tick: (symbol: string, ltp: number) =>
      tick?.({ symbol, exchange: 'NFO', ltp, timeSec: NOW + 1 }),
  }
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('pane:interval', '5m')
  Object.assign(server, {
    asked: [],
    legs: [],
    quoted: [],
    contracts: contracts('22DEC26', 25300),
    failure: null,
  })
  vi.useFakeTimers({ toFake: ['Date'], now: NOW * 1000 })
  vi.stubGlobal('fetch', vi.fn(answer))
  vi.spyOn(console, 'error').mockImplementation(() => {})
  vi.spyOn(OpenAlgoWsFeed.prototype, 'connect').mockImplementation(() => {})
  vi.spyOn(OpenAlgoWsFeed.prototype, 'subscribeOrders').mockImplementation(() => {})
  const context = new Proxy(
    {
      measureText: (text: string) => ({ width: text.length * 7 }),
      createLinearGradient: () => ({ addColorStop() {} }),
      getImageData: () => ({ data: new Uint8ClampedArray([0, 0, 0, 255]) }),
    },
    { get: (target, key) => target[key as keyof typeof target] ?? (() => {}) }
  )
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(
    context as unknown as CanvasRenderingContext2D
  )
})

afterEach(() => {
  for (const terminal of terminals.splice(0)) terminal.destroy()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe.each([
  ['a synthetic future', SYNTHETIC],
  ['a typed formula', { symbol: FORMULA, exchange: '', expression: true }],
])('%s', (_, pick) => {
  it('names itself to the toolbar', async () => {
    const { terminal, shown } = await open()
    expect(await terminal.loadSymbol(pick)).toBe(true)
    expect(shown.at(-1)).toMatchObject({ symbol: pick.symbol, exchange: pick.exchange })
  })

  it('keeps its chart, and so the place scrolled to, when the candles are refreshed', async () => {
    const { terminal, inner } = await open()
    await terminal.loadSymbol(pick)
    const chart = inner.chart
    expect(chart).not.toBeNull()
    await inner.data.refresh()
    expect(inner.chart).toBe(chart)
  })
})

describe('a synthetic future', () => {
  it('draws the candles the server worked out day by day', async () => {
    const { terminal, inner } = await open()
    await terminal.loadSymbol(SYNTHETIC)
    expect(inner.rawBars.at(-1)).toMatchObject({ close: 25320, high: 25322, low: 25318 })
    const asked = server.asked[0].searchParams
    expect(Object.fromEntries(asked)).toMatchObject({
      underlying: 'NIFTY',
      interval: '5m',
      to: '2026-12-17',
    })
    expect(server.legs.filter((leg) => leg.startsWith('NIFTY'))).toEqual([])
  })

  it('is still there after the page is loaded again', async () => {
    const first = await open()
    await first.terminal.loadSymbol(SYNTHETIC)
    first.terminal.destroy()
    const again = await open()
    expect(again.shown.at(-1)).toMatchObject(SYNTHETIC)
  })

  it('follows the live price of its call and put', async () => {
    const { terminal, inner, subscribed, tick } = await open()
    await terminal.loadSymbol(SYNTHETIC)
    expect(subscribed.mock.calls).toEqual([
      ['LTP', 'NIFTY22DEC2625300CE', 'NFO'],
      ['LTP', 'NIFTY22DEC2625300PE', 'NFO'],
    ])
    // One option's price beside an old one of the other would draw a spike.
    tick('NIFTY22DEC2625300CE', 145)
    expect(inner.rawBars.at(-1)?.close).toBe(25320)
    tick('NIFTY22DEC2625300PE', 100)
    expect(inner.rawBars.at(-1)?.close).toBe(25345)
    tick('NIFTY22DEC2625300CE', 150)
    expect(inner.rawBars.at(-1)?.close).toBe(25350)
  })

  it('moves to the new contracts when a chart is left open overnight', async () => {
    const { terminal, inner, shown, subscribed, unsubscribed, tick } = await open()
    await terminal.loadSymbol(SYNTHETIC)
    subscribed.mockClear()
    await inner.data.refresh()
    expect(subscribed).not.toHaveBeenCalled()
    server.contracts = contracts('29DEC26', 25500)
    await inner.data.refresh()
    expect(unsubscribed.mock.calls.slice(-2)).toEqual([
      ['LTP', 'NIFTY22DEC2625300CE', 'NFO'],
      ['LTP', 'NIFTY22DEC2625300PE', 'NFO'],
    ])
    expect(subscribed.mock.calls).toEqual([
      ['LTP', 'NIFTY29DEC2625500CE', 'NFO'],
      ['LTP', 'NIFTY29DEC2625500PE', 'NFO'],
    ])
    tick('NIFTY29DEC2625500CE', 100)
    tick('NIFTY29DEC2625500PE', 80)
    expect(inner.rawBars.at(-1)?.close).toBe(25520)
    expect(shown.at(-1)?.madeOf).toBe('Call - put + 25500, 29DEC26')
  })

  it('comes back with a saved layout, whichever contracts are at the money by then', async () => {
    const { shown } = await open({
      id: 'p0',
      ...SYNTHETIC,
      interval: '5m',
      chartType: 'candlestick',
      chart: {
        version: 1,
        viewport: { from: 0, to: 20 },
        indicators: [],
        drawings: { version: 2, drawings: [] },
      },
      settings: {},
      volume: false,
      magnet: 'weak',
      stay: true,
      comparisons: [],
      comparisonMode: 'price',
    })
    expect(shown.at(-1)).toMatchObject({ ...SYNTHETIC, madeOf: 'Call - put + 25300, 22DEC26' })
  })

  it('replays through its own minutes', async () => {
    const { terminal, inner } = await open()
    await terminal.loadSymbol(SYNTHETIC)
    expect(await inner.loadReplaySubBars()).toHaveLength(20)
    expect(server.asked.at(-1)?.searchParams.get('interval')).toBe('1m')
  })

  it('asks for the prices of its options, never for a price of its own name', async () => {
    const poll = vi.spyOn(globalThis, 'setInterval')
    const { terminal, inner } = await open()
    await terminal.loadSymbol(SYNTHETIC)
    inner.startLtpFallback()
    const ask = poll.mock.calls.at(-1)?.[0] as () => Promise<void>
    await ask()
    expect(server.quoted).toEqual(['NIFTY22DEC2625300CE', 'NIFTY22DEC2625300PE'])
    expect(inner.rawBars.at(-1)?.close).toBe(25360)

    server.quoted = []
    server.failure = 'Your broker did not answer.'
    await terminal.loadSymbol({ symbol: 'BANKNIFTY SYNTHETIC', exchange: 'NFO' })
    await ask()
    expect(server.quoted).toEqual([])
  })

  it('offers no order and says what it is made of', async () => {
    const { terminal, shown } = await open()
    await terminal.loadSymbol(SYNTHETIC)
    expect(shown.at(-1)).toMatchObject({
      quoteOnly: true,
      synthetic: true,
      productOptions: [],
      madeOf: 'Call - put + 25300, 22DEC26',
    })
  })

  it('says why when the server has no candles', async () => {
    const { terminal, states } = await open()
    server.failure = 'Your broker did not send the price of NIFTY. Try again in a moment.'
    expect(await terminal.loadSymbol(SYNTHETIC)).toBe(false)
    expect(JSON.stringify(states.at(-1))).toContain('did not send the price of NIFTY')
  })
})
