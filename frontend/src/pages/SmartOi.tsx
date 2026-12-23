/**
 * Smart OI (fork): StockMojo's Smart OI page inside OpenAlgo. The change in put
 * OI less the change in call OI for every candle, under the underlying's
 * candles, with the day's OI changes and put-call ratios beside them. From
 * OpenAlgo's own option record; with VEGA_SOURCE=stockmojo_first, from StockMojo
 * with the record behind it, and the page says when the record answered.
 */

import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { premiumDecayApi } from '@/api/premium-decay'
import { type SmartOiData, smartOiApi } from '@/api/smart-oi'
import type { StockMojoCalendar } from '@/api/vega-analysis'
import DecayChart, { type DecayLineSpec } from '@/components/premium-decay/DecayChart'
import SmartOiChart from '@/components/smart-oi/SmartOiChart'
import { Button } from '@/components/ui/button'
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
import { epochOf } from '@/lib/premiumDecay'
import {
  DEFAULT_TIMEFRAME,
  indianNumber,
  priceCandles,
  ratio,
  replayAt,
  SMART_OI_COLORS,
  SMART_OI_TIMEFRAMES,
  smartOiSeries,
} from '@/lib/smartOi'
import { dataTimeLabel, expiryLabel, tooltipTime } from '@/lib/stockmojoVega'

const DESCRIPTION =
  "Each candle's change in put open interest less its change in call open interest, under the underlying's candles: a green candle is puts building faster than calls. From the open interest OpenAlgo records through the day, worked out as StockMojo's Smart OI page works it out."
const TITLE = 'Smart OI: Net Put vs Call OI Change, Candle by Candle'
// Compact controls, so the settings take one row on a wide screen and the charts the rest.
const CONTROL = 'h-7 px-2 text-xs'
const TABS = 'h-7 p-0.5 [&>button]:h-6 [&>button]:px-2 [&>button]:text-xs'
const RANGES = Array.from({ length: 21 }, (_, i) => i)
// StockMojo's own page refreshes its live charts every 30 seconds.
const LIVE_REFRESH_MS = 30_000
// Choosing Fixed with every strike counted starts at five either side, as StockMojo's page does.
const FIXED_START_RANGE = 5
const DIFF_COLOR = '#7c3aed'

type OiView = 'change' | 'total'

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
  if (response?.status && [400, 503].includes(response.status) && typeof message === 'string') {
    return message
  }
  return null
}

function todayIst(): string {
  return new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10)
}

function anchorNote(anchor: string | null | undefined): string {
  if (anchor === 'open')
    return "Changes are measured from today's open: the previous close is not recorded."
  if (anchor === 'last reading')
    return "Changes are measured from the record's last reading until NSE's closing figures arrive."
  return ''
}

/** What a trader should know about the record's own readings; empty when there is nothing. */
function recordNotes(data: SmartOiData, timeframe: number): string[] {
  const notes = [anchorNote(data.anchor)]
  if (data.sparse && timeframe % 3 !== 0)
    notes.push(
      'Stocks are read at the close of each 3 minute candle, and every minute once you open one, so before that a 1 or 5 minute candle can miss its last change and the next one holds it.'
    )
  if (data.missed)
    notes.push(
      `${data.missed === 1 ? 'One reading' : `${data.missed} readings`} of the day ${data.missed === 1 ? 'was' : 'were'} missed; the candle after each holds its change.`
    )
  return notes.filter(Boolean)
}

