/**
 * Morning delta spreads: what you hold, and today's two picks.
 *
 * Two sections, in the order a trader looks during the day:
 * - Positions: the credit spreads held, read from the position book, priced
 *   live from the feed, with one-click Exit (short bought back first) and Flip.
 * - Today's picks: the bear call and bull put the server picked by delta at
 *   09:15 (and 09:20), priced live, with Place (hedge bought first) and Chart.
 *
 * Every order is a confirmed click; the confirm says Sandbox or Live and the
 * money at risk. Profit and loss use the green and red the terminal uses for
 * gains elsewhere, through Tailwind's colour variables (see tokens.test.ts for
 * why the raw theme tokens cannot be wrapped in hsl()).
 */

import { RefreshCw, Settings2 } from 'lucide-react'
import {
  type ButtonHTMLAttributes,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import {
  type DeltaPair,
  type DeltaSpreadsResponse,
  deltaSpreadsApi,
  type OpenSpread,
} from '@/api/delta-spreads'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { useMarketData } from '@/hooks/useMarketData'
import { spreadFormula } from '@/lib/trading/deltaSpread'
import { cn } from '@/lib/utils'
import { useThemeStore } from '@/stores/themeStore'
import { showToast } from '@/utils/toast'
import { type ChartWindow, DeltaSpreadsPast } from './DeltaSpreadsPast'
import { PANEL_HEADER, PanelShell } from './panelShell'

const UNDERLYINGS = ['NIFTY', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY', 'SENSEX', 'BANKEX'] as const
/** Matches the server's limit; a larger size is refused there too. */
const MAX_LOTS = 50
const REFRESH_MS = 30_000
const POSITIONS_MS = 15_000

const PROFIT = 'var(--color-green-500)'
const LOSS = 'var(--color-red-500)'

const fmt = (n?: number | null, d = 2) =>
  n == null || !Number.isFinite(n)
    ? '-'
    : n.toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d })
const money = (n: number) => `${n >= 0 ? '+' : '-'}${fmt(Math.abs(n), 0)}`

function errorText(err: unknown): string {
  const data = (err as { response?: { data?: { message?: string } } })?.response?.data
  return data?.message ?? 'The spreads could not be read. Try again in a moment.'
}

type Live = (symbol: string, fallback: number) => number

/** Side tag: a bear call is a bearish view, a bull put a bullish one. */
function SideTag({ side }: { side: 'CE' | 'PE' }) {
  const bear = side === 'CE'
  return (
    <span
      className="rounded px-1 py-px text-[10px] font-semibold uppercase tracking-wide"
      style={{
        color: bear ? LOSS : PROFIT,
        backgroundColor: `color-mix(in srgb, ${bear ? LOSS : PROFIT} 14%, transparent)`,
      }}
    >
      {bear ? 'Bear call' : 'Bull put'}
    </span>
  )
}

/** Where a position stands between its max loss (left) and max profit (right). */
function RangeBar({
  pnl,
  maxProfit,
  maxLoss,
}: {
  pnl: number
  maxProfit: number
  maxLoss: number
}) {
  const span = maxProfit + maxLoss
  if (!(span > 0)) return null
  const at = Math.min(1, Math.max(0, (pnl + maxLoss) / span))
  const zero = maxLoss / span
  return (
    <div
      className="relative h-1.5 rounded-full bg-muted"
      title="Max loss on the left, max profit on the right"
    >
      <div
        className="absolute inset-y-0 w-px bg-muted-foreground/50"
        style={{ left: `${zero * 100}%` }}
      />
      <div
        className="absolute inset-y-0 rounded-full"
        style={{
          left: `${Math.min(at, zero) * 100}%`,
          width: `${Math.abs(at - zero) * 100}%`,
          backgroundColor: pnl >= 0 ? PROFIT : LOSS,
        }}
      />
    </div>
  )
}

