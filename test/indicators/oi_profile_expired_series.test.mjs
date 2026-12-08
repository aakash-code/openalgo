/**
 * The OI Profile skips an option series that has already expired.
 *
 *   node --test test/indicators/oi_profile_expired_series.test.mjs
 *
 * The symbol master keeps a series until the next morning's download, so at
 * 03:47 on 9-Dec-2026 the expiry list still began with 08-DEC-26, which stopped
 * trading at 15:30 the day before, and the chart drew that dead series' walls.
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

const oi = await import(new URL('../../strategies/indicators/oi_profile_live.js', import.meta.url))

const LIST = ['08-DEC-26', '15-DEC-26', '22-DEC-26']
// Epoch milliseconds of an IST wall-clock time.
const ist = (y, mo, d, h, mi) => Date.UTC(y, mo - 1, d, h, mi) - 19800 * 1000

test('the morning after expiry, the next series comes first', () => {
  assert.deepEqual(oi.liveExpiries(LIST, 'NFO', ist(2026, 12, 9, 3, 47)), ['15-DEC-26', '22-DEC-26'])
})

test('from 7-Dec-2026 an expiring index series stops at 15:30', () => {
  // SEBI's circular of 15-Oct-2026: NIFTY 08DEC26 stopped trading at 15:30.
  assert.deepEqual(oi.liveExpiries(LIST, 'NFO', ist(2026, 12, 8, 15, 29), 'NIFTY'), LIST)
  assert.deepEqual(oi.liveExpiries(LIST, 'NFO', ist(2026, 12, 8, 15, 31), 'NIFTY'), ['15-DEC-26', '22-DEC-26'])
  assert.deepEqual(oi.liveExpiries(LIST, 'BFO', ist(2026, 12, 8, 15, 31), 'SENSEX'), ['15-DEC-26', '22-DEC-26'])
})

test('an expiring stock series trades on to 15:45', () => {
  assert.deepEqual(oi.liveExpiries(LIST, 'NFO', ist(2026, 12, 8, 15, 44), 'RELIANCE'), LIST)
  assert.deepEqual(oi.liveExpiries(LIST, 'NFO', ist(2026, 12, 8, 15, 46), 'RELIANCE'), ['15-DEC-26', '22-DEC-26'])
})

test('between 3-Aug and 6-Dec-2026 an expiring series traded to 15:40', () => {
  // NIFTY 01DEC26 traded every minute to 15:39 on its expiry day.
  const dec1 = ['01-DEC-26', '08-DEC-26']
  assert.deepEqual(oi.liveExpiries(dec1, 'NFO', ist(2026, 12, 1, 15, 39), 'NIFTY'), dec1)
  assert.deepEqual(oi.liveExpiries(dec1, 'NFO', ist(2026, 12, 1, 15, 41), 'NIFTY'), ['08-DEC-26'])
})

test('MCX options trade into the evening session', () => {
  assert.deepEqual(oi.liveExpiries(LIST, 'MCX', ist(2026, 12, 8, 20, 0)), LIST)
  assert.deepEqual(oi.liveExpiries(LIST, 'MCX', ist(2026, 12, 9, 0, 1)), ['15-DEC-26', '22-DEC-26'])
})

test('a list with nothing later is left as it is', () => {
  assert.deepEqual(oi.liveExpiries(['22-SEP-26'], 'NFO', ist(2026, 12, 9, 10, 0)), ['22-SEP-26'])
})

// Attaches the profile to `symbol` at `now` and returns the expiries it asked
// the server for.
async function askedExpiries(symbol, list, now) {
  globalThis.document = { hidden: false, addEventListener() {}, removeEventListener() {} }
  const asked = []
  const realNow = Date.now
  Date.now = () => now
  globalThis.fetch = async (url, opts) => {
    if (String(url).includes('/search/api/expiries'))
      return { ok: true, json: async () => ({ expiries: list }) }
    if (String(url).includes('csrf')) return { ok: true, json: async () => ({ csrf_token: 't' }) }
    if (opts?.body) asked.push(JSON.parse(opts.body))
    return { ok: true, status: 200, json: async () => ({ status: 'success', market_open: false, oi_chain: [] }) }
  }
  let descriptor
  oi.default({ registerIndicator: (d) => { descriptor = d }, nulls: (a) => a })
  const settings = { barWidth: 140, colors: 'calls-red', maxPain: false, outline: false, mode: 'oi', strikes: 5, expiries: 1 }
  const teardown = descriptor.attach({
    settings: () => settings,
    symbol: () => symbol,
    addPrimitive() {},
    removePrimitive() {},
    requestRecompute() {},
  })
  await new Promise((r) => setTimeout(r, 60))
  teardown?.()
  Date.now = realNow
  return asked.flatMap((b) => b.expiry_dates ?? [b.expiry_date]).filter(Boolean)
}

test('the profile asks the server for the series still trading', async () => {
  const expiries = await askedExpiries('NIFTY', LIST, ist(2026, 12, 9, 3, 47))
  assert.ok(expiries.length > 0, 'the profile asked for a chain')
  assert.ok(!expiries.includes('08DEC26'), `asked for ${expiries.join(', ')}`)
  assert.equal(expiries[0], '15DEC26')
})

test('a stock chart keeps its expiring series to 15:45', async () => {
  const expiries = await askedExpiries('RELIANCE', ['29-DEC-26', '26-JAN-27'], ist(2026, 12, 29, 15, 35))
  assert.equal(expiries[0], '29DEC26', `asked for ${expiries.join(', ')}`)
})
