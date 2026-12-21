/**
 * The StockMojo reading of Vega Analysis, laid out and labelled as
 * StockMojo's own Vega Analysis page is, so the two read the same: a settings
 * column (Live or Historical, date, expiry, timeframe, view, strike mode), the
 * chart with its legend toggles and tooltip, and the minute table.
 *
 * Every number comes from /vegaanalysis/api/data. When StockMojo cannot answer,
 * the reason is shown where the chart would be; no other calculation is drawn
 * in its place, because it would not match StockMojo's page.
 */

import {
  type Chart,
  type CrosshairMoveEvent,
  createChart,
  type SeriesApi,
  withAlpha,
} from 'openalgo-charts'
import {
  useCallback,
  useEffect,
  useEffectEvent,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { ivChartApi } from '@/api/iv-chart'
import {
  type StockMojoCalendar,
  type StrikeMode,
  type VegaAnalysisData,
  vegaAnalysisApi,
} from '@/api/vega-analysis'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  apiExpiry,
  dataTimeLabel,
  expiryLabel,
  isoFromBrokerExpiry,
  looseNumber,
  putCallDifference,
  tooltipTime,
} from '@/lib/stockmojoVega'
import { buildChartTheme } from '@/lib/trading/chartTheme'
import { vegaNote } from '@/lib/vegaNote'
import { useThemeStore } from '@/stores/themeStore'
import StockMojoVegaTable from './StockMojoVegaTable'

const TIMEFRAMES = ['1m', '3m', '5m', '15m'] as const
// StockMojo's own page refreshes its live lines every 30 seconds.
const LIVE_REFRESH_MS = 30_000
const VIEW_KEY = 'oa-vega-stockmojo-view'
const PRICE_FORMAT = { type: 'price', precision: 2, minMove: 0.01 } as const

/** StockMojo's line colours. */
const SM_COLORS = {
  future: '#6b7280',
  call: '#4caf50',
  put: '#f5695f',
  diff: '#8b5cf6',
} as const

type LineKey = 'future' | 'call' | 'put' | 'diff'
type View = 'chart' | 'table'

interface Lines {
  zero: SeriesApi
  callFill: SeriesApi
  putFill: SeriesApi
  call: SeriesApi
  put: SeriesApi
  diff: SeriesApi
  future: SeriesApi
}

interface CalendarState {
  key: string
  calendar: StockMojoCalendar | null
  error: string | null
}

/** The trader-written reason a vega endpoint gave, when it gave one. */
function reasonOf(error: unknown): string | null {
  const response = (error as { response?: { status?: number; data?: { message?: unknown } } })
    ?.response
  const message = response?.data?.message
  if (response?.status && [400, 503].includes(response.status) && typeof message === 'string') {
    return message
  }
  return null
}

function todayIst(): string {
  return new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10)
}

function daysBetween(fromIso: string, toIso: string): number {
  return Math.round((Date.parse(toIso) - Date.parse(fromIso)) / 86_400_000)
}

function readView(): View {
  try {
    return localStorage.getItem(VIEW_KEY) === 'table' ? 'table' : 'chart'
  } catch {
    return 'chart'
  }
}

/**
 * The broker's expiry list as a calendar, for an underlying StockMojo does not
 * list (a commodity on the own calculation), so its expiries can still be chosen.
 */
async function brokerCalendar(
  exchange: string,
  underlying: string,
  day: string
): Promise<StockMojoCalendar | null> {
  const res = await ivChartApi.getExpiries(exchange, underlying)
  if (res.status !== 'success' || res.expiries.length === 0) return null
  const expiries = res.expiries
    .map(isoFromBrokerExpiry)
    .filter((d): d is string => d != null && d >= day)
  return {
    underlying,
    expiries,
    days_to_expiry: expiries.map((e) => daysBetween(day, e)),
    prev_day: null,
    next_day: null,
    first_day: null,
    last_day: null,
    latest_day: null,
  }
}

function sideStyle(color: string) {
  return {
    baseValue: 0,
    topColor: 'rgba(0,0,0,0)',
    bottomColor: 'rgba(0,0,0,0)',
    areaTopColor: withAlpha(color, 0.22),
    areaBottomColor: withAlpha(color, 0.08),
  }
}

interface Props {
  exchange: string
  underlying: string
}