function Btn({
  kind = 'quiet',
  className,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { kind?: 'primary' | 'quiet' | 'danger' }) {
  return (
    <button
      type="button"
      className={cn(
        'h-6 whitespace-nowrap rounded px-2 text-[12px] disabled:opacity-50',
        kind === 'primary' && 'bg-primary font-medium text-primary-foreground hover:bg-primary/90',
        kind === 'quiet' && 'border text-muted-foreground hover:bg-accent hover:text-foreground',
        kind === 'danger' && 'border border-current font-medium hover:bg-accent',
        className
      )}
      style={kind === 'danger' ? { color: LOSS } : undefined}
      {...rest}
    />
  )
}

/** The confirm step every order goes through. */
function Confirm({
  children,
  busy,
  onCancel,
  onConfirm,
}: {
  children: ReactNode
  busy: boolean
  onCancel(): void
  onConfirm(): void
}) {
  return (
    <div className="space-y-1.5 rounded border bg-muted/40 p-2 text-[12px]">
      <div>{children}</div>
      <div className="flex justify-end gap-1.5">
        <Btn disabled={busy} onClick={onCancel}>
          Cancel
        </Btn>
        <Btn kind="primary" disabled={busy} onClick={onConfirm}>
          {busy ? 'Working...' : 'Confirm'}
        </Btn>
      </div>
    </div>
  )
}

function useWhere() {
  const appMode = useThemeStore((st) => st.appMode)
  return appMode === 'analyzer' ? 'Sandbox' : 'Live'
}

/* ── positions ──────────────────────────────────────────────────────────── */

interface Priced extends OpenSpread {
  liveNow: number
  livePnl: number
  maxProfit: number
  maxLoss: number
}

function PositionRow({
  sp,
  flipTo,
  charted,
  onExit,
  onFlip,
  onChart,
}: {
  sp: Priced
  flipTo: DeltaPair | undefined
  charted: string | undefined
  onExit(): Promise<void>
  onFlip(): Promise<void>
  onChart(): void
}) {
  const where = useWhere()
  const [asking, setAsking] = useState<'exit' | 'flip' | null>(null)
  const [busy, setBusy] = useState(false)
  const pctOfMax = sp.livePnl >= 0 ? sp.livePnl / sp.maxProfit : sp.livePnl / sp.maxLoss
  const run = async () => {
    setBusy(true)
    try {
      await (asking === 'flip' ? onFlip() : onExit())
    } finally {
      setBusy(false)
      setAsking(null)
    }
  }
  const flipReady = flipTo?.status === 'ready' && flipTo.short && flipTo.hedge
  return (
    <div className="space-y-1.5 border-b px-2 py-2 text-[12px]">
      <div className="flex items-center gap-1.5">
        <SideTag side={sp.side} />
        <span className="tabular-nums">
          {fmt(sp.short.strike, 0)} / {fmt(sp.hedge.strike, 0)}
        </span>
        <span className="text-muted-foreground">{sp.qty} qty</span>
        <span className="flex-1" />
        <span
          className="font-semibold tabular-nums"
          style={{ color: sp.livePnl >= 0 ? PROFIT : LOSS }}
        >
          {money(sp.livePnl)}
        </span>
      </div>
      <RangeBar pnl={sp.livePnl} maxProfit={sp.maxProfit} maxLoss={sp.maxLoss} />
      <div className="flex text-[11px] text-muted-foreground tabular-nums">
        <span>
          Credit {fmt(sp.entry_credit)} → now {fmt(sp.liveNow)}
        </span>
        <span className="flex-1" />
        <span>{Number.isFinite(pctOfMax) ? `${Math.round(pctOfMax * 100)}% of max` : ''}</span>
      </div>
      {asking === 'exit' && (
        <Confirm busy={busy} onCancel={() => setAsking(null)} onConfirm={run}>
          Exit {sp.qty} qty in <b>{where}</b>: buy back {fmt(sp.short.strike, 0)} {sp.side} first,
          then sell {fmt(sp.hedge.strike, 0)} {sp.side}. Now {money(sp.livePnl)}.
        </Confirm>
      )}
      {asking === 'flip' && flipReady && flipTo && (
        <Confirm busy={busy} onCancel={() => setAsking(null)} onConfirm={run}>
          Flip in <b>{where}</b>: exit this spread (short first), then open the{' '}
          {flipTo.name.toLowerCase()} sell {fmt(flipTo.short?.strike, 0)} / buy{' '}
          {fmt(flipTo.hedge?.strike, 0)} {flipTo.side}, {sp.qty} qty (hedge first). New max loss{' '}
          {fmt(((flipTo.width ?? 0) - (flipTo.credit ?? 0)) * sp.qty, 0)}.
        </Confirm>
      )}
      {!asking && (
        <div className="flex gap-1.5">
          <Btn kind="danger" className="flex-1" onClick={() => setAsking('exit')}>
            Exit
          </Btn>
          <Btn
            disabled={!flipReady}
            onClick={() => setAsking('flip')}
            title={flipReady ? undefined : 'The other side has no ready pick. Press re-pick first.'}
          >
            Flip
          </Btn>
          <Btn
            onClick={onChart}
            title="Load this spread (sold minus bought) into the selected chart"
          >
            {charted ?? 'Chart'}
          </Btn>
        </div>
      )}
    </div>
  )
}

/* ── today's picks ──────────────────────────────────────────────────────── */

function PickCard({
  pair,
  live,
  charted,
  onPlace,
  onChart,
}: {
  pair: DeltaPair
  live: Live
  charted: string | undefined
  onPlace(lots: number): Promise<void>
  onChart(): void
}) {
  const where = useWhere()
  const [lots, setLots] = useState(1)
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)

  if (pair.status !== 'ready' || !pair.short || !pair.hedge) {
    return (
      <div className="space-y-0.5 border-b px-2 py-2 text-[12px]">
        <SideTag side={pair.side} />
        <div className="text-muted-foreground">{pair.message ?? 'Waiting for prices'}</div>
        <div className="text-[11px] text-muted-foreground">
          Picked automatically once both strikes trade with a tight bid-ask, or press the re-pick
          button.
        </div>
      </div>
    )
  }

  const short = pair.short
  const hedge = pair.hedge
  const lot = pair.lotsize ?? 0
  const sLtp = live(short.symbol, short.ltp)
  const hLtp = live(hedge.symbol, hedge.ltp)
  const credit = sLtp - hLtp
  const width = pair.width ?? 0
  const be = pair.side === 'CE' ? short.strike + credit : short.strike - credit
  const maxProfit = credit * lot
  const maxLoss = (width - credit) * lot
  const moved = Math.abs(credit - (pair.credit ?? credit)) >= 0.05

  const place = async () => {
    setBusy(true)
    try {
      await onPlace(lots)
    } finally {
      setBusy(false)
      setConfirming(false)
    }
  }
  const legRow = (label: 'Sell' | 'Buy', l: typeof short, price: number) => (
    <div className="grid grid-cols-[2.25rem_1fr_2.75rem_3.75rem] items-center gap-x-1.5 tabular-nums">
      <span className="text-muted-foreground">{label}</span>
      <span>
        {fmt(l.strike, 0)} {pair.side}
      </span>
      <span
        className={cn('text-right', !l.in_band && 'text-amber-600')}
        title={l.in_band ? 'Delta' : 'Delta outside the target band'}
      >
        {l.delta.toFixed(2)}
      </span>
      <span className="text-right">{fmt(price)}</span>
    </div>
  )
  const stat = (label: string, value: string, color?: string) => (
    <div className="flex items-baseline justify-between gap-1">
      <span className="text-muted-foreground">{label}</span>
      <span className="tabular-nums" style={color ? { color } : undefined}>
        {value}
      </span>
    </div>
  )

  return (
    <div className="space-y-1.5 border-b px-2 py-2 text-[12px]">
      <div className="flex items-center gap-1.5">
        <SideTag side={pair.side} />
        <span className="text-[11px] text-muted-foreground">
          profits {pair.side === 'CE' ? 'below' : 'above'} {fmt(be)}
        </span>
      </div>
      <div className="space-y-0.5">
        <div className="grid grid-cols-[2.25rem_1fr_2.75rem_3.75rem] gap-x-1.5 text-[10px] uppercase tracking-wide text-muted-foreground">
          <span />
          <span>Strike</span>
          <span className="text-right">Delta</span>
          <span className="text-right">Price</span>
        </div>
        {legRow('Sell', short, sLtp)}
        {legRow('Buy', hedge, hLtp)}
      </div>
      <div className="grid grid-cols-2 gap-x-3 gap-y-0.5 text-[11px]">
        {stat('Credit', `${fmt(credit)}${moved ? ` (was ${fmt(pair.credit)})` : ''}`)}
        {stat('Break-even', fmt(be))}
        {stat('Max profit', fmt(maxProfit, 0), PROFIT)}
        {stat('Max loss', fmt(maxLoss, 0), LOSS)}
      </div>
      {confirming ? (
        <Confirm busy={busy} onCancel={() => setConfirming(false)} onConfirm={place}>
          Place {lots * lot} qty in <b>{where}</b>: buy {fmt(hedge.strike, 0)} {pair.side} first,
          then sell {fmt(short.strike, 0)} {pair.side}. Max loss {fmt(maxLoss * lots, 0)}, max
          profit {fmt(maxProfit * lots, 0)}.
        </Confirm>
      ) : (
        <div className="flex items-center gap-1.5">
          <label className="text-muted-foreground" htmlFor={`ds-lots-${pair.side}`}>
            Lots
          </label>
          <input
            id={`ds-lots-${pair.side}`}
            type="number"
            min={1}
            max={MAX_LOTS}
            value={lots}
            onChange={(e) =>
              setLots(Math.min(MAX_LOTS, Math.max(1, Math.floor(Number(e.target.value)) || 1)))
            }
            className="h-6 w-12 rounded border bg-background px-1 tabular-nums"
          />
          <Btn onClick={onChart} title="Load this spread (sell minus buy) into the selected chart">
            {charted ?? 'Chart'}
          </Btn>
          <span className="flex-1" />
          <Btn kind="primary" onClick={() => setConfirming(true)}>
            Place
          </Btn>
        </div>
      )}
    </div>
  )
}

