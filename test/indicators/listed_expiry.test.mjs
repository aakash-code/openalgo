/**
 * The contracts CE/PE Vega and the ATM straddle read: the expiry the exchange lists, not the
 * weekday's, which is wrong when a holiday moves it (26-Jan-2027, a Tuesday), and for CE/PE
 * Vega what those options are priced on.
 *
 *   node --test test/indicators/listed_expiry.test.mjs
 */
import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { test } from 'node:test'

const DIR = process.env.INDICATORS || new URL('../../strategies/indicators', import.meta.url).href
// CE/PE Vega is a personal study: git ignores it, so a fresh clone does not have it.
const skip = existsSync(new URL(`${DIR}/ce_pe_vega.js`)) ? false : 'ce_pe_vega.js is not installed here'
const IST = 19800
const day = (date) => Date.parse(`${date}T00:00:00Z`) / 864e5
const openOf = (date) => Date.parse(`${date}T09:15:00+05:30`) / 1000
const settle = () => new Promise((r) => setTimeout(r, 5))
const LISTED = ['25-JAN-27', '02-FEB-27', '09-FEB-27', '23-FEB-27', '30-MAR-27']

/** Runs a study on candles of `dates` and hands back the contracts it asked the chart for. */
async function contracts(file, { dates, now, listed = LISTED, symbol = 'NIFTY', settings = {}, priceOf = () => 25010, fails = [] }, body) {
  const names = ['document', 'fetch', 'setInterval', 'clearInterval', 'setTimeout']
  const kept = Object.fromEntries(names.map((n) => [n, globalThis[n]]))
  const realNow = Date.now
  const clock = { now: Date.parse(now) }
  const beats = []
  const lists = []
  const asked = new Set()
  const failing = new Set(fails)
  Date.now = () => clock.now
  Object.assign(globalThis, {
    document: { hidden: false },
    setInterval: (fn) => beats.push(fn),
    clearInterval() {},
    fetch: async (url) => {
      lists.push(new URL(url, 'https://chart.test').search)
      if (!clock.listed) throw new Error('offline')
      return { status: 200, json: async () => ({ status: 'success', expiries: clock.listed }) }
    },
  })
  clock.listed = listed
  const { default: install } = await import(`${DIR}/${file}?${Math.random()}`)
  let study
  install({
    registerIndicator: (d) => (study = d),
    DEFAULT_TIMEZONE: 'Asia/Kolkata',
    zonedDayIndex: (t) => Math.floor((t + IST) / 86400),
    utcSecondsToZonedParts: (t) => ({ hour: new Date((t + IST) * 1000).getUTCHours(), minute: new Date((t + IST) * 1000).getUTCMinutes() }),
    IndicatorInputError: Error,
  })
  const bars = dates.flatMap((date) => [0, 1, 2].map((k) => ({ time: openOf(date) + k * 60, open: 25010, high: 25020, low: 25000, close: 25010, volume: 5 })))
  const chosen = { ...Object.fromEntries(study.inputs.map((i) => [i.key, i.default])), daysBack: 5, ...settings }
  const store = {}
  const stop = study.attach({
    store, bars: () => bars, settings: () => chosen, symbol: () => symbol, interval: () => '1m',
    requestBars: async (r) => {
      asked.add(r.symbol)
      if (failing.has(r.symbol)) throw new Error('no answer')
      return bars.filter((b) => b.time >= r.from && b.time <= r.to).flatMap((b) => {
        const close = priceOf(r.symbol, b.time)
        return close == null ? [] : [{ ...b, open: close, close }]
      })
    },
    requestRecompute() {}, addPrimitive() {}, removePrimitive() {}, setDataStatus() {},
  })
  const beat = async () => {
    for (const fn of beats) fn()
    for (let i = 0; i < 6; i++) await settle()
  }
  try {
    for (let i = 0; i < 6; i++) await settle()
    await beat()
    await body({ asked, lists, clock, beat, failing, lines: () => study.calc(bars, chosen, store) })
  } finally {
    stop?.()
    Date.now = realNow
    Object.assign(globalThis, kept)
  }
}

/** The expiries among the option contracts asked for. */
const expiriesIn = (asked) => [...new Set([...asked].map((s) => /^[A-Z]+?(\d{2}[A-Z]{3}\d{2})\d+[CP]E$/.exec(s)?.[1]).filter(Boolean))].sort()

for (const [file, options] of [['ce_pe_vega.js', { skip }], ['atm_straddle_vwap.js', {}]]) {
  test(`${file}: the expiry of a day among the listed ones`, options, async () => {
    const { expiryOf } = await import(`${DIR}/${file}`)
    const listed = ['2027-01-25', '2027-02-02'].map(day)
    const of = (date, today, rule) => new Date(expiryOf(day(date), day(today), day(rule), listed) * 864e5).toISOString().slice(0, 10)
    // Today: whatever the exchange lists next.
    assert.equal(of('2027-01-22', '2027-01-22', '2027-01-26'), '2027-01-25')
    assert.equal(of('2027-01-27', '2027-01-27', '2027-02-02'), '2027-02-02')
    // An earlier day of the running week has the same expiry.
    assert.equal(of('2027-01-20', '2027-01-22', '2027-01-26'), '2027-01-25')
    // Earlier weeks are no longer listed: the weekday stands.
    assert.equal(of('2027-01-19', '2027-01-22', '2027-01-19'), '2027-01-19')
    assert.equal(of('2027-01-14', '2027-01-22', '2027-01-19'), '2027-01-19')
    assert.equal(expiryOf(day('2027-01-22'), day('2027-01-22'), day('2027-01-26'), []), day('2027-01-26'))
  })

  test(`${file}: a holiday week reads the contracts of the day before the holiday`, options, () =>
    contracts(file, { dates: ['2027-01-21', '2027-01-22'], now: '2027-01-22T11:00:00+05:30' }, async ({ asked, lists }) => {
      assert.deepEqual(expiriesIn(asked), ['25JAN27'])
      assert.deepEqual(lists, ['?exchange=NFO&underlying=NIFTY&instrumenttype=options'])
    }))

  test(`${file}: without the list the weekday decides, and the list is asked for again after a minute`, options, () =>
    contracts(file, { dates: ['2027-01-22'], now: '2027-01-22T11:00:00+05:30', listed: null }, async ({ asked, lists, clock, beat }) => {
      assert.deepEqual(expiriesIn(asked), ['26JAN27'])
      await beat()
      assert.equal(lists.length, 1)
      clock.now += 61_000
      clock.listed = LISTED
      await beat()
      await beat()
      assert.equal(lists.length, 2)
      assert.deepEqual(expiriesIn(asked), ['25JAN27', '26JAN27'])
    }))
}

