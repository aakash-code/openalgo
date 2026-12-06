/**
 * Delta spreads on a past day: the bear call and bull put the live rules would
 * have picked at a chosen time, and how each went from there to 15:25.
 *
 * Read-only: nothing here places an order. Prices come from what this server
 * stored (broker ticks where recorded, 1-minute bars otherwise). A day the
 * store lacks can be downloaded from the broker into Historify (Upstox or Dhan).
 */

import { useEffect, useId, useInsertionEffect, useRef, useState } from 'react'
import { deltaSpreadsApi, type PastPair, type PastPickResponse } from '@/api/delta-spreads'
import { spreadFormula } from '@/lib/trading/deltaSpread'

const PROFIT = 'var(--color-green-500)'
const LOSS = 'var(--color-red-500)'

const fmt = (n?: number | null, d = 2) =>
  n == null || !Number.isFinite(n)
    ? '-'
    : n.toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d })
const money = (n: number) => `${n >= 0 ? '+' : '-'}${fmt(Math.abs(n), 0)}`
const clock = (epoch: number) =>
  new Date(epoch * 1000).toLocaleTimeString('en-IN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: 'Asia/Kolkata',
  })
const tone = (n: number) => (n >= 0 ? PROFIT : LOSS)

type ErrorBody = { message?: string; missing?: boolean }

function errorBody(err: unknown): ErrorBody {
  return (err as { response?: { data?: ErrorBody } })?.response?.data ?? {}
}

function errorText(err: unknown): string {
  return errorBody(err).message ?? 'The past spreads could not be read. Try again in a moment.'
}

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))

/** The stretch of a chart to show, in epoch seconds. */
export type ChartWindow = { from: number; to: number }

/** The trading session of an IST day, as the chart window to show. */
export function sessionWindow(day: string): ChartWindow {
  return {
    from: Date.parse(`${day}T09:15:00+05:30`) / 1000,
    to: Date.parse(`${day}T15:30:00+05:30`) / 1000,
  }
}

/** The contracts behind the ready spreads, to check before charting them. */
function legsOf(pairs: PastPair[]): string[] {
  return pairs.flatMap((p) =>
    p.status === 'ready' && p.short && p.hedge ? [p.short.symbol, p.hedge.symbol] : []
  )
}

/** A broker download in progress; total is 0 until the job reports it. */
type Download = { expiry: string; done: number; total: number }

const WARN = 'var(--color-amber-500)'

/** Profit of one lot through the day: shaded above and below zero, with its times. */
export function PnlLine({ points }: { points: { t: number; pnl: number }[] }) {
  const clip = useId()
  if (points.length < 2) return null
  const w = 280
  const h = 56
  const lo = Math.min(0, ...points.map((p) => p.pnl))
  const hi = Math.max(0, ...points.map((p) => p.pnl))
  const span = hi - lo || 1
  const x = (i: number) => (i / (points.length - 1)) * w
  const y = (v: number) => h - ((v - lo) / span) * h
  const line = points.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.pnl).toFixed(1)}`)
  const zero = y(0)
  const area = `${line.join('')}L${w},${zero.toFixed(1)}L0,${zero.toFixed(1)}Z`
  const last = points[points.length - 1].pnl
  return (
    <div>
      <svg
        viewBox={`0 0 ${w} ${h}`}
        className="h-14 w-full"
        preserveAspectRatio="none"
        role="img"
        aria-label={`Profit of one lot from ${clock(points[0].t)} to ${clock(points[points.length - 1].t)}`}
      >
        <defs>
          <clipPath id={`${clip}a`}>
            <rect x={0} y={0} width={w} height={zero} />
          </clipPath>
          <clipPath id={`${clip}b`}>
            <rect x={0} y={zero} width={w} height={h - zero} />
          </clipPath>
        </defs>
        <path
          d={area}
          fill={PROFIT}
          fillOpacity={0.12}
          clipPath={`url(#${CSS.escape(`${clip}a`)})`}
        />
        <path
          d={area}
          fill={LOSS}
          fillOpacity={0.12}
          clipPath={`url(#${CSS.escape(`${clip}b`)})`}
        />
        <line
          x1={0}
          x2={w}
          y1={zero}
          y2={zero}
          stroke="var(--color-muted-foreground)"
          strokeOpacity={0.45}
          strokeDasharray="2 3"
          vectorEffect="non-scaling-stroke"
        />
        <path
          d={line.join('')}
          fill="none"
          stroke={tone(last)}
          strokeWidth={1.25}
          vectorEffect="non-scaling-stroke"
        />
      </svg>
      <div className="flex justify-between text-[10px] text-muted-foreground tabular-nums">
        <span>{clock(points[0].t)}</span>
        <span>{clock(points[points.length - 1].t)}</span>
      </div>
    </div>
  )
}

