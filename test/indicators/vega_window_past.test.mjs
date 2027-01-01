// Vega Analysis (strike window): kept past days on the chart, by the candle they belong to.
// Run: node --test test/indicators/vega_window_past.test.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

const FILE = process.env.VEGA_WINDOW || new URL('../../strategies/indicators/vega_window.js', import.meta.url).href
const load = (await import(FILE)).default

let study
load({ registerIndicator: (d) => (study = d), withAlpha: (c) => c, onServerEvent: undefined })
const DEFAULTS = Object.fromEntries(study.inputs.map((i) => [i.key, i.default]))

const DAY = 86400
const open = (iso) => Date.parse(`${iso}T09:15:00+05:30`) / 1000
const NOW = open('2026-12-24') + 3600 // a Thursday, 10:15

const barsOf = (dates, step, count) => dates.flatMap((d) => Array.from({ length: count }, (_, k) => ({ time: open(d) + k * step, close: 1 })))
const kept = (date, ce, step = 60) => ({ date, expiry: '29DEC26', atm: 100, low: 50, high: 150, avg_ce_vega: 1, avg_pe_vega: 2, time: ce.map((_, k) => open(date) + k * step), ce, pe: ce.map((v) => -v) })
const page = (ce, date) => ({ time: ce.map((_, k) => open(date) + k * 60), ce_impact: ce, pe_impact: ce.map((v) => -v), atm: 100, avg_ce_vega: 1, avg_pe_vega: 2, call_strikes: [100, 150], put_strikes: [50, 100] })

// A chart with a server behind it. `answer(url, body)` gives the JSON for one request.
async function chart({ bars, interval, settings = {}, answer, now = NOW }) {
  const asked = []
  const real = { fetch: globalThis.fetch, now: Date.now, setInterval: globalThis.setInterval, document: globalThis.document }
  globalThis.document = { hidden: false }
  Date.now = () => now * 1000
  let tick
  globalThis.setInterval = (fn) => ((tick = fn), 0)
  globalThis.fetch = async (url, init) => {
    if (url.includes('csrf')) return { json: async () => ({ csrf_token: 'x' }) }
    const u = new URL(url, 'http://x')
    const body = init?.body ? JSON.parse(init.body) : Object.fromEntries(u.searchParams)
    asked.push({ path: u.pathname.split('/').pop(), ...body })
    const reply = answer(u.pathname.split('/').pop(), body)
    if (reply instanceof Error) throw reply
    return { json: async () => reply }
  }
  const store = {}
  const all = { ...DEFAULTS, ...settings }
  const state = { bars }
  const stop = study.attach({ store, bars: () => state.bars, settings: () => all, symbol: () => 'NIFTY', interval: () => interval, requestRecompute() {}, setDataStatus() {} })
  const settle = async () => {
    for (let i = 0; i < 30; i++) await new Promise((r) => setImmediate(r))
  }
  await settle()
  return {
    asked,
    values: () => study.calc(state.bars, all, store),
    table: () => study.table({ bars: state.bars, values: study.calc(state.bars, all, store), settings: all }).rows.map((r) => r.map((c) => c.text).join(': ')),
    async show(more, at) {
      state.bars = more
      if (at) Date.now = () => at * 1000
      tick()
      await settle()
    },
    close() {
      stop()
      Object.assign(globalThis, { fetch: real.fetch, setInterval: real.setInterval, document: real.document })
      Date.now = real.now
    },
  }
}

const success = (days, missing = {}) => ({ status: 'success', data: { underlying: 'NIFTY', days, missing } })
const live = { status: 'success', data: page([0, 7, 9], '2026-12-24') }

test('past days come in one request and today stays live', async () => {
  const dates = ['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24']
  const c = await chart({
    bars: barsOf(dates, 60, 3),
    interval: '1m',
    answer: (path) => (path === 'history' ? success(dates.slice(0, 3).map((d, n) => kept(d, [0, n + 1, n + 2]))) : live),
  })
  try {
    assert.deepEqual(c.asked.map((a) => a.path).sort(), ['data', 'history'])
    const history = c.asked.find((a) => a.path === 'history')
    assert.deepEqual([history.underlying, history.to, history.strike_mode, history.minutes], ['NIFTY', '2026-12-23', 'auto', '1'])
    assert.deepEqual(c.values().ce, [0, 1, 2, 0, 2, 3, 0, 3, 4, 0, 7, 9])
    assert.deepEqual(c.values().zero, new Array(12).fill(0))
  } finally {
    c.close()
  }
})