const JANUARY = ['05-JAN-27', '12-JAN-27', '19-JAN-27', ...LISTED]
const FRIDAY = { dates: ['2027-01-01'], now: '2027-01-01T11:00:00+05:30', listed: JANUARY }
const pricedOn = (asked) => [...asked].filter((s) => !/[CP]E$/.test(s)).sort()

test('CE/PE Vega prices a weekly expiry on the index, and a monthly one on the future that ends with it', { skip }, async () => {
  for (const symbol of ['NIFTY', 'NIFTY25JAN27FUT'])
    await contracts('ce_pe_vega.js', { ...FRIDAY, symbol }, async ({ asked }) => {
      assert.deepEqual(expiriesIn(asked), ['05JAN27'])
      assert.deepEqual(pricedOn(asked), ['NIFTY'])
    })
  await contracts('ce_pe_vega.js', { dates: ['2027-01-22'], now: '2027-01-22T11:00:00+05:30' }, async ({ asked }) => {
    assert.deepEqual(expiriesIn(asked), ['25JAN27'])
    assert.deepEqual(pricedOn(asked), ['NIFTY25JAN27FUT'])
  })
  await contracts('ce_pe_vega.js', { ...FRIDAY, settings: { future: 'NIFTY25JAN27FUT' } }, async ({ asked }) => {
    assert.deepEqual(pricedOn(asked), ['NIFTY25JAN27FUT'])
  })
})

test('CE/PE Vega reads the same volatility on the index chart and the future chart, and it is not stuck', { skip }, async () => {
  // 1-Jan-2027, 14:15: NIFTY 25263, the 25-Jan future 25372, the 05-Jan 25250 call 121 and put 95.6.
  const prices = { NIFTY: 25263, NIFTY25JAN27FUT: 25372, NIFTY05JAN2725250CE: 121, NIFTY05JAN2725250PE: 95.6 }
  for (const symbol of ['NIFTY', 'NIFTY25JAN27FUT'])
    await contracts('ce_pe_vega.js', { ...FRIDAY, symbol, priceOf: (s) => prices[s] ?? null }, async ({ lines }) => {
      const { ivCE, ivPE, strike } = lines()
      assert.equal(strike[1], 25250)
      assert.ok(ivCE[1] > 9 && ivCE[1] < 13, `call volatility ${ivCE[1]} on ${symbol}`)
      assert.ok(Math.abs(ivCE[1] - ivPE[1]) < 2, `call ${ivCE[1]}, put ${ivPE[1]} on ${symbol}`)
    })
})

test('CE/PE Vega asks again for a past day it could not read, and a failed refresh keeps today', { skip }, () =>
  contracts('ce_pe_vega.js', { ...FRIDAY, dates: ['2026-12-31', '2027-01-01'], fails: ['NIFTY05JAN2725000CE'] }, async ({ lines, failing, clock, beat }) => {
    assert.deepEqual(lines().ce, [null, null, null, null, null, null])
    failing.clear()
    await beat()
    assert.equal(lines().ce[0], null, 'asked again at once')
    clock.now += 61_000
    await beat()
    assert.ok(lines().ce.every((v) => v != null))
    failing.add('NIFTY05JAN2725000CE')
    clock.now += 61_000
    await beat()
    assert.ok(lines().ce.every((v) => v != null), 'the failed refresh blanked the line')
  }))

test('CE/PE Vega stands still while its options trade on past the last price of the index', { skip }, () => {
  const second = openOf('2027-01-01') + 60
  const moving = (s, t) => (s === 'NIFTY' ? (t > second ? null : 25263) : s.endsWith('FUT') ? null : 100 + (t - second) / 6)
  return contracts('ce_pe_vega.js', { ...FRIDAY, symbol: 'NIFTY25JAN27FUT', priceOf: moving }, async ({ lines }) => {
    const { ce, pe, cePx } = lines()
    assert.notEqual(ce[1], 0)
    assert.notEqual(cePx[2], cePx[1])
    assert.deepEqual([ce[2], pe[2]], [ce[1], pe[1]])
  })
})

test('the straddle of another index reads its own expiry', () =>
  contracts('atm_straddle_vwap.js', { dates: ['2027-01-22'], now: '2027-01-22T11:00:00+05:30', listed: ['28-JAN-27', '04-FEB-27'], symbol: 'SENSEX', settings: { underlying: 'SENSEX', optionExchange: 'BFO', strikeGap: 100 } }, async ({ asked, lists }) => {
    assert.deepEqual(expiriesIn(asked), ['28JAN27'])
    assert.deepEqual(lists, ['?exchange=BFO&underlying=SENSEX&instrumenttype=options'])
  }))
