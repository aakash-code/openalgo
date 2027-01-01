// OI Profile: where the names of support, resistance and max pain, the names of the two columns
// and the information table go. None may cover a bar, another name or the chart's own text.
// Run: node --test test/indicators/oi_profile_labels.test.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

const FILE = process.env.OI_PROFILE || new URL('../../strategies/indicators/oi_profile_live.js', import.meta.url).href
const { captionTop, clearOf, placeLabels, tableSpot } = await import(FILE)

const LEFT = 1000
const RIGHT = 1140
const HEIGHT = 600
const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
const names = (support, resistance, pain) => [
  { y: support, w: 86, above: false },
  { y: resistance, w: 100, above: false },
  { y: pain, w: 90, above: true },
]
const place = (ys, more) =>
  placeLabels(names(...ys), { left: LEFT, right: RIGHT, height: HEIGHT, half: 10, rows: [...new Set(ys)], taken: [], beside: LEFT, ...more })

test('a name goes under its put bar or over its call bar, at the start of the bars', () => {
  assert.deepEqual(place([500, 100, 300]), [
    { x: 1000, y: 512, w: 86, h: 12 },
    { x: 1000, y: 112, w: 100, h: 12 },
    { x: 1000, y: 276, w: 90, h: 12 },
  ])
})

test('at the edge of the pane a name takes the side that is on screen', () => {
  const [support, resistance, pain] = place([595, 5, 5])
  assert.equal(support.y, 571, 'over the lowest strike')
  assert.equal(resistance.y, 17, 'under the highest')
  assert.equal(pain.y, 31, 'and max pain a line below that name')
})

test('all three on one strike: two under the bars, max pain over them', () => {
  assert.deepEqual(place([300, 300, 300]), [
    { x: 1000, y: 312, w: 86, h: 12 },
    { x: 1000, y: 326, w: 100, h: 12 },
    { x: 1000, y: 276, w: 90, h: 12 },
  ])
})

test('at every spacing and on any strikes, no name covers a bar or another name, or passes a strike', () => {
  let beside = 0
  let atBars = 0
  for (let gap = 4; gap <= 64; gap += 3) {
    const half = Math.min(10, gap / 2)
    const rows = Array.from({ length: 7 }, (_, i) => 300 + (i - 3) * gap)
    for (const s of rows)
      for (const r of rows)
        for (const m of rows) {
          const boxes = place([s, r, m], { half, rows })
          boxes.forEach((b, i) => {
            const own = [s, r, m][i]
            for (const y of rows) {
              assert.ok(!hit(b, { x: LEFT, y: y - half, w: RIGHT - LEFT, h: half * 2 }), `bar at gap ${gap}, ${[s, r, m]}`)
              assert.ok((y <= own || y > b.y) && (y >= own || y < b.y + b.h), `past a strike at gap ${gap}, ${[s, r, m]}`)
            }
            boxes.forEach((o, j) => i < j && assert.ok(!hit(b, o), `names at gap ${gap}, ${[s, r, m]}`))
            if (b.x < LEFT) beside++
            else atBars++
          })
        }
  }
  assert.ok(beside > 1000 && atBars > 1000, `${beside} beside the bars, ${atBars} over or under one`)
})

test('with the strikes too close together the table names the levels', () => {
  const rows = [282, 288, 294, 300, 306, 312]
  assert.deepEqual(place([288, 300, 306], { half: 3, rows, beside: null }), [null, null, null])
  // The table switched off: beside the bars, left of what another study holds there.
  const aside = place([288, 300, 306], { half: 3, rows, beside: 900 })
  assert.deepEqual(aside, [
    { x: 808, y: 282, w: 86, h: 12 },
    { x: 794, y: 294, w: 100, h: 12 },
    { x: 698, y: 300, w: 90, h: 12 },
  ])
})

test('a name keeps clear of the table and of the names of the columns', () => {
  const taken = [{ x: 990, y: 505, w: 60, h: 20 }]
  const [support] = place([500, 100, 300], { taken })
  assert.equal(support.y, 526, 'a line further under its strike when the first is taken')
})

test('a narrow profile keeps its names off the price axis', () => {
  const [name] = placeLabels([{ y: 50, w: 90, above: true }], { left: 1120, right: 1140, height: 400, half: 10, rows: [50], taken: [], beside: 1120 })
  assert.equal(name.x, 1050)
})

