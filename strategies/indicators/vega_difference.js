/**
 * Vega Difference on candles.
 *
 * The Difference column of the /vegaanalysis table (put vega minus call vega,
 * both as the change since the open), written at each candle of the chart and
 * shaded the way the table shades it. Positive numbers go above the candle and
 * negative ones below it, unless the Place setting says otherwise.
 *
 * - The numbers come from OpenAlgo's own endpoint (/vegaanalysis/api/data) for
 *   the chart's underlying: a NIFTY chart, its future or one of its options all
 *   read NIFTY, and a stock chart reads that stock.
 * - The day is read once at one minute. A longer candle shows the value of its
 *   last minute, which is what the table shows on that timeframe.
 * - Finished days come from the ones OpenAlgo keeps (/vegaanalysis/api/history), the
 *   same lines Vega Analysis draws. The endpoint is asked for today and for a day that
 *   is not kept, one at a time, newest first. Only the days on screen are read.
 * - The chance that the day's high and low hold (a setting) is worked out here from
 *   the day's own numbers. It is measured for NIFTY on 5-minute candles only.
 */

const IST = 19800
const NONE = 0
const UP = 1
const DOWN = 2
const MIN = 3
const MAX = 4

const round2 = (v) => Math.round(v * 100) / 100

/**
 * The table's shade of each value, oldest first: the day's highest strong green,
 * its lowest strong red, the rest light green after a rise and light red after a
 * fall. An unchanged value keeps the shade before it and the first has none.
 */
export function tonesOf(values) {
  let high = -Infinity
  let low = Infinity
  for (const v of values) {
    if (v == null) continue
    if (v > high) high = v
    if (v < low) low = v
  }
  let previous = null
  let moved = NONE
  return values.map((v) => {
    if (v == null) return NONE
    if (previous != null && v !== previous) moved = v > previous ? UP : DOWN
    previous = v
    return v === high ? MAX : v === low ? MIN : moved
  })
}

/**
 * The strong shades as they stood when each value was the newest: MAX where it was
 * the day's highest so far, MIN where it was the lowest, else NONE. The strong
 * shade moves on with every new high or low, so a finished day keeps only two.
 */
export function strongWhenNewest(values) {
  let high = -Infinity
  let low = Infinity
  return values.map((v) => {
    if (v == null) return NONE
    if (v > high) high = v
    if (v < low) low = v
    return v === high ? MAX : v === low ? MIN : NONE
  })
}

/**
 * Where a day's highest and lowest value stand: {high, low} as indexes, the later
 * one of equals, or null while every value so far is the same.
 */
export function darkest(values) {
  let high = -1
  let low = -1
  values.forEach((v, k) => {
    if (v == null) return
    if (high < 0 || v >= values[high]) high = k
    if (low < 0 || v <= values[low]) low = k
  })
  return high < 0 || values[high] === values[low] ? null : { high, low }
}

/**
 * The strong candles among those whose volume beat the candle before. busier says
 * which did. high and low are the last candle that made a new day's high or low on
 * more volume, or -1; marks holds MAX or MIN for every one that did when it was the
 * newest. A new high on less volume moves nothing. The opening candle is high and
 * low at once: it counts as the low when the numbers rise from it, else as the high.
 */
export function darkOnVolume(values, busier) {
  const marks = values.map(() => NONE)
  let [top, bottom, high, low, opening] = [-Infinity, Infinity, -1, -1, -1]
  values.forEach((v, k) => {
    if (v == null) return
    if (top === -Infinity || (v === top && v === bottom)) {
      top = bottom = v
      if (busier[k]) opening = k
      return
    }
    if (top === bottom && opening >= 0) {
      if (v > top) low = opening
      else high = opening
      marks[opening] = v > top ? MIN : MAX
    }
    if (v >= top) {
      top = v
      if (busier[k]) marks[(high = k)] = MAX
    } else if (v <= bottom) {
      bottom = v
      if (busier[k]) marks[(low = k)] = MIN
    }
  })
  return { high, low, marks }
}

/**
 * Each candle's volume from minutes ({time, volume}) of the index's future, or null
 * where none has been read. A day read so far ends where the reading does.
 */
export function volumeInside(starts, end, minutes) {
  const at = lastInside(starts, end, minutes.time)
  let m = 0
  return at.map((until, k) => {
    if (until < 0) return null
    while (minutes.time[m] < starts[k]) m++
    let sum = 0
    for (; m <= until; m++) sum += minutes.volume[m]
    return sum
  })
}

/** The light shades alone: UP after a rise, DOWN after a fall, kept while unchanged. */
function movesOf(values) {
  let previous = null
  let moved = NONE
  return values.map((v) => {
    if (v == null) return NONE
    if (previous != null && v !== previous) moved = v > previous ? UP : DOWN
    previous = v
    return moved
  })
}

/** For each candle start, the index of the last one-minute value inside it, or -1. */
export function lastInside(starts, end, minutes) {
  const out = new Array(starts.length).fill(-1)
  let m = 0
  for (let i = 0; i < starts.length; i++) {
    const until = i + 1 < starts.length ? starts[i + 1] : end
    while (m < minutes.length && minutes[m] < starts[i]) m++
    while (m < minutes.length && minutes[m] < until) out[i] = m++
  }
  return out
}

/**
 * The table's own rows on a timeframe: {row start: [value, shade, strong shade when newest]}. Options trade
 * on after the index's last candle, so the day's high or low can be a row no
 * candle on the chart shows.
 */
