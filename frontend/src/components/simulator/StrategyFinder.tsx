import { useMemo, useState } from 'react'
import type { DayBlock } from '@/api/simulator'
import type { Order } from '@/hooks/useSimulator'
import { clockTime, fillPrice, isStale, quoteAt } from '@/lib/simulator/replay'
import { STRATEGIES, type View } from '@/lib/simulator/strategies'
import {
  computePayoff,
  daysToYears,
  payoffPriceRange,
  probabilityOfProfit,
  type StrategyLeg,
} from '@/lib/strategyMath'

interface Props {
  block: DayBlock
  expiryIdx: number
  minute: number
  lots: number
  slippage: number
  atmIv: number
  money: (n: number) => string
  onTrade: (orders: Order[]) => void
}

interface Row {
  label: string
  view: View
  hint: string
  orders: Order[]
  credit: number
  maxProfit: number
  maxLoss: number
  pop: number | null
}

const VIEWS: (View | 'All')[] = ['All', 'Neutral', 'Bullish', 'Bearish', 'Big move']

/**
 * Prices every ready-made strategy at this minute, at the fill prices a trade
 * would get, and ranks them by chance of profit at expiry.
 */
export function StrategyFinder({
  block,
  expiryIdx,
  minute,
  lots,
  slippage,
  atmIv,
  money,
  onTrade,
}: Props) {
  const [view, setView] = useState<View | 'All'>('All')
  const exp = block.expiries[expiryIdx]
  const spot = block.spot[minute]
  const rows = useMemo<Row[]>(() => {
    const at = new Date(clockTime(block.start, minute) * 1000)
    const days = Math.max((exp.expiry_ts * 1000 - at.getTime()) / 86400000, 0)
    const years = daysToYears(days)
    const out: Row[] = []
    for (const s of STRATEGIES) {
      const orders = s.build(block, expiryIdx, minute)
      if (!orders) continue
      const legs: StrategyLeg[] = []
      let credit = 0
      let ok = true
      for (const o of orders) {
        const j = exp.strikes.indexOf(o.strike)
        const q = j >= 0 ? quoteAt(exp, o.kind, j, minute) : null
        if (!q || isStale(q, minute)) {
          ok = false
          break
        }
        const px = fillPrice(q.price, o.action, slippage)
        credit += (o.action === 'SELL' ? px : -px) * lots * exp.lot_size
        legs.push({
          id: `${o.kind}${o.strike}${o.action}`,
          segment: 'OPTION',
          side: o.action,
          lots,
          lotSize: exp.lot_size,
          expiry: exp.code,
          strike: o.strike,
          optionType: o.kind,
          price: px,
          iv: q.iv ?? atmIv,
          active: true,
          symbol: `NIFTY${exp.code}${o.strike}${o.kind}`,
          exchange: 'NFO',
          expiryTs: exp.expiry_ts,
        })
      }
      if (!ok) continue
      const payoff = computePayoff(
        legs,
        spot,
        days,
        0,
        payoffPriceRange(spot, legs, atmIv, years),
        240,
        0,
        atmIv,
        at
      )
      out.push({
        label: s.label,
        view: s.view,
        hint: s.hint,
        orders,
        credit,
        maxProfit: payoff.maxProfit,
        maxLoss: payoff.maxLoss,
        pop: probabilityOfProfit(payoff.samples, spot, atmIv, years),
      })
    }
    return out.sort((a, b) => (b.pop ?? -1) - (a.pop ?? -1))
  }, [block, exp, expiryIdx, minute, lots, slippage, atmIv, spot])

  const shown = rows.filter((r) => view === 'All' || r.view === view)
  const limit = (v: number) => (Number.isFinite(v) ? money(v) : 'Unlimited')

  return (
    <div className="space-y-2 text-xs">
      <div className="flex flex-wrap items-center gap-1">
        <span className="text-muted-foreground">Your view:</span>
        {VIEWS.map((v) => (
          <button
            key={v}
            type="button"
            onClick={() => setView(v)}
            className={`rounded border px-2 py-0.5 ${v === view ? 'bg-primary/10 font-medium text-primary' : 'hover:bg-accent'}`}
          >
            {v}
          </button>
        ))}
      </div>
      {shown.length ? (
        <table className="w-full tabular-nums">
          <thead className="text-muted-foreground">
            <tr className="border-b">
              <th className="px-2 py-1 text-left font-normal">Strategy</th>
              <th className="px-2 text-left font-normal">Strikes</th>
              <th className="px-2 text-right font-normal">Credit / debit</th>
              <th className="px-2 text-right font-normal">Max profit</th>
              <th className="px-2 text-right font-normal">Max loss</th>
              <th className="px-2 text-right font-normal">Chance of profit</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.label} className="border-b last:border-0" title={r.hint}>
                <td className="px-2 py-1">
                  {r.label}
                  <div className="text-[10px] text-muted-foreground">{r.view}</div>
                </td>
                <td className="px-2">
                  {r.orders
                    .map((o) => `${o.action === 'BUY' ? 'B' : 'S'} ${o.strike}${o.kind}`)
                    .join(', ')}
                </td>
                <td
                  className={`whitespace-nowrap px-2 text-right ${r.credit >= 0 ? 'text-green-600' : 'text-red-600'}`}
                >
                  {money(r.credit)}
                </td>
                <td className="whitespace-nowrap px-2 text-right">{limit(r.maxProfit)}</td>
                <td className="whitespace-nowrap px-2 text-right">{limit(r.maxLoss)}</td>
                <td className="px-2 text-right">
                  {r.pop === null ? '-' : `${(r.pop * 100).toFixed(0)}%`}
                </td>
                <td className="px-2 text-right">
                  <button
                    type="button"
                    onClick={() => onTrade(r.orders)}
                    className="rounded border px-2 py-0.5 hover:bg-accent"
                  >
                    Trade
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="py-10 text-center text-muted-foreground">
          No strategy for this view has fresh prices at this minute.
        </div>
      )}
      <div className="text-[11px] text-muted-foreground">
        Priced at this minute with your lots and slippage, {exp.code} expiry. Chance of profit is at
        expiry, from today&apos;s ATM IV. Charges are not included.
      </div>
    </div>
  )
}
