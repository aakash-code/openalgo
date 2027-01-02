import { Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { legPnl, minuteLabel, type SimLeg, type Totals } from '@/lib/simulator/replay'
import { cn } from '@/lib/utils'

interface Props {
  legs: SimLeg[]
  totals: Totals
  priceOf: (leg: SimLeg) => { price: number; delta: number | null } | null
  showExited: boolean
  onShowExited: (v: boolean) => void
  onExit: (id: string, lots: number) => void
  onExitAll: () => void
  onClear: () => void
  onRemove: (id: string) => void
  onEntryPrice: (id: string, price: number) => void
  money: (n: number) => string
}

function Pnl({ value, money }: { value: number; money: (n: number) => string }) {
  return (
    <span
      style={{
        color:
          value > 0 ? 'var(--color-green-500)' : value < 0 ? 'var(--color-red-500)' : undefined,
      }}
    >
      {money(value)}
    </span>
  )
}

function EntryCell({
  leg,
  onEntryPrice,
}: {
  leg: SimLeg
  onEntryPrice: (id: string, p: number) => void
}) {
  const [draft, setDraft] = useState<string | null>(null)
  if (draft === null || leg.exitPrice !== undefined) {
    return (
      <button
        type="button"
        disabled={leg.exitPrice !== undefined}
        title={leg.exitPrice === undefined ? 'Click to type a different fill price' : undefined}
        onClick={() => setDraft(String(leg.entryPrice))}
        className="tabular-nums hover:underline disabled:no-underline"
      >
        {leg.entryPrice.toFixed(2)}
        {leg.manual && <span className="ml-1 text-[10px] text-amber-600">manual</span>}
      </button>
    )
  }
  const commit = () => {
    const p = Number(draft)
    if (Number.isFinite(p) && p > 0 && p !== leg.entryPrice) onEntryPrice(leg.id, p)
    setDraft(null)
  }
  return (
    <input
      aria-label="Fill price"
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') commit()
        if (e.key === 'Escape') setDraft(null)
      }}
      className="h-6 w-20 rounded border bg-background px-1 text-right text-xs"
    />
  )
}