export function tableRows(day, step) {
  const first = day.time[0]
  const rows = new Map()
  day.time.forEach((t, k) => rows.set(first + Math.floor((t - first) / step) * step, day.diff[k]))
  const shades = tonesOf([...rows.values()])
  const once = strongWhenNewest([...rows.values()])
  return new Map([...rows].map(([t, v], k) => [t, [v, shades[k], once[k]]]))
}

// How much NIFTY's 5-minute Difference moves from each candle to the next, squared,
// against the day's average: 09:15 to 09:20 first, 15:10 to 15:15 last. Measured on
// 1,367 days, May 2021 to December 2026, as are PULL and DRIFT.
const SHAPE = [
  2.65, 2.19, 2.32, 1.83, 1.68, 1.65, 1.49, 1.26, 1.39, 1.24, 1.03, 1.24, 1.13, 1.06, 0.92, 0.96, 0.93, 0.83,
  0.76, 0.77, 0.82, 0.79, 0.74, 0.78, 0.78, 0.74, 0.7, 0.7, 0.73, 0.67, 0.65, 0.7, 0.7, 0.62, 0.69, 0.75,
  0.75, 0.64, 0.99, 0.74, 0.69, 0.79, 0.68, 0.72, 0.87, 0.78, 0.78, 0.75, 0.75, 0.81, 0.9, 0.84, 0.83, 0.84,
  0.79, 0.84, 1.1, 0.9, 0.99, 1.0, 1.07, 0.98, 1.15, 0.95, 0.98, 1.05, 0.92, 0.77, 2.34, 1.14, 0.95,
]
const PULL = 0.002967
const DRIFT = 1.0862
const DAY_BEFORE = 0.5 // candles of today that the day before is worth

/** The normal curve's area below x (Abramowitz and Stegun 7.1.26, within 1e-7). */
function below(x) {
  const z = Math.abs(x) / Math.SQRT2
  const t = 1 / (1 + 0.3275911 * z)
  const tail = (((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-z * z)) / 2
  return x >= 0 ? 1 - tail : tail
}

/** The average squared move from candle to candle up to 15:15, or null for a day without all of them. */
export function dayMovement(values) {
  if (values.length <= SHAPE.length) return null
  let sum = 0
  for (let k = 0; k < SHAPE.length; k++) sum += (values[k + 1] - values[k]) ** 2
  return sum / SHAPE.length
}

/**
 * After each closed 5-minute candle from 09:15, the chance that the day's highest
 * and lowest Difference so far still stand at 15:15: [highest, lowest], or null
 * where it cannot be said. before is dayMovement of the day before, or null.
 *
 * The reflection principle: a random walk that is q below its high, in units of the
 * movement still to come, does not pass it with chance 2N(q) - 1. Here with a weak
 * pull to the day's average, and with the high a little further away because it is
 * looked at once a candle: 1/sqrt(2) of a candle's movement at the high itself,
 * 0.5826 far from it.
 */
export function chanceToHold(values, before) {
  const weight = before > 0 ? DAY_BEFORE : 0
  const total = SHAPE.reduce((a, b) => a + b, 0)
  let [high, low, sum, moved, share] = [-Infinity, Infinity, 0, 0, 0]
  return values.map((v, t) => {
    if (t > 0 && t <= SHAPE.length) {
      moved += (v - values[t - 1]) ** 2
      share += SHAPE[t - 1]
    }
    high = Math.max(high, v)
    low = Math.min(low, v)
    sum += v
    const left = SHAPE.length - t
    if (left < 2 || t < (weight ? 1 : 2)) return null
    const unit = (moved + (weight ? weight * before : 0)) / (share + weight)
    if (!(unit > 0)) return null
    const sd = Math.sqrt((unit * (total - share) * (1 - Math.exp(-2 * PULL * left))) / (2 * PULL * left))
    const candle = Math.sqrt(unit * SHAPE[t])
    const holds = (gap, toAverage) => {
      const q = (gap + candle * (0.5826 + (Math.SQRT1_2 - 0.5826) * Math.exp((-2.62 * gap) / candle))) / sd
      const m = (DRIFT * toAverage * (1 - Math.exp(-PULL * left))) / sd
      return Math.min(1, Math.max(0, below(q - m) - Math.exp(Math.min(40, 2 * m * q)) * below(-q - m)))
    }
    const mean = sum / (t + 1)
    return [holds(high - v, mean - v), holds(v - low, v - mean)]
  })
}

/** The day's closed 5-minute values from 09:15, up to the first one missing. */
export function closedFives(day) {
  const first = day.time[0]
  if ((first + IST) % 86400 !== 33300) return []
  const rows = tableRows(day, 300)
  const end = day.time[day.time.length - 1]
  const out = []
  for (let t = first; t + 240 <= end && rows.get(t)?.[0] != null; t += 300) out.push(rows.get(t)[0])
  return out
}

/** The underlying of a chart symbol: NIFTY29DEC26FUT and NIFTY29DEC2625600CE give NIFTY. */
export function rootOf(symbol) {
  const sym = String(symbol || '').trim().toUpperCase().split(':').pop()
  const m = /^(.+?)\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}(?:FUT|\d+(?:\.\d+)?(?:CE|PE))$/.exec(sym)
  return m ? m[1] : sym
}

