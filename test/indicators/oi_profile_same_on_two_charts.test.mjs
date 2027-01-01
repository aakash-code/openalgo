// Two charts of one underlying, zoomed differently, must tell one story.
// Run: node --test test/indicators/oi_profile_same_on_two_charts.test.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

const mod = await import(new URL('../../strategies/indicators/oi_profile_live.js', import.meta.url))
const ATM = 25200
const STRIKES = Array.from({ length: 51 }, (_, i) => ATM - 1250 + i * 50)
const LISTED = ['05-JAN-27', '12-JAN-27', '19-JAN-27', '25-JAN-27', '02-FEB-27']
const FIVE = LISTED.map((e) => e.replace(/-/g, '')).join(',')
const name = (k, side, expiry = '05JAN27') => `NIFTY${expiry}${k}${side}`

let feedLeft

async function twoCharts(body, first = {}, second = {}) {
  const kept = {}
  feedLeft = null
  for (const k of ['document', 'fetch', 'requestAnimationFrame', 'cancelAnimationFrame', 'setInterval', 'clearInterval', 'setTimeout']) kept[k] = globalThis[k]
  const realNow = Date.now
  let clock = realNow()
  const timers = []
  const refreshes = []
  const server = { add: 0, asked: 0 }
  const feed = new Map()
  Object.assign(globalThis, {
    document: { hidden: false, addEventListener() {}, removeEventListener() {} },
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
    // `due` is this timer's own phase, as in a browser where the second chart opens later.
    setInterval: (fn, ms) => timers.push({ fn, ms, due: clock + ms }),
    // The three-minute refresh is run by hand; anything short is real.
    setTimeout: (fn, ms, ...rest) => (ms >= 60_000 ? refreshes.push(fn) : kept.setTimeout(fn, ms, ...rest)),
    clearInterval: (id) => id && (timers[id - 1].fn = null),
    fetch: async (url, asked) => ({
      ok: true, status: 200,
      json: async () => {
        if (String(url).includes('expiries')) return { expiries: LISTED }
        if (String(url).includes('csrf')) return { csrf_token: 't' }
        server.asked++
        const oi = 5_000_000 + server.add
        const legs = (k, side) => JSON.parse(asked.body).expiry_dates.map((e) => ({ symbol: name(k, side, e), oi, base: 4_000_000 }))
        return {
          status: 'success', market_open: true, options_exchange: 'NFO', atm_strike: ATM,
          oi_chain: STRIKES.map((k) => ({
            strike: k, ce_oi: oi, pe_oi: oi, ce_oi_change: 1_000_000 + server.add, pe_oi_change: 1_000_000 + server.add,
            ce_legs: legs(k, 'CE'), pe_legs: legs(k, 'PE'),
          })),
        }
      },
    }),
  })
  Date.now = () => clock
  mod.forgetAnswers()
  const later = (ms) => {
    const end = clock + ms
    for (;;) {
      const next = timers.filter((t) => t.fn && t.due <= end).sort((a, b) => a.due - b.due)[0]
      if (!next) break
      clock = next.due
      next.due += next.ms
      next.fn()
    }
    clock = end
  }
  const open = async (symbol, lo, hi, more = {}) => {
    let study
    let layer
    mod.default({
      registerIndicator: (d) => (study = d), nulls: (a) => a,
      subscribeQuotes: ([{ symbol: s }], cb) => {
        if (!feed.has(s)) feed.set(s, new Set())
        feed.get(s).add(cb)
        return () => feed.get(s).delete(cb)
      },
    })
    const settings = { barWidth: 140, colors: 'calls-red', outline: true, mode: 'both', strikes: '25', expiries: 1, maxPain: true, walls: true, highlightSeconds: 30, refreshSeconds: 180, ...more }
    const stop = study.attach({ settings: () => settings, symbol: () => symbol, addPrimitive: (p) => (layer = p), removePrimitive() {}, requestRecompute() {} })
    await new Promise((r) => setTimeout(r, 40))
    const paint = () => {
      const words = []
      const boxes = []
      const c = new Proxy({ measureText: (t) => ({ width: t.length * 6 }), fillText: (t) => words.push(t), roundRect: (x, y, w, h) => boxes.push({ x, y, w, h }) }, { get: (t, k) => (k in t ? t[k] : () => {}), set: () => true })
      const priceToY = (p) => (600 * (hi - p)) / (hi - lo)
      layer.draw(c, { plotWidth: 800, plotHeight: 600, dpr: 1, hoverId: null, priceScale: { priceToY }, timeScale: {}, dataLayer: {}, theme: {} })
      return {
        amounts: words.filter((w) => /^[CP] [+-][\d.]+[KL]$/.test(w)).sort(),
        // The whole table: it is painted first and ends with the strikes and expiries it covers.
        table: words.slice(0, words.findIndex((w) => w.startsWith('ATM ±')) + 3).join(' ').replace(/Updated [\d:]+/, ''),
        boxes,
      }
    }
    return { paint, stop }
  }
  const tick = (k, side, oi) => {
    for (const cb of [...(feed.get(name(k, side)) ?? [])]) cb({ symbol: name(k, side), data: { oi, oi_updated_at: clock } })
  }
  const charts = []
  try {
    const wide = await open('NIFTY25JAN27FUT', 24750, 25850, first)
    charts.push(wide)
    wide.paint()
    later(700) // the second chart is opened a little later, so it is out of step
    const close = await open('NIFTY', 25010, 25330, second)
    charts.push(close)
    close.paint()
    later(4000)
    wide.paint()
    close.paint()
    for (const k of STRIKES) for (const side of ['CE', 'PE']) tick(k, side, 5_000_000)
    later(4000)
    await body({ wide, close, tick, later, server, refreshes })
  } finally {
    for (const c of charts) c.stop()
    feedLeft = [...feed.values()].reduce((n, s) => n + s.size, 0)
    Date.now = realNow
    Object.assign(globalThis, kept)
  }
}

