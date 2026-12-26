/**
 * A study on a timeframe below the chart's. The reference for every value is
 * the smaller chart itself: a 1m study on a 5m chart reads, on each candle,
 * what the same study reads on the 1m chart when that candle ends.
 */
import type { Bar, IndicatorCalcContext, IndicatorDescriptor } from 'openalgo-charts'
import * as core from 'openalgo-charts'
import { describe, expect, it, vi } from 'vitest'

import { withTimeframe } from './indicatorTimeframe'
import { foldLive, lowerSpan, lowerState, settle, takeSettleSlot } from './lowerTimeframe'

const ZONE = 'Asia/Kolkata'
// Monday 2026-09-28, 09:15 IST.
const OPEN = Date.UTC(2026, 8, 28, 3, 45) / 1000
const DAY = 86_400

/** Whole NSE sessions of 1m bars. */
function minutes(days: number): Bar[] {
  const out: Bar[] = []
  let p = 100
  for (let d = 0; d < days; d++) {
    for (let k = 0; k < 375; k++) {
      const open = p
      p += Math.sin(out.length * 0.7) * 2 + 0.01
      out.push({
        time: OPEN + d * DAY + k * 60,
        open,
        high: Math.max(open, p) + (k % 3),
        low: Math.min(open, p) - (k % 4),
        close: p,
        volume: 10 + (k % 7),
      })
    }
  }
  return out
}

function fold(bars: readonly Bar[], sec: number): Bar[] {
  const groups = new Map<number, Bar[]>()
  for (const b of bars) {
    const day = OPEN + Math.floor((b.time - OPEN) / DAY) * DAY
    const key = day + Math.floor((b.time - day) / sec) * sec
    groups.set(key, [...(groups.get(key) ?? []), b])
  }
  return [...groups.values()].map((g) => core.mergeBars(g))
}

const sma = (bars: readonly Bar[], n = 3) =>
  bars.map((_, i) =>
    i + 1 < n ? null : bars.slice(i + 1 - n, i + 1).reduce((s, b) => s + b.close, 0) / n
  )

const study = (extra: Partial<IndicatorDescriptor> = {}): IndicatorDescriptor => ({
  id: 'ltf-test-sma',
  name: 'LTF test SMA',
  placement: 'onchart',
  inputs: [{ key: 'length', type: 'number', label: 'Length', default: 3 }],
  plots: [{ key: 'sma', title: 'SMA', color: '#fff' }] as IndicatorDescriptor['plots'],
  calc: (bars) => ({ sma: sma(bars) }),
  ...extra,
})

const at = (now: number, interval = '5m'): IndicatorCalcContext =>
  ({
    interval,
    timezone: ZONE,
    now: () => now,
    barState: { isNew: false, isConfirmed: true, isRealtime: false, lastIndex: 0 },
  }) as unknown as IndicatorCalcContext

const AFTER = OPEN + 30 * DAY

function shown(
  tf: string,
  chart: Bar[],
  fetched: Bar[],
  now = AFTER,
  more: Record<string, unknown> = {},
  d = study()
) {
  const store = {
    __mtf: { key: 'k', bars: fetched, coveredFrom: 0, lower: lowerState(fetched, now) },
    ...more,
  }
  const w = withTimeframe(core, d)
  const calc = (bars: Bar[], t = now, settings = {}) =>
    w.calc(bars, { length: 3, tf, ...settings }, store, at(t)).sma
  return { w, store, calc, values: calc(chart) }
}

describe('a lower timeframe on a finished chart', () => {
  it('shows on every 5m candle what the 1m chart reads when it ends', () => {
    const m = minutes(3)
    const chart = fold(m, 300)
    const { values } = shown('1m', chart, m)
    const reference = sma(m)
    expect(values).toHaveLength(225)
    for (let i = 0; i < 225; i++) expect(values[i]).toBeCloseTo(reference[i * 5 + 4] as number)
  })

  it('never shows a 3m or 2m candle that ends after the 5m candle', () => {
    const m = minutes(1)
    const chart = fold(m, 300)
    for (const [tf, sec, first] of [
      ['3m', 180, [0, 2, 4, 5, 7]], // 09:15, 09:21, 09:27, 09:30, 09:36
      ['2m', 120, [1, 4, 6, 9, 11]], // 09:17, 09:23, 09:27, 09:33, 09:37
    ] as const) {
      const small = fold(m, sec)
      const reference = sma(small)
      const { values } = shown(tf, chart, small)
      expect(values.slice(0, 5)).toEqual(first.map((j) => reference[j]))
    }
  })

  it('is empty before the loaded days and never shows chart values there', () => {
    const m = minutes(3)
    const { values } = shown('1m', fold(m, 300), m.slice(375))
    expect(values.slice(0, 75).every((v) => v === null)).toBe(true)
    expect(values.at(-1)).toBeCloseTo(sma(m).at(-1) as number)
  })
})

