// Option Simulator: reading a day block at a minute, and the practice book.
// Pure: no I/O, no clock. Charges are priced by the server and stored on legs.

import type { DayBlock, DayExpiry } from '@/api/simulator'

export const MINUTES = 375
/**
 * The clock reads the END of a 1-minute bar, as the market shows it: minute 0 is
 * 09:16, when the 09:15 bar has closed. Showing a bar's close at its start
 * minute would let a trade see a price one minute early.
 */
export const CLOCK_START = 9 * 60 + 16
/** A strike whose last trade is older than this many minutes is stale. */
export const STALE_MINUTES = 5
export const TICK = 0.05

export type Kind = 'CE' | 'PE'
export type Action = 'BUY' | 'SELL'

export interface Quote {
  price: number
  /** Minute of the last trade the price comes from. */
  minute: number
  iv: number | null
  delta: number | null
}

export function minuteLabel(m: number): string {
  const total = CLOCK_START + m
  return `${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
}

/** Epoch seconds the clock reads at minute m. */
export function clockTime(start: number, m: number): number {
  return start + (m + 1) * 60
}

export function minuteOf(hour: number, minute: number): number {
  return Math.min(Math.max(hour * 60 + minute - CLOCK_START, 0), MINUTES - 1)
}

export function quoteAt(exp: DayExpiry, kind: Kind, strikeIdx: number, m: number): Quote | null {
  const side = kind === 'CE' ? exp.ce : exp.pe
  const row = side.close[strikeIdx]
  if (!row) return null
  for (let i = Math.min(m, row.length - 1); i >= 0; i--) {
    const px = row[i]
    if (px !== null && px !== undefined) {
      return {
        price: px,
        minute: i,
        iv: side.iv[strikeIdx]?.[m] ?? null,
        delta: side.delta[strikeIdx]?.[m] ?? null,
      }
    }
  }
  return null
}

export function isStale(q: Quote | null, m: number): boolean {
  return !q || m - q.minute > STALE_MINUTES
}

export function forwardAt(block: DayBlock, exp: DayExpiry, m: number): number {
  for (let i = m; i >= 0; i--) {
    const f = exp.forward[i]
    if (f !== null && f !== undefined) return f
  }
  return block.spot[m]
}

export function atmStrike(exp: DayExpiry, ref: number): number {
  let best = exp.strikes[0]
  for (const k of exp.strikes) if (Math.abs(k - ref) < Math.abs(best - ref)) best = k
  return best
}

/** Strike whose delta is nearest the target (absolute), among quotes that are not stale. */
export function strikeByDelta(
  exp: DayExpiry,
  kind: Kind,
  target: number,
  m: number
): number | null {
  let best: { k: number; d: number } | null = null
  exp.strikes.forEach((k, j) => {
    const q = quoteAt(exp, kind, j, m)
    if (isStale(q, m) || q?.delta == null) return
    const d = Math.abs(Math.abs(q.delta) - target)
    if (!best || d < best.d) best = { k, d }
  })
  return (best as { k: number } | null)?.k ?? null
}

// ---------------------------------------------------------------- the book

export interface SimLeg {
  id: string
  expiry: string
  expiryTs: number
  strike: number
  kind: Kind
  action: Action
  lots: number
  lotSize: number
  entryPrice: number
  entryMinute: number
  entryCharges: number
  exitPrice?: number
  exitMinute?: number
  exitCharges?: number
  /** True when the trader typed the price instead of taking the replayed one. */
  manual?: boolean
}

export function roundTick(p: number): number {
  return Math.max(TICK, Math.round(p / TICK) * TICK)
}

/** Fill price: the replayed price moved against the trader by the slippage. */
export function fillPrice(ltp: number, action: Action, slippage: number): number {
  const px = action === 'BUY' ? ltp + slippage : ltp - slippage
  return Number(roundTick(px).toFixed(2))
}

export function qty(leg: SimLeg): number {
  return leg.lots * leg.lotSize
}

export function sign(leg: SimLeg): number {
  return leg.action === 'BUY' ? 1 : -1
}

export function legPnl(leg: SimLeg, price: number): number {
  const px = leg.exitPrice ?? price
  return (px - leg.entryPrice) * qty(leg) * sign(leg)
}

/**
 * Exit some or all lots. A part exit splits the leg: the exited part keeps the
 * id with the exit recorded, the remainder becomes a new open leg.
 */
export function exitLeg(
  legs: SimLeg[],
  id: string,
  lots: number,
  price: number,
  minute: number,
  charges: number,
  newId: string
): SimLeg[] {
  const out: SimLeg[] = []
  for (const leg of legs) {
    if (leg.id !== id || leg.exitPrice !== undefined) {
      out.push(leg)
      continue
    }
    const n = Math.min(Math.max(Math.floor(lots), 1), leg.lots)
    const share = n / leg.lots
    out.push({
      ...leg,
      lots: n,
      entryCharges: leg.entryCharges * share,
      exitPrice: price,
      exitMinute: minute,
      exitCharges: charges,
    })
    if (n < leg.lots) {
      out.push({
        ...leg,
        id: newId,
        lots: leg.lots - n,
        entryCharges: leg.entryCharges * (1 - share),
      })
    }
  }
  return out
}

export interface Totals {
  booked: number
  open: number
  gross: number
  charges: number
  net: number
}

export function totals(legs: SimLeg[], priceOf: (leg: SimLeg) => number | null): Totals {
  let booked = 0
  let open = 0
  let charges = 0
  for (const leg of legs) {
    charges += leg.entryCharges + (leg.exitCharges ?? 0)
    if (leg.exitPrice !== undefined) booked += legPnl(leg, leg.exitPrice)
    else {
      const px = priceOf(leg)
      if (px !== null) open += legPnl(leg, px)
    }
  }
  const gross = booked + open
  return { booked, open, gross, charges, net: gross - charges }
}

/**
 * P&L (gross) for every minute from the first entry to `upTo`, with spot.
 * A leg counts from its entry minute; after its exit minute its P&L is frozen.
 */
export function mtmSeries(
  block: DayBlock,
  legs: SimLeg[],
  upTo: number
): { minute: number; pnl: number; spot: number }[] {
  if (!legs.length) return []
  const first = Math.min(...legs.map((l) => l.entryMinute))
  const index = new Map<string, { exp: DayExpiry; j: number }>()
  for (const leg of legs) {
    const exp = block.expiries.find((e) => e.code === leg.expiry)
    const j = exp ? exp.strikes.indexOf(leg.strike) : -1
    if (exp && j >= 0) index.set(leg.id, { exp, j })
  }
  const out: { minute: number; pnl: number; spot: number }[] = []
  for (let m = first; m <= upTo; m++) {
    let pnl = 0
    for (const leg of legs) {
      if (m < leg.entryMinute) continue
      if (leg.exitMinute !== undefined && m >= leg.exitMinute) {
        pnl += legPnl(leg, leg.exitPrice as number)
        continue
      }
      const at = index.get(leg.id)
      const q = at ? quoteAt(at.exp, leg.kind, at.j, m) : null
      if (q) pnl += (q.price - leg.entryPrice) * qty(leg) * sign(leg)
    }
    out.push({ minute: m, pnl, spot: block.spot[m] })
  }
  return out
}

/**
 * Rolling straddle: for every minute up to `upTo`, the ATM strike of that
 * minute (nearest the forward) and its call plus put. A minute where either
 * side is stale is left out rather than priced from an old trade.
 */
export function rollingStraddle(
  block: DayBlock,
  exp: DayExpiry,
  upTo: number
): { minute: number; strike: number; value: number; spot: number }[] {
  const out: { minute: number; strike: number; value: number; spot: number }[] = []
  for (let m = 0; m <= upTo; m++) {
    const k = atmStrike(exp, forwardAt(block, exp, m))
    const j = exp.strikes.indexOf(k)
    const ce = quoteAt(exp, 'CE', j, m)
    const pe = quoteAt(exp, 'PE', j, m)
    if (isStale(ce, m) || isStale(pe, m) || !ce || !pe) continue
    out.push({
      minute: m,
      strike: k,
      value: Math.round((ce.price + pe.price) * 100) / 100,
      spot: block.spot[m],
    })
  }
  return out
}
