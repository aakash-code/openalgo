/**
 * OI Profile's information table and the names beside its bars, as they are painted.
 *
 *   node --test test/indicators/oi_profile_table.test.mjs
 *
 * It was one line of text across the top of the chart: it printed over the lot size and the
 * study names and ran off the pane, and the name of max pain sat on the change bars.
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

const FILE = process.env.OI_PROFILE || new URL('../../strategies/indicators/oi_profile_live.js', import.meta.url).href
const mod = await import(FILE)

const PLACES = ['top', 'middle', 'bottom'].flatMap((row) => ['left', 'center', 'right'].map((side) => `${row}-${side}`))
const EXPIRIES = ['05JAN27', '12JAN27']
const STRIKES = Array.from({ length: 21 }, (_, i) => 24500 + i * 50) // 25000 in the middle
const PLATE = '#171717'
const BLUE = '#3b82f6'
const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h

const chain = () =>
  STRIKES.map((strike) => {
    // Support at 24900, resistance at 25100, max pain at 25000.
    const ce = strike === 25100 ? 9_000_000 : 2_000_000
    const pe = strike === 24900 ? 9_000_000 : 2_000_000
    const legs = (side, oi) => EXPIRIES.map((e) => ({ symbol: `NIFTY${e}${strike}${side}`, oi: oi / 2, base: oi / 2 - 250_000 }))
    return { strike, ce_oi: ce, pe_oi: pe, ce_oi_change: 500_000, pe_oi_change: 500_000, ce_legs: legs('CE', ce), pe_legs: legs('PE', pe) }
  })

/** Run `body` on an attached study; `paint(pane)` gives one frame's table, bars, names and amounts. */
async function onChart(settings, body, answer) {
  const names = ['document', 'fetch', 'requestAnimationFrame', 'cancelAnimationFrame', 'setInterval', 'clearInterval']
  const kept = Object.fromEntries(names.map((n) => [n, globalThis[n]]))
  const beats = []
  const realNow = Date.now
  let passed = 0
  Date.now = () => realNow() + passed
  Object.assign(globalThis, {
    document: { hidden: false, addEventListener() {}, removeEventListener() {} },
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
    setInterval: (fn, ms) => beats.push({ fn, ms }),
    clearInterval() {},
    fetch: async (url) => {
      if (String(url).includes('expiries')) return { ok: true, status: 200, json: async () => ({ expiries: ['05-JAN-27', '12-JAN-27'] }) }
      if (String(url).includes('csrf')) return { ok: true, status: 200, json: async () => ({ csrf_token: 't' }) }
      const given = answer?.()
      if (given) return given
      return { ok: true, status: 200, json: async () => ({ status: 'success', market_open: true, options_exchange: 'NFO', atm_strike: 25000, oi_chain: chain() }) }
    },
  })
  mod.forgetAnswers()
  let study
  let layer
  const ticks = new Map()
  mod.default({
    registerIndicator: (d) => (study = d), nulls: (a) => a,
    subscribeQuotes: (list, onTick) => (list.forEach((q) => ticks.set(q.symbol, onTick)), () => {}),
  })
  const live = { barWidth: 140, colors: 'calls-red', outline: true, mode: 'both', strikes: '25', expiries: 1, expiryDate: EXPIRIES.join(), maxPain: true, walls: true, highlightSeconds: 30, ...settings }
  const stop = study.attach({ settings: () => live, symbol: () => 'NIFTY', timezone: () => 'Asia/Kolkata', addPrimitive: (p) => (layer = p), removePrimitive() {}, requestRecompute() {} })
  await new Promise((r) => setTimeout(r, 40))
  const paint = ({ width = 1400, height = 600, gap = 60, hover = null } = {}) => {
    const plates = []
    const words = []
    const bars = []
    const now = {}
    let box = null
    const wide = (t) => t.length * 6
    const c = new Proxy(
      {
        measureText: (t) => ({ width: wide(t) }),
        roundRect: (x, y, w, h) => (box = { x, y, w, h }),
        beginPath: () => (box = null),
        fill: () => box && plates.push({ ...box, color: now.fillStyle }),
        fillRect: (x, y, w, h) => bars.push({ x, y, w, h, color: now.fillStyle }),
        fillText: (t, x, y) => words.push({ t, x, y: now.textBaseline === 'middle' ? y - 6 : y, w: wide(t), h: 12, color: now.fillStyle }),
      },
      { get: (t, k) => (k in t ? t[k] : () => {}), set: (_t, k, v) => ((now[k] = v), true) },
    )
    layer.draw(c, { plotWidth: width, plotHeight: height, dpr: 1, hoverId: hover, priceScale: { priceToY: (p) => height / 2 - ((p - 25000) / 50) * gap }, timeScale: {}, dataLayer: {}, theme: {} })
    const table = plates.find((p) => p.color === PLATE) ?? null
    const inside = (w) => table && w.x >= table.x && w.x + w.w <= table.x + table.w && w.y >= table.y - 2 && w.y < table.y + table.h
    const cells = words.filter(inside)
    const rows = [...new Set(cells.map((w) => w.y))].map((y) => cells.filter((w) => w.y === y).map((w) => w.t))
    const outside = words.filter((w) => !inside(w))
    return {
      table, rows, cells,
      text: rows.map((r) => r.join(': ')).join(' | '),
      names: outside.filter((w) => /^(Support|Resistance|Max Pain) /.test(w.t)),
      columns: outside.filter((w) => /^(Change in OI|Open Interest)$/.test(w.t)),
      amounts: outside.filter((w) => /^[CP] [+-]/.test(w.t)),
      chips: plates.filter((p) => p.color === BLUE),
      // A bar fills its half of a row; rules, marks and backings are other heights.
      bars: bars.filter((b) => b.x >= width - 294 - 0.01 && ['#ef4444', '#22c55e'].includes(b.color)),
    }
  }
  const tick = (strike, side, oi) => {
    for (const e of EXPIRIES) ticks.get(`NIFTY${e}${strike}${side}`)?.({ symbol: `NIFTY${e}${strike}${side}`, data: { oi, oi_updated_at: Date.now() } })
    beats.find((b) => b.ms === 2000).fn()
    passed += 3000 // the bar has slid to its new size
  }
  try {
    await body({ paint, tick, layer })
  } finally {
    stop()
    Date.now = realNow
    Object.assign(globalThis, kept)
  }
}

