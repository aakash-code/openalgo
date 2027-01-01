import assert from 'node:assert/strict'
import { test } from 'node:test'
import install, { darkOnVolume, refreshDue, volumeInside } from '../../strategies/indicators/vega_difference.js'

const [UP, DOWN, MIN, MAX] = [1, 2, 3, 4]
const all = (n) => new Array(n).fill(true)

test('a new high on less volume leaves the mark on the one before it', () => {
  const values = [0, 5, 3, 9, 4]
  assert.deepEqual(darkOnVolume(values, all(5)), { high: 3, low: 0, marks: [MIN, MAX, 0, MAX, 0] })
  assert.deepEqual(darkOnVolume(values, [true, true, true, false, true]), { high: 1, low: 0, marks: [MIN, MAX, 0, 0, 0] })
})

test('a candle on more volume that is no new high or low is not marked', () => {
  assert.deepEqual(darkOnVolume([0, 5, 3], [false, false, true]), { high: -1, low: -1, marks: [0, 0, 0] })
})

test('the opening candle is the low when the numbers rise from it and the high when they fall', () => {
  assert.deepEqual(darkOnVolume([1, 2], [true, false]), { high: -1, low: 0, marks: [MIN, 0] })
  assert.deepEqual(darkOnVolume([1, -2], [true, false]), { high: 0, low: -1, marks: [MAX, 0] })
  assert.deepEqual(darkOnVolume([1], [true]), { high: -1, low: -1, marks: [0] })
})

test('missing values are passed over', () => {
  assert.deepEqual(darkOnVolume([null, 1, null, 4], all(4)), { high: 3, low: 1, marks: [0, MIN, 0, MAX] })
})

test('minutes are added up into their own candle and an unread candle has none', () => {
  const minutes = { time: [0, 60, 120, 180, 300], volume: [1, 2, 4, 8, 16] }
  assert.deepEqual(volumeInside([0, 120, 240, 360], 480, minutes), [3, 12, 16, null])
})

// The whole calculation, on two days of 5-minute candles.
let descriptor
install({ registerIndicator: (d) => { descriptor = d }, zonedDayIndex: (t) => Math.floor((t + 19800) / 86400) })

const OPEN = Date.UTC(2026, 11, 22, 3, 45) / 1000
const at = (day, k) => OPEN + day * 86400 + k * 300
const dayOf = (day, diff) => ({ time: diff.map((_, k) => at(day, k)), diff, call: diff, put: diff })

function shown({ volumes, settings = { volume: true }, read }) {
  const bars = [0, 1].flatMap((day) => [0, 1, 2, 3].map((k) => ({ time: at(day, k), open: 1, high: 2, low: 1, close: 1, volume: volumes?.[day][k] })))
  const store = { days: new Map([['2026-12-22', dayOf(0, [0, 1, 2, 1])], ['2026-12-23', dayOf(1, [0, 5, 3, 9])]]), volumes: new Map() }
  for (const [day, volume] of (read || []).entries()) store.volumes.set(`2026-12-${22 + day}`, { time: volume.map((_, k) => at(day, k)), volume })
  store.sig = '{"root":"NIFTY"}'
  descriptor.calc(bars, settings, store)
  return store
}

test('only the dark candles that had the volume are dark, boxed and outlined', () => {
  const { view } = shown({ volumes: [[9, 1, 2, 3], [10, 20, 5, 4]] })
  assert.deepEqual(view.tone.slice(4), [MIN, MAX, DOWN, UP])
  assert.deepEqual([view.zones[1].green, view.zones[1].red], [5, 4])
})

test('with the setting off the volume changes nothing', () => {
  const { view, needsVolume } = shown({ volumes: [[9, 1, 2, 3], [10, 20, 5, 4]], settings: {} })
  assert.deepEqual(view.tone.slice(4), [MIN, UP, DOWN, MAX])
  assert.equal(needsVolume, false)
})

test("an index chart uses its future's volume, the day before included", () => {
  const { view, needsVolume } = shown({ read: [[9, 1, 2, 3], [10, 20, 5, 4]] })
  assert.equal(needsVolume, true)
  assert.equal(view.note, null)
  assert.deepEqual(view.tone.slice(4), [MIN, MAX, DOWN, UP])
})

