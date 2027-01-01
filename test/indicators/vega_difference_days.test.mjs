/**
 * Which days Vega Difference reads, from where, and when it asks again.
 *
 *   node --test test/indicators/vega_difference_days.test.mjs
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

const FILE = process.env.VEGA_DIFFERENCE || new URL('../../strategies/indicators/vega_difference.js', import.meta.url).href
const { default: install } = await import(FILE)

const IST = 19800
const openOf = (date) => Date.parse(`${date}T09:15:00+05:30`) / 1000
const isoDay = (t) => new Date((t + IST) * 1000).toISOString().slice(0, 10)
const settle = () => new Promise((r) => setTimeout(r, 5))
/** One day's minutes: `put` and `call` per minute, minute after minute from 09:15. */
const minutes = (date, call, put) => ({ time: call.map((_, k) => openOf(date) + k * 60), call, put })

/** Runs the indicator on candles of `dates`, on a clock the test moves, with the server `serve` answers for. */
async function onChart({ dates, clock, serve, symbol = 'NIFTY', settings = {} }, body) {
  const names = ['document', 'fetch', 'setInterval', 'clearInterval']
  const kept = Object.fromEntries(names.map((n) => [n, globalThis[n]]))
  const realNow = Date.now
  let now = Date.parse(clock)
  const beats = []
  const asked = []
  Date.now = () => now
  Object.assign(globalThis, {
    document: { hidden: false },
    setInterval: (fn) => beats.push(fn),
    clearInterval() {},
    fetch: async (url, options) => {
      const at = new URL(url, 'https://chart.test')
      if (at.pathname === '/auth/csrf-token') return { status: 200, json: async () => ({ csrf_token: 't' }) }
      const request = { path: at.pathname.split('/').pop(), ...Object.fromEntries(at.searchParams), ...(options?.body ? JSON.parse(options.body) : {}) }
      asked.push(request)
      const [status, answer] = serve(request)
      return { status, json: async () => answer }
    },
  })
  let study
  install({ registerIndicator: (d) => (study = d), zonedDayIndex: (t) => Math.floor((t + IST) / 86400) })
  const bars = dates.flatMap((date) => [0, 1, 2].map((k) => ({ time: openOf(date) + k * 60, open: 1, high: 2, low: 1, close: 1, volume: 5 })))
  const store = {}
  const chosen = { ...Object.fromEntries(study.inputs.map((i) => [i.key, i.default])), ...settings }
  store.seen = { from: bars[0].time, to: bars[bars.length - 1].time }
  const stop = study.attach({ store, bars: () => bars, settings: () => chosen, symbol: () => symbol, addPrimitive() {}, removePrimitive() {}, requestRecompute() {} })
  const wait = async (seconds) => {
    for (let s = 0; s < seconds; s += 2) {
      now += 2000
      for (const beat of beats) beat()
      await settle()
    }
  }
  try {
    await settle()
    await body({ asked, wait, store, numbers: (date) => study.calc(bars, chosen, store).diff.filter((_, i) => isoDay(bars[i].time) === date) })
  } finally {
    stop()
    Date.now = realNow
    Object.assign(globalThis, kept)
  }
}

const page = (date, expiry, call, put) => {
  const m = minutes(date, call, put)
  return [200, { status: 'success', data: { time: m.time, ce_impact: call, pe_impact: put, expiry } }]
}
const nothingKept = [200, { status: 'success', data: { days: [], missing: {} } }]

test('a chart open before the first price shows the day once it has prices', () =>
  onChart(
    {
      dates: ['2027-01-01'],
      clock: '2027-01-01T09:15:10+05:30',
      serve: (r) => {
        if (r.path === 'history') return nothingKept
        return Date.now() < Date.parse('2027-01-01T09:16:00+05:30')
          ? [404, { status: 'error', message: '01 Jan 2027 has no prices yet. Choose an earlier day.' }]
          : page('2027-01-01', '05JAN27', [0, 1, 2], [0, 4, 8])
      },
    },
    async ({ wait, numbers }) => {
      assert.deepEqual(numbers('2027-01-01'), [null, null, null])
      await wait(130)
      assert.deepEqual(numbers('2027-01-01'), [0, 3, 6])
    }
  ))

