import { useEffect, useRef } from 'react'
import type { DayBlock } from '@/api/simulator'
import {
  type Action,
  atmStrike,
  forwardAt,
  isStale,
  type Kind,
  minuteLabel,
  quoteAt,
} from '@/lib/simulator/replay'
import { cn } from '@/lib/utils'

interface Props {
  block: DayBlock
  expiryIdx: number
  minute: number
  onExpiry: (i: number) => void
  onTrade: (kind: Kind, strike: number, action: Action) => void
  /** Net open lots by `${kind}:${strike}` on this expiry: + bought, - sold. */
  held?: Map<string, number>
}

function fmt(n: number | null | undefined, d = 2) {
  return n === null || n === undefined ? '-' : n.toFixed(d)
}

function daysTo(block: DayBlock, ts: number) {
  return Math.max(0, Math.round((ts - block.start) / 86400))
}

function TradeButtons({ onTrade, disabled }: { onTrade: (a: Action) => void; disabled: boolean }) {
  // A touch screen has no pointer to hover with, so there the buttons always show.
  return (
    <span className="invisible inline-flex gap-0.5 group-hover:visible [@media(hover:none)]:visible">
      {(['BUY', 'SELL'] as Action[]).map((a) => (
        <button
          key={a}
          type="button"
          disabled={disabled}
          onClick={() => onTrade(a)}
          title={
            disabled ? 'No trade in the last 5 minutes: not fillable' : a === 'BUY' ? 'Buy' : 'Sell'
          }
          className={cn(
            'h-5 w-5 rounded border text-[10px] font-semibold disabled:opacity-30 [@media(hover:none)]:h-7 [@media(hover:none)]:w-7',
            a === 'BUY' ? 'border-green-500 text-green-500' : 'border-red-500 text-red-500'
          )}
        >
          {a === 'BUY' ? 'B' : 'S'}
        </button>
      ))}
    </span>
  )
}

function Held({ lots }: { lots: number | undefined }) {
  if (!lots) return null
  return (
    <span
      title={`You hold ${Math.abs(lots)} lot${Math.abs(lots) > 1 ? 's' : ''} ${lots > 0 ? 'bought' : 'sold'}`}
      className="rounded px-1 text-[10px] font-semibold"
      style={{
        color: lots > 0 ? 'var(--color-green-500)' : 'var(--color-red-500)',
        border: '1px solid currentColor',
      }}
    >
      {lots > 0 ? 'B' : 'S'}
      {Math.abs(lots)}
    </span>
  )
}

export function ChainTable({ block, expiryIdx, minute, onExpiry, onTrade, held }: Props) {
  const exp = block.expiries[expiryIdx]
  const fwd = forwardAt(block, exp, minute)
  const atm = atmStrike(exp, fwd)
  const atmRef = useRef<HTMLTableRowElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const ai = exp.strikes.indexOf(atm)
  const ce = quoteAt(exp, 'CE', ai, minute)
  const pe = quoteAt(exp, 'PE', ai, minute)

  // biome-ignore lint/correctness/useExhaustiveDependencies: re-centre only when the day or expiry changes
  useEffect(() => {
    const row = atmRef.current
    const box = scrollRef.current
    if (row && box) box.scrollTop = row.offsetTop - box.clientHeight / 2 + row.clientHeight / 2
  }, [block.date, expiryIdx])

  return (
    <div className="flex h-full min-h-0 flex-col rounded-lg border bg-card">
      <div className="flex gap-1 overflow-x-auto border-b p-1.5">
        {block.expiries.map((e, i) => (
          <button
            key={e.code}
            type="button"
            onClick={() => onExpiry(i)}
            className={cn(
              'rounded px-2 py-1 text-xs',
              i === expiryIdx
                ? 'bg-primary/10 font-medium text-primary'
                : 'text-muted-foreground hover:bg-accent'
            )}
          >
            {e.code} <span className="opacity-70">{daysTo(block, e.expiry_ts)}d</span>
          </button>
        ))}
      </div>
      <div className="grid grid-cols-3 gap-x-3 gap-y-0.5 border-b px-3 py-1.5 text-xs">
        <span>
          ATM <b>{atm}</b>
        </span>
        <span>
          ATM IV <b>{fmt(ce?.iv ?? pe?.iv, 1)}</b>
        </span>
        <span>
          Straddle <b>{ce && pe ? (ce.price + pe.price).toFixed(1) : '-'}</b>
        </span>
        <span>
          Synth fut <b>{fwd.toFixed(1)}</b>
        </span>
        <span>
          Lot <b>{exp.lot_size}</b>
        </span>
        <span className="text-muted-foreground">{block.has_oi ? '' : 'No OI in this history'}</span>
      </div>
      <div ref={scrollRef} className="relative min-h-0 flex-1 overflow-y-auto">
        <table className="w-full text-xs tabular-nums">
          <thead className="sticky top-0 bg-card text-muted-foreground">
            <tr>
              <th className="px-2 py-1 text-left">Call (delta)</th>
              <th className="px-1 py-1">IV</th>
              <th className="px-1 py-1">Strike</th>
              <th className="px-1 py-1">IV</th>
              <th className="px-2 py-1 text-right">Put (delta)</th>
            </tr>
          </thead>
          <tbody>
            {exp.strikes.map((k, j) => {
              const c = quoteAt(exp, 'CE', j, minute)
              const p = quoteAt(exp, 'PE', j, minute)
              const cStale = isStale(c, minute)
              const pStale = isStale(p, minute)
              const off = k - atm
              return (
                <tr
                  key={k}
                  ref={k === atm ? atmRef : undefined}
                  className={cn(
                    'border-b border-border/40',
                    k === atm && 'bg-primary/5',
                    'hover:bg-accent/40'
                  )}
                >
                  <td className={cn('group px-2 py-1', k < atm && 'bg-amber-500/5')}>
                    <div className="flex items-center justify-between gap-1">
                      <span className="inline-flex items-center gap-1">
                        <Held lots={held?.get(`CE:${k}`)} />
                        <TradeButtons disabled={cStale} onTrade={(a) => onTrade('CE', k, a)} />
                      </span>
                      <span
                        className={cn(cStale && 'text-muted-foreground')}
                        title={c ? `Last traded ${minuteLabel(c.minute)}` : 'Not traded yet'}
                      >
                        {fmt(c?.price)}{' '}
                        <span className="text-muted-foreground">({fmt(c?.delta)})</span>
                      </span>
                    </div>
                  </td>
                  <td className="px-1 text-center text-muted-foreground">{fmt(c?.iv, 1)}</td>
                  <td className="px-1 text-center font-medium">
                    {k}
                    <div className="text-[10px] font-normal text-muted-foreground">
                      {off === 0 ? 'ATM' : `ATM ${off > 0 ? '+' : ''}${off}`}
                    </div>
                  </td>
                  <td className="px-1 text-center text-muted-foreground">{fmt(p?.iv, 1)}</td>
                  <td className={cn('group px-2 py-1', k > atm && 'bg-amber-500/5')}>
                    <div className="flex items-center justify-between gap-1">
                      <span
                        className={cn(pStale && 'text-muted-foreground')}
                        title={p ? `Last traded ${minuteLabel(p.minute)}` : 'Not traded yet'}
                      >
                        {fmt(p?.price)}{' '}
                        <span className="text-muted-foreground">({fmt(p?.delta)})</span>
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <TradeButtons disabled={pStale} onTrade={(a) => onTrade('PE', k, a)} />
                        <Held lots={held?.get(`PE:${k}`)} />
                      </span>
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}
