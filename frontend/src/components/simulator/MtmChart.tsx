import { type Chart, createChart, type SeriesApi } from 'openalgo-charts'
import { useEffect, useRef } from 'react'
import { buildChartTheme } from '@/lib/trading/chartTheme'
import { useThemeStore } from '@/stores/themeStore'

interface Point {
  time: number
  pnl: number
  spot: number
}

/**
 * A value by minute (right scale) against spot (left scale, dashed). P&L is
 * drawn green above zero and red below; any other value is a plain line.
 */
export function MtmChart({
  points,
  height = 320,
  label = 'P&L',
}: {
  points: Point[]
  height?: number
  label?: string
}) {
  const hostRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<Chart | null>(null)
  const seriesRef = useRef<{ pnl: SeriesApi; spot: SeriesApi } | null>(null)
  const { mode, appMode } = useThemeStore()

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const theme = buildChartTheme(mode, appMode)
    const chart = createChart(host, {
      theme,
      shortcuts: false,
      ariaLabel: `${label} by minute`,
    })
    const pnl =
      label === 'P&L'
        ? chart.addSeries('baseline', {
            priceScaleId: 'right',
            style: {
              baseValue: 0,
              topColor: theme.upColor,
              bottomColor: theme.downColor,
              lineWidth: 2,
              title: label,
              priceLineVisible: false,
            },
          })
        : chart.addSeries('line', {
            priceScaleId: 'right',
            style: { color: theme.upColor, lineWidth: 2, title: label, priceLineVisible: false },
          })
    const spot = chart.addSeries('line', {
      priceScaleId: 'left',
      style: {
        color: theme.axisText,
        lineWidth: 1,
        lineStyle: 'dashed',
        title: 'Spot',
        priceLineVisible: false,
      },
    })
    chartRef.current = chart
    seriesRef.current = { pnl, spot }
    return () => {
      chart.destroy()
      host.innerHTML = ''
      chartRef.current = null
      seriesRef.current = null
    }
  }, [mode, appMode, label])

  // biome-ignore lint/correctness/useExhaustiveDependencies: the chart is rebuilt on a theme change, so its data is set again
  useEffect(() => {
    const s = seriesRef.current
    if (!s) return
    s.pnl.setData(points.map((p) => ({ time: p.time, value: Math.round(p.pnl * 100) / 100 })))
    s.spot.setData(points.map((p) => ({ time: p.time, value: p.spot })))
    chartRef.current?.fitContent()
  }, [points, mode, appMode])

  return <div ref={hostRef} style={{ height }} className="w-full" />
}
