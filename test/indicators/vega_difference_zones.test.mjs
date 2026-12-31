import assert from 'node:assert/strict'
import { test } from 'node:test'
import { darkest, zoneNameX } from '../../strategies/indicators/vega_difference.js'

test('one highest and one lowest candle are found', () => {
  assert.deepEqual(darkest([1, -3, 8, 2, -9, 4]), { high: 2, low: 4 })
})

test('a new highest takes the box over from the one before', () => {
  const day = [1, 5, 3, 7]
  assert.deepEqual(darkest(day.slice(0, 3)), { high: 1, low: 0 })
  assert.deepEqual(darkest(day), { high: 3, low: 0 })
})

test('missing values are passed over and the later of equals counts', () => {
  assert.deepEqual(darkest([null, 2, 6, null, 6, 2, 3]), { high: 4, low: 5 })
})

test('there is nothing to box before two different values', () => {
  assert.deepEqual([darkest([]), darkest([null]), darkest([4]), darkest([4, 4])], [null, null, null, null])
})

test('a box is named at its start, clear of a profile on the right', () => {
  assert.equal(zoneNameX(300, 170, 1000), 306)
})

test('the name stays on the chart when the candle is scrolled off or the newest', () => {
  assert.equal(zoneNameX(-400, 170, 1000), 6)
  assert.equal(zoneNameX(980, 170, 1000), 824)
})
