/**
 * How StockMojo's own Vega Analysis page labels and colours its numbers, so
 * OpenAlgo's StockMojo reading reads exactly like it. Pure functions only;
 * the page and its tests both use them.
 */

const IST_OFFSET_S = 5.5 * 3600
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** One table cell's shade: the column's high or low, or the way it last moved. */
export type Tone = 'max' | 'min' | 'up' | 'down' | 'none'

const round2 = (v: number) => Math.round(v * 100) / 100

/**
 * The shade of each value in a column, the rows taken oldest first.
 *
 * The column's highest value is strong green and its lowest strong red (the
 * high wins when both are the same value). Every other value is light green
 * if it rose from the row before and light red if it fell; an unchanged
 * value keeps the shade it had, and the first row has none.
 */
export function cellTones(values: (number | null)[]): Tone[] {
  const shown = values.filter((v): v is number => v != null).map(round2)
  const high = shown.length ? Math.max(...shown) : null
  const low = shown.length ? Math.min(...shown) : null
  let previous: number | null = null
  let moved: Tone = 'none'
  return values.map((raw) => {
    if (raw == null) return 'none'
    const v = round2(raw)
    if (previous != null && v !== previous) moved = v > previous ? 'up' : 'down'
    previous = v
    if (v === high) return 'max'
    if (v === low) return 'min'
    return moved
  })
}

/** Put minus call at each time, as StockMojo's Put-Call Difference line. */
export function putCallDifference(
  call: (number | null)[],
  put: (number | null)[]
): (number | null)[] {
  return call.map((c, i) => {
    const p = put[i]
    return c == null || p == null ? null : round2(p - c)
  })
}

function istParts(epochSeconds: number) {
  const d = new Date((epochSeconds + IST_OFFSET_S) * 1000)
  return {
    day: d.getUTCDate(),
    month: MONTHS[d.getUTCMonth()],
    year: d.getUTCFullYear(),
    hour: d.getUTCHours(),
    minute: d.getUTCMinutes(),
    second: d.getUTCSeconds(),
  }
}

const pad = (n: number) => String(n).padStart(2, '0')

function clock12(hour: number, minute: number, second?: number): string {
  const h = hour % 12 === 0 ? 12 : hour % 12
  const s = second == null ? '' : `:${pad(second)}`
  return `${h}:${pad(minute)}${s} ${hour < 12 ? 'AM' : 'PM'}`
}

/** "21 Dec, 11:10 AM": a candle's start, as the tooltip shows it. */
export function tooltipTime(epochSeconds: number): string {
  const p = istParts(epochSeconds)
  return `${p.day} ${p.month}, ${clock12(p.hour, p.minute)}`
}

/** "15:44": a candle's start, as the table shows it. */
export function tableTime(epochSeconds: number): string {
  const p = istParts(epochSeconds)
  return `${pad(p.hour)}:${pad(p.minute)}`
}

/**
 * "21 Dec, 3:44:59 PM" from the last minute's stamp "2026-12-21 15:44:00": StockMojo
 * prints the end of that minute, so the seconds are always 59. Null when unreadable.
 */
export function dataTimeLabel(stamp: string | null | undefined): string | null {
  const m = stamp ? /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(stamp) : null
  if (!m) return null
  const month = MONTHS[Number(m[2]) - 1]
  if (!month) return null
  return `${Number(m[3])} ${month}, ${clock12(Number(m[4]), Number(m[5]), 59)}`
}

/** "29 Dec 2026 (8d)" for an expiry "2026-12-29" with 8 days left. */
export function expiryLabel(isoDay: string, daysLeft: number): string {
  const [y, mo, d] = isoDay.split('-').map(Number)
  return `${d} ${MONTHS[mo - 1]} ${y} (${daysLeft}d)`
}

/** "29DEC26", the expiry as the vega endpoint takes it, from "2026-12-29". */
export function apiExpiry(isoDay: string): string {
  const [y, mo, d] = isoDay.split('-').map(Number)
  return `${pad(d)}${MONTHS[mo - 1].toUpperCase()}${String(y).slice(-2)}`
}

/** "2026-12-29" from the broker's "29-DEC-2026"; null when it is not that shape. */
export function isoFromBrokerExpiry(expiry: string): string | null {
  const m = /^(\d{1,2})-([A-Za-z]{3})-(\d{4})$/.exec(expiry.trim())
  if (!m) return null
  const month = MONTHS.findIndex((x) => x.toUpperCase() === m[2].toUpperCase())
  return month < 0 ? null : `${m[3]}-${pad(month + 1)}-${pad(Number(m[1]))}`
}

/** A tooltip or legend number: up to two decimals, no trailing zeros, grouped (25,569.8). */
export function looseNumber(v: number | null | undefined): string {
  if (v == null) return '--'
  return v.toLocaleString('en-US', { maximumFractionDigits: 2 })
}

const TABLE_NUMBER = new Intl.NumberFormat('en-IN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

/**
 * A table number as StockMojo prints it: two decimals, Indian grouping, and the
 * minus kept on a value that rounds to zero ("-0.00").
 */
export function tableNumber(v: number | null | undefined): string {
  return v == null ? '--' : TABLE_NUMBER.format(v)
}

/** A table number's text colour: white on the day's high or low, else by its sign. */
export function tableNumberColor(v: number | null | undefined, tone: Tone): string {
  if (tone === 'max' || tone === 'min') return '#ffffff'
  if (v == null) return 'rgb(107, 114, 128)'
  if (v > 0) return 'rgb(21, 128, 61)'
  if (v < 0) return 'rgb(185, 28, 28)'
  return 'rgb(55, 65, 81)'
}