test('scrolling back asks only for the days before, and stops where they begin', async () => {
  const recent = barsOf(['2026-12-23', '2026-12-24'], 60, 3)
  let answers = [success([kept('2026-12-23', [0, 1, 2])]), success([kept('2026-06-10', [0, 5, 6])]), success([])]
  const c = await chart({ bars: recent, interval: '1m', answer: (path) => (path === 'history' ? answers.shift() : live) })
  const histories = () => c.asked.filter((a) => a.path === 'history')
  try {
    assert.equal(histories().length, 1)
    await c.show(barsOf(['2026-06-10', '2026-12-23', '2026-12-24'], 60, 3))
    assert.equal(histories().length, 2)
    assert.equal(Date.parse(histories()[1].to) + DAY * 1000, Date.parse(histories()[0].from))
    assert.deepEqual(c.values().ce.slice(0, 6), [0, 5, 6, 0, 1, 2])
    await c.show(barsOf(['2020-01-06', '2026-06-10', '2026-12-23', '2026-12-24'], 60, 3))
    await c.show(barsOf(['2020-01-06', '2026-06-10', '2026-12-23', '2026-12-24'], 60, 3))
    assert.equal(histories().length, 3)
    for (const h of histories()) assert.ok((Date.parse(h.to) - Date.parse(h.from)) / DAY / 1000 < 366)
  } finally {
    c.close()
  }
})

test('a candle shows its last minute, on five minutes and on a day', async () => {
  const minutes = Array.from({ length: 10 }, (_, k) => k)
  const five = await chart({
    bars: [...barsOf(['2026-12-23'], 300, 2), ...barsOf(['2026-12-24'], 300, 1)],
    interval: '5m',
    answer: (path, body) => (path === 'history' ? (assert.equal(body.minutes, '5'), success([kept('2026-12-23', [4, 9], 300)])) : live),
  })
  assert.deepEqual(five.values().ce.slice(0, 2), [4, 9])
  five.close()
  const day = await chart({
    bars: ['2026-12-22', '2026-12-23', '2026-12-24'].map((d) => ({ time: open(d) - 9.25 * 3600 })),
    interval: 'D',
    answer: (path, body) => (path === 'history' ? (assert.equal(body.minutes, '1440'), success([kept('2026-12-22', [3]), kept('2026-12-23', [8])])) : { status: 'success', data: page(minutes, '2026-12-24') }),
  })
  assert.deepEqual(day.values().ce, [3, 8, 9])
  day.close()
})

test('a week shows its last kept day and asks for no single day', async () => {
  const c = await chart({
    bars: ['2026-12-14', '2026-12-21'].map((d) => ({ time: open(d) - 9.25 * 3600 })),
    interval: 'W',
    answer: (path) => (path === 'history' ? success([kept('2026-12-14', [1]), kept('2026-12-18', [2]), kept('2026-12-23', [3])]) : live),
  })
  assert.deepEqual(c.values().ce, [2, 3])
  assert.deepEqual(c.asked.map((a) => [a.path, a.to]), [['history', '2026-12-23']])
  c.close()
})

test('in a replay the last candle shows nothing later than itself', async () => {
  const c = await chart({ bars: barsOf(['2026-12-22', '2026-12-23'], 60, 3), interval: '1m', answer: () => success([kept('2026-12-23', [0, 1, 2, 50, 99])]) })
  assert.deepEqual(c.values().ce, [null, null, null, 0, 1, 2])
  c.close()
})

test('a day left out stays empty and the box says why', async () => {
  const c = await chart({
    bars: barsOf(['2026-12-22', '2026-12-23', '2026-12-24'], 60, 3),
    interval: '1m',
    answer: (path) => (path === 'history' ? success([kept('2026-12-23', [0, 1, 2])], { '2026-12-22': 'Prices are missing.', '2026-12-05': 'Not on this chart.' }) : live),
  })
  assert.deepEqual(c.values().ce.slice(0, 3), [null, null, null])
  assert.ok(c.table().includes('Days: 2 shown, 1 left out'), c.table().join('\n'))
  assert.ok(c.table().includes('Left out: 22 Dec 2026: Prices are missing.'))
  c.close()
})

test('a stock with nothing kept says so and asks the broker for today alone', async () => {
  const c = await chart({ bars: barsOf(['2026-12-22', '2026-12-23', '2026-12-24'], 60, 3), interval: '1m', answer: (path) => (path === 'history' ? success([]) : live) })
  assert.deepEqual(c.asked.filter((a) => a.path === 'data').map((a) => a.date), ['2026-12-24'])
  assert.ok(c.table().includes('Past days: No past days are kept for NIFTY yet.'), c.table().join('\n'))
  c.close()
})