test('finished days come from the kept ones in one request, and the broker is asked for today alone', () =>
  onChart(
    {
      dates: ['2026-12-29', '2026-12-30', '2026-12-31', '2027-01-01'],
      clock: '2027-01-01T11:00:00+05:30',
      serve: (r) => {
        if (r.path !== 'history') return page(r.date, 'next week', [0, 100, 200], [0, 300, 600])
        const day = (date, ce, pe) => { const m = minutes(date, ce, pe); return { date, time: m.time, ce, pe } }
        return [200, { status: 'success', data: { missing: {}, days: [
          day('2026-12-29', [0, 1, 2], [0, 2, 4]), day('2026-12-30', [0, 1, 1], [0, 4, 5]), day('2026-12-31', [0, 3, 3], [0, 1, 1]),
        ] } }]
      },
    },
    async ({ asked, wait, numbers }) => {
      await wait(20)
      assert.deepEqual(['2026-12-29', '2026-12-30', '2026-12-31', '2027-01-01'].map(numbers), [[0, 1, 2], [0, 3, 4], [0, -2, -2], [0, 200, 400]])
      const [kept, ...rest] = asked
      assert.deepEqual(kept, { path: 'history', underlying: 'NIFTY', from: '2026-12-29', to: '2026-12-31', strike_mode: 'auto', minutes: '1' })
      assert.ok(rest.length >= 1 && rest.every((r) => r.path === 'data' && r.date === '2027-01-01'), JSON.stringify(rest))
    }
  ))

test('a day that is not kept is asked for on its own, in the chosen strike mode', () =>
  onChart(
    {
      dates: ['2026-12-30', '2026-12-31'],
      clock: '2027-01-02T11:00:00+05:30',
      symbol: 'BANKNIFTY25JAN27FUT',
      settings: { strike: 'fixed' },
      serve: (r) => (r.path === 'history' ? nothingKept : page(r.date, '25JAN27', [0, 1, 2], [0, 2, 4])),
    },
    async ({ asked, wait, numbers }) => {
      await wait(20)
      assert.deepEqual([numbers('2026-12-30'), numbers('2026-12-31')], [[0, 1, 2], [0, 1, 2]])
      assert.deepEqual(asked.map((r) => [r.path, r.underlying, r.date ?? r.to, r.strike_mode]), [
        ['history', 'BANKNIFTY', '2026-12-31', 'fixed'], ['data', 'BANKNIFTY', '2026-12-31', 'fixed'], ['data', 'BANKNIFTY', '2026-12-30', 'fixed'],
      ])
    }
  ))

test('when the kept days cannot be read each day is asked for on its own', () =>
  onChart(
    {
      dates: ['2026-12-31'],
      clock: '2027-01-02T11:00:00+05:30',
      serve: (r) => {
        if (r.path === 'history') throw new Error('offline')
        return page(r.date, '05JAN27', [0, 1, 2], [0, 2, 4])
      },
    },
    async ({ wait, numbers }) => {
      await wait(6)
      assert.deepEqual(numbers('2026-12-31'), [0, 1, 2])
    }
  ))

test('on an expiry day the last reading stands until the close', () =>
  onChart(
    {
      dates: ['2026-12-29'],
      clock: '2026-12-29T15:40:00+05:30',
      serve: () => page('2026-12-29', '29DEC26', [0, 1, null], [0, 4, null]),
    },
    async ({ wait, numbers, store }) => {
      await wait(4)
      assert.deepEqual(numbers('2026-12-29'), [0, 3, 3])
      assert.deepEqual(store.days.get('2026-12-29').put, [0, 4, 4])
    }
  ))

test('a finished day without options is asked for once', () =>
  onChart(
    {
      dates: ['2026-12-31'],
      clock: '2027-01-02T11:00:00+05:30',
      serve: (r) => (r.path === 'history' ? nothingKept : [404, { status: 'error', message: 'No strikes listed.' }]),
    },
    async ({ asked, wait }) => {
      await wait(200)
      assert.deepEqual(asked.map((r) => r.path), ['history', 'data'])
    }
  ))
