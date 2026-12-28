// OI Change: what each candle holds, and what the chart asks for.
// Run: node --test test/indicators/oi_change.test.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

const FILE = process.env.OI_CHANGE || new URL('../../strategies/indicators/oi_change.js', import.meta.url).href
const mod = await import(FILE)
const { foldBars, formatQty, rootOf, strikesTyped } = mod

let study
mod.default({ registerIndicator: (d) => (study = d), onServerEvent: undefined })
const DEFAULTS = Object.fromEntries(study.inputs.map((i) => [i.key, i.default]))
const DAY = 86400
const open = (iso) => Date.parse(`${iso}T09:15:00+05:30`) / 1000
const day = (date, call, put, step = 60) => ({ date, expiries: ['2026-12-29'], time: call.map((_, k) => open(date) + k * step), call, put })

test('a candle holds what was added in it, the first one since the close before', () => {
  const t0 = open('2026-12-28')
  const got = foldBars([t0, t0 + 60, t0 + 120], [day('2026-12-28', [10, 37, -3], [-10, -10, 50])])
  assert.deepEqual(got.call, [10, 27, -40])
  assert.deepEqual(got.put, [-10, 0, 60])
})

test('longer candles add up their minutes, and each day starts again', () => {
  const times = [open('2026-12-24'), open('2026-12-28')]
  const got = foldBars(times, [day('2026-12-28', [5, 8], [1, 2]), day('2026-12-24', [10, 30], [0, 7])])
  assert.deepEqual(got.call, [30, 8])
  assert.deepEqual(got.put, [7, 2])
})

test('a candle longer than a day takes every day in it', () => {
  const got = foldBars([open('2026-12-21')], [day('2026-12-21', [10], [1]), day('2026-12-22', [-4], [2])])
  assert.deepEqual(got.call, [6])
  assert.deepEqual(got.put, [3])
})

test('candles without a reading stay empty, and readings before the chart are not put on its first candle', () => {
  const t0 = open('2026-12-28')
  const got = foldBars([t0 + 60, t0 + 120, t0 + 180], [day('2026-12-28', [10, 37, 40], [1, 2, 3])])
  assert.deepEqual(got.call, [27, 3, null])
  assert.deepEqual(foldBars([], [day('2026-12-28', [1], [1])]).call, [])
})

test('minutes after the last candle of a day are not put on it', () => {
  const t0 = open('2026-12-28')
  const next = open('2026-12-29')
  const days = [day('2026-12-28', [10, 30, 90], [0, 0, 5], 300), day('2026-12-29', [7], [1])]
  const got = foldBars([t0, t0 + 300, next], days, 300)
  assert.deepEqual(got.call, [10, 20, 7])
  assert.deepEqual(got.put, [0, 0, 1])
  assert.deepEqual(foldBars([t0, next], days).call, [90, 7])
})

test('strikes typed as numbers and ranges', () => {
  assert.deepEqual(strikesTyped('25400, 25300 25500-25600 x'), [25300, 25400, 25500, 25550, 25600])
  assert.deepEqual(strikesTyped(''), [])
})

test('words and numbers as a trader reads them', () => {
  assert.equal(formatQty(-449000), '-4.49L')
  assert.equal(formatQty(12500000), '1.25Cr')
  assert.equal(formatQty(null), '-')
  assert.equal(rootOf('NIFTY29DEC2625300CE'), 'NIFTY')
  assert.equal(rootOf('SENSEX'), 'SENSEX')
})

async function chart({ settings = {}, first = '2026-12-14', now = open('2026-12-28') + 3600, answer }) {
  const real = { fetch: globalThis.fetch, now: Date.now, setInterval: globalThis.setInterval, document: globalThis.document }
  const asked = []
  let tick
  let at = now
  globalThis.document = { hidden: false }
  Date.now = () => at * 1000
  globalThis.setInterval = (fn) => ((tick = fn), 0)
  globalThis.fetch = async (url) => {
    const q = Object.fromEntries(new URL(url, 'http://x').searchParams)
    asked.push(q)
    return { json: async () => answer(q) }
  }
  const state = { bars: [{ time: open(first), close: 1 }], settings: { ...DEFAULTS, ...settings }, status: null }
  const store = {}
  const stop = study.attach({ store, bars: () => state.bars, settings: () => state.settings, symbol: () => 'NIFTY', interval: () => '5m', requestRecompute() {}, setDataStatus: (s) => (state.status = s) })
  const settle = async () => {
    for (let i = 0; i < 30; i++) await new Promise((r) => setImmediate(r))
  }
  await settle()
  return {
    asked, state, store,
    async later(seconds) { at += seconds; tick(); await settle() },
    end() { stop(); Object.assign(globalThis, { fetch: real.fetch, setInterval: real.setInterval, document: real.document }); Date.now = real.now },
  }
}
const some = (q) => ({ status: 'success', data: { days: [day(q.to, [1], [1])] } })