test('the same strikes carry the same blue amounts at any zoom', () =>
  twoCharts(({ wide, close, tick, later }) => {
    // Far strikes on the wide chart only, bigger than anything near the money.
    for (const k of [25500, 25600, 25700, 25800, 24800, 24850]) tick(k, 'CE', 5_900_000)
    tick(25250, 'PE', 5_355_000)
    tick(25200, 'PE', 5_350_000)
    tick(25200, 'CE', 4_815_000)
    tick(25150, 'PE', 5_179_000)
    tick(25100, 'PE', 5_160_000)
    tick(25250, 'CE', 5_137_000)
    later(2000)
    const want = ['C +1.37L', 'C -1.85L', 'P +1.60L', 'P +1.79L', 'P +3.50L', 'P +3.55L']
    assert.deepEqual(close.paint().amounts, want)
    assert.deepEqual(wide.paint().amounts, want)
  }))

test('no amount covers another on a squeezed chart', () =>
  twoCharts(({ wide, tick, later }) => {
    for (const k of [25150, 25200, 25250]) for (const side of ['CE', 'PE']) tick(k, side, 5_200_000 + k)
    later(2000)
    const { boxes, amounts } = wide.paint()
    assert.equal(amounts.length, 6)
    const blue = boxes.filter((b) => b.h === 14)
    assert.ok(blue.length >= 6)
    for (const a of blue) for (const b of blue)
      assert.ok(a === b || a.x >= b.x + b.w || b.x >= a.x + a.w || a.y >= b.y + b.h || b.y >= a.y + a.h)
  }))

test('the totals count changes at strikes that are off one chart', () =>
  twoCharts(({ wide, close, tick, later }) => {
    tick(25600, 'CE', 5_500_000)
    tick(24000, 'PE', 5_700_000)
    later(2000)
    assert.match(close.paint().table, /Today calls \+5\.15Cr Today puts \+5\.17Cr/)
    assert.equal(wide.paint().table, close.paint().table)
  }))

test('a burst is added up alike on charts opened at different moments', () =>
  twoCharts(({ wide, close, tick, later }) => {
    let oi = 5_000_000
    for (let i = 0; i < 90; i++) {
      tick(25200, 'CE', (oi += 10_000))
      later(700)
      assert.deepEqual(wide.paint().amounts, close.paint().amounts, `step ${i}`)
    }
  }))

test('one chart refreshing brings the other to the same answer without a second request', () =>
  twoCharts(async ({ wide, close, later, server, refreshes }) => {
    later(200_000) // the ticks are now too old to count, so the server's numbers show
    const asked = server.asked
    server.add = 300_000
    const waiting = refreshes.length
    await refreshes.at(-1)()
    later(2000)
    assert.equal(server.asked, asked + 1)
    assert.match(close.paint().table, /calls \+6\.63Cr/)
    assert.equal(wide.paint().table, close.paint().table)
    assert.ok(refreshes.length >= waiting + 2, 'both wait a full beat again')
  }))

test('a chart whose picked expiry has expired shares answers with one on the nearest', () =>
  twoCharts(async ({ wide, close, later, server, refreshes }) => {
    assert.match(wide.paint().table, /29DEC26 no longer trades/)
    later(200_000)
    const asked = server.asked
    server.add = 300_000
    await refreshes.at(-1)()
    later(2000)
    assert.equal(server.asked, asked + 1)
    assert.match(close.paint().table, /calls \+6\.63Cr/)
    assert.match(wide.paint().table, /calls \+6\.63Cr/)
  }, { expiryDate: '29DEC26' }))

test('with five expiries a far strike live on one chart counts on both', () =>
  twoCharts(({ wide, close, tick, later }) => {
    tick(25550, 'CE', 5_900_000) // on the wide chart's screen only
    later(2000)
    assert.match(close.paint().table, /Expiries 5$/)
    assert.equal(wide.paint().table, close.paint().table)
    assert.match(close.paint().table, /Biggest change [\d:]+ 25550 Call \+9\.00L/)
  }, { expiryDate: FIVE }, { expiryDate: FIVE }))

test('a call and a put that both changed are both named on both charts', () =>
  twoCharts(({ wide, close, tick, later }) => {
    tick(25200, 'CE', 5_102_000)
    tick(25200, 'PE', 5_171_000)
    later(2000)
    for (const chart of [wide, close]) assert.deepEqual(chart.paint().amounts, ['C +1.02L', 'P +1.71L'])
  }))

test('closing one chart leaves the other live, and closing both leaves nothing subscribed', async () => {
  await twoCharts(({ wide, close, tick, later }) => {
    wide.stop()
    tick(25250, 'PE', 5_250_000)
    later(2000)
    assert.deepEqual(close.paint().amounts, ['P +2.50L'])
  })
  assert.equal(feedLeft, 0)
})
