/**
 * Morning delta spreads: the day's bear call and bull put, picked by delta at the open.
 *
 * The server picks at 09:15 (retrying while the opening minute is thin) and
 * again at 09:20 unless that is turned off; this panel shows the picks and
 * places one only when the trader confirms. Placing buys the hedge first.
 */

import { useCallback, useEffect, useState } from 'react'
import { type DeltaPair, type DeltaSpreadsResponse, deltaSpreadsApi } from '@/api/delta-spreads'
import { cn } from '@/lib/utils'
import { showToast } from '@/utils/toast'
import { PANEL_HEADER, PanelShell } from './panelShell'

const UNDERLYINGS = ['NIFTY', 'BANKNIFTY', 'SENSEX'] as const
const REFRESH_MS = 30_000

const fmt = (n?: number | null, d = 2) =>
  n == null
    ? '-'
    : n.toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d })

function errorText(err: unknown): string {
  const data = (err as { response?: { data?: { message?: string } } })?.response?.data
  return data?.message ?? 'The spreads could not be read. Try again in a moment.'
}

function PairCard({ pair, onPlace }: { pair: DeltaPair; onPlace(lots: number): Promise<void> }) {
  const [lots, setLots] = useState(1)
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  if (pair.status !== 'ready' || !pair.short || !pair.hedge) {
    return (
      <div className="border-b px-2 py-2 text-[12px]">
        <div className="font-medium">{pair.name}</div>
        <div className="text-muted-foreground">{pair.message ?? 'Waiting for prices'}</div>
      </div>
    )
  }
  const leg = (label: string, l: NonNullable<DeltaPair['short']>) => (
    <div className="grid grid-cols-[3rem_1fr_auto_auto] items-center gap-x-2 tabular-nums">
      <span className="text-muted-foreground">{label}</span>
      <span>
        {l.strike} {pair.side}
      </span>
      <span
        className={cn(!l.in_band && 'text-amber-600')}
        title={l.in_band ? 'Delta' : 'Delta outside the band'}
      >
        {l.delta.toFixed(2)}
      </span>
      <span className="w-14 text-right">{fmt(l.ltp)}</span>
    </div>
  )
  const place = async () => {
    setBusy(true)
    try {
      await onPlace(lots)
    } finally {
      setBusy(false)
      setConfirming(false)
    }
  }
  return (
    <div className="space-y-1 border-b px-2 py-2 text-[12px]">
      <div className="font-medium">{pair.name}</div>
      {leg('Sell', pair.short)}
      {leg('Buy', pair.hedge)}
      <div className="grid grid-cols-2 gap-x-2 pt-1 tabular-nums">
        <span className="text-muted-foreground">Net credit</span>
        <span className="text-right">{fmt(pair.credit)}</span>
        <span className="text-muted-foreground">Max profit / lot</span>
        <span className="text-right">{fmt(pair.max_profit, 0)}</span>
        <span className="text-muted-foreground">Max loss / lot</span>
        <span className="text-right">{fmt(pair.max_loss, 0)}</span>
        <span className="text-muted-foreground">Break-even</span>
        <span className="text-right">{fmt(pair.breakeven)}</span>
      </div>
      <div className="flex items-center gap-1.5 pt-1">
        <label className="text-muted-foreground" htmlFor={`ds-lots-${pair.side}`}>
          Lots
        </label>
        <input
          id={`ds-lots-${pair.side}`}
          type="number"
          min={1}
          value={lots}
          onChange={(e) => setLots(Math.max(1, Number(e.target.value) || 1))}
          className="h-6 w-14 rounded border bg-background px-1 tabular-nums"
        />
        <div className="flex-1" />
        {confirming ? (
          <>
            <button
              type="button"
              className="h-6 rounded border px-2"
              onClick={() => setConfirming(false)}
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={busy}
              className="h-6 rounded bg-primary px-2 text-primary-foreground disabled:opacity-50"
              onClick={place}
            >
              {busy ? 'Placing' : `Confirm ${lots * (pair.lotsize ?? 0)} qty`}
            </button>
          </>
        ) : (
          <button
            type="button"
            className="h-6 rounded border px-2 hover:bg-accent"
            onClick={() => setConfirming(true)}
          >
            Place
          </button>
        )}
      </div>
    </div>
  )
}

export function DeltaSpreadsPanel({ apiKey }: { apiKey: string }) {
  const [underlying, setUnderlying] = useState<string>('NIFTY')
  const [data, setData] = useState<DeltaSpreadsResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const load = useCallback(
    async (action: 'get' | 'repick') => {
      setLoading(true)
      try {
        const res = await deltaSpreadsApi.get(apiKey, underlying, action)
        setData(res)
        setError(null)
      } catch (err) {
        setError(errorText(err))
      } finally {
        setLoading(false)
      }
    },
    [apiKey, underlying]
  )

  useEffect(() => {
    load('get')
    const id = window.setInterval(() => load('get'), REFRESH_MS)
    return () => window.clearInterval(id)
  }, [load])

  const place = async (side: 'CE' | 'PE', lots: number) => {
    try {
      const res = await deltaSpreadsApi.place(apiKey, underlying, side, lots)
      showToast.success(`Spread placed: ${res.quantity} qty, hedge first`)
    } catch (err) {
      showToast.error(errorText(err))
    }
  }

  const toggleRepick = async () => {
    if (!data) return
    try {
      await deltaSpreadsApi.setRepick(apiKey, !data.repick_at_920)
      setData({ ...data, repick_at_920: !data.repick_at_920 })
    } catch (err) {
      showToast.error(errorText(err))
    }
  }

  return (
    <PanelShell
      id="oa-panel-deltaspreads"
      label="Delta spreads"
      storageKey="oa-trading-deltaspreads-width"
      defaultWidth={300}
    >
      <div className={PANEL_HEADER}>
        <span className="flex-1 truncate text-[13px] font-medium">Delta spreads</span>
        <select
          aria-label="Underlying"
          value={underlying}
          onChange={(e) => setUnderlying(e.target.value)}
          className="h-6 rounded border bg-background px-1 text-[12px]"
        >
          {UNDERLYINGS.map((u) => (
            <option key={u}>{u}</option>
          ))}
        </select>
        <button
          type="button"
          disabled={loading}
          onClick={() => load('repick')}
          className="h-6 rounded border px-2 text-[12px] hover:bg-accent disabled:opacity-50"
        >
          Re-pick
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {error && <div className="px-2 py-2 text-[12px] text-destructive">{error}</div>}
        {data && (
          <>
            <div className="border-b px-2 py-1.5 text-[11px] text-muted-foreground tabular-nums">
              {data.underlying} {data.expiry} | spot {fmt(data.spot)} | picked {data.picked_at}
            </div>
            {data.pairs.map((p) => (
              <PairCard key={p.side} pair={p} onPlace={(lots) => place(p.side, lots)} />
            ))}
            <label className="flex items-center gap-1.5 px-2 py-2 text-[12px]">
              <input type="checkbox" checked={data.repick_at_920} onChange={toggleRepick} />
              Pick again at 09:20 (deltas settle after the open)
            </label>
            <div className="px-2 pb-2 text-[11px] text-muted-foreground">
              Short near 0.55 delta, hedge near 0.20. Picked at 09:15 once both legs have traded and
              the bid-ask gap is within 5%. Orders go to Sandbox or Live as the mode switch says.
            </div>
          </>
        )}
      </div>
    </PanelShell>
  )
}