/** One labelled figure in a small grid. */
function Stat({
  label,
  value,
  color,
  sub,
}: {
  label: string
  value: string
  color?: string
  sub?: string
}) {
  return (
    <div className="min-w-0">
      <div className="truncate whitespace-nowrap text-[10px] uppercase text-muted-foreground">
        {label}
      </div>
      <div className="truncate font-medium" style={color ? { color } : undefined}>
        {value}
      </div>
      {sub && <div className="text-[10px] text-muted-foreground">{sub}</div>}
    </div>
  )
}

function SideChip({ name, bear }: { name: string; bear: boolean }) {
  const c = bear ? LOSS : PROFIT
  return (
    <span
      className="rounded px-1.5 py-px text-[10px] font-semibold uppercase tracking-wide"
      style={{ color: c, backgroundColor: `color-mix(in srgb, ${c} 14%, transparent)` }}
    >
      {name}
    </span>
  )
}

function PastCard({
  pair,
  exchange,
  onChart,
  busy,
}: {
  busy: boolean
  pair: PastPair
  exchange: string
  onChart(formula: string): void
}) {
  const bear = pair.side === 'CE'
  if (pair.status !== 'ready' || !pair.short || !pair.hedge) {
    const gap = pair.status === 'missing'
    return (
      <div className="space-y-1.5 border-b px-3 py-2.5 text-[12px]">
        <SideChip name={pair.name} bear={bear} />
        <div
          className="rounded border-l-2 px-2 py-1.5 text-[11px] leading-snug"
          style={{
            borderColor: gap ? WARN : 'var(--color-muted-foreground)',
            backgroundColor: `color-mix(in srgb, ${gap ? WARN : 'var(--color-muted-foreground)'} 8%, transparent)`,
          }}
        >
          {pair.message === 'Waiting for prices'
            ? 'No strikes met the delta and liquidity rules at that time.'
            : pair.message}
        </div>
      </div>
    )
  }
  const r = pair.replay
  const formula = spreadFormula({ ...pair, status: 'ready' }, exchange)
  const kind = bear ? 'CE' : 'PE'
  return (
    <div className="space-y-2 border-b px-3 py-2.5 text-[12px] tabular-nums">
      <div className="flex items-center gap-1.5">
        <SideChip name={pair.name} bear={bear} />
        <span className="flex-1" />
        {formula && (
          <button
            type="button"
            className="h-6 rounded border px-2 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-50"
            disabled={busy}
            title="Load this spread (sell minus buy) into the selected chart, at this day. Prices not stored yet are downloaded from the broker first."
            onClick={() => onChart(formula)}
          >
            Chart
          </button>
        )}
      </div>

      <div className="grid grid-cols-[2.25rem_1fr_auto_auto] items-baseline gap-x-3 gap-y-0.5">
        <span />
        <span className="text-[10px] uppercase tracking-wide text-muted-foreground">Strike</span>
        <span className="text-right text-[10px] uppercase tracking-wide text-muted-foreground">
          Delta
        </span>
        <span className="text-right text-[10px] uppercase tracking-wide text-muted-foreground">
          Price
        </span>
        <span className="font-medium" style={{ color: LOSS }}>
          Sell
        </span>
        <span>
          {pair.short.strike} {kind}
        </span>
        <span className="text-right text-muted-foreground">{fmt(pair.short.delta, 2)}</span>
        <span className="text-right">{fmt(pair.short.ltp)}</span>
        <span className="font-medium" style={{ color: PROFIT }}>
          Buy
        </span>
        <span>
          {pair.hedge.strike} {kind}
        </span>
        <span className="text-right text-muted-foreground">{fmt(pair.hedge.delta, 2)}</span>
        <span className="text-right">{fmt(pair.hedge.ltp)}</span>
      </div>

      <div className="grid grid-cols-4 gap-1.5 rounded bg-muted/40 px-2 py-1.5">
        <Stat label="Credit" value={fmt(pair.credit)} />
        <Stat label="Max gain" value={fmt(pair.max_profit, 0)} color={PROFIT} />
        <Stat label="Max loss" value={fmt(pair.max_loss, 0)} color={LOSS} />
        <Stat label="Breakeven" value={fmt(pair.breakeven, 0)} />
      </div>

      {r ? (
        <>
          <PnlLine points={r.points} />
          <div className="flex items-baseline justify-between">
            <span className="text-muted-foreground">
              Closed at {clock(r.exit_time)}, 1 lot, after charges
            </span>
            <span className="text-[14px] font-semibold" style={{ color: tone(r.net_pnl) }}>
              {money(r.net_pnl)}
            </span>
          </div>
          <div className="grid grid-cols-4 gap-1.5">
            <Stat label="Gross" value={money(r.gross_pnl)} color={tone(r.gross_pnl)} />
            <Stat label="Charges" value={fmt(r.charges, 0)} />
            <Stat
              label="Best"
              value={money(r.best.pnl)}
              color={tone(r.best.pnl)}
              sub={`at ${clock(r.best.t)}`}
            />
            <Stat
              label="Worst"
              value={money(r.worst.pnl)}
              color={tone(r.worst.pnl)}
              sub={`at ${clock(r.worst.t)}`}
            />
          </div>
          {r.gap && (
            <div
              className="rounded border-l-2 px-2 py-1 text-[11px] leading-snug"
              style={{
                borderColor: WARN,
                backgroundColor: `color-mix(in srgb, ${WARN} 8%, transparent)`,
              }}
            >
              No stored prices from {clock(r.gap.from)} to {clock(r.gap.to)}: the line is flat there
              and best and worst may miss moves in that stretch.
            </div>
          )}
        </>
      ) : (
        <div className="text-[11px] text-muted-foreground">
          No stored prices after the pick time to replay.
        </div>
      )}
    </div>
  )
}