export default function StockMojoVega({ exchange, underlying }: Props) {
  const mode = useThemeStore((s) => s.mode)
  const appMode = useThemeStore((s) => s.appMode)

  const [live, setLive] = useState(true)
  const [date, setDate] = useState('')
  const [timeframe, setTimeframe] = useState<string>('1m')
  const [strikeMode, setStrikeMode] = useState<StrikeMode>('auto')
  const [view, setView] = useState<View>(readView)
  const [shown, setShown] = useState<Record<LineKey, boolean>>({
    future: true,
    call: true,
    put: true,
    diff: true,
  })
  const [cal, setCal] = useState<CalendarState>({ key: '', calendar: null, error: null })
  const [liveCal, setLiveCal] = useState<StockMojoCalendar | null>(null)
  const [pick, setPick] = useState({ key: '', expiry: '' })
  const [data, setData] = useState<VegaAnalysisData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [refreshError, setRefreshError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [hover, setHover] = useState<{ time: number; x: number } | null>(null)

  const hostRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<Chart | null>(null)
  const linesRef = useRef<Lines | null>(null)
  const dataRef = useRef<VegaAnalysisData | null>(null)
  // What the chart is built with when it is created; kept current outside render.
  const shownRef = useRef(shown)
  const themeRef = useRef({ mode, appMode })
  useInsertionEffect(() => {
    shownRef.current = shown
    themeRef.current = { mode, appMode }
  })

  // The calendar and the expiry belong to one underlying and one day; a load
  // only ever pairs an expiry with the underlying and day it was listed for.
  const day = live ? '' : date
  const calKey = `${exchange}|${underlying}|${day}`
  const calendar = cal.key === calKey ? cal.calendar : null
  const calendarError = cal.key === calKey ? cal.error : null
  const expiry = pick.key === calKey ? pick.expiry : ''

  useEffect(() => {
    try {
      localStorage.setItem(VIEW_KEY, view)
    } catch {
      // A browser that keeps nothing still shows the view chosen for this visit.
    }
  }, [view])

  // ── Calendar ───────────────────────────────────────────────────

  useEffect(() => {
    if (!underlying || (!live && !date)) return
    let cancelled = false
    const key = calKey
    const on = live ? todayIst() : date
    const settle = (calendarFound: StockMojoCalendar | null, why: string | null) => {
      if (cancelled) return
      setCal({ key, calendar: calendarFound, error: why })
      setPick({ key, expiry: calendarFound?.expiries[0] ?? '' })
      if (live && calendarFound) setLiveCal(calendarFound)
    }
    vegaAnalysisApi
      .getStockMojoCalendar({ underlying, ...(live ? {} : { date }) })
      .then((res) => {
        if (res.status === 'success' && res.data) settle(res.data, null)
        else throw new Error(res.message)
      })
      .catch(async (failure: unknown) => {
        const why = reasonOf(failure) ?? "StockMojo's expiry list could not be read."
        try {
          const fallback = await brokerCalendar(exchange, underlying, on)
          settle(fallback, fallback ? null : why)
        } catch {
          settle(null, why)
        }
      })
    return () => {
      cancelled = true
    }
  }, [calKey, underlying, exchange, live, date])

  // ── Chart ──────────────────────────────────────────────────────

  const draw = useCallback((d: VegaAnalysisData | null) => {
    const lines = linesRef.current
    if (!lines) return
    if (!d) {
      for (const series of Object.values(lines)) series.setData([])
      return
    }
    const pts = (vals: (number | null)[]) =>
      d.time.flatMap((t, i) => (vals[i] == null ? [] : [{ time: t, value: vals[i] as number }]))
    const call = d.ce_impact
    const put = d.pe_impact
    lines.zero.setData(d.time.map((t) => ({ time: t, value: 0 })))
    lines.call.setData(pts(call))
    lines.put.setData(pts(put))
    lines.callFill.setData(pts(call))
    lines.putFill.setData(pts(put))
    lines.diff.setData(pts(putCallDifference(call, put)))
    lines.future.setData(pts(d.future))
    lines.future.applyOptions({ title: priceLabel(d) })
    chartRef.current?.fitContent()
  }, [])

  // Built once; the theme and the shown lines are applied in place below.
  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const chart = createChart(host, {
      theme: buildChartTheme(themeRef.current.mode, themeRef.current.appMode),
      shortcuts: false,
      ariaLabel: 'StockMojo vega chart',
    })
    const line = (title: string, color: string, scale: 'left' | 'right', extra = {}) =>
      chart.addSeries('line', {
        priceScaleId: scale,
        priceFormat: PRICE_FORMAT,
        style: {
          color,
          lineWidth: 2,
          title,
          lastValueVisible: true,
          priceLineVisible: false,
          ...extra,
        },
      })
    const fill = (color: string) =>
      chart.addSeries('baseline', {
        priceScaleId: 'right',
        priceFormat: PRICE_FORMAT,
        style: {
          lineWidth: 0,
          lastValueVisible: false,
          priceLineVisible: false,
          ...sideStyle(color),
        },
      })
    const v = shownRef.current
    const lines: Lines = {
      zero: line('0', withAlpha(SM_COLORS.future, 0.4), 'right', {
        lineWidth: 1,
        lastValueVisible: false,
      }),
      callFill: fill(SM_COLORS.call),
      putFill: fill(SM_COLORS.put),
      call: line('Call Vega', SM_COLORS.call, 'right', { visible: v.call }),
      put: line('Put Vega', SM_COLORS.put, 'right', { visible: v.put }),
      diff: line('Put-Call Difference', SM_COLORS.diff, 'right', { visible: v.diff }),
      future: line('Future', SM_COLORS.future, 'left', {
        lineWidth: 1,
        lineStyle: 'dotted',
        visible: v.future,
      }),
    }
    lines.callFill.applyOptions({ visible: v.call })
    lines.putFill.applyOptions({ visible: v.put })
    lines.call.priceScale().setOptions({ marginTop: 0.08, marginBottom: 0.08 })
    lines.future.priceScale().setOptions({ marginTop: 0.08, marginBottom: 0.08 })
    chartRef.current = chart
    linesRef.current = lines
    draw(dataRef.current)
    const unsubscribe = chart.on('crosshair:move', (payload) => {
      const e = payload as CrosshairMoveEvent
      if (e.time == null || e.point == null) {
        setHover((prev) => (prev === null ? prev : null))
        return
      }
      const next = { time: e.time, x: e.point.x }
      setHover((prev) => (prev && prev.time === next.time && prev.x === next.x ? prev : next))
    })
    return () => {
      unsubscribe()
      chart.destroy()
      host.innerHTML = ''
      chartRef.current = null
      linesRef.current = null
    }
  }, [draw])

  useEffect(() => {
    chartRef.current?.setTheme(buildChartTheme(mode, appMode))
  }, [mode, appMode])

  useEffect(() => {
    const lines = linesRef.current
    if (!lines) return
    lines.future.applyOptions({ visible: shown.future })
    lines.call.applyOptions({ visible: shown.call })
    lines.callFill.applyOptions({ visible: shown.call })
    lines.put.applyOptions({ visible: shown.put })
    lines.putFill.applyOptions({ visible: shown.put })
    lines.diff.applyOptions({ visible: shown.diff })
  }, [shown])

  // ── Data ───────────────────────────────────────────────────────

  // The latest request wins, and a refresh does not stack behind a load still running.
  const seqRef = useRef(0)
  const busyRef = useRef(false)

  const load = useCallback(
    async (quiet = false) => {
      if (!expiry || !underlying) return
      if (quiet && busyRef.current) return
      const seq = ++seqRef.current
      busyRef.current = true
      if (!quiet) setLoading(true)
      try {
        const res = await vegaAnalysisApi.getData({
          underlying,
          exchange,
          expiry_date: apiExpiry(expiry),
          interval: timeframe,
          ...(day ? { date: day } : {}),
          window: 15,
          strike_mode: strikeMode,
          price_on: 'future',
          method: 'stockmojo',
        })
        if (seq !== seqRef.current) return
        if (res.status === 'success' && res.data) {
          dataRef.current = res.data
          setData(res.data)
          setError(null)
          setRefreshError(null)
          draw(res.data)
        } else {
          throw new Error(res.message)
        }
      } catch (failure) {
        if (seq !== seqRef.current) return
        const why = reasonOf(failure) ?? 'Vega analysis could not be loaded. Try again shortly.'
        if (quiet && dataRef.current) {
          setRefreshError(why)
        } else {
          // A chart left standing from the previous choice would read as this one's.
          dataRef.current = null
          setData(null)
          setError(why)
          draw(null)
        }
      } finally {
        if (seq === seqRef.current) {
          busyRef.current = false
          setLoading(false)
        }
      }
    },
    [expiry, underlying, exchange, timeframe, day, strikeMode, draw]
  )

  useEffect(() => {
    load()
  }, [load])

  // The timer keeps running across a change of choice; each tick reloads the current one.
  const refresh = useEffectEvent(() => {
    if (document.visibilityState === 'visible') load(true)
  })
  useEffect(() => {
    if (!live) return
    const id = setInterval(refresh, LIVE_REFRESH_MS)
    return () => clearInterval(id)
  }, [live])

  // ── Derived ────────────────────────────────────────────────────

  const rowAt = useMemo(() => new Map((data?.time ?? []).map((t, i) => [t, i])), [data])
  const diffLine = useMemo(
    () => (data ? putCallDifference(data.ce_impact, data.pe_impact) : []),
    [data]
  )

  const hovered = hover && data ? rowAt.get(hover.time) : undefined
  const tip =
    hover && data && hovered != null
      ? [
          { key: 'future', label: priceLabel(data), value: data.future[hovered] },
          { key: 'call', label: 'Call Vega', value: data.ce_impact[hovered] },
          { key: 'put', label: 'Put Vega', value: data.pe_impact[hovered] },
          { key: 'diff', label: 'Put-Call Difference', value: diffLine[hovered] },
        ].filter((r) => shown[r.key as LineKey])
      : null

  const stamp = dataTimeLabel(data?.data_time)
  const message = error ?? (expiry ? null : calendarError)
  const latestDay = liveCal?.latest_day ?? null

  const chooseMode = (next: string) => {
    const goingLive = next === 'live'
    if (!goingLive && !date) setDate(latestDay ?? todayIst())
    setLive(goingLive)
  }

  // ── Render ─────────────────────────────────────────────────────

  const legend: { key: LineKey; label: string; color: string }[] = [
    { key: 'future', label: data ? priceLabel(data) : 'Future', color: SM_COLORS.future },
    { key: 'call', label: 'Call Vega', color: SM_COLORS.call },
    { key: 'put', label: 'Put Vega', color: SM_COLORS.put },
    { key: 'diff', label: 'Put-Call Difference', color: SM_COLORS.diff },
  ]

  return (
    <div className="flex flex-col gap-4 lg:flex-row">
      <section
        aria-label="StockMojo vega settings"
        className="flex w-full shrink-0 flex-col gap-4 rounded-lg border border-border/60 p-4 text-sm lg:w-[260px]"
      >
        <h3 className="font-semibold">Settings</h3>

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">Select Mode</span>
          <Tabs value={live ? 'live' : 'historical'} onValueChange={chooseMode}>
            <TabsList className="w-full">
              <TabsTrigger value="live" className="flex-1">
                Live
              </TabsTrigger>
              <TabsTrigger value="historical" className="flex-1">
                Historical
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </div>

        {!live && (
          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-muted-foreground">Date</span>
            <div className="flex items-center gap-1">
              <Button
                variant="outline"
                size="sm"
                aria-label="Previous trading day"
                disabled={!calendar?.prev_day}
                onClick={() => calendar?.prev_day && setDate(calendar.prev_day)}
              >
                Prev
              </Button>
              <Input
                type="date"
                aria-label="Session date"
                className="h-8 flex-1"
                value={date}
                min={calendar?.first_day ?? undefined}
                max={latestDay ?? todayIst()}
                onChange={(e) => e.target.value && setDate(e.target.value)}
              />
              <Button
                variant="outline"
                size="sm"
                aria-label="Next trading day"
                disabled={!calendar?.next_day}
                onClick={() => calendar?.next_day && setDate(calendar.next_day)}
              >
                Next
              </Button>
            </div>
          </div>
        )}

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">Expiry</span>
          <Select value={expiry} onValueChange={(e) => setPick({ key: calKey, expiry: e })}>
            <SelectTrigger aria-label="Expiry">
              <SelectValue placeholder="Expiry" />
            </SelectTrigger>
            <SelectContent>
              {(calendar?.expiries ?? []).map((e, i) => (
                <SelectItem key={e} value={e}>
                  {expiryLabel(e, calendar?.days_to_expiry[i] ?? 0)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">Timeframe</span>
          <Tabs value={timeframe} onValueChange={setTimeframe}>
            <TabsList className="w-full">
              {TIMEFRAMES.map((t) => (
                <TabsTrigger key={t} value={t} className="flex-1">
                  {t}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </div>

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">View</span>
          <Tabs value={view} onValueChange={(v) => setView(v as View)}>
            <TabsList className="w-full">
              <TabsTrigger value="chart" className="flex-1">
                Chart
              </TabsTrigger>
              <TabsTrigger value="table" className="flex-1">
                Chart + Table
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </div>

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">Strike</span>
          <Tabs value={strikeMode} onValueChange={(v) => setStrikeMode(v as StrikeMode)}>
            <TabsList className="w-full">
              <TabsTrigger value="auto" className="flex-1">
                Auto
              </TabsTrigger>
              <TabsTrigger value="fixed" className="flex-1">
                Fixed
              </TabsTrigger>
            </TabsList>
          </Tabs>
          <p className="text-xs text-muted-foreground">
            {strikeMode === 'fixed'
              ? "Strikes locked to the day's first-minute ATM"
              : 'Strikes re-centre on the latest-minute ATM'}
          </p>
        </div>
      </section>

      <section aria-label="StockMojo vega chart" className="min-w-0 flex-1">
        <div className="mb-2 flex flex-wrap items-center gap-2 text-sm">
          <span className="font-semibold">Vega Analysis</span>
          {live && stamp && (
            <span
              className="flex items-center gap-1.5 text-muted-foreground tabular-nums"
              title={`Last updated: ${stamp}`}
            >
              <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full bg-red-500" />
              {stamp}
            </span>
          )}
          {loading && <span className="text-xs text-muted-foreground">Loading...</span>}
          {refreshError && (
            <span className="text-xs text-amber-600 dark:text-amber-400">
              Last refresh failed: {refreshError}
            </span>
          )}
        </div>

        <div className="relative w-full rounded-lg border border-border/50" style={{ height: 600 }}>
          <div ref={hostRef} className="absolute inset-0" />
          <div
            className="absolute left-0 top-0 z-10 flex flex-wrap rounded-md border border-border bg-background p-px text-xs shadow-sm"
            style={{ maxWidth: 'calc(100% - 90px)' }}
          >
            {legend.map((item) => (
              <button
                key={item.key}
                type="button"
                aria-pressed={shown[item.key]}
                onClick={() => setShown((s) => ({ ...s, [item.key]: !s[item.key] }))}
                className="flex cursor-pointer items-center gap-1 px-1 py-px font-medium"
                style={{
                  color: item.color,
                  opacity: shown[item.key] ? 1 : 0.7,
                  textDecoration: shown[item.key] ? 'none' : 'line-through',
                }}
              >
                <span
                  aria-hidden="true"
                  className="inline-block h-[7px] w-[7px] rounded-[2px]"
                  style={{ background: item.color }}
                />
                {item.label}
              </button>
            ))}
          </div>
          {tip && hover && (
            <div
              role="tooltip"
              className="pointer-events-none absolute top-0 z-20 rounded-md border border-border bg-background/80 px-1.5 py-1 text-xs shadow-md"
              style={{ left: Math.max(0, hover.x + 12), lineHeight: 1.4, maxWidth: 250 }}
            >
              <div className="py-0.5 font-medium">{tooltipTime(hover.time)}</div>
              {tip.map((r) => (
                <div key={r.key} className="mb-0.5 flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1 font-medium text-muted-foreground">
                    <span
                      aria-hidden="true"
                      className="inline-block h-[7px] w-[7px] rounded-[2px]"
                      style={{ background: SM_COLORS[r.key as LineKey] }}
                    />
                    {r.label}:
                  </span>
                  <span className="font-semibold">{looseNumber(r.value)}</span>
                </div>
              ))}
            </div>
          )}
          {message && (
            <div
              role="alert"
              className="absolute inset-0 z-30 flex items-center justify-center bg-background/90 p-6 text-center text-sm"
            >
              <p className="max-w-md">{message}</p>
            </div>
          )}
        </div>
        {data && <p className="mt-2 text-xs text-muted-foreground">{vegaNote(data, '')}</p>}
        {/* Below the chart rather than beside it, so the chart keeps the full width. */}
        {view === 'table' && data && <StockMojoVegaTable data={data} />}
      </section>
    </div>
  )
}

/** The price line's name: StockMojo's own ("Future" or "Synth Future"). */
function priceLabel(d: VegaAnalysisData): string {
  if (d.price_label) return d.price_label
  return d.source === 'stockmojo' ? 'Future' : 'Synthetic future'
}
