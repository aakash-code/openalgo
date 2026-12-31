/**
 * Premium Decay (fork): StockMojo's Premium Decay page inside OpenAlgo. The
 * call and put premium totals of the strikes around ATM, minute by minute, and
 * how far each has moved since the day began, worked out from the broker's own
 * candles (or read from StockMojo with VEGA_SOURCE=stockmojo_first) and drawn as
 * StockMojo's page draws them.
 */

import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { type PremiumDecayData, premiumDecayApi } from '@/api/premium-decay'
import type { StockMojoCalendar } from '@/api/vega-analysis'
import DecayChart, { type DecayLineSpec } from '@/components/premium-decay/DecayChart'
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
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { fillHeight, useWindowHeight } from '@/hooks/useWindowHeight'
import { type Baseline, decayLines, decayNumber, runningAverage } from '@/lib/premiumDecay'
import { dataTimeLabel, expiryLabel } from '@/lib/stockmojoVega'
import { missingDayNote } from '@/lib/vegaNote'

const DESCRIPTION =
  "The call and put premiums of the strikes around ATM added up, minute by minute, and how far each total has moved since the day began. A falling line is premium decaying. Worked out from your broker's one-minute prices, with the strikes chosen as StockMojo's Premium Decay page chooses them."
// The page around the two charts: app header, title, settings bar, chart headers and gaps.
const PAGE_AROUND_CHARTS = 380

const TIMEFRAMES = [
  { label: '1m', value: 1 },
  { label: '5m', value: 5 },
  { label: '15m', value: 15 },
  { label: '1h', value: 60 },
] as const
const RANGES = Array.from({ length: 21 }, (_, i) => i)
// StockMojo's own page refreshes its live lines every 30 seconds.
const LIVE_REFRESH_MS = 30_000
const COLORS = { future: '#778da9', call: '#4caf50', put: '#f5695f' } as const

type Selection = 'atm_range' | 'fixed_range'

interface CalendarState {
  key: string
  calendar: StockMojoCalendar | null
  error: string | null
}

/** The trader-written reason an endpoint gave, when it gave one. */
function reasonOf(error: unknown): string | null {
  const response = (error as { response?: { status?: number; data?: { message?: unknown } } })
    ?.response
  const message = response?.data?.message
  if (
    response?.status &&
    [400, 404, 503].includes(response.status) &&
    typeof message === 'string'
  ) {
    return message
  }
  return null
}

function todayIst(): string {
  return new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10)
}

function rangeLabel(r: number): string {
  return r === 0 ? 'All' : String(r)
}

