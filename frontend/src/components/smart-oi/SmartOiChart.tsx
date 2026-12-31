/**
 * Smart OI's main chart, laid out as StockMojo's: the underlying's candles in
 * the upper half on the left scale, the Smart OI candles below them on the
 * right scale, and each candle's call and put volume along the bottom. Each of
 * the three has a legend toggle; hiding the volume gives the other two its room.
 */

import {
  type Chart,
  type CrosshairMoveEvent,
  createChart,
  type SeriesApi,
  withAlpha,
} from 'openalgo-charts'
import { useEffect, useInsertionEffect, useRef, useState } from 'react'
import { type Candle, indianNumber, SMART_OI_COLORS } from '@/lib/smartOi'
import { tooltipTime } from '@/lib/stockmojoVega'
import { buildChartTheme } from '@/lib/trading/chartTheme'
import { useThemeStore } from '@/stores/themeStore'

const INDIAN = { type: 'custom', formatter: indianNumber } as const
// "25,562.55", as StockMojo prints the underlying.
const PRICE = {
  type: 'custom',
  formatter: (v: number) => v.toLocaleString('en-IN', { maximumFractionDigits: 2 }),
} as const

// StockMojo's scale margins, with the volume shown and without it.
const MARGINS = {
  withVolume: { price: [0.05, 0.48], smart: [0.57, 0.2] },
  withoutVolume: { price: [0.08, 0.42], smart: [0.72, 0.02] },
} as const

type Layer = 'price' | 'smart' | 'volume'

interface Props {
  underlying: string
  /** Names the session drawn; the view is fitted when it changes and kept across a refresh. */
  fitKey: string
  price: Candle[]
  smart: Candle[]
  callVol: number[]
  putVol: number[]
  message: string | null
  /** Pixels; without it the chart fills its container. */
  height?: number
}

interface Built {
  price: SeriesApi
  smart: SeriesApi
  call: SeriesApi
  put: SeriesApi
}

