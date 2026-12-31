import assert from 'node:assert/strict'
import { test } from 'node:test'
import { chanceToHold, closedFives, dayMovement } from '../../strategies/indicators/vega_difference.js'

// NIFTY's 5-minute Difference on 17-Dec-2026, 09:15 to 10:15.
const MORNING = [-1.68, -13.18, -9.29, 11.32, -6.81, 8.01, 5.43, 15.2, 15.7, -4.62, 6.15, 3.77, -13.34]
const near = (got, want) => got.forEach((p, k) => assert.ok(Math.abs(p - want[k]) < 0.0002, `${got} is not ${want}`))

test('the chances are those of the study that measured them', () => {
  // Written out from the study's own Python formula.
  const alone = chanceToHold(MORNING, null)
  near(alone[3], [0.1104, 0.3603])
  near(alone[12], [0.3928, 0.0953])
  near(chanceToHold(MORNING, 60)[1], [0.2541, 0.114])
})

test('nothing is said before there is a movement to measure, nor at the end', () => {
  const day = Array.from({ length: 75 }, (_, k) => ((k * 5) % 7) - (k % 3))
  const out = chanceToHold(day, null)
  assert.equal(out.length, 75)
  assert.deepEqual([out[0], out[1], out[70], out[74]], [null, null, null, null])
  assert.ok(out[2] && out[69])
  assert.deepEqual(chanceToHold([5, 5, 5, 5], null), [null, null, null, null])
  assert.deepEqual(chanceToHold([], null), [])
})

test('a later candle never changes what was said before it', () => {
  assert.deepEqual(chanceToHold(MORNING, 60).slice(0, 8), chanceToHold([...MORNING.slice(0, 8), 90, -90], 60).slice(0, 8))
})

test('the high and the low are treated alike', () => {
  const up = chanceToHold(MORNING, 60)
  const down = chanceToHold(MORNING.map((v) => -v), 60)
  near(up[9], [down[9][1], down[9][0]])
})

test('a high is likelier to hold when it is further away and later in the day', () => {
  const steps = (n) => Array.from({ length: n }, (_, k) => (k % 2 ? 1 : 0))
  const at = (values) => chanceToHold(values, null).at(-1)[0]
  assert.ok(at([...steps(20), -3]) > at([...steps(20), -1]))
  assert.ok(at([...steps(60), -1]) > at([...steps(20), -1]))
})

test('only closed candles from 09:15 count, up to the first one missing', () => {
  const open = Date.UTC(2026, 11, 23, 3, 45) / 1000
  const day = (minutes, start = open) => ({ time: minutes.map((m) => start + m * 60), diff: minutes })
  const to = (n) => Array.from({ length: n }, (_, k) => k)
  assert.deepEqual(closedFives(day(to(15))), [4, 9, 14])
  assert.deepEqual(closedFives(day(to(14))), [4, 9])
  assert.deepEqual(closedFives(day(to(20).filter((m) => m < 5 || m > 9))), [4])
  assert.deepEqual(closedFives(day(to(15), open + 300)), [])
})

test('the day before counts only when it is whole up to 15:15', () => {
  const saw = Array.from({ length: 72 }, (_, k) => (k % 2 ? 2 : 0))
  assert.equal(dayMovement(saw), 4)
  assert.equal(dayMovement(saw.slice(1)), null)
})
