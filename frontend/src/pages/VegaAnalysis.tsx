/**
 * Vega Analysis: the intraday Call Vega and Put Vega of a window of strikes
 * around ATM, with the synthetic future as the price line.
 *
 * Every number comes from /vegaanalysis/api/data; this page only draws it,
 * apart from the Put - Call difference, which is the two returned lines
 * subtracted. Three readings are offered: Vega impact (the premium move caused
 * by IV alone since the open), Vega level (the window's total vega), and
 * StockMojo, drawn by its own component laid out like StockMojo's page.
 *
 * Drawn by openalgo-charts the way the Straddle chart is: one chart, the vega
 * lines on the right axis and the synthetic future on the left, re-themed in
 * place so the reader's zoom survives a theme change.
 */

import { Check, ChevronsUpDown } from 'lucide-react'
import { type Chart, createChart, type SeriesApi, withAlpha } from 'openalgo-charts'
import { useCallback, useEffect, useInsertionEffect, useMemo, useRef, useState } from 'react'
import { ivChartApi } from '@/api/iv-chart'
import {
  type PriceOn,
  type StrikeMode,
  type VegaAnalysisData,
  vegaAnalysisApi,
} from '@/api/vega-analysis'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from '@/components/ui/command'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import StockMojoVega from '@/components/vega/StockMojoVega'
import { useSupportedExchanges } from '@/hooks/useSupportedExchanges'
import { fillHeight, useWindowHeight } from '@/hooks/useWindowHeight'
import { serverSentence } from '@/lib/serverSentence'
import { buildChartTheme } from '@/lib/trading/chartTheme'
import { vegaNote } from '@/lib/vegaNote'
import { type AppMode, type ThemeMode, useThemeStore } from '@/stores/themeStore'
import { showToast } from '@/utils/toast'

const TIMEFRAMES = ['1m', '3m', '5m', '15m'] as const
const WINDOWS = ['0', '1', '2', '3', '4'] as const
const LIVE_REFRESH_MS = 60_000
const DIFF_COLOR = '#8b5cf6'
const PRICE_FORMAT = { type: 'price', precision: 2, minMove: 0.01 } as const

type Metric = 'impact' | 'level' | 'stockmojo'

function convertExpiryForAPI(expiry: string): string {
  if (!expiry) return ''
  const parts = expiry.split('-')
  if (parts.length === 3) return `${parts[0]}${parts[1].toUpperCase()}${parts[2].slice(-2)}`
  return expiry.replace(/-/g, '').toUpperCase()
}

function lookFor(mode: ThemeMode, appMode: AppMode) {
  const theme = buildChartTheme(mode, appMode)
  return { theme, call: theme.upColor, put: theme.downColor, future: theme.axisText }
}

function last<T>(xs: (T | null)[] | undefined): T | null {
  if (!xs) return null
  for (let i = xs.length - 1; i >= 0; i--) if (xs[i] != null) return xs[i]
  return null
}

const fmt = (v: number | null | undefined, dp = 2) => (v == null ? '--' : v.toFixed(dp))

interface Lines {
  ce: SeriesApi
  pe: SeriesApi
  ceFill: SeriesApi
  peFill: SeriesApi
  zero: SeriesApi
  diff: SeriesApi
  future: SeriesApi
}

/**
 * Where the vega lines are shaded from. The change readings start at 0 at the
 * open, so they shade from 0; the level reading is a running total, so it
 * shades from its own opening value, which shows how much exposure has built
 * up or unwound since the open rather than a band that is always full.
 */
function baseFor(m: Metric, d: VegaAnalysisData | null): number {
  if (m !== 'level' || !d) return 0
  const first = (xs: (number | null)[]) => xs.find((x) => x != null) ?? 0
  return Math.round(((first(d.ce_level) + first(d.pe_level)) / 2) * 100) / 100
}

/**
 * The shading between a side's line and the base: stronger above it, lighter
 * below, so the side of 0 reads at a glance. The stroke is left to the line
 * series drawn over it, which also carries the value tag on the axis.
 */