const BSE_INDICES = new Set(['SENSEX', 'BANKEX', 'SENSEX50'])

/** Where the underlying's options trade, or null when the page has none for it. */
export function optionsExchange(root, exchange) {
  const ex = String(exchange || '').toUpperCase()
  if (ex === 'MCX') return 'MCX'
  if (ex && !['NSE', 'BSE', 'NFO', 'BFO', 'NSE_INDEX', 'BSE_INDEX'].includes(ex)) return null
  return BSE_INDICES.has(root) ? 'BFO' : 'NFO'
}

const istDate = (t) => new Date((t + IST) * 1000)
const isoDay = (t) => istDate(t).toISOString().slice(0, 10)

/**
 * One day's minutes. Each side keeps its last reading: on an expiry day the options end
 * before the session does, and a long last candle would otherwise be empty.
 */
export function dayLines(time, calls, puts) {
  const carried = (values) => {
    let last = null
    return values.map((v) => (last = v ?? last))
  }
  const call = carried(calls)
  const put = carried(puts)
  return { time, call, put, diff: call.map((v, i) => (v == null || put[i] == null ? null : round2(put[i] - v))) }
}

const LIVE_REFRESH_S = 30
const RETRY_S = 60

/** Whether a day read before is to be read again: a failure, a running day, or one read before its close. */
export function refreshDue(have, open, now) {
  const age = now - have.at
  if (have.error) return !have.final && age >= RETRY_S
  return open ? age >= LIVE_REFRESH_S : have.live === true && age >= RETRY_S
}

/** Whether the options of an exchange trade now, a few minutes past the close included. */
export function marketOpen(nowSec, exchange) {
  const d = istDate(nowSec)
  const day = d.getUTCDay()
  const hm = d.getUTCHours() * 100 + d.getUTCMinutes()
  if (day === 0 || day === 6) return false
  return exchange === 'MCX' ? hm >= 900 && hm <= 2358 : hm >= 915 && hm <= 1548
}

/**
 * Which labels fit side by side: the newest, the day's high and low first, then
 * the outlined ones, then an even count of the rest, so panning never reshuffles them.
 */
export function pickLabels(items, slot, spacing) {
  const step = Math.max(1, Math.ceil(slot / spacing))
  const kept = []
  const take = (it) => {
    if (kept.every((k) => Math.abs(k.x - it.x) >= slot)) kept.push(it)
  }
  for (const it of items) if (it.newest) take(it)
  for (const it of items) if (it.tone === MAX || it.tone === MIN) take(it)
  for (const it of items) if (it.once) take(it)
  for (const it of items) if (it.order % step === 0) take(it)
  return kept
}

/** Whether a number goes under its candle. Zero goes with the positive ones. */
export function goesBelow(place, value) {
  if (place === 'sign') return value < 0
  if (place === 'reverse') return value >= 0
  return place === 'below'
}

/**
 * Where a box's name starts: at the box's own start, since a profile's bars and names
 * use the right of the chart; at the chart's edge once that candle is scrolled off it.
 */
export function zoneNameX(left, width, plotWidth) {
  return Math.max(6, Math.min(left + 6, plotWidth - 6 - width))
}

function isDark(color) {
  const hex = /^#([0-9a-f]{6})/i.exec(String(color || ''))
  const rgb = hex
    ? [0, 2, 4].map((k) => parseInt(hex[1].slice(k, k + 2), 16))
    : (/(\d+)[,\s]+(\d+)[,\s]+(\d+)/.exec(String(color || '')) || []).slice(1).map(Number)
  return rgb.length < 3 || rgb[0] * 0.299 + rgb[1] * 0.587 + rgb[2] * 0.114 < 140
}

const GREEN = { strong: 'rgb(22, 163, 74)', light: 'rgb(220, 252, 231)', ink: 'rgb(21, 128, 61)', night: '#4ade80' }
const RED = { strong: 'rgb(220, 38, 38)', light: 'rgb(254, 226, 226)', ink: 'rgb(185, 28, 28)', night: '#f87171' }

/** The fill and text colours of one label. */
export function paintOf(value, tone, scheme, shaped, dark) {
  const sign = value > 0 ? GREEN : value < 0 ? RED : null
  const ink = (side) => (side ? (shaped || !dark ? side.ink : side.night) : shaped || !dark ? 'rgb(55, 65, 81)' : '#cbd5e1')
  if (scheme === 'lead') {
    return shaped ? { fill: sign ? sign.strong : 'rgb(107, 114, 128)', text: '#ffffff' } : { fill: null, text: ink(sign) }
  }
  if (!shaped) return { fill: null, text: ink(sign), bold: tone === MAX || tone === MIN }
  if (tone === MAX) return { fill: GREEN.strong, text: '#ffffff' }
  if (tone === MIN) return { fill: RED.strong, text: '#ffffff' }
  return { fill: tone === UP ? GREEN.light : tone === DOWN ? RED.light : '#ffffff', text: ink(sign) }
}

