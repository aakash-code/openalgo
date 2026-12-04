import type { DayBlock } from '@/api/simulator'
import type { Order } from '@/hooks/useSimulator'
import { atmStrike, forwardAt, strikeByDelta } from './replay'

export type View = 'Neutral' | 'Bullish' | 'Bearish' | 'Big move'
type Builder = (b: DayBlock, e: number, m: number) => Order[] | null

const byDelta = (b: DayBlock, e: number, m: number, kind: 'CE' | 'PE', d: number) =>
  strikeByDelta(b.expiries[e], kind, d, m)

export const STRATEGIES: { label: string; hint: string; view: View; build: Builder }[] = [
  {
    label: 'Short straddle',
    view: 'Neutral',
    hint: 'Sell the ATM call and put',
    build: (b, e, m) => {
      const k = atmStrike(b.expiries[e], forwardAt(b, b.expiries[e], m))
      return [
        { kind: 'CE', strike: k, action: 'SELL' },
        { kind: 'PE', strike: k, action: 'SELL' },
      ]
    },
  },
  {
    label: 'Long straddle',
    view: 'Big move',
    hint: 'Buy the ATM call and put',
    build: (b, e, m) => {
      const k = atmStrike(b.expiries[e], forwardAt(b, b.expiries[e], m))
      return [
        { kind: 'CE', strike: k, action: 'BUY' },
        { kind: 'PE', strike: k, action: 'BUY' },
      ]
    },
  },
  {
    label: 'Short strangle',
    view: 'Neutral',
    hint: 'Sell the 0.30 delta call and put',
    build: (b, e, m) => {
      const c = byDelta(b, e, m, 'CE', 0.3)
      const p = byDelta(b, e, m, 'PE', 0.3)
      return c && p
        ? [
            { kind: 'CE', strike: c, action: 'SELL' },
            { kind: 'PE', strike: p, action: 'SELL' },
          ]
        : null
    },
  },
  {
    label: 'Iron condor',
    view: 'Neutral',
    hint: 'Sell 0.30 delta call and put, buy 0.10 delta wings',
    build: (b, e, m) => {
      const [sc, sp, lc, lp] = [
        byDelta(b, e, m, 'CE', 0.3),
        byDelta(b, e, m, 'PE', 0.3),
        byDelta(b, e, m, 'CE', 0.1),
        byDelta(b, e, m, 'PE', 0.1),
      ]
      if (!sc || !sp || !lc || !lp || lc <= sc || lp >= sp) return null
      return [
        { kind: 'CE', strike: lc, action: 'BUY' },
        { kind: 'PE', strike: lp, action: 'BUY' },
        { kind: 'CE', strike: sc, action: 'SELL' },
        { kind: 'PE', strike: sp, action: 'SELL' },
      ]
    },
  },
  {
    label: 'Bull put',
    view: 'Bullish',
    hint: 'Sell the 0.55 delta put, buy the 0.20 delta put',
    build: (b, e, m) => {
      const s = byDelta(b, e, m, 'PE', 0.55)
      const h = byDelta(b, e, m, 'PE', 0.2)
      return s && h && h < s
        ? [
            { kind: 'PE', strike: h, action: 'BUY' },
            { kind: 'PE', strike: s, action: 'SELL' },
          ]
        : null
    },
  },
  {
    label: 'Bear call',
    view: 'Bearish',
    hint: 'Sell the 0.55 delta call, buy the 0.20 delta call',
    build: (b, e, m) => {
      const s = byDelta(b, e, m, 'CE', 0.55)
      const h = byDelta(b, e, m, 'CE', 0.2)
      return s && h && h > s
        ? [
            { kind: 'CE', strike: h, action: 'BUY' },
            { kind: 'CE', strike: s, action: 'SELL' },
          ]
        : null
    },
  },
]