function sideStyle(color: string, base: number) {
  return {
    baseValue: base,
    topColor: 'rgba(0,0,0,0)',
    bottomColor: 'rgba(0,0,0,0)',
    areaTopColor: withAlpha(color, 0.22),
    areaBottomColor: withAlpha(color, 0.08),
  }
}

const VEGA_DESCRIPTION =
  "Call and put vega of the strikes around ATM through the session. StockMojo is the total vega of 16 calls and 16 puts from ATM outwards since the open, by the method of StockMojo's page; Vega impact is the premium move caused by implied volatility alone since the open; Vega level is the window's total vega. A widening gap between the lines is the market pricing calls and puts differently."

export default function VegaAnalysis() {
  const mode = useThemeStore((s) => s.mode)
  const appMode = useThemeStore((s) => s.appMode)
  const { toolsFnoExchanges, defaultToolsFnoExchange, defaultUnderlyings } = useSupportedExchanges()

  const [exchange, setExchange] = useState(defaultToolsFnoExchange)
  const [underlyings, setUnderlyings] = useState<string[]>(
    defaultUnderlyings[defaultToolsFnoExchange] || []
  )
  const [underlyingOpen, setUnderlyingOpen] = useState(false)
  // The own calculation keeps a summary row above its chart, so it reserves a little more.
  const ownChartHeight = fillHeight(useWindowHeight(), 340, 1, 420)
  const [underlying, setUnderlying] = useState(
    defaultUnderlyings[defaultToolsFnoExchange]?.[0] || ''
  )
  const [expiries, setExpiries] = useState<string[]>([])
  // An expiry belongs to the underlying it was listed for: a load never pairs
  // a new underlying with the last one's expiry while its own list is coming.
  const [expiryPick, setExpiryPick] = useState({ key: '', expiry: '' })
  const listKey = `${exchange}|${underlying}`
  const expiry = expiryPick.key === listKey ? expiryPick.expiry : ''
  const setExpiry = (value: string) => setExpiryPick({ key: listKey, expiry: value })
  const [live, setLive] = useState(true)
  const [date, setDate] = useState('')
  const [timeframe, setTimeframe] = useState<string>('1m')
  const [windowSize, setWindowSize] = useState<string>('2')
  const [strikeMode, setStrikeMode] = useState<StrikeMode>('auto')
  const [priceOn, setPriceOn] = useState<PriceOn>('spot')
  // Always opens on StockMojo, the reading traders compare with StockMojo's own
  // page; one left on Vega level from an earlier visit read as a wrong graph.
  // Another reading lasts for this visit only.
  const [metric, setMetric] = useState<Metric>('stockmojo')
  const [showDiff, setShowDiff] = useState(false)
  const [showFuture, setShowFuture] = useState(true)
  const [showTable, setShowTable] = useState(false)
  const [loading, setLoading] = useState(false)
  const [data, setData] = useState<VegaAnalysisData | null>(null)
  const [updatedAt, setUpdatedAt] = useState<number | null>(null)
  const [now, setNow] = useState(() => Date.now())

  const hostRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<Chart | null>(null)
  const linesRef = useRef<Lines | null>(null)
  const dataRef = useRef<VegaAnalysisData | null>(null)
  const lookRef = useRef(lookFor(mode, appMode))
  const viewRef = useRef({ metric, showDiff, showFuture })
  // Written after the commit and before the effects that draw from it.
  useInsertionEffect(() => {
    viewRef.current = { metric, showDiff, showFuture }
  })

  useEffect(() => {
    setExchange((prev) =>
      prev && toolsFnoExchanges.some((ex) => ex.value === prev) ? prev : defaultToolsFnoExchange
    )
  }, [defaultToolsFnoExchange, toolsFnoExchanges])

  // ── Lists ──────────────────────────────────────────────────────

  useEffect(() => {
    const defaults = defaultUnderlyings[exchange] || []
    setUnderlyings(defaults)
    setUnderlying(defaults[0] || '')
    let cancelled = false
    ivChartApi
      .getUnderlyings(exchange)
      .then((res) => {
        if (cancelled || res.status !== 'success' || res.underlyings.length === 0) return
        setUnderlyings(res.underlyings)
        if (!res.underlyings.includes(defaults[0])) setUnderlying(res.underlyings[0])
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [exchange, defaultUnderlyings])

  const ownView = metric !== 'stockmojo'

  useEffect(() => {
    if (!underlying || !ownView) return
    setExpiries([])
    const key = `${exchange}|${underlying}`
    let cancelled = false
    ivChartApi
      .getExpiries(exchange, underlying)
      .then((res) => {
        if (cancelled) return
        if (res.status === 'success' && res.expiries.length > 0) {
          setExpiries(res.expiries)
          setExpiryPick({ key, expiry: res.expiries[0] })
        }
      })
      .catch((error) => {
        if (!cancelled)
          showToast.error(serverSentence(error, 'Failed to fetch expiry dates'), 'positions')
      })
    return () => {
      cancelled = true
    }
  }, [underlying, exchange, ownView])

  const step = (by: number) => {
    const next = underlyings[underlyings.indexOf(underlying) + by]
    if (next) setUnderlying(next)
  }

  // ── Chart ──────────────────────────────────────────────────────

  const draw = useCallback((d: VegaAnalysisData | null) => {
    const lines = linesRef.current
    if (!lines || !d) return
    const { metric: m } = viewRef.current
    const ce = m === 'level' ? d.ce_level : d.ce_impact
    const pe = m === 'level' ? d.pe_level : d.pe_impact
    const pts = (vals: (number | null)[]) =>
      d.time.flatMap((t, i) => (vals[i] == null ? [] : [{ time: t, value: vals[i] as number }]))
    const base = baseFor(m, d)
    const look = lookRef.current
    lines.ceFill.applyOptions(sideStyle(look.call, base))
    lines.peFill.applyOptions(sideStyle(look.put, base))
    lines.zero.applyOptions({ title: m === 'level' ? 'Open' : '0' })
    lines.zero.setData(d.time.map((t) => ({ time: t, value: base })))
    lines.ce.setData(pts(ce))
    lines.pe.setData(pts(pe))
    lines.ceFill.setData(pts(ce))
    lines.peFill.setData(pts(pe))
    lines.diff.setData(
      pts(
        ce.map((c, i) =>
          c == null || pe[i] == null ? null : Math.round(((pe[i] as number) - c) * 100) / 100
        )
      )
    )
    lines.future.setData(pts(d.synthetic_future))
    chartRef.current?.fitContent()
  }, [])

  // biome-ignore lint/correctness/useExhaustiveDependencies: built once; theme and toggles are applied in place below
  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const look = lookFor(mode, appMode)
    const chart = createChart(host, {
      theme: look.theme,
      shortcuts: false,
      ariaLabel: 'Vega analysis chart',
    })
    const line = (
      title: string,
      color: string,
      scale: 'left' | 'right',
      width: number,
      extra = {}
    ) =>
      chart.addSeries('line', {
        priceScaleId: scale,
        priceFormat: PRICE_FORMAT,
        style: {
          color,
          lineWidth: width,
          title,
          lastValueVisible: true,
          priceLineVisible: false,
          ...extra,
        },
      })
    const shown = viewRef.current
    const fill = (color: string) =>
      chart.addSeries('baseline', {
        priceScaleId: 'right',
        priceFormat: PRICE_FORMAT,
        style: {
          lineWidth: 0,
          lastValueVisible: false,
          priceLineVisible: false,
          ...sideStyle(color, 0),
        },
      })
    const lines: Lines = {
      // The 0 line first, so the shaded sides draw over it.
      zero: line('0', withAlpha(look.future, 0.55), 'right', 1, { lastValueVisible: false }),
      ceFill: fill(look.call),
      peFill: fill(look.put),
      ce: line('Call Vega', look.call, 'right', 2),
      pe: line('Put Vega', look.put, 'right', 2),
      diff: line('Put - Call', DIFF_COLOR, 'right', 1, { visible: shown.showDiff }),
      future: line('Synthetic Fut', look.future, 'left', 1, {
        lineStyle: 'dashed',
        visible: shown.showFuture,
      }),
    }
    lines.ce.priceScale().setOptions({ marginTop: 0.08, marginBottom: 0.08 })
    lines.future.priceScale().setOptions({ marginTop: 0.08, marginBottom: 0.08 })
    chartRef.current = chart
    linesRef.current = lines
    draw(dataRef.current)
    return () => {
      chart.destroy()
      host.innerHTML = ''
      chartRef.current = null
      linesRef.current = null
    }
    // The chart host exists only while a reading other than StockMojo is shown.
    // react-doctor-disable-next-line react-doctor/exhaustive-deps -- ownView mounts and unmounts the host this effect draws into, so it must run again when it changes
  }, [draw, ownView])

  useEffect(() => {
    const look = lookFor(mode, appMode)
    lookRef.current = look
    chartRef.current?.setTheme(look.theme)
    const base = baseFor(viewRef.current.metric, dataRef.current)
    linesRef.current?.ceFill.applyOptions(sideStyle(look.call, base))
    linesRef.current?.peFill.applyOptions(sideStyle(look.put, base))
    linesRef.current?.ce.applyOptions({ color: look.call })
    linesRef.current?.pe.applyOptions({ color: look.put })
    linesRef.current?.zero.applyOptions({ color: withAlpha(look.future, 0.55) })
    linesRef.current?.future.applyOptions({ color: look.future })
  }, [mode, appMode])

  useEffect(() => {
    linesRef.current?.diff.applyOptions({ visible: showDiff })
    linesRef.current?.future.applyOptions({ visible: showFuture })
  }, [showDiff, showFuture])

  // biome-ignore lint/correctness/useExhaustiveDependencies: metric is read through viewRef inside draw
  useEffect(() => {
    draw(dataRef.current)
  }, [metric, draw])

  // ── Data ───────────────────────────────────────────────────────

  const clearChart = useCallback(() => {
    dataRef.current = null
    setData(null)
    setUpdatedAt(null)
    const lines = linesRef.current
    if (lines) for (const series of Object.values(lines)) series.setData([])
  }, [])

  // The latest request wins: a slower reply for settings the reader has
  // already left must not overwrite the chart, and a refresh does not stack
  // behind a load that is still running.
  const seqRef = useRef(0)
  const busyRef = useRef(false)

  const load = useCallback(
    async (quiet = false) => {
      if (!ownView || !expiry || !underlying) return
      if (!live && !date) return
      if (quiet && busyRef.current) return
      const seq = ++seqRef.current
      busyRef.current = true
      if (!quiet) setLoading(true)
      try {
        const res = await vegaAnalysisApi.getData({
          underlying,
          exchange,
          expiry_date: convertExpiryForAPI(expiry),
          interval: timeframe,
          ...(live ? {} : { date }),
          window: Number(windowSize),
          strike_mode: strikeMode,
          price_on: priceOn,
          method: 'impact',
        })
        if (seq !== seqRef.current) return
        if (res.status === 'success' && res.data) {
          dataRef.current = res.data
          setData(res.data)
          setUpdatedAt(Date.now())
          draw(res.data)
        } else if (!quiet) {
          // A chart left standing from the previous selection would read as this one's.
          clearChart()
          showToast.error(res.message || 'Vega analysis could not be loaded', 'positions')
        }
      } catch (error) {
        if (!quiet && seq === seqRef.current) {
          clearChart()
          showToast.error(serverSentence(error, 'Vega analysis could not be loaded'), 'positions')
        }
      } finally {
        if (seq === seqRef.current) {
          busyRef.current = false
          setLoading(false)
        }
      }
    },
    [
      expiry,
      underlying,
      exchange,
      timeframe,
      live,
      date,
      windowSize,
      strikeMode,
      priceOn,
      ownView,
      draw,
      clearChart,
    ]
  )

  useEffect(() => {
    load()
  }, [load])

  // Live: refresh every minute while the page is in view.
  useEffect(() => {
    if (!live || !ownView) return
    const id = setInterval(() => {
      if (document.visibilityState === 'visible') load(true)
    }, LIVE_REFRESH_MS)
    return () => clearInterval(id)
  }, [live, ownView, load])

  // A one-second clock for the live status line only.
  useEffect(() => {
    if (!live || !ownView) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [live, ownView])

  // How many price histories a load asks for: the window's legs, the spot and
  // the future. The server paces them about three a second.
  const legsToFetch = 2 * (2 * Number(windowSize) + 1) + 2
  const status = loading
    ? `Fetching up to ${legsToFetch} price histories, about ${Math.ceil(legsToFetch * 0.36)} s the first time; repeat loads come from the cache.`
    : live && updatedAt
      ? `Updated ${new Date(updatedAt).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}, next in ${Math.max(0, Math.ceil((updatedAt + LIVE_REFRESH_MS - now) / 1000))} s`
      : null

  // ── Summary ────────────────────────────────────────────────────

  const summary = useMemo(() => {
    if (!data) return null
    const ce = last(metric === 'level' ? data.ce_level : data.ce_impact)
    const pe = last(metric === 'level' ? data.pe_level : data.pe_impact)
    return {
      ce,
      pe,
      diff: ce == null || pe == null ? null : pe - ce,
      fut: last(data.synthetic_future),
    }
  }, [data, metric])

  const strikeList = data
    ? data.strikes.map((s) => (Number.isInteger(s) ? s : s.toFixed(1))).join(', ')
    : ''

  // ── Render ─────────────────────────────────────────────────────

  return (
    <div className="w-full px-3 py-3">
      <Card>
        <CardHeader className="gap-0.5 px-4 pb-2 pt-3">
          <CardTitle className="text-lg font-semibold">Vega Analysis</CardTitle>
          <p className="line-clamp-1 text-xs text-muted-foreground" title={VEGA_DESCRIPTION}>
            {VEGA_DESCRIPTION}
          </p>
        </CardHeader>
        <CardContent className="px-4 pb-4">
          <div className="flex flex-wrap items-center gap-3 mb-3">
            <Select value={exchange} onValueChange={setExchange}>
              <SelectTrigger className="w-[100px]" aria-label="Exchange">
                <SelectValue placeholder="Exchange" />
              </SelectTrigger>
              <SelectContent>
                {toolsFnoExchanges.map((ex) => (
                  <SelectItem key={ex.value} value={ex.value}>
                    {ex.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <div className="flex items-center gap-1">
              <Button
                variant="outline"
                size="sm"
                aria-label="Previous underlying"
                disabled={underlyings.indexOf(underlying) <= 0}
                onClick={() => step(-1)}
              >
                Prev
              </Button>
              <Popover open={underlyingOpen} onOpenChange={setUnderlyingOpen}>
                <PopoverTrigger asChild>
                  <Button
                    variant="outline"
                    role="combobox"
                    aria-expanded={underlyingOpen}
                    className="w-[140px] justify-between"
                  >
                    {underlying || 'Underlying'}
                    <ChevronsUpDown className="ml-2 h-4 w-4 shrink-0 opacity-50" />
                  </Button>
                </PopoverTrigger>
                <PopoverContent className="w-48 p-0" align="start">
                  <Command>
                    <CommandInput placeholder="Search underlying..." />
                    <CommandList>
                      <CommandEmpty>No underlying found</CommandEmpty>
                      <CommandGroup>
                        {underlyings.map((u) => (
                          <CommandItem
                            key={u}
                            value={u}
                            onSelect={() => {
                              setUnderlying(u)
                              setUnderlyingOpen(false)
                            }}
                          >
                            <Check
                              className={`mr-2 h-4 w-4 ${underlying === u ? 'opacity-100' : 'opacity-0'}`}
                            />
                            {u}
                          </CommandItem>
                        ))}
                      </CommandGroup>
                    </CommandList>
                  </Command>
                </PopoverContent>
              </Popover>
              <Button
                variant="outline"
                size="sm"
                aria-label="Next underlying"
                disabled={underlyings.indexOf(underlying) >= underlyings.length - 1}
                onClick={() => step(1)}
              >
                Next
              </Button>
            </div>

            <Tabs value={metric} onValueChange={(v) => setMetric(v as Metric)}>
              <TabsList>
                <TabsTrigger
                  value="stockmojo"
                  title="Total call and put vega since the open, by StockMojo's method"
                >
                  StockMojo
                </TabsTrigger>
                <TabsTrigger value="impact">Vega impact</TabsTrigger>
                <TabsTrigger value="level">Vega level</TabsTrigger>
              </TabsList>
            </Tabs>
          </div>

          {metric === 'stockmojo' ? (
            <StockMojoVega exchange={exchange} underlying={underlying} />
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-3 mb-3">
                <Select value={expiry} onValueChange={setExpiry}>
                  <SelectTrigger className="w-[140px]" aria-label="Expiry">
                    <SelectValue placeholder="Expiry" />
                  </SelectTrigger>
                  <SelectContent>
                    {expiries.map((e) => (
                      <SelectItem key={e} value={e}>
                        {e}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>

                <Tabs
                  value={live ? 'live' : 'historical'}
                  onValueChange={(v) => setLive(v === 'live')}
                >
                  <TabsList>
                    <TabsTrigger value="live">Live</TabsTrigger>
                    <TabsTrigger value="historical">Historical</TabsTrigger>
                  </TabsList>
                </Tabs>
                {!live && (
                  <Input
                    type="date"
                    aria-label="Session date"
                    className="w-[160px]"
                    value={date}
                    onChange={(e) => setDate(e.target.value)}
                  />
                )}

                <Tabs value={timeframe} onValueChange={setTimeframe}>
                  <TabsList>
                    {TIMEFRAMES.map((t) => (
                      <TabsTrigger key={t} value={t}>
                        {t}
                      </TabsTrigger>
                    ))}
                  </TabsList>
                </Tabs>

                <Button variant="outline" size="sm" onClick={() => load()} disabled={loading}>
                  {loading ? 'Loading...' : 'Refresh'}
                </Button>
              </div>

              <div className="flex flex-wrap items-center gap-3 mb-4 text-sm">
                <div className="flex items-center gap-2">
                  <span className="text-muted-foreground">Strikes around ATM</span>
                  <Select value={windowSize} onValueChange={setWindowSize}>
                    <SelectTrigger className="w-[80px]" aria-label="Strikes around ATM">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {WINDOWS.map((w) => (
                        <SelectItem key={w} value={w}>
                          ±{w}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <Tabs value={strikeMode} onValueChange={(v) => setStrikeMode(v as StrikeMode)}>
                  <TabsList>
                    <TabsTrigger value="auto" title="Strikes centred on the latest candle's ATM">
                      Auto ATM
                    </TabsTrigger>
                    <TabsTrigger value="fixed" title="Strikes locked to the first candle's ATM">
                      Fixed ATM
                    </TabsTrigger>
                  </TabsList>
                </Tabs>
                <div className="flex items-center gap-2">
                  <span className="text-muted-foreground">Price on</span>
                  <Select value={priceOn} onValueChange={(v) => setPriceOn(v as PriceOn)}>
                    <SelectTrigger className="w-[150px]" aria-label="Price options on">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="spot">Spot to expiry</SelectItem>
                      <SelectItem value="future">Front-month future</SelectItem>
                      <SelectItem value="synthetic">Synthetic future</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <label className="flex items-center gap-2">
                  <Switch
                    checked={showDiff}
                    onCheckedChange={setShowDiff}
                    aria-label="Show put minus call"
                  />
                  <span>Put - Call</span>
                </label>
                <label className="flex items-center gap-2">
                  <Switch
                    checked={showFuture}
                    onCheckedChange={setShowFuture}
                    aria-label="Show synthetic future"
                  />
                  <span>Synthetic future</span>
                </label>
                <label className="flex items-center gap-2">
                  <Switch
                    checked={showTable}
                    onCheckedChange={setShowTable}
                    aria-label="Show strike table"
                  />
                  <span>Strike table</span>
                </label>
              </div>

              {data && summary && (
                <div className="flex flex-wrap items-center gap-x-6 gap-y-1 mb-3 text-sm tabular-nums">
                  <span>
                    <span className="text-muted-foreground">Session </span>
                    {data.date}
                  </span>
                  <span>
                    <span className="text-muted-foreground">ATM </span>
                    {data.atm}
                  </span>
                  <span className="text-green-600 dark:text-green-400">Call {fmt(summary.ce)}</span>
                  <span className="text-red-600 dark:text-red-400">Put {fmt(summary.pe)}</span>
                  {summary.diff != null && Math.abs(summary.diff) >= 0.01 && (
                    <span
                      className="rounded-full px-2 py-0.5 text-xs font-medium"
                      style={{
                        color: summary.diff > 0 ? lookRef.current.put : lookRef.current.call,
                        background: withAlpha(
                          summary.diff > 0 ? lookRef.current.put : lookRef.current.call,
                          0.12
                        ),
                      }}
                    >
                      {summary.diff > 0 ? 'Put' : 'Call'} leading by{' '}
                      {Math.abs(summary.diff).toFixed(2)}
                    </span>
                  )}
                  <span>
                    <span className="text-muted-foreground">Synthetic fut </span>
                    {fmt(summary.fut)}
                  </span>
                  <span>
                    <span className="text-muted-foreground">Avg vega C/P </span>
                    {fmt(data.avg_ce_vega)} / {fmt(data.avg_pe_vega)}
                  </span>
                </div>
              )}

              {status && (
                <p className="mb-2 text-xs text-muted-foreground tabular-nums" aria-live="polite">
                  {status}
                </p>
              )}

              <div
                ref={hostRef}
                className="relative w-full rounded-lg border border-border/50"
                style={{ height: ownChartHeight }}
              />

              {data && (
                <p className="mt-2 text-xs text-muted-foreground">{vegaNote(data, strikeList)}</p>
              )}

              {showTable && data && data.strike_table.length > 0 && (
                <div className="mt-4 overflow-x-auto">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Strike</TableHead>
                        <TableHead className="text-right">Call price</TableHead>
                        <TableHead className="text-right">Call IV %</TableHead>
                        <TableHead className="text-right">Call vega</TableHead>
                        <TableHead className="text-right">Call impact</TableHead>
                        <TableHead className="text-right">Put price</TableHead>
                        <TableHead className="text-right">Put IV %</TableHead>
                        <TableHead className="text-right">Put vega</TableHead>
                        <TableHead className="text-right">Put impact</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {data.strike_table.map((r) => (
                        <TableRow
                          key={r.strike}
                          className={r.strike === data.atm ? 'font-semibold' : ''}
                        >
                          <TableCell>{r.strike}</TableCell>
                          <TableCell className="text-right tabular-nums">
                            {fmt(r.ce?.price)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">{fmt(r.ce?.iv)}</TableCell>
                          <TableCell className="text-right tabular-nums">
                            {fmt(r.ce?.vega)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {fmt(r.ce_impact)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {fmt(r.pe?.price)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">{fmt(r.pe?.iv)}</TableCell>
                          <TableCell className="text-right tabular-nums">
                            {fmt(r.pe?.vega)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {fmt(r.pe_impact)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
