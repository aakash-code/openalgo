import assert from 'node:assert/strict'
import { test } from 'node:test'
import { pickLabels, strongWhenNewest, tableRows, tonesOf } from '../../strategies/indicators/vega_difference.js'

const MIN = 3
const MAX = 4

// NIFTY's 5-minute Difference on 17-Dec-2026, 09:15 to 10:15.
const MORNING = [-1.68, -13.18, -9.29, 11.32, -6.81, 8.01, 5.43, 15.2, 15.7, -4.62, 6.15, 3.77, -13.34]

test('each new high or low keeps the solid shade it closed with', () => {
  assert.deepEqual(strongWhenNewest(MORNING), [MAX, MIN, 0, MAX, 0, 0, 0, MAX, MAX, 0, 0, 0, MIN])
})

test('the finished day itself still shows only its last high and low', () => {
  const solid = tonesOf(MORNING).map((t) => (t >= MIN ? t : 0))
  assert.deepEqual(solid, [0, 0, 0, 0, 0, 0, 0, 0, MAX, 0, 0, 0, MIN])
})

test('a missing value is skipped and a repeated high is solid too', () => {
  assert.deepEqual(strongWhenNewest([null, 1, null, 0.5, 1, 0]), [0, MAX, 0, MIN, MAX, MIN])
})

test('a candle is judged on its closing minute, not on a peak inside it', () => {
  const day = { time: [0, 60, 120, 180], diff: [1, 2, 9, 1.5] }
  assert.deepEqual([...tableRows(day, 120)], [[0, [2, MAX, MAX]], [120, [1.5, MIN, MIN]]])
})

test('an outlined label is kept before a plain one, after the high and low', () => {
  const label = (x, order, tone, once) => ({ x, order, tone, once, newest: false })
  const plain = label(0, 0, 1, 0)
  const outlined = label(5, 1, 1, MAX)
  assert.deepEqual(pickLabels([plain, outlined], 10, 5), [outlined])
  assert.deepEqual(pickLabels([plain, { ...outlined, once: 0 }], 10, 5), [plain])
  const lowest = label(8, 2, MIN, 0)
  assert.deepEqual(pickLabels([outlined, lowest], 10, 5), [lowest])
})