test('each figure has a row of its own, its name on the left and its value on the right', () =>
  onChart({}, ({ paint, tick }) => {
    paint()
    tick(25000, 'CE', 1_000_000)
    tick(25000, 'CE', 1_060_000)
    const { table, rows, cells } = paint()
    const clock = rows[0][1].replace('Updated ', '')
    assert.match(clock, /^\d{2}:\d{2}$/)
    assert.deepEqual(rows, [
      ['OI Profile', `Updated ${clock}`],
      ['PCR', '1.00'],
      ['Today calls', '+1.06Cr'],
      ['Today puts', '+1.05Cr'],
      ['Change PCR', '0.99'],
      ['Support', '24900'],
      ['Resistance', '25100'],
      ['Max Pain', '25000 (05JAN27)'],
      ['Biggest change', rows[8][1]],
      ['25000 Call', '+1.20L'],
      ['Strikes', 'ATM ±25'],
      ['Expiries', '2'],
    ])
    assert.match(rows[8][1], /^\d{2}:\d{2}$/)
    for (const [name, value] of rows) {
      assert.equal(cells.find((c) => c.t === name).x, table.x + 7, name)
      const right = cells.find((c) => c.t === value && c.x > table.x + 7)
      assert.equal(right.x + right.w, table.x + table.w - 7, value)
    }
    const colour = (t) => cells.find((c) => c.t === t).color
    assert.deepEqual([colour('25100'), colour('24900'), colour('25000 (05JAN27)'), colour('+1.20L')], ['#ef4444', '#22c55e', '#eab308', BLUE])
  }))

test('in every place the table, the bars, the names and the amounts keep off one another', async () => {
  let checked = 0
  for (const tablePosition of PLACES)
    await onChart({ tablePosition }, ({ paint, tick, layer }) => {
      layer.legendBottom = () => 134 // three studies
      paint()
      for (const strike of [24900, 25000, 25100]) for (const side of ['CE', 'PE']) tick(strike, side, 1_000_000)
      for (const strike of [24900, 25000, 25100]) for (const side of ['CE', 'PE']) tick(strike, side, 1_400_000)
      for (const pane of [{ width: 680 }, { width: 1400 }, { width: 680, height: 420, gap: 90 }, { width: 680, gap: 26 }]) {
        const f = paint(pane)
        const where = `${tablePosition} at ${JSON.stringify(pane)}`
        assert.ok(f.table, where)
        assert.ok(f.table.y >= (f.table.x < 720 ? 134 : 30), `${where}: over the chart's rows`)
        assert.ok(f.columns.length === 2 && f.amounts.length >= 2 && f.bars.length >= 4, where)
        assert.ok(f.names.length >= 1 || pane.gap === 26, where)
        for (const thing of [...f.names, ...f.columns, ...f.bars, ...f.amounts]) assert.ok(!hit(f.table, thing), `${where}: the table covers ${thing.t ?? 'a bar'}`)
        for (const name of pane.gap === 26 ? f.names : [...f.names, ...f.columns]) for (const bar of f.bars) assert.ok(!hit(name, bar), `${where}: ${name.t} covers a bar`)
        for (const amount of f.amounts) {
          for (const word of [...f.names, ...f.columns]) assert.ok(!hit(amount, word), `${where}: ${amount.t} covers ${word.t}`)
          assert.ok(amount.x > f.table.x + f.table.w, `${where}: ${amount.t} is cut off from its bar by the table`)
        }
        checked++
      }
    })
  assert.equal(checked, 36)
})