describe('a lower timeframe while the market moves', () => {
  it('follows every tick exactly as the 1m chart would, over a whole session', () => {
    const m = minutes(2)
    const start = 375 + 100 // 10:55 on day two, the start of a 5m candle
    const before = m.slice(0, start)
    const { calc, store } = shown('1m', fold(before, 300), before.slice(), before.at(-1)!.time + 30)
    for (let k = start; k < 750; k++) {
      const b = m[k]
      // Four ticks: open, high, low, close.
      const steps: Bar[] = [
        { ...b, high: b.open, low: b.open, close: b.open, volume: 1 },
        { ...b, low: b.open, close: b.high, volume: 2 },
        { ...b, close: b.low, volume: 3 },
        b,
      ]
      for (const [n, step] of steps.entries()) {
        const sofar = [...m.slice(0, k), step]
        const v = calc(fold(sofar, 300), b.time + n * 15)
        expect(v.at(-1)).toBeCloseTo(sma(sofar.slice(-3)).at(-1) as number)
      }
    }
    const folded = store.__mtf.lower.bars.slice(start)
    expect(folded).toHaveLength(275)
    for (const [i, b] of folded.entries()) {
      const want = m[start + i]
      expect(b.time).toBe(want.time)
      for (const key of ['high', 'low', 'close', 'volume'] as const)
        expect(b[key]).toBeCloseTo(want[key] as number)
    }
  })

  it('gives a high or low between two updates to the smaller candle it happened in', () => {
    const state = lowerState(minutes(1).slice(0, 5), OPEN + 299)
    const bar = { time: OPEN + 300, open: 50, high: 50, low: 50, close: 50, volume: 1 }
    foldLive(state, bar, OPEN + 600, OPEN + 301, 60)
    foldLive(state, { ...bar, high: 58, low: 41, close: 52 }, OPEN + 600, OPEN + 330, 60)
    expect(state.bars.at(-1)).toMatchObject({ high: 58, low: 41, close: 52 })
    foldLive(state, { ...bar, high: 58, low: 41, close: 53 }, OPEN + 600, OPEN + 361, 60)
    expect(state.bars.at(-1)).toMatchObject({ time: OPEN + 360, high: 53, low: 53, close: 53 })
  })

  it('Wait for timeframe closes ignores the smaller candle still forming', () => {
    const m = minutes(1).slice(0, 13) // 09:27 is forming
    const { calc } = shown('1m', fold(m, 300), m, m[12].time + 20)
    const v = calc(fold(m, 300), m[12].time + 20, { tfWait: true })
    expect(v.at(-1)).toBeCloseTo(sma(m)[11] as number)
    expect(calc(fold(m, 300), m[12].time + 20).at(-1)).toBeCloseTo(sma(m)[12] as number)
  })

  it('keeps 2m candles on their own grid across a 5m boundary', () => {
    const small = fold(minutes(1).slice(0, 10), 120) // to 09:23
    const state = lowerState(small, OPEN + 599)
    const chartBar = { time: OPEN + 600, open: 5, high: 5, low: 5, close: 5, volume: 1 }
    foldLive(state, chartBar, OPEN + 900, OPEN + 610, 120)
    expect(state.bars.at(-1)!.time).toBe(OPEN + 600)
    foldLive(state, { ...chartBar, time: OPEN + 900 }, OPEN + 1200, OPEN + 905, 120)
    expect(state.bars.at(-1)!.time).toBe(OPEN + 840) // 09:29, not 09:30
  })

  it("puts the broker's finished candles in place of its own, once every five minutes", () => {
    const m = minutes(1)
    const state = lowerState(m.slice(0, 10), OPEN + 610)
    expect(takeSettleSlot(state, OPEN + 700)).toBe(false)
    expect(takeSettleSlot(state, OPEN + 906)).toBe(true)
    expect(takeSettleSlot(state, OPEN + 907)).toBe(false)
    const rough = { ...m[11], high: 1, close: 1 }
    const forming = { ...m[15], close: 77 }
    state.bars.push(rough, forming)
    settle(state, m.slice(8, 16), OPEN + 906, 60)
    expect(state.bars.slice(0, 15)).toEqual(m.slice(0, 15)) // the missed 09:25 too
    expect(state.bars[15]).toBe(forming)
    expect(state.bars).toHaveLength(16)
    settle(state, [], OPEN + 1206, 60)
    expect(state.bars).toHaveLength(16)
  })
})