test('an index chart marks nothing and says why until the volume is read', () => {
  const { view } = shown({})
  assert.deepEqual(view.tone.filter((t) => t >= MIN), [])
  assert.equal(view.note, "Reading the future's volume.")
})

test('a day is read again while it runs, once after its close, and after a failure', () => {
  assert.deepEqual([refreshDue({ at: 0, live: true }, true, 30), refreshDue({ at: 0, live: true }, true, 29)], [true, false])
  assert.deepEqual([refreshDue({ at: 0, live: true }, false, 60), refreshDue({ at: 0, live: false }, false, 9999)], [true, false])
  assert.deepEqual([refreshDue({ at: 0, error: 'x' }, false, 60), refreshDue({ at: 0, error: 'x', final: true }, false, 9999)], [true, false])
})

/** Attach the indicator to a chart and run its own timer by hand; returns the addresses it asked. */
async function asked(volumes, on = true, extra = {}) {
  const urls = []
  let tick
  const real = { fetch: globalThis.fetch, setInterval: globalThis.setInterval, document: globalThis.document }
  globalThis.document = { hidden: false }
  globalThis.setInterval = (run) => { tick = run }
  globalThis.fetch = async (url) => {
    urls.push(String(url))
    const data = String(url).includes('volume') ? { time: [at(0, 0)], volume: [5] } : String(url).includes('history') ? { days: [] } : { time: [at(1, 0)], ce_impact: [1], pe_impact: [2] }
    return { status: 200, json: async () => ({ status: 'success', csrf_token: 'x', data }) }
  }
  try {
    const bars = [0, 1].flatMap((day) => [0, 1].map((k) => ({ time: at(day, k), open: 1, high: 2, low: 1, close: 1, volume: volumes ? 5 : 0 })))
    const settings = { volume: on, strike: 'auto', ...extra }
    const store = {}
    const recompute = () => descriptor.calc(bars, settings, store)
    const detach = descriptor.attach({
      store, settings: () => settings, bars: () => bars, symbol: () => 'NIFTY', dataContext: () => ({ exchange: 'NSE_INDEX' }),
      requestRecompute: recompute, addPrimitive: (p) => { store.layer = p }, removePrimitive() {},
    })
    for (let i = 0; i < 6; i++) {
      tick()
      await new Promise((done) => setImmediate(done))
    }
    detach()
    return { urls: urls.filter((u) => u.includes('volume')), store }
  } finally {
    Object.assign(globalThis, real)
  }
}

test("an index chart reads its future's volume for the day shown and the one before, once each", async () => {
  const { urls, store } = await asked(false)
  assert.deepEqual(urls, ['2026-12-23', '2026-12-22'].map((day) => `/vegaanalysis/api/volume?underlying=NIFTY&exchange=NFO&date=${day}`))
  assert.deepEqual([...store.volumes.keys()], ['2026-12-23', '2026-12-22'])
})

test('a chart with its own volume, or the setting off, asks for none', async () => {
  assert.deepEqual((await asked(true)).urls, [])
  assert.deepEqual((await asked(false, false)).urls, [])
})

test('on the chart the names of the boxes start at the boxes, not at the right edge', async () => {
  const settings = { zones: true, scheme: 'traffic', shape: 'none', decimals: '2' }
  const { store } = await asked(true, false, settings)
  store.days = new Map([['2026-12-23', dayOf(1, [3, 9])]])
  const bars = [0, 1].map((k) => ({ time: at(1, k), open: 1, high: 2, low: 1, close: 1, volume: 5 }))
  descriptor.calc(bars, settings, store)
  const drawn = []
  const c = new Proxy({ measureText: (t) => ({ width: t.length * 6 }), fillText: (t, x) => drawn.push([t, x, c.textAlign]) }, { get: (t, k) => (k in t ? t[k] : () => {}), set: (t, k, v) => ((t[k] = v), true) })
  store.layer.draw(c, {
    plotWidth: 1000, plotHeight: 400, dpr: 1, theme: {}, priceScale: { priceToY: (v) => 200 - v * 10 },
    timeScale: { barSpacing: 10, indexToX: (i) => 300 + i * 100 }, dataLayer: { timeToIndexFloat: (t) => (t - at(1, 0)) / 300 },
  })
  assert.deepEqual(drawn.filter(([t]) => t.startsWith('Dark')), [['Dark green  1.00 to 2.00', 401, 'left'], ['Dark red  1.00 to 2.00', 301, 'left']])
})
