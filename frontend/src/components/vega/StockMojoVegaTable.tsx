/**
 * The minute table of the StockMojo reading, as StockMojo's Chart + Table view
 * shows it: Time, Call Vega, Put Vega and Difference, newest first (the Time
 * heading flips it), each value shaded the way StockMojo shades it.
 */

import { useMemo, useState } from 'react'
import type { VegaAnalysisData } from '@/api/vega-analysis'
import {
  cellTones,
  putCallDifference,
  type Tone,
  tableNumber,
  tableNumberColor,
  tableTime,
} from '@/lib/stockmojoVega'

/** StockMojo's table shades: the column's high and low, and the way a value last moved. */
const TONE_BACKGROUND: Record<Tone, string> = {
  max: 'rgb(22, 163, 74)',
  min: 'rgb(220, 38, 38)',
  up: 'rgb(220, 252, 231)',
  down: 'rgb(254, 226, 226)',
  // StockMojo's light table shows through an unshaded cell; the dark theme would not.
  none: '#ffffff',
}
const HEAD_STYLE = {
  time: 'rgb(254, 252, 232)',
  call: 'rgb(236, 253, 245)',
  put: 'rgb(254, 242, 242)',
  diff: 'rgb(250, 245, 255)',
} as const

export default function StockMojoVegaTable({ data }: { data: VegaAnalysisData }) {
  const [sortNewest, setSortNewest] = useState(true)
  const rows = useMemo(() => {
    const diff = putCallDifference(data.ce_impact, data.pe_impact)
    // Shades follow the session's order, whichever way the table is sorted.
    const tones = {
      call: cellTones(data.ce_impact),
      put: cellTones(data.pe_impact),
      diff: cellTones(diff),
    }
    return data.time.map((t, i) => ({
      time: t,
      call: data.ce_impact[i],
      put: data.pe_impact[i],
      diff: diff[i],
      tones: { call: tones.call[i], put: tones.put[i], diff: tones.diff[i] },
    }))
  }, [data])
  const shown = sortNewest ? [...rows].reverse() : rows

  return (
    <section
      aria-label="StockMojo vega table"
      className="mt-3 w-full overflow-hidden rounded-lg border border-border/60"
    >
      <div className="overflow-y-auto" style={{ maxHeight: 420 }}>
        <table className="w-full border-collapse text-center tabular-nums">
          <thead className="sticky top-0 z-10 text-xs font-semibold text-gray-900">
            <tr>
              <th
                style={{ background: HEAD_STYLE.time }}
                className="px-1 py-1"
                aria-sort={sortNewest ? 'descending' : 'ascending'}
              >
                <button
                  type="button"
                  onClick={() => setSortNewest((s) => !s)}
                  title="Sort by time"
                  className="font-semibold"
                >
                  Time
                  <span className="block text-[10px] font-normal text-gray-600">
                    {sortNewest ? 'newest first' : 'oldest first'}
                  </span>
                </button>
              </th>
              <th style={{ background: HEAD_STYLE.call }} className="px-1 py-1">
                Call Vega
              </th>
              <th style={{ background: HEAD_STYLE.put }} className="px-1 py-1">
                Put Vega
              </th>
              <th style={{ background: HEAD_STYLE.diff }} className="px-1 py-1">
                Difference
              </th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.time} style={{ height: 25 }}>
                <td
                  className="px-1 py-px text-xs font-medium text-gray-900"
                  style={{ background: HEAD_STYLE.time }}
                >
                  {tableTime(r.time)}
                </td>
                <ValueCell value={r.call} tone={r.tones.call} />
                <ValueCell value={r.put} tone={r.tones.put} />
                <ValueCell value={r.diff} tone={r.tones.diff} />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function ValueCell({ value, tone }: { value: number | null; tone: Tone }) {
  return (
    <td
      className="px-1 py-px text-xs font-medium"
      style={{ background: TONE_BACKGROUND[tone], color: tableNumberColor(value, tone) }}
    >
      {tableNumber(value)}
    </td>
  )
}