export default function SmartOi() {
  const [symbols, setSymbols] = useState<string[]>([])
  const [symbolsError, setSymbolsError] = useState<string | null>(null)
  const [underlying, setUnderlying] = useState('NIFTY')
  const [pickerOpen, setPickerOpen] = useState(false)
  const [live, setLive] = useState(true)
  const [date, setDate] = useState('')
  const [timeframe, setTimeframe] = useState<number>(DEFAULT_TIMEFRAME)
  const [fixed, setFixed] = useState(false)
  const [width, setWidth] = useState(0)
  const [centre, setCentre] = useState<number | null>(null)
  const [oiView, setOiView] = useState<OiView>('change')
  const [replay, setReplay] = useState(false)
  const [replayIndex, setReplayIndex] = useState(-1)
  const [cal, setCal] = useState<CalendarState>({ key: '', calendar: null, error: null })
  const [latestDay, setLatestDay] = useState<string | null>(null)
  const [pick, setPick] = useState({ key: '', expiry: '' })
  const [data, setData] = useState<SmartOiData | null>(null)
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
  const dataRef = useRef<SmartOiData | null>(null)

  const load = useCallback(
    async (quiet = false) => {
      // Without the expiry list the record can still answer for its own expiry.
      if (!underlying || (!expiry && !calendarError)) return
      if (quiet && busyRef.current) return
      const seq = ++seqRef.current
      busyRef.current = true
      if (!quiet) setLoading(true)
      try {
        const res = await smartOiApi.getData({
          underlying,
          ...(expiry ? { expiry } : {}),
          ...(day ? { date: day } : {}),
          range: width,
          ...(fixed && centre != null ? { centre_strike: centre } : {}),
        })
        if (seq !== seqRef.current) return
        if (res.status !== 'success' || !res.data) throw new Error(res.message)
        dataRef.current = res.data
        setData(res.data)
        setError(null)
        setRefreshError(null)
      } catch (failure) {
        if (seq !== seqRef.current) return
        const why = reasonOf(failure) ?? 'Smart OI could not be loaded. Try again shortly.'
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
    [underlying, expiry, calendarError, day, width, fixed, centre]
  )

  useEffect(() => {
    load()
  }, [load])

  // The timer keeps running across a change of choice; each tick reloads the current one.
  const refresh = useEffectEvent(() => {
    if (document.visibilityState === 'visible' && !replay) load(true)
  })
  useEffect(() => {
    if (!live) return
    const id = setInterval(refresh, LIVE_REFRESH_MS)
    return () => clearInterval(id)
  }, [live])

  // ── Series ─────────────────────────────────────────────────────

  const shown = useMemo(
    () => (data && replay && replayIndex >= 0 ? replayAt(data, replayIndex) : data),
    [data, replay, replayIndex]
  )
  const series = useMemo(() => (shown ? smartOiSeries(shown, timeframe) : null), [shown, timeframe])
  const candles = useMemo(
    () => (shown && series ? priceCandles(shown.spot, timeframe, series.time) : []),
    [shown, series, timeframe]
  )
  const time = useMemo(() => series?.time ?? [], [series])

  const oiSpecs = useMemo<DecayLineSpec[]>(() => {
    const total = oiView === 'total'
    const tag = total ? 'Total' : 'Chg Day'
    return [
      {
        key: 'put',
        label: `Put OI (${tag})`,
        color: SMART_OI_COLORS.put,
        values: (total ? series?.po : series?.poDayChange) ?? [],
        scale: 'left',
        format: indianNumber,
      },
      {
        key: 'call',
        label: `Call OI (${tag})`,
        color: SMART_OI_COLORS.call,
        values: (total ? series?.co : series?.coDayChange) ?? [],
        scale: 'left',
        format: indianNumber,
      },
      {
        key: 'diff',
        label: `PE-CE (${tag})`,
        color: DIFF_COLOR,
        values: (total ? series?.diffTotal : series?.diffDayChange) ?? [],
        scale: 'right',
        format: indianNumber,
      },
    ]
  }, [series, oiView])

  const pcrSpecs = useMemo<DecayLineSpec[]>(
    () => [
      {
        key: 'pcr',
        label: 'OI PCR',
        color: '#2196F3',
        values: series?.pcr ?? [],
        scale: 'right',
        format: ratio,
      },
      {
        key: 'volPcr',
        label: 'Vol PCR (Total)',
        color: '#f59e0b',
        values: series?.volPcrTotal ?? [],
        scale: 'right',
        format: ratio,
      },
    ],
    [series]
  )

  const notes = data ? recordNotes(data, timeframe) : []
  const stamp = live ? dataTimeLabel(data?.data_time) : null
  // A list that could not be read hides nothing the record could still draw.
  const message = error ?? (data ? null : (symbolsError ?? calendarError))
  const [low, high] = data?.range ?? [null, null]
  const strikeChoices = data?.strike_list ?? []
  const shownCentre = centre ?? data?.atm ?? null
  // The session drawn; a refresh of it keeps the charts' zoom.
  // A live ATM that moves keeps the zoom; a new choice, and each replay minute, refits.
  const fitKey = data
    ? `${data.source}|${data.underlying}|${data.date}|${data.expiry}|${timeframe}|${width}|${fixed}|${centre}|${replay ? replayIndex : 'all'}`
    : ''
  const lastPoint = data ? data.time.length - 1 : -1
  const replayStamp =
    data && replay && replayIndex >= 0 ? tooltipTime(epochOf(data.time[replayIndex])) : null

  // A new underlying, expiry or mode goes back to Auto ATM, as StockMojo's page does.
  const backToAuto = () => {
    setFixed(false)
    setCentre(null)
    setReplay(false)
  }
  const chooseMode = (next: string) => {
    const goingLive = next === 'live'
    if (!goingLive && !date) setDate(latestDay ?? todayIst())
    backToAuto()
    setLive(goingLive)
  }
  const chooseFixed = (next: boolean) => {
    if (next) {
      if (width === 0) setWidth(FIXED_START_RANGE)
      if (centre == null && data?.atm != null) setCentre(data.atm)
    }
    setFixed(next)
  }
  // Every strike is counted only around ATM; choosing All goes back to it.
  const chooseWidth = (next: number) => {
    if (next === 0) setFixed(false)
    setWidth(next)
  }
  const chooseUnderlying = (next: string) => {
    backToAuto()
    setUnderlying(next)
  }
  const step = (by: number) => {
    const next = symbols[symbols.indexOf(underlying) + by]
    if (next) chooseUnderlying(next)
  }
  const toggleReplay = (on: boolean) => {
    setReplayIndex(on ? lastPoint : -1)
    setReplay(on)
  }

  // ── Render ─────────────────────────────────────────────────────

  // The page fills the height between the app's bars; the charts take what the settings leave.
  return (
    <div
      data-page-flush
      className="flex h-[calc(100dvh-var(--frame-h))] min-h-[560px] min-w-0 flex-col gap-1.5 px-2 py-1.5"
    >
      <h1 className="sr-only">{TITLE}</h1>
      <p className="sr-only">{DESCRIPTION}</p>
      <section
        aria-label="Smart OI settings"
        className="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs"
      >
        <h3 className="sr-only">Settings</h3>

        <div className="flex items-center gap-1">
          <Button
            variant="outline"
            className={CONTROL}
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
                role="combobox"
                aria-label="Underlying"
                aria-expanded={pickerOpen}
                className={`${CONTROL} w-[96px] justify-start font-semibold`}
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
            className={CONTROL}
            aria-label="Next underlying"
            disabled={symbols.indexOf(underlying) >= symbols.length - 1}
            onClick={() => step(1)}
          >
            Next
          </Button>
        </div>

        <Select
          value={expiry}
          onValueChange={(e) => {
            backToAuto()
            setPick({ key: calKey, expiry: e })
          }}
        >
          <SelectTrigger className="h-7 w-[136px] text-xs" aria-label="Expiry">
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

        <Tabs value={String(timeframe)} onValueChange={(v) => setTimeframe(Number(v))}>
          <TabsList aria-label="Candle length" className={TABS}>
            {SMART_OI_TIMEFRAMES.map((t) => (
              <TabsTrigger key={t} value={String(t)}>
                {t}m
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>

        <Tabs value={live ? 'live' : 'historical'} onValueChange={chooseMode}>
          <TabsList className={TABS}>
            <TabsTrigger value="live">Live</TabsTrigger>
            <TabsTrigger value="historical">Historical</TabsTrigger>
          </TabsList>
        </Tabs>

        {!live && (
          <div className="flex items-center gap-1">
            <Button
              variant="outline"
              className={CONTROL}
              aria-label="Previous trading day"
              disabled={!calendar?.prev_day}
              onClick={() => calendar?.prev_day && setDate(calendar.prev_day)}
            >
              Prev
            </Button>
            <Input
              type="date"
              aria-label="Session date"
              className="h-7 w-[130px] text-xs"
              value={date}
              min={calendar?.first_day ?? undefined}
              max={latestDay ?? todayIst()}
              onChange={(e) => e.target.value && setDate(e.target.value)}
            />
            <Button
              variant="outline"
              className={CONTROL}
              aria-label="Next trading day"
              disabled={!calendar?.next_day}
              onClick={() => calendar?.next_day && setDate(calendar.next_day)}
            >
              Next
            </Button>
          </div>
        )}

        <Tabs value={fixed ? 'fixed' : 'auto'} onValueChange={(v) => chooseFixed(v === 'fixed')}>
          <TabsList aria-label="Mode" className={TABS}>
            <TabsTrigger value="auto">Auto ATM</TabsTrigger>
            <TabsTrigger value="fixed">Fixed</TabsTrigger>
          </TabsList>
        </Tabs>

        {fixed && (
          <Select
            value={shownCentre == null ? '' : String(shownCentre)}
            onValueChange={(v) => setCentre(Number(v))}
          >
            <SelectTrigger className="h-7 w-[90px] text-xs" aria-label="Fixed strike">
              <SelectValue placeholder="Strike" />
            </SelectTrigger>
            <SelectContent>
              {strikeChoices.map((s) => (
                <SelectItem key={s} value={String(s)}>
                  {s}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}

        <label className="flex items-center gap-1">
          <span className="text-muted-foreground">± Range</span>
          <Select value={String(width)} onValueChange={(v) => chooseWidth(Number(v))}>
            <SelectTrigger className="h-7 w-[64px] text-xs" aria-label="Strike range">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {RANGES.map((r) => (
                <SelectItem key={r} value={String(r)}>
                  {r === 0 ? 'All' : r}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </label>

        <span className="tabular-nums text-muted-foreground" title="Strikes counted">
          {low != null && high != null ? `(${low} - ${high})` : '--'}
        </span>

        <div className="ml-auto flex items-center gap-2">
          {loading && <span className="text-muted-foreground">Loading...</span>}
          <label className="flex items-center gap-1.5 font-medium">
            Replay
            <Switch
              checked={replay}
              disabled={loading || lastPoint < 1}
              onCheckedChange={toggleReplay}
              aria-label="Replay"
            />
          </label>
          {stamp && (
            <span
              className="flex items-center gap-1.5 tabular-nums text-muted-foreground"
              title={`Last updated: ${stamp}`}
            >
              <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full bg-red-500" />
              {stamp}
            </span>
          )}
        </div>
      </section>

      {data?.source === 'openalgo' && !data.fallback_reason && notes.length > 0 && (
        <output className="block shrink-0 text-xs text-muted-foreground">{notes.join(' ')}</output>
      )}
      {data?.source === 'openalgo' && data.fallback_reason && (
        <output className="block shrink-0 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-xs text-amber-700 dark:text-amber-300">
          <b>OpenAlgo's own option record, not StockMojo:</b> {data.fallback_reason} Its totals
          agree with StockMojo's to about 0.01%, not exactly. {notes.join(' ')}
        </output>
      )}
      {data?.limited && (
        <output className="block shrink-0 text-xs text-amber-700 dark:text-amber-300">
          Your StockMojo plan shows this session up to {dataTimeLabel(data.data_time)}.
        </output>
      )}
      {refreshError && (
        <p className="shrink-0 text-xs text-amber-600 dark:text-amber-400">
          Last refresh failed: {refreshError}
        </p>
      )}
      {replay && data && (
        <div className="flex shrink-0 items-center gap-3 text-xs">
          <span className="font-medium">Replay</span>
          <input
            type="range"
            aria-label="Replay minute"
            className="flex-1"
            min={0}
            max={lastPoint}
            value={replayIndex < 0 ? lastPoint : replayIndex}
            onChange={(e) => setReplayIndex(Number(e.target.value))}
          />
          <span className="w-32 tabular-nums">{replayStamp}</span>
          <Button variant="outline" className={CONTROL} onClick={() => toggleReplay(false)}>
            Exit replay
          </Button>
        </div>
      )}

      <div className="grid min-h-0 flex-1 grid-rows-[minmax(0,3fr)_minmax(0,2fr)] gap-1.5 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] lg:grid-rows-1">
        <section aria-label="Smart OI" className="min-h-0 rounded border border-border/60">
          <SmartOiChart
            underlying={data?.underlying ?? underlying}
            fitKey={fitKey}
            price={candles}
            smart={series?.candles ?? []}
            callVol={series?.callVol ?? []}
            putVol={series?.putVol ?? []}
            message={message}
          />
        </section>
        <div className="grid min-h-0 grid-rows-2 gap-1.5">
          <section
            aria-label="Open interest change"
            className="min-h-0 rounded border border-border/60"
          >
            <DecayChart
              fitKey={`${fitKey}|${oiView}`}
              ariaLabel={
                oiView === 'total' ? 'Open interest total chart' : 'Open interest change chart'
              }
              time={time}
              lines={oiSpecs}
              message={message}
              legendExtra={
                <fieldset
                  aria-label="Open interest view"
                  className="m-0 ml-1 flex min-w-0 rounded border border-border p-0"
                >
                  {(['change', 'total'] as const).map((v) => (
                    <button
                      key={v}
                      type="button"
                      aria-pressed={oiView === v}
                      onClick={() => setOiView(v)}
                      className={`px-1.5 py-px ${oiView === v ? 'bg-muted font-semibold' : 'text-muted-foreground'}`}
                    >
                      {v === 'change' ? 'Chg' : 'Total'}
                    </button>
                  ))}
                </fieldset>
              }
            />
          </section>
          <section aria-label="Put-call ratio" className="min-h-0 rounded border border-border/60">
            <DecayChart
              fitKey={fitKey}
              ariaLabel="Put-call ratio chart"
              time={time}
              lines={pcrSpecs}
              message={message}
            />
          </section>
        </div>
      </div>
    </div>
  )
}
