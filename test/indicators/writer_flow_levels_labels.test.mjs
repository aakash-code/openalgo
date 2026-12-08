/**
 * Option Levels' words stay clear of its own strike tags.
 *
 *   node --test test/indicators/writer_flow_levels_labels.test.mjs
 *
 * On the 8-Dec-2026 NIFTY one-minute chart the status line "Option levels
 * NIFTY 08DEC26, ..." ran under the 25,900 tag at the bottom right and was cut
 * off, and the gamma flip's price was printed in the tag column and straight
 * over the candles, where it could not be read.
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

const wf = await import(new URL('../../strategies/indicators/writer_flow_live.js', import.meta.url))

const PLOT = 800
const HEIGHT = 400
const CHAR = 6 // the stub measures every character 6 px wide
// The support at 23000 sits at the bottom of the pane, the resistance at 23100 mid-pane.
const priceToY = (p) => 390 - (p - 23000) * 2
const levels = {
  status: 'success',
  underlying: 'NIFTY',
  expiry: '19OCT26',
  minute: '15:40',
  spot: 23050,
  step: 50,
  walls: [
    { strike: 23000, put: 9_000_000, call: 1_000_000, put_change: 500_000, call_change: 0 },
    { strike: 23100, put: 1_000_000, call: 8_000_000, put_change: 0, call_change: 400_000 },
  ],
  // At the resistance tag's height.
  gamma: { flip: 23095, flips: [], epochs: [] },
}

function frame() {
  const texts = []
  const tags = []
  const fills = []
  const noop = () => {}
  const target = {
    measureText: (t) => ({ width: String(t).length * CHAR }),
    fillText: (s, x, y) => texts.push({ s: String(s), x, y }),
    roundRect: (x, y, w, h) => tags.push({ x, y, w, h }),
    fillRect: (x, y, w, h) => fills.push({ x, y, w, h }),
  }
  const c = new Proxy(target, { get: (t, k) => (k in t ? t[k] : noop), set: () => true })
  return { c, texts, tags, fills }
}

const rc = () => ({
  plotWidth: PLOT,
  plotHeight: HEIGHT,
  dpr: 1,
  priceScale: { priceToY },
  timeScale: { barSpacing: 10, indexToX: (i) => i * 10 },
  dataLayer: { timeToIndexFloat: () => 0 },
})

async function drawn() {
  globalThis.document = { hidden: false, addEventListener() {}, removeEventListener() {} }
  globalThis.fetch = async () => ({ json: async () => levels })
  wf.forgetFlowAnswers()
  const descriptors = []
  wf.default({ registerIndicator: (d) => descriptors.push(d), nulls: (a) => a })
  const descriptor = descriptors.find((d) => d.id === 'writer-flow-levels')
  const primitives = []
  const stop = descriptor.attach({
    settings: () => ({}),
    symbol: () => 'NIFTY',
    dataContext: () => ({ symbol: 'NIFTY', exchange: 'NSE_INDEX' }),
    store: {},
    addPrimitive: (p) => primitives.push(p),
    removePrimitive() {},
    requestRecompute() {},
  })
  const until = Date.now() + 3000
  while (Date.now() < until) {
    const f = frame()
    for (const p of primitives) p.draw(f.c, rc())
    if (f.texts.some((t) => t.s.startsWith('Option levels NIFTY'))) return { f, stop }
    await new Promise((r) => setTimeout(r, 20))
  }
  stop()
  throw new Error('the levels never drew')
}

test('the status line and the gamma flip price stay left of the strike tags', async () => {
  const { f, stop } = await drawn()
  try {
    assert.equal(f.tags.length, 2, 'both strike tags should be drawn')
    const tagsLeft = Math.min(...f.tags.map((t) => t.x))
    const status = f.texts.find((t) => t.s.startsWith('Option levels NIFTY'))
    const flip = f.texts.find((t) => t.s.startsWith('Gamma flip'))
    assert.ok(flip, 'no gamma flip price was drawn')
    assert.ok(status.x + status.s.length * CHAR <= tagsLeft, `status line ends at ${status.x + status.s.length * CHAR}, tags start at ${tagsLeft}`)
    assert.ok(flip.x + flip.s.length * CHAR <= tagsLeft, `gamma flip price ends at ${flip.x + flip.s.length * CHAR}, tags start at ${tagsLeft}`)
  } finally {
    stop()
  }
})

test('the gamma flip price is drawn on a background so it reads over candles', async () => {
  const { f, stop } = await drawn()
  try {
    const flip = f.texts.find((t) => t.s.startsWith('Gamma flip'))
    const width = flip.s.length * CHAR
    const under = f.fills.find((r) => r.x <= flip.x && r.x + r.w >= flip.x + width && r.y <= flip.y && r.y + r.h >= flip.y)
    assert.ok(under, `nothing was filled behind "${flip.s}"`)
  } finally {
    stop()
  }
})

test('a series past its close is called expired, and one still trading is not', () => {
  const close = Date.UTC(2026, 11, 8, 10, 0) / 1000 // 8 Dec 15:30 IST
  const body = { expiry: '08DEC26', expiry_close: close }
  assert.equal(wf.expiredNote(body, Date.UTC(2026, 11, 8, 9, 59)), '')
  assert.equal(wf.expiredNote(body, close * 1000), ' (expired)')
  assert.equal(wf.expiredNote(body, Date.UTC(2026, 11, 8, 22, 28)), ' (expired)') // 9 Dec 03:58 IST
  assert.equal(wf.expiredNote({ expiry: '08DEC26' }, Date.UTC(2026, 11, 8, 22, 28)), '')
  assert.equal(wf.expiredNote({ expiry: '08DEC26', expiry_close: null }), '')
})

test('the levels status line says when the series shown has expired', async () => {
  levels.expiry_close = Math.floor(Date.now() / 1000) - 60
  try {
    const { f, stop } = await drawn()
    try {
      const status = f.texts.find((t) => t.s.startsWith('Option levels NIFTY'))
      assert.equal(status.s, 'Option levels NIFTY 19OCT26 (expired), 15:40')
    } finally {
      stop()
    }
  } finally {
    delete levels.expiry_close
  }
})