export default function PremiumDecay() {
  const [symbols, setSymbols] = useState<string[]>([])
  const [symbolsError, setSymbolsError] = useState<string | null>(null)
  const [underlying, setUnderlying] = useState('NIFTY')
  const [pickerOpen, setPickerOpen] = useState(false)
  const [live, setLive] = useState(true)
  const [date, setDate] = useState('')
  const [timeframe, setTimeframe] = useState(1)
  const [selection, setSelection] = useState<Selection>('atm_range')
  const [width, setWidth] = useState(3)
  const [centre, setCentre] = useState<number | null>(null)
  const [baseline, setBaseline] = useState<Baseline>('minc')
  const [runningAvg, setRunningAvg] = useState(false)
  const [cal, setCal] = useState<CalendarState>({ key: '', calendar: null, error: null })
  const [latestDay, setLatestDay] = useState<string | null>(null)
  const [pick, setPick] = useState({ key: '', expiry: '' })
  const [data, setData] = useState<PremiumDecayData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [refreshError, setRefreshError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const day = live ? '' : date
  const calKey = `${underlying}|${day}`
  const calendar = cal.key === calKey ? cal.calendar : null
  const calendarError = cal.key === calKey ? cal.error : null
  const expiry = pick.key === calKey ? pick.expiry : ''

  useEffect(() => {
    let cancelled = false
    premiumDecayApi
      .getSymbols()
      .then((res) => {
        if (cancelled) return
        if (res.status === 'success' && res.data) setSymbols(res.data)
        else setSymbolsError(res.message ?? 'The symbol list could not be read.')
      })
      .catch((failure: unknown) => {
        if (!cancelled) setSymbolsError(reasonOf(failure) ?? 'The symbol list could not be read.')
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!underlying || (!live && !date)) return
    let cancelled = false
    const key = calKey
    premiumDecayApi
      .getCalendar({ underlying, ...(live ? {} : { date }) })
      .then((res) => {
        if (cancelled) return
        if (res.status !== 'success' || !res.data) throw new Error(res.message)
        setCal({ key, calendar: res.data, error: null })
        setPick({ key, expiry: res.data.expiries[0] ?? '' })
        if (live) setLatestDay(res.data.latest_day)
      })
      .catch((failure: unknown) => {
        if (cancelled) return
        setCal({
          key,
          calendar: null,
          error: reasonOf(failure) ?? 'The expiry list could not be read.',
        })
      })
    return () => {
      cancelled = true
    }
  }, [calKey, underlying, live, date])

  // ── Data ───────────────────────────────────────────────────────

  // The latest request wins, and a refresh does not stack behind a load still running.
  const seqRef = useRef(0)
  const busyRef = useRef(false)
  const dataRef = useRef<PremiumDecayData | null>(null)
  const choiceKey = `${underlying}|${day}|${expiry}|${timeframe}|${selection}|${width}|${centre}`
  const choiceRef = useRef('')

  const load = useCallback(
    async (quiet = false) => {
      if (!expiry || !underlying) return
      if (quiet && busyRef.current) return
      const seq = ++seqRef.current
      busyRef.current = true
      if (!quiet) setLoading(true)
      // A live refresh keeps the strikes the page opened with, as StockMojo's page does.
      const held = dataRef.current
      const keep =
        quiet &&
        live &&
        selection === 'atm_range' &&
        held &&
        choiceRef.current === choiceKey &&
        held.strikes.length > 0
          ? { strikes: held.strikes, instruments: held.instruments }
          : undefined
      try {
        const res = await premiumDecayApi.getData({
          underlying,
          expiry,
          ...(day ? { date: day } : {}),
          timeframe,
          range: width,
          ...(selection === 'fixed_range' && centre != null ? { centre_strike: centre } : {}),
          ...(keep ? { keep } : {}),
        })
        if (seq !== seqRef.current) return
        if (res.status !== 'success' || !res.data) throw new Error(res.message)
        dataRef.current = res.data
        choiceRef.current = choiceKey
        setData(res.data)
        setError(null)
        setRefreshError(null)
      } catch (failure) {
        if (seq !== seqRef.current) return
        const why = reasonOf(failure) ?? 'Premium Decay could not be loaded. Try again shortly.'
        if (quiet && dataRef.current) {
          setRefreshError(why)
        } else {
          // A chart left standing from the previous choice would read as this one's.
          dataRef.current = null
          setData(null)
          setError(why)
        }
      } finally {
        if (seq === seqRef.current) {
          busyRef.current = false
          setLoading(false)
        }
      }
    },
    [expiry, underlying, day, timeframe, width, selection, centre, live, choiceKey]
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

  // ── Lines ──────────────────────────────────────────────────────

  const lines = useMemo(() => (data ? decayLines(data, baseline) : null), [data, baseline])
  const time = useMemo(() => lines?.time ?? [], [lines])

  const changeSpecs = useMemo<DecayLineSpec[]>(() => {
    const l = lines
    return [
      {
        key: 'future',
        label: 'Future',
        color: COLORS.future,
        values: l?.future ?? [],
        scale: 'left',
        dashed: true,
        width: 1,
      },
      {
        key: 'call',
        label: 'CE Change',
        color: COLORS.call,
        values: l?.callChange ?? [],
        scale: 'right',
        area: true,
      },
      {
        key: 'put',
        label: 'PE Change',
        color: COLORS.put,
        values: l?.putChange ?? [],
        scale: 'right',
        area: true,
      },
      {
        key: 'callAvg',
        label: 'CE Avg',
        color: COLORS.call,
        values: l ? runningAverage(l.callChange) : [],
        scale: 'right',
        dashed: true,
        width: 1.5,
        visible: runningAvg,
        toggle: 'call',
      },
      {
        key: 'putAvg',
        label: 'PE Avg',
        color: COLORS.put,
        values: l ? runningAverage(l.putChange) : [],
        scale: 'right',
        dashed: true,
        width: 1.5,
        visible: runningAvg,
        toggle: 'put',
      },
    ]
  }, [lines, runningAvg])

  const totalSpecs = useMemo<DecayLineSpec[]>(() => {
    const l = lines
    return [
      {
        key: 'future',
        label: 'Future',
        color: COLORS.future,
        values: l?.future ?? [],
        scale: 'left',
        dashed: true,
        width: 1,
      },
      { key: 'call', label: 'CE', color: COLORS.call, values: l?.call ?? [], scale: 'right' },
      { key: 'put', label: 'PE', color: COLORS.put, values: l?.put ?? [], scale: 'right' },
      {
        key: 'callAvg',
        label: 'CE Avg',
        color: COLORS.call,
        values: l ? runningAverage(l.call) : [],
        scale: 'right',
        dashed: true,
        width: 1.5,
        visible: runningAvg,
        toggle: 'call',
      },
      {
        key: 'putAvg',
        label: 'PE Avg',
        color: COLORS.put,
        values: l ? runningAverage(l.put) : [],
        scale: 'right',
        dashed: true,
        width: 1.5,
        visible: runningAvg,
        toggle: 'put',
      },
    ]
  }, [lines, runningAvg])

  const last = <T,>(xs: T[] | undefined): T | undefined =>
    xs?.length ? xs[xs.length - 1] : undefined
  const stamp = live ? dataTimeLabel(data?.data_time) : null
  const message = symbolsError ?? error ?? (expiry ? null : calendarError)
  const [low, high] = data?.range ?? [null, null]
  const strikeChoices = data?.strike_list ?? []
  const shownCentre = centre ?? data?.atm ?? null
  const chartHeight = fillHeight(useWindowHeight(), PAGE_AROUND_CHARTS, 2, 300)
  // The session drawn; a refresh of it keeps the chart's zoom.
  const fitKey = data
    ? `${data.underlying}|${data.date}|${data.expiry}|${data.timeframe}|${data.strikes.join(',')}`
    : ''

  const chooseMode = (next: string) => {
    const goingLive = next === 'live'
    if (!goingLive && !date) {
      setDate(data?.missing_day ? data.date : (latestDay ?? todayIst()))
    }
    setLive(goingLive)
  }
  const chooseSelection = (next: Selection) => {
    if (next === 'fixed_range' && centre == null && data?.atm != null) setCentre(data.atm)
    setSelection(next)
  }
  // A centre strike belongs to one underlying and expiry; a new one starts at its ATM.
  const chooseUnderlying = (next: string) => {
    setCentre(null)
    setUnderlying(next)
  }
  const step = (by: number) => {
    const next = symbols[symbols.indexOf(underlying) + by]
    if (next) chooseUnderlying(next)
  }

  // ── Render ─────────────────────────────────────────────────────

  return (
    <div className="w-full px-3 py-3">
      <Card>
        <CardHeader className="gap-0.5 px-4 pb-2 pt-3">
          <CardTitle className="text-lg font-semibold">Premium Decay</CardTitle>
          <p className="line-clamp-1 text-xs text-muted-foreground" title={DESCRIPTION}>
            {DESCRIPTION}
          </p>
        </CardHeader>
        <CardContent className="flex flex-col gap-3 px-4 pb-4">
          <section
            aria-label="Premium decay settings"
            className="flex flex-wrap items-end gap-x-4 gap-y-2 rounded-lg border border-border/60 px-3 py-2 text-sm"
          >
            <h3 className="sr-only">Settings</h3>

            <div className="flex items-center gap-1">
              <Button
                variant="outline"
                size="sm"
                aria-label="Previous underlying"
                disabled={symbols.indexOf(underlying) <= 0}
                onClick={() => step(-1)}
              >
                Prev
              </Button>
              <Popover open={pickerOpen} onOpenChange={setPickerOpen}>
                <PopoverTrigger asChild>
                  <Button
                    variant="outline"
                    size="sm"
                    role="combobox"
                    aria-label="Underlying"
                    aria-expanded={pickerOpen}
                    className="w-[130px] justify-start font-semibold"
                  >
                    {underlying}
                  </Button>
                </PopoverTrigger>
                <PopoverContent className="w-[220px] p-0" align="start">
                  <Command>
                    <CommandInput placeholder="Search underlying..." />
                    <CommandList>
                      <CommandEmpty>No underlying found</CommandEmpty>
                      <CommandGroup>
                        {symbols.map((s) => (
                          <CommandItem
                            key={s}
                            value={s}
                            onSelect={() => {
                              chooseUnderlying(s)
                              setPickerOpen(false)
                            }}
                          >
                            {s}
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
                disabled={symbols.indexOf(underlying) >= symbols.length - 1}
                onClick={() => step(1)}
              >
                Next
              </Button>
            </div>

            <Tabs value={live ? 'live' : 'historical'} onValueChange={chooseMode}>
              <TabsList>
                <TabsTrigger value="live">Live</TabsTrigger>
                <TabsTrigger value="historical">Historical</TabsTrigger>
              </TabsList>
            </Tabs>

            {!live && (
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
                  className="h-8 w-[140px]"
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
            )}

            <label className="flex items-center gap-2">
              <span className="text-xs font-medium text-muted-foreground">Expiry</span>
              <Select
                value={expiry}
                onValueChange={(e) => {
                  setCentre(null)
                  setPick({ key: calKey, expiry: e })
                }}
              >
                <SelectTrigger className="h-8 w-[170px]" aria-label="Expiry">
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
            </label>

            <label className="flex items-center gap-2">
              <span className="text-xs font-medium text-muted-foreground">Time</span>
              <Select value={String(timeframe)} onValueChange={(v) => setTimeframe(Number(v))}>
                <SelectTrigger className="h-8 w-[68px]" aria-label="Time">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {TIMEFRAMES.map((t) => (
                    <SelectItem key={t.value} value={String(t.value)}>
                      {t.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <Tabs value={selection} onValueChange={(v) => chooseSelection(v as Selection)}>
              <TabsList>
                <TabsTrigger value="atm_range">ATM ± range</TabsTrigger>
                <TabsTrigger value="fixed_range">Fixed strike</TabsTrigger>
              </TabsList>
            </Tabs>

            {selection === 'fixed_range' && (
              <label className="flex items-center gap-2">
                <span className="text-xs font-medium text-muted-foreground">Center strike</span>
                <Select
                  value={shownCentre == null ? '' : String(shownCentre)}
                  onValueChange={(v) => setCentre(Number(v))}
                >
                  <SelectTrigger className="h-8 w-[100px]" aria-label="Center strike">
                    <SelectValue placeholder="Strike" />
                  </SelectTrigger>
                  <SelectContent>
                    {strikeChoices.map((s) => (
                      <SelectItem key={s} value={String(s)}>
                        {decayNumber(s)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </label>
            )}

            <label className="flex items-center gap-2">
              <span className="text-xs font-medium text-muted-foreground">Strikes either side</span>
              <Select value={String(width)} onValueChange={(v) => setWidth(Number(v))}>
                <SelectTrigger className="h-8 w-[72px]" aria-label="Strike range">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {RANGES.map((r) => (
                    <SelectItem key={r} value={String(r)}>
                      {rangeLabel(r)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <span className="flex items-center gap-2">
              <span className="text-xs font-medium text-muted-foreground">Range</span>
              <span className="rounded bg-muted px-1.5 py-0.5 text-xs tabular-nums">
                {low != null && high != null ? `${decayNumber(low)} - ${decayNumber(high)}` : '--'}
              </span>
            </span>
          </section>

          <div className="flex min-w-0 flex-col gap-3">
            <section
              aria-label="Premium decay chart"
              className="rounded-lg border border-border/60"
            >
              <div className="flex flex-wrap items-center gap-3 border-b border-border/60 px-3 py-2 text-sm">
                <span className="font-semibold">Premium Decay</span>
                <Tabs value={baseline} onValueChange={(v) => setBaseline(v as Baseline)}>
                  <TabsList>
                    <TabsTrigger value="minc" title="Change from first 1-min candle close">
                      1m Close
                    </TabsTrigger>
                    <TabsTrigger value="do" title="Change from day open">
                      Day Open
                    </TabsTrigger>
                  </TabsList>
                </Tabs>
                {data?.spot != null && (
                  <span className="text-xs text-muted-foreground">
                    Spot{' '}
                    <span className="font-semibold text-foreground">{decayNumber(data.spot)}</span>
                  </span>
                )}
                <label className="ml-auto flex items-center gap-2 text-sm font-medium">
                  Running Avg
                  <Switch
                    checked={runningAvg}
                    onCheckedChange={setRunningAvg}
                    aria-label="Running Avg"
                  />
                </label>
                {stamp && (
                  <span
                    className="flex items-center gap-1.5 text-muted-foreground tabular-nums"
                    title={`Last updated: ${stamp}`}
                  >
                    <span
                      aria-hidden="true"
                      className="inline-block h-2 w-2 rounded-full bg-red-500"
                    />
                    {stamp}
                  </span>
                )}
                {data?.missing_day && (
                  <span className="text-xs font-medium text-amber-600 dark:text-amber-400">
                    {missingDayNote(data.missing_day, data.date)}
                  </span>
                )}
                {data?.unpriced && data.unpriced.length > 0 && (
                  <span
                    className="text-xs text-amber-600 dark:text-amber-400"
                    title={data.unpriced.join(', ')}
                  >
                    {data.unpriced.length} of {data.instruments.length} contracts had no price at
                    the open and count only from their first trade
                  </span>
                )}
                {loading && <span className="text-xs text-muted-foreground">Loading...</span>}
                {refreshError && (
                  <span className="text-xs text-amber-600 dark:text-amber-400">
                    Last refresh failed: {refreshError}
                  </span>
                )}
              </div>
              <div className="flex flex-wrap gap-4 px-3 py-1.5 text-xs tabular-nums">
                <span>
                  Future <b>{decayNumber(last(lines?.future) ?? null)}</b>
                </span>
                <span style={{ color: COLORS.call }}>
                  CE Change <b>{decayNumber(last(lines?.callChange) ?? null)}</b>
                </span>
                <span style={{ color: COLORS.put }}>
                  PE Change <b>{decayNumber(last(lines?.putChange) ?? null)}</b>
                </span>
              </div>
              <DecayChart
                fitKey={fitKey}
                ariaLabel="Premium decay change chart"
                time={time}
                lines={changeSpecs}
                message={message}
                height={chartHeight}
              />
            </section>

            <section
              aria-label="Call vs put premium chart"
              className="rounded-lg border border-border/60"
            >
              <div className="border-b border-border/60 px-3 py-2 text-sm font-semibold">
                Call vs Put Premium
              </div>
              <div className="flex flex-wrap gap-4 px-3 py-1.5 text-xs tabular-nums">
                <span>
                  Future <b>{decayNumber(last(lines?.future) ?? null)}</b>
                </span>
                <span style={{ color: COLORS.call }}>
                  CE <b>{decayNumber(last(lines?.call) ?? null)}</b>
                </span>
                <span style={{ color: COLORS.put }}>
                  PE <b>{decayNumber(last(lines?.put) ?? null)}</b>
                </span>
              </div>
              <DecayChart
                fitKey={fitKey}
                ariaLabel="Call vs put premium chart"
                time={time}
                lines={totalSpecs}
                message={message}
                height={chartHeight}
              />
            </section>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