export default function ({ registerIndicator, zonedDayIndex, DEFAULT_TIMEZONE, onServerEvent }) {
  const HOVER = 'vega-difference:'
  const DAYS_ON_SCREEN = 10
  const DAYS_KEPT = 60
  const GAP = 5

  const numbers = [0, 1, 2].map(
    (d) => new Intl.NumberFormat('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d })
  )
  const clock = (t) => istDate(t).toISOString().slice(11, 16)

  let csrf = null
  async function csrfToken() {
    if (!csrf) csrf = (await (await fetch('/auth/csrf-token', { credentials: 'same-origin' })).json()).csrf_token
    return csrf
  }

  function config(settings, ctx) {
    const chart = ctx.dataContext?.()
    const root = rootOf(ctx.symbol?.() || chart?.symbol)
    return {
      root,
      exchange: root ? optionsExchange(root, chart?.exchange) : null,
      strike: settings.strike === 'fixed' ? 'fixed' : 'auto',
    }
  }

  function sessionsOf(bars) {
    const out = []
    let cur = null
    for (let i = 0; i < bars.length; i++) {
      const day = zonedDayIndex(bars[i].time, DEFAULT_TIMEZONE)
      if (!cur || cur.day !== day) {
        cur = { day, first: i, last: i, date: isoDay(bars[i].time) }
        out.push(cur)
      } else cur.last = i
    }
    return out
  }

  /** Seconds from one candle to the next; a day or longer has no candle to label. */
  function candleSeconds(bars) {
    let least = Infinity
    for (let i = Math.max(1, bars.length - 400); i < bars.length; i++) {
      const gap = bars[i].time - bars[i - 1].time
      if (gap > 0 && gap < least) least = gap
    }
    return least
  }

  const select = (key, label, def, options, tooltip) => ({
    key, type: 'select', label, default: def, tooltip, options: options.map(([value, text]) => ({ value, label: text })),
  })

  registerIndicator({
    id: 'custom-vega-difference',
    name: 'Vega Difference',
    category: 'Options',
    placement: 'onchart',
    // The labels follow the chart's own timeframe.
    noTimeframe: true,
    inputs: [
      select('shape', 'Shape', 'box', [['box', 'Box'], ['circle', 'Circle'], ['none', 'Number only']]),
      select('scheme', 'Colours', 'table', [['table', 'Same as the Vega table'], ['lead', 'Green above zero, red below']],
        "Same as the Vega table: the day's highest is solid green and its lowest solid red; the rest are light green after a rise and light red after a fall. The number is green above zero (put vega ahead) and red below (call vega ahead)."),
      { key: 'once', type: 'boolean', label: 'Mark candles that were solid when they closed', default: false,
        tooltip: "The solid green and red move on with each new high or low, so a finished day shows only its last two. On: a green or red outline stays on every candle that was the day's highest or lowest when it closed. Used with the Vega table's colours." },
      { key: 'zones', type: 'boolean', label: 'Box the dark green and dark red candle', default: false,
        tooltip: "A box from the high to the low of the candle with the day's highest Vega Difference (green) and of the one with its lowest (red), carried to the right on the chart's own timeframe. While the day runs, a box moves to the new candle when a new highest or lowest comes. An earlier day's boxes end with that day." },
      { key: 'volume', type: 'boolean', label: 'Dark candles only on higher volume', default: false,
        tooltip: "On: a candle is dark green or dark red, outlined or boxed only when its volume is higher than the candle's before it. A new highest or lowest on less volume stays light, and the mark stays on the last one that had the volume. It reads this chart's own volume. An index has none, so an index chart reads the volume of its nearest future." },
      { key: 'chance', type: 'boolean', label: "Show the chance that the day's high and low hold", default: false,
        tooltip: "NIFTY on 5-minute candles, Auto strike. The chance that the highest and lowest Vega Difference so far will still stand at 15:15, after each closed candle. Point at a number to see what it was then. It gives the odds only: in tests on past days, trades based on it did not make reliable money." },
      select('place', 'Place', 'sign', [
        ['sign', 'Positive above, negative below'],
        ['reverse', 'Negative above, positive below'],
        ['above', 'All above the candle'],
        ['below', 'All below the candle'],
      ], 'Positive: put vega ahead. Negative: call vega ahead. Zero goes with the positive numbers.'),
      select('turn', 'When candles are close', 'auto', [['auto', 'Turn the number upright'], ['thin', 'Show fewer numbers']],
        'Circles are never turned: they show fewer numbers. The newest candle and the high and low of the day are kept first.'),
      { key: 'size', type: 'number', label: 'Text size', default: 10, min: 7, max: 18, step: 1 },
      select('decimals', 'Decimals', '2', [['2', '2'], ['1', '1'], ['0', '0']]),
      select('strike', 'Strike', 'auto', [['auto', 'Auto (latest ATM)'], ['fixed', 'Fixed (first-candle ATM)']],
        'The same choice as on the Vega Analysis page.'),
      { key: 'past', type: 'boolean', label: 'Show earlier days', default: true, tooltip: 'On: scroll back and the days on screen are read too, up to 10 at a time. Off: the latest day only.' },
    ],
    plots: [
      { key: 'diff', type: 'line', title: 'Vega Difference', style: { visible: false } },
    ],

    attach(ctx) {
      const store = ctx.store
      store.days = new Map()
      store.volumes = new Map()
      // The finished days already looked for among the kept ones.
      store.looked = new Set()
      let cancelled = false
      let busy = null
      let reading = false

      function hold(date, day) {
        store.days.delete(date)
        store.days.set(date, day)
        while (store.days.size > DAYS_KEPT) {
          const oldest = store.days.keys().next().value
          store.days.delete(oldest)
          store.looked.delete(oldest)
        }
      }

      /**
       * Finished days from the ones OpenAlgo keeps, in one answer. They are made from the
       * contracts of their own week, which the broker no longer has once that week is over.
       */
      async function loadKept(dates) {
        const c = config(ctx.settings(), ctx)
        const asked = store.sig
        const mine = {}
        busy = mine
        let days = []
        try {
          const query = new URLSearchParams({ underlying: c.root, from: dates[dates.length - 1], to: dates[0], strike_mode: c.strike, minutes: 1 })
          const reply = await fetch(`/vegaanalysis/api/history?${query}`, { credentials: 'same-origin' })
          const body = await reply.json()
          if (body.status === 'success') days = body.data.days
        } catch {
          // Each day is asked for on its own next, and says why when that fails too.
        }
        if (busy === mine) busy = null
        if (cancelled || store.sig !== asked) return
        for (const date of dates) store.looked.add(date)
        for (const d of days) if (dates.includes(d.date)) hold(d.date, { at: Date.now() / 1000, live: false, ...dayLines(d.time, d.ce, d.pe) })
        ctx.requestRecompute()
        sync()
      }

      async function load(date, live) {
        const c = config(ctx.settings(), ctx)
        const asked = store.sig
        const now = Date.now() / 1000
        const mine = {}
        busy = mine
        let day
        try {
          const reply = await fetch('/vegaanalysis/api/data', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': await csrfToken() },
            body: JSON.stringify({
              underlying: c.root, exchange: c.exchange, expiry_date: 'AUTO', interval: '1m',
              date, strike_mode: c.strike, method: 'stockmojo',
            }),
          })
          const body = await reply.json()
          if (body.status === 'success' && body.data?.time) {
            day = { at: now, live, ...dayLines(body.data.time, body.data.ce_impact, body.data.pe_impact) }
          } else {
            if (reply.status === 400) csrf = null
            // A finished day without options stays that way. Today has no prices before 09:16,
            // so it is tried again, as every other failure is.
            day = { at: now, error: body.message || 'Vega Difference could not be loaded.', final: reply.status === 404 && date < isoDay(now) }
          }
        } catch {
          csrf = null
          day = { at: now, error: 'Vega Difference could not be loaded. It is tried again in a minute.' }
        }
        if (busy === mine) busy = null
        // The chart moved to another symbol while this was on its way.
        if (cancelled || store.sig !== asked) return
        const held = store.days.get(date)
        // A refresh that fails leaves the numbers already on the chart.
        if (day.error && held?.time) held.at = now
        else hold(date, day)
        ctx.requestRecompute()
        sync()
      }

      /** One day's minutes of the future's volume, for an index chart. */
      async function loadVolume(date, live) {
        const c = config(ctx.settings(), ctx)
        const asked = store.sig
        reading = true
        let day = { at: Date.now() / 1000, error: "The future's volume could not be read. It is tried again in a minute." }
        try {
          const query = new URLSearchParams({ underlying: c.root, exchange: c.exchange, date })
          const reply = await fetch(`/vegaanalysis/api/volume?${query}`, { credentials: 'same-origin' })
          const body = await reply.json()
          if (body.status === 'success' && body.data?.time) day = { at: day.at, live, time: body.data.time, volume: body.data.volume }
          else day = { at: day.at, error: body.message || day.error, final: reply.status === 404 || reply.status === 400 }
        } catch {
          // Tried again: the message above is shown until then.
        }
        reading = false
        if (cancelled || store.sig !== asked) return
        const held = store.volumes.get(date)
        // A refresh that fails leaves the volume already read.
        if (day.error && held?.time) held.at = day.at
        else store.volumes.set(date, day)
        ctx.requestRecompute()
      }

      /** The days on screen and the one before them, whose last candle the first is compared with. */
      function syncVolume(all, wanted, exchange, now) {
        if (!store.needsVolume || reading) return
        const first = all.indexOf(wanted.reduce((a, b) => (b.first < a.first ? b : a)))
        const days = first > 0 ? [...wanted, all[first - 1]] : wanted
        for (const { date } of days) {
          const have = store.volumes.get(date)
          const open = date === isoDay(now) && marketOpen(now, exchange)
          if (!have || refreshDue(have, open, now)) {
            loadVolume(date, open)
            return
          }
        }
      }

      function sync() {
        if (cancelled) return
        const bars = ctx.bars()
        if (!bars?.length) return
        const settings = ctx.settings()
        const c = config(settings, ctx)
        const sig = JSON.stringify(c)
        if (store.sig !== sig) {
          store.sig = sig
          store.days = new Map()
          store.volumes = new Map()
          store.looked = new Set()
          busy = null
          ctx.requestRecompute()
        }
        store.note = c.exchange ? null : 'Vega Difference needs a symbol with options on NSE, BSE or MCX.'
        if (candleSeconds(bars) >= 86400) store.note = 'Vega Difference shows on candles shorter than a day.'
        if (store.note || document.hidden) return
        const now = Date.now() / 1000
        const all = sessionsOf(bars)
        const latest = all[all.length - 1]
        const seen = store.seen
        const wanted = settings.past === false || !seen
          ? [latest]
          : all.filter((s) => bars[s.last].time >= seen.from && bars[s.first].time <= seen.to).slice(-DAYS_ON_SCREEN)
        if (!wanted.includes(latest)) wanted.push(latest)
        wanted.reverse()
        syncVolume(all, wanted, c.exchange, now)
        if (busy) return
        const finished = wanted.map((s) => s.date).filter((date) => date < isoDay(now) && !store.days.has(date) && !store.looked.has(date))
        if (finished.length) {
          loadKept(finished)
          return
        }
        for (const s of wanted) {
          const have = store.days.get(s.date)
          const open = s.date === isoDay(now) && marketOpen(now, c.exchange)
          if (!have || refreshDue(have, open, now)) {
            load(s.date, open)
            return
          }
        }
      }

      const timer = setInterval(sync, 2000)
      const stopHearing = typeof onServerEvent === 'function'
        ? onServerEvent('writer_flow_update', (data) => {
            if (cancelled || !data || data.underlying !== rootOf(ctx.symbol?.())) return
            const have = store.days.get(isoDay(Date.now() / 1000))
            if (have?.live) have.at = 0
            sync()
          })
        : null

      const layer = {
        boxes: [],
        zOrder: () => 'top',
        hitTest(x, y) {
          const b = this.boxes.find((r) => x >= r.left && x <= r.left + r.w && y >= r.top && y <= r.top + r.h)
          return b ? { externalId: `${HOVER}${b.i}`, zOrder: 'top', distance: 0 } : null
        },
        draw(c, rc) {
          this.boxes = []
          drawLabels(c, rc, store, ctx.settings(), this.boxes)
        },
      }
      ctx.addPrimitive(layer)
      sync()
      return () => {
        cancelled = true
        clearInterval(timer)
        stopHearing?.()
        ctx.removePrimitive(layer)
      }
    },

    calc(bars, settings, store) {
      const n = bars.length
      const out = { diff: new Array(n).fill(null) }
      if (!store) return out
      const view = { bars, diff: out.diff, tone: new Array(n).fill(NONE), once: new Array(n).fill(NONE), order: new Array(n).fill(0), from: new Array(n).fill(null), dates: new Array(n).fill(null), chance: new Array(n).fill(null), zones: [], note: null }
      store.view = view
      const step = candleSeconds(bars)
      if (!n || !store.days || step >= 86400) return out
      const odds = settings?.chance === true && settings.strike === 'auto' && step === 300 && store.sig && JSON.parse(store.sig).root === 'NIFTY'
      const onVolume = settings?.volume === true
      store.needsVolume = onVolume && !bars.some((b) => b.volume > 0)
      // The volume of the candle before, across the night too; null while it is not known.
      let earlier = null
      let before = null
      for (const s of sessionsOf(bars)) {
        for (let i = s.first; i <= s.last; i++) view.dates[i] = s.date
        const day = store.days.get(s.date)
        const traded = store.volumes?.get(s.date)
        if (store.needsVolume) view.note = traded?.time ? null : traded?.error || "Reading the future's volume."
        let busier = null
        if (onVolume) {
          const opens = bars.slice(s.first, s.last + 1).map((b) => b.time)
          const until = opens[opens.length - 1] + (Number.isFinite(step) ? step : 60)
          const own = !store.needsVolume ? bars.slice(s.first, s.last + 1).map((b) => b.volume ?? null)
            : traded?.time ? volumeInside(opens, until, traded) : opens.map(() => null)
          busier = own.map((v, k) => {
            const last = k ? own[k - 1] : earlier
            return v != null && last != null && v > last
          })
          earlier = own[own.length - 1]
        }
        if (!day?.time) {
          before = null
          continue
        }
        const fives = odds ? closedFives(day) : []
        const chance = chanceToHold(fives, before)
        before = dayMovement(fives)
        const starts = []
        for (let i = s.first; i <= s.last; i++) starts.push(bars[i].time)
        const end = starts[starts.length - 1] + (Number.isFinite(step) ? step : 60)
        const at = lastInside(starts, end, day.time)
        const values = at.map((k) => (k < 0 ? null : day.diff[k]))
        const own = tonesOf(values)
        const busy = busier && darkOnVolume(values, busier)
        const dark = busy || darkest(values)
        if (dark) view.zones.push({ green: s.first + dark.high, red: s.first + dark.low, first: s.first, last: s.last })
        const rows = Number.isFinite(step) ? tableRows(day, step) : new Map()
        // Candles that are not the table's rows (Renko, say) are shaded among themselves.
        const onRows = starts.every((t, k) => values[k] == null || rows.has(t))
        const light = busy && movesOf(values)
        const tones = busy ? light.map((tone, k) => (k === busy.high ? MAX : k === busy.low ? MIN : tone)) : onRows ? starts.map((t) => rows.get(t)?.[1] ?? NONE) : own
        const once = busy ? busy.marks : onRows ? starts.map((t) => rows.get(t)?.[2] ?? NONE) : strongWhenNewest(values)
        for (let k = 0; k < values.length; k++) {
          const i = s.first + k
          out.diff[i] = values[k]
          view.tone[i] = tones[k]
          // A candle that is still solid needs no outline.
          view.once[i] = tones[k] === MAX || tones[k] === MIN ? NONE : once[k]
          view.order[i] = k
          view.chance[i] = chance[Math.round((starts[k] - day.time[0]) / 300)] ?? null
          if (at[k] >= 0) view.from[i] = [day, at[k]]
        }
      }
      return out
    },
  })

  function drawLabels(c, rc, store, settings, boxes) {
    const view = store.view
    if (!view?.bars.length) return
    const { bars, diff, tone, once, order } = view
    const marking = settings.once === true && settings.scheme !== 'lead'
    const xOf = (i) => rc.timeScale.indexToX(rc.dataLayer.timeToIndexFloat(bars[i].time))
    const scale = rc.readoutPriceScale || rc.priceScale
    const spacing = rc.timeScale.barSpacing
    let size = Math.min(18, Math.max(7, Number(settings.size) || 10))
    const format = numbers[Number(settings.decimals)] || numbers[2]
    const shape = settings.shape
    const shaped = shape !== 'none'
    const dark = isDark(rc.theme?.background)
    const font = (bold) => `${bold ? 700 : 600} ${size * rc.dpr}px system-ui, sans-serif`

    // The candles on screen, found from the right: the pane shows a few hundred at most.
    let lo = 0
    let hi = bars.length - 1
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (xOf(mid) < -spacing) lo = mid + 1
      else hi = mid
    }
    let newest = bars.length - 1
    while (newest > 0 && diff[newest] == null) newest--
    const items = []
    let last = lo
    for (let i = lo; i < bars.length; i++) {
      const x = xOf(i)
      if (x > rc.plotWidth) break
      last = i
      if (diff[i] != null && x >= 0) items.push({ i, x, tone: tone[i], once: marking ? once[i] : NONE, order: order[i], newest: i === newest, text: format.format(diff[i]) })
    }
    store.seen = { from: bars[lo].time, to: bars[last].time }

    if (settings.zones === true) drawZones(c, rc, view, xOf, scale)

    c.save()
    c.textAlign = 'center'
    c.textBaseline = 'middle'
    c.font = font(true)
    const widest = items.reduce((w, it) => Math.max(w, c.measureText(it.text).width / rc.dpr), 0)
    let pad = shaped ? 3 : 1
    const circle = shape === 'circle'
    let w = widest + pad * 2
    let h = size + pad * 2
    if (circle) w = h = widest + 6
    const upright = !circle && settings.turn !== 'thin' && spacing < w + 1
    if (upright) {
      // Smaller text first, down to 7, so every candle keeps its number for longer.
      if (spacing < h + 1) {
        pad = spacing < 13 ? 1 : Math.min(pad, 2)
        const smaller = Math.max(7, Math.min(size, Math.floor(spacing - 0.5 - pad * 2)))
        w = (widest * smaller) / size + pad * 2
        size = smaller
        h = size + pad * 2
      }
      ;[w, h] = [h, w]
    }
    // The symbol line and the study names sit in the pane's top left corner. The
    // chart does not tell a study their size, so this is the room they take there.
    const onHeading = (left, y) => (y < 46 && left < 640) || (y < 118 && left < 310)
    // Where the side tells the sign, a number never changes sides.
    const bySign = settings.place === 'sign' || settings.place === 'reverse'

    // Kept off the price axis, before choosing, so a moved label cannot cover the next one.
    for (const it of items) it.x = Math.min(rc.plotWidth - w / 2 - 1, Math.max(w / 2 + 1, it.x))
    for (const it of pickLabels(items, w + 0.5, spacing)) {
      const bar = bars[it.i]
      const over = scale.priceToY(bar.high) - GAP - h
      const under = scale.priceToY(bar.low) + GAP
      if (!Number.isFinite(over) || !Number.isFinite(under)) continue
      // Otherwise a candle against the edge of the pane gets its number on the other side.
      const fits = (y) => y >= 1 && y + h <= rc.plotHeight - 1
      const [first, second] = goesBelow(settings.place, diff[it.i]) ? [under, over] : [over, under]
      const clear = (y) => fits(y) && !onHeading(it.x - w / 2, y)
      const top = Math.min(rc.plotHeight - h - 1, Math.max(1, bySign || clear(first) || !(clear(second) || (!fits(first) && fits(second))) ? first : second))
      const paint = paintOf(diff[it.i], it.tone, settings.scheme, shaped, dark)
      const x = it.x
      const left = x - w / 2
      if (paint.fill) {
        c.fillStyle = paint.fill
        c.beginPath()
        if (circle) c.arc(x * rc.dpr, (top + h / 2) * rc.dpr, (w / 2) * rc.dpr, 0, Math.PI * 2)
        else c.roundRect(left * rc.dpr, top * rc.dpr, w * rc.dpr, h * rc.dpr, 3 * rc.dpr)
        c.fill()
        // With the outlines on, a light label's own thin border would look like one.
        if (!marking) {
          c.strokeStyle = paint.text === '#ffffff' ? paint.fill : paint.text
          c.lineWidth = rc.dpr * 0.75
          c.stroke()
        }
      }
      if (it.once) {
        c.strokeStyle = (it.once === MAX ? GREEN : RED).strong
        // Thinner on small labels, where a wide line would touch the digits.
        c.lineWidth = rc.dpr * Math.min(3, Math.max(1.5, Math.min(w, h) / 6))
        c.beginPath()
        if (circle) c.arc(x * rc.dpr, (top + h / 2) * rc.dpr, (w / 2) * rc.dpr, 0, Math.PI * 2)
        else c.roundRect(left * rc.dpr, top * rc.dpr, w * rc.dpr, h * rc.dpr, 3 * rc.dpr)
        c.stroke()
      }
      c.fillStyle = paint.text
      c.font = font(paint.bold || paint.text === '#ffffff')
      if (upright) {
        c.save()
        c.translate(x * rc.dpr, (top + h / 2) * rc.dpr)
        c.rotate(-Math.PI / 2)
        c.fillText(it.text, 0, 0)
        c.restore()
      } else c.fillText(it.text, x * rc.dpr, (top + h / 2) * rc.dpr)
      boxes.push({ i: it.i, left, top, w, h })
    }

    const day = store.days?.get(view.dates[last])
    const note = store.note || day?.error || (day ? view.note : 'Vega Difference is loading.')
    if (note) panel(c, rc, [{ text: note }], 10, rc.plotHeight - 34)
    const hover = typeof rc.hoverId === 'string' && rc.hoverId.startsWith(HOVER) ? Number(rc.hoverId.slice(HOVER.length)) : -1
    const percent = (p) => `${Math.round(p * 100)}%`
    // The last closed candle: the newest one is still forming while the market is open.
    let now = newest
    while (now > newest - 1 && now > 0 && !view.chance[now]) now--
    if (view.chance[now] && last >= now && view.dates[now] === view.dates[newest]) {
      const [top, bottom] = view.chance[now]
      panel(c, rc, [
        { text: 'Chance to hold until 15:15', bold: true },
        { text: `Day's highest  ${percent(top)}` },
        { text: `Day's lowest  ${percent(bottom)}` },
      ], rc.plotWidth, 4)
    }
    const box = boxes.find((b) => b.i === hover)
    const from = view.from[hover]
    if (box && from) {
      const [data, k] = from
      const two = numbers[2]
      panel(c, rc, [
        { text: `${clock(data.time[k])}  ${JSON.parse(store.sig).root}` },
        { text: `Call vega  ${two.format(data.call[k])}` },
        { text: `Put vega  ${two.format(data.put[k])}` },
        { text: `Difference  ${two.format(data.diff[k])}`, bold: true },
        ...(marking && once[hover] ? [{ text: once[hover] === MAX ? "The day's highest when it closed" : "The day's lowest when it closed" }] : []),
        ...(view.chance[hover] ? [{ text: `Highest so far holds  ${percent(view.chance[hover][0])}` }, { text: `Lowest so far holds  ${percent(view.chance[hover][1])}` }] : []),
      ], box.left + box.w + 8, box.top)
    }
    c.restore()
  }

  /** The day's dark green and dark red candle as boxes from high to low, carried to the right. */
  function drawZones(c, rc, view, xOf, scale) {
    const { bars, zones } = view
    const half = rc.timeScale.barSpacing / 2
    c.save()
    c.beginPath()
    c.rect(0, 0, rc.plotWidth * rc.dpr, rc.plotHeight * rc.dpr)
    c.clip()
    c.lineWidth = rc.dpr
    c.font = `600 ${10 * rc.dpr}px system-ui, sans-serif`
    c.textAlign = 'left'
    c.textBaseline = 'bottom'
    for (const zone of zones) {
      const today = zone.last === bars.length - 1
      const right = today ? rc.plotWidth : xOf(zone.last) + half
      if (right < 0) continue
      for (const [i, colour, name] of [[zone.green, GREEN, 'Dark green'], [zone.red, RED, 'Dark red']]) {
        if (i < zone.first) continue // no such candle that day
        const left = xOf(i) - half
        const top = scale.priceToY(bars[i].high)
        const height = Math.max(2, scale.priceToY(bars[i].low) - top)
        if (left > rc.plotWidth || !Number.isFinite(top + height)) continue
        c.beginPath()
        c.rect(left * rc.dpr, top * rc.dpr, (right - left) * rc.dpr, height * rc.dpr)
        c.fillStyle = colour.strong
        c.globalAlpha = 0.14
        c.fill()
        c.globalAlpha = 1
        c.strokeStyle = colour.strong
        c.stroke()
        if (!today) continue
        c.fillStyle = isDark(rc.theme?.background) ? colour.night : colour.ink
        const text = `${name}  ${numbers[2].format(bars[i].low)} to ${numbers[2].format(bars[i].high)}`
        c.fillText(text, zoneNameX(left, c.measureText(text).width / rc.dpr, rc.plotWidth) * rc.dpr, (top - 2) * rc.dpr)
      }
    }
    c.restore()
  }

  function panel(c, rc, lines, x, y) {
    const size = 11
    c.textAlign = 'left'
    c.font = `600 ${size * rc.dpr}px system-ui, sans-serif`
    const w = Math.max(...lines.map((l) => c.measureText(l.text).width / rc.dpr)) + 16
    const h = lines.length * 16 + 8
    const left = Math.max(4, x + w > rc.plotWidth - 4 ? rc.plotWidth - 4 - w : x)
    const top = Math.max(4, Math.min(rc.plotHeight - h - 4, y))
    c.fillStyle = rc.theme?.background || '#131722'
    c.strokeStyle = rc.theme?.grid || '#2a2e39'
    c.lineWidth = rc.dpr
    c.beginPath()
    c.roundRect(left * rc.dpr, top * rc.dpr, w * rc.dpr, h * rc.dpr, 4 * rc.dpr)
    c.fill()
    c.stroke()
    c.fillStyle = rc.theme?.axisText || '#d1d4dc'
    lines.forEach((l, k) => {
      c.font = `${l.bold ? 700 : 500} ${size * rc.dpr}px system-ui, sans-serif`
      c.fillText(l.text, (left + 8) * rc.dpr, (top + 12 + k * 16) * rc.dpr)
    })
  }
}
