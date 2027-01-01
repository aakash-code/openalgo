// OI Profile: a change in open interest is marked, and nothing else is.
// Run: node --test test/indicators/oi_profile_changes.test.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

const FILE = process.env.OI_PROFILE || new URL('../../strategies/indicators/oi_profile_live.js', import.meta.url).href
const mod = await import(FILE)
const { changeMotion, noteChanges } = mod

const row = (strike, ce, pe, tail = '29DEC26') => ({ strike, ce_oi: ce, pe_oi: pe, ce_legs: [{ symbol: `N${tail}${strike}CE` }], pe_legs: [{ symbol: `N${tail}${strike}PE` }] })
const HOLD = 30_000
const seen = (...rows) => {
  const book = new Map()
  noteChanges(book, rows, null, 1000, HOLD)
  return book
}

test('the first answer marks nothing', () => {
  assert.deepEqual(noteChanges(new Map(), [row(100, 5, 6)], null, 1000, HOLD), [])
})

test('added and closed positions are found, the largest first', () => {
  const book = seen(row(100, 500, 600), row(150, 10, 10))
  const found = noteChanges(book, [row(100, 520, 600), row(150, 10, -70 + 10)], null, 2000, HOLD)
  assert.deepEqual(found, [{ strike: 150, side: 'pe', by: -70 }, { strike: 100, side: 'ce', by: 20 }])
})

test('a number that moved with no news from the feed is taken over silently', () => {
  const book = seen(row(100, 500, 600))
  assert.deepEqual(noteChanges(book, [row(100, 480, 600)], new Set(), 2000, HOLD), [])
  assert.deepEqual(noteChanges(book, [row(100, 480, 600)], null, 3000, HOLD), [])
  assert.equal(noteChanges(book, [row(100, 490, 600)], new Set(['N29DEC26100CE']), 4000, HOLD)[0].by, 10)
})

test('the next expiry on the same strike is not a change', () => {
  const book = seen(row(100, 500, 600))
  assert.deepEqual(noteChanges(book, [row(100, 90, 80, '05JAN27')], null, 2000, HOLD), [])
})

test('changes close together add up, and a later one starts afresh', () => {
  const book = seen(row(100, 500, 600))
  noteChanges(book, [row(100, 510, 600)], null, 2000, HOLD)
  assert.equal(noteChanges(book, [row(100, 525, 600)], null, 9000, HOLD)[0].by, 25)
  assert.equal(noteChanges(book, [row(100, 530, 600)], null, 2000 + HOLD, HOLD)[0].by, 5)
})

test('strikes no longer fetched are forgotten', () => {
  const book = seen(row(100, 1, 1), row(150, 1, 1))
  noteChanges(book, [row(150, 1, 1)], null, 2000, HOLD)
  assert.deepEqual([...book.keys()], ['150|ce', '150|pe'])
})

test('the bar slides, blinks and settles; not for those who ask for less motion', () => {
  assert.equal(changeMotion({ at: 1000 }, 1000).slid, 0)
  assert.equal(changeMotion({ at: 1000 }, 1700).slid, 1)
  assert.ok(changeMotion({ at: 1000 }, 1400).blink > 0.9)
  assert.deepEqual(changeMotion({ at: 1000 }, 5000), { slid: 1, blink: 0 })
  assert.deepEqual(changeMotion({ at: 1000 }, 1100, true), { slid: 1, blink: 0 })
})