/* ── panel ──────────────────────────────────────────────────────────────── */

function DeltaTargets({
  shortDelta,
  hedgeDelta,
  onSave,
}: {
  shortDelta: number
  hedgeDelta: number
  onSave: (shortDelta: number, hedgeDelta: number) => void
}) {
  const [sell, setSell] = useState(String(shortDelta))
  const [buy, setBuy] = useState(String(hedgeDelta))
  const s = Number(sell)
  const b = Number(buy)
  const problem = !(s >= 0.3 && s <= 0.8)
    ? 'Sell delta between 0.30 and 0.80'
    : !(b >= 0.05 && b <= 0.45)
      ? 'Buy delta between 0.05 and 0.45'
      : s - b < 0.1 - 1e-9
        ? 'Buy delta at least 0.10 below sell'
        : null
  const changed = s !== shortDelta || b !== hedgeDelta
  return (
    <div className="space-y-1.5 border-b pb-2">
      <div className="flex items-center gap-2">
        <label className="flex flex-1 flex-col gap-0.5">
          <span className="text-muted-foreground">Sell delta</span>
          <input
            type="number"
            step="0.05"
            min="0.3"
            max="0.8"
            value={sell}
            onChange={(e) => setSell(e.target.value)}
            className="h-6 rounded border bg-background px-1 tabular-nums"
          />
        </label>
        <label className="flex flex-1 flex-col gap-0.5">
          <span className="text-muted-foreground">Buy delta</span>
          <input
            type="number"
            step="0.05"
            min="0.05"
            max="0.45"
            value={buy}
            onChange={(e) => setBuy(e.target.value)}
            className="h-6 rounded border bg-background px-1 tabular-nums"
          />
        </label>
      </div>
      {problem && <p className="text-[11px] text-destructive">{problem}</p>}
      <button
        type="button"
        disabled={!!problem || !changed}
        onClick={() => onSave(s, b)}
        className="h-6 w-full rounded bg-primary text-[12px] text-primary-foreground disabled:opacity-50"
      >
        Save and pick again
      </button>
    </div>
  )
}