test('a typed expiry, another reading and Show Past Days off ask for no kept day', async () => {
  for (const settings of [{ expiry: '29DEC26' }, { metric: 'impact' }, { past: false }]) {
    const c = await chart({ bars: barsOf(['2026-12-23', '2026-12-24'], 60, 3), interval: '1m', settings, answer: () => live })
    assert.deepEqual(c.asked.map((a) => [a.path, a.date]), [['data', '2026-12-24']])
    c.close()
  }
})

test('Load Days Not Kept fetches only the days that are not kept', async () => {
  const c = await chart({
    bars: barsOf(['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24'], 60, 3),
    interval: '1m',
    settings: { history: true },
    answer: (path, body) => (path === 'history' ? success([kept('2026-12-23', [0, 1, 2])], { '2026-12-22': 'why' }) : { status: 'success', data: page([0, 1, 1], body.date) }),
  })
  await c.show(barsOf(['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24'], 60, 3))
  assert.deepEqual(c.asked.filter((a) => a.path === 'data').map((a) => a.date).sort(), ['2026-12-21', '2026-12-24'])
  c.close()
})

test('a failed answer is asked for again after 30 seconds, not at once', async () => {
  let fail = true
  const bars = barsOf(['2026-12-23', '2026-12-24'], 60, 3)
  const c = await chart({ bars, interval: '1m', answer: (path) => (path !== 'history' ? live : fail ? new Error('down') : success([kept('2026-12-23', [0, 1, 2])])) })
  const count = () => c.asked.filter((a) => a.path === 'history').length
  await c.show(bars, NOW + 5)
  assert.equal(count(), 1)
  assert.ok(c.table().some((t) => t.startsWith('Past days: The past days could not be loaded')))
  fail = false
  await c.show(bars, NOW + 31)
  assert.equal(count(), 2)
  assert.deepEqual(c.values().ce.slice(0, 3), [0, 1, 2])
  c.close()
})

test('on a holiday the last session comes from the kept days, with no broker request', async () => {
  const c = await chart({ bars: barsOf(['2026-12-23', '2026-12-24'], 60, 3), interval: '1m', now: open('2026-12-26'), answer: () => success([kept('2026-12-23', [0, 1, 2]), kept('2026-12-24', [0, 3, 4])]) })
  assert.deepEqual(c.asked.map((a) => a.path), ['history'])
  assert.deepEqual(c.values().ce, [0, 1, 2, 0, 3, 4])
  c.close()
})

test('the reason for a day left out long ago is not shown, only counted', async () => {
  const dates = Array.from({ length: 13 }, (_, k) => new Date(Date.UTC(2026, 11, 12 + k)).toISOString().slice(0, 10))
  const c = await chart({ bars: barsOf(dates, 60, 1), interval: '1m', answer: (path) => (path === 'history' ? success([kept('2026-12-23', [0])], { '2026-12-13': 'why' }) : live) })
  assert.ok(c.table().includes('Days: 2 shown, 1 left out'), c.table().join('\n'))
  assert.ok(!c.table().some((t) => t.startsWith('Left out')))
  c.close()
})

test('the details box sits on the right, or where the setting puts it, loaded or still loading', async () => {
  const c = await chart({ bars: barsOf(['2026-12-23'], 60, 3), interval: '1m', answer: () => success([kept('2026-12-23', [0, 1, 2])]) })
  const loaded = c.values()
  const empty = { ...loaded, ce: [null, null, null], pe: [null, null, null] }
  const box = (values, settings) => study.table({ bars: barsOf(['2026-12-23'], 60, 3), values, settings }).options
  const places = study.inputs.find((i) => i.key === 'tablePosition').options.map((o) => o.value)
  assert.deepEqual(places, ['top-left', 'top-center', 'top-right', 'middle-left', 'middle-center', 'middle-right', 'bottom-left', 'bottom-center', 'bottom-right'])
  for (const values of [loaded, empty]) {
    assert.equal(box(values, DEFAULTS).position, 'top-right')
    for (const place of places) assert.equal(box(values, { ...DEFAULTS, tablePosition: place }).position, place)
  }
  // The pane's title is at its top left: a box there starts below it.
  assert.deepEqual(['top-left', 'top-right'].map((place) => box(loaded, { ...DEFAULTS, tablePosition: place }).margin), [26, 8])
  c.close()
})
