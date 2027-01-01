import { Check, ChevronsUpDown } from 'lucide-react'
import type * as PlotlyTypes from 'plotly.js'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { type CandleData, type OIProfileDataResponse, oiProfileApi } from '@/api/oi-profile'
import {
  ChartMessage,
  CONTROL,
  PanelHeader,
  PhoneTabs,
  StatStrip,
  ToolBand,
  TRIGGER,
} from '@/components/options-b/ToolParts'
import { Button } from '@/components/ui/button'
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from '@/components/ui/command'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useMediaQuery } from '@/hooks/useMediaQuery'
import { useSupportedExchanges } from '@/hooks/useSupportedExchanges'
import { TABLET_UP_QUERY } from '@/lib/breakpoints'
import { subscribeQuotes } from '@/lib/MarketDataManager'
import {
  applyLiveOi,
  changeLabel,
  type LiveOi,
  lastTradedBeforeToday,
  liveOiKey,
} from '@/lib/oiProfileLive'
import Plot from '@/lib/Plot2D'
import {
  lakhCroreTicks,
  PLOT_MODEBAR,
  PLOT_MODEBAR_GLYPHS,
  PLOT_MONO,
  plotAxis,
  plotFrame,
  plotLook,
  softBar,
  withAlpha,
} from '@/lib/plotLook'
import { serverSentence } from '@/lib/serverSentence'
import { PLOTLY_INDIAN_LOCALE } from '@/lib/trading/format'
import { useThemeStore } from '@/stores/themeStore'
import { showToast } from '@/utils/toast'

// FNO_EXCHANGES and DEFAULT_UNDERLYINGS are now provided by useSupportedExchanges() hook

// The backend sums at most this many expiries in one request
const MAX_EXPIRIES = 6

const INTERVAL_DAYS: Record<string, number> = {
  '1m': 1,
  '5m': 5,
  '15m': 7,
}

// How often a live page re-asks for the profile, in milliseconds. A closed
// market cannot move, but the beat still has to come back slowly rather than
// stop: a page left open overnight has to notice the next session opening.
const LIVE_REFRESH_MS = 3 * 60 * 1000
// How often the OI columns redraw from live ticks.
const LIVE_REDRAW_MS = 2000
const CLOSED_REFRESH_MS = 15 * 60 * 1000

// An underlying nobody has looked at today has no previous-session OI cached
// for its legs; the backend fetches those in the background and says so rather
// than holding the request. The change columns fill in over a few of these.
const PENDING_REFRESH_MS = 10 * 1000

// Strikes either side of ATM kept in view regardless of how narrow the day's
// price range is, so the OI columns always carry some context.
const MIN_STRIKES_IN_VIEW = 5

function convertExpiryForAPI(expiry: string): string {
  if (!expiry) return ''
  const parts = expiry.split('-')
  if (parts.length === 3) {
    return `${parts[0]}${parts[1].toUpperCase()}${parts[2].slice(-2)}`
  }
  return expiry.replace(/-/g, '').toUpperCase()
}

function candleEpochSeconds(candle: CandleData): number | null {
  const raw = candle.timestamp ?? candle.time
  if (raw === undefined || raw === null) return null
  if (typeof raw === 'number') {
    return raw > 1e12 ? Math.floor(raw / 1000) : raw
  }
  const d = new Date(String(raw))
  return Number.isNaN(d.getTime()) ? null : Math.floor(d.getTime() / 1000)
}

function formatCandleTime(candle: CandleData): string {
  const raw = candle.timestamp ?? candle.time
  if (!raw) return ''
  if (typeof raw === 'number') {
    const ms = raw > 1e12 ? raw : raw * 1000
    const d = new Date(ms)
    const dd = String(d.getDate()).padStart(2, '0')
    const mon = d.toLocaleString('en', { month: 'short' })
    const hh = String(d.getHours()).padStart(2, '0')
    const mm = String(d.getMinutes()).padStart(2, '0')
    return `${dd}-${mon} ${hh}:${mm}`
  }
  const s = String(raw)
  try {
    const d = new Date(s)
    if (!Number.isNaN(d.getTime())) {
      const dd = String(d.getDate()).padStart(2, '0')
      const mon = d.toLocaleString('en', { month: 'short' })
      const hh = String(d.getHours()).padStart(2, '0')
      const mm = String(d.getMinutes()).padStart(2, '0')
      return `${dd}-${mon} ${hh}:${mm}`
    }
  } catch {
    /* use raw */
  }
  return s
}