async function running(extra, body) {
  const kept = { document: globalThis.document, fetch: globalThis.fetch, raf: globalThis.requestAnimationFrame, caf: globalThis.cancelAnimationFrame, setInterval: globalThis.setInterval }
  const beats = []
  globalThis.document = { hidden: false, addEventListener() {}, removeEventListener() {} }
  globalThis.requestAnimationFrame = () => 1
  globalThis.cancelAnimationFrame = () => {}
  globalThis.setInterval = (fn, ms) => (beats.push([ms, fn]), 0)
  globalThis.fetch = async (url) => ({
    ok: true, status: 200,
    json: async () => String(url).includes('expiries') ? { expiries: ['29-DEC-26'] } : String(url).includes('csrf') ? { csrf_token: 't' }
      : { status: 'success', market_open: true, options_exchange: 'NFO', atm_strike: 25000, oi_chain: [{ ...row(25000, 8_000_000, 6_000_000), ce_oi_change: 0, pe_oi_change: 0 }] },
  })
  mod.forgetAnswers()
  let study
  let tick
  let layer
  mod.default({ registerIndicator: (d) => (study = d), nulls: (a) => a, subscribeQuotes: (_s, cb) => ((tick = cb), () => {}) })
  const settings = { barWidth: 140, colors: 'calls-red', outline: false, mode: 'oi', strikes: 5, expiries: 1, maxPain: false, walls: false, ...extra }
  const stop = study.attach({ settings: () => settings, symbol: () => 'NIFTY', addPrimitive: (p) => (layer = p), removePrimitive() {}, requestRecompute() {} })
  await new Promise((r) => setTimeout(r, 40))
  const paint = () => {
    const words = []
    const filled = []
    const boxes = []
    let style
    let base
    const c = new Proxy({ measureText: (t) => ({ width: t.length * 6 }), fillText: (t, x, y) => (words.push(t), boxes.push({ t, x, y: base === 'middle' ? y - 6 : y, w: t.length * 6, h: 12 })), fillRect: (...r) => filled.push([style, ...r]) }, { get: (t, k) => (k in t ? t[k] : () => {}), set: (_t, k, v) => (k === 'fillStyle' && (style = v), k === 'textBaseline' && (base = v), true) })
    layer.draw(c, { plotWidth: 800, plotHeight: 400, dpr: 1, hoverId: null, priceScale: { priceToY: () => 200 }, timeScale: {}, dataLayer: {}, theme: {} })
    return { words, boxes, blue: filled.filter((f) => f[0] === '#3b82f6') }
  }
  const oi = (value, more) => {
    tick({ symbol: 'N29DEC2625000CE', exchange: 'NFO', data: { oi: value, ...more } })
    beats.find(([ms]) => ms === 2000)[1]()
  }
  try {
    await body({ paint, oi })
  } finally {
    stop()
    Object.assign(globalThis, { document: kept.document, fetch: kept.fetch, requestAnimationFrame: kept.raf, cancelAnimationFrame: kept.caf, setInterval: kept.setInterval })
  }
}

test('on the chart: the changed part in blue, its amount, and a line that stays', () =>
  running({}, ({ paint, oi }) => {
    oi(8_010_000) // brings the polled number up to date
    assert.equal(paint().blue.length, 0)
    oi(8_130_000)
    const got = paint()
    assert.equal(got.blue.length, 1)
    assert.ok(got.blue[0][3] >= 4)
    assert.ok(got.words.includes('C +1.20L'))
    assert.match(got.words.join(' | '), /Biggest change \| \d{2}:\d{2} \| 25000 Call \| \+1\.20L/)
  }))

test('a blue amount covers no level name when all three levels share its strike', () =>
  running({ walls: true, maxPain: true }, ({ paint, oi }) => {
    oi(8_010_000)
    oi(8_130_000)
    const boxes = paint().boxes.filter((b) => /^(Support|Resistance|Max Pain) 25000|^C \+1\.20L$/.test(b.t))
    assert.deepEqual(boxes.map((b) => b.t.split(' 25000')[0]).sort(), ['C +1.20L', 'Max Pain', 'Resistance', 'Support'])
    for (const a of boxes) for (const b of boxes) {
      const over = a !== b && a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
      assert.ok(!over, `${a.t} covers ${b.t}`)
    }
  }))

test('a change made while the tab is hidden is shown when the trader is back', () =>
  running({}, ({ paint, oi }) => {
    oi(8_000_000)
    globalThis.document.hidden = true
    oi(8_200_000)
    assert.equal(paint().blue.length, 0)
    globalThis.document.hidden = false
    oi(8_200_001)
    assert.equal(paint().blue.length, 1)
  }))

test('switched off, nothing is marked', () =>
  running({ highlight: false }, ({ paint, oi }) => {
    oi(8_000_000)
    oi(8_200_000)
    const got = paint()
    assert.equal(got.blue.length, 0)
    assert.ok(!got.words.some((w) => w.includes('Biggest')))
  }))

test('on the chart: a contract not traded yet shows its close, and its first trade is a change', () =>
  running({}, ({ paint, oi }) => {
    // Until then the feed repeats the last figure it carried, which can miss the close.
    oi(8_130_000, { last_trade_time: Date.now() - 48 * 3_600_000 })
    assert.equal(paint().blue.length, 0)
    oi(8_130_000, { last_trade_time: Date.now() + 1000 })
    const got = paint()
    assert.equal(got.blue.length, 1)
    assert.ok(got.words.includes('C +1.30L'), got.words.join(' | '))
  }))