interface PanelProps {
  apiKey: string
  /** Loads a spread formula into the focused chart, scrolled to `at` when given. */
  onChart(formula: string, at?: ChartWindow): void
  /** Switches to two charts side by side and loads the call and put spreads. */
  onChartBoth(call: string, put: string, at?: ChartWindow): void
}

function SectionTitle({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="flex items-center gap-1.5 border-b bg-muted/30 px-2 py-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
      <span className="flex-1">{children}</span>
      {right}
    </div>
  )
}

/** Today's picks, the open spreads, live prices for both, and the order actions. */
function useDeltaSpreads(apiKey: string, underlying: string) {
  const [data, setData] = useState<DeltaSpreadsResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState<OpenSpread[]>([])
  /** Only the newest request may write: a reply for the previous underlying is dropped. */
  const seq = useRef(0)
  const posSeq = useRef(0)

  const load = useCallback(
    async (action: 'get' | 'repick') => {
      const mine = ++seq.current
      setLoading(true)
      try {
        const res = await deltaSpreadsApi.get(apiKey, underlying, action)
        if (mine !== seq.current) return
        setData(res)
        setError(null)
      } catch (err) {
        if (mine === seq.current) setError(errorText(err))
      } finally {
        if (mine === seq.current) setLoading(false)
      }
    },
    [apiKey, underlying]
  )

  const loadOpen = useCallback(async () => {
    const mine = ++posSeq.current
    try {
      const res = await deltaSpreadsApi.positions(apiKey, underlying)
      if (mine === posSeq.current) setOpen(res.spreads ?? [])
    } catch {
      // A failed refresh keeps the last list; the next one tries again.
    }
  }, [apiKey, underlying])

  // The pick is cached on the server, so a poll costs no broker call. Both
  // polls skip while the tab is hidden; prices between them come from the feed.
  useEffect(() => {
    setData(null)
    setError(null)
    setOpen([])
    load('get')
    loadOpen()
    const pick = window.setInterval(() => {
      if (!document.hidden) load('get')
    }, REFRESH_MS)
    const pos = window.setInterval(() => {
      if (!document.hidden) loadOpen()
    }, POSITIONS_MS)
    return () => {
      window.clearInterval(pick)
      window.clearInterval(pos)
      seq.current++
      posSeq.current++
    }
  }, [load, loadOpen])

  // Live prices for every leg on screen, from the shared feed.
  const exchange =
    data?.exchange ?? (underlying === 'SENSEX' || underlying === 'BANKEX' ? 'BFO' : 'NFO')
  const legs = useMemo(() => {
    const set = new Set<string>()
    for (const p of data?.pairs ?? []) {
      if (p.short) set.add(p.short.symbol)
      if (p.hedge) set.add(p.hedge.symbol)
    }
    for (const o of open) {
      set.add(o.short.symbol)
      set.add(o.hedge.symbol)
    }
    return [...set].sort().map((symbol) => ({ symbol, exchange }))
  }, [data, open, exchange])
  const { data: feed, isConnected } = useMarketData({
    symbols: legs,
    mode: 'LTP',
    enabled: legs.length > 0,
  })
  const live = useCallback<Live>(
    (symbol, fallback) => {
      const ltp = feed.get(`${exchange}:${symbol}`)?.data.ltp
      return typeof ltp === 'number' && ltp > 0 ? ltp : fallback
    },
    [feed, exchange]
  )

  const priced: Priced[] = useMemo(
    () =>
      open.map((o) => {
        const liveNow = live(o.short.symbol, NaN) - live(o.hedge.symbol, NaN)
        const now = Number.isFinite(liveNow) ? liveNow : o.now
        const width = Math.abs(o.hedge.strike - o.short.strike)
        return {
          ...o,
          liveNow: now,
          livePnl: (o.entry_credit - now) * o.qty,
          maxProfit: o.entry_credit * o.qty,
          maxLoss: (width - o.entry_credit) * o.qty,
        }
      }),
    [open, live]
  )
  const totalPnl = priced.reduce((a, p) => a + p.livePnl, 0)
  const totalMaxLoss = priced.reduce((a, p) => a + p.maxLoss, 0)

  const run = async (work: () => Promise<string>) => {
    try {
      showToast.success(await work())
    } catch (err) {
      showToast.error(errorText(err))
    } finally {
      loadOpen()
    }
  }
  const place = (side: 'CE' | 'PE', lots: number) =>
    run(async () => {
      const res = await deltaSpreadsApi.place(apiKey, underlying, side, lots)
      return `Spread placed: ${res.quantity} qty, hedge bought first`
    })
  const exitSide = (side: 'CE' | 'PE') =>
    run(async () => {
      const res = await deltaSpreadsApi.exit(apiKey, underlying, side)
      return `Spread closed: ${res.closed_qty} qty, short bought back first`
    })
  const flipSide = (side: 'CE' | 'PE') =>
    run(async () => {
      const res = await deltaSpreadsApi.flip(apiKey, underlying, side)
      return `Flipped: closed ${res.closed_qty} qty, opened ${res.opened_side === 'CE' ? 'bear call' : 'bull put'} ${res.opened_qty} qty`
    })

  return {
    data,
    setData,
    error,
    loading,
    load,
    exchange,
    live,
    isConnected,
    priced,
    totalPnl,
    totalMaxLoss,
    place,
    exitSide,
    flipSide,
  }
}