export function DeltaSpreadsPast({
  apiKey,
  underlying,
  onChart,
  onChartBoth,
}: {
  apiKey: string
  underlying: string
  onChart(formula: string, at: ChartWindow): void
  onChartBoth(call: string, put: string, at: ChartWindow): void
}) {
  const [days, setDays] = useState<string[] | null>(null)
  const [day, setDay] = useState('')
  const [at, setAt] = useState('09:20')
  const [result, setResult] = useState<PastPickResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  /** The store lacks the prices for the shown error, so a download may help. */
  const [missing, setMissing] = useState(false)
  const [download, setDownload] = useState<Download | null>(null)
  const [charting, setCharting] = useState(false)
  /** Only the newest request may write, so a slow reply for an old choice is dropped. */
  const seq = useRef(0)
  /** The day list has its own counter, so pressing Show while it loads does not drop it. */
  const daysSeq = useRef(0)

  useEffect(() => {
    const mine = ++daysSeq.current
    seq.current++
    setDays(null)
    setResult(null)
    setError(null)
    deltaSpreadsApi
      .historyDays(apiKey, underlying)
      .then((res) => {
        if (mine !== daysSeq.current) return
        setDays(res.days)
        setDay((typed) => typed || (res.days[0] ?? ''))
      })
      .catch((err) => {
        if (mine === daysSeq.current) setError(errorText(err))
      })
  }, [apiKey, underlying])

  /** Days already downloaded once this session, so a gap the broker cannot fill does not loop. */
  const fetched = useRef(new Set<string>())
  /** What the inputs say now, read when a download that started earlier finishes. */
  const chosen = useRef('')
  useInsertionEffect(() => {
    chosen.current = `${underlying}|${day}`
  })

  const show = async (autoFetch = true) => {
    if (!day) return
    const mine = ++seq.current
    let lacking = false
    setBusy(true)
    setError(null)
    setMissing(false)
    try {
      const res = await deltaSpreadsApi.history(apiKey, underlying, day, at)
      if (mine === seq.current) {
        setResult(res)
        setMissing(res.missing === true)
        lacking = res.missing === true
      }
    } catch (err) {
      if (mine === seq.current) {
        setResult(null)
        setError(errorText(err))
        setMissing(errorBody(err).missing === true)
        lacking = errorBody(err).missing === true
      }
    } finally {
      setBusy(false)
    }
    const key = `${underlying}|${day}`
    if (lacking && autoFetch && mine === seq.current && !fetched.current.has(key)) {
      fetched.current.add(key)
      await fetchFromBroker()
    }
  }

  /** Fetch the day's expiry from the broker into Historify, then show the pick. */
  /** Download one day's expiry from the broker into Historify; true when it finished. */
  const downloadDay = async (forDay: string): Promise<boolean> => {
    fetched.current.add(`${underlying}|${forDay}`)
    setError(null)
    setDownload({ expiry: '', done: 0, total: 0 })
    try {
      const job = await deltaSpreadsApi.historyDownload(apiKey, underlying, forDay)
      for (;;) {
        await wait(2000)
        const st = await deltaSpreadsApi.historyDownloadStatus(apiKey, job.job_id)
        setDownload({ expiry: job.expiry, done: st.done, total: st.total })
        if (!['pending', 'running'].includes(st.state)) break
      }
      setDownload(null)
      return true
    } catch (err) {
      setDownload(null)
      setError(errorText(err))
      setMissing(false)
      return false
    }
  }

  const fetchFromBroker = async () => {
    if (!day) return
    // The trader may have chosen another day or index meanwhile: the
    // finished download is kept, but only the day still on screen is shown.
    if ((await downloadDay(day)) && chosen.current === `${underlying}|${day}`) await show(false)
  }

  /**
   * Chart past spreads only once every leg has that day's bars stored: a leg
   * with none is downloaded from the broker first, so the chart never opens
   * on an empty or partial day.
   */
  const chartWhenStored = async (legs: string[], go: () => void) => {
    if (!result) return
    const { day: on, exchange } = result
    setCharting(true)
    try {
      const counts = await Promise.all(
        legs.map((sym) => deltaSpreadsApi.barsOn(apiKey, sym, exchange, on).catch(() => 0))
      )
      if (counts.some((n) => n === 0) && !(await downloadDay(on))) return
      go()
    } finally {
      setCharting(false)
    }
  }

  const formulaFor = (side: 'CE' | 'PE') => {
    const p = result?.pairs.find((x) => x.side === side)
    return p && result && p.status === 'ready'
      ? spreadFormula({ ...p, status: 'ready' }, result.exchange)
      : null
  }
  const callF = formulaFor('CE')
  const putF = formulaFor('PE')
  const bothFormulas = callF && putF ? ([callF, putF] as const) : null

  const total = result?.pairs.reduce((s, p) => s + (p.replay?.net_pnl ?? 0), 0) ?? 0

  return (
    <div>
      <div className="flex items-center gap-1.5 border-b px-2 py-2 text-[12px]">
        <input
          type="date"
          aria-label="Past day"
          list="oa-past-days"
          value={day}
          max={new Date(Date.now() - 86_400_000).toISOString().slice(0, 10)}
          onChange={(e) => setDay(e.target.value)}
          title="Any past trading day. Stored days open at once; for any other day the prices are downloaded from the broker first (Upstox or Dhan login)."
          className="h-7 min-w-0 flex-1 rounded border bg-background px-1 tabular-nums"
        />
        <datalist id="oa-past-days">
          {days?.map((d) => (
            <option key={d} value={d} />
          ))}
        </datalist>
        <input
          type="time"
          aria-label="Pick time"
          min="09:16"
          max="15:20"
          value={at}
          onChange={(e) => setAt(e.target.value)}
          className="h-7 w-[6.4rem] shrink-0 rounded border bg-background px-1 tabular-nums"
        />
        <button
          type="button"
          disabled={!day || busy}
          onClick={() => show()}
          className="h-7 shrink-0 rounded bg-primary px-2 font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
        >
          {busy ? 'Reading...' : 'Show'}
        </button>
      </div>

      {days === null && !error && (
        <div className="px-3 py-3 text-[12px] leading-relaxed text-muted-foreground">
          Finding days with stored {underlying} option prices...
        </div>
      )}
      {error && (
        <div className="px-3 pt-2.5 pb-1.5 text-[12px] leading-snug text-destructive">{error}</div>
      )}
      {missing && !download && (
        <div className="px-3 pb-2.5">
          <button
            type="button"
            onClick={() => fetchFromBroker()}
            title="Downloads that day's calls and puts near the index from your broker into Historify. Needs an Upstox or Dhan login."
            className="h-7 rounded border px-2.5 text-[12px] font-medium hover:bg-accent"
          >
            Download from broker
          </button>
        </div>
      )}
      {download && (
        <div className="space-y-1.5 border-b px-3 py-2.5 text-[12px]" aria-live="polite">
          <div className="font-medium">Downloading from the broker</div>
          <div className="text-[11px] text-muted-foreground">
            {underlying} option prices for this day are not stored yet.{' '}
            {download.total
              ? `Fetching the ${download.expiry} contracts near the index: ${download.done} of ${download.total}.`
              : 'Finding the contracts to fetch...'}
          </div>
          <div
            className="h-1 overflow-hidden rounded bg-muted"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={download.total || 1}
            aria-valuenow={download.done}
          >
            <div
              className="h-full bg-primary transition-[width] duration-500"
              style={{
                width: `${download.total ? Math.max(4, (download.done / download.total) * 100) : 4}%`,
              }}
            />
          </div>
          <div className="text-[10px] text-muted-foreground">
            It continues on its own: the spreads or the chart open when it finishes. Usually 2 to 5
            minutes.
          </div>
        </div>
      )}
      {days?.length === 0 && !error && (
        <div className="px-3 py-3 text-[12px] leading-relaxed text-muted-foreground">
          No {underlying} option prices are stored yet. Choose a day and press Show; if the prices
          are missing, you can download them from the broker.
        </div>
      )}
      {days && days.length > 0 && !result && !error && (
        <div className="px-3 py-3 text-[12px] leading-relaxed text-muted-foreground">
          Choose a day and a time to see the spreads the morning rules would have picked then, and
          how each went to 15:25.
        </div>
      )}

      {result && (
        <>
          <div className="space-y-0.5 border-b px-3 py-2 tabular-nums">
            <div className="flex items-baseline gap-1.5 text-[12px]">
              <span className="font-medium">
                {new Date(`${result.day}T00:00:00`).toLocaleDateString('en-IN', {
                  weekday: 'short',
                  day: '2-digit',
                  month: 'short',
                  year: 'numeric',
                })}{' '}
                at {result.picked_at}
              </span>
              <span className="flex-1" />
              <span
                className="rounded border px-1 text-[10px] text-muted-foreground"
                title={
                  result.source === 'ticks'
                    ? 'Prices and bid-ask from recorded ticks; deltas worked out with Black-76'
                    : 'Prices from 1-minute closes; deltas worked out with Black-76'
                }
              >
                {result.source === 'ticks' ? 'Recorded ticks' : '1-min bars'}
              </span>
            </div>
            <div className="flex items-baseline gap-1.5 text-[11px] text-muted-foreground">
              <span className="flex-1">
                {result.underlying} {result.expiry} expiry · forward {fmt(result.forward)} · lot{' '}
                {result.lotsize}
              </span>
              {bothFormulas && (
                <button
                  type="button"
                  className="h-6 shrink-0 rounded border px-2 text-[11px] hover:bg-accent hover:text-foreground disabled:opacity-50"
                  title="Two charts side by side, the bear call on the left and the bull put on the right, at this day"
                  disabled={charting || download !== null}
                  onClick={() =>
                    chartWhenStored(legsOf(result.pairs), () =>
                      onChartBoth(bothFormulas[0], bothFormulas[1], sessionWindow(result.day))
                    )
                  }
                >
                  Chart both
                </button>
              )}
            </div>
          </div>
          {result.pairs.map((p) => (
            <PastCard
              key={p.side}
              pair={p}
              exchange={result.exchange}
              busy={charting || download !== null}
              onChart={(f) =>
                chartWhenStored(legsOf([p]), () => onChart(f, sessionWindow(result.day)))
              }
            />
          ))}
          {result.pairs.some((p) => p.replay) && (
            <div className="m-3 space-y-1 rounded border bg-muted/40 px-3 py-2 text-[12px] tabular-nums">
              <div className="flex items-baseline justify-between">
                <span className="font-medium">Both spreads, after charges</span>
                <span className="text-[14px] font-semibold" style={{ color: tone(total) }}>
                  {money(total)}
                </span>
              </div>
              <div className="text-[10px] leading-snug text-muted-foreground">
                Filled at last traded prices. Selling at the bid and buying at the ask would have
                cost about Rs 20 to 60 more per lot for the round trip.
              </div>
            </div>
          )}
        </>
      )}
    </div>
  )
}