test('a change amount moves left of the names in its way, and stays put otherwise', () => {
  const inTheWay = [{ x: 900, y: 286, w: 90, h: 12 }, { x: 1000, y: 286, w: 100, h: 12 }]
  assert.equal(clearOf({ x: 960, y: 285, w: 50, h: 14 }, inTheWay).x, 844)
  assert.equal(clearOf({ x: 960, y: 320, w: 50, h: 14 }, inTheWay).x, 960)
})

test('the names of the columns sit at the foot, or over the bars that reach it', () => {
  assert.equal(captionTop([100, 200], 10, 400), 380, 'no bar at the foot')
  assert.equal(captionTop([100, 250, 390], 10, 400), 362, 'over the bar at the foot')
  assert.equal(captionTop([366, 378, 390], 6, 400), 380, 'strikes too close together: the foot')
  assert.equal(captionTop([10], 10, 30), 10, 'no room over the only bar')
  let moved = 0
  for (let last = 340; last <= 420; last++) {
    const rows = [last - 90, last - 45, last]
    const top = captionTop(rows, 11.5, 400)
    for (const y of rows) assert.ok(y + 11.5 <= top || y - 11.5 >= top + 16, `over the strike at ${y}`)
    if (top !== 380) moved++
  }
  assert.ok(moved > 10 && moved < 81)
})

const PLACES = ['top', 'middle', 'bottom'].flatMap((row) => ['left', 'center', 'right'].map((side) => `${row}-${side}`))
const spots = (pane) => Object.fromEntries(PLACES.map((p) => [p, tableSpot(p, 166, 12, pane)]))

test('the table has nine places of its own on a wide chart', () => {
  const at = spots({ width: 1400, height: 600, right: 1034, legendBottom: 116 })
  assert.deepEqual(Object.values(at).map(({ x, y }) => [x, y]), [
    [8, 122], [617, 122], [868, 30],
    [8, 207], [617, 207], [868, 207],
    [8, 361], [617, 361], [868, 361],
  ])
  assert.ok(Object.values(at).every((t) => t.shown === 12 && t.h === 187))
})

test('on any pane the table stays on screen, left of the bars, clear of the chart’s rows and foot', () => {
  let checked = 0
  for (const width of [560, 680, 900, 1400, 2200])
    for (const height of [330, 420, 600, 900])
      for (const legendBottom of [98, 116, 170])
        for (const [name, t] of Object.entries(spots({ width, height, right: width - 366, legendBottom }))) {
          const where = `${name} on ${width}x${height}, rows to ${legendBottom}`
          assert.ok(t.x >= 4 && t.x + t.w <= width - 366, `${where}: x ${t.x}`)
          assert.ok(t.y >= (t.x < 720 ? legendBottom : 30), `${where}: y ${t.y}`)
          assert.ok(t.y + t.h <= height, `${where}: reaches ${t.y + t.h}`)
          if (height >= 420) assert.equal(t.shown, 12, where)
          if (height >= 600 && name.startsWith('bottom')) assert.ok(t.y + t.h <= height - 52, `${where}: over the foot`)
          checked++
        }
  assert.equal(checked, 5 * 4 * 3 * 9)
})

test('on half a laptop screen left, center and right are still three places', () => {
  const at = spots({ width: 680, height: 600, right: 314, legendBottom: 116 })
  assert.deepEqual(['top-left', 'top-center', 'top-right'].map((p) => at[p].x), [8, 78, 148])
})

test('a short pane shows the first rows, and a pane too narrow keeps the table at its left edge', () => {
  const short = tableSpot('top-left', 166, 12, { width: 680, height: 200, right: 314, legendBottom: 116 })
  assert.deepEqual([short.shown, short.y, short.h], [4, 122, 67])
  const tiny = tableSpot('middle-right', 166, 12, { width: 680, height: 100, right: 314, legendBottom: 116 })
  assert.equal(tiny.shown, 1)
  assert.equal(tableSpot('top-right', 166, 12, { width: 400, height: 600, right: 100, legendBottom: 116 }).x, 4)
})

test('a chart saved before the table had places shows it at the top left', () => {
  assert.deepEqual(
    tableSpot(undefined, 166, 12, { width: 1400, height: 600, right: 1034, legendBottom: 116 }),
    tableSpot('top-left', 166, 12, { width: 1400, height: 600, right: 1034, legendBottom: 116 }),
  )
})
