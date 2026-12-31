// OI Profile: support, resistance and max pain names never print over each other.
// Run: node --test test/indicators/oi_profile_labels.test.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

const FILE = process.env.OI_PROFILE || new URL('../../strategies/indicators/oi_profile_live.js', import.meta.url).href
const { clearOf, placeLabels } = await import(FILE)

const LEFT = 1000
const RIGHT = 1140
const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
const place = (support, resistance, pain) =>
  placeLabels([{ y: support, w: 86, above: false }, { y: resistance, w: 100, above: false }, { y: pain, w: 90, above: true }], LEFT, RIGHT)

test('far apart, each keeps its own side at the start of its line', () => {
  assert.deepEqual(place(500, 100, 300), [
    { x: 1000, y: 502, w: 86, h: 12 },
    { x: 1000, y: 102, w: 100, h: 12 },
    { x: 1000, y: 286, w: 90, h: 12 },
  ])
})

test('all three on one strike: below, above, and the third moved left', () => {
  assert.deepEqual(place(300, 300, 300), [
    { x: 1000, y: 302, w: 86, h: 12 },
    { x: 1000, y: 286, w: 100, h: 12 },
    { x: 904, y: 286, w: 90, h: 12 },
  ])
})

test('at every spacing no label covers another, or another level\'s line', () => {
  let checked = 0
  for (let s = 260; s <= 340; s++)
    for (let r = 260; r <= 340; r += 1) {
      const ys = [s, r, 300]
      const boxes = place(...ys)
      boxes.forEach((b, i) => {
        boxes.forEach((o, j) => i < j && assert.ok(!hit(b, o), `labels at ${ys}`))
        for (const y of ys) if (y !== ys[i]) assert.ok(!hit(b, { x: LEFT, y: y - 1, w: RIGHT - LEFT, h: 2 }), `line at ${ys}`)
        checked++
      })
    }
  assert.equal(checked, 81 * 81 * 3)
})

test('a narrow profile keeps its names off the price axis', () => {
  assert.equal(placeLabels([{ y: 50, w: 90, above: true }], 1120, 1140)[0].x, 1050)
})

test('a change amount moves left of the names in its way, and stays put otherwise', () => {
  const names = [{ x: 900, y: 286, w: 90, h: 12 }, { x: 1000, y: 286, w: 100, h: 12 }]
  assert.equal(clearOf({ x: 960, y: 285, w: 50, h: 14 }, names).x, 844)
  assert.equal(clearOf({ x: 960, y: 320, w: 50, h: 14 }, names).x, 960)
})
