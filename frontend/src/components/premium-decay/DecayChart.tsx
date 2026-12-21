/**
 * One of Premium Decay's two charts: lines on a shared time axis, the future on
 * the left scale and the premiums on the right, with StockMojo's legend
 * toggles and tooltip. The set of lines (their keys) is fixed for a chart's
 * life; their values and whether they show change in place.
 */

import {
  type Chart,
  type CrosshairMoveEvent,
  createChart,
  type PriceFormat,
  type SeriesApi,
  withAlpha,
} from 'openalgo-charts'
import { type ReactNode, useEffect, useInsertionEffect, useRef, useState } from 'react'
import { decayNumber } from '@/lib/premiumDecay'
import { tooltipTime } from '@/lib/stockmojoVega'
import { buildChartTheme } from '@/lib/trading/chartTheme'
import { useThemeStore } from '@/stores/themeStore'

const PRICE_FORMAT = { type: 'price', precision: 2, minMove: 0.01 } as const

export interface DecayLineSpec {
  key: string
  label: string
  color: string
  values: (number | null)[]
  scale: 'left' | 'right'
  /** Shaded from zero to the line, as StockMojo shades the change lines. */
  area?: boolean
  dashed?: boolean
  width?: number
  /** Shown at all (a running average is shown only when asked for). */
  visible?: boolean
  /** Has its own legend toggle; a running average follows its line's. */
  toggle?: string
  /** How the scale and the tooltip print its values; two decimals when not given. */
  format?: (value: number) => string
}

interface Props {
  ariaLabel: string
  /**
   * Names the session drawn. The view is fitted when it changes, and kept when
   * a refresh adds minutes or the baseline changes, so a zoom survives them.
   */
  fitKey: string
  time: number[]
  lines: DecayLineSpec[]
  message: string | null
  /** Pixels; without it the chart fills its container. */
  height?: number
  /** Drawn at the end of the legend row, such as a view switch that belongs to this chart. */
  legendExtra?: ReactNode
}

function formatOf(spec: DecayLineSpec): PriceFormat {
  return spec.format ? { type: 'custom', formatter: spec.format } : PRICE_FORMAT
}

interface Built {
  line: SeriesApi
  fill: SeriesApi | null
}

export default function DecayChart({
  ariaLabel,
  fitKey,
  time,
  lines,
  message,
  height,
  legendExtra,
}: Props) {
  const mode = useThemeStore((s) => s.mode)
  const appMode = useThemeStore((s) => s.appMode)
  const hostRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<Chart | null>(null)
  const builtRef = useRef<Map<string, Built>>(new Map())
  const [hidden, setHidden] = useState<Record<string, boolean>>({})
  const [hover, setHover] = useState<{ time: number; x: number } | null>(null)
  // What the chart is built with when it is created; kept current outside render.
  const startRef = useRef({ lines, mode, appMode })
  useInsertionEffect(() => {
    startRef.current = { lines, mode, appMode }
  })

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const start = startRef.current
    const chart = createChart(host, {
      theme: buildChartTheme(start.mode, start.appMode),
      shortcuts: false,
      branding: false,
      ariaLabel,
    })
    const built = new Map<string, Built>()
    for (const spec of start.lines) {
      const fill = spec.area
        ? chart.addSeries('baseline', {
            priceScaleId: spec.scale,
            priceFormat: formatOf(spec),
            style: {
              lineWidth: 0,
              lastValueVisible: false,
              priceLineVisible: false,
              baseValue: 0,
              topColor: 'rgba(0,0,0,0)',
              bottomColor: 'rgba(0,0,0,0)',
              areaTopColor: withAlpha(spec.color, 0.22),
              areaBottomColor: withAlpha(spec.color, 0.08),
            },
          })
        : null
      const line = chart.addSeries('line', {
        priceScaleId: spec.scale,
        priceFormat: formatOf(spec),
        style: {
          color: spec.color,
          lineWidth: spec.width ?? 2,
          title: spec.label,
          lastValueVisible: !spec.toggle,
          priceLineVisible: false,
          ...(spec.dashed ? { lineStyle: 'dashed' as const } : {}),
        },
      })
      built.set(spec.key, { line, fill })
    }
    for (const side of ['left', 'right'] as const) {
      const first = start.lines.find((s) => s.scale === side)
      if (first)
        built.get(first.key)?.line.priceScale().setOptions({ marginTop: 0.08, marginBottom: 0.08 })
    }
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
      builtRef.current = new Map()
    }
  }, [ariaLabel])

  useEffect(() => {
    chartRef.current?.setTheme(buildChartTheme(mode, appMode))
  }, [mode, appMode])

  const fittedFor = useRef<string | null>(null)
  useEffect(() => {
    for (const spec of lines) {
      const built = builtRef.current.get(spec.key)
      if (!built) continue
      const pts = time.flatMap((t, i) =>
        spec.values[i] == null ? [] : [{ time: t, value: spec.values[i] as number }]
      )
      const shown = spec.visible !== false && !hidden[spec.toggle ?? spec.key]
      built.line.setData(pts)
      built.line.applyOptions({ visible: shown })
      built.fill?.setData(pts)
      built.fill?.applyOptions({ visible: shown })
    }
    if (time.length > 0 && fittedFor.current !== fitKey) {
      fittedFor.current = fitKey
      chartRef.current?.fitContent()
    }
  }, [lines, time, hidden, fitKey])

  const at = hover ? time.indexOf(hover.time) : -1
  const tip = at >= 0 ? lines.filter((s) => s.visible !== false && !hidden[s.toggle ?? s.key]) : []

  return (
    <div className={height ? 'relative w-full' : 'relative h-full w-full'} style={{ height }}>
      <div ref={hostRef} className="absolute inset-0" />
      <div className="absolute left-0 top-0 z-10 flex flex-wrap items-center rounded-md border border-border bg-background p-px text-xs shadow-sm">
        {lines
          .filter((s) => !s.toggle)
          .map((s) => (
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
              <span
                aria-hidden="true"
                className="inline-block h-[7px] w-[7px] rounded-[2px]"
                style={{ background: s.color }}
              />
              {s.label}
            </button>
          ))}
        {legendExtra}
      </div>
      {hover && tip.length > 0 && (
        <div
          role="tooltip"
          className="pointer-events-none absolute top-6 z-20 rounded-md border border-border bg-background/80 px-1.5 py-1 text-xs shadow-md"
          style={{ left: Math.max(0, hover.x + 12), lineHeight: 1.4, maxWidth: 250 }}
        >
          <div className="py-0.5 font-medium">{tooltipTime(hover.time)}</div>
          {tip.map((s) => (
            <div key={s.key} className="mb-0.5 flex items-center justify-between gap-2">
              <span className="flex items-center gap-1 font-medium text-muted-foreground">
                <span
                  aria-hidden="true"
                  className="inline-block h-[7px] w-[7px] rounded-[2px]"
                  style={{ background: s.color }}
                />
                {s.label}:
              </span>
              <span className="font-semibold">
                {s.format && s.values[at] != null
                  ? s.format(s.values[at] as number)
                  : decayNumber(s.values[at])}
              </span>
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
  )
}