test('the nearest expiry and every strike are asked for by default, in one request', async () => {
  const c = await chart({ answer: some })
  assert.equal(c.asked.length, 1)
  assert.deepEqual([c.asked[0].expiries, c.asked[0].strikes, c.asked[0].minutes, c.asked[0].to], ['1', '0', '5', '2026-12-28'])
  assert.ok(c.asked[0].from <= '2026-12-14')
  c.end()
})

test('scrolling back asks for older days only, and stops where none are kept', async () => {
  const c = await chart({ answer: (q) => (q.to === '2026-12-28' ? some(q) : { status: 'success', data: { days: [] } }) })
  c.state.bars = [{ time: open('2026-01-05'), close: 1 }]
  await c.later(2)
  assert.equal(c.asked.length, 2)
  assert.ok(c.asked[1].to < c.asked[0].from)
  await c.later(2)
  assert.equal(c.asked.length, 2)
  c.end()
})

test('today alone is read again every 30 seconds, and not after the close', async () => {
  const c = await chart({ answer: some })
  await c.later(10)
  assert.equal(c.asked.length, 1)
  await c.later(25)
  assert.deepEqual([c.asked.length, c.asked[1].from, c.asked[1].to], [2, '2026-12-28', '2026-12-28'])
  c.end()
  const shut = await chart({ answer: some, now: open('2026-12-28') + 7 * 3600 })
  await shut.later(60)
  assert.equal(shut.asked.length, 1)
  shut.end()
})

test('a changed setting starts afresh with what was chosen', async () => {
  const c = await chart({ answer: some })
  c.state.settings = { ...c.state.settings, expiry1: false, expiry2: true, expiry3: true, strikes: '10', calls: '25000' }
  await c.later(2)
  assert.deepEqual([c.asked[1].expiries, c.asked[1].strikes, c.asked[1].calls], ['2,3', '10', '25000'])
  assert.ok((Date.parse(c.asked[1].to) - Date.parse(c.asked[1].from)) / 1000 / DAY < 45)
  c.end()
})

test('a refusal is shown in its own words and tried again after 30 seconds', async () => {
  const c = await chart({ answer: () => ({ status: 'error', message: 'Try again in a moment.' }) })
  assert.equal(c.state.status.error.message, 'Try again in a moment.')
  await c.later(5)
  assert.equal(c.asked.length, 1)
  await c.later(30)
  assert.equal(c.asked.length, 2)
  c.end()
})

test('the box follows the chart when it moves under a still pointer', async () => {
  const layers = []
  const t0 = open('2026-12-28')
  const store = { view: { times: [t0, t0 + 300, t0 + 600], call: [1e5, 2e5, 3e5], put: [0, 0, 0], closes: [1, 1, 1], callColor: '#a00', putColor: '#0a0', price: false }, held: { days: new Map(), busy: false } }
  const real = { setInterval: globalThis.setInterval }
  globalThis.setInterval = () => 0
  study.attach({ store, bars: () => [], settings: () => DEFAULTS, symbol: () => 'NIFTY', interval: () => '5m', requestRecompute() {}, addPrimitive: (p) => layers.push(p) })
  Object.assign(globalThis, real)
  const written = []
  const c = new Proxy({}, { get: (_, k) => (k === 'measureText' ? () => ({ width: 10 }) : k === 'fillText' ? (t) => written.push(t) : () => {}), set: () => true })
  const rc = (shift) => ({ dpr: 1, plotWidth: 300, plotHeight: 100, dataLayer: { timeToIndexFloat: (t) => (t - t0) / 300 }, timeScale: { barSpacing: 50, indexToX: (i) => 50 + i * 50 + shift } })
  const words = layers[1]
  const hit = words.hitTest(100, 10, rc(0))
  words.draw(c, { ...rc(0), hoverId: hit.externalId })
  assert.ok(written.includes('2.00L'))
  written.length = 0
  words.draw(c, { ...rc(-50), hoverId: hit.externalId })
  assert.ok(written.includes('3.00L'))
  assert.equal(words.hitTest(290, 10, rc(0)), null)
})