function ExitControl({ leg, onExit }: { leg: SimLeg; onExit: (id: string, lots: number) => void }) {
  const [lots, setLots] = useState<number | null>(null)
  const n = Math.min(lots ?? leg.lots, leg.lots)
  return (
    <span className="inline-flex items-center gap-1">
      <select
        aria-label="Lots to exit"
        value={n}
        onChange={(e) => setLots(Number(e.target.value))}
        className="h-6 rounded border bg-background px-1 text-xs"
      >
        {Array.from({ length: leg.lots }, (_, i) => i + 1).map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </select>
      <button
        type="button"
        onClick={() => onExit(leg.id, n)}
        className="rounded border border-red-500 px-1.5 text-[11px] text-red-500 hover:bg-red-500/10"
      >
        Exit
      </button>
    </span>
  )
}

export function PositionsTable({
  legs,
  totals,
  priceOf,
  showExited,
  onShowExited,
  onExit,
  onExitAll,
  onClear,
  onRemove,
  onEntryPrice,
  money,
}: Props) {
  const exited = legs.filter((l) => l.exitPrice !== undefined).length
  const shown = showExited ? legs : legs.filter((l) => l.exitPrice === undefined)
  const anyOpen = legs.some((l) => l.exitPrice === undefined)
  if (!legs.length) {
    return (
      <div className="rounded-lg border bg-card p-6 text-center text-sm text-muted-foreground">
        No practice trades yet. Press B or S beside a price in the chain (with a mouse, point at the
        price first), or pick a ready-made strategy.
      </div>
    )
  }
  return (
    <div className="rounded-lg border bg-card">
      <div className="overflow-x-auto">
        <table className="w-full text-xs tabular-nums">
          <thead className="text-muted-foreground">
            <tr className="border-b">
              <th className="px-2 py-1.5 text-left">Side</th>
              <th className="px-2 text-left">Contract</th>
              <th className="px-2 text-right">Qty</th>
              <th className="px-2 text-left">Entry time</th>
              <th className="px-2 text-right">Entry</th>
              <th className="px-2 text-right">Now / exit</th>
              <th className="px-2 text-right">Delta</th>
              <th className="px-2 text-right">P&amp;L</th>
              <th className="px-2 text-right">Charges</th>
              <th className="px-2 text-right">Exit</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((leg) => {
              const q = priceOf(leg)
              const done = leg.exitPrice !== undefined
              const now = done ? (leg.exitPrice as number) : q?.price
              return (
                <tr key={leg.id} className={cn('border-b border-border/40', done && 'opacity-60')}>
                  <td className="px-2 py-1">
                    <span
                      className="rounded px-1 text-[10px] font-semibold"
                      style={{
                        color:
                          leg.action === 'BUY' ? 'var(--color-green-500)' : 'var(--color-red-500)',
                        border: '1px solid currentColor',
                      }}
                    >
                      {leg.action === 'BUY' ? 'B' : 'S'}
                    </span>
                  </td>
                  <td className="px-2">
                    {leg.strike} {leg.kind}{' '}
                    <div className="text-[10px] text-muted-foreground">{leg.expiry}</div>
                  </td>
                  <td className="px-2 text-right">
                    {leg.lots * leg.lotSize}{' '}
                    <div className="text-[10px] text-muted-foreground">{leg.lots} lot</div>
                  </td>
                  <td className="px-2">
                    {minuteLabel(leg.entryMinute)}
                    {done && (
                      <span className="text-muted-foreground">
                        {' '}
                        to {minuteLabel(leg.exitMinute as number)}
                      </span>
                    )}
                  </td>
                  <td className="px-2 text-right">
                    <EntryCell leg={leg} onEntryPrice={onEntryPrice} />
                  </td>
                  <td className="px-2 text-right">{now === undefined ? '-' : now.toFixed(2)}</td>
                  <td className="px-2 text-right">
                    {done || q?.delta == null
                      ? '-'
                      : (q.delta * (leg.action === 'BUY' ? 1 : -1)).toFixed(2)}
                  </td>
                  <td className="whitespace-nowrap px-2 text-right">
                    {now === undefined ? '-' : <Pnl value={legPnl(leg, now)} money={money} />}
                  </td>
                  <td className="whitespace-nowrap px-2 text-right text-muted-foreground">
                    {money(leg.entryCharges + (leg.exitCharges ?? 0))}
                  </td>
                  <td className="whitespace-nowrap px-2 text-right">
                    {done ? (
                      <span className="text-muted-foreground">Closed</span>
                    ) : (
                      <span className="inline-flex items-center gap-1">
                        <ExitControl leg={leg} onExit={onExit} />
                        <button
                          type="button"
                          aria-label="Remove without exiting"
                          title="Remove this leg as if it was never traded"
                          onClick={() => onRemove(leg.id)}
                          className="rounded p-0.5 text-muted-foreground hover:text-foreground"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </span>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2 text-xs">
        <span>
          Booked <Pnl value={totals.booked} money={money} />
        </span>
        <span>
          Open <Pnl value={totals.open} money={money} />
        </span>
        <span>
          Charges <span className="text-muted-foreground">{money(totals.charges)}</span>
        </span>
        <span className="font-medium">
          Net <Pnl value={totals.net} money={money} />
        </span>
        {exited > 0 && (
          <button
            type="button"
            onClick={() => onShowExited(!showExited)}
            className="text-primary hover:underline"
          >
            {showExited ? `Hide ${exited} closed` : `Show ${exited} closed`}
          </button>
        )}
        <span className="ml-auto flex gap-1">
          <Button
            size="sm"
            variant="outline"
            className="h-7"
            disabled={!anyOpen}
            onClick={onExitAll}
          >
            Exit all
          </Button>
          <Button size="sm" variant="ghost" className="h-7" onClick={onClear}>
            Clear
          </Button>
        </span>
      </div>
    </div>
  )
}
