/** A spread linked to the chart of a listed contract stays on the same candles. */

import { type Bar, type Chart, createLinkGroup, SessionCalendar } from 'openalgo-charts'
import { parseExpression } from 'openalgo-charts/transform'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as sessionHours from './sessionHours'
import { type SymbolView, TradingTerminal } from './terminal'

type State = {
  chart: Chart
  sym: SymbolView
  expr: ReturnType<typeof parseExpression> | null
  rawBars: Bar[]
  interval: string
  buildChart(): void
  loadIndicators(): Promise<void>
  loadIndicatorsFor(ids: readonly string[]): Promise<void>
}

const NFO = new SessionCalendar({ timezone: 'Asia/Kolkata', sessions: ['0915-1545:23456'] })
/** The last candle of 31 Dec 2026, a Thursday: 15:44 IST. */
const LAST = Date.parse('2026-12-31T15:44:00+05:30') / 1000
const FUTURE: SymbolView = {
  symbol: 'NIFTY25JAN27FUT',
  exchange: 'NFO',
  name: 'NIFTY',
  lotsize: 65,
  lots: true,
  tick: 0.05,
  freezeQty: 1800,
  quoteOnly: true,
  productOptions: [],
  product: '',
}
const SPREAD = 'NFO:NIFTY05JAN2725200PE-NFO:NIFTY05JAN2724850PE'
const terminals: TradingTerminal[] = []

beforeEach(() => {
  localStorage.clear()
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
  // The page has no layout here, and a chart without a width shows no candles.
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1200)
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600)
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(
    new DOMRect(0, 0, 1200, 600)
  )
  // As the server answers: hours for a real exchange, none for a blank one.
  vi.spyOn(sessionHours, 'applySessionHours').mockImplementation((chart, exchange) => {
    if (exchange === 'NFO') chart.setSessionCalendar(NFO)
  })
})

afterEach(() => {
  for (const terminal of terminals.splice(0)) terminal.destroy()
  vi.restoreAllMocks()
})

function pane(key: string, sym: SymbolView) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const terminal = new TradingTerminal({
    apiKey: 'test',
    wsUrl: 'ws://test.invalid',
    container,
    legendEl: document.createElement('div'),
    storageKey: key,
    getTheme: () => ({ mode: 'dark', appMode: 'live' }),
    callbacks: { onReady() {}, onToast() {}, onWsState() {}, onSymbolLoaded() {}, onLtp() {} },
  })
  terminals.push(terminal)
  const state = terminal as unknown as State
  state.loadIndicators = async () => {}
  state.loadIndicatorsFor = async () => {}
  state.interval = '1m'
  state.sym = sym
  state.expr = sym.synthetic ? parseExpression(sym.symbol) : null
  state.rawBars = Array.from({ length: 300 }, (_, i) => {
    const close = 100 + (i % 7)
    return { time: LAST - (299 - i) * 60, open: 100, high: 110, low: 90, close, volume: 10 }
  })
  state.buildChart()
  return { terminal, state }
}

it('keeps the candles of a linked spread in view when the other chart shows space past the close', () => {
  const lead = pane('oa-link-0', FUTURE)
  const spread = pane('oa-link-1', { ...FUTURE, symbol: SPREAD, exchange: '', synthetic: true })
  const group = createLinkGroup({ viewport: true })
  lead.terminal.setLinkGroup(group)
  spread.terminal.setLinkGroup(group)

  // Candles, then space that reaches into the next trading day.
  lead.state.chart.setVisibleLogicalRange({ from: 220, to: 340 })
  lead.state.chart.emit('pan', undefined as never)

  const shown = lead.state.chart.getVisibleLogicalRange()
  expect(shown.to).toBeGreaterThan(330)
  const view = spread.state.chart.getVisibleLogicalRange()
  expect(view.from).toBeCloseTo(shown.from, 3)
  expect(view.to).toBeCloseTo(shown.to, 3)
})