describe('a lower timeframe in bar replay', () => {
  const m = minutes(2)
  const cursor = 375 + 65 // the 5m candle at 10:20 on day two
  const chart = fold(m.slice(0, cursor + 2), 300) // two of its five minutes are out

  it.each([
    ['a clock', { time: 0, asOf: m[cursor + 1].time + 60, forming: true }, cursor + 1],
    ['no clock on a forming candle', { time: 0, forming: true }, cursor - 1],
    ['a finished candle', { time: 0, forming: false }, cursor + 4],
  ])('shows nothing later than replay has shown, with %s', (_, replay, last) => {
    const { values } = shown('1m', chart, m, AFTER, { __mtfReplay: () => replay })
    expect(values.at(-1)).toBeCloseTo(sma(m)[last] as number)
  })
})

describe('drawings, markers and colours on a lower timeframe', () => {
  it('sit on the chart candle that shows their smaller candle', () => {
    const m = minutes(1)
    const chart = fold(m, 300)
    let seen: readonly Bar[] = []
    const d = study({
      markers: ({ bars }) => {
        seen = bars
        return []
      },
      barColors: ({ bars }) => bars.map((_, i) => (i % 5 === 4 ? 'last' : 'other')),
    })
    const { w, store } = shown('1m', chart, m, AFTER, {}, d)
    const values = w.calc(chart, { tf: '1m' }, store, at(AFTER))
    const arg = { bars: chart, values, settings: { tf: '1m' } }
    w.markers!(arg as never)
    expect(seen).toHaveLength(375)
    expect([...new Set(seen.map((b) => b.time))]).toEqual(chart.map((b) => b.time))
    expect(w.barColors!(arg as never)).toEqual(new Array(75).fill('last'))
  })
})

describe('loading a lower timeframe', () => {
  function attach(tf: string, chart: Bar[], now: number, answer: () => Promise<Bar[]>) {
    const statuses: { state: string; error?: Error }[] = []
    const requestBars = vi.fn(answer)
    const store: Record<string, unknown> = {}
    const ctx = {
      settings: () => ({ length: 3, tf }),
      interval: () => '5m',
      symbol: () => 'NIFTY',
      now: () => now,
      bars: () => chart,
      store,
      requestBars,
      requestRecompute: vi.fn(),
      setDataStatus: (s: { state: string }) => statuses.push(s),
      setDataRetry: () => {},
    }
    const w = withTimeframe(core, study())
    w.attach!(ctx as never)
    return { w, statuses, requestBars, store, ctx }
  }

  it('asks once for recent days only, then shows the values', async () => {
    const m = minutes(120)
    const chart = fold(m, 300)
    const now = m.at(-1)!.time + 60
    const recent = m.filter((b) => b.time > now - 29 * DAY)
    const { w, requestBars, store, statuses } = attach('1m', chart, now, async () => recent)
    await vi.waitFor(() => expect(statuses.at(-1)?.state).toBe('ready'))
    expect(requestBars).toHaveBeenCalledTimes(1)
    const asked = requestBars.mock.calls[0] as unknown as [{ from: number; to: number }]
    expect((asked[0].to - asked[0].from) / DAY).toBeLessThan(30)
    const v = w.calc(chart, { length: 3, tf: '1m' }, store, at(now)).sma
    expect(v[0]).toBeNull()
    expect(v.at(-1)).toBeCloseTo(sma(m.slice(-3)).at(-1) as number)
  })

  it('refreshes from the broker while live and survives a failed refresh', async () => {
    const m = minutes(1).slice(0, 12)
    let answer = async () => m
    const now = m[11].time + 10
    const { w, requestBars, store, statuses } = attach('1m', fold(m, 300), now, () => answer())
    await vi.waitFor(() => expect(statuses.at(-1)?.state).toBe('ready'))
    answer = () => Promise.reject(new Error('down'))
    const next = [...m, ...minutes(1).slice(12, 16)]
    const later = next[15].time + 10
    const v = w.calc(fold(next, 300), { length: 3, tf: '1m' }, store, at(later)).sma
    await Promise.resolve()
    expect(requestBars).toHaveBeenCalledTimes(2)
    expect(v.at(-1)).not.toBeNull()
    expect(statuses.at(-1)?.state).toBe('ready')
    w.calc(fold(next, 300), { length: 3, tf: '1m' }, store, at(later + 1))
    expect(requestBars).toHaveBeenCalledTimes(2)
  })

  it('refuses a timeframe below a minute and says why', () => {
    const chart = fold(minutes(1), 300)
    const { statuses, requestBars } = attach('15s', chart, AFTER, async () => [])
    expect(requestBars).not.toHaveBeenCalled()
    expect(statuses[0].error?.message).toMatch(/15s cannot be shown on the 5m chart/)
  })

  it('loads at most one broker call of 1m and more days for longer timeframes', () => {
    expect(lowerSpan(60) / DAY).toBe(29)
    expect(lowerSpan(180) / DAY).toBe(87)
  })
})