export function DeltaSpreadsPanel({ apiKey, onChart, onChartBoth }: PanelProps) {
  const [underlying, setUnderlying] = useState<string>('NIFTY')
  const [mode, setMode] = useState<'live' | 'past'>('live')
  /** Which spread formula was last sent to which chart, so the button can say so. */
  const [charted, setCharted] = useState<Record<string, string>>({})
  const {
    data,
    setData,
    error,
    loading,
    load,
    exchange,
    live,
    isConnected,
    priced,
    totalPnl,
    totalMaxLoss,
    place,
    exitSide,
    flipSide,
  } = useDeltaSpreads(apiKey, underlying)

  const chartOne = (formula: string | null) => {
    if (!formula) return
    onChart(formula)
    setCharted({ [formula]: 'On chart' })
  }
  const ce = data?.pairs.find((p) => p.side === 'CE')
  const pe = data?.pairs.find((p) => p.side === 'PE')
  const chartBoth = () => {
    const a = ce && data ? spreadFormula(ce, data.exchange) : null
    const b = pe && data ? spreadFormula(pe, data.exchange) : null
    if (!a || !b) return
    onChartBoth(a, b)
    setCharted({ [a]: 'Left chart', [b]: 'Right chart' })
  }
  const formulaOf = (o: OpenSpread) => `${exchange}:${o.short.symbol}-${exchange}:${o.hedge.symbol}`

  const toggleRepick = async () => {
    if (!data) return
    const next = !data.repick_at_920
    try {
      await deltaSpreadsApi.setRepick(apiKey, next)
      setData((d) => (d ? { ...d, repick_at_920: next } : d))
    } catch (err) {
      showToast.error(errorText(err))
    }
  }

  const saveDeltas = async (shortDelta: number, hedgeDelta: number) => {
    try {
      const t = await deltaSpreadsApi.setDeltas(apiKey, shortDelta, hedgeDelta)
      setData((d) => (d ? { ...d, short_delta: t.short_delta, hedge_delta: t.hedge_delta } : d))
      showToast.success(`Deltas saved: sell ${t.short_delta}, buy ${t.hedge_delta}. Picking again.`)
      load('repick')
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
          aria-label="Re-pick now"
          title="Re-pick: read the option chain again now"
          disabled={loading}
          onClick={() => load('repick')}
          className="grid h-6 w-6 place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-50"
        >
          <RefreshCw className={cn('h-3.5 w-3.5', loading && 'animate-spin')} />
        </button>
        <Popover>
          <PopoverTrigger asChild>
            <button
              type="button"
              aria-label="Delta spreads settings"
              className="grid h-6 w-6 place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <Settings2 className="h-3.5 w-3.5" />
            </button>
          </PopoverTrigger>
          <PopoverContent align="end" className="w-64 space-y-2 p-3 text-[12px]">
            <label className="flex items-start gap-1.5">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={data?.repick_at_920 ?? true}
                disabled={!data}
                onChange={toggleRepick}
              />
              Pick again at 09:20, once deltas settle after the open
            </label>
            {data && (
              <DeltaTargets
                key={`${data.short_delta}-${data.hedge_delta}`}
                shortDelta={data.short_delta ?? 0.55}
                hedgeDelta={data.hedge_delta ?? 0.2}
                onSave={saveDeltas}
              />
            )}
            <p className="text-[11px] text-muted-foreground">
              Sell near {(data?.short_delta ?? 0.55).toFixed(2)} delta, buy near{' '}
              {(data?.hedge_delta ?? 0.2).toFixed(2)}, nearest weekly expiry. Picked at 09:15 once
              both strikes trade with a bid-ask gap within 5%. Entry buys the hedge first; exit buys
              back the short first. On the chart, a falling spread is profit for you.
            </p>
          </PopoverContent>
        </Popover>
      </div>

      <div role="tablist" aria-label="Delta spreads view" className="flex border-b text-[12px]">
        {(
          [
            ['live', 'Live'],
            ['past', 'Past day'],
          ] as const
        ).map(([m, label]) => (
          <button
            key={m}
            type="button"
            role="tab"
            aria-selected={mode === m}
            onClick={() => setMode(m)}
            className={cn(
              'h-7 flex-1 border-b-2 border-transparent text-muted-foreground hover:text-foreground',
              mode === m && 'border-primary font-medium text-foreground'
            )}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {mode === 'past' ? (
          <DeltaSpreadsPast
            apiKey={apiKey}
            underlying={underlying}
            onChart={onChart}
            onChartBoth={onChartBoth}
          />
        ) : (
          <>
            {data && (
              <div className="flex items-center gap-1.5 border-b px-2 py-1 text-[11px] text-muted-foreground tabular-nums">
                <span
                  className="h-1.5 w-1.5 shrink-0 rounded-full"
                  style={{
                    backgroundColor: isConnected ? PROFIT : 'var(--color-muted-foreground)',
                  }}
                  title={
                    isConnected
                      ? 'Prices are live'
                      : 'Prices as of the pick; the live feed is not connected'
                  }
                />
                <span>
                  {data.expiry} · spot {fmt(data.spot)} · picked {data.picked_at}
                  {data.reason === 'manual'
                    ? ' (re-pick)'
                    : data.reason === '09:15' || data.reason === '09:20'
                      ? ' (auto)'
                      : ''}
                </span>
              </div>
            )}

            {priced.length > 0 && (
              <>
                <SectionTitle
                  right={
                    <span className="normal-case tracking-normal tabular-nums">
                      <span
                        className="font-semibold"
                        style={{ color: totalPnl >= 0 ? PROFIT : LOSS }}
                      >
                        {money(totalPnl)}
                      </span>
                      <span className="text-muted-foreground">
                        {' '}
                        · max loss {fmt(totalMaxLoss, 0)}
                      </span>
                    </span>
                  }
                >
                  Positions
                </SectionTitle>
                {priced.map((sp) => (
                  <PositionRow
                    key={`${sp.short.symbol}-${sp.hedge.symbol}`}
                    sp={sp}
                    flipTo={sp.side === 'CE' ? pe : ce}
                    charted={charted[formulaOf(sp)]}
                    onExit={() => exitSide(sp.side)}
                    onFlip={() => flipSide(sp.side)}
                    onChart={() => chartOne(formulaOf(sp))}
                  />
                ))}
              </>
            )}

            <SectionTitle
              right={
                data && (
                  <button
                    type="button"
                    className="normal-case tracking-normal text-foreground hover:underline disabled:opacity-50"
                    disabled={data.pairs.some((p) => p.status !== 'ready')}
                    onClick={chartBoth}
                  >
                    Chart both
                  </button>
                )
              }
            >
              Today's picks
            </SectionTitle>
            {error && <div className="px-2 py-2 text-[12px] text-destructive">{error}</div>}
            {!data && !error && (
              <div className="px-2 py-3 text-[12px] text-muted-foreground">
                Reading the {underlying} option chain...
              </div>
            )}
            {data?.pairs.map((p) => (
              <PickCard
                key={p.side}
                pair={p}
                live={live}
                charted={charted[spreadFormula(p, data.exchange) ?? '']}
                onPlace={(lots) => place(p.side, lots)}
                onChart={() => chartOne(spreadFormula(p, data.exchange))}
              />
            ))}
          </>
        )}
      </div>
    </PanelShell>
  )
}