export default function SmartOiChart({
  underlying,
  fitKey,
  price,
  smart,
  callVol,
  putVol,
  message,
  height,
}: Props) {
  const mode = useThemeStore((s) => s.mode)
  const appMode = useThemeStore((s) => s.appMode)
  const hostRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<Chart | null>(null)
  const builtRef = useRef<Built | null>(null)
  const [hidden, setHidden] = useState<Record<Layer, boolean>>({
    price: false,
    smart: false,
    volume: false,
  })
  const [hover, setHover] = useState<{ time: number; x: number } | null>(null)
  const themeRef = useRef({ mode, appMode })
  useInsertionEffect(() => {
    themeRef.current = { mode, appMode }
  })

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const chart = createChart(host, {
      theme: buildChartTheme(themeRef.current.mode, themeRef.current.appMode),
      shortcuts: false,
      branding: false,
      ariaLabel: 'Smart OI chart',
    })
    // The latest price and the latest Smart OI candle are marked on their scales, as on StockMojo.
    const candle = {
      borderVisible: true,
      wickVisible: true,
      lastValueVisible: true,
      priceLineVisible: true,
    }
    const built: Built = {
      price: chart.addSeries('candlestick', {
        priceScaleId: 'left',
        priceFormat: PRICE,
        style: {
          ...candle,
          upColor: SMART_OI_COLORS.up,
          downColor: SMART_OI_COLORS.down,
          borderUpColor: SMART_OI_COLORS.up,
          borderDownColor: SMART_OI_COLORS.down,
          wickUpColor: SMART_OI_COLORS.up,
          wickDownColor: SMART_OI_COLORS.down,
        },
      }),
      smart: chart.addSeries('candlestick', {
        priceScaleId: 'right',
        priceFormat: INDIAN,
        style: {
          ...candle,
          borderVisible: false,
          wickVisible: false,
          upColor: SMART_OI_COLORS.smartUp,
          downColor: SMART_OI_COLORS.smartDown,
          borderUpColor: SMART_OI_COLORS.smartUp,
          borderDownColor: SMART_OI_COLORS.smartDown,
          wickUpColor: SMART_OI_COLORS.smartUp,
          wickDownColor: SMART_OI_COLORS.smartDown,
        },
      }),
      call: chart.addSeries('histogram', {
        priceScaleId: 'overlay:volume',
        priceFormat: INDIAN,
        style: { color: SMART_OI_COLORS.call, lastValueVisible: false, priceLineVisible: false },
      }),
      put: chart.addSeries('histogram', {
        priceScaleId: 'overlay:volume',
        priceFormat: INDIAN,
        style: {
          color: withAlpha(SMART_OI_COLORS.put, 0.8),
          lastValueVisible: false,
          priceLineVisible: false,
        },
      }),
    }
    built.call.priceScale().setOptions({ marginTop: 0.83, marginBottom: 0 })
    chartRef.current = chart
    builtRef.current = built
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
      builtRef.current = null
    }
  }, [])

  useEffect(() => {
    chartRef.current?.setTheme(buildChartTheme(mode, appMode))
  }, [mode, appMode])

  const fittedFor = useRef<string | null>(null)
  useEffect(() => {
    const built = builtRef.current
    if (!built) return
    const margins = hidden.volume ? MARGINS.withoutVolume : MARGINS.withVolume
    built.price.setData(price)
    built.smart.setData(smart)
    built.call.setData(smart.map((c, i) => ({ time: c.time, value: callVol[i] ?? 0 })))
    built.put.setData(smart.map((c, i) => ({ time: c.time, value: putVol[i] ?? 0 })))
    built.price
      .priceScale()
      .setOptions({ marginTop: margins.price[0], marginBottom: margins.price[1] })
    built.smart
      .priceScale()
      .setOptions({ marginTop: margins.smart[0], marginBottom: margins.smart[1] })
    built.price.applyOptions({ visible: !hidden.price })
    built.smart.applyOptions({ visible: !hidden.smart })
    built.call.applyOptions({ visible: !hidden.volume })
    built.put.applyOptions({ visible: !hidden.volume })
    if (smart.length > 0 && fittedFor.current !== fitKey) {
      fittedFor.current = fitKey
      chartRef.current?.fitContent()
    }
  }, [price, smart, callVol, putVol, hidden, fitKey])

  const at = hover ? smart.findIndex((c) => c.time === hover.time) : -1
  const bar = hover ? price.find((c) => c.time === hover.time) : undefined
  const layers: { key: Layer; label: string; color: string }[] = [
    { key: 'price', label: underlying, color: SMART_OI_COLORS.up },
    { key: 'smart', label: 'Smart OI', color: '#2196F3' },
    { key: 'volume', label: 'Volume', color: SMART_OI_COLORS.call },
  ]

  return (
    <div className={height ? 'relative w-full' : 'relative h-full w-full'} style={{ height }}>
      <div ref={hostRef} className="absolute inset-0" />
      <div className="absolute left-0 top-0 z-10 flex flex-wrap rounded-md border border-border bg-background p-px text-xs shadow-sm">
        {layers.map((s) => (
          <button
            key={s.key}
            type="button"
            aria-pressed={!hidden[s.key]}
            onClick={() => setHidden((h) => ({ ...h, [s.key]: !h[s.key] }))}
            className="flex cursor-pointer items-center gap-1 px-1 py-px font-medium"
            style={{
              color: s.color,
              opacity: hidden[s.key] ? 0.7 : 1,
              textDecoration: hidden[s.key] ? 'line-through' : 'none',
            }}
          >
            {s.label}
          </button>
        ))}
      </div>
      {hover && (at >= 0 || bar) && (
        <div
          role="tooltip"
          className="pointer-events-none absolute top-6 z-20 rounded-md border border-border bg-background/80 px-1.5 py-1 text-xs shadow-md"
          style={{ left: Math.max(0, hover.x + 12), lineHeight: 1.4, maxWidth: 250 }}
        >
          <div className="py-0.5 font-medium">{tooltipTime(hover.time)}</div>
          {bar && !hidden.price && (
            <div className="tabular-nums">
              O {bar.open.toFixed(2)} H {bar.high.toFixed(2)} L {bar.low.toFixed(2)} C{' '}
              {bar.close.toFixed(2)}
            </div>
          )}
          {at >= 0 && !hidden.smart && (
            <div className="flex justify-between gap-2">
              <span className="text-muted-foreground">Smart OI:</span>
              <span className="font-semibold">{indianNumber(smart[at].close)}</span>
            </div>
          )}
          {at >= 0 && !hidden.volume && (
            <>
              <div className="flex justify-between gap-2" style={{ color: SMART_OI_COLORS.call }}>
                <span>Call Vol:</span>
                <span className="font-semibold">{indianNumber(callVol[at])}</span>
              </div>
              <div className="flex justify-between gap-2" style={{ color: SMART_OI_COLORS.put }}>
                <span>Put Vol:</span>
                <span className="font-semibold">{indianNumber(putVol[at])}</span>
              </div>
            </>
          )}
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
  )
}