test('zoomed out the lines stay and the table names them; with the table off the names are beside the bars', async () => {
  await onChart({}, ({ paint }) => {
    const near = paint({ gap: 60 })
    assert.deepEqual(near.names.map((n) => n.t).sort(), ['Max Pain 25000 (05JAN27)', 'Resistance 25100', 'Support 24900'])
    const far = paint({ gap: 9 })
    assert.deepEqual(far.names, [])
    assert.match(far.text, /Support: 24900 \| Resistance: 25100 \| Max Pain: 25000 \(05JAN27\)/)
  })
  await onChart({ statusLine: false }, ({ paint }) => {
    const far = paint({ gap: 9 })
    assert.equal(far.table, null)
    assert.equal(far.names.length, 3)
    assert.ok(far.names.every((n) => n.x + n.w <= 1400 - 294))
  })
})

test('the table keeps its width while its figures change', () =>
  onChart({ tablePosition: 'middle-right', expiryDate: '05JAN27' }, ({ paint, tick }) => {
    const first = paint().table
    tick(25000, 'CE', 1_000_000)
    tick(25000, 'CE', 100_000_000)
    const wide = paint().table
    assert.ok(wide.w >= first.w)
    tick(25000, 'CE', 100_000_010)
    assert.deepEqual(paint().table, wide)
  }))

test('a narrow pane keeps an amount beside its bar instead of pushing it off the chart', () =>
  onChart({ tablePosition: 'middle-left' }, ({ paint, tick }) => {
    paint({ width: 420, gap: 90 })
    tick(25000, 'PE', 1_000_000)
    tick(25000, 'PE', 1_900_000)
    const f = paint({ width: 420, gap: 90 })
    const chip = f.chips[0]
    // The put's change bar is the widest, so its tip is the left end of the change column.
    const tip = Math.min(...f.bars.map((b) => b.x))
    assert.equal(f.chips.length, 1)
    assert.ok(chip.x < f.table.x + f.table.w, 'the pane has room for both, so this proves nothing')
    assert.equal(Math.round(tip - chip.x - chip.w), 4)
  }))

test("an amount on the row of the columns' names steps left of them", () =>
  onChart({ tablePosition: 'top-left' }, ({ paint, tick }) => {
    const pane = { height: 300, gap: 26 } // 24750 is the row at the foot
    paint(pane)
    for (const oi of [1_000_000, 1_400_000]) tick(24750, 'PE', oi)
    for (const oi of [1_000_000, 9_000_000]) tick(25000, 'CE', oi) // leaves the first a short bar, beside its name
    const f = paint(pane)
    const name = f.columns.find((c) => c.t === 'Change in OI')
    assert.equal(f.chips.length, 2)
    const chip = f.chips.find((c) => c.y < name.y + name.h && name.y < c.y + c.h)
    assert.ok(chip, 'they are on different rows, so this proves nothing')
    assert.ok(chip.x + chip.w <= name.x, 'the amount covers the name')
  }))

test('what went wrong is a sentence inside the table, and a chart with no answer yet has one too', () =>
  onChart({}, async ({ paint }) => {
    const { table, rows, text, cells } = paint({ width: 680 })
    assert.match(text.replaceAll(' | ', ' '), /^OI Profile.* Could not load NIFTY; retrying\.$/)
    assert.equal(rows.length, 3, 'the title and two lines')
    for (const c of cells) assert.ok(c.x + c.w <= table.x + table.w, c.t)
  }, () => ({ ok: false, status: 500, json: async () => ({}) })))

test('switched off, there is no table', () =>
  onChart({ statusLine: false }, ({ paint }) => {
    const { table, names } = paint()
    assert.equal(table, null)
    assert.equal(names.length, 3)
  }))
