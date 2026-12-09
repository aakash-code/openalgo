/**
 * The OI Profile on a saved Expiry Used that has stopped trading, and on an
 * expression chart.
 *
 *   node --test test/indicators/oi_profile_picked_expiry.test.mjs
 *
 * On 9-Dec-2026 charts saved with Expiry Used 08DEC26 kept asking for that
 * settled series (for NIFTY, and for BHEL, which never had it), and a straddle
 * charted as an expression asked for the underlying "NFONIFTY15DEC2625950":
 * a broker call each refresh and a profile of nothing.
 */
import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'

const indicator = await import(new URL('../../strategies/indicators/oi_profile_live.js', import.meta.url))
beforeEach(() => indicator.forgetAnswers())

test('a picked series that no longer trades gives way to the nearest listed one', () => {
  assert.deepEqual(indicator.pickedExpiries(['08DEC26'], ['15DEC26', '22DEC26'], 1), {
    expiries: ['15DEC26'],
    dropped: ['08DEC26'],
  })
  assert.deepEqual(indicator.pickedExpiries(['08DEC26'], ['15DEC26', '22DEC26'], 2), {
    expiries: ['15DEC26', '22DEC26'],
    dropped: ['08DEC26'],
  })
})

test('a pick that still trades is kept, and only the dead part of a list is dropped', () => {
  assert.deepEqual(indicator.pickedExpiries(['22DEC26'], ['15DEC26', '22DEC26'], 1), { expiries: ['22DEC26'], dropped: [] })
  assert.deepEqual(indicator.pickedExpiries(['08DEC26', '22DEC26'], ['15DEC26', '22DEC26'], 1), {
    expiries: ['22DEC26'],
    dropped: ['08DEC26'],
  })
})

test('when the expiry lookup failed the pick is used as it is', () => {
  assert.deepEqual(indicator.pickedExpiries(['08DEC26'], null, 1), { expiries: ['08DEC26'], dropped: [] })
  assert.deepEqual(indicator.pickedExpiries(['08DEC26'], [], 1), { expiries: ['08DEC26'], dropped: [] })
})

test('an expression chart is read as its first leg', () => {
  assert.equal(indicator.firstLeg('NFO:NIFTY15DEC2625950CE+NFO:NIFTY15DEC2625950PE'), 'NIFTY15DEC2625950CE')
  assert.equal(indicator.firstLeg('NFO:NIFTY15DEC2625950CE-NFO:NIFTY15DEC2625950PE'), 'NIFTY15DEC2625950CE')
  assert.equal(indicator.firstLeg('2*NFO:BANKNIFTY29DEC2664000PE'), 'BANKNIFTY29DEC2664000PE')
  assert.equal(indicator.resolveUnderlying({}, 'NFO:NIFTY15DEC2625950CE+NFO:NIFTY15DEC2625950PE'), 'NIFTY')
  assert.equal(indicator.resolveUnderlying({}, 'NFO:NIFTY15DEC2625950'), 'NIFTY15DEC2625950')
})

test('a plain symbol keeps its own name, hyphen and ampersand included', () => {
  assert.equal(indicator.firstLeg('BAJAJ-AUTO'), 'BAJAJ-AUTO')
  assert.equal(indicator.resolveUnderlying({}, 'BAJAJ-AUTO'), 'BAJAJ-AUTO')
  assert.equal(indicator.resolveUnderlying({}, 'M&M'), 'M&M')
  assert.equal(indicator.resolveUnderlying({}, 'NIFTY15DEC2625950CE'), 'NIFTY')
  assert.equal(indicator.resolveUnderlying({ underlying: 'banknifty' }, 'NFO:NIFTY15DEC2625950CE'), 'BANKNIFTY')
})

const ok = (body) => ({ ok: true, status: 200, json: async () => body })
const CHAIN = [{ strike: 25950, ce_oi: 1_000_000, pe_oi: 1_200_000, ce_legs: [], pe_legs: [] }]

function attach(settings, fetchImpl) {
  globalThis.document = { hidden: false, addEventListener() {}, removeEventListener() {} }
  globalThis.fetch = fetchImpl
  let descriptor
  indicator.default({ registerIndicator: (d) => { descriptor = d }, nulls: (a) => a })
  let primitive
  const teardown = descriptor.attach({
    settings: () => ({ barWidth: 140, maxPain: false, strikes: 5, expiries: 1, mode: 'oi', outline: false, ...settings }),
    symbol: () => 'NIFTY',
    timezone: () => 'Asia/Kolkata',
    addPrimitive: (p) => { primitive = p },
    removePrimitive() {},
    requestRecompute() {},
  })
  const texts = () => {
    const out = []
    const noop = () => {}
    const canvas = new Proxy(
      { measureText: (t) => ({ width: t.length * 6 }), fillText: (t) => out.push(t), fillRect: noop },
      { get: (t, k) => (k in t ? t[k] : noop), set: () => true }
    )
    primitive.draw(canvas, { plotWidth: 800, plotHeight: 400, dpr: 1, hoverId: null, priceScale: { priceToY: (p) => 400 - (p - 25700) / 2 } })
    return out
  }
  return { teardown, texts }
}

const waitFor = async (check, what) => {
  const until = Date.now() + 3000
  while (!check()) {
    if (Date.now() > until) throw new Error(`timed out waiting for ${what}`)
    await new Promise((r) => setTimeout(r, 20))
  }
}

for (const [listed, asked, note] of [
  [['15-DEC-26', '22-DEC-26'], '15DEC26', 'Expiry Used 08DEC26 no longer trades; showing 15DEC26'],
  [['15-DEC-26', '22-DEC-26'], '22DEC26', null],
]) {
  const pick = asked === '22DEC26' ? '22DEC26' : '08DEC26'
  test(`Expiry Used ${pick} with ${listed.join(', ')} listed asks for ${asked}`, async () => {
    const asks = []
    const h = attach({ expiryDate: pick }, async (url, opts) => {
      if (String(url).includes('/search/api/expiries')) return ok({ expiries: listed })
      if (String(url).includes('csrf')) return ok({ csrf_token: 't' })
      if (String(url).includes('/oiprofile/api/profile-data')) {
        asks.push(JSON.parse(opts.body).expiry_date)
        return ok({ status: 'success', market_open: true, oi_chain: CHAIN })
      }
      return ok({})
    })
    try {
      await waitFor(() => asks.length > 0, 'the profile request')
      assert.equal(asks[0], asked)
      await waitFor(() => h.texts().some((t) => t.startsWith('OI Profile: Updated')), 'the status line')
      const status = h.texts().find((t) => t.startsWith('OI Profile: Updated'))
      if (note) assert.ok(status.includes(note), status)
      else assert.ok(!status.includes('no longer trades'), status)
    } finally {
      h.teardown?.()
    }
  })
}