export default function OIProfile() {
  const { mode, appMode } = useThemeStore()
  const { toolsFnoExchanges, defaultToolsFnoExchange, defaultUnderlyings, isCrypto } =
    useSupportedExchanges()
  // Indian exchanges group the price scale the Indian way and count open
  // interest in lakh and crore; crypto keeps Plotly's own K and M.
  const indianFigures = !isCrypto
  // From 768 the three panes sit side by side; a phone shows one at a time
  const wide = useMediaQuery(TABLET_UP_QUERY)
  const [phonePane, setPhonePane] = useState('futures')

  const [selectedExchange, setSelectedExchange] = useState(defaultToolsFnoExchange)
  const [underlyings, setUnderlyings] = useState<string[]>(
    defaultUnderlyings[defaultToolsFnoExchange] || []
  )
  const [underlyingOpen, setUnderlyingOpen] = useState(false)
  const [selectedUnderlying, setSelectedUnderlying] = useState(
    defaultUnderlyings[defaultToolsFnoExchange]?.[0] || ''
  )
  const [expiries, setExpiries] = useState<string[]>([])
  // Multiple expiries can be ticked; their OI is summed per strike.
  const [selectedExpiries, setSelectedExpiries] = useState<string[]>([])
  const [expiryOpen, setExpiryOpen] = useState(false)
  const [intervals, setIntervals] = useState<string[]>(['5m'])
  const [selectedInterval, setSelectedInterval] = useState('5m')
  const [profileData, setProfileData] = useState<OIProfileDataResponse | null>(null)
  // When the answer on screen came, epoch ms: a live tick from before it gives way to it.
  const [answeredAt, setAnsweredAt] = useState(0)
  const [expiryTry, setExpiryTry] = useState(0)
  const [isLoading, setIsLoading] = useState(false)
  const requestIdRef = useRef(0)
  // Arbitrary time window (unix seconds) the user drag-selected on the
  // candlestick panel. When set, OI change is scoped to this window instead
  // of the default "vs previous day's close".
  const [windowRange, setWindowRange] = useState<{ start: number; end: number } | null>(null)

  // Re-sync exchange when broker capabilities load asynchronously
  useEffect(() => {
    setSelectedExchange((prev) =>
      prev && toolsFnoExchanges.some((ex) => ex.value === prev) ? prev : defaultToolsFnoExchange
    )
  }, [defaultToolsFnoExchange, toolsFnoExchanges])

  // Fetch supported intervals on mount. The selection is checked against them
  // as it stands when they arrive, not as it was at mount.
  useEffect(() => {
    const fetchIntervals = async () => {
      try {
        const response = await oiProfileApi.getIntervals()
        if (response.status === 'success' && response.data?.intervals.length) {
          const offered = response.data.intervals
          setIntervals(offered)
          setSelectedInterval((current) => (offered.includes(current) ? current : offered[0]))
        }
      } catch {
        // Keep defaults
      }
    }
    fetchIntervals()
  }, [])

  // Which selection the plot on screen belongs to. The two-pass load below
  // needs to know whether there is anything painted yet for what is being
  // asked for - a repaint of the same selection must not blank its change
  // columns on the way through. It is the key of a FULL answer only, and is
  // cleared whenever the screen stops holding one.
  const paintedKeyRef = useRef<string | null>(null)

  // Fetch underlyings when exchange changes
  const exchangeDefaults = defaultUnderlyings[selectedExchange]
  useEffect(() => {
    const defaults = exchangeDefaults || []
    setUnderlyings(defaults)
    setSelectedUnderlying(defaults[0] || '')
    setExpiries([])
    setSelectedExpiries([])
    setProfileData(null)
    paintedKeyRef.current = null
    setWindowRange(null)

    let cancelled = false
    const fetchUnderlyings = async () => {
      try {
        const response = await oiProfileApi.getUnderlyings(selectedExchange)
        if (cancelled) return
        if (response.status === 'success' && response.underlyings.length > 0) {
          setUnderlyings(response.underlyings)
          if (!response.underlyings.includes(defaults[0])) {
            setSelectedUnderlying(response.underlyings[0])
          }
        }
      } catch {
        // Keep defaults
      }
    }
    fetchUnderlyings()
    return () => {
      cancelled = true
    }
  }, [selectedExchange, exchangeDefaults])

  // Fetch expiries when underlying changes, or again when that failed
  // biome-ignore lint/correctness/useExhaustiveDependencies: expiryTry is the trigger of a retry, not a value read inside
  useEffect(() => {
    if (!selectedUnderlying) return
    setExpiries([])
    setSelectedExpiries([])
    setProfileData(null)
    paintedKeyRef.current = null
    setWindowRange(null)

    let cancelled = false
    const fetchExpiries = async () => {
      try {
        const response = await oiProfileApi.getExpiries(selectedExchange, selectedUnderlying)
        if (cancelled) return
        if (response.status === 'success' && response.expiries.length > 0) {
          setExpiries(response.expiries)
          setSelectedExpiries([response.expiries[0]])
        } else {
          setExpiries([])
          setSelectedExpiries([])
        }
      } catch (error) {
        if (cancelled) return
        setExpiries([])
        setSelectedExpiries([])
        showToast.error(
          serverSentence(
            error,
            `Could not load the expiries of ${selectedUnderlying}. Press Refresh to try again.`
          )
        )
      }
    }
    fetchExpiries()
    return () => {
      cancelled = true
    }
  }, [selectedUnderlying, selectedExchange, expiryTry])

  // Fetch profile data
  const fetchProfileData = useCallback(async () => {
    if (selectedExpiries.length === 0) return
    const requestId = ++requestIdRef.current
    setIsLoading(true)
    const show = (answer: OIProfileDataResponse) => {
      setProfileData(answer)
      setAnsweredAt(Date.now())
    }
    try {
      const expiriesForAPI = selectedExpiries.map(convertExpiryForAPI)
      const days = INTERVAL_DAYS[selectedInterval] || 5
      const params = {
        underlying: selectedUnderlying,
        exchange: selectedExchange,
        expiry_date: expiriesForAPI[0],
        expiry_dates: expiriesForAPI,
        interval: selectedInterval,
        days,
        ...(windowRange ? { window_start: windowRange.start, window_end: windowRange.end } : {}),
      }
      const selectionKey = JSON.stringify(params)

      // Open interest answers in well under a second. The change columns need
      // the open interest every leg carried into the session, which is one
      // broker history call each the first time it is asked for - most of a
      // minute over a full chain. So paint the fast answer straight away and
      // upgrade it when the slow one lands, rather than holding a blank page.
      // Only on a selection that has nothing on screen yet: repainting a
      // selection already showing its change columns would blank them.
      if (paintedKeyRef.current !== selectionKey && !windowRange) {
        const fast = await oiProfileApi.getProfileData({ ...params, include_change: false })
        if (requestIdRef.current !== requestId) return
        if (fast.status === 'success') {
          show(fast)
          // The screen now holds a fast answer, which is no selection's full
          // one. Without this, switching away and straight back would find the
          // old key still here and skip the fast pass, leaving the other
          // selection's chain on screen under this one's title.
          paintedKeyRef.current = null
        }
      }

      const response = await oiProfileApi.getProfileData(params)
      if (requestIdRef.current !== requestId) return
      if (response.status === 'success') {
        show(response)
        paintedKeyRef.current = selectionKey
        // A success can still carry a note, when the daily OI change covers
        // only some contracts because loading the rest took too long.
        if (response.message) showToast.warning(response.message)
      } else {
        showToast.error(response.message || 'Failed to fetch OI Profile data')
      }
    } catch (error) {
      if (requestIdRef.current !== requestId) return
      showToast.error(serverSentence(error, 'Failed to fetch OI Profile data'))
    } finally {
      if (requestIdRef.current === requestId) setIsLoading(false)
    }
  }, [selectedUnderlying, selectedExpiries, selectedExchange, selectedInterval, windowRange])

  useEffect(() => {
    if (selectedExpiries.length > 0) {
      fetchProfileData()
    }
  }, [selectedExpiries, fetchProfileData])

  // Keep the page live. The exchange republishes open interest every few
  // minutes, so a three-minute beat is as fresh as the number can be; the
  // backend shares one answer across every client asking for the same
  // picture, so the beat costs the broker nothing extra. It skips while the
  // tab is hidden, and stretches rather than stops once the market closes -
  // only a fetch can tell the page the next session has opened.
  //
  // A drag-selected window is a fixed [start, end]; once it has ended, re-asking cannot
  // change it.
  const liveRefreshPaused =
    selectedExpiries.length === 0 ||
    (windowRange !== null && answeredAt > (windowRange.end + 1) * 1000)
  const refreshMs = profileData?.oi_change_pending
    ? PENDING_REFRESH_MS
    : profileData?.market_open === false
      ? CLOSED_REFRESH_MS
      : LIVE_REFRESH_MS
  const opensAt = profileData?.opens_at

  // biome-ignore lint/correctness/useExhaustiveDependencies: each answer starts the wait afresh
  useEffect(() => {
    if (liveRefreshPaused) return

    const beat = () => {
      if (!document.hidden) fetchProfileData()
    }
    const timer = setInterval(beat, refreshMs)
    // The answer names today's open while it is ahead: waiting out a closed beat left the
    // last session's figures on screen for up to 15 minutes after it.
    const opening = opensAt
      ? setTimeout(beat, Math.max(PENDING_REFRESH_MS, opensAt - Date.now()))
      : undefined
    // A tab coming back to the front is stale by however long it was away.
    const onVisible = () => {
      if (!document.hidden) fetchProfileData()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      clearInterval(timer)
      clearTimeout(opening)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [liveRefreshPaused, refreshMs, opensAt, answeredAt, fetchProfileData])

  // Drag-select a range on the candlestick panel to scope OI change to that
  // window instead of the default daily delta. Clears when the interval
  // changes, since a window from a different candle set is meaningless.
  // biome-ignore lint/correctness/useExhaustiveDependencies: selectedInterval is the trigger, not a value read inside
  useEffect(() => {
    setWindowRange(null)
  }, [selectedInterval])

  const handlePlotSelected = useCallback(
    (event: PlotlyTypes.PlotSelectionEvent | undefined) => {
      if (!event?.points?.length || !profileData?.candles) return
      // Only the candlestick trace (curveNumber 0) carries a meaningful time axis.
      const candleIndices = event.points.filter((p) => p.curveNumber === 0).map((p) => p.pointIndex)
      if (candleIndices.length === 0) return
      const minIdx = Math.min(...candleIndices)
      const maxIdx = Math.max(...candleIndices)
      const start = candleEpochSeconds(profileData.candles[minIdx])
      const last = candleEpochSeconds(profileData.candles[maxIdx])
      const minutes = Number.parseInt(profileData.interval ?? selectedInterval, 10)
      if (start === null || last === null || !(minutes > 0)) return
      // A candle is stamped with its start, so the window runs to the end of the last one.
      // Stopping at its start counted only its first minute, and no single candle could be
      // chosen.
      setWindowRange({ start, end: last + minutes * 60 - 1 })
    },
    [profileData, selectedInterval]
  )

  const clearWindow = useCallback(() => setWindowRange(null), [])

  // Tick an expiry on or off. The last one cannot be unticked - an empty
  // selection has nothing to plot.
  const toggleExpiry = useCallback(
    (expiry: string) => {
      setSelectedExpiries((prev) => {
        if (prev.includes(expiry)) {
          return prev.length === 1 ? prev : prev.filter((e) => e !== expiry)
        }
        if (prev.length >= MAX_EXPIRIES) {
          showToast.error(`You can combine up to ${MAX_EXPIRIES} expiries`)
          return prev
        }
        // Keep the chart's expiry order the same as the dropdown's
        return [...prev, expiry].sort((a, b) => expiries.indexOf(a) - expiries.indexOf(b))
      })
    },
    [expiries]
  )

  // Theme colors: the app's tokens. Candles rise in profit and fall in loss;
  // calls in profit and puts in loss, as on the Option Chain, the day's change a
  // lighter step of the same; the ATM strike in the accent.
  const themeColors = useMemo(() => {
    const look = plotLook(mode, appMode)
    return {
      look,
      text: look.text,
      ceOI: softBar(look.profit, 0.55),
      peOI: softBar(look.loss, 0.55),
      ceChange: softBar(withAlpha(look.profit, 0.6), 0.25),
      peChange: softBar(withAlpha(look.loss, 0.6), 0.25),
      atmLine: look.accent,
      increasing: look.profit,
      decreasing: look.loss,
    }
  }, [mode, appMode])

  // Plotly config
  const plotConfig: Partial<PlotlyTypes.Config> = useMemo(
    () => ({
      ...(indianFigures ? PLOTLY_INDIAN_LOCALE : {}),
      displayModeBar: true,
      displaylogo: false,
      modeBarButtonsToRemove: [
        'pan2d',
        'lasso2d',
        'autoScale2d',
        'toggleSpikelines',
      ] as PlotlyTypes.ModeBarDefaultButtons[],
      responsive: true,
    }),
    [indianFigures]
  )

  // Live open interest. Where the broker's feed carries `oi`, the ticks that
  // are already flowing to this browser keep the columns current between polls,
  // at no cost to the broker API. A broker whose feed omits it simply never
  // fills the map, and the polled numbers stand.
  //
  // The set of contracts is keyed as a string so a re-poll returning the same
  // contracts does not tear down and rebuild every subscription.
  const liveLegsKey = useMemo(() => {
    const exchange = profileData?.options_exchange
    if (!exchange || !profileData?.oi_chain) return ''
    const symbols = new Set<string>()
    for (const row of profileData.oi_chain) {
      for (const leg of row.ce_legs ?? []) symbols.add(leg.symbol)
      for (const leg of row.pe_legs ?? []) symbols.add(leg.symbol)
    }
    // No contracts means nothing to stream: no key, so no subscription and no
    // reason to open the shared socket.
    if (symbols.size === 0) return ''
    return [exchange, ...[...symbols].sort()].join('|')
  }, [profileData?.options_exchange, profileData?.oi_chain])
  const liveEnabled = liveLegsKey !== '' && profileData?.market_open !== false

  // Ticks land in a ref, not in state: they arrive far faster than a bar chart
  // can usefully redraw, and putting each one in state would re-render the
  // whole page per tick. The plot reads a snapshot taken on a slow beat.
  const liveOiRef = useRef(new Map<string, LiveOi>())
  const liveDirtyRef = useRef(false)
  const [liveSnapshot, setLiveSnapshot] = useState<Map<string, LiveOi>>(() => new Map())

  useEffect(() => {
    liveOiRef.current = new Map()
    setLiveSnapshot(new Map())
    if (!liveEnabled) return
    const [exchange, ...symbols] = liveLegsKey.split('|')
    return subscribeQuotes(
      symbols.map((symbol) => ({ symbol, exchange })),
      ({ symbol, exchange: ex, data }) => {
        // Only a positive OI is usable (0 means "not carried" on some brokers),
        // and its age is when OI last arrived, not when this tick did: a
        // price-only tick re-sends the cached OI and must not keep it fresh.
        const { oi, oi_updated_at: at, last_trade_time: lastTrade } = data
        if (typeof oi !== 'number' || !(oi > 0) || typeof at !== 'number') return
        if (lastTradedBeforeToday(lastTrade)) return
        const key = liveOiKey(ex, symbol)
        const prev = liveOiRef.current.get(key)
        if (prev?.oi === oi && prev.at === at) return
        liveOiRef.current.set(key, { oi, at })
        liveDirtyRef.current = true
      }
    )
  }, [liveLegsKey, liveEnabled])

  useEffect(() => {
    const timer = setInterval(() => {
      if (!liveDirtyRef.current) return
      liveDirtyRef.current = false
      setLiveSnapshot(new Map(liveOiRef.current))
    }, LIVE_REDRAW_MS)
    return () => clearInterval(timer)
  }, [])

  const live = useMemo(
    () =>
      applyLiveOi(
        profileData?.oi_chain ?? [],
        liveSnapshot,
        profileData?.options_exchange ?? '',
        answeredAt
      ),
    [profileData?.oi_chain, profileData?.options_exchange, liveSnapshot, answeredAt]
  )

  // Build the 3-column plot
  const profilePlot = useMemo(() => {
    // The OI columns are the point of the page; the futures candles are
    // context. A broker that answers the chain but not the futures history
    // used to blank the whole plot, so only the chain is required here.
    if (!profileData?.oi_chain?.length) return { data: [], layout: {} }

    const candles = profileData.candles ?? []
    const oiChain = live.chain
    const atmStrike = profileData.atm_strike

    // Futures candle time labels (category x-axis)
    const candleTimes = candles.map(formatCandleTime)
    const opens = candles.map((c) => c.open)
    const highs = candles.map((c) => c.high)
    const lows = candles.map((c) => c.low)
    const closes = candles.map((c) => c.close)

    // OI data
    const strikes = oiChain.map((item) => item.strike)
    const ceOI = oiChain.map((item) => item.ce_oi)
    const peOI = oiChain.map((item) => -item.pe_oi) // negative for left side
    const ceOIChange = oiChain.map((item) => item.ce_oi_change)
    const peOIChange = oiChain.map((item) => -item.pe_oi_change)

    // Custom data for hover on PE (show absolute values)
    const peOIAbs = oiChain.map((item) => item.pe_oi)
    const peOIChangeAbs = oiChain.map((item) => item.pe_oi_change)

    // Tick labels for candle x-axis (show every Nth)
    const total = candleTimes.length
    const tickStep = Math.max(1, Math.floor(total / 10))
    const candleTickVals = candleTimes.filter((_, i) => i % tickStep === 0)

    const data: PlotlyTypes.Data[] = [
      // Column 1: Futures candlestick
      {
        x: candleTimes,
        open: opens,
        high: highs,
        low: lows,
        close: closes,
        type: 'candlestick' as const,
        name: profileData.futures_symbol || 'Futures',
        xaxis: 'x',
        yaxis: 'y',
        increasing: { line: { color: themeColors.increasing } },
        decreasing: { line: { color: themeColors.decreasing } },
        showlegend: false,
      },
      // Column 2: CE OI (right side - positive)
      {
        y: strikes,
        x: ceOI,
        type: 'bar' as const,
        orientation: 'h' as const,
        name: 'CE OI',
        marker: themeColors.ceOI,
        xaxis: 'x2',
        yaxis: 'y',
        hovertemplate: '<b>%{y} CE</b><br>OI: %{x:,.0f}<extra></extra>',
        showlegend: false,
      },
      // Column 2: PE OI (left side - negative)
      {
        y: strikes,
        x: peOI,
        type: 'bar' as const,
        orientation: 'h' as const,
        name: 'PE OI',
        marker: themeColors.peOI,
        xaxis: 'x2',
        yaxis: 'y',
        customdata: peOIAbs,
        hovertemplate: '<b>%{y} PE</b><br>OI: %{customdata:,.0f}<extra></extra>',
        showlegend: false,
      },
      // Column 3: CE OI Change (right side)
      {
        y: strikes,
        x: ceOIChange,
        type: 'bar' as const,
        orientation: 'h' as const,
        name: 'CE Change',
        marker: themeColors.ceChange,
        xaxis: 'x3',
        yaxis: 'y',
        hovertemplate: '<b>%{y} CE</b><br>Change: %{x:,.0f}<extra></extra>',
        showlegend: false,
      },
      // Column 3: PE OI Change (left side - negative)
      {
        y: strikes,
        x: peOIChange,
        type: 'bar' as const,
        orientation: 'h' as const,
        name: 'PE Change',
        marker: themeColors.peChange,
        xaxis: 'x3',
        yaxis: 'y',
        customdata: peOIChangeAbs,
        hovertemplate: '<b>%{y} PE</b><br>Change: %{customdata:,.0f}<extra></extra>',
        showlegend: false,
      },
    ]

    // ATM horizontal line
    const shapes: Partial<PlotlyTypes.Shape>[] = atmStrike
      ? [
          {
            type: 'line' as const,
            x0: 0,
            x1: 1,
            xref: 'paper' as const,
            y0: atmStrike,
            y1: atmStrike,
            line: { color: themeColors.atmLine, width: 1, dash: 'dash' as const },
          },
        ]
      : []

    const annotations: Partial<PlotlyTypes.Annotations>[] = atmStrike
      ? [
          {
            x: 0,
            xref: 'paper' as const,
            y: atmStrike,
            text: `ATM ${atmStrike}`,
            showarrow: false,
            font: { color: themeColors.atmLine, size: 11, family: PLOT_MONO },
            xanchor: 'left' as const,
            yanchor: 'bottom' as const,
          },
        ]
      : []

    // Price action first, padded; then widened so at least a few strikes
    // either side of ATM are always on screen even on a very quiet day.
    const yRange = ((): [number, number] | undefined => {
      if (!candles.length) return undefined
      const hi = Math.max(...highs)
      const lo = Math.min(...lows)
      // A malformed candle would make these NaN, and a NaN range renders an
      // empty plot. Falling back to autoscale shows a squeezed chart, which
      // is still a chart.
      if (!Number.isFinite(hi) || !Number.isFinite(lo)) return undefined
      const pad = Math.max((hi - lo) * 0.15, 1)
      let top = hi + pad
      let bottom = lo - pad
      if (atmStrike) {
        const step = strikes.length > 1 ? Math.abs(strikes[1] - strikes[0]) : 0
        const band = step * MIN_STRIKES_IN_VIEW
        top = Math.max(top, atmStrike + band)
        bottom = Math.min(bottom, atmStrike - band)
      }
      return [bottom, top]
    })()

    // A phone shows the pane its tab names across the full width; the other two
    // panes' axes and traces are hidden, so the strike axis stays shared.
    const pane = (key: string, domain: number[]) =>
      wide ? { domain } : { domain: [0, 1], visible: phonePane === key }
    const paneOf = ['futures', 'oi', 'oi', 'change', 'change']
    for (const [i, trace] of data.entries()) {
      if (!wide && paneOf[i] !== phonePane) (trace as { visible?: boolean }).visible = false
    }

    // The title is drawn in the panel header above the figure; the shared
    // price scale runs down the figure's right edge.
    const layout: Partial<PlotlyTypes.Layout> = {
      ...plotFrame(themeColors.look),
      barmode: 'overlay' as const,
      bargap: 0.1,
      showlegend: false,
      dragmode: 'select' as const,
      margin: { l: 16, r: 60, t: 32, b: 56 },
      // Column 1: Futures candles
      xaxis: {
        ...plotAxis(themeColors.look, 'Time'),
        ...pane('futures', [0, 0.48]),
        type: 'category' as const,
        tickmode: 'array' as const,
        tickvals: candleTickVals,
        tickangle: -45,
        rangeslider: { visible: false },
      },
      // Column 2: Current OI
      xaxis2: {
        ...plotAxis(themeColors.look, 'CE <-> PE OI'),
        ...(indianFigures ? lakhCroreTicks([...ceOI, ...peOI]) : {}),
        ...pane('oi', [0.5, 0.74]),
        anchor: 'y' as const,
        zeroline: true,
      },
      // Column 3: OI Change
      xaxis3: {
        // Named for what it measures: the build across the window the trader
        // dragged out, or of the session the figures belong to.
        ...plotAxis(
          themeColors.look,
          `CE <-> PE Change (${windowRange ? 'Window' : changeLabel(profileData.change_session)})`
        ),
        ...(indianFigures ? lakhCroreTicks([...ceOIChange, ...peOIChange]) : {}),
        ...pane('change', [0.76, 1]),
        anchor: 'y' as const,
        zeroline: true,
      },
      // Shared Y-axis (price/strike)
      yaxis: {
        // Framed on the price action, not on the whole strike ladder: the panes
        // share this axis, and the ladder is far taller than the day's range.
        // Widened to keep a band of strikes either side of ATM in view.
        range: yRange,
        ...plotAxis(themeColors.look, 'Price / Strike'),
        ...(indianFigures ? { tickformat: ',' } : {}),
        side: 'right' as const,
        anchor: 'free' as const,
        position: 1,
        showgrid: true,
      },
      shapes,
      annotations,
    }

    return { data, layout }
  }, [profileData, live, themeColors, wide, phonePane, indianFigures, windowRange])

  // Named by the answer: it leaves out an expiry that is no longer listed, and it stays on
  // screen while another selection loads.
  const shownExpiries = (
    profileData?.expiry_dates ?? selectedExpiries.map(convertExpiryForAPI)
  ).join(' + ')

  return (
    <div data-page-flush className="flex min-h-[calc(100dvh-var(--frame-h))] flex-col">
      <h1 className="sr-only">OI Profile</h1>
      <ToolBand>
        {/* Exchange */}
        <Select value={selectedExchange} onValueChange={setSelectedExchange}>
          <SelectTrigger className={`w-full font-mono md:w-24 ${TRIGGER}`}>
            <SelectValue placeholder="Exchange" />
          </SelectTrigger>
          <SelectContent>
            {toolsFnoExchanges.map((ex) => (
              <SelectItem key={ex.value} value={ex.value} className="font-mono">
                {ex.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        {/* Underlying */}
        <Popover open={underlyingOpen} onOpenChange={setUnderlyingOpen}>
          <PopoverTrigger asChild>
            <Button
              variant="outline"
              role="combobox"
              aria-expanded={underlyingOpen}
              className={`w-full justify-between border-edge bg-raised px-2.5 font-mono font-normal max-md:px-2 md:w-40 ${CONTROL}`}
            >
              <span className="min-w-0 text-left leading-4 whitespace-normal [overflow-wrap:anywhere]">
                {selectedUnderlying || 'Underlying'}
              </span>
              <ChevronsUpDown className="size-4 shrink-0 text-text-3" />
            </Button>
          </PopoverTrigger>
          <PopoverContent className="w-60 p-0" align="start">
            <Command>
              <CommandInput placeholder="Search underlying..." />
              <CommandList>
                <CommandEmpty>No underlying found</CommandEmpty>
                <CommandGroup>
                  {underlyings.map((u) => (
                    <CommandItem
                      key={u}
                      value={u}
                      className="font-mono"
                      onSelect={() => {
                        setSelectedUnderlying(u)
                        setUnderlyingOpen(false)
                      }}
                    >
                      <Check
                        className={`size-4 ${selectedUnderlying === u ? 'opacity-100' : 'opacity-0'}`}
                      />
                      {u}
                    </CommandItem>
                  ))}
                </CommandGroup>
              </CommandList>
            </Command>
          </PopoverContent>
        </Popover>

        {/* Expiry - tick up to MAX_EXPIRIES to sum their OI per strike */}
        <Popover open={expiryOpen} onOpenChange={setExpiryOpen}>
          <PopoverTrigger asChild>
            <Button
              variant="outline"
              role="combobox"
              aria-expanded={expiryOpen}
              disabled={expiries.length === 0}
              className={`w-full justify-between font-mono md:w-48 ${TRIGGER}`}
            >
              <span className="truncate">
                {selectedExpiries.length === 0
                  ? 'Expiry'
                  : selectedExpiries.length === 1
                    ? selectedExpiries[0]
                    : `${selectedExpiries.length} expiries`}
              </span>
              <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
            </Button>
          </PopoverTrigger>
          <PopoverContent className="w-56 p-0" align="start">
            <Command>
              <CommandInput placeholder="Search expiry..." />
              <CommandList>
                <CommandEmpty>No expiry found</CommandEmpty>
                <CommandGroup>
                  {expiries.map((e) => (
                    <CommandItem
                      key={e}
                      value={e}
                      className="font-mono"
                      onSelect={() => toggleExpiry(e)}
                    >
                      <Check
                        className={`size-4 ${selectedExpiries.includes(e) ? 'opacity-100' : 'opacity-0'}`}
                      />
                      {e}
                    </CommandItem>
                  ))}
                </CommandGroup>
              </CommandList>
            </Command>
          </PopoverContent>
        </Popover>

        {/* Interval */}
        <Select value={selectedInterval} onValueChange={setSelectedInterval}>
          <SelectTrigger className={`w-full font-mono md:w-24 ${TRIGGER}`}>
            <SelectValue placeholder="Interval" />
          </SelectTrigger>
          <SelectContent>
            {intervals.map((i) => (
              <SelectItem key={i} value={i} className="font-mono">
                {i}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        {/* Clear the drag-selected OI change window, if any */}
        {windowRange && (
          <Button variant="outline" onClick={clearWindow} className={CONTROL}>
            Clear window
          </Button>
        )}

        {/* Refresh */}
        <Button
          onClick={() =>
            expiries.length > 0 ? fetchProfileData() : setExpiryTry((tries) => tries + 1)
          }
          disabled={isLoading}
          className={`col-start-3 md:ml-auto ${CONTROL}`}
        >
          {isLoading ? 'Loading...' : 'Refresh'}
        </Button>
      </ToolBand>

      {/* Readouts */}
      {profileData && profileData.status === 'success' && (
        <StatStrip
          sentences
          items={[
            { label: 'Spot', value: profileData.spot_price?.toFixed(1) },
            { label: 'ATM', value: profileData.atm_strike },
            { label: 'Lot Size', value: profileData.lot_size },
            ...(profileData.futures_symbol
              ? [{ label: 'Futures', value: profileData.futures_symbol, wide: true }]
              : []),
            {
              label: selectedExpiries.length > 1 ? 'Expiries' : 'Expiry',
              value: shownExpiries,
              wide: selectedExpiries.length > 1,
            },
            ...(live.liveLegs > 0
              ? [{ label: 'Live OI', value: `${live.liveLegs} contracts` }]
              : []),
            { label: 'Interval', value: profileData.interval },
            { label: 'Candles', value: profileData.candles?.length || 0 },
            windowRange
              ? {
                  label: 'Window',
                  value: `${new Date(windowRange.start * 1000).toLocaleTimeString()} - ${new Date((windowRange.end + 1) * 1000).toLocaleTimeString()}`,
                  wide: true,
                }
              : {
                  label: 'Window',
                  value: 'Drag on the candles to set one',
                  sans: true,
                  wide: true,
                },
          ]}
        />
      )}

      {/* Chart */}
      {profilePlot.data.length > 0 && (
        <>
          <PanelHeader title={`${selectedUnderlying} ${shownExpiries} - Futures with OI Profile`} />
          <PhoneTabs
            label="OI Profile panes"
            tabs={[
              { value: 'futures', label: 'Futures' },
              { value: 'oi', label: 'CE <-> PE OI' },
              { value: 'change', label: 'CE <-> PE Change (D)' },
            ]}
            value={phonePane}
            onChange={setPhonePane}
          />
        </>
      )}
      <div className="relative min-h-[480px] flex-1">
        {isLoading && !profileData ? (
          <ChartMessage loading className="absolute inset-0">
            Loading OI Profile data...
          </ChartMessage>
        ) : profilePlot.data.length > 0 ? (
          <div className={`absolute inset-0 ${PLOT_MODEBAR}`} style={PLOT_MODEBAR_GLYPHS}>
            <Plot
              data={profilePlot.data}
              layout={profilePlot.layout}
              config={plotConfig}
              useResizeHandler
              style={{ width: '100%', height: '100%' }}
              onSelected={handlePlotSelected}
              onDeselect={clearWindow}
            />
          </div>
        ) : (
          <ChartMessage className="absolute inset-0">
            {selectedExpiries.length > 0
              ? 'No data available'
              : 'Select an underlying and expiry to view OI Profile'}
          </ChartMessage>
        )}
      </div>
    </div>
  )
}
